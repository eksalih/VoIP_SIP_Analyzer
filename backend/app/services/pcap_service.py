"""
PCAP Processing Service
Coordinates parsing, classification, and database persistence.

Every upload creates a CaptureFile row. All calls extracted from that
upload are scoped to it, so multiple files (or repeated test sessions)
never blur their calls together in the call list.
"""
import logging
import os
import time
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.sip_parser import parse_pcap_file
from app.core.call_state_machine import process_pcap_sessions, CallSession
from app.core.rtp_analyzer import (
    analyze_rtp, RTPStreamMetrics, extract_rtp_packets, extract_sdp, correlate,
)
from app.core.audio_reconstructor import reconstruct_audio, UnsupportedCodecError
from app.core.vendor_detector import detect_vendor, detect_vendor_category
from app.models.call import Call, CallStatus
from app.models.sip_event import SIPEvent
from app.models.test_run import TestRun
from app.models.capture_file import CaptureFile
from app.models.rtp_stream import RTPStream

logger = logging.getLogger(__name__)


async def process_pcap(
    file_path: str,
    filename: str,
    db: AsyncSession,
    expected_status: str | None = None,
    file_size_bytes: int | None = None,
    label: str | None = None,
) -> dict:
    """
    Full single-file processing pipeline:
    1. Create a CaptureFile record
    2. Parse PCAP
    3. Classify sessions
    4. Persist calls + events, scoped to this capture file
    5. Return summary
    """
    start = time.monotonic()

    capture_file = CaptureFile(
        filename=filename,
        file_size_bytes=file_size_bytes,
        label=label,
    )
    db.add(capture_file)
    await db.flush()  # assigns capture_file.id

    try:
        packets = parse_pcap_file(file_path)
    except ValueError as e:
        # Raised by parse_pcap_file for detectable problems (e.g. SIP-over-TLS).
        # Return a clean error response rather than letting a 500 propagate.
        capture_file.packets_parsed = 0
        capture_file.calls_found = 0
        capture_file.processing_time_seconds = round(time.monotonic() - start, 3)
        await db.flush()
        return {
            "status": "error",
            "message": str(e),
            "file": filename,
            "capture_file_id": capture_file.id,
            "calls_processed": 0,
        }

    if not packets:
        capture_file.packets_parsed = 0
        capture_file.calls_found = 0
        capture_file.processing_time_seconds = round(time.monotonic() - start, 3)
        await db.flush()
        return {
            "status": "error",
            "message": "No SIP packets found in capture file",
            "file": filename,
            "capture_file_id": capture_file.id,
            "calls_processed": 0,
        }

    sessions = process_pcap_sessions(packets)
    calls_saved = 0
    test_results = []
    call_db_map: dict[str, Call] = {}

    for session in sessions:
        call = await _upsert_call(session, capture_file.id, db)
        await _save_events(session, call, db)
        call_db_map[session.call_id] = call

        if expected_status:
            tr = await _save_test_run(
                session, call, filename, expected_status, time.monotonic() - start, db
            )
            test_results.append({
                "call_id": session.call_id,
                "expected": expected_status,
                "detected": session.status,
                "result": tr.result,
            })

        calls_saved += 1

    # ── RTP analysis (best-effort, never fails the upload) ────────────────
    sip_packet_map = {s.call_id: s.packets for s in sessions}
    try:
        rtp_results = analyze_rtp(file_path, sessions, sip_packet_map)
        for call_id, metrics_list in rtp_results.items():
            db_call = call_db_map.get(call_id)
            if db_call:
                await _save_rtp_streams(metrics_list, db_call, db)
    except Exception as e:
        logger.warning(f"RTP analysis failed (non-fatal): {e}")

    # ── Audio reconstruction (opt-in, best-effort) ────────────────────────
    if audio_saving_enabled():
        try:
            await _save_call_audio(file_path, sessions, sip_packet_map, call_db_map, db)
        except Exception as e:
            logger.warning(f"Audio reconstruction failed (non-fatal): {e}")

    elapsed = round(time.monotonic() - start, 3)
    summary = _build_summary(sessions)

    # Persist rollup counts onto the capture file for fast list-view rendering
    capture_file.packets_parsed = len(packets)
    capture_file.calls_found = calls_saved
    capture_file.answered_count = summary.get("ANSWERED", 0)
    capture_file.missed_count = summary.get("MISSED", 0)
    capture_file.rejected_count = summary.get("REJECTED", 0)
    capture_file.failed_count = summary.get("FAILED", 0)
    capture_file.cancelled_count = summary.get("CANCELLED", 0)
    capture_file.processing_time_seconds = elapsed

    await db.flush()

    return {
        "status": "ok",
        "file": filename,
        "capture_file_id": capture_file.id,
        "packets_parsed": len(packets),
        "calls_processed": calls_saved,
        "execution_time": elapsed,
        "test_results": test_results,
        "summary": summary,
    }


async def process_pcap_batch(
    files: list[tuple[str, str, int]],  # (file_path, filename, file_size_bytes)
    db: AsyncSession,
    expected_status: str | None = None,
) -> dict:
    """
    Process multiple PCAP files in one upload action.
    Each file gets its own CaptureFile row; failures in one file
    do not block processing of the rest.
    """
    batch_start = time.monotonic()
    results = []
    combined_summary = {s: 0 for s in ["ANSWERED", "MISSED", "REJECTED", "FAILED", "CANCELLED", "UNKNOWN"]}

    for file_path, filename, file_size_bytes in files:
        try:
            result = await process_pcap(
                file_path=file_path,
                filename=filename,
                db=db,
                expected_status=expected_status,
                file_size_bytes=file_size_bytes,
            )
        except Exception as e:
            logger.exception("Failed to process %s", filename)
            result = {
                "status": "error",
                "file": filename,
                "message": "This file could not be processed. See the server log for details.",
                "calls_processed": 0,
            }

        results.append(result)

        if result.get("summary"):
            for key, val in result["summary"].items():
                if key in combined_summary:
                    combined_summary[key] += val

    total_calls = sum(r.get("calls_processed", 0) for r in results)
    total_packets = sum(r.get("packets_parsed", 0) for r in results)
    files_ok = sum(1 for r in results if r.get("status") == "ok")
    files_failed = len(results) - files_ok

    return {
        "status": "ok" if files_failed == 0 else "partial",
        "files_processed": len(results),
        "files_ok": files_ok,
        "files_failed": files_failed,
        "total_packets_parsed": total_packets,
        "total_calls_processed": total_calls,
        "execution_time": round(time.monotonic() - batch_start, 3),
        "combined_summary": {
            **combined_summary,
            "total": total_calls,
            "success_rate": round((combined_summary["ANSWERED"] / total_calls * 100), 1) if total_calls else 0,
        },
        "files": results,
    }


async def _upsert_call(
    session: CallSession,
    capture_file_id: int,
    db: AsyncSession,
    source: str = "upload",
    status_override: CallStatus | None = None,
) -> Call:
    """
    Insert or update a Call record from a session.
    Lookup is scoped to (capture_file_id, call_id) — the same Call-ID string
    appearing in two different uploads must NOT be treated as the same call.

    source/status_override serve the live capture path: a call that is still open
    is stored with status IN_PROGRESS and refreshed as more SIP arrives.
    """
    result = await db.execute(
        select(Call).where(
            Call.capture_file_id == capture_file_id,
            Call.call_id == session.call_id,
        )
    )
    call = result.scalar_one_or_none()

    status_enum = status_override or _map_status(session.status)
    vendor = detect_vendor(session.user_agent)
    vendor_category = detect_vendor_category(session.user_agent)

    if call:
        call.status = status_enum
        call.ring_time = session.ringing_time or call.ring_time
        call.answer_time = session.answer_time or call.answer_time
        if session.user_agent and not call.user_agent:
            call.user_agent = session.user_agent
            call.vendor = vendor
            call.vendor_category = vendor_category
        call.end_time = session.end_time
        call.ring_duration = session.ring_duration
        call.talk_duration = session.talk_duration
        call.total_duration = session.total_duration
        call.sip_result_code = session.sip_result_code
        call.rejection_reason = session.rejection_reason
    else:
        call = Call(
            capture_file_id=capture_file_id,
            call_id=session.call_id,
            source=source,
            caller=session.caller,
            called=session.called,
            display_name=session.display_name,
            source_ip=session.source_ip,
            destination_ip=session.destination_ip,
            user_agent=session.user_agent,
            vendor=vendor,
            vendor_category=vendor_category,
            sip_domain=session.sip_domain,
            branch_id=session.branch_id,
            start_time=session.invite_time,
            ring_time=session.ringing_time,
            answer_time=session.answer_time,
            end_time=session.end_time,
            ring_duration=session.ring_duration,
            talk_duration=session.talk_duration,
            total_duration=session.total_duration,
            status=status_enum,
            sip_result_code=session.sip_result_code,
            rejection_reason=session.rejection_reason,
        )
        db.add(call)

    await db.flush()
    return call


async def _save_rtp_streams(
    metrics_list: list[RTPStreamMetrics],
    call: Call,
    db: AsyncSession,
) -> None:
    """Persist RTP stream quality metrics for one call."""
    for m in metrics_list:
        stream = RTPStream(
            call_id=call.id,
            source_ip=m.source_ip,
            source_port=m.source_port,
            destination_ip=m.destination_ip,
            destination_port=m.destination_port,
            ssrc=m.ssrc,
            payload_type=m.payload_type,
            codec=m.codec,
            packet_count=m.packet_count,
            expected_packets=m.expected_packets,
            packet_loss_count=m.packet_loss_count,
            packet_loss_pct=m.packet_loss_pct,
            jitter_ms=m.jitter_ms,
            jitter_max_ms=m.jitter_max_ms,
            duration_seconds=m.duration_seconds,
            is_one_way=m.is_one_way,
        )
        db.add(stream)
    await db.flush()


def audio_saving_enabled() -> bool:
    """Call-audio storage is opt-in (recording calls may carry legal obligations)."""
    return os.getenv("SAVE_CALL_AUDIO", "false").strip().lower() in ("1", "true", "yes", "on")


def recordings_dir() -> str:
    return os.getenv("RECORDINGS_DIR", "./data/recordings")


async def _save_call_audio(
    file_path: str,
    sessions: list[CallSession],
    sip_packet_map: dict,
    call_db_map: dict[str, Call],
    db: AsyncSession,
) -> None:
    """Rebuild a stereo WAV per answered call and record its path on the Call row."""
    answered = [s for s in sessions if s.status == "ANSWERED"]
    if not answered:
        return

    rtp_packets = extract_rtp_packets(file_path, keep_payload=True)
    if not rtp_packets:
        return

    os.makedirs(recordings_dir(), exist_ok=True)

    for session in answered:
        call = call_db_map.get(session.call_id)
        if not call:
            continue
        sdp = extract_sdp(sip_packet_map.get(session.call_id, []))
        if not sdp.caller_sdp and not sdp.callee_sdp:
            continue
        a2b, b2a = correlate(rtp_packets, sdp)
        write_call_audio(call, a2b, b2a)

    await db.flush()


def write_call_audio(call: Call, a2b: list, b2a: list) -> bool:
    """
    Reconstruct a call's audio from its two RTP directions, write the WAV into the
    recordings directory and record the result on the Call row. Best-effort:
    returns False (and logs) when there is nothing to write or the codec is unsupported.
    Shared by the upload path and the live capture finaliser.
    """
    os.makedirs(recordings_dir(), exist_ok=True)
    rel_name = f"call_{call.id}.wav"
    try:
        result = reconstruct_audio(a2b, b2a, os.path.join(recordings_dir(), rel_name))
    except UnsupportedCodecError as e:
        logger.info(f"Call {call.call_id}: no audio saved ({e})")
        return False
    except Exception as e:
        logger.warning(f"Call {call.call_id}: audio reconstruction error: {e}")
        return False
    if not result:
        return False
    from app.services.audio_storage import audio_format, compress_to_flac   # audio_storage imports this module
    if audio_format() == "flac":
        rel_name = os.path.basename(compress_to_flac(os.path.join(recordings_dir(), rel_name)))
    call.audio_path = rel_name
    call.audio_codec = result.codec
    call.audio_duration = result.duration_seconds
    return True


async def _save_events(session: CallSession, call: Call, db: AsyncSession):
    """Save SIP events for a call."""
    for i, pkt in enumerate(sorted(
        [p for p in session.packets if p.timestamp],
        key=lambda x: x.timestamp,
    )):
        event = SIPEvent(
            call_id=call.id,
            timestamp=pkt.timestamp,
            sip_method=pkt.method,
            sip_response_code=pkt.response_code,
            sip_response_text=pkt.response_text,
            source_ip=pkt.source_ip,
            destination_ip=pkt.destination_ip,
            raw_message=pkt.raw_message,
            sequence_number=i,
        )
        db.add(event)


async def _save_test_run(
    session: CallSession,
    call: Call,
    filename: str,
    expected_status: str,
    exec_time: float,
    db: AsyncSession,
) -> TestRun:
    detected = session.status or "UNKNOWN"
    passed = detected.upper() == expected_status.upper()
    tr = TestRun(
        call_id=call.id,
        capture_file_name=filename,
        expected_status=expected_status.upper(),
        detected_status=detected,
        result="PASS" if passed else "FAIL",
        execution_time=round(exec_time, 3),
        passed=passed,
    )
    db.add(tr)
    await db.flush()
    return tr


def _map_status(status: str | None) -> CallStatus:
    mapping = {
        "ANSWERED": CallStatus.ANSWERED,
        "MISSED": CallStatus.MISSED,
        "REJECTED": CallStatus.REJECTED,
        "FAILED": CallStatus.FAILED,
        "CANCELLED": CallStatus.CANCELLED,
    }
    return mapping.get(str(status).upper(), CallStatus.UNKNOWN)


def _build_summary(sessions: list[CallSession]) -> dict:
    counts = {s: 0 for s in ["ANSWERED", "MISSED", "REJECTED", "FAILED", "CANCELLED", "UNKNOWN"]}
    for s in sessions:
        counts[s.status or "UNKNOWN"] = counts.get(s.status or "UNKNOWN", 0) + 1
    total = len(sessions)
    answered = counts.get("ANSWERED", 0)
    return {
        **counts,
        "total": total,
        "success_rate": round((answered / total * 100), 1) if total else 0,
    }
