"""
Settings an admin can change in the app (notifications, email and the scheduled summary).

Values live in the database under the same names the .env file used, so an existing
installation keeps working: a value saved in the app wins, otherwise the environment
variable is used, otherwise the default. Secrets are encrypted with a key derived from the
server's auth secret and are never sent back to the browser.

A small in-memory copy is kept so the (synchronous) notification code can read settings
cheaply. It is reloaded after every save and at the start of every alert and report cycle.
"""
import base64
import hashlib
import logging
import os
import re
from dataclasses import dataclass
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.app_setting import AppSetting
from app.services.security import _secret

logger = logging.getLogger(__name__)

REPORT_SECTIONS = ("calls", "answer_rate", "talk_time", "busiest", "most_missed", "recordings", "alerts", "after_hours")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Spec:
    kind: str                       # text | bool | int | float | choice | url | timezone | sections
    secret: bool = False
    choices: tuple = ()
    low: float = 0
    high: float = 0
    max_len: int = 300


SPECS: dict[str, Spec] = {
    # general
    "NOTIFY_BASE_URL": Spec("url"),                       # link back to Magicalsip added to messages
    "ALERTS_ENABLED": Spec("bool"),
    "ALERT_MOS_WARN": Spec("float", low=1, high=4.5),
    "ALERT_MOS_CRIT": Spec("float", low=1, high=4.5),
    "ALERT_ONE_WAY_MIN_SECONDS": Spec("int", low=1, high=300),
    "RECORDINGS_RETENTION_DAYS": Spec("int", low=0, high=3650),
    "PREDICTIVE_ALERTS_ENABLED": Spec("bool"),
    "CALLS_RETENTION_DAYS": Spec("int", low=0, high=3650),
    "AUDIT_RETENTION_DAYS": Spec("int", low=0, high=3650),
    "RECORDINGS_MAX_GB": Spec("int", low=0, high=100000),
    # scheduled summary: when and what it contains (where it goes is chosen per notification method)
    "REPORT_SCHEDULE": Spec("choice", choices=("off", "daily", "weekly")),
    "REPORT_HOUR": Spec("int", low=0, high=23),
    "REPORT_TIMEZONE": Spec("timezone"),
    "REPORT_SECTIONS": Spec("sections"),
    "REPORT_TOP_N": Spec("int", low=1, high=5),
    "LIVE_LISTEN_ENABLED": Spec("bool"),
    "BACKUP_ENABLED": Spec("bool"),
    "BACKUP_HOUR": Spec("int", low=0, high=23),
    "BACKUP_KEEP": Spec("int", low=1, high=60),
    # business hours: calls outside them are flagged "after hours"
    "BUSINESS_HOURS_ENABLED": Spec("bool"),
    "BUSINESS_DAYS": Spec("days"),
    "BUSINESS_START": Spec("clock"),
    "BUSINESS_END": Spec("clock"),
    "BUSINESS_TIMEZONE": Spec("timezone"),
}

_cache: dict[str, str] = {}          # decrypted values saved in the app


class SettingsError(ValueError):
    """A submitted value is not acceptable. The message is safe to show to the admin."""


# ── encryption ──────────────────────────────────────────────────────────────────

def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"magicalsip-settings:" + _secret()).digest()))


def _encrypt(value: str) -> str:
    return "enc:" + _fernet().encrypt(value.encode()).decode()


def _decrypt(value: str) -> Optional[str]:
    if not value.startswith("enc:"):
        return value
    try:
        return _fernet().decrypt(value[4:].encode()).decode()
    except InvalidToken:
        return None


# ── reading ─────────────────────────────────────────────────────────────────────

def get(name: str, default: Optional[str] = None) -> Optional[str]:
    """Saved value, else the environment variable, else the default. A value saved as empty stays empty."""
    if name in _cache:
        return _cache[name]
    return os.getenv(name, default) if default is not None else os.getenv(name)


def source(name: str) -> str:
    if name in _cache:
        return "app"
    return "environment" if os.getenv(name) not in (None, "") else "default"


def clear_cache() -> None:
    _cache.clear()


async def refresh(session_factory: async_sessionmaker) -> None:
    """Reload the saved settings. If the database cannot be read the previous values stay."""
    try:
        async with session_factory() as db:
            rows = (await db.execute(select(AppSetting))).scalars().all()
    except Exception:
        logger.exception("Could not load saved settings; keeping the previous ones")
        return
    fresh: dict[str, str] = {}
    for r in rows:
        if r.key not in SPECS:
            continue
        value = _decrypt(r.value or "")
        if value is None:
            logger.warning("Saved setting %s cannot be read (the server's auth secret changed); "
                           "enter it again in Settings", r.key)
            continue
        fresh[r.key] = value
    _cache.clear()
    _cache.update(fresh)


# ── validating and saving ───────────────────────────────────────────────────────

def _normalise(name: str, spec: Spec, raw) -> str:
    if isinstance(raw, bool):
        text = "true" if raw else "false"
    elif raw is None:
        text = ""
    else:
        text = str(raw).strip()
    if len(text) > spec.max_len and spec.kind != "sections":
        raise SettingsError(f"{name} is too long")
    if "\r" in text or "\n" in text:
        raise SettingsError(f"{name} must be on one line")
    if text == "":
        return ""
    k = spec.kind
    if k == "bool":
        if text.lower() not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise SettingsError(f"{name} must be on or off")
        return "true" if text.lower() in ("true", "1", "yes", "on") else "false"
    if k == "int":
        try:
            n = int(text)
        except ValueError:
            raise SettingsError(f"{name} must be a whole number")
        if not spec.low <= n <= spec.high:
            raise SettingsError(f"{name} must be between {spec.low} and {spec.high}")
        return str(n)
    if k == "float":
        try:
            x = float(text)
        except ValueError:
            raise SettingsError(f"{name} must be a number")
        if not spec.low <= x <= spec.high:
            raise SettingsError(f"{name} must be between {spec.low:g} and {spec.high:g}")
        return f"{x:g}"
    if k == "choice":
        if text.lower() not in spec.choices:
            raise SettingsError(f"{name} must be one of: {', '.join(spec.choices)}")
        return text.lower()
    if k == "url":
        if not re.match(r"^https?://[^\s/]+", text, re.I):
            raise SettingsError(f"{name} must be a web address starting with http:// or https://")
        return text
    if k == "timezone":
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError):
            raise SettingsError(f"{name} is not a known time zone, for example Asia/Dubai")
        return text
    if k == "days":
        items = [a.strip().lower() for a in text.split(",") if a.strip()]
        bad = [a for a in items if a not in WEEKDAYS]
        if bad:
            raise SettingsError(f"{name} has unknown days: {', '.join(bad)}")
        if not items:
            raise SettingsError(f"{name} needs at least one day")
        return ",".join(d for d in WEEKDAYS if d in items)
    if k == "clock":
        m = re.match(r"^(\d{1,2}):(\d{2})$", text)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise SettingsError(f"{name} must be a time like 09:00")
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if k == "sections":
        items = [a.strip() for a in text.split(",") if a.strip()]
        bad = [a for a in items if a not in REPORT_SECTIONS]
        if bad:
            raise SettingsError(f"{name} has unknown parts: {', '.join(bad)}")
        return ",".join(a for a in REPORT_SECTIONS if a in items)      # fixed order, no duplicates
    return text


def validate(updates: dict) -> dict[str, str]:
    """Clean every submitted value or raise SettingsError naming the first problem."""
    clean: dict[str, str] = {}
    for name, raw in updates.items():
        spec = SPECS.get(name)
        if spec is None:
            raise SettingsError(f"{name} is not a setting")
        clean[name] = _normalise(name, spec, raw)
    return clean


async def save(db: AsyncSession, updates: dict, username: Optional[str]) -> list[str]:
    """
    Save the submitted settings and reload the cache. A secret that is missing from `updates`
    is left alone; one sent as an empty string is cleared. Returns the names that were changed.
    """
    clean = validate(updates)
    existing = {r.key: r for r in (await db.execute(select(AppSetting))).scalars().all()}
    for name, value in clean.items():
        stored = _encrypt(value) if (SPECS[name].secret and value) else value
        row = existing.get(name)
        if row is None:
            db.add(AppSetting(key=name, value=stored, updated_by=username))
        else:
            row.value, row.updated_by = stored, username
    await db.commit()
    rows = (await db.execute(select(AppSetting))).scalars().all()
    fresh = {r.key: _decrypt(r.value or "") for r in rows if r.key in SPECS}
    _cache.clear()
    _cache.update({k: v for k, v in fresh.items() if v is not None})
    return sorted(clean)


def snapshot() -> dict:
    """Every setting as the Settings page needs it: value (never for secrets), where it comes from."""
    out = {}
    for name, spec in SPECS.items():
        value = get(name)
        entry = {"source": source(name)}
        if spec.secret:
            entry["set"] = bool(value)
        else:
            entry["value"] = value or ""
        out[name] = entry
    return out
