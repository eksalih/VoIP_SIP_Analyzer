"""
Scheduled summary (beta): a short plain-text report of the last day or week, sent through the
same webhook and email channels as alerts.

Off by default. REPORT_SCHEDULE=daily|weekly, REPORT_HOUR (0-23, default 8) in REPORT_TIMEZONE
(default UTC); weekly reports go out on Mondays. A report is sent once per day or week: the
period that was sent is remembered in DATA_DIR/report_state.json, so a restart does not repeat it.
"""
import asyncio
import json
import logging
import os
from app.services.overview_export import ext_label
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.overview import compute_overview
from app.models.alert import Alert
from app.services import channels, notifications
from app.services.app_settings import REPORT_SECTIONS, get as cfg

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3           # per report; a failing channel is not retried forever
RETRY_MINUTES = 15


def schedule() -> str:
    v = cfg("REPORT_SCHEDULE", "off").strip().lower()
    return v if v in ("daily", "weekly") else "off"


def report_hour() -> int:
    try:
        return min(23, max(0, int(cfg("REPORT_HOUR") or "8")))
    except ValueError:
        return 8


def report_tz() -> ZoneInfo:
    try:
        return ZoneInfo((cfg("REPORT_TIMEZONE", "UTC") or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("REPORT_TIMEZONE is not a known time zone; using UTC")
        return ZoneInfo("UTC")


def _duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "n/a"
    s = int(round(seconds))
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60}s"


def sections() -> list[str]:
    """Parts of the summary to include, in a fixed order. Empty or unset means all of them."""
    chosen = [x.strip() for x in (cfg("REPORT_SECTIONS") or "").split(",") if x.strip()]
    chosen = [x for x in REPORT_SECTIONS if x in chosen]
    return chosen or list(REPORT_SECTIONS)


def top_n() -> int:
    try:
        return min(5, max(1, int(cfg("REPORT_TOP_N") or "5")))
    except ValueError:
        return 5


def period_key(period: str, local_now: datetime) -> str:
    if period == "weekly":
        y, w, _ = local_now.isocalendar()
        return f"{y}-W{w:02d}"
    return local_now.date().isoformat()


def is_due(period: str, local_now: datetime, last_key: Optional[str]) -> bool:
    if period == "off" or local_now.hour < report_hour():
        return False
    if period == "weekly" and local_now.weekday() != 0:      # Monday
        return False
    return period_key(period, local_now) != last_key


async def build_report(session_factory: async_sessionmaker, period: str) -> tuple[str, str]:
    """(subject, body) for the last day or week. Covers every call on the system."""
    hours = 168 if period == "weekly" else 24
    async with session_factory() as db:
        o = await compute_overview(db, None, hours, hourly=False)
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
        raised = (await db.execute(
            select(Alert.severity, func.count()).where(Alert.created_at >= since).group_by(Alert.severity)
        )).all()
    label = "weekly" if period == "weekly" else "daily"
    span = "7 days" if period == "weekly" else "24 hours"
    subject = f"Magicalsip {label} summary"

    want = set(sections())
    n = top_n()
    lines = [f"Last {span}"]
    if "calls" in want or "answer_rate" in want or "talk_time" in want or "busiest" in want \
            or "most_missed" in want or "recordings" in want:
        if o["total"] == 0:
            lines.append("No calls were seen.")
        else:
            if "calls" in want:
                parts = [f"answered {o['answered']}", f"missed {o['missed']}"]
                for key in ("rejected", "failed", "cancelled"):
                    if o[key]:
                        parts.append(f"{key} {o[key]}")
                lines.append(f"Calls: {o['total']} ({', '.join(parts)})")
            if "answer_rate" in want and o["answer_rate"] is not None:
                lines.append(f"Answer rate: {o['answer_rate']}%")
            if "talk_time" in want and o["avg_talk_seconds"] is not None:
                lines.append(f"Average talk time: {_duration(o['avg_talk_seconds'])}")
            if "busiest" in want and o["busiest_extensions"]:
                lines.append("Busiest: " + ", ".join(f"{ext_label(e)} ({e['calls']})" for e in o["busiest_extensions"][:n]))
            if "most_missed" in want and o["most_missed_extensions"]:
                lines.append("Most missed: " + ", ".join(f"{ext_label(e)} ({e['missed']})" for e in o["most_missed_extensions"][:n]))
            if "recordings" in want and o["recordings"]["count"]:
                lines.append(f"Recordings: {o['recordings']['count']}")
    if "after_hours" in want and o.get("after_hours") is not None and o["total"]:
        lines.append(f"After hours: {o['after_hours']} of {o['total']} calls")
    if "alerts" in want:
        counts = {sev: c for sev, c in raised}
        total_alerts = sum(counts.values())
        if total_alerts:
            crit = counts.get("critical", 0)
            lines.append(f"Alerts raised: {total_alerts}" + (f" ({crit} critical)" if crit else ""))
        else:
            lines.append("No alerts were raised.")
    base = cfg("NOTIFY_BASE_URL", "").strip().rstrip("/")
    if base:
        lines.append(base)
    return subject, "\n".join(lines)


async def send_report(session_factory: async_sessionmaker, period: str) -> dict:
    """Build and send one report to every method set to receive it.
    Returns {configured, channels: {name: ok|failed}, errors: {name: message}}."""
    await notifications.refresh_all(session_factory)
    targets = channels.active("summary")
    if not targets:
        return {"configured": False, "channels": {}, "errors": {}}
    subject, body = await build_report(session_factory, period)
    note = Alert(id=0, kind="report", severity="info", title=subject, detail=body,
                 created_at=datetime.now(timezone.utc).replace(tzinfo=None))

    def payload(fmt: str) -> dict:
        p = notifications.build_webhook_payload(note, fmt=fmt)
        if "event" in p:                         # generic JSON webhook
            p["event"] = "report.summary"
        return p

    done, problems = await notifications.send_to_channels(subject, body, payload, targets, set())
    return {"configured": True,
            "channels": {c.name: ("ok" if c.key in done else "failed") for c in targets},
            "errors": problems}


# ── schedule state ──────────────────────────────────────────────────────────────

def _state_path() -> str:
    return os.path.join(os.getenv("DATA_DIR", "./data"), "report_state.json")


_fallback_state: dict = {}      # used when the state file cannot be written, so a send is not repeated every minute


def _load_state() -> dict:
    if _fallback_state:
        return dict(_fallback_state)
    try:
        with open(_state_path()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_state_path()) or ".", exist_ok=True)
        tmp = _state_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, _state_path())
        _fallback_state.clear()
    except OSError:
        logger.exception("Could not save the summary schedule state; keeping it in memory until the next restart")
        _fallback_state.clear()
        _fallback_state.update(state)


async def run_due_report(session_factory: async_sessionmaker, now: Optional[datetime] = None) -> Optional[dict]:
    """Send the report if one is due. Returns the send result, or None when nothing was due."""
    await notifications.refresh_all(session_factory)
    period = schedule()
    local_now = (now or datetime.now(timezone.utc)).astimezone(report_tz())
    state = _load_state()
    if not is_due(period, local_now, state.get("sent")):
        return None
    key = period_key(period, local_now)
    if state.get("attempt_key") != key:
        state.update(attempt_key=key, attempts=0, last_attempt=None)
    last = state.get("last_attempt")
    if last and (local_now.replace(tzinfo=None) - datetime.fromisoformat(last)) < timedelta(minutes=RETRY_MINUTES):
        return None
    result = await send_report(session_factory, period)
    state["attempts"] = state.get("attempts", 0) + 1
    state["last_attempt"] = local_now.replace(tzinfo=None).isoformat()
    delivered = any(v == "ok" for v in result["channels"].values())
    if delivered or not result["configured"] or state["attempts"] >= MAX_ATTEMPTS:
        if not delivered:
            logger.error("The %s summary could not be delivered after %s tries; it will not be retried",
                         period, state["attempts"])
        state["sent"] = key                      # done for this period
    else:
        logger.warning("The %s summary could not be delivered (try %s of %s)",
                       period, state["attempts"], MAX_ATTEMPTS)
    _save_state(state)
    return result


async def reports_loop(session_factory: async_sessionmaker, interval_seconds: float = 60.0) -> None:
    while True:
        try:
            await run_due_report(session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled summary failed")
        await asyncio.sleep(interval_seconds)
