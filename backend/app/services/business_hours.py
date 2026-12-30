"""Business hours: which calls came in outside the working week. Calls are stored as naive UTC."""
from datetime import datetime, timezone, time as dtime
from typing import Optional
from zoneinfo import ZoneInfo

from app.services.app_settings import get, WEEKDAYS

DEFAULT_DAYS = "mon,tue,wed,thu,fri"


def _clock(value: str, fallback: dtime) -> dtime:
    try:
        h, m = value.split(":")
        return dtime(int(h), int(m))
    except (ValueError, AttributeError):
        return fallback


def load() -> Optional[dict]:
    """Current business-hours rules, or None while the feature is off."""
    if str(get("BUSINESS_HOURS_ENABLED", "false")).lower() != "true":
        return None
    try:
        tz = ZoneInfo(get("BUSINESS_TIMEZONE", "") or get("REPORT_TIMEZONE", "") or "UTC")
    except Exception:
        tz = ZoneInfo("UTC")
    days = {d for d in (get("BUSINESS_DAYS", DEFAULT_DAYS) or DEFAULT_DAYS).split(",") if d in WEEKDAYS}
    return {
        "tz": tz,
        "days": {WEEKDAYS.index(d) for d in days},
        "start": _clock(get("BUSINESS_START", "09:00"), dtime(9, 0)),
        "end": _clock(get("BUSINESS_END", "17:00"), dtime(17, 0)),
    }


def is_after_hours(start: Optional[datetime], rules: Optional[dict] = None) -> bool:
    """True when a call that started at `start` (naive UTC) fell outside business hours."""
    rules = rules if rules is not None else load()
    if rules is None or start is None:
        return False
    local = start.replace(tzinfo=timezone.utc).astimezone(rules["tz"])
    if local.weekday() not in rules["days"]:
        return True
    t = local.time()
    s, e = rules["start"], rules["end"]
    inside = s <= t < e if s < e else (t >= s or t < e)     # an overnight shift wraps past midnight
    return not inside
