from datetime import datetime

import pytest

from app.services import app_settings, business_hours
from app.services.app_settings import SettingsError


def rules(**kw):
    base = {"BUSINESS_HOURS_ENABLED": "true", "BUSINESS_DAYS": "mon,tue,wed,thu,fri",
            "BUSINESS_START": "09:00", "BUSINESS_END": "17:00", "BUSINESS_TIMEZONE": "Asia/Dubai"}
    base.update(kw)
    app_settings._cache.update(base)
    return business_hours.load()


@pytest.fixture(autouse=True)
def _clean():
    yield
    app_settings.clear_cache()


def test_off_by_default():
    app_settings.clear_cache()
    assert business_hours.load() is None
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 1, 0)) is False


def test_inside_and_outside_in_local_time():
    r = rules()
    # Wed 2026-12-30 06:00 UTC = 10:00 Dubai -> inside
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 6, 0), r) is False
    # 14:00 UTC = 18:00 Dubai -> after hours
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 14, 0), r) is True
    # end is exclusive, start inclusive
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 13, 0), r) is True
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 5, 0), r) is False


def test_weekend_is_after_hours():
    r = rules()
    # Sat 2026-12-26 06:00 UTC = 10:00 Dubai
    assert business_hours.is_after_hours(datetime(2026, 12, 26, 6, 0), r) is True


def test_overnight_shift_wraps():
    r = rules(BUSINESS_START="22:00", BUSINESS_END="06:00", BUSINESS_TIMEZONE="UTC")
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 23, 0), r) is False
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 3, 0), r) is False
    assert business_hours.is_after_hours(datetime(2026, 12, 30, 12, 0), r) is True


def test_validation():
    assert app_settings.validate({"BUSINESS_START": "9:05"}) == {"BUSINESS_START": "09:05"}
    assert app_settings.validate({"BUSINESS_DAYS": "fri, mon"}) == {"BUSINESS_DAYS": "mon,fri"}
    for bad in ({"BUSINESS_START": "25:00"}, {"BUSINESS_START": "9am"}, {"BUSINESS_DAYS": "funday"},
                {"BUSINESS_DAYS": ","}, {"BUSINESS_TIMEZONE": "Mars/Base"}):
        with pytest.raises(SettingsError):
            app_settings.validate(bad)



# ── through the API ──────────────────────────────────────────────────────────────

import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.call import Call, CallStatus


@pytest_asyncio.fixture
async def client():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        for i, t in enumerate((datetime(2026, 12, 30, 6, 0), datetime(2026, 12, 30, 14, 0), datetime(2026, 12, 26, 6, 0))):
            db.add(Call(call_id=f"bh{i}", caller="1001", called="1002", status=CallStatus.ANSWERED, start_time=t))
        await db.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.mark.asyncio
async def test_flag_filter_and_overview_follow_business_hours(client):
    rows = (await client.get("/calls")).json()
    assert all(c["after_hours"] is False for c in rows)                 # feature off: nothing is flagged
    assert (await client.get("/calls?after_hours=true")).json() == []

    rules()
    flags = {c["call_id"]: c["after_hours"] for c in (await client.get("/calls")).json()}
    assert flags == {"bh0": False, "bh1": True, "bh2": True}
    late = (await client.get("/calls?after_hours=true")).json()
    assert [c["call_id"] for c in late] == ["bh1", "bh2"]
    assert [c["call_id"] for c in (await client.get("/calls?after_hours=true&limit=1&skip=1")).json()] == ["bh2"]
