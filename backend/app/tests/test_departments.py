"""Departments: validation, permissions, and their own alert thresholds."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.alert import Alert
from app.models.department import Department
from app.models.user import User
from app.services.alerts import evaluate_calls
from app.services.quality import estimate_mos
from app.services.security import create_token, hash_password
from app.tests.test_alerts import _add_call, _stream

pytestmark = pytest.mark.real_auth


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add(User(username="root", role="admin", password_hash=hash_password("x")))
        db.add(User(username="sam", role="user", extensions="1001", password_hash=hash_password("x")))
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def _h(name):
    async with AsyncSessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.username == name))).scalar_one()
    return {"Authorization": f"Bearer {create_token(uid)}"}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_admin_only_and_crud(client):
    assert (await client.get("/departments", headers=await _h("sam"))).status_code == 403
    h = await _h("root")
    r = await client.post("/departments", headers=h, json={"name": " Sales ", "extensions": "2001, 2002\n2003", "mos_warn": 4.0})
    assert r.status_code == 201 and r.json()["extensions"] == ["2001", "2002", "2003"] and r.json()["name"] == "Sales"
    did = r.json()["id"]
    r = await client.put(f"/departments/{did}", headers=h, json={"name": "Sales", "extensions": "2001"})
    assert r.json()["extensions"] == ["2001"] and r.json()["mos_warn"] is None
    assert (await client.delete(f"/departments/{did}", headers=h)).status_code == 204
    assert (await client.get("/departments", headers=h)).json()["departments"] == []


@pytest.mark.asyncio
async def test_validation(client):
    h = await _h("root")
    await client.post("/departments", headers=h, json={"name": "Sales", "extensions": "2001"})
    bad = [
        {"name": "  "}, {"name": "x", "extensions": "20 01!"}, {"name": "x", "mos_warn": 9},
        {"name": "x", "one_way_min_seconds": 0}, {"name": "x", "mos_warn": 3.0, "mos_crit": 3.5},
        {"name": "Sales"},                                             # duplicate name
        {"name": "Support", "extensions": "2001"},                     # extension already in Sales
    ]
    for body in bad:
        assert (await client.post("/departments", headers=h, json=body)).status_code == 422, body


@pytest.mark.asyncio
async def test_department_threshold_changes_alerting():
    m = estimate_mos(0.8, 5.0)
    assert 3.6 <= m < 4.4, m                       # fine by the general limit, poor for a strict department
    await _add_call("plain", streams=[_stream(0, loss=0.8)])
    from app.db.database import AsyncSessionLocal as S
    assert await evaluate_calls(S) == 0
    async with S() as db:
        db.add(Department(name="Sales", extensions="2001", mos_warn=4.4))
        await db.commit()
    assert await evaluate_calls(S) == 1
    async with S() as db:
        a = (await db.execute(select(Alert))).scalar_one()
    assert a.title.endswith("[Sales]")
