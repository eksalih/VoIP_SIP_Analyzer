"""API keys for other systems (admin only). A key is read-only, may be limited to departments and given an expiry."""
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.api_token import ApiToken
from app.models.department import Department
from app.models.user import User
from app.services import api_tokens, audit

router = APIRouter()
MAX_TOKENS = 50


class TokenBody(BaseModel):
    name: str
    department_ids: list[int] = Field(default_factory=list, max_length=50)
    allow_recordings: bool = False
    expires_days: Optional[int] = Field(default=None, ge=1, le=3650)


def _view(t: ApiToken) -> dict:
    return {"id": t.id, "name": t.name, "prefix": t.prefix,
            "department_ids": [int(x) for x in (t.department_ids or "").split(",") if x],
            "allow_recordings": bool(t.allow_recordings),
            "expires_at": t.expires_at.isoformat() if t.expires_at else None,
            "created_by": t.created_by, "created_at": t.created_at.isoformat() if t.created_at else None,
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None}


@router.get("")
async def list_tokens(db: AsyncSession = Depends(get_db), user: User = Depends(require("users.manage"))):
    rows = (await db.execute(select(ApiToken).order_by(ApiToken.created_at.desc()))).scalars().all()
    return {"tokens": [_view(t) for t in rows]}


@router.post("", status_code=201)
async def create(body: TokenBody, request: Request, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require("users.manage"))):
    name = " ".join(body.name.split())
    if not name or len(name) > 60:
        raise HTTPException(status_code=422, detail="The name must be 1 to 60 characters.")
    if (await db.execute(select(func.count()).select_from(ApiToken))).scalar_one() >= MAX_TOKENS:
        raise HTTPException(status_code=422, detail=f"At most {MAX_TOKENS} API keys can exist. Remove one you no longer use.")
    ids = list(dict.fromkeys(body.department_ids))
    if ids and set((await db.execute(select(Department.id).where(Department.id.in_(ids)))).scalars()) != set(ids):
        raise HTTPException(status_code=422, detail="One of the departments no longer exists. Reload and try again.")
    key, digest, prefix = api_tokens.new_token()
    row = ApiToken(name=name, token_hash=digest, prefix=prefix, department_ids=",".join(map(str, ids)) or None,
                   allow_recordings=body.allow_recordings, created_by=user.username,
                   expires_at=datetime.utcnow() + timedelta(days=body.expires_days) if body.expires_days else None)
    db.add(row)
    await db.commit()
    await audit.record(db, user, "apikey.create", request=request, detail=name)
    return {**_view(row), "token": key}          # the only time the key is ever shown


@router.delete("/{token_id}", status_code=204)
async def revoke(token_id: int, request: Request, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require("users.manage"))):
    row = await db.get(ApiToken, token_id)
    if row is None:
        return
    name = row.name
    await db.delete(row)
    await db.commit()
    await audit.record(db, user, "apikey.revoke", request=request, detail=name)
