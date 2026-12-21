"""
Settings an admin manages in the app: alert notifications, email and the scheduled summary.
Secrets (webhook address, mail password) are accepted but never returned; the page only learns
whether they are set.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.user import User
from app.services import app_settings, audit

router = APIRouter()


class SettingsUpdate(BaseModel):
    # name -> new value. A secret that is left out stays as it is; "" clears it.
    values: dict[str, str | bool | int | None]


@router.get("")
async def read_settings(user: User = Depends(require("users.manage"))):
    return {"settings": app_settings.snapshot(), "report_sections": list(app_settings.REPORT_SECTIONS)}


@router.put("")
async def update_settings(body: SettingsUpdate, request: Request, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require("users.manage"))):
    try:
        changed = await app_settings.save(db, body.values, user.username)
    except app_settings.SettingsError as e:
        raise HTTPException(status_code=422, detail=str(e))
    # Names only: values can be secrets
    await audit.record(db, user, "settings.update", request=request, detail=", ".join(changed)[:500] or None)
    return {"settings": app_settings.snapshot(), "report_sections": list(app_settings.REPORT_SECTIONS)}
