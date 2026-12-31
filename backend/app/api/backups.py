"""Backups of the database: list, create, download, delete. Admin only; every action is audited."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from app.api.auth import require
from app.models.user import User
from app.services import audit, backup
from app.db.database import AsyncSessionLocal

router = APIRouter()


def _fail(e: backup.BackupError, code: int = 404):
    raise HTTPException(status_code=code, detail=str(e))


@router.get("")
async def list_all(user: User = Depends(require("users.manage"))):
    on, hour, keep, _ = backup.settings()
    return {"backups": backup.list_backups(), "supported": backup.sqlite_path() is not None,
            "folder": str(backup.backup_dir()), "automatic": {"enabled": on, "hour": hour, "keep": keep}}


@router.post("", status_code=201)
async def create(request: Request, user: User = Depends(require("users.manage"))):
    try:
        info = await backup.create_backup("manual")
    except backup.BackupError as e:
        _fail(e, 422)
    async with AsyncSessionLocal() as db:
        await audit.record(db, user, "backup.create", request=request, detail=info["name"])
    return info


@router.get("/{name}/download")
async def download(name: str, request: Request, user: User = Depends(require("users.manage"))):
    try:
        path = backup.path_for(name)
    except backup.BackupError as e:
        _fail(e)
    async with AsyncSessionLocal() as db:
        await audit.record(db, user, "backup.download", request=request, detail=name)
    return FileResponse(path, media_type="application/zip", filename=name)


@router.delete("/{name}", status_code=204)
async def remove(name: str, request: Request, user: User = Depends(require("users.manage"))):
    try:
        path = backup.path_for(name)
    except backup.BackupError as e:
        _fail(e)
    path.unlink(missing_ok=True)
    async with AsyncSessionLocal() as db:
        await audit.record(db, user, "backup.delete", request=request, detail=name)
