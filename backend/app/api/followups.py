"""
Missed calls that still need a call back. A missed call stops being listed when the caller later
had an answered call with anyone (a call back, or they rang again and got through), or when
someone marks it done. People only see calls for their own extensions unless they may see all.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require
from app.db.database import get_db
from app.models.call import Call, CallStatus
from app.models.extension_name import ExtensionName
from app.models.followup import FollowupDone
from app.models.user import User
from app.services import audit
from app.services.permissions import call_scope

router = APIRouter()

MAX_ROWS = 200
MAX_DONE = 500


class DoneBody(BaseModel):
    call_ids: list[int] = Field(min_length=1, max_length=MAX_DONE)


async def _pending(db: AsyncSession, user: User, days: int) -> list[dict]:
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    scope = call_scope(user)

    q = select(Call.id, Call.call_id, Call.caller, Call.called, Call.start_time).where(
        Call.status == CallStatus.MISSED, Call.start_time >= since, Call.caller.is_not(None), Call.caller != "")
    if scope is not None:
        q = q.where(scope)
    missed = (await db.execute(q.order_by(Call.start_time.desc()).limit(5000))).all()
    if not missed:
        return []

    done = set((await db.execute(select(FollowupDone.call_id).where(
        FollowupDone.call_id.in_([m.call_id for m in missed])))).scalars())
    missed = [m for m in missed if m.call_id not in done]
    if not missed:
        return []

    # Latest answered call per number since the oldest miss: a later one means the caller was reached.
    numbers = {m.caller for m in missed}
    aq = select(Call.caller, Call.called, Call.start_time).where(
        Call.status == CallStatus.ANSWERED, Call.start_time >= min(m.start_time for m in missed))
    if scope is not None:
        aq = aq.where(scope)
    last_answered: dict[str, datetime] = {}
    for caller, called, st in (await db.execute(aq)).all():
        for n in (caller, called):
            if n in numbers and (n not in last_answered or st > last_answered[n]):
                last_answered[n] = st

    groups: dict[str, dict] = {}
    for m in missed:                                    # newest first
        if m.caller in last_answered and last_answered[m.caller] > m.start_time:
            continue
        g = groups.setdefault(m.caller, {"caller": m.caller, "count": 0, "last_missed": m.start_time,
                                         "latest_call_id": m.id, "extensions": [], "call_ids": []})
        g["count"] += 1
        g["call_ids"].append(m.id)
        if m.called and m.called not in g["extensions"]:
            g["extensions"].append(m.called)
    rows = sorted(groups.values(), key=lambda g: g["last_missed"], reverse=True)[:MAX_ROWS]

    wanted = {g["caller"] for g in rows} | {e for g in rows for e in g["extensions"]}
    names = dict((await db.execute(select(ExtensionName.extension, ExtensionName.name).where(
        ExtensionName.extension.in_(wanted)))).all())
    for g in rows:
        g["caller_name"] = names.get(g["caller"])
        g["extensions"] = [{"extension": e, "name": names.get(e)} for e in g["extensions"][:5]]
        g["last_missed"] = g["last_missed"].isoformat()
    return rows


@router.get("")
async def list_followups(
    days: int = Query(7, ge=1, le=30),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.view_all", "calls.view_own")),
):
    return {"days": days, "callers": await _pending(db, user, days)}


@router.post("/done")
async def mark_done(
    body: DoneBody, request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require("calls.view_all", "calls.view_own")),
):
    """Mark missed calls as handled. Calls the person cannot see, or that were not missed, are ignored."""
    q = select(Call.call_id).where(Call.id.in_(body.call_ids), Call.status == CallStatus.MISSED)
    scope = call_scope(user)
    if scope is not None:
        q = q.where(scope)
    ids = set((await db.execute(q)).scalars())
    have = set((await db.execute(select(FollowupDone.call_id).where(FollowupDone.call_id.in_(ids)))).scalars()) if ids else set()
    for cid in ids - have:
        db.add(FollowupDone(call_id=cid, done_by=user.username))
    await db.commit()
    if ids - have:
        await audit.record(db, user, "followup.done", request=request, detail=f"{len(ids - have)} missed calls")
    return {"marked": len(ids - have)}
