"""
Alert notifications (beta): webhook (Slack, Microsoft Teams or generic JSON) and email.

Configured in the app (Settings), or by environment variables as a fallback. The webhook address and mail
password are stored encrypted. Delivery is retried from the alert loop, with a growing pause between attempts,
until every configured channel has succeeded or NOTIFY_MAX_ATTEMPTS is reached. A channel
that already delivered is not sent again on a retry. Giving up is logged as an error and
stays visible on the alert (notify_error).

  NOTIFY_WEBHOOK_URL         incoming-webhook URL (treated as a secret, never logged)
  NOTIFY_WEBHOOK_FORMAT      slack | teams | generic            (default generic)
  NOTIFY_SMTP_HOST / _PORT   SMTP server                        (port default 587)
  NOTIFY_SMTP_USER / _PASSWORD
  NOTIFY_SMTP_STARTTLS       true (default) | false;  NOTIFY_SMTP_SSL=true for implicit TLS (port 465)
  NOTIFY_SMTP_ALLOW_PLAINTEXT  true only if you must log in without encryption (default false)
  NOTIFY_EMAIL_FROM / NOTIFY_EMAIL_TO   (TO is a comma-separated list)
  NOTIFY_MIN_SEVERITY        warning (default) | critical
  NOTIFY_MAX_ATTEMPTS        default 5
  NOTIFY_BASE_URL            optional, e.g. https://magicalsip.example.com, adds a link to messages
"""
import asyncio
import logging
import os
import re
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.alert import Alert
from app.services.app_settings import get as cfg, refresh as refresh_settings

logger = logging.getLogger(__name__)
# httpx logs every request line at INFO, and the request line is the (secret) webhook URL
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

SEVERITY_RANK = {"warning": 1, "critical": 2}
ICON = {"warning": "⚠️", "critical": "🚨"}
MAX_PER_CYCLE = 20            # alerts handled per loop cycle, so a dead endpoint cannot stall evaluation
CYCLE_BUDGET_SECONDS = 45     # and no cycle spends longer than this on delivery
MAX_DETAIL = 300


def _flag(name: str, default: bool) -> bool:
    raw = cfg(name)
    return default if raw is None or not raw.strip() else raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(cfg(name) or default)
    except ValueError:
        return default


def webhook_configured() -> bool:
    return bool(cfg("NOTIFY_WEBHOOK_URL", "").strip())


def webhook_format() -> str:
    return cfg("NOTIFY_WEBHOOK_FORMAT", "generic").strip().lower()


def email_recipients() -> list[str]:
    return [a.strip() for a in cfg("NOTIFY_EMAIL_TO", "").split(",") if a.strip()]


def email_configured() -> bool:
    return bool(cfg("NOTIFY_SMTP_HOST", "").strip() and email_recipients())


def configured_channels() -> list[str]:
    return [c for c, on in (("webhook", webhook_configured()), ("email", email_configured())) if on]


def min_severity() -> str:
    v = cfg("NOTIFY_MIN_SEVERITY", "warning").strip().lower()
    return v if v in SEVERITY_RANK else "warning"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def retry_delay_seconds(attempts: int) -> int:
    """Pause before the next attempt: 1, 2, 4, 8 … minutes, never more than 15."""
    return min(60 * (2 ** max(0, attempts - 1)), 900)


# ── message building ────────────────────────────────────────────────────────────

def _one_line(text: str) -> str:
    return re.sub(r"[\r\n]+", " ", text or "").strip()


def _slack_escape(text: str) -> str:
    # Slack treats & < > specially (<!channel>, <url|label>), so text from calls must not use them
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_text(alert: Alert, resolved: bool = False) -> tuple[str, str]:
    """(subject, body) in plain text. The subject is always a single line."""
    if resolved:
        subject = f"✅ Resolved: {_one_line(alert.title)}"
        body = f"{_one_line(alert.title)} has cleared."
    else:
        subject = f"{ICON.get(alert.severity, '')} {_one_line(alert.title)}".strip()
        body = (alert.detail or alert.title or "")[:MAX_DETAIL]
    base = cfg("NOTIFY_BASE_URL", "").strip().rstrip("/")
    if base:
        body += f"\n{base}"
    return subject, body


def build_webhook_payload(alert: Alert, resolved: bool = False, fmt: Optional[str] = None) -> dict:
    fmt = (fmt or webhook_format()).strip().lower()
    subject, body = build_text(alert, resolved)
    if fmt == "slack":
        return {"text": f"*{_slack_escape(subject)}*\n{_slack_escape(body)}"}
    if fmt == "teams":
        # Adaptive Card envelope, as expected by Teams "Workflows" webhooks
        return {
            "type": "message",
            "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {
                    "type": "AdaptiveCard", "version": "1.4",
                    "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                    "body": [
                        {"type": "TextBlock", "weight": "Bolder", "wrap": True, "text": subject},
                        {"type": "TextBlock", "wrap": True, "text": body},
                    ],
                },
            }],
        }
    return {
        "event": "alert.resolved" if resolved else "alert.created",
        "id": alert.id, "kind": alert.kind, "severity": alert.severity,
        "title": alert.title, "detail": (alert.detail or "")[:MAX_DETAIL] or None,
        "call_id": alert.call_id, "mos": alert.mos,
        "created_at": alert.created_at.isoformat() if alert.created_at else None,
        "resolved_at": alert.resolved_at.isoformat() if alert.resolved_at else None,
        "message": f"{subject}\n{body}",
    }


# ── channels (module-level so tests can replace them) ──────────────────────────

async def _post_webhook(payload: dict) -> None:
    # No redirects: a webhook URL that bounces elsewhere is a misconfiguration, not something to follow.
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        r = await client.post(cfg("NOTIFY_WEBHOOK_URL").strip(), json=payload)
    if r.status_code >= 300:
        raise RuntimeError(f"the server answered HTTP {r.status_code}")


def _send_email_sync(subject: str, body: str, recipients: Optional[list] = None) -> int:
    """Send the message. Returns how many recipients the server refused (0 = all accepted)."""
    host = cfg("NOTIFY_SMTP_HOST").strip()
    implicit_tls = _flag("NOTIFY_SMTP_SSL", False)
    starttls = _flag("NOTIFY_SMTP_STARTTLS", True)
    port = _int("NOTIFY_SMTP_PORT", 465 if implicit_tls else 587)
    user = cfg("NOTIFY_SMTP_USER", "").strip()
    sender = cfg("NOTIFY_EMAIL_FROM", "").strip() or user or "magicalsip@localhost"

    if user and not (implicit_tls or starttls) and not _flag("NOTIFY_SMTP_ALLOW_PLAINTEXT", False):
        raise RuntimeError("email login refused: the connection is not encrypted "
                           "(enable NOTIFY_SMTP_STARTTLS or NOTIFY_SMTP_SSL)")

    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = _one_line(subject), sender, ", ".join(recipients or email_recipients())
    msg.set_content(body)

    ctx = ssl.create_default_context()
    smtp = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) if implicit_tls else smtplib.SMTP(host, port, timeout=15)
    with smtp:
        if not implicit_tls and starttls:
            smtp.starttls(context=ctx)
        if user:
            smtp.login(user, cfg("NOTIFY_SMTP_PASSWORD", ""))
        refused = smtp.send_message(msg)       # {recipient: error} for the ones the server rejected
    return len(refused)


async def _send_email(subject: str, body: str, recipients: Optional[list] = None) -> int:
    return await asyncio.to_thread(_send_email_sync, subject, body, recipients)


def _safe_error(exc: Exception) -> str:
    """A short reason that cannot leak the webhook URL, SMTP host or credentials."""
    if isinstance(exc, httpx.TimeoutException):
        return "the server did not answer in time"
    if isinstance(exc, httpx.ConnectError):
        return "could not connect"
    if isinstance(exc, httpx.HTTPError):
        return "the request failed"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "the mail server rejected the login"
    if isinstance(exc, TimeoutError):
        return "the mail server did not answer in time"
    if isinstance(exc, (smtplib.SMTPException, OSError)):
        return "the mail could not be sent"
    return str(exc)[:120] if isinstance(exc, RuntimeError) else "unexpected error"


# ── delivery ────────────────────────────────────────────────────────────────────

async def send_to_channels(subject: str, payload: dict, body: str,
                           skip: set[str], recipients: Optional[list] = None) -> tuple[set[str], dict[str, str]]:
    """Try every configured channel not in `skip`. Returns (channels that delivered, problems by channel).
    A channel can be delivered and still report a problem (some email recipients were refused)."""
    done: set[str] = set()
    problems: dict[str, str] = {}
    if webhook_configured() and "webhook" not in skip:
        try:
            await _post_webhook(payload)
            done.add("webhook")
        except Exception as e:
            problems["webhook"] = _safe_error(e)
    if email_configured() and "email" not in skip:
        try:
            to = recipients or email_recipients()
            refused = await _send_email(subject, body, recipients) if recipients else await _send_email(subject, body)
            done.add("email")
            if refused:
                problems["email"] = f"the mail server refused {refused} of {len(to)} recipients"
        except Exception as e:
            problems["email"] = _safe_error(e)
    return done, problems


async def send_test() -> dict:
    """Send a test message to every configured channel; one result per channel."""
    channels = configured_channels()
    if not channels:
        return {"configured": False, "channels": {}, "errors": {}}
    probe = Alert(id=0, kind="test", severity="warning", title="Magicalsip test notification",
                  detail="If you can read this, notifications are working.", created_at=_now())
    subject, body = build_text(probe)
    done, problems = await send_to_channels(subject, build_webhook_payload(probe), body, set())
    return {
        "configured": True,
        "channels": {c: ("ok" if c in done else "failed") for c in channels},
        "errors": problems,
    }


def _due(attempts: int, last: Optional[datetime]) -> bool:
    if attempts <= 0 or last is None:
        return True                       # the first attempt is never delayed
    return (_now() - last).total_seconds() >= retry_delay_seconds(attempts)


async def deliver_pending(session_factory: async_sessionmaker) -> int:
    """Send new alerts (and 'recovered' notes) that have not been delivered yet. Returns alerts delivered."""
    await refresh_settings(session_factory)          # pick up changes made in Settings
    channels = set(configured_channels())
    if not channels:
        return 0
    max_attempts = _int("NOTIFY_MAX_ATTEMPTS", 5)
    floor = SEVERITY_RANK[min_severity()]
    recent = _now() - timedelta(hours=24)       # never notify about something long past
    started = time.monotonic()
    delivered = 0

    async with session_factory() as db:
        candidates = (await db.execute(
            select(Alert.id).where(
                Alert.created_at >= recent,
                or_(
                    (Alert.notified_at.is_(None)) & (Alert.notify_attempts < max_attempts),
                    (Alert.resolved_at.is_not(None)) & (Alert.resolved_notified_at.is_(None))
                    & (Alert.notified_at.is_not(None)) & (Alert.resolved_attempts < max_attempts),
                ),
            ).order_by(Alert.created_at).limit(MAX_PER_CYCLE * 3)
        )).scalars().all()

    handled = 0
    for alert_id in candidates:
        if handled >= MAX_PER_CYCLE or time.monotonic() - started > CYCLE_BUDGET_SECONDS:
            break                                # the rest waits for the next cycle
        # One short transaction per alert: a failure on one cannot undo or repeat another
        async with session_factory() as db:
            try:
                a = await db.get(Alert, alert_id)
                if a is None:
                    continue
                attempted, ok = await _deliver_one(db, a, channels, floor, max_attempts)
                delivered += ok
                handled += attempted
                await db.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                await db.rollback()
                logger.exception("Could not deliver notification for alert %s", alert_id)
    return delivered


async def _deliver_one(db, a: Alert, channels: set[str], floor: int, max_attempts: int) -> tuple[bool, bool]:
    """Handle one alert. Returns (a send was attempted, something reached at least one channel)."""
    if a.notified_at is None:                                         # the alert itself
        if SEVERITY_RANK.get(a.severity, 1) < floor:                   # below the threshold: nothing to send, ever
            a.notified_at, a.notified_channels = _now(), ""
            if a.resolved_at is not None:
                a.resolved_notified_at = _now()
            return False, False
        if not _due(a.notify_attempts or 0, a.notify_last_attempt):
            return False, False
        skip = set(filter(None, (a.notified_channels or "").split(",")))
        subject, body = build_text(a)
        done, problems = await send_to_channels(subject, build_webhook_payload(a), body, skip)
        a.notified_channels = ",".join(sorted(skip | done))
        a.notify_attempts = (a.notify_attempts or 0) + 1
        a.notify_last_attempt = _now()
        a.notify_error = "; ".join(f"{c}: {m}" for c, m in problems.items())[:300] or None
        if channels <= (skip | done):
            a.notified_at = _now()
        elif a.notify_attempts >= max_attempts:
            logger.error("Giving up on notifying alert %s after %s attempts: %s",
                         a.id, a.notify_attempts, a.notify_error)
        else:
            logger.warning("Alert %s notification not fully delivered (attempt %s/%s): %s",
                           a.id, a.notify_attempts, max_attempts, a.notify_error)
        return True, bool(done)

    # The alert was announced earlier and has since cleared: say so on every channel that heard it
    if not a.notified_channels:                                        # never announced, nothing to retract
        a.resolved_notified_at = _now()
        return False, False
    if not _due(a.resolved_attempts or 0, a.notify_last_attempt):
        return False, False
    skip = set(filter(None, (a.resolved_notified_channels or "").split(",")))
    heard = set(a.notified_channels.split(",")) & channels
    subject, body = build_text(a, resolved=True)
    done, problems = await send_to_channels(subject, build_webhook_payload(a, resolved=True), body, skip | (channels - heard))
    a.resolved_notified_channels = ",".join(sorted(skip | done))
    a.resolved_attempts = (a.resolved_attempts or 0) + 1
    a.notify_last_attempt = _now()
    if heard <= (skip | done):
        a.resolved_notified_at = _now()
    elif problems:
        logger.warning("Alert %s recovery notice not fully delivered (attempt %s/%s): %s",
                       a.id, a.resolved_attempts, max_attempts,
                       "; ".join(f"{c}: {m}" for c, m in problems.items()))
    return True, bool(done)
