"""Retention of call history and the audit log: off by default, removes everything tied to old calls, leaves new ones."""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.db.database import engine, Base, AsyncSessionLocal
from app.models.alert import Alert
from app.models.audit_log import AuditLog
from app.models.call import Call, CallStatus
from app.models.followup import FollowupDone
from app.models.rtp_stream import RTPStream
from app.models.sip_event import SIPEvent
from app.services import app_settings
from app.services.retention import run_data_retention

NOW = datetime(2027, 1, 1, 12, 0, 0)


@pytest_asyncio.fixture(autouse=True)
async def db(tmp_path, monkeypatch):
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    app_settings.clear_cache()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    app_settings.clear_cache()


async def count(model):
    async with AsyncSessionLocal() as s:
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def seed(tmp_path):
    (tmp_path / "old.flac").write_bytes(b"x")
    async with AsyncSessionLocal() as s:
        old = Call(call_id="old", status=CallStatus.ANSWERED, start_time=NOW - timedelta(days=100), audio_path="old.flac")
        new = Call(call_id="new", status=CallStatus.ANSWERED, start_time=NOW - timedelta(days=1))
        live = Call(call_id="live", status=CallStatus.IN_PROGRESS, start_time=NOW - timedelta(days=100))
        s.add_all([old, new, live])
        await s.flush()
        s.add_all([SIPEvent(call_id=old.id, sip_method="INVITE", timestamp=NOW), SIPEvent(call_id=new.id, sip_method="INVITE", timestamp=NOW),
                   RTPStream(call_id=old.id, ssrc="1"), Alert(kind="poor_quality", severity="warning", title="t", dedupe_key="a", call_id=old.id),
                   Alert(kind="capture_down", severity="critical", title="c", dedupe_key="b", created_at=NOW - timedelta(days=100)),
                   FollowupDone(call_id="old"),
                   AuditLog(action="x", timestamp=NOW - timedelta(days=400)), AuditLog(action="y", timestamp=NOW - timedelta(days=1))])
        await s.commit()


@pytest.mark.asyncio
async def test_off_by_default_keeps_everything(tmp_path):
    await seed(tmp_path)
    r = await run_data_retention(AsyncSessionLocal, NOW)
    assert (r.calls, r.audit) == (0, 0) and await count(Call) == 3 and await count(AuditLog) == 2


@pytest.mark.asyncio
async def test_removes_old_calls_and_what_hangs_off_them(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLS_RETENTION_DAYS", "90")
    monkeypatch.setenv("AUDIT_RETENTION_DAYS", "365")
    await seed(tmp_path)
    r = await run_data_retention(AsyncSessionLocal, NOW)
    assert (r.calls, r.audit) == (1, 1)
    async with AsyncSessionLocal() as s:
        assert sorted((await s.execute(select(Call.call_id))).scalars()) == ["live", "new"]      # a call in progress is never removed
    assert await count(SIPEvent) == 1 and await count(RTPStream) == 0 and await count(FollowupDone) == 0
    assert await count(Alert) == 0                                                                   # the call's alert and the old capture alert
    assert await count(AuditLog) == 1 and not (tmp_path / "old.flac").exists()


@pytest.mark.asyncio
async def test_a_tiny_limit_is_raised_to_the_minimum(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLS_RETENTION_DAYS", "1")              # would delete yesterday's call; the floor is 7 days
    await seed(tmp_path)
    await run_data_retention(AsyncSessionLocal, NOW)
    async with AsyncSessionLocal() as s:
        assert "new" in set((await s.execute(select(Call.call_id))).scalars())
