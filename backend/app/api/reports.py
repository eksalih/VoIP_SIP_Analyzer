"""Scheduled summary settings, preview and send-now (beta). Admin only."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import AsyncSessionLocal, get_db
from app.models.user import User
from app.services import audit, channels, reports

router = APIRouter()


@router.get("/status")
async def status(user: User = Depends(require("users.manage"))):
    return {
        "schedule": reports.schedule(),
        "hour": reports.report_hour(),
        "timezone": str(reports.report_tz()),
        "channels": [c.name for c in channels.active("summary")],
    }


@router.get("/preview")
async def preview(period: str = Query("daily", pattern="^(daily|weekly)$"),
                  user: User = Depends(require("users.manage"))):
    subject, body = await reports.build_report(AsyncSessionLocal, period)
    return {"subject": subject, "body": body}


@router.post("/send-now")
async def send_now(request: Request, period: str = Query("daily", pattern="^(daily|weekly)$"),
                   db: AsyncSession = Depends(get_db), user: User = Depends(require("users.manage"))):
    result = await reports.send_report(AsyncSessionLocal, period)
    await audit.record(db, user, "report.send", request=request,
                       detail=f"{period}: " + (", ".join(f"{c}={r}" for c, r in result["channels"].items())
                                               or "no channels configured"))
    return result
