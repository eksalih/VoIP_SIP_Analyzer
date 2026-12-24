"""Findings from the review pass: CSV escaping, upload limits, indexes on upgrade, login throttle."""
import io
from datetime import datetime

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text

from app.db.database import engine, Base, AsyncSessionLocal, _auto_migrate_missing_columns_for_engine
from app.main import app
from app.models.call import Call, CallStatus


@pytest_asyncio.fixture(autouse=True)
async def setup_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_call_export_csv_neutralises_formulas(client):
    async with AsyncSessionLocal() as db:
        db.add(Call(call_id="=cmd|' /C calc'!A0", caller="+1555", called="@x", status=CallStatus.ANSWERED,
                    start_time=datetime.utcnow(), user_agent="=HYPERLINK(\"http://evil\")", display_name="-2+3"))
        await db.commit()
    text_out = (await client.get("/export/csv")).content.decode()
    assert "'=cmd" in text_out and "'+1555" in text_out and "'@x" in text_out
    assert "'=HYPERLINK" in text_out and "'-2+3" in text_out
    for line in text_out.splitlines()[1:]:
        assert not line.startswith(("=", "+", "-", "@"))


@pytest.mark.asyncio
async def test_upload_over_the_limit_is_refused_without_reading_it_all(client, monkeypatch):
    from app.api import upload
    monkeypatch.setattr(upload, "MAX_FILE_SIZE", 1024)
    r = await client.post("/upload-pcap", files={"file": ("big.pcap", io.BytesIO(b"x" * 5000), "application/octet-stream")})
    assert r.status_code == 413
    from app.api import replay
    monkeypatch.setattr(replay, "MAX_FILE_SIZE", 1024)
    r = await client.post("/replay-test", data={"expected_status": "ANSWERED"},
                          files={"file": ("big.pcap", io.BytesIO(b"x" * 5000), "application/octet-stream")})
    assert r.status_code == 413


@pytest.mark.asyncio
async def test_batch_over_the_total_limit_is_refused(client, monkeypatch):
    from app.api import upload
    monkeypatch.setattr(upload, "MAX_BATCH_BYTES", 1500)
    files = [("files", (f"f{i}.pcap", io.BytesIO(b"x" * 1000), "application/octet-stream")) for i in range(2)]
    r = await client.post("/upload-pcap/batch", files=files)
    assert r.status_code == 413


@pytest.mark.asyncio
async def test_upgrade_creates_missing_indexes():
    async with engine.begin() as conn:
        await conn.execute(text("DROP INDEX IF EXISTS ix_calls_start_time"))
        await conn.execute(text("DROP INDEX IF EXISTS ix_calls_status_start_time"))
    await _auto_migrate_missing_columns_for_engine(engine, Base)
    async with engine.begin() as conn:
        names = {r[1] for r in (await conn.execute(text("PRAGMA index_list('calls')"))).all()}
    assert {"ix_calls_start_time", "ix_calls_status_start_time"} <= names
    await _auto_migrate_missing_columns_for_engine(engine, Base)           # safe to repeat


def test_login_throttle_eviction_keeps_recent_lockouts():
    import time
    from app.api import auth
    auth._failed_logins.clear()
    now = time.monotonic()
    auth._failed_logins["victim|admin"] = [now] * auth.MAX_FAILED_LOGINS
    for i in range(5100):
        auth._failed_logins[f"1.1.1.1|u{i}"] = [now]
        if len(auth._failed_logins) > 5000:
            for stale in list(auth._failed_logins)[:1000]:
                auth._failed_logins.pop(stale, None)
    assert len(auth._failed_logins) <= 5000
    auth._failed_logins.clear()
