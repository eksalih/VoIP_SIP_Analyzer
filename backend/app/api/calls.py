import os
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete
from sqlalchemy.orm import selectinload
from app.services.quality import call_mos
from typing import Optional

from app.api.auth import require
from app.db.database import get_db
from app.models.user import User
from app.services import audit, business_hours
from app.services.permissions import call_scope, can_access_call, has_permission
from app.models.call import Call
from app.models.sip_event import SIPEvent
from app.models.test_run import TestRun
from app.models.capture_file import CaptureFile
from app.models.rtp_stream import RTPStream
from app.schemas.schemas import CallSchema, CallDetailSchema, SIPEventSchema, RTPStreamSchema
from app.services.audio_storage import (
    resolve_audio_path, remove_audio_files, remove_all_audio, build_audio_response,
)

router = APIRouter()

SCAN_LIMIT = 50000   # most recent calls looked at when filtering by business hours


@router.get("", response_model=list[CallSchema])
async def list_calls(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    capture_file_id: Optional[int] = Query(None, description="Filter to calls from a single uploaded capture file"),
    vendor: Optional[str] = Query(None, description="Filter to calls from a detected vendor, e.g. Yeastar"),
    source: Optional[str] = Query(None, description="'live' (capture service) or 'upload' (PCAP file)"),
    after_hours: bool = Query(False, description="Only calls outside business hours (needs business hours turned on)"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.view_all", "calls.view_own")),
):
    """List calls (limited to the user's own extensions unless they may see all) with optional filters."""
    q = select(Call).order_by(Call.start_time.desc())
    scope = call_scope(user)
    if scope is not None:
        q = q.where(scope)

    if status:
        q = q.where(Call.status == status.upper())

    if capture_file_id is not None:
        q = q.where(Call.capture_file_id == capture_file_id)

    if vendor:
        q = q.where(Call.vendor == vendor)

    if source:
        q = q.where(Call.source == source)

    if search:
        q = q.where(
            (Call.caller.ilike(f"%{search}%")) |
            (Call.called.ilike(f"%{search}%")) |
            (Call.call_id.ilike(f"%{search}%"))
        )

    rules = business_hours.load() if after_hours else None
    if after_hours:
        if rules is None:
            return []
        # Business hours depend on a time zone, so work out the matching ids here and page over them.
        ids = [i for i, st in (await db.execute(q.with_only_columns(Call.id, Call.start_time).limit(SCAN_LIMIT))).all()
               if business_hours.is_after_hours(st, rules)]
        q = select(Call).where(Call.id.in_(ids[skip:skip + limit])).order_by(Call.start_time.desc())
        skip = 0

    live_only = bool(status) and status.upper() == "IN_PROGRESS"
    if live_only:
        q = q.options(selectinload(Call.rtp_streams))
    q = q.offset(skip).limit(limit)
    result = await db.execute(q)
    calls = result.scalars().all()
    if live_only:
        for c in calls:
            c.mos = call_mos(c.rtp_streams)   # plain attribute, read by CallSchema
    return calls


@router.delete("/clear-all")
async def clear_all_data(
    request: Request,
    confirm: bool = Query(False, description="Must be true to actually clear data"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.delete")),
):
    """
    Permanently delete ALL calls, SIP events, test runs, and capture file records.
    Use this between test sessions so old captures don't mix with new ones.
    Requires confirm=true to actually execute (safety guard against accidental calls).
    """
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Pass confirm=true to permanently clear all call data.",
        )

    calls_count = (await db.execute(select(func.count(Call.id)))).scalar() or 0
    events_count = (await db.execute(select(func.count(SIPEvent.id)))).scalar() or 0
    tests_count = (await db.execute(select(func.count(TestRun.id)))).scalar() or 0
    files_count = (await db.execute(select(func.count(CaptureFile.id)))).scalar() or 0
    rtp_count = (await db.execute(select(func.count(RTPStream.id)))).scalar() or 0

    # Delete children first (SIPEvent/TestRun/RTPStream reference Call; Call references CaptureFile).
    await db.execute(delete(SIPEvent))
    await db.execute(delete(RTPStream))
    await db.execute(delete(TestRun))
    await db.execute(delete(Call))
    await db.execute(delete(CaptureFile))
    await db.commit()

    # Remove reconstructed recordings too (only after the DB commit succeeded).
    audio_removed = remove_all_audio()
    await audit.record(db, user, "calls.clear_all", request=request, detail=f"{calls_count} calls")

    return {
        "status": "ok",
        "message": "All call data cleared.",
        "deleted": {
            "audio_files": audio_removed,
            "calls": calls_count,
            "events": events_count,
            "rtp_streams": rtp_count,
            "test_runs": tests_count,
            "capture_files": files_count,
        },
    }


async def _accessible_call(db: AsyncSession, call_id: int, user: User) -> Call:
    """Fetch a call the user may see. Hidden calls look exactly like missing ones (404)."""
    call = (await db.execute(select(Call).where(Call.id == call_id))).scalar_one_or_none()
    if not call or not can_access_call(user, call):
        raise HTTPException(status_code=404, detail="Call not found")
    return call


@router.get("/{call_id}", response_model=CallDetailSchema)
async def get_call(call_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(require("calls.view_all", "calls.view_own"))):
    """Get a single call with all SIP events."""
    call = await _accessible_call(db, call_id, user)

    events_result = await db.execute(
        select(SIPEvent)
        .where(SIPEvent.call_id == call.id)
        .order_by(SIPEvent.timestamp)
    )
    events = events_result.scalars().all()

    # IMPORTANT: do not assign to `call.events` directly. Call.events is a
    # SQLAlchemy ORM relationship; assigning to it triggers the ORM's
    # collection-tracking machinery, which first lazy-loads the EXISTING
    # relationship value (to compute what changed) before overwriting it.
    # That lazy load issues a synchronous query that can run outside the
    # async greenlet context, causing:
    #   sqlalchemy.exc.MissingGreenlet: greenlet_spawn has not been called
    # Building the Pydantic response directly from the already-fetched data
    # avoids touching the ORM relationship at all.
    return CallDetailSchema(
        **CallSchema.model_validate(call).model_dump(),
        events=[SIPEventSchema.model_validate(e) for e in events],
    )


@router.get("/{call_id}/events", response_model=list[SIPEventSchema])
async def get_call_events(call_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(require("calls.view_all", "calls.view_own"))):
    """Get all SIP events for a call."""
    await _accessible_call(db, call_id, user)
    result = await db.execute(
        select(SIPEvent)
        .where(SIPEvent.call_id == call_id)
        .order_by(SIPEvent.timestamp)
    )
    return result.scalars().all()


@router.get("/{call_id}/media", response_model=list[RTPStreamSchema])
async def get_call_media(call_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(require("calls.view_all", "calls.view_own"))):
    """
    Get RTP media quality metrics for a call.
    Returns an empty list for MISSED/REJECTED/CANCELLED calls,
    or for captures that don't include RTP alongside SIP signaling.
    A missing call and a call the user may not see both return [] (as before for missing calls).
    """
    call = (await db.execute(select(Call).where(Call.id == call_id))).scalar_one_or_none()
    if call is None or not can_access_call(user, call):
        return []
    result = await db.execute(
        select(RTPStream).where(RTPStream.call_id == call_id)
    )
    return result.scalars().all()


@router.get("/{call_id}/audio")
async def get_call_audio(
    request: Request,
    call_id: int,
    download: bool = Query(False, description="Send as an attachment instead of inline"),
    range: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("recordings.play", "recordings.download")),
):
    """
    Stream the reconstructed call audio (stereo WAV: caller left, callee right),
    with Range support so browser players can seek.
    404 when audio was not saved (SAVE_CALL_AUDIO off, non-G.711 codec, no RTP).
    """
    call = await _accessible_call(db, call_id, user)
    if download and not has_permission(user, "recordings.download"):
        raise HTTPException(status_code=403, detail="You do not have permission to download recordings")
    if not download and not has_permission(user, "recordings.play"):
        raise HTTPException(status_code=403, detail="You do not have permission to play recordings")

    path = resolve_audio_path(call.audio_path)
    if not path:
        raise HTTPException(status_code=404, detail="No audio available for this call")

    # Browsers fetch one recording in many Range requests; log a play once (when it starts).
    starts_playback = not range or range.replace(" ", "").startswith("bytes=0-")
    if download:
        await audit.record(db, user, "recording.download", call_id=call.id, request=request)
    elif starts_playback:
        await audit.record(db, user, "recording.play", call_id=call.id, request=request)

    return build_audio_response(path, os.path.basename(path), range, download)


@router.delete("/{call_id}")
async def delete_call(request: Request, call_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require("calls.delete"))):
    """Delete a call, its events and its saved audio."""
    result = await db.execute(select(Call).where(Call.id == call_id))
    call = result.scalar_one_or_none()
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    audio_path = call.audio_path
    await db.delete(call)
    await db.flush()
    remove_audio_files([audio_path])
    await audit.record(db, user, "call.delete", call_id=call_id, request=request)
    return {"deleted": call_id}
