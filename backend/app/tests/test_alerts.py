"""Alerts: MOS estimate, poor-quality / one-way / capture-down rules, dedupe, API and permissions."""
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import text, select

from app.capture.status import write_status
from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.alert import Alert
from app.models.audit_log import AuditLog
from app.models.call import Call, CallStatus
from app.models.rtp_stream import RTPStream
from app.models.user import User
from app.services.alerts import evaluate_calls, evaluate_capture
from app.services.quality import call_mos, estimate_mos
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _stream(cid, loss=0.0, jitter=5.0, one_way=False, packets=500):
    return RTPStream(call_id=cid, codec="PCMU/8000", packet_count=packets, packet_loss_pct=loss,
                     jitter_ms=jitter, is_one_way=one_way)


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        db.add(User(username="root", role="admin", password_hash=hash_password("x")))
        db.add(User(username="sup", role="supervisor", password_hash=hash_password("x")))
        db.add(User(username="sam", role="user", extensions="1001", password_hash=hash_password("x")))
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def _add_call(cid, source="live", status=CallStatus.ANSWERED, talk=60, streams=()):
    async with AsyncSessionLocal() as db:
        c = Call(call_id=cid, caller="1001", called="2001", status=status, source=source,
                 start_time=_now() - timedelta(minutes=5), talk_duration=talk)
        db.add(c)
        await db.flush()
        for s in streams:
            s.call_id = c.id
            db.add(s)
        await db.commit()
        return c.id


async def _alerts():
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(Alert))).scalars().all()


class TestMos:
    def test_clean_call_is_good_and_loss_lowers_it(self):
        assert estimate_mos(0, 5, "PCMU/8000") > 4.2
        assert estimate_mos(0, 5, "PCMU/8000") > estimate_mos(2, 5, "PCMU/8000") > estimate_mos(8, 5, "PCMU/8000")

    def test_jitter_lowers_it_and_bounds_hold(self):
        assert estimate_mos(0, 5) > estimate_mos(0, 150)
        assert 1.0 <= estimate_mos(100, 1000) <= 4.5

    def test_call_mos_uses_the_weakest_direction_and_ignores_empty_streams(self):
        good, bad, empty = _stream(0), _stream(0, loss=6), _stream(0, loss=50, packets=0)
        assert call_mos([good, bad, empty]) == estimate_mos(6, 5, "PCMU/8000")
        assert call_mos([empty]) is None


class TestCallRules:
    @pytest.mark.asyncio
    async def test_good_call_raises_nothing(self):
        await _add_call("ok", streams=[_stream(0), _stream(0)])
        assert await evaluate_calls(AsyncSessionLocal) == 0

    @pytest.mark.asyncio
    async def test_poor_quality_alert_once_with_severity(self):
        cid = await _add_call("bad", streams=[_stream(0, loss=2.0, jitter=10), _stream(0)])
        assert await evaluate_calls(AsyncSessionLocal) == 1
        assert await evaluate_calls(AsyncSessionLocal) == 0           # no duplicate on the next cycle
        a = (await _alerts())[0]
        assert (a.kind, a.call_id, a.severity) == ("poor_quality", cid, "warning")
        cid2 = await _add_call("awful", streams=[_stream(0, loss=8)])
        await evaluate_calls(AsyncSessionLocal)
        assert [x.severity for x in await _alerts() if x.call_id == cid2] == ["critical"]

    @pytest.mark.asyncio
    async def test_reused_call_id_after_clear_all_still_alerts(self):
        first = await _add_call("bad1", streams=[_stream(0, loss=8)])
        assert await evaluate_calls(AsyncSessionLocal) == 1
        async with AsyncSessionLocal() as db:                       # "Clear all data" removes calls, SQLite hands out the id again
            await db.execute(text("DELETE FROM rtp_streams")); await db.execute(text("DELETE FROM calls")); await db.commit()
        second = await _add_call("bad2", streams=[_stream(0, loss=8)])
        assert second == first
        async with AsyncSessionLocal() as db:
            (await db.get(Call, second)).start_time = _now() - timedelta(minutes=1)
            await db.commit()
        assert await evaluate_calls(AsyncSessionLocal) == 1

    @pytest.mark.asyncio
    async def test_one_way_audio_needs_real_talk_time(self):
        await _add_call("short", talk=2, streams=[_stream(0, one_way=True)])
        await _add_call("long", talk=40, streams=[_stream(0, one_way=True)])
        await evaluate_calls(AsyncSessionLocal)
        assert [a.kind for a in await _alerts()] == ["one_way_audio"]

    @pytest.mark.asyncio
    async def test_uploaded_calls_never_alert(self):
        await _add_call("old", source="upload", streams=[_stream(0, loss=20)])
        assert await evaluate_calls(AsyncSessionLocal) == 0

    @pytest.mark.asyncio
    async def test_old_calls_outside_the_lookback_are_ignored(self):
        cid = await _add_call("ancient", streams=[_stream(0, loss=20)])
        async with AsyncSessionLocal() as db:
            (await db.get(Call, cid)).start_time = _now() - timedelta(hours=48)
            await db.commit()
        assert await evaluate_calls(AsyncSessionLocal) == 0


class TestCaptureRule:
    @pytest.mark.asyncio
    async def test_down_then_recovered(self, tmp_path):
        write_status({"running": False, "error": "Cannot capture on 'eth9'"})
        await evaluate_capture(AsyncSessionLocal)
        await evaluate_capture(AsyncSessionLocal)                     # still one open alert
        alerts = await _alerts()
        assert len(alerts) == 1 and alerts[0].kind == "capture_down" and alerts[0].resolved_at is None
        write_status({"running": True, "interface": "eth1"})
        await evaluate_capture(AsyncSessionLocal)
        assert (await _alerts())[0].resolved_at is not None

    @pytest.mark.asyncio
    async def test_never_configured_is_not_an_alert(self):
        await evaluate_capture(AsyncSessionLocal)
        assert await _alerts() == []


async def _h(username):
    async with AsyncSessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.username == username))).scalar_one()
    return {"Authorization": f"Bearer {create_token(uid)}"}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


class TestApi:
    @pytest.mark.asyncio
    async def test_list_count_acknowledge_and_audit(self, client):
        await _add_call("bad", streams=[_stream(0, loss=8)])
        await evaluate_calls(AsyncSessionLocal)
        h = await _h("sup")
        assert (await client.get("/alerts/count", headers=h)).json() == {"open": 1}
        alert = (await client.get("/alerts", headers=h)).json()[0]
        r = await client.post(f"/alerts/{alert['id']}/acknowledge", headers=h)
        assert r.status_code == 200 and r.json()["acknowledged_by"] == "sup"
        assert (await client.get("/alerts/count", headers=h)).json() == {"open": 0}
        assert (await client.get("/alerts", headers=h)).json() == []
        assert len((await client.get("/alerts?status=all", headers=h)).json()) == 1
        async with AsyncSessionLocal() as db:
            assert "alert.acknowledge" in [r.action for r in (await db.execute(select(AuditLog))).scalars()]

    @pytest.mark.asyncio
    async def test_normal_users_and_anonymous_are_refused(self, client):
        assert (await client.get("/alerts", headers=await _h("sam"))).status_code == 403
        assert (await client.get("/alerts/count")).status_code == 401
        assert (await client.post("/alerts/1/acknowledge", headers=await _h("sam"))).status_code == 403

    @pytest.mark.asyncio
    async def test_unknown_alert_is_404(self, client):
        assert (await client.post("/alerts/999/acknowledge", headers=await _h("root"))).status_code == 404


class TestHardenedRules:
    def test_labels_from_the_network_are_kept_short_and_plain(self):
        from app.services.alerts import _clean
        assert _clean("bob\r\nBcc: evil@x.com") == "bobBcc evil@x.com"
        assert "<" not in _clean("<!channel>") and len(_clean("9" * 500)) == 40
        assert _clean(None) == "?" and _clean("<>") == "?"

    @pytest.mark.asyncio
    async def test_alert_titles_never_contain_raw_sip_text(self):
        async with AsyncSessionLocal() as db:
            c = Call(call_id="x", caller="<!channel>\r\nevil", called="2001", status=CallStatus.ANSWERED,
                     source="live", start_time=_now() - timedelta(minutes=5), talk_duration=60)
            db.add(c)
            await db.flush()
            db.add(_stream(c.id, loss=9))
            await db.commit()
        await evaluate_calls(AsyncSessionLocal)
        title = (await _alerts())[0].title
        assert "<" not in title and "\n" not in title and "\r" not in title

    @pytest.mark.asyncio
    async def test_capture_down_resolves_when_service_is_stopped_on_purpose(self):
        write_status({"running": False, "error": "Cannot capture on 'eth9'"})
        await evaluate_capture(AsyncSessionLocal)
        write_status({"running": False, "state": "stopped"})
        await evaluate_capture(AsyncSessionLocal)
        assert (await _alerts())[0].resolved_at is not None

    @pytest.mark.asyncio
    async def test_running_service_with_a_leftover_error_text_does_not_flap(self):
        write_status({"running": True, "interface": "eth1", "error": "old message"})
        for _ in range(3):
            await evaluate_capture(AsyncSessionLocal)
        assert await _alerts() == []

    @pytest.mark.asyncio
    async def test_one_failing_stage_does_not_stop_the_others(self, monkeypatch):
        import asyncio
        from app.services import alerts as alerts_mod
        ran = []

        async def boom(sf):
            raise RuntimeError("database is locked")

        async def ok_capture(sf):
            ran.append("capture")

        async def ok_deliver(sf):
            ran.append("deliver")

        monkeypatch.setattr(alerts_mod, "evaluate_calls", boom)
        monkeypatch.setattr(alerts_mod, "evaluate_capture", ok_capture)
        monkeypatch.setattr(alerts_mod, "deliver_pending", ok_deliver)

        async def stop(_):
            raise asyncio.CancelledError
        monkeypatch.setattr(alerts_mod.asyncio, "sleep", stop)
        with pytest.raises(asyncio.CancelledError):
            await alerts_mod.alerts_loop(AsyncSessionLocal, 1)
        assert ran == ["capture", "deliver"]

    def test_interval_setting_survives_typos_and_tiny_values(self, monkeypatch):
        from app.services.alerts import alerts_interval
        monkeypatch.setenv("ALERT_INTERVAL_SECONDS", "soon")
        assert alerts_interval() == 60
        monkeypatch.setenv("ALERT_INTERVAL_SECONDS", "0")
        assert alerts_interval() == 5


class TestAcknowledgeIsAtomic:
    @pytest.mark.asyncio
    async def test_if_the_audit_row_cannot_be_written_the_alert_stays_open(self, client, monkeypatch):
        await _add_call("bad", streams=[_stream(0, loss=8)])
        await evaluate_calls(AsyncSessionLocal)
        h = await _h("sup")
        alert_id = (await client.get("/alerts", headers=h)).json()[0]["id"]

        async def failing_record(*a, **k):
            raise RuntimeError("audit table unavailable")
        with monkeypatch.context() as m:
            m.setattr("app.api.alerts.audit.record", failing_record)
            with pytest.raises(RuntimeError):
                await client.post(f"/alerts/{alert_id}/acknowledge", headers=h)
        assert (await client.get("/alerts/count", headers=h)).json() == {"open": 1}


class TestAcknowledgeAll:
    @pytest.mark.asyncio
    async def test_clears_every_open_alert_with_one_audit_entry(self, client):
        for i in range(3):
            await _add_call(f"bad{i}", streams=[_stream(0, loss=8)])
        await evaluate_calls(AsyncSessionLocal)
        h = await _h("sup")
        assert (await client.get("/alerts/count", headers=h)).json() == {"open": 3}
        r = await client.post("/alerts/acknowledge-all", headers=h)
        assert r.json() == {"acknowledged": 3}
        assert (await client.get("/alerts/count", headers=h)).json() == {"open": 0}
        async with AsyncSessionLocal() as db:
            rows = [x for x in (await db.execute(select(AuditLog))).scalars() if x.action == "alert.acknowledge_all"]
        assert len(rows) == 1 and rows[0].detail == "3 alerts"
        assert (await client.post("/alerts/acknowledge-all", headers=h)).json() == {"acknowledged": 0}

    @pytest.mark.asyncio
    async def test_normal_users_cannot(self, client):
        assert (await client.post("/alerts/acknowledge-all", headers=await _h("sam"))).status_code == 403


def test_rtp_stream_schema_reports_mos():
    from app.schemas.schemas import RTPStreamSchema
    good = RTPStreamSchema(id=1, packet_count=500, packet_loss_pct=0.0, jitter_ms=2.0, codec="PCMU")
    bad = RTPStreamSchema(id=2, packet_count=500, packet_loss_pct=3.0, jitter_ms=2.0, codec="PCMU")
    empty = RTPStreamSchema(id=3, packet_count=0)
    assert good.mos > 4.0 > bad.mos
    assert empty.mos is None
    assert "mos" in good.model_dump()
