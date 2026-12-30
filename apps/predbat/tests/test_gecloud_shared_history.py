"""Known energy-flow cases for declared shared-grid history and real fetch integration."""

import asyncio
import copy
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from gecloud import SharedMeterHistory
from tests.test_ge_cloud import MockGECloudData
from tests.test_gecloud_shared_meter import configured
from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session


START = datetime(2026, 10, 27, tzinfo=timezone.utc)


def record(minute, consumption, imported, exported, pv=20):
    """Construct synthetic lifetime counters at an explicit source clock."""
    return {"last_updated": (START + timedelta(minutes=minute)).isoformat(), "consumption": consumption, "import": imported, "export": exported, "pv": pv}


def history_sources():
    """Describe charging, export and idle flows with independently specified site energy.

    First interval: grid imports 5 kWh; inverters absorb 1 and 2 kWh; house uses 2.
    Next: each inverter supplies 2 kWh, grid exports 3; house uses 1.
    Last: inverters idle, grid supplies the house's 1 kWh.
    """
    return {
        "inverter_a": [record(0, 100, 50, 10), record(60, 104, 55, 10), record(120, 103, 55, 13, 22), record(180, 104, 56, 13, 22)],
        "inverter_b": [record(0, 200, 70, 30), record(60, 203, 75, 30), record(120, 202, 75, 33, 22), record(180, 203, 76, 33, 22)],
    }


def expect_invalid(sources):
    """Unknown history must raise instead of becoming zero energy or a native fallback."""
    try:
        SharedMeterHistory.combine(sources, START + timedelta(days=1))
    except ValueError:
        return
    raise AssertionError("Invalid shared history accepted")


def counter_cases():
    """Exercise signed export, offsets, resets, asynchronous sources, gaps and daily rollover."""
    sources = history_sources()
    original = copy.deepcopy(sources)
    data = SharedMeterHistory.combine(sources, START + timedelta(days=1))
    assert sources == original
    assert [round(row["consumption"] - data[0]["consumption"], 6) for row in data] == [0, 2, 3, 4]
    assert data[-1]["import"] - data[0]["import"] == 6
    assert data[-1]["export"] - data[0]["export"] == 3
    assert data[-1]["pv"] - data[0]["pv"] == 4
    assert max(row["source_gap_seconds"] for row in data) == 3600
    assert data[-1]["timing_estimated"]
    assert SharedMeterHistory.combine(dict(reversed(list(sources.items()))), START + timedelta(days=1)) == data

    # Only the common 02-10 minute window is observable. Constant known rates give 1.6 kWh.
    skewed = {"a": [record(0, 100, 50, 10), record(10, 104, 55, 10)], "b": [record(2, 200, 70, 30), record(12, 203, 75, 30)]}
    aligned = SharedMeterHistory.combine(skewed, START + timedelta(days=1))
    assert math.isclose(aligned[-1]["consumption"] - aligned[0]["consumption"], 1.6)
    assert aligned[0]["last_updated"] == record(2, 0, 0, 0)["last_updated"]
    assert aligned[-1]["last_updated"] == record(10, 0, 0, 0)["last_updated"]
    # Rounding dips must plateau until recovery, not accumulate artificial reset energy.
    rounding = {"a": [record(0, 100, 50, 10), record(1, 100, 50, 10), record(2, 100.1, 50, 10)], "b": [record(0, 200, 70, 30), record(1, 199.9, 70, 30), record(2, 200.1, 70, 30)]}
    smoothed = SharedMeterHistory.combine(rounding, START + timedelta(days=1))
    assert math.isclose(smoothed[-1]["consumption"] - smoothed[0]["consumption"], 0.2)
    assert smoothed[1]["consumption"] == smoothed[0]["consumption"]
    # The measured counter step is 0.1 kWh. A larger rollback cannot hide in a bigger fleet.
    for count in (2, 10):
        rollback = {str(i): [record(0, 100, 50, 10), record(10, 100, 50, 10)] for i in range(count)}
        rollback["0"][1]["consumption"] -= 0.3
        expect_invalid(rollback)
        rollback["0"][1]["consumption"] += 0.1
        assert SharedMeterHistory.combine(rollback, START + timedelta(days=1))[-1]["consumption"] == 0
    # Several individually small export ticks can conceal clipped counters.
    clipped = {serial: [record(i, 100, 50, 10 + i / 10) for i in range(5)] for serial in ("a", "b")}
    try:
        SharedMeterHistory.combine(clipped, START + timedelta(days=1))
        raise AssertionError("Export counted as consumption while every counter was flat")
    except ValueError as exc:
        assert "stalled" in str(exc)
    # A signed counter can fall while another stays level, with no change in site load.
    for i, row in enumerate(clipped["b"]):
        row["consumption"] -= i / 10
    assert math.isclose(SharedMeterHistory.combine(clipped, START + timedelta(days=1))[-1]["consumption"], 0, abs_tol=1e-9)
    # Lifetime offsets and local midnight do not reset the combined series.
    shifted = copy.deepcopy(sources)
    for rows in shifted.values():
        for row in rows:
            row["last_updated"] = (datetime.fromisoformat(row["last_updated"]) + timedelta(hours=23)).isoformat()
    midnight = SharedMeterHistory.combine(shifted, START + timedelta(days=2))
    assert midnight[-1]["consumption"] - midnight[0]["consumption"] == 4

    for value in (math.nan, math.inf, True, None, "200"):
        broken = copy.deepcopy(sources)
        broken["inverter_b"][1]["consumption"] = value
        expect_invalid(broken)
    for key in ("import", "export", "pv"):
        broken = copy.deepcopy(sources)
        broken["inverter_b"][2][key] = 0
        expect_invalid(broken)
    broken = copy.deepcopy(sources)
    broken["inverter_b"][1].pop("export")
    expect_invalid(broken)
    expect_invalid({"a": [], "b": sources["inverter_b"]})
    expect_invalid({"a": sources["inverter_a"]})
    broken = copy.deepcopy(sources)
    broken["inverter_b"].append(record(60, 999, 75, 30))
    expect_invalid(broken)
    broken = copy.deepcopy(sources)
    broken["inverter_b"][2]["consumption"] = 0
    expect_invalid(broken)
    # Future packets are excluded, not used as hindsight in a replay.
    truncated = SharedMeterHistory.combine(sources, START + timedelta(minutes=60))
    assert truncated[-1]["consumption"] - truncated[0]["consumption"] == 2


async def download_cases():
    """Use real manual configuration, paginated downloads, raw caching and failure handling."""
    direct = configured()
    direct.config_args["ge_cloud_shared_meter_history"] = True
    data = MockGECloudData()
    data.config_args = direct.config_args
    data.base = SimpleNamespace(components=SimpleNamespace(get_component=lambda name: direct if name == "gecloud" else None))
    data.max_days_previous = 0
    rows = history_sources()
    data._now_utc_exact = START + timedelta(hours=3)
    direct.raw_meter_samples = {}
    for serial, records in rows.items():
        row = records[-1]
        direct.meter[serial] = {"time": row["last_updated"], "total": {"consumption": row["consumption"], "grid": {"import": row["import"], "export": row["export"]}, "solar": row["pv"]}}
        direct.raw_meter_samples[serial] = copy.deepcopy(direct.meter[serial])
    data.get_ge_url = AsyncMock(side_effect=[(rows["inverter_a"][:2], "https://api.givenergy.cloud/next"), (rows["inverter_a"][2:], None), (rows["inverter_b"], None)])
    data._mock_storage = SimpleNamespace(load=AsyncMock(return_value=None), save=AsyncMock(return_value=True))
    assert data.shared_meter_members() == ("inverter_a", "inverter_b")
    assert await data.download_ge_data(data.now_utc_exact)
    combined, oldest = data.get_data()
    assert combined[-1]["consumption"] - combined[0]["consumption"] == 4
    assert oldest == START
    assert data.get_ge_url.await_count == 3
    assert data.shared_history_key == ("inverter_a", "inverter_b")
    assert not data.shared_history_error
    data._mock_storage.save.assert_awaited_once()
    direct.devices_dict["battery"].append("inverter_c")
    try:
        data.get_data()
        raise AssertionError("Old cohort accepted after topology changed")
    except ValueError:
        pass
    direct.devices_dict["battery"].pop()
    data.get_ge_url = AsyncMock(side_effect=[(rows["inverter_a"], None), ({}, None)])
    assert not await data.download_ge_data(data.now_utc_exact)
    assert data.get_data()[0] == combined, "A failed refresh must retain a complete, fresh last-good cohort"
    data._now_utc_exact += timedelta(minutes=6)
    assert data.get_data()[0] == combined
    assert data.shared_history_tail_age_seconds == 360, "Retained counters keep their real source age"
    data._now_utc_exact -= timedelta(minutes=6)
    data._now_utc_exact += timedelta(minutes=31)
    try:
        data.get_data()
        raise AssertionError("Last-good historical cohort retained beyond its bounded age")
    except ValueError as exc:
        assert "expired" in str(exc)
    data._now_utc_exact -= timedelta(minutes=31)
    direct.config_args["ge_cloud_automatic_split_ct"] = True
    assert data.shared_meter_members() == ()
    direct.config_args["ge_cloud_automatic_split_ct"] = False
    direct.config_args["ge_cloud_load_today_ignore"] = True
    assert data.shared_meter_members() == ()
    direct.config_args["ge_cloud_load_today_ignore"] = False
    direct.devices_dict["battery"] = ["three_phase_aggregate"]
    assert data.shared_meter_members() == ()
    direct.config_args["ge_cloud_shared_meter_history"] = False
    direct.devices_dict["pv"] = ["additional_pv"]
    assert data.shared_meter_members() == (), "Existing shared-CT users must opt in to reconstructed history"
    return data


def fetch_case():
    """The actual fetch path must retain corrected history instead of overriding it with native load."""
    from unit_test import create_predbat

    base = create_predbat()
    base.now_utc = START + timedelta(hours=3)
    base.minutes_now = 180
    base.max_days_previous = 1
    base.import_export_scaling = 1
    data = MockGECloudData()
    direct = configured(config={"ge_cloud_shared_meter_history": True})
    direct.raw_meter_samples = {}
    data.config_args = direct.config_args
    data._now_utc_exact = base.now_utc
    sources = history_sources()
    data.shared_history_snapshot = {"members": ("inverter_a", "inverter_b"), "sources": sources, "downloaded_at": base.now_utc}
    for serial, records in sources.items():
        row = records[-1]
        direct.meter[serial] = {"time": row["last_updated"], "total": {"consumption": row["consumption"], "grid": {"import": row["import"], "export": row["export"]}, "solar": row["pv"]}}
        direct.raw_meter_samples[serial] = copy.deepcopy(direct.meter[serial])
    base.components = SimpleNamespace(get_component=lambda name: data if name == "gecloud_data" else direct if name == "gecloud" else None)
    data.base = SimpleNamespace(components=base.components)
    base.args.update({key: ["sensor.native_must_not_override"] for key in ("load_today", "import_today", "export_today", "pv_today")})
    base.minute_data_load = Mock(side_effect=AssertionError("Native load overrides corrected source"))
    base.minute_data_import_export = Mock(side_effect=AssertionError("Native counters override corrected cohort"))
    assert base.download_ge_data(base.now_utc)
    assert base.load_minutes_source == "ge_cloud_shared_meter"
    assert math.isclose(base.load_minutes_now, 4, abs_tol=0.1)
    assert math.isclose(base.import_today_now, 6, abs_tol=0.1)
    assert math.isclose(base.export_today_now, 3, abs_tol=0.1)
    # Exercise the actual plan and fetch boundaries. An invalid cohort must neither
    # escape the scheduled update nor drive execution with missing or native data.
    base.args["ge_cloud_data"] = True
    base.args.pop("template", None)
    base.update_time = Mock()
    base.save_current_config = Mock()
    base.download_predbat_releases = Mock()
    base.fetch_config_options = Mock()
    base.expose_config = Mock()
    base.record_status = Mock()
    base.execute_once = Mock()
    base.fetch_inverter_data = Mock(side_effect=AssertionError("Planning continued without valid history"))
    snapshot = data.shared_history_snapshot
    reset = copy.deepcopy(snapshot)
    reset["sources"]["inverter_a"][1]["import"] = 0
    for invalid, reason in ((None, "unavailable"), (dict(snapshot, downloaded_at=base.now_utc - timedelta(minutes=31)), "expired"), (reset, "reset")):
        data.shared_history_snapshot = invalid
        base.record_status.reset_mock()
        base.update_pred()
        assert reason in base.record_status.call_args.args[0]
        assert base.record_status.call_args.kwargs["had_errors"]
        base.execute_once.assert_not_called()
    data.shared_history_snapshot = snapshot
    with patch.object(base, "fetch_sensor_data", side_effect=ValueError("unrelated")):
        try:
            base.plan_once()
            raise AssertionError("Unrelated fetch exception was swallowed")
        except ValueError as exc:
            assert str(exc) == "unrelated"
    # A two-minute source lag must use the last observed period, not the held-flat tail.
    base.now_utc += timedelta(minutes=2)
    base.minutes_now += 2
    data._now_utc_exact = base.now_utc
    assert base.download_ge_data(base.now_utc)
    assert base.load_last_period > 0.9
    # Distinct newer source packets add known grid-supplied energy to the idle house.
    for serial in direct.raw_meter_samples:
        meter = direct.raw_meter_samples[serial]
        meter["time"] = (START + timedelta(minutes=181)).isoformat()
        meter["total"]["consumption"] += 0.1
        meter["total"]["grid"]["import"] += 0.1
    updated, _ = data.get_data()
    assert math.isclose(updated[-1]["consumption"], 4.1)


async def raw_meter_case():
    """A fresh null leaf must never re-stamp a cached counter as a new measurement."""
    direct = configured(config={"ge_cloud_shared_meter_history": True})
    data = MockGECloudData()
    data.config_args = direct.config_args
    data.base = SimpleNamespace(components=SimpleNamespace(get_component=lambda name: direct))
    sources = history_sources()
    data._now_utc_exact = START + timedelta(hours=3)
    data.shared_history_snapshot = {"members": tuple(sorted(sources)), "sources": sources, "downloaded_at": data.now_utc_exact}
    for serial, rows in sources.items():
        row = rows[-1]
        meter = {"time": row["last_updated"], "total": {"consumption": row["consumption"], "grid": {"import": row["import"], "export": row["export"]}, "solar": row["pv"]}}
        direct.async_get_inverter_data_retry = AsyncMock(return_value=meter)
        direct.meter[serial] = await direct.async_get_inverter_meter(serial)
    expected, _ = data.get_data()
    bad = copy.deepcopy(direct.meter["inverter_a"])
    bad["time"] = (data.now_utc_exact + timedelta(minutes=1)).isoformat()
    bad["total"]["consumption"] += 2
    bad["total"]["grid"]["import"] = None
    direct.async_get_inverter_data_retry = AsyncMock(return_value=bad)
    merged = await direct.async_get_inverter_meter("inverter_a", direct.meter["inverter_a"])
    assert merged["total"]["grid"]["import"] == 56
    assert direct.raw_meter_samples["inverter_a"]["total"]["grid"]["import"] is None
    data._now_utc_exact += timedelta(minutes=1)
    retained, _ = data.get_data()
    assert retained == expected
    assert data.shared_history_tail_age_seconds == 60
    for serial, rows in sources.items():
        row = rows[-1]
        valid = {"time": data.now_utc_exact.isoformat(), "total": {"consumption": row["consumption"] + 0.1, "grid": {"import": row["import"] + 0.1, "export": row["export"]}, "solar": row["pv"]}}
        direct.async_get_inverter_data_retry = AsyncMock(return_value=valid)
        await direct.async_get_inverter_meter(serial)
    recovered, _ = data.get_data()
    assert math.isclose(recovered[-1]["consumption"], 4.1)
    assert data.shared_history_tail_age_seconds == 0
    # Complete packets can advance normally while arriving more than five minutes late.
    data._now_utc_exact = START + timedelta(minutes=200)
    for serial, rows in sources.items():
        row = rows[-1]
        direct.raw_meter_samples[serial] = {"time": (START + timedelta(minutes=192)).isoformat(), "total": {"consumption": row["consumption"] + 0.2, "grid": {"import": row["import"] + 0.2, "export": row["export"]}, "solar": row["pv"]}}
    delayed, _ = data.get_data()
    assert math.isclose(delayed[-1]["consumption"], 4.2)
    assert data.shared_history_tail_age_seconds == 480
    assert data.shared_history_tail_delayed
    # An older subsequent packet must not move the retained source backwards.
    for meter in direct.raw_meter_samples.values():
        meter["time"] = (START + timedelta(minutes=190)).isoformat()
    assert data.get_data()[0] == delayed


async def failed_page_cache_case():
    """Exercise real HTTP parsing and prove successful pages survive a failed later member."""
    direct = configured(config={"ge_cloud_shared_meter_history": True})
    data = MockGECloudData()
    data.config_args = direct.config_args
    data.base = SimpleNamespace(components=SimpleNamespace(get_component=lambda name: direct))
    data.max_days_previous = 0
    data._now_utc_exact = START + timedelta(hours=3)
    sources = history_sources()
    responses = []
    for serial in sources:
        rows = [{"time": r["last_updated"], "total": {"consumption": r["consumption"], "grid": {"import": r["import"], "export": r["export"]}, "solar": r["pv"]}} for r in sources[serial]]
        responses.append(create_aiohttp_mock_response(status=200, json_data={"data": rows}))
    failure = create_aiohttp_mock_response(status=429)
    sessions = [create_aiohttp_mock_session(r) for r in (responses[0], failure, failure, responses[1])]
    data._mock_storage = SimpleNamespace(load=AsyncMock(return_value=None), save=AsyncMock(return_value=True))
    with patch("aiohttp.ClientSession", side_effect=sessions) as session:
        assert not await data.download_ge_data(data.now_utc_exact)
        assert data._mock_storage.save.await_count == 1
        assert len(data.ge_url_cache) == 1
        assert data.shared_history_retry_at == data.now_utc_exact + timedelta(seconds=60)
        assert not await data.download_ge_data(data.now_utc_exact)
        assert data.shared_history_retry_at == data.now_utc_exact + timedelta(seconds=120)
        assert session.call_count == 3, "The successful member page must come from cache on retry"
        data._now_utc_exact += timedelta(seconds=60)
        assert await data.run(60, False)
        assert session.call_count == 3, "Backoff must prevent requests on the intermediate minute"
        data._now_utc_exact += timedelta(seconds=60)
        assert await data.run(120, False)
        assert session.call_count == 4
    assert data.shared_history_failures == 0


async def startup_and_transition_case():
    """Discovery finishing after startup is retried within one minute, not ten."""
    direct = configured(config={"ge_cloud_shared_meter_history": True})
    direct.devices_dict = {}
    data = MockGECloudData()
    data.config_args = direct.config_args
    data.base = SimpleNamespace(components=SimpleNamespace(get_component=lambda name: direct))
    data._now_utc_exact = START + timedelta(hours=3)
    assert await data.run(0, True)
    assert data.shared_history_error
    data.download_ge_data = AsyncMock(return_value=True)
    assert await data.run(60, False)
    data.download_ge_data.assert_awaited_once()
    # Turning correction off also schedules a native-history refresh within a minute.
    data.shared_history_snapshot = {"members": ("a", "b")}
    data.config_args["ge_cloud_shared_meter_history"] = False
    assert await data.run(120, False)
    assert data.download_ge_data.await_count == 2


def run_shared_history_tests():
    """Run the counter and fetch regressions through the existing GE suite."""
    counter_cases()
    asyncio.run(download_cases())
    asyncio.run(startup_and_transition_case())
    asyncio.run(raw_meter_case())
    asyncio.run(failed_page_cache_case())
    fetch_case()
    return 0
