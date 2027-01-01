"""API keys: read-only, optional department limit, expiry, shown once, stored hashed."""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.api_token import ApiToken
from app.models.audit_log import AuditLog
from app.models.call import Call, CallStatus
from app.models.department import Department
from app.models.user import User
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth
NOW = datetime.utcnow()


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        sales = Department(name="Sales", extensions="1001")
        db.add(sales)
        db.add_all([User(username="root", role="admin", password_hash=hash_password("x")),
                    User(username="sup", role="supervisor", password_hash=hash_password("x"))])
        for cid, a, b in (("s1", "1001", "9000"), ("o1", "7000", "7001")):
            db.add(Call(call_id=cid, caller=a, called=b, status=CallStatus.ANSWERED, source="live", start_time=NOW))
        await db.commit()
        ids = {u.username: u.id for u in (await db.execute(select(User))).scalars()}
        dept = sales.id
    admin = {"Authorization": f"Bearer {create_token(ids['root'])}"}
    sup = {"Authorization": f"Bearer {create_token(ids['sup'])}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c, admin, sup, dept
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.mark.asyncio
async def test_create_shows_key_once_and_stores_only_a_hash(env):
    c, admin, sup, _ = env
    assert (await c.post("/api-keys", headers=sup, json={"name": "x"})).status_code == 403
    made = (await c.post("/api-keys", headers=admin, json={"name": " BI tool "})).json()
    assert made["token"].startswith("msk_") and made["name"] == "BI tool" and made["prefix"] == made["token"][:8]
    assert "token" not in (await c.get("/api-keys", headers=admin)).json()["tokens"][0]
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(ApiToken))).scalar_one()
    assert made["token"] not in (row.token_hash, row.prefix) and len(row.token_hash) == 64


@pytest.mark.asyncio
async def test_key_reads_but_never_writes_or_manages(env):
    c, admin, _, _ = env
    key = (await c.post("/api-keys", headers=admin, json={"name": "BI"})).json()["token"]
    r = await c.get("/calls", headers=bearer(key))
    assert r.status_code == 200 and len(r.json()) == 2
    assert (await c.get("/overview", headers=bearer(key))).status_code == 200
    assert (await c.post("/alerts/acknowledge-all", headers=bearer(key))).status_code == 403          # read-only
    assert (await c.post("/users", headers=bearer(key), json={"username": "z", "password": "password1"})).status_code == 403
    for path in ("/users", "/backups", "/api-keys", "/settings", "/departments"):
        assert (await c.get(path, headers=bearer(key))).status_code == 403, path
    me = (await c.get("/auth/me", headers=bearer(key))).json()
    assert "recordings.play" not in me["permissions"] and "analysis.use" not in me["permissions"]


@pytest.mark.asyncio
async def test_department_limit_recordings_flag_expiry_and_revoking(env):
    c, admin, _, dept = env
    key = (await c.post("/api-keys", headers=admin, json={"name": "Sales feed", "department_ids": [dept], "allow_recordings": True})).json()
    assert [x["call_id"] for x in (await c.get("/calls", headers=bearer(key["token"]))).json()] == ["s1"]
    assert "recordings.play" in (await c.get("/auth/me", headers=bearer(key["token"]))).json()["permissions"]
    assert (await c.post("/api-keys", headers=admin, json={"name": "bad", "department_ids": [999]})).status_code == 422

    short = (await c.post("/api-keys", headers=admin, json={"name": "short", "expires_days": 1})).json()
    async with AsyncSessionLocal() as db:
        row = await db.get(ApiToken, short["id"])
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        await db.commit()
    assert (await c.get("/calls", headers=bearer(short["token"]))).status_code == 401

    assert (await c.delete(f"/api-keys/{key['id']}", headers=admin)).status_code == 204
    assert (await c.get("/calls", headers=bearer(key["token"]))).status_code == 401
    assert (await c.get("/calls", headers=bearer("msk_nonsense"))).status_code == 401


@pytest.mark.asyncio
async def test_last_used_is_recorded_and_actions_audited(env):
    c, admin, _, _ = env
    made = (await c.post("/api-keys", headers=admin, json={"name": "BI"})).json()
    assert (await c.get("/api-keys", headers=admin)).json()["tokens"][0]["last_used_at"] is None
    await c.get("/calls", headers=bearer(made["token"]))
    assert (await c.get("/api-keys", headers=admin)).json()["tokens"][0]["last_used_at"] is not None
    await c.delete(f"/api-keys/{made['id']}", headers=admin)
    async with AsyncSessionLocal() as db:
        acts = [r.action for r in (await db.execute(select(AuditLog).order_by(AuditLog.id))).scalars()]
    assert [a for a in acts if a.startswith("apikey.")] == ["apikey.create", "apikey.revoke"]
