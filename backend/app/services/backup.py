"""
Database backups for a single server.

A backup is a zip with a consistent copy of the SQLite database (made with SQLite's own backup
call, so it is safe while the app is running) and a small manifest. It holds users, calls,
settings, names, departments and the audit log. It does NOT hold the call recordings (copy the
data/recordings folder for those) or the AUTH_SECRET: saved webhook addresses and mail passwords
are encrypted with a key made from it, so keep the same AUTH_SECRET when you restore.

Restoring is done with the command line while the app is stopped:
    python -m app.services.backup restore data/backups/<file>.zip
"""
import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from app.services import app_settings

logger = logging.getLogger(__name__)

FORMAT = 1
NAME_RE = re.compile(r"^magicalsip-\d{8}-\d{6}(-auto|-manual)\.zip$")
COUNTED = ("users", "calls", "departments", "extension_names", "audit_log")


class BackupError(Exception):
    """A problem that is safe to show to the person using the app."""


def backup_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "./data")) / "backups"


def sqlite_path() -> Optional[Path]:
    from app.db.database import DATABASE_URL
    if "sqlite" not in DATABASE_URL or ":memory:" in DATABASE_URL:
        return None
    return Path(DATABASE_URL.split(":///", 1)[1])


def _snapshot(src: Path, dest: Path) -> dict:
    """Copy the live database to dest and return row counts for the manifest."""
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as a, sqlite3.connect(dest) as b:
        a.backup(b)
        counts = {}
        for t in COUNTED:
            try:
                counts[t] = b.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.Error:
                pass
    return counts


def create_backup_sync(kind: str = "manual", now: Optional[datetime] = None) -> dict:
    src = sqlite_path()
    if src is None or not src.exists():
        raise BackupError("Backups work with the built-in SQLite database only. Back up a PostgreSQL database with pg_dump.")
    now = now or datetime.now(timezone.utc)
    out_dir = backup_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"magicalsip-{now:%Y%m%d-%H%M%S}-{kind}.zip"
    final = out_dir / name
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        db_copy = Path(tmp) / "magicalsip.db"
        counts = _snapshot(src, db_copy)
        manifest = {"format": FORMAT, "created_at": now.isoformat(), "kind": kind,
                    "db_bytes": db_copy.stat().st_size, "counts": counts}
        part = Path(tmp) / "out.zip"
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(db_copy, "magicalsip.db")
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
        os.replace(part, final)
    try:
        os.chmod(final, 0o600)
    except OSError:
        pass
    return describe(final)


async def create_backup(kind: str = "manual") -> dict:
    return await asyncio.to_thread(create_backup_sync, kind)


def describe(path: Path) -> dict:
    st = path.stat()
    stamp = datetime.strptime(path.name[len("magicalsip-"):len("magicalsip-") + 15], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    info = {"name": path.name, "bytes": st.st_size, "created_at": stamp.isoformat(),
            "kind": "auto" if path.name.endswith("-auto.zip") else "manual", "counts": {}}
    try:
        with zipfile.ZipFile(path) as z:
            info["counts"] = json.loads(z.read("manifest.json")).get("counts", {})
    except Exception:
        pass
    return info


def list_backups() -> list[dict]:
    d = backup_dir()
    if not d.is_dir():
        return []
    files = [p for p in d.iterdir() if NAME_RE.match(p.name)]
    return [describe(p) for p in sorted(files, key=lambda p: p.name, reverse=True)]


def path_for(name: str) -> Path:
    """The file for a backup name, or an error. Only names this module creates are accepted."""
    if not NAME_RE.match(name or ""):
        raise BackupError("That backup was not found.")
    p = backup_dir() / name
    if not p.is_file():
        raise BackupError("That backup was not found.")
    return p


def prune(keep: int) -> int:
    """Keep the newest `keep` automatic backups. Manual ones are never removed automatically."""
    autos = sorted((p for p in backup_dir().glob("magicalsip-*-auto.zip") if NAME_RE.match(p.name)),
                   key=lambda p: p.name, reverse=True)
    for p in autos[keep:]:
        try:
            p.unlink()
        except OSError:
            logger.warning("Could not remove old backup %s", p.name)
    return max(0, len(autos) - keep)


# ── scheduling ────────────────────────────────────────────────────────────────

def settings() -> tuple[bool, int, int, ZoneInfo]:
    on = str(app_settings.get("BACKUP_ENABLED", "true")).lower() == "true"
    hour = int(app_settings.get("BACKUP_HOUR", "2") or 2)
    keep = int(app_settings.get("BACKUP_KEEP", "7") or 7)
    try:
        tz = ZoneInfo(app_settings.get("REPORT_TIMEZONE", "") or "UTC")
    except Exception:
        tz = ZoneInfo("UTC")
    return on, hour, keep, tz


def is_due(on: bool, hour: int, tz: ZoneInfo, now: datetime, existing: list[dict]) -> bool:
    """One automatic backup per local day, taken after the chosen hour."""
    if not on:
        return False
    local = now.astimezone(tz)
    if local.hour < hour:
        return False
    for b in existing:
        if b["kind"] == "auto" and datetime.fromisoformat(b["created_at"]).astimezone(tz).date() == local.date():
            return False
    return True


async def run_due_backup(session_factory, now: Optional[datetime] = None) -> Optional[dict]:
    await app_settings.refresh(session_factory)
    on, hour, keep, tz = settings()
    now = now or datetime.now(timezone.utc)
    if not is_due(on, hour, tz, now, list_backups()):
        return None
    info = await asyncio.to_thread(create_backup_sync, "auto", now)
    prune(keep)
    logger.info("Automatic backup written: %s", info["name"])
    return info


async def backups_loop(session_factory, interval_seconds: float = 300.0) -> None:
    while True:
        try:
            await run_due_backup(session_factory)
        except asyncio.CancelledError:
            raise
        except BackupError:
            pass                                    # not SQLite: nothing to do
        except Exception:
            logger.exception("Automatic backup failed")
        await asyncio.sleep(interval_seconds)


# ── restore (command line, app stopped) ──────────────────────────────────────

def restore_sync(archive: Path, target: Optional[Path] = None) -> Path:
    """Replace the database with the one in `archive`. The old database is kept next to it. Returns that copy."""
    target = target or sqlite_path()
    if target is None:
        raise BackupError("Restore works with the built-in SQLite database only.")
    try:
        z = zipfile.ZipFile(archive)
        manifest = json.loads(z.read("manifest.json"))
    except Exception:
        raise BackupError("That file is not a Magicalsip backup.")
    if manifest.get("format") != FORMAT or "magicalsip.db" not in z.namelist():
        raise BackupError("That backup is from a different version and cannot be restored here.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        new = Path(tmp) / "restored.db"
        with z.open("magicalsip.db") as src, open(new, "wb") as dst:
            shutil.copyfileobj(src, dst)
        try:
            with sqlite3.connect(new) as c:
                ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                has_users = c.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone() is not None
        except sqlite3.Error:
            ok = has_users = False
        if not ok or not has_users:
            raise BackupError("The database inside that backup is damaged. Nothing was changed.")
        saved = target.with_name(f"{target.name}.before-restore-{datetime.now():%Y%m%d-%H%M%S}")
        if target.exists():
            shutil.copy2(target, saved)
        os.replace(new, target)
    for suffix in ("-wal", "-shm"):                 # leftovers of the old database must not be replayed onto the new one
        Path(str(target) + suffix).unlink(missing_ok=True)
    return saved


def main(argv: list[str]) -> int:
    if len(argv) == 1 and argv[0] == "create":
        print(create_backup_sync("manual")["name"])
        return 0
    if len(argv) == 2 and argv[0] == "restore":
        try:
            saved = restore_sync(Path(argv[1]))
        except BackupError as e:
            print(f"Restore failed: {e}", file=sys.stderr)
            return 1
        print(f"Restored. The previous database was kept as {saved}.")
        return 0
    print("Usage: python -m app.services.backup create | restore <backup.zip>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
