"""
Notification methods (email, Slack, Microsoft Teams, webhook) an admin sets up in the app (beta).
Admin only. Secrets are accepted but never returned; the page only learns whether they are set.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Any, Optional

from app.api.auth import require
from app.db.database import get_db
from app.models.user import User
from app.services import audit, channels, notifications
from app.services.app_settings import SettingsError

router = APIRouter()


class ChannelBody(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None            # only used when creating
    enabled: Optional[bool] = None
    for_alerts: Optional[bool] = None
    for_summary: Optional[bool] = None
    min_severity: Optional[str] = None
    config: Optional[dict[str, Any]] = None     # a secret that is left out stays as it is; "" clears it


def _listing() -> dict:
    return {"channels": [channels.public(c) for c in channels.all_channels()],
            "types": [{"id": k, "label": v} for k, v in channels.TYPES.items()]}


def _fields(body: ChannelBody) -> dict:
    return body.model_dump(exclude_unset=True)


@router.get("/channels")
async def list_channels(user: User = Depends(require("users.manage"))):
    return _listing()


@router.post("/channels", status_code=201)
async def create_channel(body: ChannelBody, request: Request, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require("users.manage"))):
    try:
        c = await channels.create(db, _fields(body), user.username)
    except SettingsError as e:
        raise HTTPException(status_code=422, detail=str(e))
    await audit.record(db, user, "notification.channel.create", request=request, detail=f"{c.name} ({c.type})")
    return channels.public(c)


@router.put("/channels/{channel_id}")
async def update_channel(channel_id: int, body: ChannelBody, request: Request, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require("users.manage"))):
    try:
        c = await channels.update(db, channel_id, _fields(body), user.username)
    except SettingsError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if c is None:
        raise HTTPException(status_code=404, detail="Notification method not found")
    await audit.record(db, user, "notification.channel.update", request=request, detail=c.name)
    return channels.public(c)


@router.delete("/channels/{channel_id}", status_code=204)
async def delete_channel(channel_id: int, request: Request, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require("users.manage"))):
    name = await channels.delete(db, channel_id)
    if name is None:
        raise HTTPException(status_code=404, detail="Notification method not found")
    await audit.record(db, user, "notification.channel.delete", request=request, detail=name)


@router.post("/channels/{channel_id}/test")
async def test_channel(channel_id: int, request: Request, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require("users.manage"))):
    c = next((x for x in channels.all_channels() if x.id == channel_id), None)
    if c is None:
        raise HTTPException(status_code=404, detail="Notification method not found")
    result = await notifications.send_test(c)
    await audit.record(db, user, "notification.test", request=request,
                       detail=f"{c.name}: {'ok' if result['ok'] else 'failed'}")
    return result
