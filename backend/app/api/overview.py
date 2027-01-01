"""
Overview dashboard data (beta).

One call returns everything the Overview page shows for a rolling window ending now:
totals by outcome, calls per hour, the busiest and most-missed extensions and the
recordings kept. Everything is scoped by the same rule as the call list, so a normal
user only ever sees numbers for calls involving their own extensions.
"""
import asyncio
import logging
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi.responses import Response

from app.services.overview_export import build_csv, build_pdf

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.call import Call, CallStatus
from app.models.extension_name import ExtensionName
from app.models.user import User
from app.services import business_hours
from app.services.audio_storage import resolve_audio_path
from app.services.permissions import call_scope, has_permission

logger = logging.getLogger(__name__)
router = APIRouter()

FINISHED = (
    CallStatus.ANSWERED, CallStatus.MISSED, CallStatus.REJECTED,
    CallStatus.FAILED, CallStatus.CANCELLED,
)


def _utc_now() -> datetime:
    """Call times are stored as naive UTC, so compare against naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _recordings_size(paths: list[str]) -> tuple[int, int]:
    """(total bytes, number of recordings that could not be found or read)."""
    total = missing = 0
    for rel in paths:
        full = resolve_audio_path(rel)
        try:
            total += os.path.getsize(full) if full else 0
            missing += 0 if full else 1
        except OSError:
            missing += 1
    if missing:
        logger.warning("Overview: %s of %s recordings could not be read; disk usage is understated",
                       missing, len(paths))
    return total, missing


@router.get("")
async def overview(
    hours: int = Query(24, ge=1, le=72, description="Size of the rolling window, in hours"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.view_all", "calls.view_own")),
):
    result = await compute_overview(db, user, hours)
    result["previous"] = await _previous_period(db, user, hours)
    return result


@router.get("/outlook")
async def outlook(db: AsyncSession = Depends(get_db), user: User = Depends(require("calls.view_all"))):
    """Early warnings for the Overview: disks that are filling up. Empty when nothing needs attention."""
    from app.services import forecast
    if not forecast.enabled():
        return {"disks": []}
    disks = [d for d in await forecast.disk_report(db) if d["level"] or (d["days_left"] is not None and d["days_left"] < 60)]
    return {"disks": disks}


@router.get("/export")
async def export_overview(
    format: str = Query("csv", pattern="^(csv|pdf)$"),
    hours: int = Query(24, ge=1, le=72),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.view_all", "calls.view_own")),
):
    """The overview numbers as a CSV or PDF file. A normal user's file only covers their own extensions."""
    o = await compute_overview(db, user, hours)
    now = _utc_now()
    if format == "pdf":
        scope = "All monitored calls" if has_permission(user, "calls.view_all") else ("Calls for your departments" if user.is_dept_scoped else "Calls for your extensions")
        data, media = build_pdf(o, hours, now, scope), "application/pdf"
    else:
        data, media = build_csv(o, hours, now), "text/csv; charset=utf-8"
    name = f"magicalsip_overview_{now:%Y%m%d_%H%M%S}.{format}"
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


async def _previous_period(db: AsyncSession, user: Optional[User], hours: int) -> dict:
    """Totals for the window of the same length just before the current one, for trend arrows."""
    now = _utc_now()
    end = now - timedelta(hours=hours)
    q = (select(Call.status, func.count()).group_by(Call.status)
         .where(Call.start_time >= end - timedelta(hours=hours), Call.start_time < end))
    scope = None if user is None else call_scope(user)
    if scope is not None:
        q = q.where(scope)
    counts: Counter = Counter()
    for status, n in (await db.execute(q)).all():
        counts[status.value if hasattr(status, "value") else str(status)] += n
    finished = sum(counts[s.value] for s in FINISHED)
    return {
        "total": sum(counts.values()),
        "answered": counts["ANSWERED"],
        "missed": counts["MISSED"],
        "answer_rate": round(100 * counts["ANSWERED"] / finished, 1) if finished else None,
    }


async def compute_overview(db: AsyncSession, user: Optional[User], hours: int, *, hourly: bool = True) -> dict:
    """
    Numbers for the window ending now. `user` limits them to what that person may see;
    None means every call (used by scheduled reports). `hourly=False` skips the per-hour
    buckets, which a long window does not need.
    """
    now = _utc_now()
    since = now - timedelta(hours=hours)

    q = select(
        Call.status, Call.start_time, Call.caller, Call.called,
        Call.talk_duration, Call.audio_path,
    ).where(Call.start_time >= since, Call.start_time <= now + timedelta(minutes=5))
    scope = None if user is None else call_scope(user)
    if scope is not None:
        q = q.where(scope)
    rows = (await db.execute(q)).all()

    view_all = user is None or has_permission(user, "calls.view_all")
    own = set(user.visible_extensions) if not view_all else None

    by_status: Counter = Counter()
    per_hour: dict[datetime, Counter] = {}
    busy: Counter = Counter()
    missed: Counter = Counter()
    talk = []
    recordings = []

    rules = business_hours.load()
    after = 0
    for status, start, caller, called, talk_s, audio in rows:
        if rules is not None and business_hours.is_after_hours(start, rules):
            after += 1
        key = status.value if hasattr(status, "value") else str(status)
        by_status[key] += 1

        bucket = start.replace(minute=0, second=0, microsecond=0)
        per_hour.setdefault(bucket, Counter())[key] += 1

        # A normal user only gets rankings for their own extensions.
        for ext in {caller, called}:
            if ext and (own is None or ext in own):
                busy[ext] += 1
        if key == "MISSED" and called and (own is None or called in own):
            missed[called] += 1

        if key == "ANSWERED" and talk_s:
            talk.append(talk_s)
        if audio:
            recordings.append(audio)

    finished = sum(by_status[s.value] for s in FINISHED)
    answered = by_status["ANSWERED"]

    # One bucket per hour in the window (oldest first), including quiet hours.
    first = since.replace(minute=0, second=0, microsecond=0)
    hourly_rows = []
    for i in range(hours + 1 if hourly else 0):
        h = first + timedelta(hours=i)
        c = per_hour.get(h, Counter())
        hourly_rows.append({
            "hour": h.isoformat(),
            "total": sum(c.values()),
            "answered": c["ANSWERED"],
            "missed": c["MISSED"],
            "other": sum(c.values()) - c["ANSWERED"] - c["MISSED"],
        })

    wanted = {e for e, _ in busy.most_common(5)} | {e for e, _ in missed.most_common(5)}
    names = {}
    if wanted:
        names = dict((await db.execute(
            select(ExtensionName.extension, ExtensionName.name).where(ExtensionName.extension.in_(wanted)))).all())

    result = {
        "window_hours": hours,
        "generated_at": now.isoformat(),
        "total": len(rows),
        "answered": answered,
        "missed": by_status["MISSED"],
        "rejected": by_status["REJECTED"],
        "failed": by_status["FAILED"],
        "cancelled": by_status["CANCELLED"],
        "unknown": by_status["UNKNOWN"],
        "in_progress": by_status["IN_PROGRESS"],
        "answer_rate": round(100 * answered / finished, 1) if finished else None,
        "avg_talk_seconds": round(sum(talk) / len(talk), 1) if talk else None,
        "hourly": hourly_rows,
        "busiest_extensions": [{"extension": e, "name": names.get(e), "calls": n} for e, n in busy.most_common(5)],
        "most_missed_extensions": [{"extension": e, "name": names.get(e), "missed": n} for e, n in missed.most_common(5)],
        "recordings": {"count": len(recordings)},
        "after_hours": after if rules is not None else None,     # None while business hours are off
    }
    # Disk usage is only meaningful (and only shown) to people who can see every call.
    if view_all:
        size, missing = await asyncio.to_thread(_recordings_size, recordings)
        result["recordings"]["bytes"] = size
        if missing:
            result["recordings"]["missing"] = missing
    return result
