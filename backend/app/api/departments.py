"""
Departments: groups of extensions an admin defines, each with optional alert thresholds of its own
(for example a stricter call-quality limit for Sales). Anything left empty uses the general setting.
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.department import Department
from app.models.user import User
from app.services import audit, app_settings

router = APIRouter()

MAX_DEPARTMENTS = 50
MAX_EXTENSIONS = 500
EXT_RE = re.compile(r"^[A-Za-z0-9*#+._-]{1,32}$")


class DepartmentBody(BaseModel):
    name: str
    extensions: str = ""                       # separated by commas, spaces or new lines
    mos_warn: Optional[float] = None
    mos_crit: Optional[float] = None
    one_way_min_seconds: Optional[int] = None


def _view(d: Department) -> dict:
    return {"id": d.id, "name": d.name, "extensions": d.extension_list, "mos_warn": d.mos_warn,
            "mos_crit": d.mos_crit, "one_way_min_seconds": d.one_way_min_seconds}


def _fail(msg: str):
    raise HTTPException(status_code=422, detail=msg)


def _clean(body: DepartmentBody) -> dict:
    name = " ".join(body.name.split())
    if not name or len(name) > 60:
        _fail("The department name must be 1 to 60 characters.")
    exts: list[str] = []
    for e in re.split(r"[,\s;]+", body.extensions.strip()):
        if not e:
            continue
        if not EXT_RE.match(e):
            _fail(f"'{e[:40]}' is not a valid extension.")
        if e not in exts:
            exts.append(e)
    if len(exts) > MAX_EXTENSIONS:
        _fail(f"A department can have at most {MAX_EXTENSIONS} extensions.")
    for label, v, lo, hi in (("Warning quality score", body.mos_warn, 1, 4.5), ("Critical quality score", body.mos_crit, 1, 4.5)):
        if v is not None and not lo <= v <= hi:
            _fail(f"{label} must be between {lo} and {hi}.")
    if body.one_way_min_seconds is not None and not 1 <= body.one_way_min_seconds <= 300:
        _fail("One-way audio time must be between 1 and 300 seconds.")
    warn = body.mos_warn if body.mos_warn is not None else float(app_settings.get("ALERT_MOS_WARN", "3.6") or 3.6)
    crit = body.mos_crit if body.mos_crit is not None else float(app_settings.get("ALERT_MOS_CRIT", "3.1") or 3.1)
    if crit > warn:
        _fail("The critical quality score must not be higher than the warning score.")
    return {"name": name, "extensions": ",".join(exts), "mos_warn": body.mos_warn,
            "mos_crit": body.mos_crit, "one_way_min_seconds": body.one_way_min_seconds}


async def _check_overlap(db: AsyncSession, exts: str, own_id: Optional[int]):
    mine = set(exts.split(",")) - {""}
    for d in (await db.execute(select(Department))).scalars():
        if d.id != own_id:
            clash = sorted(mine & set(d.extension_list))
            if clash:
                _fail(f"Extension {clash[0]} is already in {d.name}. An extension can belong to one department.")


@router.get("")
async def list_departments(db: AsyncSession = Depends(get_db), user: User = Depends(require("users.manage"))):
    rows = (await db.execute(select(Department).order_by(Department.name))).scalars().all()
    return {"departments": [_view(d) for d in rows]}


@router.post("", status_code=201)
async def create(body: DepartmentBody, request: Request, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require("users.manage"))):
    data = _clean(body)
    if (await db.execute(select(func.count()).select_from(Department))).scalar_one() >= MAX_DEPARTMENTS:
        _fail(f"At most {MAX_DEPARTMENTS} departments can be created.")
    await _check_overlap(db, data["extensions"], None)
    d = Department(**data, updated_by=user.username)
    db.add(d)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        _fail("A department with that name already exists.")
    await audit.record(db, user, "department.create", request=request, detail=data["name"])
    return _view(d)


@router.put("/{dept_id}")
async def update(dept_id: int, body: DepartmentBody, request: Request, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require("users.manage"))):
    d = await db.get(Department, dept_id)
    if d is None:
        raise HTTPException(status_code=404, detail="That department no longer exists.")
    data = _clean(body)
    await _check_overlap(db, data["extensions"], d.id)
    for k, v in data.items():
        setattr(d, k, v)
    d.updated_by = user.username
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        _fail("A department with that name already exists.")
    await audit.record(db, user, "department.update", request=request, detail=data["name"])
    return _view(d)


@router.delete("/{dept_id}", status_code=204)
async def remove(dept_id: int, request: Request, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require("users.manage"))):
    d = await db.get(Department, dept_id)
    if d is None:
        return
    name = d.name
    in_use = [u.username for u in (await db.execute(select(User).where(User.role == "supervisor"))).scalars()
              if d.id in u.department_id_list]
    if in_use:
        # Taking the last department away would give that supervisor access to every call, so it is refused.
        raise HTTPException(status_code=409, detail=f"{name} is assigned to {', '.join(in_use[:5])}. Change their departments first.")
    await db.delete(d)
    await db.commit()
    await audit.record(db, user, "department.delete", request=request, detail=name)
