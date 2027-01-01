from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
import asyncio
import os
from contextlib import asynccontextmanager

from app.db.database import init_db, AsyncSessionLocal
from app.services.notifications import refresh_all
from app.services.reports import reports_loop
from app.services.backup import backups_loop
from app.services.alerts import alerts_interval, alerts_loop
from app.services.retention import retention_loop
from app.api import calls, analytics, upload, health, replay, capture_files, export, auth, users, capture, overview, alerts, notifications, reports, extensions, followups, departments, live_listen, backups, api_tokens, settings as settings_api


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    await auth.bootstrap_admin(AsyncSessionLocal)
    await refresh_all(AsyncSessionLocal)
    task = asyncio.create_task(
        retention_loop(AsyncSessionLocal, float(os.getenv("RETENTION_INTERVAL_SECONDS", 3600)))
    )
    alert_task = asyncio.create_task(alerts_loop(AsyncSessionLocal, alerts_interval()))   # checks the on/off switch itself
    report_task = asyncio.create_task(reports_loop(AsyncSessionLocal, 60))      # does nothing while the schedule is off
    backup_task = asyncio.create_task(backups_loop(AsyncSessionLocal, 300))      # one automatic backup a day while enabled
    try:
        yield
    finally:
        for t in (task, alert_task, report_task, backup_task):
            if t:
                t.cancel()
        # wait for them to stop so a send or write is not cut off mid-way
        await asyncio.gather(*(t for t in (task, alert_task, report_task) if t), return_exceptions=True)


app = FastAPI(
    title="Magicalsip",
    description="SIP packet capture analysis and call validation platform",
    version="2.3.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_credentials=False,     # sign-in uses an Authorization header, not cookies
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],      # lets the browser name downloaded exports and backups
)

app.include_router(auth.router, prefix="/auth", tags=["Auth"])
app.include_router(users.router, prefix="/users", tags=["Users"])
app.include_router(users.audit_router, prefix="/audit", tags=["Audit"])
app.include_router(capture.router, prefix="/capture", tags=["Capture"],
                   dependencies=[Depends(auth.require("calls.view_all"))])
app.include_router(health.router, prefix="/health", tags=["Health"])
app.include_router(upload.router, prefix="/upload-pcap", tags=["Upload"],
                   dependencies=[Depends(auth.require("analysis.use"))])
app.include_router(notifications.router, prefix="/notifications", tags=["Notifications"])
app.include_router(alerts.router, prefix="/alerts", tags=["Alerts"])
app.include_router(reports.router, prefix="/reports", tags=["Reports"])
app.include_router(settings_api.router, prefix="/settings", tags=["Settings"])
app.include_router(extensions.router, prefix="/extensions", tags=["Extensions"])
app.include_router(followups.router, prefix="/followups", tags=["Follow-up"])
app.include_router(departments.router, prefix="/departments", tags=["Departments"])
app.include_router(api_tokens.router, prefix="/api-keys", tags=["API keys"])
app.include_router(backups.router, prefix="/backups", tags=["Backups"])
app.include_router(live_listen.router, prefix="/listen", tags=["Live listening"])
app.include_router(overview.router, prefix="/overview", tags=["Overview"])
app.include_router(calls.router, prefix="/calls", tags=["Calls"])
app.include_router(capture_files.router, prefix="/capture-files", tags=["Capture Files"],
                   dependencies=[Depends(auth.require("calls.view_all"))])
app.include_router(analytics.router, prefix="/analytics", tags=["Analytics"],
                   dependencies=[Depends(auth.require("calls.view_all"))])
app.include_router(replay.router, prefix="/replay-test", tags=["Replay"],
                   dependencies=[Depends(auth.require("analysis.use"))])
app.include_router(export.router, prefix="/export", tags=["Export"],
                   dependencies=[Depends(auth.require("calls.view_all"))])
