"""Department supervisors: limited to their departments' extensions; the listen switch is per supervisor."""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.models.department import Department
from app.models.user import User
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth
NOW = datetime.utcnow()


@pytest_asyncio.fixture(autouse=True)
async def world(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        sales = Department(name="Sales", extensions="1001,1002")
        support = Department(name="Support", extensions="2001")
        db.add_all([sales, support])
        await db.flush()
        db.add_all([
            User(username="root", role="admin", password_hash=hash_password("x")),
            User(username="all", role="supervisor", password_hash=hash_password("x")),
            User(username="salesboss", role="supervisor", department_ids=str(sales.id), can_listen=True, password_hash=hash_password("x")),
            User(username="quietboss", role="supervisor", department_ids=str(sales.id), can_listen=False, password_hash=hash_password("x")),
            User(username="both", role="supervisor", department_ids=f"{sales.id},{support.id}", password_hash=hash_password("x")),
        ])
        for cid, a, b in (("s1", "1001", "9000"), ("s2", "9001", "1002"), ("t1", "2001", "9002"), ("x1", "7000", "7001")):
            db.add(Call(call_id=cid, caller=a, called=b, status=CallStatus.ANSWERED, source="live",
                        start_time=NOW - timedelta(minutes=5), talk_duration=30))
        await db.flush()
        ids = {c.call_id: c.id for c in (await db.execute(select(Call))).scalars()}
        db.add(Alert(kind="poor_quality", severity="warning", title="mine", dedupe_key="k1", call_id=ids["s1"]))
        db.add(Alert(kind="poor_quality", severity="warning", title="theirs", dedupe_key="k2", call_id=ids["t1"]))
        db.add(Alert(kind="capture_down", severity="critical", title="capture", dedupe_key="k3"))
        await db.commit()
        users = {u.username: u.id for u in (await db.execute(select(User))).scalars()}
        depts = {d.name: d.id for d in (await db.execute(select(Department))).scalars()}
    app.state.t = (ids, users, depts)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


def hdr(name):
    return {"Authorization": f"Bearer {create_token(app.state.t[1][name])}"}


@pytest_asyncio.fixture
async def c():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.asyncio
async def test_sees_only_own_departments_calls(c):
    got = lambda r: sorted(x["call_id"] for x in r.json())
    assert got(await c.get("/calls", headers=hdr("salesboss"))) == ["s1", "s2"]
    assert got(await c.get("/calls", headers=hdr("both"))) == ["s1", "s2", "t1"]
    assert len(await_json(await c.get("/calls", headers=hdr("all")))) == 4                  # unlimited supervisor unchanged
    ids = app.state.t[0]
    assert (await c.get(f"/calls/{ids['s1']}", headers=hdr("salesboss"))).status_code == 200
    assert (await c.get(f"/calls/{ids['t1']}", headers=hdr("salesboss"))).status_code == 404


def await_json(r):
    return r.json()


@pytest.mark.asyncio
async def test_global_pages_closed_but_overview_and_recordings_open(c):
    h = hdr("salesboss")
    assert (await c.get("/analytics", headers=h)).status_code == 403
    assert (await c.get("/capture-files", headers=h)).status_code == 403
    assert (await c.get("/export/csv", headers=h)).status_code in (403, 404, 405)
    assert (await c.post("/upload-pcap", headers=h)).status_code == 403
    o = (await c.get("/overview", headers=h)).json()
    assert o["total"] == 2
    assert "Calls,2" in (await c.get("/overview/export?format=csv", headers=h)).text            # the export is limited too
    me = (await c.get("/auth/me", headers=h)).json()
    assert "alerts.view" in me["permissions"] and "calls.view_all" not in me["permissions"] and "calls.listen" in me["permissions"]
    assert "calls.listen" not in (await c.get("/auth/me", headers=hdr("quietboss"))).json()["permissions"]


@pytest.mark.asyncio
async def test_alerts_limited_to_departments(c):
    titles = lambda r: sorted(a["title"] for a in r.json())
    assert titles(await c.get("/alerts", headers=hdr("salesboss"))) == ["mine"]
    assert (await c.get("/alerts/count", headers=hdr("salesboss"))).json() == {"open": 1}
    assert titles(await c.get("/alerts", headers=hdr("all"))) == ["capture", "mine", "theirs"]
    ids = {a["title"]: a["id"] for a in (await c.get("/alerts", headers=hdr("all"))).json()}
    assert (await c.post(f"/alerts/{ids['theirs']}/acknowledge", headers=hdr("salesboss"))).status_code == 404
    assert (await c.post("/alerts/acknowledge-all", headers=hdr("salesboss"))).json() == {"acknowledged": 1}
    assert (await c.get("/alerts/count", headers=hdr("all"))).json() == {"open": 2}


@pytest.mark.asyncio
async def test_admin_assigns_departments_and_listen_switch(c):
    h = hdr("root")
    sales = app.state.t[2]["Sales"]
    r = await c.post("/users", headers=h, json={"username": "newsup", "password": "password1", "role": "supervisor",
                                               "department_ids": [sales, sales], "can_listen": True})
    assert r.status_code == 201 and r.json()["department_ids"] == [sales] and r.json()["can_listen"] is True
    uid = r.json()["id"]
    assert (await c.patch(f"/users/{uid}", headers=h, json={"department_ids": [9999]})).status_code == 422
    r = await c.patch(f"/users/{uid}", headers=h, json={"department_ids": [], "can_listen": False})
    assert r.json()["department_ids"] == [] and r.json()["can_listen"] is False
    r = await c.patch(f"/users/{uid}", headers=h, json={"department_ids": [sales], "can_listen": True})
    r = await c.patch(f"/users/{uid}", headers=h, json={"role": "user"})                    # no longer a supervisor
    assert r.json()["department_ids"] == [] and r.json()["can_listen"] is False
    assert (await c.post("/users", headers=hdr("salesboss"), json={"username": "z", "password": "password1"})).status_code == 403


@pytest.mark.asyncio
async def test_cannot_delete_a_department_a_supervisor_depends_on(c):
    h = hdr("root")
    r = await c.delete(f"/departments/{app.state.t[2]['Sales']}", headers=h)
    assert r.status_code == 409 and "salesboss" in r.json()["detail"]
    assert (await c.delete(f"/departments/{app.state.t[2]['Support']}", headers=h)).status_code == 409   # 'both' has it
