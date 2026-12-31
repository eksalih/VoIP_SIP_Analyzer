"""Alerts list and acknowledgement (beta). Admin and supervisor only. A department supervisor sees alerts of their departments' calls."""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.alert import Alert
from app.models.call import Call
from app.services.permissions import call_scope
from app.models.user import User
from app.services import audit

router = APIRouter()


def _in_scope(user: User):
    """SQL condition limiting alerts to the person's calls, or None when they may see all (including capture alerts)."""
    scope = call_scope(user)
    return None if scope is None else Alert.call_id.in_(select(Call.id).where(scope))


class AlertOut(BaseModel):
    id: int
    created_at: datetime
    kind: str
    severity: str
    title: str
    detail: Optional[str] = None
    call_id: Optional[int] = None
    mos: Optional[float] = None
    acknowledged_at: Optional[datetime] = None
    acknowledged_by: Optional[str] = None
    resolved_at: Optional[datetime] = None
    notified_at: Optional[datetime] = None        # when every configured channel had delivered it
    notify_error: Optional[str] = None            # last delivery problem (never contains URLs or secrets)

    model_config = {"from_attributes": True}


@router.get("", response_model=list[AlertOut])
async def list_alerts(
    status: str = Query("open", pattern="^(open|all)$"),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("alerts.view")),
):
    """'open' = not yet acknowledged and not resolved."""
    q = select(Alert).order_by(Alert.created_at.desc()).limit(limit)
    if status == "open":
        q = q.where(Alert.acknowledged_at.is_(None), Alert.resolved_at.is_(None))
    if (cond := _in_scope(user)) is not None:
        q = q.where(cond)
    return (await db.execute(q)).scalars().all()


@router.get("/count")
async def open_count(db: AsyncSession = Depends(get_db), user: User = Depends(require("alerts.view"))):
    q = select(func.count()).select_from(Alert).where(Alert.acknowledged_at.is_(None), Alert.resolved_at.is_(None))
    if (cond := _in_scope(user)) is not None:
        q = q.where(cond)
    n = (await db.execute(q)).scalar_one()
    return {"open": n}


@router.post("/acknowledge-all")
async def acknowledge_all(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("alerts.view")),
):
    """Acknowledge every open alert in one go (one audit entry for the whole batch)."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    q = select(Alert).where(Alert.acknowledged_at.is_(None), Alert.resolved_at.is_(None))
    if (cond := _in_scope(user)) is not None:
        q = q.where(cond)
    open_alerts = (await db.execute(q)).scalars().all()
    for a in open_alerts:
        a.acknowledged_at, a.acknowledged_by = now, user.username
    if open_alerts:
        await audit.record(db, user, "alert.acknowledge_all", request=request,
                           detail=f"{len(open_alerts)} alerts", commit=False)
    await db.commit()
    return {"acknowledged": len(open_alerts)}


@router.post("/{alert_id}/acknowledge", response_model=AlertOut)
async def acknowledge(
    alert_id: int, request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("alerts.view")),
):
    q = select(Alert).where(Alert.id == alert_id)
    if (cond := _in_scope(user)) is not None:
        q = q.where(cond)
    alert = (await db.execute(q)).scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    if alert.acknowledged_at is None:
        alert.acknowledged_at = datetime.now(timezone.utc).replace(tzinfo=None)
        alert.acknowledged_by = user.username
        # The acknowledgement and its audit row succeed or fail together
        await audit.record(db, user, "alert.acknowledge", call_id=alert.call_id, request=request,
                           detail=f"alert {alert.id}: {alert.title}", commit=False)
        await db.commit()
        await db.refresh(alert)
    return alert
