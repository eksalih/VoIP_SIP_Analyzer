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
        self.refused = 0

        async def post(payload):
            if self.fail_webhook:
                raise httpx.ConnectError(f"cannot reach {SECRET_URL}")
            self.webhooks.append(payload)

        async def email(subject, body, recipients=None):
            if self.fail_email:
                raise OSError("smtp down")
            self.emails.append((subject, body))
            return self.refused

        monkeypatch.setattr(n, "_post_webhook", post)
        monkeypatch.setattr(n, "_send_email", email)


@pytest.fixture
def no_wait(monkeypatch):
    """Skip the pause between retries so a test can retry straight away."""
    monkeypatch.setattr(n, "retry_delay_seconds", lambda attempts: 0)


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
    @pytest.mark.usefixtures("no_wait")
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
    @pytest.mark.usefixtures("no_wait")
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
    @pytest.mark.usefixtures("no_wait")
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
        assert r.json()["channels"] == {"webhook": "ok"} and r.json()["configured"] and len(sink.webhooks) == 1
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


class TestRetryBehaviour:
    @pytest.mark.asyncio
    async def test_backs_off_between_attempts(self, sink):
        aid = await _alert()
        sink.fail_webhook = True
        await n.deliver_pending(AsyncSessionLocal)
        await n.deliver_pending(AsyncSessionLocal)            # straight away: still waiting
        assert (await _get(aid)).notify_attempts == 1
        assert n.retry_delay_seconds(1) == 60 and n.retry_delay_seconds(3) == 240
        assert n.retry_delay_seconds(20) == 900               # never longer than 15 minutes

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("no_wait")
    async def test_giving_up_is_logged_and_stays_visible(self, sink, monkeypatch, caplog):
        monkeypatch.setenv("NOTIFY_MAX_ATTEMPTS", "2")
        aid = await _alert()
        sink.fail_webhook = True
        with caplog.at_level("ERROR"):
            for _ in range(3):
                await n.deliver_pending(AsyncSessionLocal)
        assert "Giving up on notifying alert" in caplog.text and "SUPERSECRETTOKEN" not in caplog.text
        a = await _get(aid)
        assert a.notified_at is None and "webhook" in a.notify_error

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("no_wait")
    async def test_one_broken_alert_does_not_block_or_repeat_the_others(self, sink, monkeypatch):
        bad, good = await _alert(key="bad"), await _alert(key="good")
        real = n.build_text

        def flaky(alert, resolved=False):
            if alert.id == bad:
                raise ValueError("boom")
            return real(alert, resolved)
        monkeypatch.setattr(n, "build_text", flaky)
        await n.deliver_pending(AsyncSessionLocal)
        await n.deliver_pending(AsyncSessionLocal)
        assert len(sink.webhooks) == 1 and (await _get(good)).notified_at is not None
        assert (await _get(bad)).notified_at is None

    @pytest.mark.asyncio
    async def test_partial_email_refusal_is_delivered_but_not_silent(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("NOTIFY_EMAIL_TO", "a@example.com, b@example.com")
        sink.refused = 1
        aid = await _alert()
        await n.deliver_pending(AsyncSessionLocal)
        a = await _get(aid)
        assert a.notified_at is not None and "refused 1 of 2" in a.notify_error

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("no_wait")
    async def test_recovery_retries_only_the_channel_that_missed_it(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("NOTIFY_EMAIL_TO", "ops@example.com")
        aid = await _alert(kind="capture_down")
        await n.deliver_pending(AsyncSessionLocal)
        async with AsyncSessionLocal() as db:
            (await db.get(Alert, aid)).resolved_at = _now()
            await db.commit()
        sink.fail_email = True
        await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).resolved_notified_at is None and len(sink.webhooks) == 2
        sink.fail_email = False
        await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).resolved_notified_at is not None
        assert len(sink.webhooks) == 2 and len(sink.emails) == 2      # webhook not told twice

    @pytest.mark.asyncio
    async def test_resolved_alert_below_the_severity_floor_is_not_picked_up_again(self, sink, monkeypatch):
        monkeypatch.setenv("NOTIFY_MIN_SEVERITY", "critical")
        aid = await _alert("warning", resolved_at=_now())
        await n.deliver_pending(AsyncSessionLocal)
        a = await _get(aid)
        assert a.notified_at is not None and a.resolved_notified_at is not None and sink.webhooks == []


class TestSafeText:
    def _alert(self, title="Poor call quality: 1001 → 2001"):
        return Alert(id=1, kind="poor_quality", severity="critical", title=title, detail="d", created_at=_now())

    def test_email_subject_is_one_line_even_if_a_name_has_newlines(self):
        subject, _ = n.build_text(self._alert("Poor call quality: bob\r\nBcc: evil@example.com"))
        assert "\n" not in subject and "\r" not in subject

    def test_slack_mentions_and_links_are_neutralised(self):
        p = n.build_webhook_payload(self._alert("Poor call quality: <!channel> <https://evil|click>"), fmt="slack")
        assert "<!channel>" not in p["text"] and "&lt;!channel&gt;" in p["text"]

    def test_long_detail_is_capped(self):
        a = self._alert()
        a.detail = "x" * 5000
        assert len(n.build_text(a)[1]) <= n.MAX_DETAIL + 1

    def test_login_over_an_unencrypted_smtp_connection_is_refused(self, monkeypatch):
        monkeypatch.setenv("NOTIFY_SMTP_HOST", "smtp.example.com")
        monkeypatch.setenv("NOTIFY_EMAIL_TO", "ops@example.com")
        monkeypatch.setenv("NOTIFY_SMTP_USER", "ops")
        monkeypatch.setenv("NOTIFY_SMTP_STARTTLS", "false")
        with pytest.raises(RuntimeError, match="not encrypted"):
            n._send_email_sync("s", "b")

    @pytest.mark.asyncio
    async def test_test_send_with_nothing_configured_says_so(self, client):
        r = await client.post("/notifications/test", headers=await _h("root"))
        assert r.status_code == 200 and r.json() == {"configured": False, "channels": {}, "errors": {}}
