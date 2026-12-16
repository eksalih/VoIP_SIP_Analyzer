"""
Alert notifications (beta): webhook (Slack, Microsoft Teams or generic JSON) and email.

Configured entirely through environment variables, so nothing secret is stored in the
database. Delivery is retried from the alert loop until every configured channel has
succeeded or NOTIFY_MAX_ATTEMPTS is reached; a channel that already delivered is not
sent again on a retry.

  NOTIFY_WEBHOOK_URL         incoming-webhook URL (treated as a secret, never logged)
  NOTIFY_WEBHOOK_FORMAT      slack | teams | generic            (default generic)
  NOTIFY_SMTP_HOST / _PORT   SMTP server                        (port default 587)
  NOTIFY_SMTP_USER / _PASSWORD
  NOTIFY_SMTP_STARTTLS       true (default) | false;  NOTIFY_SMTP_SSL=true for implicit TLS (port 465)
  NOTIFY_EMAIL_FROM / NOTIFY_EMAIL_TO   (TO is a comma-separated list)
  NOTIFY_MIN_SEVERITY        warning (default) | critical
  NOTIFY_MAX_ATTEMPTS        default 5
  NOTIFY_BASE_URL            optional, e.g. https://magicalsip.example.com, adds a link to messages
"""
import asyncio
import logging
import os
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models.alert import Alert

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"warning": 1, "critical": 2}
ICON = {"warning": "⚠️", "critical": "🚨"}


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def webhook_configured() -> bool:
    return bool(os.getenv("NOTIFY_WEBHOOK_URL", "").strip())


def email_recipients() -> list[str]:
    return [a.strip() for a in os.getenv("NOTIFY_EMAIL_TO", "").split(",") if a.strip()]


def email_configured() -> bool:
    return bool(os.getenv("NOTIFY_SMTP_HOST", "").strip() and email_recipients())


def configured_channels() -> list[str]:
    return [c for c, on in (("webhook", webhook_configured()), ("email", email_configured())) if on]


def min_severity() -> str:
    v = os.getenv("NOTIFY_MIN_SEVERITY", "warning").strip().lower()
    return v if v in SEVERITY_RANK else "warning"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── message building ────────────────────────────────────────────────────────────

def build_text(alert: Alert, resolved: bool = False) -> tuple[str, str]:
    """(subject, body) in plain text."""
    if resolved:
        subject = f"✅ Resolved: {alert.title}"
        body = f"{alert.title} has cleared."
    else:
        subject = f"{ICON.get(alert.severity, '')} {alert.title}".strip()
        body = alert.detail or alert.title
    base = os.getenv("NOTIFY_BASE_URL", "").strip().rstrip("/")
    if base:
        body += f"\n{base}"
    return subject, body


def build_webhook_payload(alert: Alert, resolved: bool = False, fmt: Optional[str] = None) -> dict:
    fmt = (fmt or os.getenv("NOTIFY_WEBHOOK_FORMAT", "generic")).strip().lower()
    subject, body = build_text(alert, resolved)
    if fmt == "slack":
        return {"text": f"*{subject}*\n{body}"}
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
        "title": alert.title, "detail": alert.detail, "call_id": alert.call_id, "mos": alert.mos,
        "created_at": alert.created_at.isoformat() if alert.created_at else None,
        "resolved_at": alert.resolved_at.isoformat() if alert.resolved_at else None,
        "message": f"{subject}\n{body}",
    }


# ── channels (module-level so tests can replace them) ──────────────────────────

async def _post_webhook(payload: dict) -> None:
    # No redirects: a webhook URL that bounces elsewhere is a misconfiguration, not something to follow.
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        r = await client.post(os.environ["NOTIFY_WEBHOOK_URL"].strip(), json=payload)
    if r.status_code >= 300:
        raise RuntimeError(f"webhook answered HTTP {r.status_code}")


def _send_email_sync(subject: str, body: str) -> None:
    host = os.environ["NOTIFY_SMTP_HOST"].strip()
    port = _int("NOTIFY_SMTP_PORT", 465 if _flag("NOTIFY_SMTP_SSL", False) else 587)
    user = os.getenv("NOTIFY_SMTP_USER", "").strip()
    sender = os.getenv("NOTIFY_EMAIL_FROM", "").strip() or user or "magicalsip@localhost"

    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ", ".join(email_recipients())
    msg.set_content(body)

    ctx = ssl.create_default_context()
    if _flag("NOTIFY_SMTP_SSL", False):
        smtp = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
    else:
        smtp = smtplib.SMTP(host, port, timeout=15)
    with smtp:
        if not _flag("NOTIFY_SMTP_SSL", False) and _flag("NOTIFY_SMTP_STARTTLS", True):
            smtp.starttls(context=ctx)
        if user:
            smtp.login(user, os.getenv("NOTIFY_SMTP_PASSWORD", ""))
        smtp.send_message(msg)


async def _send_email(subject: str, body: str) -> None:
    await asyncio.to_thread(_send_email_sync, subject, body)


def _safe_error(exc: Exception) -> str:
    """A short reason that cannot leak the webhook URL, SMTP host or credentials."""
    if isinstance(exc, httpx.HTTPError):
        return f"webhook request failed ({type(exc).__name__})"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "email login was rejected"
    if isinstance(exc, (smtplib.SMTPException, OSError)):
        return f"email could not be sent ({type(exc).__name__})"
    return str(exc)[:120] if isinstance(exc, RuntimeError) else type(exc).__name__


# ── delivery ────────────────────────────────────────────────────────────────────

async def send_to_channels(subject: str, payload: dict, body: str, skip: set[str]) -> tuple[set[str], list[str]]:
    """Try every configured channel not in `skip`. Returns (channels that succeeded, error texts)."""
    done, errors = set(), []
    if webhook_configured() and "webhook" not in skip:
        try:
            await _post_webhook(payload)
            done.add("webhook")
        except Exception as e:
            errors.append(_safe_error(e))
    if email_configured() and "email" not in skip:
        try:
            await _send_email(subject, body)
            done.add("email")
        except Exception as e:
            errors.append(_safe_error(e))
    return done, errors


async def send_test() -> dict:
    """Send a test message to every configured channel; one result per channel."""
    probe = Alert(id=0, kind="test", severity="warning", title="Magicalsip test notification",
                  detail="If you can read this, notifications are working.", created_at=_now())
    subject, body = build_text(probe)
    results: dict[str, str] = {}
    done, errors = await send_to_channels(subject, build_webhook_payload(probe), body, set())
    for c in configured_channels():
        results[c] = "ok" if c in done else "failed"
    return {"channels": results, "errors": errors}


async def deliver_pending(session_factory: async_sessionmaker) -> int:
    """Send new alerts (and 'recovered' notes) that have not been delivered yet. Returns messages sent."""
    channels = set(configured_channels())
    if not channels:
        return 0
    max_attempts = _int("NOTIFY_MAX_ATTEMPTS", 5)
    floor = SEVERITY_RANK[min_severity()]
    recent = _now() - timedelta(hours=24)       # never notify about something long past
    sent = 0

    async with session_factory() as db:
        pending = (await db.execute(
            select(Alert).where(
                Alert.created_at >= recent,
                or_(
                    (Alert.notified_at.is_(None)) & (Alert.notify_attempts < max_attempts),
                    (Alert.resolved_at.is_not(None)) & (Alert.resolved_notified_at.is_(None))
                    & (Alert.notified_at.is_not(None)),
                ),
            ).order_by(Alert.created_at)
        )).scalars().all()

        for a in pending:
            if SEVERITY_RANK.get(a.severity, 1) < floor:
                if a.notified_at is None:       # below the threshold: nothing to send, ever
                    a.notified_at = _now()
                    a.notified_channels = ""
                continue

            if a.notified_at is None:
                skip = set(filter(None, (a.notified_channels or "").split(",")))
                subject, body = build_text(a)
                done, errors = await send_to_channels(subject, build_webhook_payload(a), body, skip)
                a.notified_channels = ",".join(sorted(skip | done))
                a.notify_attempts = (a.notify_attempts or 0) + 1
                if channels <= (skip | done):
                    a.notified_at = _now()
                    a.notify_error = None
                else:
                    a.notify_error = "; ".join(errors)[:300] or "delivery failed"
                    logger.warning("Alert %s notification not delivered (attempt %s/%s): %s",
                                   a.id, a.notify_attempts, max_attempts, a.notify_error)
                sent += bool(done)
            elif not a.notified_channels:       # never announced, so nothing to retract
                a.resolved_notified_at = _now()
            else:                               # raised earlier, now resolved: tell people it cleared
                subject, body = build_text(a, resolved=True)
                done, _ = await send_to_channels(subject, build_webhook_payload(a, resolved=True), body, set())
                if done:
                    a.resolved_notified_at = _now()
                    sent += 1
        await db.commit()
    return sent
