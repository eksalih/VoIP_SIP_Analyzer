"""Settings managed in the app: stored in the database, secrets encrypted and never returned,
validated, used by notifications and the summary, with the environment as a fallback."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.app_setting import AppSetting
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services import app_settings as st
from app.services import notifications as n
from app.services import reports
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth

SECRET_URL = "https://hooks.example/T000/SECRET-TOKEN"


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "test-secret")
    for k in list(st.SPECS):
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


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _h(name):
    async with AsyncSessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.username == name))).scalar_one()
    return {"Authorization": f"Bearer {create_token(uid)}"}


async def _put(client, values, who="root"):
    return await client.put("/settings", json={"values": values}, headers=await _h(who))


class TestApi:
    @pytest.mark.asyncio
    async def test_admin_only(self, client):
        assert (await client.get("/settings", headers=await _h("sup"))).status_code == 403
        assert (await _put(client, {"REPORT_HOUR": 9}, "sup")).status_code == 403
        assert (await client.get("/settings")).status_code == 401

    @pytest.mark.asyncio
    async def test_save_and_read_back(self, client):
        r = await _put(client, {"REPORT_SCHEDULE": "weekly", "REPORT_HOUR": 7, "NOTIFY_SMTP_STARTTLS": False,
                                "NOTIFY_EMAIL_TO": "a@x.com; b@x.com"})
        assert r.status_code == 200
        s = r.json()["settings"]
        assert s["REPORT_SCHEDULE"] == {"source": "app", "value": "weekly"}
        assert s["REPORT_HOUR"]["value"] == "7"
        assert s["NOTIFY_SMTP_STARTTLS"]["value"] == "false"
        assert s["NOTIFY_EMAIL_TO"]["value"] == "a@x.com, b@x.com"
        assert s["REPORT_TOP_N"]["source"] == "default"

    @pytest.mark.asyncio
    async def test_secrets_are_encrypted_and_never_returned(self, client):
        r = await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL, "NOTIFY_SMTP_PASSWORD": "hunter2-pass"})
        text = r.text + (await client.get("/settings", headers=await _h("root"))).text
        assert SECRET_URL not in text and "hunter2-pass" not in text and "SECRET-TOKEN" not in text
        assert r.json()["settings"]["NOTIFY_WEBHOOK_URL"] == {"source": "app", "set": True}
        async with AsyncSessionLocal() as db:
            rows = {x.key: x.value for x in (await db.execute(select(AppSetting))).scalars().all()}
        assert rows["NOTIFY_WEBHOOK_URL"].startswith("enc:") and "SECRET-TOKEN" not in rows["NOTIFY_WEBHOOK_URL"]
        assert "hunter2-pass" not in rows["NOTIFY_SMTP_PASSWORD"]
        assert n.webhook_configured() and st.get("NOTIFY_SMTP_PASSWORD") == "hunter2-pass"

    @pytest.mark.asyncio
    async def test_a_secret_left_out_is_kept_and_empty_clears_it(self, client):
        await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL})
        await _put(client, {"REPORT_HOUR": 6})                          # secret not sent
        assert n.webhook_configured()
        r = await _put(client, {"NOTIFY_WEBHOOK_URL": ""})
        assert r.json()["settings"]["NOTIFY_WEBHOOK_URL"]["set"] is False and not n.webhook_configured()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("values,fragment", [
        ({"NOPE": "x"}, "not a setting"),
        ({"REPORT_HOUR": 25}, "between 0 and 23"),
        ({"REPORT_HOUR": "soon"}, "whole number"),
        ({"REPORT_SCHEDULE": "hourly"}, "one of"),
        ({"REPORT_TIMEZONE": "Mars/Base"}, "time zone"),
        ({"NOTIFY_EMAIL_TO": "not-an-address"}, "email addresses"),
        ({"NOTIFY_WEBHOOK_URL": "ftp://x"}, "http"),
        ({"REPORT_SECTIONS": "calls,secrets"}, "unknown"),
        ({"REPORT_CHANNELS": "sms"}, "webhook and/or email"),
        ({"NOTIFY_SMTP_HOST": "a\nb"}, "one line"),
    ])
    async def test_bad_values_are_refused_and_nothing_is_saved(self, client, values, fragment):
        r = await _put(client, {"REPORT_TOP_N": 3, **values})
        assert r.status_code == 422 and fragment in r.json()["detail"]
        async with AsyncSessionLocal() as db:
            assert (await db.execute(select(AppSetting))).scalars().all() == []

    @pytest.mark.asyncio
    async def test_audit_names_the_settings_but_never_values(self, client):
        await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL, "REPORT_HOUR": 5})
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AuditLog).where(AuditLog.action == "settings.update"))).scalar_one()
        assert "NOTIFY_WEBHOOK_URL" in row.detail and "REPORT_HOUR" in row.detail
        assert "SECRET" not in row.detail and "5" not in row.detail.replace("REPORT_HOUR", "")


class TestUse:
    @pytest.mark.asyncio
    async def test_environment_is_the_fallback_and_saved_values_win(self, client, monkeypatch):
        monkeypatch.setenv("NOTIFY_MIN_SEVERITY", "critical")
        assert n.min_severity() == "critical" and st.source("NOTIFY_MIN_SEVERITY") == "environment"
        await _put(client, {"NOTIFY_MIN_SEVERITY": "warning"})
        assert n.min_severity() == "warning" and st.source("NOTIFY_MIN_SEVERITY") == "app"

    @pytest.mark.asyncio
    async def test_settings_survive_a_restart(self, client):
        await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL, "REPORT_SCHEDULE": "daily"})
        st.clear_cache()                                      # as after a restart
        assert not n.webhook_configured()
        await st.refresh(AsyncSessionLocal)
        assert n.webhook_configured() and reports.schedule() == "daily"

    @pytest.mark.asyncio
    async def test_a_secret_that_cannot_be_decrypted_is_treated_as_unset(self, client, monkeypatch):
        await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL, "REPORT_HOUR": 6})
        monkeypatch.setenv("AUTH_SECRET", "a-different-secret")
        await st.refresh(AsyncSessionLocal)
        assert not n.webhook_configured() and reports.report_hour() == 6

    @pytest.mark.asyncio
    async def test_summary_contents_follow_the_chosen_sections(self, client):
        await _put(client, {"REPORT_SECTIONS": "calls,alerts"})
        _, body = await reports.build_report(AsyncSessionLocal, "daily")
        assert "Alerts" in body or "alerts" in body
        assert "Answer rate" not in body and "Busiest" not in body and "Average talk" not in body
        await _put(client, {"REPORT_SECTIONS": "alerts"})
        _, body = await reports.build_report(AsyncSessionLocal, "daily")
        assert "No calls were seen" not in body

    @pytest.mark.asyncio
    async def test_summary_goes_only_to_the_chosen_channel_and_recipients(self, client, monkeypatch):
        sent = {"webhook": [], "email": []}

        async def post(payload):
            sent["webhook"].append(payload)

        async def email(subject, body, recipients=None):
            sent["email"].append(recipients)
            return 0
        monkeypatch.setattr(n, "_post_webhook", post)
        monkeypatch.setattr(n, "_send_email", email)
        await _put(client, {"NOTIFY_WEBHOOK_URL": SECRET_URL, "NOTIFY_SMTP_HOST": "mail.example",
                            "NOTIFY_EMAIL_TO": "ops@x.com", "REPORT_CHANNELS": "email",
                            "REPORT_EMAIL_TO": "boss@x.com"})
        r = await reports.send_report(AsyncSessionLocal, "daily")
        assert r["channels"] == {"email": "ok"}
        assert sent["webhook"] == [] and sent["email"] == [["boss@x.com"]]
        await _put(client, {"REPORT_CHANNELS": "", "REPORT_EMAIL_TO": ""})
        r = await reports.send_report(AsyncSessionLocal, "daily")
        assert r["channels"] == {"webhook": "ok", "email": "ok"} and sent["email"][-1] is None
