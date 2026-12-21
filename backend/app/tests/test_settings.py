"""General settings managed in the app: stored in the database, validated, used by the alert,
retention and summary code, with the environment as a fallback. Notification methods have their
own tests (test_notifications.py)."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.app_setting import AppSetting
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services import alerts, app_settings as st, channels, reports, retention
from app.services import notifications as n
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth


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
        r = await _put(client, {"REPORT_SCHEDULE": "weekly", "REPORT_HOUR": 7, "ALERTS_ENABLED": False,
                                "ALERT_MOS_WARN": "3.5", "RECORDINGS_RETENTION_DAYS": 90,
                                "NOTIFY_BASE_URL": "https://sip.example.com"})
        assert r.status_code == 200
        s = r.json()["settings"]
        assert s["REPORT_SCHEDULE"] == {"source": "app", "value": "weekly"}
        assert s["REPORT_HOUR"]["value"] == "7" and s["ALERTS_ENABLED"]["value"] == "false"
        assert s["ALERT_MOS_WARN"]["value"] == "3.5" and s["RECORDINGS_RETENTION_DAYS"]["value"] == "90"
        assert s["REPORT_TOP_N"]["source"] == "default"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("values,fragment", [
        ({"NOPE": "x"}, "not a setting"),
        ({"NOTIFY_WEBHOOK_URL": "https://x"}, "not a setting"),           # moved to notification methods
        ({"REPORT_HOUR": 25}, "between 0 and 23"),
        ({"REPORT_HOUR": "soon"}, "whole number"),
        ({"REPORT_SCHEDULE": "hourly"}, "one of"),
        ({"REPORT_TIMEZONE": "Mars/Base"}, "time zone"),
        ({"NOTIFY_BASE_URL": "ftp://x"}, "http"),
        ({"REPORT_SECTIONS": "calls,secrets"}, "unknown"),
        ({"ALERT_MOS_WARN": "high"}, "must be a number"),
        ({"ALERT_MOS_CRIT": "9"}, "between 1 and 4.5"),
        ({"RECORDINGS_RETENTION_DAYS": -1}, "between 0 and 3650"),
        ({"NOTIFY_BASE_URL": "http://a\nb"}, "one line"),
    ])
    async def test_bad_values_are_refused_and_nothing_is_saved(self, client, values, fragment):
        r = await _put(client, {"REPORT_TOP_N": 3, **values})
        assert r.status_code == 422 and fragment in r.json()["detail"]
        async with AsyncSessionLocal() as db:
            assert (await db.execute(select(AppSetting))).scalars().all() == []

    @pytest.mark.asyncio
    async def test_audit_names_the_settings_but_never_values(self, client):
        await _put(client, {"NOTIFY_BASE_URL": "https://sip.example.com", "REPORT_HOUR": 5})
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AuditLog).where(AuditLog.action == "settings.update"))).scalar_one()
        assert "NOTIFY_BASE_URL" in row.detail and "REPORT_HOUR" in row.detail and "example.com" not in row.detail


class TestUse:
    @pytest.mark.asyncio
    async def test_environment_is_the_fallback_and_saved_values_win(self, client, monkeypatch):
        monkeypatch.setenv("ALERT_MOS_WARN", "3.2")
        assert alerts._num("ALERT_MOS_WARN", 3.6) == 3.2 and st.source("ALERT_MOS_WARN") == "environment"
        await _put(client, {"ALERT_MOS_WARN": "3.4"})
        assert alerts._num("ALERT_MOS_WARN", 3.6) == 3.4 and st.source("ALERT_MOS_WARN") == "app"

    @pytest.mark.asyncio
    async def test_alerts_can_be_switched_off_and_retention_limits_changed(self, client):
        assert alerts.alerts_enabled() and retention.retention_settings() == (180, 0.0)
        await _put(client, {"ALERTS_ENABLED": False, "RECORDINGS_RETENTION_DAYS": 30, "RECORDINGS_MAX_GB": 50})
        assert not alerts.alerts_enabled() and retention.retention_settings() == (30, 50.0)

    @pytest.mark.asyncio
    async def test_settings_survive_a_restart(self, client):
        await _put(client, {"REPORT_SCHEDULE": "daily", "REPORT_HOUR": 6})
        st.clear_cache()                                      # as after a restart
        assert reports.schedule() == "off"
        await n.refresh_all(AsyncSessionLocal)
        assert reports.schedule() == "daily" and reports.report_hour() == 6

    @pytest.mark.asyncio
    async def test_summary_contents_follow_the_chosen_sections(self, client):
        await _put(client, {"REPORT_SECTIONS": "calls,alerts"})
        _, body = await reports.build_report(AsyncSessionLocal, "daily")
        assert "Answer rate" not in body and "Busiest" not in body and "Average talk" not in body
        await _put(client, {"REPORT_SECTIONS": "alerts"})
        _, body = await reports.build_report(AsyncSessionLocal, "daily")
        assert "No calls were seen" not in body and "No alerts were raised" in body

    @pytest.mark.asyncio
    async def test_summary_goes_only_to_methods_set_to_receive_it(self, client, monkeypatch):
        sent = []

        async def post(url, payload):
            sent.append(url)

        async def email(cfg, subject, body):
            sent.append(cfg["to"])
            return 0
        monkeypatch.setattr(n, "_post_webhook", post)
        monkeypatch.setattr(n, "_send_email", email)
        async with AsyncSessionLocal() as db:
            await channels.create(db, {"type": "slack", "name": "Alerts only", "for_summary": False,
                                       "config": {"url": "https://hooks.example/a"}}, "root")
            await channels.create(db, {"type": "email", "name": "Boss", "for_alerts": False,
                                       "config": {"host": "h.example.com", "to": "boss@x.com"}}, "root")
            await channels.create(db, {"type": "teams", "name": "Off", "enabled": False,
                                       "config": {"url": "https://hooks.example/off"}}, "root")
        r = await reports.send_report(AsyncSessionLocal, "daily")
        assert r["channels"] == {"Boss": "ok"} and sent == ["boss@x.com"]
