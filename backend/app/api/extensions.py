"""
Names for phone extensions. Everyone who can see calls can read the list (so a call shows
"Reception (1001)" instead of a bare number); only admins change it.
"""
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.extension_name import ExtensionName
from app.models.user import User
from app.services import audit

router = APIRouter()

MAX_EXTENSIONS = 2000
MAX_IMPORT_LINES = 1000
EXT_RE = re.compile(r"^[A-Za-z0-9*#+._-]{1,32}$")


def clean_name(value: str) -> str:
    name = " ".join((value or "").split())            # trims and collapses odd whitespace
    if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
        raise ValueError("The name must be 1 to 100 characters.")
    return name


def _check_ext(ext: str) -> str:
    ext = (ext or "").strip()
    if not EXT_RE.match(ext):
        raise HTTPException(status_code=422, detail="An extension can use letters, digits and * # + . _ - (up to 32 characters).")
    return ext


class NameBody(BaseModel):
    name: str


class ImportBody(BaseModel):
    text: str


async def _upsert(db: AsyncSession, ext: str, name: str, who: str) -> bool:
    """Returns True when the extension was new."""
    row = await db.get(ExtensionName, ext)
    if row:
        row.name, row.updated_by = name, who
        return False
    total = (await db.execute(select(func.count()).select_from(ExtensionName))).scalar_one()
    if total >= MAX_EXTENSIONS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_EXTENSIONS} extension names can be stored.")
    db.add(ExtensionName(extension=ext, name=name, updated_by=who))
    return True


@router.get("")
async def list_extensions(db: AsyncSession = Depends(get_db),
                          user: User = Depends(require("calls.view_all", "calls.view_own"))):
    rows = (await db.execute(select(ExtensionName).order_by(ExtensionName.extension))).scalars().all()
    return {"extensions": [{"extension": r.extension, "name": r.name} for r in rows]}


@router.put("/{ext}")
async def set_name(ext: str, body: NameBody, request: Request, db: AsyncSession = Depends(get_db),
                   user: User = Depends(require("users.manage"))):
    ext = _check_ext(ext)
    try:
        name = clean_name(body.name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    created = await _upsert(db, ext, name, user.username)
    await db.commit()
    await audit.record(db, user, "extension.create" if created else "extension.update", request=request, detail=ext)
    return {"extension": ext, "name": name}


@router.delete("/{ext}", status_code=204)
async def remove_name(ext: str, request: Request, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require("users.manage"))):
    ext = _check_ext(ext)
    result = await db.execute(delete(ExtensionName).where(ExtensionName.extension == ext))
    await db.commit()
    if result.rowcount:
        await audit.record(db, user, "extension.delete", request=request, detail=ext)


@router.post("/import")
async def import_names(body: ImportBody, request: Request, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require("users.manage"))):
    """One extension per line: `1001,Reception` (a comma, semicolon or tab may separate them)."""
    all_lines = body.text.splitlines()
    lines = [(n, ln) for n, ln in enumerate(all_lines, start=1) if ln.strip()]   # numbered as the person sees them
    if len(lines) > MAX_IMPORT_LINES:
        raise HTTPException(status_code=422, detail=f"Import at most {MAX_IMPORT_LINES} lines at a time.")
    added = updated = 0
    skipped: list[int] = []
    for n, line in lines:
        parts = re.split(r"[,;\t]", line, maxsplit=1)
        try:
            if len(parts) != 2:
                raise ValueError
            ext = parts[0].strip()
            if not EXT_RE.match(ext):
                raise ValueError
            name = clean_name(parts[1].strip().strip('"'))
        except ValueError:
            skipped.append(n)
            continue
        if await _upsert(db, ext, name, user.username):
            added += 1
        else:
            updated += 1
    await db.commit()
    await audit.record(db, user, "extension.import", request=request, detail=f"{added} added, {updated} updated, {len(skipped)} skipped")
    return {"added": added, "updated": updated, "skipped_lines": skipped}
