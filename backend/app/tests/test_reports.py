"""Scheduled summary: report text, when it is due, sent once, retry limits, and admin-only API."""
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import select
from httpx import AsyncClient, ASGITransport

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.models.user import User
from app.services import channels
from app.services import notifications as n
from app.services import reports
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    for k in ("REPORT_SCHEDULE", "REPORT_HOUR", "REPORT_TIMEZONE", "NOTIFY_BASE_URL"):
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


async def _calls():
    async with AsyncSessionLocal() as db:
        t = _now() - timedelta(hours=2)
        for i, (st, called) in enumerate([(CallStatus.ANSWERED, "2001"), (CallStatus.ANSWERED, "2001"),
                                          (CallStatus.MISSED, "2002")]):
            db.add(Call(call_id=f"c{i}", caller="1001", called=called, status=st, start_time=t,
                        talk_duration=90 if st == CallStatus.ANSWERED else None))
        db.add(Alert(kind="poor_quality", severity="critical", title="x", dedupe_key="k", created_at=_now()))
        await db.commit()


class TestReportText:
    @pytest.mark.asyncio
    async def test_daily_report_summarises_calls_and_alerts(self):
        await _calls()
        subject, body = await reports.build_report(AsyncSessionLocal, "daily")
        assert subject == "Magicalsip daily summary"
        assert "Calls: 3 (answered 2, missed 1)" in body
        assert "Answer rate: 66.7%" in body
        assert "Average talk time: 1m 30s" in body
        assert "Most missed: 2002 (1)" in body
        assert "Alerts raised: 1 (1 critical)" in body

    @pytest.mark.asyncio
    async def test_quiet_period_says_so(self):
        _, body = await reports.build_report(AsyncSessionLocal, "weekly")
        assert "No calls were seen." in body and "No alerts were raised." in body
        assert "Last 7 days" in body


class TestDue:
    def test_off_and_before_the_hour_are_not_due(self, monkeypatch):
        monkeypatch.setenv("REPORT_HOUR", "8")
        d = datetime(2026, 12, 21, 7, 59, tzinfo=timezone.utc)            # a Monday
        assert not reports.is_due("off", d, None)
        assert not reports.is_due("daily", d, None)
        assert reports.is_due("daily", d.replace(hour=8), None)

    def test_not_due_again_once_sent_and_weekly_only_on_monday(self, monkeypatch):
        monkeypatch.setenv("REPORT_HOUR", "8")
        mon = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        assert not reports.is_due("daily", mon, reports.period_key("daily", mon))
        assert reports.is_due("weekly", mon, None)
        assert not reports.is_due("weekly", mon + timedelta(days=1), None)
        assert not reports.is_due("weekly", mon, reports.period_key("weekly", mon))

    def test_bad_settings_fall_back(self, monkeypatch):
        monkeypatch.setenv("REPORT_HOUR", "abc")
        monkeypatch.setenv("REPORT_TIMEZONE", "Not/AZone")
        monkeypatch.setenv("REPORT_SCHEDULE", "hourly")
        assert reports.report_hour() == 8 and str(reports.report_tz()) == "UTC" and reports.schedule() == "off"


@pytest_asyncio.fixture
async def webhook(monkeypatch):
    sent = []
    monkeypatch.setenv("REPORT_SCHEDULE", "daily")
    monkeypatch.setenv("REPORT_HOUR", "8")

    async def post(url, payload):
        sent.append(payload)
    monkeypatch.setattr(n, "_post_webhook", post)
    async with AsyncSessionLocal() as db:
        await channels.create(db, {"type": "webhook", "name": "Ops hook", "config": {"url": "https://hooks.example/x"}}, "root")
    return sent


class TestSchedule:
    @pytest.mark.asyncio
    async def test_sent_once_per_day(self, webhook):
        mon = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        assert (await reports.run_due_report(AsyncSessionLocal, mon))["channels"] == {"Ops hook": "ok"}
        assert await reports.run_due_report(AsyncSessionLocal, mon + timedelta(hours=3)) is None
        assert len(webhook) == 1 and webhook[0]["event"] == "report.summary"
        # next day it is due again
        assert await reports.run_due_report(AsyncSessionLocal, mon + timedelta(days=1)) is not None
        assert len(webhook) == 2

    @pytest.mark.asyncio
    async def test_failure_retries_every_15_minutes_then_gives_up(self, monkeypatch, webhook):
        async def boom(url, payload):
            raise RuntimeError("down")
        monkeypatch.setattr(n, "_post_webhook", boom)
        t = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        assert (await reports.run_due_report(AsyncSessionLocal, t))["channels"] == {"Ops hook": "failed"}
        assert await reports.run_due_report(AsyncSessionLocal, t + timedelta(minutes=5)) is None   # too soon
        await reports.run_due_report(AsyncSessionLocal, t + timedelta(minutes=16))
        await reports.run_due_report(AsyncSessionLocal, t + timedelta(minutes=32))                 # 3rd and last try
        assert await reports.run_due_report(AsyncSessionLocal, t + timedelta(minutes=50)) is None  # gave up for today

    @pytest.mark.asyncio
    async def test_no_channel_configured_marks_the_period_done(self, monkeypatch):
        monkeypatch.setenv("REPORT_SCHEDULE", "daily")
        t = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        assert (await reports.run_due_report(AsyncSessionLocal, t))["configured"] is False
        assert await reports.run_due_report(AsyncSessionLocal, t + timedelta(minutes=20)) is None

    @pytest.mark.asyncio
    async def test_timezone_decides_the_hour(self, webhook, monkeypatch):
        monkeypatch.setenv("REPORT_TIMEZONE", "Asia/Dubai")          # UTC+4
        assert await reports.run_due_report(AsyncSessionLocal, datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)) is None  # 07:00 local
        assert await reports.run_due_report(AsyncSessionLocal, datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)) is not None  # 08:00


class TestApi:
    @pytest_asyncio.fixture
    async def client(self):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c

    async def _h(self, name):
        async with AsyncSessionLocal() as db:
            uid = (await db.execute(select(User.id).where(User.username == name))).scalar_one()
        return {"Authorization": f"Bearer {create_token(uid)}"}

    @pytest.mark.asyncio
    async def test_admin_only(self, client):
        for path in ("/reports/status", "/reports/preview"):
            assert (await client.get(path, headers=await self._h("sup"))).status_code == 403
        assert (await client.post("/reports/send-now", headers=await self._h("sup"))).status_code == 403
        r = await client.get("/reports/status", headers=await self._h("root"))
        assert r.status_code == 200 and r.json()["schedule"] == "off"

    @pytest.mark.asyncio
    async def test_send_now_reports_missing_channels_and_is_audited(self, client):
        r = await client.post("/reports/send-now", headers=await self._h("root"))
        assert r.json() == {"configured": False, "channels": {}, "errors": {}}
        p = await client.get("/reports/preview", headers=await self._h("root"), params={"period": "weekly"})
        assert "Last 7 days" in p.json()["body"]
