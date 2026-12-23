"""Extension names: who may read and change them, validation, import."""
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services.security import create_token, hash_password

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
async def test_admin_sets_renames_and_removes(client):
    h = await _h("root")
    assert (await client.put("/extensions/1001", json={"name": "  Front   desk "}, headers=h)).json()["name"] == "Front desk"
    await client.put("/extensions/1001", json={"name": "Reception"}, headers=h)
    assert (await client.get("/extensions", headers=h)).json()["extensions"] == [{"extension": "1001", "name": "Reception"}]
    assert (await client.delete("/extensions/1001", headers=h)).status_code == 204
    assert (await client.get("/extensions", headers=h)).json()["extensions"] == []
    async with AsyncSessionLocal() as db:
        actions = [a for (a,) in (await db.execute(select(AuditLog.action))).all()]
    assert {"extension.create", "extension.update", "extension.delete"} <= set(actions)


@pytest.mark.asyncio
async def test_normal_user_can_read_but_not_change(client):
    admin, sam = await _h("root"), await _h("sam")
    await client.put("/extensions/2001", json={"name": "Sales"}, headers=admin)
    assert (await client.get("/extensions", headers=sam)).json()["extensions"][0]["name"] == "Sales"
    assert (await client.put("/extensions/2001", json={"name": "x"}, headers=sam)).status_code == 403
    assert (await client.delete("/extensions/2001", headers=sam)).status_code == 403
    assert (await client.post("/extensions/import", json={"text": "1,a"}, headers=sam)).status_code == 403
    assert (await client.get("/extensions")).status_code == 401


@pytest.mark.asyncio
async def test_validation(client):
    h = await _h("root")
    assert (await client.put("/extensions/bad%20ext", json={"name": "x"}, headers=h)).status_code == 422
    assert (await client.put("/extensions/1001", json={"name": "   "}, headers=h)).status_code == 422
    assert (await client.put("/extensions/1001", json={"name": "a" * 101}, headers=h)).status_code == 422
    assert (await client.put("/extensions/1001", json={"name": "bell\x07"}, headers=h)).status_code == 422


@pytest.mark.asyncio
async def test_import_counts_and_skips_bad_lines(client):
    h = await _h("root")
    await client.put("/extensions/1001", json={"name": "Old"}, headers=h)
    text = "1001,Reception\n1002;Sales team\n\nno-separator\nbad ext,Nope\n1003\t\"Support\"\n1004,"
    r = (await client.post("/extensions/import", json={"text": text}, headers=h)).json()
    assert (r["added"], r["updated"]) == (2, 1)
    assert r["skipped_lines"] == [4, 5, 7]
    names = {e["extension"]: e["name"] for e in (await client.get("/extensions", headers=h)).json()["extensions"]}
    assert names == {"1001": "Reception", "1002": "Sales team", "1003": "Support"}


@pytest.mark.asyncio
async def test_import_size_limit(client):
    h = await _h("root")
    text = "\n".join(f"{i},n{i}" for i in range(1001))
    assert (await client.post("/extensions/import", json={"text": text}, headers=h)).status_code == 422
