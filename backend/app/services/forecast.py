"""
Early warnings: things that are about to become a problem, before anyone calls to say so.

  capacity       a disk will fill up soon (from how fast free space has been falling), or is nearly full now
  volume         calls in the last hour are far below, or far above, what is normal for this weekday and hour
  quality_trend  call quality (estimated from loss and jitter) has been getting worse over the last day

They raise ordinary alerts (same list, same notifications, and a "recovered" message when they clear).
Switch them off with PREDICTIVE_ALERTS_ENABLED. All of the arithmetic is in small pure functions.
"""
import logging
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.capture.status import read_status
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.models.department import Department
from app.models.metric_sample import MetricSample
from app.models.rtp_stream import RTPStream
from app.services.app_settings import get as cfg
from app.services.quality import estimate_mos

logger = logging.getLogger(__name__)

SAMPLE_EVERY = timedelta(minutes=55)
KEEP_SAMPLES = timedelta(days=60)
TREND_WINDOW = timedelta(days=7)
MIN_SPAN = timedelta(hours=12)
MIN_SAMPLES = 6
WARN_DAYS, CRIT_DAYS = 14.0, 3.0
WARN_FREE_PCT, CRIT_FREE_PCT = 10.0, 5.0
VOLUME_MIN_BASELINE = 10          # calls per hour below which "normal" is too small to judge
VOLUME_LOW_RATIO, VOLUME_HIGH_RATIO, VOLUME_HIGH_MIN = 0.3, 3.0, 50
QUALITY_MIN_DROP = 0.3
_last_run: dict[str, float] = {}


def enabled() -> bool:
    return (cfg("PREDICTIVE_ALERTS_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── pure arithmetic ───────────────────────────────────────────────────────────

def days_until_full(samples: list[tuple[datetime, int, int]]) -> Optional[tuple[float, float]]:
    """(days left, bytes lost per day) from (time, free, total) samples, or None when there is no clear downward trend.
    Only samples since space was last freed are used, so clean-ups do not hide the trend."""
    if not samples:
        return None
    samples = sorted(samples)
    start = 0
    for i in range(1, len(samples)):
        if samples[i][1] - samples[i - 1][1] > 0.02 * max(samples[i][2], 1):      # free space jumped up: something was deleted
            start = i
    pts = samples[start:]
    if len(pts) < MIN_SAMPLES or pts[-1][0] - pts[0][0] < MIN_SPAN:
        return None
    t0 = pts[0][0]
    xs = [(t - t0).total_seconds() / 86400 for t, _, _ in pts]
    ys = [float(f) for _, f, _ in pts]
    n = len(pts)
    mx, my = sum(xs) / n, sum(ys) / n
    var = sum((x - mx) ** 2 for x in xs)
    if var == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var            # bytes per day
    if slope >= 0:
        return None
    return max(pts[-1][1], 0) / -slope, -slope


def disk_level(free: int, total: int, days_left: Optional[float]) -> Optional[str]:
    pct = 100.0 * free / total if total else 100.0
    if pct < CRIT_FREE_PCT or (days_left is not None and days_left < CRIT_DAYS):
        return "critical"
    if pct < WARN_FREE_PCT or (days_left is not None and days_left < WARN_DAYS):
        return "warning"
    return None


def volume_level(actual: int, history: list[int]) -> Optional[tuple[str, float]]:
    """("low"|"high", usual) when the last hour's calls are far from the usual for that hour of the week."""
    if len(history) < 3:
        return None
    usual = sum(history) / len(history)
    if usual < VOLUME_MIN_BASELINE:
        return None
    if actual < VOLUME_LOW_RATIO * usual:
        return "low", usual
    if actual >= VOLUME_HIGH_MIN and actual > VOLUME_HIGH_RATIO * usual:
        return "high", usual
    return None


def quality_drop(recent_mos: Optional[float], base_mos: Optional[float]) -> Optional[float]:
    if recent_mos is None or base_mos is None:
        return None
    drop = base_mos - recent_mos
    return drop if drop >= QUALITY_MIN_DROP else None


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


# ── measurements ──────────────────────────────────────────────────────────────

def disk_targets() -> dict[str, str]:
    """Label -> folder, one per physical disk: the data folder, and recordings if they live elsewhere."""
    data = os.getenv("DATA_DIR", "./data")
    targets = {"data": data}
    rec = os.getenv("RECORDINGS_DIR")
    try:
        if rec and os.path.exists(rec) and os.stat(rec).st_dev != os.stat(data).st_dev:
            targets["recordings"] = rec
    except OSError:
        pass
    return targets


def read_disk(path: str) -> Optional[tuple[int, int]]:
    try:
        u = shutil.disk_usage(path)
        return u.free, u.total
    except OSError:
        return None


async def sample_disks(session_factory: async_sessionmaker, now: Optional[datetime] = None) -> None:
    now = now or _now()
    async with session_factory() as db:
        for label, path in disk_targets().items():
            name = f"disk:{label}"
            last = (await db.execute(select(func.max(MetricSample.ts)).where(MetricSample.name == name))).scalar_one()
            reading = read_disk(path)
            if reading and (last is None or now - last >= SAMPLE_EVERY):
                db.add(MetricSample(ts=now, name=name, free=reading[0], total=reading[1]))
        await db.execute(delete(MetricSample).where(MetricSample.ts < now - KEEP_SAMPLES))
        await db.commit()


async def disk_report(db, now: Optional[datetime] = None) -> list[dict]:
    now = now or _now()
    out = []
    for label, path in disk_targets().items():
        reading = read_disk(path)
        if reading is None:
            continue
        rows = (await db.execute(select(MetricSample.ts, MetricSample.free, MetricSample.total).where(
            MetricSample.name == f"disk:{label}", MetricSample.ts >= now - TREND_WINDOW))).all()
        trend = days_until_full([(r.ts, r.free, r.total) for r in rows])
        free, total = reading
        out.append({"label": label, "free": free, "total": total,
                    "days_left": round(trend[0], 1) if trend else None,
                    "per_day": int(trend[1]) if trend else None,
                    "level": disk_level(free, total, trend[0] if trend else None)})
    return out


async def volume_report(db, now: Optional[datetime] = None) -> Optional[dict]:
    """Live calls in the last full hour against the same hour of the week over up to four previous weeks."""
    now = now or _now()
    hour = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)

    async def calls_in(start: datetime) -> int:
        return (await db.execute(select(func.count()).select_from(Call).where(
            Call.source == "live", Call.start_time >= start, Call.start_time < start + timedelta(hours=1)))).scalar_one()

    history = [await calls_in(hour - timedelta(weeks=w)) for w in range(1, 5)]
    first = (await db.execute(select(func.min(Call.start_time)).where(Call.source == "live"))).scalar_one()
    weeks_of_data = [w for w in range(1, 5) if first is not None and hour - timedelta(weeks=w) >= first.replace(minute=0, second=0, microsecond=0)]
    history = [history[w - 1] for w in weeks_of_data]
    actual = await calls_in(hour)
    flag = volume_level(actual, history)
    return {"hour": hour.isoformat(), "calls": actual, "usual": round(sum(history) / len(history), 1) if len(history) >= 3 else None,
            "level": flag[0] if flag else None}


async def _avg_quality(db, start: datetime, end: datetime, extensions: Optional[list[str]]) -> tuple[int, Optional[float]]:
    q = (select(func.count(RTPStream.id), func.avg(RTPStream.packet_loss_pct), func.avg(RTPStream.jitter_ms))
         .join(Call, Call.id == RTPStream.call_id)
         .where(Call.source == "live", Call.start_time >= start, Call.start_time < end, RTPStream.packet_count > 0))
    if extensions is not None:
        q = q.where(or_(Call.caller.in_(extensions), Call.called.in_(extensions)))
    n, loss, jitter = (await db.execute(q)).one()
    return n, (estimate_mos(loss or 0.0, jitter or 0.0) if n else None)


async def quality_report(db, extensions: Optional[list[str]], now: Optional[datetime] = None) -> dict:
    now = now or _now()
    n_recent, recent = await _avg_quality(db, now - timedelta(hours=24), now, extensions)
    n_base, base = await _avg_quality(db, now - timedelta(days=8), now - timedelta(hours=24), extensions)
    enough = n_recent >= 40 and n_base >= 100
    return {"recent": recent, "base": base, "drop": quality_drop(recent, base) if enough else None}


# ── turning them into alerts ─────────────────────────────────────────────────

async def _sync(db, kind: str, topic: str, active: bool, severity: str = "warning", title: str = "", detail: str = "") -> None:
    """One open alert per kind and topic: opened when the condition starts, resolved when it ends."""
    prefix = f"{kind}:{topic}:"
    open_alert = (await db.execute(select(Alert).where(
        Alert.kind == kind, Alert.dedupe_key.like(prefix + "%"), Alert.resolved_at.is_(None)))).scalars().first()
    if active and open_alert is None:
        db.add(Alert(kind=kind, severity=severity, title=title, detail=detail, dedupe_key=prefix + _now().isoformat()))
    elif active and open_alert is not None:
        open_alert.detail = detail                                    # keep the numbers current
        if severity == "critical" and open_alert.severity != "critical":
            open_alert.severity, open_alert.title = severity, title
    elif not active and open_alert is not None:
        open_alert.resolved_at = _now()
    await db.commit()


def _due(name: str, seconds: float) -> bool:
    if time.monotonic() - _last_run.get(name, -1e12) < seconds:
        return False
    _last_run[name] = time.monotonic()
    return True


async def evaluate_forecast(session_factory: async_sessionmaker) -> None:
    if not enabled():
        return
    await sample_disks(session_factory)
    async with session_factory() as db:
        for d in await disk_report(db):
            days = f", about {d['days_left']:.0f} days left at the current pace" if d["days_left"] is not None else ""
            await _sync(db, "capacity", d["label"], d["level"] is not None, d["level"] or "warning",
                        f"Disk filling up: {d['label']}",
                        f"{fmt_bytes(d['free'])} free of {fmt_bytes(d['total'])}{days}. Free space or raise the retention limits in Settings.")

    if _due("volume", 600):
        state = read_status().get("state")
        async with session_factory() as db:
            v = await volume_report(db)
            if v is not None:
                usual = v["usual"] or 0
                # While the capture is down its own alert already explains the silence, so only judge "low" when it runs
                low = v["level"] == "low" and state == "running"
                await _sync(db, "volume", "low", low, "critical" if v["calls"] == 0 else "warning", "Fewer calls than usual",
                            f"{v['calls']} calls in the last hour; usually about {usual:.0f} at this time of the week. Check the phone system and the mirror port.")
                await _sync(db, "volume", "high", v["level"] == "high", "warning", "More calls than usual",
                            f"{v['calls']} calls in the last hour; usually about {usual:.0f} at this time of the week. Check for a call flood or a misbehaving system.")

    if _due("quality", 1800):
        async with session_factory() as db:
            groups: list[tuple[str, str, Optional[list[str]]]] = [("all", "all calls", None)]
            for dep in (await db.execute(select(Department).order_by(Department.name))).scalars():
                if dep.extension_list:
                    groups.append((f"dept{dep.id}", dep.name, dep.extension_list))
            for topic, label, exts in groups:
                r = await quality_report(db, exts)
                await _sync(db, "quality_trend", topic, r["drop"] is not None, "warning", f"Call quality is getting worse: {label}",
                            f"Estimated MOS {r['recent']:.1f} over the last day, down from {r['base']:.1f} over the week before." if r["drop"] is not None else "")
