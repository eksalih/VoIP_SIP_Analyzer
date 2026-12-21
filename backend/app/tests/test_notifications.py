"""Notifications: payload formats, several methods, retry and partial delivery, per-method alert level, recovery, secrets, API."""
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
from app.services import channels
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
    monkeypatch.delenv("NOTIFY_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("NOTIFY_BASE_URL", raising=False)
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

        async def post(url, payload):
            if self.fail_webhook:
                raise httpx.ConnectError(f"cannot reach {url}")
            self.webhooks.append(payload)

        async def email(cfg, subject, body):
            if self.fail_email:
                raise OSError("smtp down")
            self.emails.append((cfg["to"], subject, body))
            return self.refused

        monkeypatch.setattr(n, "_post_webhook", post)
        monkeypatch.setattr(n, "_send_email", email)


async def add_channel(type_="webhook", name="Ops hook", config=None, **over):
    """Set up a notification method the way the Settings page does."""
    if config is None:
        config = {"url": SECRET_URL} if type_ != "email" else {
            "host": "smtp.example.com", "port": 587, "security": "starttls", "to": "ops@example.com"}
    async with AsyncSessionLocal() as db:
        return await channels.create(db, {"type": type_, "name": name, "config": config, **over}, "root")


@pytest.fixture
def no_wait(monkeypatch):
    """Skip the pause between retries so a test can retry straight away."""
    monkeypatch.setattr(n, "retry_delay_seconds", lambda attempts: 0)


@pytest_asyncio.fixture
async def sink(monkeypatch):
    s = Sink(monkeypatch)
    await add_channel("webhook", "Ops hook")
    return s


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
        assert len(sink.webhooks) == 1 and a.notified_at and a.notified_channels.startswith("ch")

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
        await add_channel("email", "Ops mail")
        aid = await _alert()
        sink.fail_email = True
        await n.deliver_pending(AsyncSessionLocal)
        webhook_key = [c.key for c in channels.all_channels() if c.type == "webhook"][0]
        assert (await _get(aid)).notified_channels == webhook_key and (await _get(aid)).notified_at is None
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
    async def test_alert_level_skips_warnings(self, monkeypatch):
        sink = Sink(monkeypatch)
        await add_channel("webhook", "Critical only", min_severity="critical")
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
    async def test_list_shows_methods_but_no_secrets(self, client, sink):
        await add_channel("email", "Ops mail", config={"host": "smtp.example.com", "port": 587, "security": "starttls",
                                                       "to": "ops@example.com", "password": "mail-pass-123"})
        r = await client.get("/notifications/channels", headers=await _h("root"))
        names = [c["name"] for c in r.json()["channels"]]
        assert names == ["Ops hook", "Ops mail"] and [t["id"] for t in r.json()["types"]] == ["email", "slack", "teams", "webhook"]
        assert "SUPERSECRETTOKEN" not in r.text and "hooks.example.com" not in r.text and "mail-pass-123" not in r.text
        assert r.json()["channels"][0]["secrets_set"] == {"url": True}
        assert r.json()["channels"][1]["secrets_set"] == {"password": True}

    @pytest.mark.asyncio
    async def test_add_edit_and_remove_a_method(self, client):
        h = await _h("root")
        r = await client.post("/notifications/channels", headers=h, json={
            "type": "slack", "name": "Support Slack", "min_severity": "critical", "for_summary": False,
            "config": {"url": SECRET_URL}})
        assert r.status_code == 201 and r.json()["type_label"] == "Slack" and r.json()["for_summary"] is False
        cid = r.json()["id"]
        assert channels.active("alerts")[0].config["url"] == SECRET_URL and channels.active("summary") == []
        r = await client.put(f"/notifications/channels/{cid}", headers=h, json={"name": "Renamed", "enabled": False})
        assert r.json()["name"] == "Renamed" and r.json()["secrets_set"] == {"url": True}   # secret kept
        assert channels.active("alerts") == []
        assert (await client.delete(f"/notifications/channels/{cid}", headers=h)).status_code == 204
        assert (await client.get("/notifications/channels", headers=h)).json()["channels"] == []
        assert (await client.delete(f"/notifications/channels/{cid}", headers=h)).status_code == 404

    @pytest.mark.asyncio
    async def test_secrets_are_encrypted_in_the_database(self, client):
        from app.models.notification_channel import NotificationChannel
        await add_channel("webhook", "Ops hook")
        await add_channel("email", "Ops mail", config={"host": "h.example.com", "to": "a@x.com", "password": "mail-pass-123"})
        async with AsyncSessionLocal() as db:
            raw = " ".join(r.config for r in (await db.execute(select(NotificationChannel))).scalars())
        assert "SUPERSECRETTOKEN" not in raw and "mail-pass-123" not in raw and "enc:" in raw

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body,fragment", [
        ({"type": "sms", "name": "x", "config": {}}, "Choose a notification method"),
        ({"type": "slack", "name": "", "config": {"url": SECRET_URL}}, "Name is required"),
        ({"type": "slack", "name": "x", "config": {}}, "Address is required"),
        ({"type": "slack", "name": "x", "config": {"url": "ftp://x"}}, "http"),
        ({"type": "slack", "name": "x", "min_severity": "loud", "config": {"url": SECRET_URL}}, "warning or critical"),
        ({"type": "email", "name": "x", "config": {"host": "h", "to": "nope"}}, "email addresses"),
        ({"type": "email", "name": "x", "config": {"host": "h", "to": "a@x.com", "port": 99999}}, "between 1 and 65535"),
        ({"type": "email", "name": "x", "config": {"host": "", "to": "a@x.com"}}, "Mail server is required"),
        ({"type": "email", "name": "x", "config": {"host": "h", "to": "a@x.com", "security": "magic"}}, "Connection"),
    ])
    async def test_bad_input_is_refused(self, client, body, fragment):
        r = await client.post("/notifications/channels", headers=await _h("root"), json=body)
        assert r.status_code == 422 and fragment in r.json()["detail"]
        assert channels.all_channels() == []

    @pytest.mark.asyncio
    async def test_names_must_be_unique(self, client, sink):
        r = await client.post("/notifications/channels", headers=await _h("root"),
                              json={"type": "slack", "name": "Ops hook", "config": {"url": SECRET_URL}})
        assert r.status_code == 422 and "already has that name" in r.json()["detail"]

    @pytest.mark.asyncio
    async def test_test_send_reports_and_is_audited(self, client, sink):
        cid = channels.all_channels()[0].id
        r = await client.post(f"/notifications/channels/{cid}/test", headers=await _h("root"))
        assert r.json() == {"ok": True, "error": None} and len(sink.webhooks) == 1
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AuditLog).where(AuditLog.action == "notification.test"))).scalars().all()
        assert rows and "SUPERSECRET" not in rows[0].detail

    @pytest.mark.asyncio
    async def test_failed_test_send_says_so_without_leaking(self, client, sink):
        sink.fail_webhook = True
        cid = channels.all_channels()[0].id
        r = await client.post(f"/notifications/channels/{cid}/test", headers=await _h("root"))
        assert r.json()["ok"] is False and "SUPERSECRETTOKEN" not in r.text and "hooks.example.com" not in r.text

    @pytest.mark.asyncio
    async def test_admin_only_and_audited_changes(self, client, sink):
        for call in (client.get("/notifications/channels"),):
            assert (await call).status_code == 401
        assert (await client.get("/notifications/channels", headers=await _h("sup"))).status_code == 403
        assert (await client.post("/notifications/channels", headers=await _h("sup"),
                                  json={"type": "slack", "name": "z", "config": {"url": SECRET_URL}})).status_code == 403
        assert (await client.delete("/notifications/channels/1", headers=await _h("sup"))).status_code == 403
        h = await _h("root")
        await client.post("/notifications/channels", headers=h,
                          json={"type": "teams", "name": "Teams", "config": {"url": SECRET_URL}})
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(AuditLog).where(AuditLog.action.like("notification.channel%")))).scalars().all()
        assert [r.detail for r in rows] == ["Teams (teams)"]


class TestSeveralMethods:
    @pytest.mark.asyncio
    async def test_each_method_gets_its_own_format_and_level(self, monkeypatch):
        sink = Sink(monkeypatch)
        await add_channel("slack", "Slack all")
        await add_channel("teams", "Teams critical", min_severity="critical")
        await add_channel("webhook", "Raw feed")
        await add_channel("email", "Mail", for_alerts=False)            # summary only: not told about alerts
        await _alert("warning", key="w")
        await n.deliver_pending(AsyncSessionLocal)
        kinds = sorted("text" if set(p) == {"text"} else "json" for p in sink.webhooks)
        assert kinds == ["json", "text"] and sink.emails == []          # slack + raw feed; teams wants critical only
        await _alert("critical", key="c")
        await n.deliver_pending(AsyncSessionLocal)
        assert len(sink.webhooks) == 2 + 3 and sink.emails == []
        assert any("attachments" in p for p in sink.webhooks)           # the Teams card arrived

    @pytest.mark.asyncio
    async def test_one_failing_method_does_not_stop_the_others_or_repeat_them(self, monkeypatch):
        sink = Sink(monkeypatch)
        await add_channel("webhook", "Raw feed")
        await add_channel("email", "Mail")
        sink.fail_email = True
        aid = await _alert()
        await n.deliver_pending(AsyncSessionLocal)
        a = await _get(aid)
        assert len(sink.webhooks) == 1 and a.notified_at is None and a.notify_error.startswith("Mail:")

    @pytest.mark.asyncio
    async def test_adding_or_removing_a_method_takes_effect_on_the_next_cycle(self, monkeypatch):
        sink = Sink(monkeypatch)
        a1 = await _alert(key="a1")
        assert await n.deliver_pending(AsyncSessionLocal) == 0           # nothing set up yet, nothing marked
        assert (await _get(a1)).notified_at is None
        c = await add_channel("webhook", "Raw feed")
        await n.deliver_pending(AsyncSessionLocal)
        assert len(sink.webhooks) == 1
        async with AsyncSessionLocal() as db:
            await channels.delete(db, c.id)
        await _alert(key="a2")
        assert await n.deliver_pending(AsyncSessionLocal) == 0 and len(sink.webhooks) == 1

    @pytest.mark.asyncio
    async def test_a_removed_method_does_not_block_the_recovery_notice(self, monkeypatch):
        sink = Sink(monkeypatch)
        keep, gone = await add_channel("webhook", "Keep"), await add_channel("slack", "Gone")
        aid = await _alert(kind="capture_down")
        await n.deliver_pending(AsyncSessionLocal)
        async with AsyncSessionLocal() as db:
            await channels.delete(db, gone.id)
            (await db.get(Alert, aid)).resolved_at = _now()
            await db.commit()
        await n.deliver_pending(AsyncSessionLocal)
        assert (await _get(aid)).resolved_notified_at is not None
        assert [("event" in p) for p in sink.webhooks] == [True, False, True]       # created x2 (one slack), resolved on Keep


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
        assert a.notified_at is None and "Ops hook" in a.notify_error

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
        await add_channel("email", "Ops mail", config={"host": "smtp.example.com", "port": 587,
                                                       "security": "starttls", "to": "a@example.com, b@example.com"})
        sink.refused = 1
        aid = await _alert()
        await n.deliver_pending(AsyncSessionLocal)
        a = await _get(aid)
        assert a.notified_at is not None and "refused 1 of 2" in a.notify_error

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("no_wait")
    async def test_recovery_retries_only_the_channel_that_missed_it(self, sink, monkeypatch):
        await add_channel("email", "Ops mail")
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
    async def test_resolved_alert_below_the_alert_level_is_not_picked_up_again(self, monkeypatch):
        sink = Sink(monkeypatch)
        await add_channel("webhook", "Critical only", min_severity="critical")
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
