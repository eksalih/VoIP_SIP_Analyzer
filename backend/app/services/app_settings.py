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

REPORT_SECTIONS = ("calls", "answer_rate", "talk_time", "busiest", "most_missed", "recordings", "alerts")
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


@dataclass(frozen=True)
class Spec:
    kind: str                       # text | bool | int | choice | url | emails | timezone | sections | channels
    secret: bool = False
    choices: tuple = ()
    low: int = 0
    high: int = 0
    max_len: int = 300


SPECS: dict[str, Spec] = {
    # where alerts go
    "NOTIFY_WEBHOOK_URL": Spec("url", secret=True, max_len=500),
    "NOTIFY_WEBHOOK_FORMAT": Spec("choice", choices=("generic", "slack", "teams")),
    "NOTIFY_MIN_SEVERITY": Spec("choice", choices=("warning", "critical")),
    "NOTIFY_BASE_URL": Spec("url"),
    # email
    "NOTIFY_SMTP_HOST": Spec("text", max_len=255),
    "NOTIFY_SMTP_PORT": Spec("int", low=1, high=65535),
    "NOTIFY_SMTP_USER": Spec("text", max_len=255),
    "NOTIFY_SMTP_PASSWORD": Spec("text", secret=True, max_len=500),
    "NOTIFY_SMTP_STARTTLS": Spec("bool"),
    "NOTIFY_SMTP_SSL": Spec("bool"),
    "NOTIFY_SMTP_ALLOW_PLAINTEXT": Spec("bool"),
    "NOTIFY_EMAIL_FROM": Spec("text", max_len=255),
    "NOTIFY_EMAIL_TO": Spec("emails"),
    # scheduled summary: when, where, and what it contains
    "REPORT_SCHEDULE": Spec("choice", choices=("off", "daily", "weekly")),
    "REPORT_HOUR": Spec("int", low=0, high=23),
    "REPORT_TIMEZONE": Spec("timezone"),
    "REPORT_CHANNELS": Spec("channels"),
    "REPORT_EMAIL_TO": Spec("emails"),
    "REPORT_SECTIONS": Spec("sections"),
    "REPORT_TOP_N": Spec("int", low=1, high=5),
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
    if len(text) > spec.max_len and spec.kind not in ("emails", "sections"):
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
    if k == "choice":
        if text.lower() not in spec.choices:
            raise SettingsError(f"{name} must be one of: {', '.join(spec.choices)}")
        return text.lower()
    if k == "url":
        if not re.match(r"^https?://[^\s/]+", text, re.I):
            raise SettingsError(f"{name} must be a web address starting with http:// or https://")
        return text
    if k == "emails":
        items = [a.strip() for a in text.replace(";", ",").split(",") if a.strip()]
        if len(items) > 20 or not all(_EMAIL.match(a) for a in items):
            raise SettingsError(f"{name} must be up to 20 email addresses separated by commas")
        return ", ".join(items)
    if k == "timezone":
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError):
            raise SettingsError(f"{name} is not a known time zone, for example Asia/Dubai")
        return text
    if k == "sections":
        items = [a.strip() for a in text.split(",") if a.strip()]
        bad = [a for a in items if a not in REPORT_SECTIONS]
        if bad:
            raise SettingsError(f"{name} has unknown parts: {', '.join(bad)}")
        return ",".join(a for a in REPORT_SECTIONS if a in items)      # fixed order, no duplicates
    if k == "channels":
        items = [a.strip() for a in text.split(",") if a.strip()]
        if any(a not in ("webhook", "email") for a in items):
            raise SettingsError(f"{name} must list webhook and/or email")
        return ",".join(a for a in ("webhook", "email") if a in items)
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
