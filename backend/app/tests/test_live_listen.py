"""Live listening: the spool mixer, the permission, and the WebSocket (access rules and audit trail)."""
import os
import struct
import sys

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from starlette.testclient import TestClient

from app.capture.rtp_spool import RECORD_HEADER, spool_path
from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.audit_log import AuditLog
from app.models.call import Call, CallStatus
from app.models.user import User
from app.services import app_settings
from app.services.live_listen import SpoolListener, UnsupportedCodec
from app.services.permissions import has_permission
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth


def record(direction, seq, payload, pt=0, rtp_ts=None):
    ts = seq * 160 if rtp_ts is None else rtp_ts
    return RECORD_HEADER.pack(1.0, direction, pt, seq, ts, 7, len(payload)) + payload


def write(path, *records):
    with open(path, "ab") as f:
        for r in records:
            f.write(r)


def samples(pcm):
    import array
    a = array.array("h")
    a.frombytes(pcm)
    return list(a)


def test_mixes_caller_left_callee_right(tmp_path):
    p = str(tmp_path / "x.spool")
    write(p, record(0, 0, b"\xff" * 160), record(1, 0, b"\x80" * 160))     # PCMU: 0xFF is silence, 0x80 is loud
    ln = SpoolListener(p)
    out = samples(ln.read())
    assert len(out) == 320                                                 # 160 stereo frames
    left, right = out[0::2], out[1::2]
    assert set(left) == {0} and set(right) == {32124}
    assert ln.codec == "PCMU"


def test_new_records_are_picked_up_and_partial_record_waits(tmp_path):
    p = str(tmp_path / "x.spool")
    write(p, record(0, 0, b"\xff" * 160), record(1, 0, b"\xff" * 160))
    ln = SpoolListener(p)
    assert len(ln.read()) == 160 * 4
    rec = record(0, 1, b"\xff" * 160)
    write(p, rec[:50])                                                     # half written
    assert ln.read() == b""
    write(p, rec[50:], record(1, 1, b"\xff" * 160))
    assert len(ln.read()) == 160 * 4


def test_starts_near_the_end_not_the_beginning(tmp_path):
    p = str(tmp_path / "x.spool")
    write(p, *[record(d, i, b"\xff" * 160) for i in range(400) for d in (0, 1)])
    out = SpoolListener(p).read()
    assert 0 < len(out) < 160 * 4 * 60                                     # well under the 400 packets stored


def test_silence_gap_is_filled_and_quiet_side_does_not_stall(tmp_path):
    p = str(tmp_path / "x.spool")
    seqs = [*range(0, 10), *range(12, 22)]                                  # two packets missing in the middle
    write(p, *[record(0, q, b"\xff" * 160) for q in seqs])                  # only the caller speaks
    out = SpoolListener(p).read()
    # 22 packets of timeline (gap filled) minus the 0.1 s held back for the silent side, as stereo 16-bit frames
    assert len(out) == (22 * 160 - 800) * 4


def test_other_codec_is_refused(tmp_path):
    p = str(tmp_path / "x.spool")
    write(p, record(0, 0, b"\x00" * 20, pt=18))
    with pytest.raises(UnsupportedCodec):
        SpoolListener(p).read()


def test_roles():
    for role, flag, allowed in (("admin", False, True), ("supervisor", True, True), ("supervisor", False, False), ("user", True, False)):
        assert has_permission(User(role=role, can_listen=flag), "calls.listen") is allowed


# ── WebSocket ────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def world(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    monkeypatch.setenv("CAPTURE_SPOOL_DIR", str(tmp_path / "spool"))
    os.makedirs(tmp_path / "spool")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        for name, role in (("root", "admin"), ("sup", "supervisor"), ("sam", "user")):
            db.add(User(username=name, role=role, extensions="1001", can_listen=(role == "supervisor"), password_hash=hash_password("x")))
        db.add(User(username="mute", role="supervisor", password_hash=hash_password("x")))      # supervisor without the listen switch
        db.add(Call(call_id="sip-1", caller="1001", called="1002", status=CallStatus.IN_PROGRESS, source="live"))
        db.add(Call(call_id="sip-2", caller="1001", called="1002", status=CallStatus.ANSWERED, source="live"))
        await db.commit()
        ids = {u.username: u.id for u in (await db.execute(select(User))).scalars()}
        cids = {c.call_id: c.id for c in (await db.execute(select(Call))).scalars()}
    write(spool_path(str(tmp_path / "spool"), "sip-1"), record(0, 0, b"\xff" * 160), record(1, 0, b"\xff" * 160))
    yield ids, cids
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


def ask(call_id, token, end_call_file=None):
    """Open the socket, send the token and return every JSON message up to the first problem or 'ready' plus a frame."""
    out = []
    with TestClient(app) as tc, tc.websocket_connect(f"/listen/{call_id}") as ws:
        ws.send_json({"token": token})
        msg = ws.receive_json()
        out.append(msg)
        if msg.get("type") == "ready":
            out.append(ws.receive_bytes())
            if end_call_file:                       # the call finishes: the server ends the session and writes its stop entry first
                os.unlink(end_call_file)
                out.append(ws.receive_json())
                ws.receive()                        # the close frame arrives only after the stop entry is written
    return out


@pytest.mark.asyncio
async def test_switched_off_by_default_and_wrong_roles_refused(world, monkeypatch):
    ids, cids = world
    sup = create_token(ids["sup"])
    assert "switched off" in ask(cids["sip-1"], sup)[0]["message"]
    monkeypatch.setenv("LIVE_LISTEN_ENABLED", "true")
    app_settings.clear_cache()
    assert "cannot listen" in ask(cids["sip-1"], create_token(ids["sam"]))[0]["message"]
    assert "cannot listen" in ask(cids["sip-1"], create_token(ids["mute"]))[0]["message"]      # supervisor, but not allowed to listen
    assert "sign in" in ask(cids["sip-1"], "junk")[0]["message"]
    assert "not being captured" in ask(cids["sip-2"], sup)[0]["message"]     # already finished


@pytest.mark.asyncio
async def test_supervisor_hears_audio_and_it_is_audited(world, monkeypatch):
    ids, cids = world
    monkeypatch.setenv("LIVE_LISTEN_ENABLED", "true")
    app_settings.clear_cache()
    out = ask(cids["sip-1"], create_token(ids["sup"]), end_call_file=spool_path(os.environ["CAPTURE_SPOOL_DIR"], "sip-1"))
    assert out[2] == {"type": "ended", "message": "The call has ended."}
    assert out[0]["type"] == "ready" and out[0]["rate"] == 8000 and len(out[1]) == 160 * 4
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(AuditLog).where(AuditLog.action.like("call.listen%")).order_by(AuditLog.id))).scalars().all()
    assert [r.action for r in rows] == ["call.listen.start", "call.listen.stop"]
    assert "call ended" in rows[1].detail
    assert rows[0].username == "sup" and rows[0].call_id == cids["sip-1"] and "1001" in rows[0].detail
