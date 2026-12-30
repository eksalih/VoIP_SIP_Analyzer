from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.call import Call, CallStatus

NOW = datetime.utcnow()


def call(cid, caller, called, status, mins_ago):
    return Call(call_id=cid, caller=caller, called=called, status=status, start_time=NOW - timedelta(minutes=mins_ago))


@pytest_asyncio.fixture
async def client():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add_all([
            call("a1", "0501", "1001", CallStatus.MISSED, 300),
            call("a2", "0501", "1002", CallStatus.MISSED, 200),     # same caller, newer
            call("b1", "0502", "1001", CallStatus.MISSED, 250),     # called back below
            call("b2", "1001", "0502", CallStatus.ANSWERED, 100),
            call("c1", "0503", "1001", CallStatus.MISSED, 90),
            call("c0", "0503", "1001", CallStatus.ANSWERED, 400),   # answered BEFORE the miss: still pending
            call("d1", "0504", "1001", CallStatus.REJECTED, 50),    # not missed
        ])
        await db.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.mark.asyncio
async def test_groups_by_caller_and_drops_called_back(client):
    rows = (await client.get("/followups")).json()["callers"]
    assert [r["caller"] for r in rows] == ["0503", "0501"]           # newest miss first; 0502 was called back
    r = {x["caller"]: x for x in rows}
    assert r["0501"]["count"] == 2
    assert [e["extension"] for e in r["0501"]["extensions"]] == ["1002", "1001"]


@pytest.mark.asyncio
async def test_mark_done_hides_calls_and_is_repeatable(client):
    rows = (await client.get("/followups")).json()["callers"]
    ids = next(x for x in rows if x["caller"] == "0501")["call_ids"]
    assert (await client.post("/followups/done", json={"call_ids": ids})).json() == {"marked": 2}
    assert (await client.post("/followups/done", json={"call_ids": ids})).json() == {"marked": 0}
    assert [x["caller"] for x in (await client.get("/followups")).json()["callers"]] == ["0503"]


@pytest.mark.asyncio
async def test_rejects_empty_and_bad_window(client):
    assert (await client.post("/followups/done", json={"call_ids": []})).status_code == 422
    assert (await client.get("/followups?days=99")).status_code == 422
