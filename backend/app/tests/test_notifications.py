"""Notifications: payload formats, retry and partial delivery, severity floor, recovery, secrets, API."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.alert import Alert
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services import notifications as n
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth

SECRET_URL = "https://hooks.example.com/services/T000/B000/SUPERSECRETTOKEN"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    for k in ("NOTIFY_WEBHOOK_URL", "NOTIFY_SMTP_HOST", "NOTIFY_EMAIL_TO", "NOTIFY_MIN_SEVERITY",
              "NOTIFY_MAX_ATTEMPTS", "NOTIFY_WEBHOOK_FORMAT", "NOTIFY_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add(User(username="root", role="admin", password_hash=hash_password("x")))
        db.add(User(username="sup", role="supervisor", password_hash=hash_password("x")))
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


class Sink:
    """Replaces the real webhook/email senders and records what would have been sent."""
    def __init__(self, monkeypatch):
        self.webhooks, self.emails = [], []
        self.fail_webhook = self.fail_email = False

        async def post(payload):
            if self.fail_webhook:
                raise httpx.ConnectError(f"cannot reach {SECRET_URL}")
            self.webhooks.append(payload)

        async def email(subject, body):
            if self.fail_email:
                raise OSError("smtp down")
            self.emails.append((subject, body))

        monkeypatch.setattr(n, "_post_webhook", post)
        monkeypatch.setattr(n, "_send_email", email)


@pytest.fixture
def sink(monkeypatch):
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", SECRET_URL)
    return Sink(monkeypatch)


async def _alert(severity="critical", kind="poor_quality", age_h=0, key=None, **kw):
    async with AsyncSessionLocal() as db:
        a = Alert(kind=kind, severity=severity, title="Poor call quality: 1001 → 2001",
                  detail="Estimated MOS 2.1", dedupe_key=key or f"k{_now().timestamp()}",
                  created_at=_now() - timedelta(hours=age_h), **kw)
        db.add(a)
        await db.commit()
        return a.id


async def _get(aid):
    async with AsyncSessionLocal() as db:
        return await db.get(Alert, aid)


class TestPayloads:
    def _alert(self):
        return Alert(id=7, kind="poor_quality", severity="critical", title="Poor call quality: 1001 → 2001",
                     detail="Estimated MOS 2.1", call_id=3, mos=2.1, created_at=_now())

    def test_generic_has_structured_fields(self):
        p = n.build_webhook_payload(self._alert(), fmt="generic")
        assert p["event"] == "alert.created" and p["id"] == 7 and p["call_id"] == 3 and p["mos"] == 2.1
        assert n.build_webhook_payload(self._alert(), resolved=True, fmt="generic")["event"] == "alert.resolved"

    def test_slack_is_text_only(self):
        p = n.build_webhook_payload(self._alert(), fmt="slack")
        assert set(p) == {"text"} and "Poor call quality" in p["text"]

    def test_teams_is_an_adaptive_card(self):
        p = n.build_webhook_payload(self._alert(), fmt="teams")
        card = p["attachments"][0]
        assert card["contentType"].endswith("adaptive") and card["content"]["type"] == "AdaptiveCard"

    def test_base_url_adds_a_link(self, monkeypatch):
        monkeypatch.setenv("NOTIFY_BASE_URL", "https://sip.example.com/")
        assert n.build_text(self._alert())[1].endswith("https://sip.example.com")


class TestDelivery:
    @pytest.mark.asyncio
    async def test_nothing_configured_does_nothing(self):
        aid = await _alert()
        assert await n.deliver_pending(AsyncSessionLocal) == 0
        assert (await _get(aid)).notified_at is None and (await _get(aid)).notify_attempts == 0

    @pytest.mark.asyncio
    async def test_delivers_once(self, sink):
        aid = await _alert()
        assert await n.deliver_pending(AsyncSessionLocal) == 1
        assert await n.deliver_pending(AsyncSessionLocal) == 0
        a = await _get(aid)
        assert len(sink.webhooks) == 1 and a.notified_at and a.notified_channels == "webhook"

    @pytest.mark.asyncio
    async def test_failure_is_retried_and_never_leaks_the_url(self, sink):
        aid = await _alert()
        sink.fail_webhook = True
        await n.deliver_pending(AsyncSessionLocal)
        a = await _get(aid)
        assert a.notified_at is None and a.notify_attempts == 1
        assert "SUPERSECRETTOKEN" not in (a.notify_error or "") and "hooks.example.com" not in (a.notify_error or "")
        sink.fail_webhook = False
        await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).notified_at is not None and len(sink.webhooks) == 1

    @pytest.mark.asyncio
    async def test_retry_only_resends_the_channel_that_failed(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("NOTIFY_EMAIL_TO", "ops@example.com")
        aid = await _alert()
        sink.fail_email = True
        await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).notified_channels == "webhook" and (await _get(aid)).notified_at is None
        sink.fail_email = False
        await n.deliver_pending(AsyncSessionLocal)
        assert len(sink.webhooks) == 1 and len(sink.emails) == 1       # webhook was NOT sent twice
        assert (await _get(aid)).notified_at is not None

    @pytest.mark.asyncio
    async def test_gives_up_after_max_attempts(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_MAX_ATTEMPTS", "2")
        aid = await _alert()
        sink.fail_webhook = True
        for _ in range(4):
            await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).notify_attempts == 2

    @pytest.mark.asyncio
    async def test_severity_floor_skips_warnings(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_MIN_SEVERITY", "critical")
        w, c = await _alert("warning", key="w"), await _alert("critical", key="c")
        await n.deliver_pending(AsyncSessionLocal)
        assert len(sink.webhooks) == 1 and sink.webhooks[0]["severity"] == "critical"
        assert (await _get(w)).notified_at is not None          # handled, will not be retried

    @pytest.mark.asyncio
    async def test_old_alerts_are_not_announced(self, sink):
        await _alert(age_h=30)
        await n.deliver_pending(AsyncSessionLocal)
        assert sink.webhooks == []

    @pytest.mark.asyncio
    async def test_recovery_message_only_after_the_alert_was_announced(self, sink):
        aid = await _alert(kind="capture_down")
        await n.deliver_pending(AsyncSessionLocal)
        async with AsyncSessionLocal() as db:
            (await db.get(Alert, aid)).resolved_at = _now()
            await db.commit()
        await n.deliver_pending(AsyncSessionLocal)
        await n.deliver_pending(AsyncSessionLocal)
        assert [w["event"] for w in sink.webhooks] == ["alert.created", "alert.resolved"]


async def _h(username):
    async with AsyncSessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.username == username))).scalar_one()
    return {"Authorization": f"Bearer {create_token(uid)}"}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class TestApi:
    @pytest.mark.asyncio
    async def test_status_shows_channels_but_no_secrets(self, client, sink):
        r = await client.get("/notifications/status", headers=await _h("root"))
        assert r.json()["channels"] == ["webhook"]
        assert "SUPERSECRETTOKEN" not in r.text and "hooks.example.com" not in r.text

    @pytest.mark.asyncio
    async def test_test_send_reports_per_channel_and_is_audited(self, client, sink):
        r = await client.post("/notifications/test", headers=await _h("root"))
        assert r.json()["channels"] == {"webhook": "ok"} and len(sink.webhooks) == 1
        async with AsyncSessionLocal() as db:
            assert "notification.test" in [x.action for x in (await db.execute(select(AuditLog))).scalars()]

    @pytest.mark.asyncio
    async def test_failed_test_send_says_so_without_leaking(self, client, sink):
        sink.fail_webhook = True
        r = await client.post("/notifications/test", headers=await _h("root"))
        assert r.json()["channels"] == {"webhook": "failed"} and "SUPERSECRETTOKEN" not in r.text

    @pytest.mark.asyncio
    async def test_admin_only(self, client, sink):
        assert (await client.get("/notifications/status", headers=await _h("sup"))).status_code == 403
        assert (await client.post("/notifications/test", headers=await _h("sup"))).status_code == 403
        assert (await client.post("/notifications/test")).status_code == 401
