"""Early warnings: disk forecast, call volume and quality trend."""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.db.database import engine, Base, AsyncSessionLocal
from app.models.alert import Alert
from app.models.call import Call, CallStatus
from app.models.metric_sample import MetricSample
from app.models.rtp_stream import RTPStream
from app.services import app_settings, forecast

NOW = datetime(2027, 1, 5, 12, 30, 0)
GB = 1024 ** 3


def series(start_free, per_day, hours=48, step=4, total=100 * GB):
    t0 = NOW - timedelta(hours=hours)
    return [(t0 + timedelta(hours=h), int(start_free - per_day * h / 24), total) for h in range(0, hours + 1, step)]


def test_days_until_full_steady_decline():
    days, per_day = forecast.days_until_full(series(50 * GB, 5 * GB))
    assert per_day == pytest.approx(5 * GB, rel=0.01)
    assert days == pytest.approx(8, abs=0.3)          # 50 - 2 days*5 = 40 GB left, 5 GB/day


def test_no_forecast_when_stable_short_or_growing():
    assert forecast.days_until_full(series(50 * GB, 0)) is None
    assert forecast.days_until_full(series(50 * GB, -1 * GB)) is None
    assert forecast.days_until_full(series(50 * GB, 5 * GB, hours=6, step=1)) is None     # under 12 h of history
    assert forecast.days_until_full([]) is None


def test_cleanup_resets_the_trend():
    old = series(50 * GB, 5 * GB, hours=48)
    freed = [(t + timedelta(hours=49), f + 40 * GB, tot) for t, f, tot in series(50 * GB, 1 * GB, hours=48)]
    days, per_day = forecast.days_until_full(old + freed)
    assert per_day == pytest.approx(1 * GB, rel=0.05)


def test_disk_levels():
    assert forecast.disk_level(50 * GB, 100 * GB, 30) is None
    assert forecast.disk_level(50 * GB, 100 * GB, 10) == "warning"
    assert forecast.disk_level(50 * GB, 100 * GB, 2) == "critical"
    assert forecast.disk_level(8 * GB, 100 * GB, None) == "warning"
    assert forecast.disk_level(3 * GB, 100 * GB, None) == "critical"


def test_volume_levels():
    assert forecast.volume_level(2, [40, 50, 45]) == ("low", pytest.approx(45))
    assert forecast.volume_level(0, [40, 50, 45])[0] == "low"
    assert forecast.volume_level(40, [40, 50, 45]) is None
    assert forecast.volume_level(200, [40, 50, 45])[0] == "high"
    assert forecast.volume_level(0, [40, 50]) is None            # not enough history
    assert forecast.volume_level(0, [3, 2, 4]) is None           # normally too quiet to judge


def test_quality_drop():
    assert forecast.quality_drop(3.8, 4.2) == pytest.approx(0.4)
    assert forecast.quality_drop(4.1, 4.2) is None
    assert forecast.quality_drop(None, 4.2) is None


@pytest_asyncio.fixture(autouse=True)
async def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RECORDINGS_DIR", raising=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    app_settings.clear_cache()
    forecast._last_run.clear()
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    app_settings.clear_cache()


async def test_sample_disks_is_hourly_and_prunes():
    async with AsyncSessionLocal() as s:
        s.add(MetricSample(ts=NOW - timedelta(days=90), name="disk:data", free=1, total=2))
        await s.commit()
    await forecast.sample_disks(AsyncSessionLocal, now=NOW)
    await forecast.sample_disks(AsyncSessionLocal, now=NOW + timedelta(minutes=10))      # too soon
    async with AsyncSessionLocal() as s:
        rows = (await s.execute(select(MetricSample))).scalars().all()
    assert len(rows) == 1 and rows[0].ts == NOW


async def test_capacity_alert_opens_and_resolves(monkeypatch):
    t0 = datetime.utcnow() - timedelta(hours=48)
    async with AsyncSessionLocal() as s:
        for h in range(0, 49, 4):
            s.add(MetricSample(ts=t0 + timedelta(hours=h), name="disk:data", free=int(20 * GB - 5 * GB * h / 24), total=100 * GB))
        await s.commit()
    monkeypatch.setattr(forecast, "read_disk", lambda p: (int(10 * GB), 100 * GB))
    await forecast.evaluate_forecast(AsyncSessionLocal)
    async with AsyncSessionLocal() as s:
        alerts = (await s.execute(select(Alert).where(Alert.kind == "capacity"))).scalars().all()
    assert len(alerts) == 1 and alerts[0].severity in ("warning", "critical") and alerts[0].resolved_at is None
    await forecast.evaluate_forecast(AsyncSessionLocal)                                  # no duplicate
    async with AsyncSessionLocal() as s:
        assert len((await s.execute(select(Alert).where(Alert.kind == "capacity"))).scalars().all()) == 1
        await s.execute(MetricSample.__table__.delete())
        await s.commit()
    monkeypatch.setattr(forecast, "read_disk", lambda p: (90 * GB, 100 * GB))
    await forecast.evaluate_forecast(AsyncSessionLocal)
    async with AsyncSessionLocal() as s:
        a = (await s.execute(select(Alert).where(Alert.kind == "capacity"))).scalars().one()
    assert a.resolved_at is not None


async def test_switched_off(monkeypatch):
    monkeypatch.setenv("PREDICTIVE_ALERTS_ENABLED", "false")
    app_settings.clear_cache()
    monkeypatch.setattr(forecast, "read_disk", lambda p: (1 * GB, 100 * GB))
    await forecast.evaluate_forecast(AsyncSessionLocal)
    async with AsyncSessionLocal() as s:
        assert (await s.execute(select(Alert))).scalars().all() == []


async def _calls(n, hour_start, source="live"):
    async with AsyncSessionLocal() as s:
        for i in range(n):
            s.add(Call(call_id=f"c{hour_start.isoformat()}-{i}", status=CallStatus.ANSWERED, source=source,
                       start_time=hour_start + timedelta(minutes=i % 59), caller="1001", called="1002"))
        await s.commit()


async def test_volume_report_flags_a_quiet_hour():
    hour = NOW.replace(minute=0, second=0) - timedelta(hours=1)
    for w in range(1, 5):
        await _calls(30, hour - timedelta(weeks=w))
    await _calls(2, hour)
    async with AsyncSessionLocal() as s:
        r = await forecast.volume_report(s, now=NOW)
    assert r["calls"] == 2 and r["usual"] == 30 and r["level"] == "low"


async def test_volume_report_needs_history():
    hour = NOW.replace(minute=0, second=0) - timedelta(hours=1)
    await _calls(30, hour - timedelta(weeks=1))
    await _calls(0, hour)
    async with AsyncSessionLocal() as s:
        r = await forecast.volume_report(s, now=NOW)
    assert r["level"] is None and r["usual"] is None


async def _streams(n, start, loss, jitter):
    async with AsyncSessionLocal() as s:
        for i in range(n):
            c = Call(call_id=f"q{start.isoformat()}-{i}", status=CallStatus.ANSWERED, source="live", start_time=start + timedelta(seconds=i), caller="1001", called="1002")
            s.add(c)
            await s.flush()
            s.add(RTPStream(call_id=c.id, ssrc=str(i), packet_count=500, packet_loss_pct=loss, jitter_ms=jitter, codec="PCMU"))
        await s.commit()


async def test_quality_report_detects_drop():
    await _streams(120, NOW - timedelta(days=3), 0.0, 5.0)
    await _streams(50, NOW - timedelta(hours=5), 6.0, 60.0)
    async with AsyncSessionLocal() as s:
        r = await forecast.quality_report(s, None, now=NOW)
        scoped = await forecast.quality_report(s, ["9999"], now=NOW)
    assert r["drop"] is not None and r["recent"] < r["base"]
    assert scoped["drop"] is None


async def test_quality_report_needs_enough_calls():
    await _streams(120, NOW - timedelta(days=3), 0.0, 5.0)
    await _streams(5, NOW - timedelta(hours=5), 6.0, 60.0)
    async with AsyncSessionLocal() as s:
        assert (await forecast.quality_report(s, None, now=NOW))["drop"] is None
