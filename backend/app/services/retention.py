"""
Retention.

Recordings (v2.3.0) and, optionally, the call history itself and the audit log.

Only the audio is removed. The call record, SIP events and quality metrics stay,
so history and analytics are unaffected; the call simply shows no recording.

  RECORDINGS_RETENTION_DAYS  delete recordings older than this (default 180, 0 = keep forever)
  RECORDINGS_MAX_GB          if the recordings exceed this size, delete the oldest first
                             until they fit (default 0 = no size limit)
  CALLS_RETENTION_DAYS       delete whole calls (with their SIP events, streams, alerts and recording)
                             older than this (default 0 = keep forever, at least 7 when on)
  AUDIT_RETENTION_DAYS       delete audit log entries older than this (default 0 = keep forever, at least 30)
"""
import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.alert import Alert
from app.models.audit_log import AuditLog
from app.models.call import Call, CallStatus
from app.models.followup import FollowupDone
from app.models.rtp_stream import RTPStream
from app.models.sip_event import SIPEvent
from app.models.test_run import TestRun
from app.services.app_settings import get as cfg, refresh as refresh_settings
from app.services.audio_storage import remove_audio_files, resolve_audio_path

logger = logging.getLogger(__name__)


@dataclass
class RetentionResult:
    expired: int = 0       # removed because of age
    over_limit: int = 0    # removed because of the size cap
    freed_bytes: int = 0

    @property
    def removed(self) -> int:
        return self.expired + self.over_limit


def retention_settings() -> tuple[int, float]:
    def num(name, default):
        try:
            return float(cfg(name) or default)
        except ValueError:
            logger.warning(f"Invalid {name}; using {default}")
            return float(default)

    return int(num("RECORDINGS_RETENTION_DAYS", 180)), num("RECORDINGS_MAX_GB", 0)


def _when(call: Call) -> datetime:
    return call.start_time or call.created_at or datetime.utcnow()


async def run_retention(
    session_factory: async_sessionmaker,
    days: Optional[int] = None,
    max_gb: Optional[float] = None,
    now: Optional[datetime] = None,
) -> RetentionResult:
    if days is None or max_gb is None:
        env_days, env_gb = retention_settings()
        days = env_days if days is None else days
        max_gb = env_gb if max_gb is None else max_gb
    now = now or datetime.utcnow()
    result = RetentionResult()

    async with session_factory() as db:
        calls = (await db.execute(
            select(Call).where(Call.audio_path.is_not(None), Call.status != CallStatus.IN_PROGRESS)
        )).scalars().all()
        calls.sort(key=_when)  # oldest first

        sizes: dict[int, int] = {}
        for c in calls:
            path = resolve_audio_path(c.audio_path)
            sizes[c.id] = os.path.getsize(path) if path else 0

        def drop(call: Call) -> None:
            remove_audio_files([call.audio_path])
            result.freed_bytes += sizes.get(call.id, 0)
            sizes[call.id] = 0
            call.audio_path = call.audio_codec = call.audio_duration = None

        remaining = []
        cutoff = now - timedelta(days=days) if days and days > 0 else None
        for c in calls:
            if cutoff and _when(c) < cutoff:
                drop(c)
                result.expired += 1
            else:
                remaining.append(c)

        if max_gb and max_gb > 0:
            limit = int(max_gb * 1024 ** 3)
            total = sum(sizes[c.id] for c in remaining)
            for c in remaining:
                if total <= limit:
                    break
                total -= sizes[c.id]
                drop(c)
                result.over_limit += 1

        await db.commit()

    if result.removed:
        logger.info(
            f"Retention removed {result.removed} recording(s) "
            f"({result.expired} expired, {result.over_limit} over size limit), "
            f"freed {result.freed_bytes / 1024 ** 2:.1f} MB"
        )
    return result


BATCH = 500
MAX_BATCHES = 40          # at most ~20,000 calls per run, so one run never holds the database for long


@dataclass
class DataRetentionResult:
    calls: int = 0
    audit: int = 0
    alerts: int = 0


def _days(name: str, minimum: int) -> int:
    try:
        d = int(float(cfg(name) or 0))
    except ValueError:
        return 0
    return max(d, minimum) if d > 0 else 0


async def run_data_retention(session_factory: async_sessionmaker, now: Optional[datetime] = None) -> DataRetentionResult:
    """Delete old calls (and everything hanging off them) and old audit entries, if those limits are set."""
    now = now or datetime.utcnow()
    result = DataRetentionResult()
    call_days, audit_days = _days("CALLS_RETENTION_DAYS", 7), _days("AUDIT_RETENTION_DAYS", 30)

    if call_days:
        cutoff = now - timedelta(days=call_days)
        for _ in range(MAX_BATCHES):
            async with session_factory() as db:
                rows = (await db.execute(
                    select(Call.id, Call.call_id, Call.audio_path)
                    .where(Call.start_time < cutoff, Call.status != CallStatus.IN_PROGRESS)
                    .order_by(Call.start_time).limit(BATCH)
                )).all()
                if not rows:
                    break
                ids = [r.id for r in rows]
                remove_audio_files([r.audio_path for r in rows if r.audio_path])
                for model in (SIPEvent, RTPStream, TestRun):
                    await db.execute(delete(model).where(model.call_id.in_(ids)))
                result.alerts += (await db.execute(delete(Alert).where(Alert.call_id.in_(ids)))).rowcount or 0
                await db.execute(delete(FollowupDone).where(FollowupDone.call_id.in_([r.call_id for r in rows])))
                await db.execute(delete(Call).where(Call.id.in_(ids)))
                await db.commit()
                result.calls += len(ids)
        async with session_factory() as db:          # alerts not tied to a call (capture down, capacity) age out too
            result.alerts += (await db.execute(delete(Alert).where(Alert.created_at < cutoff, Alert.call_id.is_(None)))).rowcount or 0
            await db.commit()

    if audit_days:
        async with session_factory() as db:
            result.audit = (await db.execute(delete(AuditLog).where(AuditLog.timestamp < now - timedelta(days=audit_days)))).rowcount or 0
            await db.commit()

    if result.calls or result.audit:
        logger.info("Data retention removed %d call(s), %d alert(s), %d audit entr%s",
                    result.calls, result.alerts, result.audit, "y" if result.audit == 1 else "ies")
    return result


async def retention_loop(session_factory: async_sessionmaker, interval_seconds: float = 3600.0) -> None:
    """Run retention now and then every `interval_seconds`; a failure never stops the loop."""
    while True:
        try:
            await refresh_settings(session_factory)       # retention limits can be changed in the app
            await run_retention(session_factory)
            await run_data_retention(session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Retention run failed; will retry next cycle")
        await asyncio.sleep(interval_seconds)
