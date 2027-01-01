"""Overview dashboard: window, outcome totals, per-hour buckets, scoping by role."""
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.main import app
from app.models.call import Call, CallStatus
from app.models.user import User
from app.services.security import create_token, hash_password

pytestmark = pytest.mark.real_auth


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _call(cid, caller, called, status, ago_h, talk=None, audio=None):
    return Call(call_id=cid, caller=caller, called=called, status=status,
                start_time=_now() - timedelta(hours=ago_h), talk_duration=talk, audio_path=audio)


@pytest_asyncio.fixture(autouse=True)
async def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_SECRET", "t")
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path / "rec"))
    (tmp_path / "rec").mkdir()
    (tmp_path / "rec" / "c.wav").write_bytes(b"RIFF" + b"\0" * 2000)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as db:
        for name, role, ext in [("root", "admin", None), ("sam", "user", "1001")]:
            db.add(User(username=name, role=role, extensions=ext, password_hash=hash_password("x")))
        db.add_all([
            _call("a", "1001", "2001", CallStatus.ANSWERED, 1, talk=60, audio="c.wav"),
            _call("b", "2002", "1001", CallStatus.MISSED, 2),
            _call("c", "2001", "2002", CallStatus.ANSWERED, 3, talk=30, audio="c.wav"),
            _call("d", "2001", "2002", CallStatus.MISSED, 3),
            _call("e", "2003", "2002", CallStatus.REJECTED, 4),
            _call("live", "1001", "2001", CallStatus.IN_PROGRESS, 0),
            _call("old", "1001", "2001", CallStatus.ANSWERED, 30),  # outside a 24h window
        ])
        await db.commit()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def _h(username):
    async with AsyncSessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.username == username))).scalar_one()
    return {"Authorization": f"Bearer {create_token(uid)}"}


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_admin_totals_cover_the_window_only(client):
    r = (await client.get("/overview", headers=await _h("root"))).json()
    assert r["total"] == 6                       # the 30h-old call is outside the window
    assert (r["answered"], r["missed"], r["rejected"], r["in_progress"]) == (2, 2, 1, 1)
    assert r["answer_rate"] == 40.0              # 2 answered of 5 finished (live call excluded)
    assert r["avg_talk_seconds"] == 45.0
    assert r["recordings"]["count"] == 2
    assert r["recordings"]["bytes"] == 2 * 2004 and "missing" not in r["recordings"]


@pytest.mark.asyncio
async def test_missing_recording_files_are_reported_not_hidden(client, tmp_path):
    (tmp_path / "rec" / "c.wav").unlink()
    r = (await client.get("/overview", headers=await _h("root"))).json()
    assert r["recordings"]["count"] == 2 and r["recordings"]["bytes"] == 0 and r["recordings"]["missing"] == 2


@pytest.mark.asyncio
async def test_wider_window_includes_older_calls(client):
    r = (await client.get("/overview?hours=48", headers=await _h("root"))).json()
    assert r["total"] == 7


@pytest.mark.asyncio
async def test_hourly_buckets_are_complete_and_add_up(client):
    r = (await client.get("/overview", headers=await _h("root"))).json()
    assert len(r["hourly"]) == 25
    assert sum(b["total"] for b in r["hourly"]) == r["total"]
    assert sum(b["missed"] for b in r["hourly"]) == r["missed"]


@pytest.mark.asyncio
async def test_rankings(client):
    r = (await client.get("/overview", headers=await _h("root"))).json()
    assert r["busiest_extensions"][0]["calls"] >= r["busiest_extensions"][-1]["calls"]
    assert {"extension": "2002", "name": None, "missed": 1} in r["most_missed_extensions"]
    assert {"extension": "1001", "name": None, "missed": 1} in r["most_missed_extensions"]


@pytest.mark.asyncio
async def test_normal_user_sees_only_own_calls_and_extensions(client):
    r = (await client.get("/overview", headers=await _h("sam"))).json()
    assert r["total"] == 3                       # a, b and the live call involve 1001
    assert [e["extension"] for e in r["busiest_extensions"]] == ["1001"]
    assert r["most_missed_extensions"] == [{"extension": "1001", "name": None, "missed": 1}]
    assert "bytes" not in r["recordings"]        # disk usage is not for normal users
    assert r["recordings"]["count"] == 1


@pytest.mark.asyncio
async def test_requires_login(client):
    assert (await client.get("/overview")).status_code == 401


@pytest.mark.asyncio
async def test_empty_window_has_no_rates(client):
    async with AsyncSessionLocal() as db:
        for c in (await db.execute(select(Call))).scalars():
            await db.delete(c)
        await db.commit()
    r = (await client.get("/overview", headers=await _h("root"))).json()
    assert r["total"] == 0 and r["answer_rate"] is None and r["avg_talk_seconds"] is None


@pytest.mark.asyncio
async def test_export_csv_has_summary_and_rankings(client):
    r = await client.get("/overview/export?format=csv&hours=24", headers=await _h("root"))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and r.headers["content-disposition"].endswith('.csv"')
    text = r.content.decode("utf-8-sig")
    assert "Calls,6" in text and "Busiest extensions" in text and "Hour (UTC)" in text


@pytest.mark.asyncio
async def test_export_pdf_is_a_pdf(client):
    r = await client.get("/overview/export?format=pdf", headers=await _h("root"))
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


@pytest.mark.asyncio
async def test_export_is_scoped_for_normal_user(client):
    admin = (await client.get("/overview/export?format=csv", headers=await _h("root"))).content.decode("utf-8-sig")
    sam = (await client.get("/overview/export?format=csv", headers=await _h("sam"))).content.decode("utf-8-sig")
    assert "Calls,6" in admin
    assert "Calls,3" in sam       # a, b and live involve 1001


@pytest.mark.asyncio
async def test_export_rejects_bad_input(client):
    h = await _h("root")
    assert (await client.get("/overview/export?format=xml", headers=h)).status_code == 422
    assert (await client.get("/overview/export?hours=500", headers=h)).status_code == 422
    assert (await client.get("/overview/export")).status_code == 401


def test_csv_cells_cannot_run_as_formulas():
    from app.services.overview_export import _cell
    assert _cell("=1+1").startswith("'") and _cell("@x").startswith("'") and _cell("1001") == "1001"


@pytest.mark.asyncio
async def test_overview_includes_previous_period(client):
    async with AsyncSessionLocal() as db:
        db.add(_call("p1", "1001", "2001", CallStatus.ANSWERED, 30, talk=10))   # 24-48h ago
        db.add(_call("p2", "1001", "2001", CallStatus.MISSED, 40))
        await db.commit()
    r = (await client.get("/overview", headers=await _h("root"))).json()
    # the fixture's 30h-old call plus the two added above
    assert r["previous"]["total"] == 3 and r["previous"]["missed"] == 1 and r["previous"]["answered"] == 2
    assert r["total"] == 6                       # the current window is unchanged


@pytest.mark.asyncio
async def test_rankings_carry_extension_names_into_export(client):
    from app.models.extension_name import ExtensionName
    async with AsyncSessionLocal() as db:
        db.add(ExtensionName(extension="2002", name="Reception"))
        await db.commit()
    h = await _h("root")
    r = (await client.get("/overview", headers=h)).json()
    assert {e["extension"]: e["name"] for e in r["busiest_extensions"]}["2002"] == "Reception"
    assert [e for e in r["busiest_extensions"] if e["extension"] == "2001"][0]["name"] is None
    csv_text = (await client.get("/overview/export?format=csv", headers=h)).content.decode("utf-8-sig")
    assert "Reception (2002)" in csv_text


@pytest.mark.asyncio
async def test_outlook_lists_only_disks_needing_attention(client, monkeypatch):
    from app.services import forecast
    monkeypatch.setattr(forecast, "read_disk", lambda p: (3 * 1024 ** 3, 100 * 1024 ** 3))
    r = (await client.get("/overview/outlook", headers=await _h("root"))).json()
    assert len(r["disks"]) == 1 and r["disks"][0]["level"] == "critical"
    monkeypatch.setattr(forecast, "read_disk", lambda p: (90 * 1024 ** 3, 100 * 1024 ** 3))
    assert (await client.get("/overview/outlook", headers=await _h("root"))).json() == {"disks": []}
    assert (await client.get("/overview/outlook", headers=await _h("sam"))).status_code == 403
