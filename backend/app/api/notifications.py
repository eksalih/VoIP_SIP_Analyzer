"""Notification settings overview and test send (beta). Admin only; nothing secret is returned."""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.user import User
from app.services import audit, notifications

router = APIRouter()


@router.get("/status")
async def status(user: User = Depends(require("users.manage"))):
    return {
        "channels": notifications.configured_channels(),
        "webhook_format": notifications.os.getenv("NOTIFY_WEBHOOK_FORMAT", "generic").strip().lower()
        if notifications.webhook_configured() else None,
        "email_recipients": len(notifications.email_recipients()) if notifications.email_configured() else 0,
        "min_severity": notifications.min_severity(),
    }


@router.post("/test")
async def send_test(request: Request, db: AsyncSession = Depends(get_db),
                    user: User = Depends(require("users.manage"))):
    result = await notifications.send_test()
    await audit.record(db, user, "notification.test", request=request,
                       detail=", ".join(f"{c}={r}" for c, r in result["channels"].items()) or "no channels configured")
    return result
