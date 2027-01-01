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
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import selectinload

from app.capture.status import read_status
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.models.department import Department
from app.services.app_settings import get as cfg
from app.services.forecast import evaluate_forecast
from app.services.notifications import deliver_pending, refresh_all
from app.services.quality import call_mos

logger = logging.getLogger(__name__)


def _num(name: str, default: float) -> float:
    try:
        return float(cfg(name) or default)
    except ValueError:
        return default


def alerts_enabled() -> bool:
    return (cfg("ALERTS_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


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


_LABEL_CHARS = re.compile(r"[^\w .@+*#-]")


def _clean(text: Optional[str], limit: int = 40) -> str:
    """Caller and callee come from SIP headers, i.e. from the network: keep them short and plain."""
    return _LABEL_CHARS.sub("", text or "?")[:limit] or "?"


def alerts_interval() -> float:
    """Seconds between checks; a typo falls back to 60 and anything below 5 is raised to 5."""
    return max(5.0, _num("ALERT_INTERVAL_SECONDS", 60))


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
        # Copy what the rules need into plain values first: a rolled-back write (two workers
        # raising the same alert) expires ORM objects, and later calls must not trip over that.
        depts = (await db.execute(select(Department))).scalars().all()
        by_ext = {e: d for d in depts for e in d.extension_list}

        def limits(c):
            d = by_ext.get(c.called) or by_ext.get(c.caller)      # the department of whoever was rung, else of the caller
            if d is None:
                return warn, crit, min_talk, ""
            return (d.mos_warn if d.mos_warn is not None else warn,
                    d.mos_crit if d.mos_crit is not None else crit,
                    d.one_way_min_seconds if d.one_way_min_seconds is not None else min_talk,
                    f" [{_clean(d.name)}]")

        facts = [{
            "limits": limits(c),
            "id": c.id, "stamp": int(c.start_time.timestamp()) if c.start_time else 0, "label": f"{_clean(c.caller)} → {_clean(c.called)}",
            "talk": c.talk_duration or 0,
            "one_way": any(s.is_one_way for s in c.rtp_streams),
            "mos": call_mos(c.rtp_streams),
        } for c in calls]

        for f in facts:
            lim_warn, lim_crit, lim_talk, tag = f["limits"]
            if f["one_way"] and f["talk"] >= lim_talk:
                created += await _raise(
                    db, kind="one_way_audio", severity="critical", call_id=f["id"],
                    title=f"One-way audio: {f['label']}{tag}",
                    detail="Only one direction carried audio during the call.",
                    dedupe_key=f"one_way:{f['id']}:{f['stamp']}")
            if f["mos"] is not None and f["mos"] < lim_warn:
                created += await _raise(
                    db, kind="poor_quality", severity="critical" if f["mos"] < lim_crit else "warning",
                    call_id=f["id"], mos=f["mos"], title=f"Poor call quality: {f['label']}{tag}",
                    detail=f"Estimated MOS {f['mos']:.1f} (loss and jitter on the RTP stream).",
                    dedupe_key=f"quality:{f['id']}:{f['stamp']}")
    return created


async def evaluate_capture(session_factory: async_sessionmaker) -> None:
    status = read_status()
    state = status.get("state")
    # A running service that also carries an old error text is healthy; only stale or
    # a service that reports an error and is not running counts as a problem.
    problem = state == "stale" or (bool(status.get("error")) and state != "running")
    async with session_factory() as db:
        open_alert = (await db.execute(
            select(Alert).where(Alert.kind == "capture_down", Alert.resolved_at.is_(None))
        )).scalars().first()
        if problem and not open_alert and state != "not_configured":
            reason = _clean(status.get("error"), 200) if status.get("error") else "The capture service stopped reporting."
            db.add(Alert(
                kind="capture_down", severity="critical", title="Live capture is down",
                detail=reason, dedupe_key=f"capture_down:{_now().isoformat()}",
            ))
            await db.commit()
        elif open_alert and not problem:
            # Back up, deliberately stopped or switched off: either way it is no longer an outage
            open_alert.resolved_at = _now()
            await db.commit()


async def alerts_loop(session_factory: async_sessionmaker, interval_seconds: float = 60.0) -> None:
    """Evaluate now and then every interval. Each stage is isolated: one failing never skips the others."""
    stages = (("call rules", evaluate_calls), ("capture health", evaluate_capture), ("forecasts", evaluate_forecast), ("notifications", deliver_pending))
    while True:
        await refresh_all(session_factory)           # settings can be changed in the app at any time
        if not alerts_enabled():
            await asyncio.sleep(interval_seconds)
            continue
        for name, stage in stages:
            try:
                await stage(session_factory)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Alert stage '%s' failed; the other stages still run, retrying next cycle", name)
        await asyncio.sleep(interval_seconds)
