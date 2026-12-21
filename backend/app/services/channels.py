"""
Notification methods an admin sets up in the app (email, Slack, Microsoft Teams, webhook).

Kept in memory after every save and at the start of each alert and summary cycle, so the
sending code never has to wait for the database. Secrets are never returned to the browser.
"""
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.notification_channel import NotificationChannel
from app.services.app_settings import SettingsError, _decrypt, _encrypt

logger = logging.getLogger(__name__)

TYPES = {"email": "Email", "slack": "Slack", "teams": "Microsoft Teams", "webhook": "Webhook (JSON)"}
SECRET_FIELDS = {"url", "password"}
SEVERITIES = ("warning", "critical")
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
MAX_CHANNELS = 20


@dataclass
class Channel:
    id: int
    name: str
    type: str
    enabled: bool = True
    for_alerts: bool = True
    for_summary: bool = True
    min_severity: str = "warning"
    config: dict = field(default_factory=dict)       # decrypted

    @property
    def key(self) -> str:
        return f"ch{self.id}"


_cache: list[Channel] = []


def active(purpose: str) -> list[Channel]:
    """Enabled channels that should receive 'alerts' or the 'summary'."""
    return [c for c in _cache if c.enabled and (c.for_alerts if purpose == "alerts" else c.for_summary)]


def all_channels() -> list[Channel]:
    return list(_cache)


def clear_cache() -> None:
    _cache.clear()


# ── storage ─────────────────────────────────────────────────────────────────────

def _load_config(raw: str) -> dict:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    out = {}
    for k, v in (data if isinstance(data, dict) else {}).items():
        if k in SECRET_FIELDS and isinstance(v, str) and v:
            plain = _decrypt(v)
            if plain is None:
                logger.warning("A saved notification secret cannot be read (the server's auth secret changed); "
                               "enter it again in Settings")
                continue
            out[k] = plain
        else:
            out[k] = v
    return out


def _to_channel(row: NotificationChannel) -> Channel:
    return Channel(row.id, row.name, row.type, bool(row.enabled), bool(row.for_alerts), bool(row.for_summary),
                   row.min_severity or "warning", _load_config(row.config))


async def refresh(session_factory: async_sessionmaker) -> None:
    """Reload the channels. If the database cannot be read the previous list stays."""
    try:
        async with session_factory() as db:
            rows = (await db.execute(select(NotificationChannel).order_by(NotificationChannel.id))).scalars().all()
    except Exception:
        logger.exception("Could not load notification channels; keeping the previous ones")
        return
    _cache[:] = [_to_channel(r) for r in rows]


def public(c: Channel) -> dict:
    """What the Settings page may see: everything except secrets, plus whether each secret is set."""
    shown = {k: v for k, v in c.config.items() if k not in SECRET_FIELDS}
    secrets = {k: bool(c.config.get(k)) for k in sorted(SECRET_FIELDS) if _applies(c.type, k)}
    return {"id": c.id, "name": c.name, "type": c.type, "type_label": TYPES.get(c.type, c.type),
            "enabled": c.enabled, "for_alerts": c.for_alerts, "for_summary": c.for_summary,
            "min_severity": c.min_severity, "config": shown, "secrets_set": secrets}


def _applies(type_: str, field_name: str) -> bool:
    return field_name == ("password" if type_ == "email" else "url")


# ── validation ──────────────────────────────────────────────────────────────────

def _text(data: dict, key: str, label: str, *, required=False, max_len=255) -> str:
    v = data.get(key)
    v = "" if v is None else str(v).strip()
    if "\r" in v or "\n" in v:
        raise SettingsError(f"{label} must be on one line")
    if len(v) > max_len:
        raise SettingsError(f"{label} is too long")
    if required and not v:
        raise SettingsError(f"{label} is required")
    return v


def _emails(raw: str, label: str) -> str:
    items = [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]
    if not items:
        raise SettingsError(f"{label} is required")
    if len(items) > 20 or not all(_EMAIL.match(a) for a in items):
        raise SettingsError(f"{label} must be up to 20 email addresses separated by commas")
    return ", ".join(items)


def _clean_config(type_: str, data: dict, current: dict) -> dict:
    """Validate the configuration for a type. A secret that is absent keeps its current value; "" clears it."""
    cfg: dict = {}
    if type_ in ("slack", "teams", "webhook"):
        if "url" in data and data["url"] is not None and str(data["url"]).strip() != "":
            url = _text(data, "url", "Address", max_len=500)
            if not re.match(r"^https?://[^\s/]+", url, re.I):
                raise SettingsError("Address must be a web address starting with http:// or https://")
            cfg["url"] = url
        elif "url" in data and data["url"] is not None:
            cfg["url"] = ""
        else:
            cfg["url"] = current.get("url", "")
        if not cfg["url"]:
            raise SettingsError("Address is required")
        return cfg
    # email
    cfg["host"] = _text(data, "host", "Mail server", required=True)
    try:
        cfg["port"] = int(data.get("port") or 587)
    except (TypeError, ValueError):
        raise SettingsError("Port must be a whole number")
    if not 1 <= cfg["port"] <= 65535:
        raise SettingsError("Port must be between 1 and 65535")
    cfg["security"] = str(data.get("security") or "starttls").lower()
    if cfg["security"] not in ("starttls", "ssl", "none"):
        raise SettingsError("Connection must be STARTTLS, SSL or not encrypted")
    cfg["user"] = _text(data, "user", "Username")
    cfg["from"] = _text(data, "from", "Send from")
    if cfg["from"] and not _EMAIL.match(cfg["from"]):
        raise SettingsError("Send from must be an email address")
    cfg["to"] = _emails(_text(data, "to", "Recipients", required=True, max_len=2000), "Recipients")
    if "password" in data and data["password"] is not None:
        cfg["password"] = _text(data, "password", "Password", max_len=500)
    else:
        cfg["password"] = current.get("password", "")
    return cfg


def _clean_common(data: dict) -> dict:
    name = _text(data, "name", "Name", required=True, max_len=60)
    sev = str(data.get("min_severity") or "warning").lower()
    if sev not in SEVERITIES:
        raise SettingsError("Alert level must be warning or critical")
    return {
        "name": name, "min_severity": sev,
        "enabled": bool(data.get("enabled", True)),
        "for_alerts": bool(data.get("for_alerts", True)),
        "for_summary": bool(data.get("for_summary", True)),
    }


def _dump_config(cfg: dict) -> str:
    return json.dumps({k: (_encrypt(v) if k in SECRET_FIELDS and v else v) for k, v in cfg.items()})


async def _name_taken(db: AsyncSession, name: str, except_id: Optional[int]) -> bool:
    rows = (await db.execute(select(NotificationChannel.id).where(NotificationChannel.name == name))).scalars().all()
    return any(r != except_id for r in rows)


async def create(db: AsyncSession, data: dict, username: Optional[str]) -> Channel:
    type_ = str(data.get("type") or "")
    if type_ not in TYPES:
        raise SettingsError("Choose a notification method")
    common = _clean_common(data)
    cfg = _clean_config(type_, data.get("config") or {}, {})
    if await _name_taken(db, common["name"], None):
        raise SettingsError("Another notification method already has that name")
    count = len((await db.execute(select(NotificationChannel.id))).scalars().all())
    if count >= MAX_CHANNELS:
        raise SettingsError(f"At most {MAX_CHANNELS} notification methods can be set up")
    row = NotificationChannel(type=type_, config=_dump_config(cfg), updated_by=username, **common)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    _cache.append(_to_channel(row))
    return _cache[-1]


async def update(db: AsyncSession, channel_id: int, data: dict, username: Optional[str]) -> Optional[Channel]:
    row = await db.get(NotificationChannel, channel_id)
    if row is None:
        return None
    common = _clean_common({**{"name": row.name, "min_severity": row.min_severity, "enabled": row.enabled,
                               "for_alerts": row.for_alerts, "for_summary": row.for_summary}, **data})
    current = _load_config(row.config)
    cfg = _clean_config(row.type, data["config"] or {}, current) if "config" in data else current
    if await _name_taken(db, common["name"], channel_id):
        raise SettingsError("Another notification method already has that name")
    for k, v in common.items():
        setattr(row, k, v)
    row.config, row.updated_by = _dump_config(cfg), username
    await db.commit()
    await refresh_from_db(db)
    return next((c for c in _cache if c.id == channel_id), None)


async def delete(db: AsyncSession, channel_id: int) -> Optional[str]:
    row = await db.get(NotificationChannel, channel_id)
    if row is None:
        return None
    name = row.name
    await db.delete(row)
    await db.commit()
    await refresh_from_db(db)
    return name


async def refresh_from_db(db: AsyncSession) -> None:
    rows = (await db.execute(select(NotificationChannel).order_by(NotificationChannel.id))).scalars().all()
    _cache[:] = [_to_channel(r) for r in rows]
