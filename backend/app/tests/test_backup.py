import json
import sqlite3
import zipfile
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.audit_log import AuditLog
from app.models.user import User
from app.services import backup
from app.services.security import create_token, hash_password


@pytest.fixture
def live_db(tmp_path, monkeypatch):
    """A small real SQLite file the backup code points at, with the data folder under tmp_path."""
    db = tmp_path / "live.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    c.execute("CREATE TABLE calls (id INTEGER PRIMARY KEY)")
    c.executemany("INSERT INTO users (username) VALUES (?)", [("a",), ("b",)])
    c.execute("INSERT INTO calls DEFAULT VALUES")
    c.commit(); c.close()
    monkeypatch.setattr(backup, "sqlite_path", lambda: db)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return db


def test_backup_is_a_consistent_copy_with_counts(live_db):
    info = backup.create_backup_sync("manual")
    assert info["kind"] == "manual" and info["counts"] == {"users": 2, "calls": 1}
    with zipfile.ZipFile(backup.path_for(info["name"])) as z:
        assert sorted(z.namelist()) == ["magicalsip.db", "manifest.json"]
        assert json.loads(z.read("manifest.json"))["format"] == 1


def test_restore_replaces_database_and_keeps_the_old_one(live_db, tmp_path):
    info = backup.create_backup_sync("manual")
    c = sqlite3.connect(live_db); c.execute("DELETE FROM users"); c.commit(); c.close()
    (tmp_path / "live.db-wal").write_bytes(b"stale")
    saved = backup.restore_sync(backup.path_for(info["name"]))
    assert sqlite3.connect(live_db).execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    assert sqlite3.connect(saved).execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0       # the replaced one
    assert not (tmp_path / "live.db-wal").exists()


def test_restore_refuses_bad_files_and_changes_nothing(live_db, tmp_path):
    junk = tmp_path / "junk.zip"; junk.write_bytes(b"not a zip")
    with pytest.raises(backup.BackupError):
        backup.restore_sync(junk)
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(broken, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": 1}))
        z.writestr("magicalsip.db", b"this is not a database")
    before = live_db.read_bytes()
    with pytest.raises(backup.BackupError):
        backup.restore_sync(broken)
    assert live_db.read_bytes() == before


def test_names_are_strict_and_prune_only_touches_automatic(live_db):
    for bad in ("../x.zip", "magicalsip-1.zip", "magicalsip-20260101-000000-auto.zip/../../etc", ""):
        with pytest.raises(backup.BackupError):
            backup.path_for(bad)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for i in range(5):
        backup.create_backup_sync("auto", base + timedelta(days=i))
    manual = backup.create_backup_sync("manual", base)
    assert backup.prune(2) == 3
    names = [b["name"] for b in backup.list_backups()]
    assert len([n for n in names if n.endswith("-auto.zip")]) == 2 and manual["name"] in names


def test_one_automatic_backup_per_local_day_after_the_hour(live_db):
    tz = ZoneInfo("Asia/Dubai")
    t = lambda h, d=1: datetime(2026, 1, d, h, 0, tzinfo=tz).astimezone(timezone.utc)
    assert backup.is_due(True, 2, tz, t(1), []) is False                  # before 02:00
    assert backup.is_due(False, 2, tz, t(3), []) is False                 # switched off
    assert backup.is_due(True, 2, tz, t(3), []) is True
    existing = [{"kind": "auto", "created_at": t(3).isoformat()}]
    assert backup.is_due(True, 2, tz, t(9), existing) is False             # already done today
    assert backup.is_due(True, 2, tz, t(3, 2), existing) is True           # next day
    assert backup.is_due(True, 2, tz, t(9), [{"kind": "manual", "created_at": t(3).isoformat()}]) is True


@pytest.mark.asyncio
async def test_run_due_backup_writes_and_prunes(live_db, monkeypatch):
    monkeypatch.setenv("BACKUP_HOUR", "0")
    monkeypatch.setenv("BACKUP_KEEP", "1")
    from app.services import app_settings
    app_settings.clear_cache()
    first = await backup.run_due_backup(AsyncSessionLocal, datetime(2026, 1, 1, 12, tzinfo=timezone.utc))
    assert first is not None and first["kind"] == "auto"
    assert await backup.run_due_backup(AsyncSessionLocal, datetime(2026, 1, 1, 13, tzinfo=timezone.utc)) is None
    await backup.run_due_backup(AsyncSessionLocal, datetime(2026, 1, 2, 12, tzinfo=timezone.utc))
    assert len([b for b in backup.list_backups() if b["kind"] == "auto"]) == 1


# ── API ──────────────────────────────────────────────────────────────────────

pytestmark_api = pytest.mark.real_auth


@pytest_asyncio.fixture
async def api(live_db, monkeypatch):
    monkeypatch.setenv("AUTH_SECRET", "t")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add_all([User(username="root", role="admin", password_hash=hash_password("x")),
                    User(username="sup", role="supervisor", password_hash=hash_password("x"))])
        await db.commit()
        ids = {u.username: u.id for u in (await db.execute(select(User))).scalars()}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c, {k: {"Authorization": f"Bearer {create_token(v)}"} for k, v in ids.items()}
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.mark.real_auth
@pytest.mark.asyncio
async def test_admin_creates_downloads_deletes_with_audit(api):
    c, h = api
    assert (await c.get("/backups", headers=h["sup"])).status_code == 403
    assert (await c.post("/backups", headers=h["sup"])).status_code == 403
    made = (await c.post("/backups", headers=h["root"])).json()
    listing = (await c.get("/backups", headers=h["root"])).json()
    assert [b["name"] for b in listing["backups"]] == [made["name"]] and listing["supported"] is True
    dl = await c.get(f"/backups/{made['name']}/download", headers=h["root"])
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert (await c.get("/backups/..%2Fetc/download", headers=h["root"])).status_code in (404, 422)
    assert (await c.delete(f"/backups/{made['name']}", headers=h["root"])).status_code == 204
    assert (await c.get("/backups", headers=h["root"])).json()["backups"] == []
    async with AsyncSessionLocal() as db:
        actions = [r.action for r in (await db.execute(select(AuditLog).order_by(AuditLog.id))).scalars()]
    assert [a for a in actions if a.startswith("backup.")] == ["backup.create", "backup.download", "backup.delete"]
