"""
Live listening over a WebSocket. Supervisors and admins only, switched on by an admin in Settings,
and every session is written to the audit log (start and stop, who and which call).

The first message from the browser carries the sign-in token (never the URL, which gets logged).
The server then sends one JSON "ready" message and binary frames of 16-bit stereo PCM at 8 kHz.
"""
import asyncio
import logging
import os
import time

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.api.auth import require
from app.capture.rtp_spool import spool_path
from app.db.database import AsyncSessionLocal
from app.models.call import Call, CallStatus
from app.models.user import User
from app.services import app_settings, audit
from app.services.live_listen import SpoolListener, UnsupportedCodec
from app.services.permissions import attach_scope, can_access_call, has_permission
from app.services.security import decode_claims, password_fingerprint

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_LISTENERS = 5
MAX_SECONDS = 4 * 3600
TICK = 0.1
_active = 0


def _enabled() -> bool:
    return str(app_settings.get("LIVE_LISTEN_ENABLED", "false")).lower() == "true"


def spool_dir() -> str:
    return os.getenv("CAPTURE_SPOOL_DIR", "./data/spool")


@router.get("/status")
async def status(user: User = Depends(require("calls.listen"))):
    return {"enabled": _enabled()}


async def _refuse(ws: WebSocket, message: str, code: int = 1008):
    try:
        await ws.send_json({"type": "error", "message": message})
        await ws.close(code=code)
    except Exception:
        pass


async def _user_from(token) -> User | None:
    claims = decode_claims(token) if isinstance(token, str) else None
    if not claims:
        return None
    async with AsyncSessionLocal() as db:
        user = await db.get(User, claims["sub"])
        if user is not None:
            await attach_scope(db, user)
    if user is None or not user.is_active:
        return None
    if claims.get("pwv") and claims["pwv"] != password_fingerprint(user.password_hash):
        return None
    return user


@router.websocket("/{call_id}")
async def listen(ws: WebSocket, call_id: int):
    global _active
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=10)
    except Exception:
        return await _refuse(ws, "Sign-in was not received.")
    user = await _user_from(first.get("token") if isinstance(first, dict) else None)
    if user is None:
        return await _refuse(ws, "Please sign in again.")
    if not has_permission(user, "calls.listen"):
        return await _refuse(ws, "Your role cannot listen to live calls.")
    if not _enabled():
        return await _refuse(ws, "Live listening is switched off. An admin can turn it on in Settings.")

    async with AsyncSessionLocal() as db:
        call = (await db.execute(select(Call).where(Call.id == call_id))).scalar_one_or_none()
        ok = call is not None and can_access_call(user, call)
        live = ok and call.status == CallStatus.IN_PROGRESS and call.source == "live"
        label = f"{call.caller} → {call.called}" if ok else ""
        sip_id = call.call_id if ok else ""
    if not ok:
        return await _refuse(ws, "That call was not found.")
    path = spool_path(spool_dir(), sip_id)
    if not live or not os.path.exists(path):
        return await _refuse(ws, "This call is not being captured live right now.")
    if _active >= MAX_LISTENERS:
        return await _refuse(ws, "Too many people are listening right now. Try again in a moment.")

    _active += 1
    started = time.monotonic()
    async with AsyncSessionLocal() as db:
        await audit.record(db, user, "call.listen.start", call_id=call_id, detail=label,
                           request=ws)
    reason = "stopped"
    try:
        listener = SpoolListener(path)
        await asyncio.to_thread(listener.start_near_end)
        await ws.send_json({"type": "ready", "rate": 8000, "channels": 2, "label": label})
        recheck = started
        while True:
            if time.monotonic() - started > MAX_SECONDS:
                reason = "time limit"
                await ws.send_json({"type": "ended", "message": "Listening stopped after 4 hours."})
                break
            try:
                pcm = await asyncio.to_thread(listener.read)
            except FileNotFoundError:
                reason = "call ended"
                await ws.send_json({"type": "ended", "message": "The call has ended."})
                break
            except UnsupportedCodec:
                reason = "unsupported codec"
                await ws.send_json({"type": "error", "message": "This call uses a codec that cannot be played live. Only G.711 is supported."})
                break
            if pcm:
                await ws.send_bytes(pcm)
            if time.monotonic() - recheck > 30:             # sign-out, deactivation or switching it off ends the session
                recheck = time.monotonic()
                fresh = await _user_from(first.get("token"))
                if fresh is None or not has_permission(fresh, "calls.listen") or not _enabled():
                    reason = "access withdrawn"
                    await ws.send_json({"type": "ended", "message": "Listening is no longer allowed."})
                    break
            # also notice the browser leaving while the call is quiet
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=TICK)
            except asyncio.TimeoutError:
                pass
    except WebSocketDisconnect:
        reason = "listener left"
    except Exception:
        logger.exception("Live listening failed")
        reason = "error"
    finally:
        _active -= 1

        async def log_stop():
            async with AsyncSessionLocal() as db:
                await audit.record(db, user, "call.listen.stop", call_id=call_id,
                                   detail=f"{label}, {int(time.monotonic() - started)}s, {reason}", request=ws)
        try:
            await asyncio.shield(log_stop())            # still written if the connection task is being cancelled
        except Exception:
            logger.exception("Could not write the listening stop entry")
        try:
            await ws.close()
        except Exception:
            pass
