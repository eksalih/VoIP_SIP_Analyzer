"""
Alert evaluation (beta).

A background loop in the backend looks at finished *live* calls and at the capture
service's health, and raises alerts:

  poor_quality   estimated MOS below ALERT_MOS_WARN (warning) or ALERT_MOS_CRIT (critical)
  one_way_audio  an answered call with talk time of at least ALERT_ONE_WAY_MIN_SECONDS where
                 only one direction carried audio
  capture_down   the capture service stopped reporting or cannot start (resolved on recovery)

Uploaded PCAPs never alert: they are history, not something to act on. Each problem alerts
once (dedupe_key), and calls are only considered for ALERT_LOOKBACK_HOURS after they end, so
turning alerts on never floods you with old calls.

  ALERTS_ENABLED (default true), ALERT_INTERVAL_SECONDS (60), ALERT_MOS_WARN (3.6),
  ALERT_MOS_CRIT (3.1), ALERT_ONE_WAY_MIN_SECONDS (5), ALERT_LOOKBACK_HOURS (6)
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import selectinload

from app.capture.status import read_status
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.services.notifications import deliver_pending
from app.services.quality import call_mos

logger = logging.getLogger(__name__)


def _num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def alerts_enabled() -> bool:
    return os.getenv("ALERTS_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _raise(db, *, kind, severity, title, detail, dedupe_key, call_id=None, mos=None) -> bool:
    """Create an alert unless this exact problem already has one. Returns True if created."""
    exists = (await db.execute(select(Alert.id).where(Alert.dedupe_key == dedupe_key))).first()
    if exists:
        return False
    db.add(Alert(kind=kind, severity=severity, title=title, detail=detail,
                 dedupe_key=dedupe_key, call_id=call_id, mos=mos))
    try:
        await db.commit()
        return True
    except IntegrityError:           # another worker raised it first
        await db.rollback()
        return False


async def evaluate_calls(session_factory: async_sessionmaker) -> int:
    warn, crit = _num("ALERT_MOS_WARN", 3.6), _num("ALERT_MOS_CRIT", 3.1)
    min_talk = _num("ALERT_ONE_WAY_MIN_SECONDS", 5)
    since = _now() - timedelta(hours=_num("ALERT_LOOKBACK_HOURS", 6))
    created = 0
    async with session_factory() as db:
        calls = (await db.execute(
            select(Call).options(selectinload(Call.rtp_streams))
            .where(Call.source == "live", Call.status == CallStatus.ANSWERED, Call.start_time >= since)
        )).scalars().all()
        for c in calls:
            label = f"{c.caller or '?'} → {c.called or '?'}"
            if any(s.is_one_way for s in c.rtp_streams) and (c.talk_duration or 0) >= min_talk:
                created += await _raise(
                    db, kind="one_way_audio", severity="critical", call_id=c.id,
                    title=f"One-way audio: {label}",
                    detail="Only one direction carried audio during the call.",
                    dedupe_key=f"one_way:{c.id}")
            mos = call_mos(c.rtp_streams)
            if mos is not None and mos < warn:
                created += await _raise(
                    db, kind="poor_quality", severity="critical" if mos < crit else "warning",
                    call_id=c.id, mos=mos, title=f"Poor call quality: {label}",
                    detail=f"Estimated MOS {mos:.1f} (loss and jitter on the RTP stream).",
                    dedupe_key=f"quality:{c.id}")
    return created


async def evaluate_capture(session_factory: async_sessionmaker) -> None:
    status = read_status()
    state = status.get("state")
    problem = state == "stale" or bool(status.get("error"))
    async with session_factory() as db:
        open_alert = (await db.execute(
            select(Alert).where(Alert.kind == "capture_down", Alert.resolved_at.is_(None))
        )).scalars().first()
        if problem and not open_alert and state != "not_configured":
            reason = status.get("error") or "The capture service stopped reporting."
            db.add(Alert(
                kind="capture_down", severity="critical", title="Live capture is down",
                detail=reason, dedupe_key=f"capture_down:{_now().isoformat()}",
            ))
            await db.commit()
        elif state == "running" and open_alert:
            open_alert.resolved_at = _now()
            await db.commit()


async def alerts_loop(session_factory: async_sessionmaker, interval_seconds: float = 60.0) -> None:
    """Evaluate now and then every interval; a failure never stops the loop."""
    while True:
        try:
            await evaluate_calls(session_factory)
            await evaluate_capture(session_factory)
            await deliver_pending(session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Alert evaluation failed; will retry next cycle")
        await asyncio.sleep(interval_seconds)
