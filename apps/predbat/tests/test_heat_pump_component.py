# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for the heat-pump forecast component and its wiring into the load forecast (#6157)."""

import asyncio
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np

from heat_pump_component import (
    HeatPumpForecast,
    cumulative_results,
    daily_means_from_hourly,
    daily_means_from_statistics,
    hourly_from_incrementing,
    hourly_from_statistics,
    local_offset,
    parse_forecast_results,
)
from prediction import Prediction
from tests.test_infra import make_test_storage
from utils import heat_pump_exclude_ids, heat_pump_forecast_applied, heat_pump_meters

NOW = datetime(2026, 12, 20, 14, 30, tzinfo=timezone.utc)
MIDNIGHT = NOW.replace(hour=0, minute=0)
METER = "sensor.ashp_energy_total"
LOCAL = "sensor.ashp_outdoor_temperature"
LOCAL_OFFSET = 1.5


def _check(failed, condition, message):
    """Count a failed check, printing why."""
    if not condition:
        print("  FAIL: {}".format(message))
        return failed + 1
    return failed


def _house_temp(day_offset):
    """A synthetic daily mean temperature: a slow swing between about -1 and 13 C."""
    return 6.0 + 7.0 * np.sin(day_offset / 9.0)


def _house_hourly(temp):
    """The synthetic heat pump's day: 2 kWh hot water at 14:00, heating 07:00-22:00 from a known curve."""
    heating = max(0.0, 3.0 * (12.0 - temp))
    hourly = [0.0] * 24
    hourly[14] += 2.0
    for hour in range(7, 22):
        hourly[hour] += heating / 15.0
    return hourly


class _Components:
    """Components stand-in: storage, and a temperature component that knows the location."""

    def __init__(self, storage):
        self.storage = storage
        self.temperature = SimpleNamespace(get_coordinates=lambda: (52.1, -0.2))

    def get_component(self, name):
        """The storage or temperature stand-in."""
        return {"storage": self.storage, "temperature": self.temperature}.get(name)


class MockHeatPumpForecast(HeatPumpForecast):
    """HeatPumpForecast without ComponentBase's start-up, on a stand-in base."""

    def __init__(self, base, enable=True, entities=METER, shadow=False, load_exclude_energy=None, local=None):
        self.base = base
        self.prefix = "predbat"
        self.logs = []
        self.published = {}
        self.initialize(heat_pump_forecast_enable=enable, heat_pump_energy=entities, heat_pump_forecast_shadow=shadow, load_exclude_energy=load_exclude_energy, heat_pump_outdoor_temperature=local)

    def log(self, message):
        """Capture log lines."""
        self.logs.append(message)

    def dashboard_item(self, entity, state, attributes, app=None):
        """Capture published sensors."""
        self.published[entity] = {"state": state, "attributes": attributes}

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """The temperature sensor's results, built from the synthetic house."""
        if entity_id == "sensor.predbat_temperature" and attribute == "results":
            return self.base.temperature_results
        return default


def _make_base(history_days=60, storage=None):
    """A stand-in base with statistics for history_days, a temperature sensor and recent minute data."""
    rows = []
    local_rows = []
    for day_offset in range(-history_days, 0):
        hourly = _house_hourly(_house_temp(day_offset))
        for hour, energy in enumerate(hourly):
            stamp = MIDNIGHT + timedelta(days=day_offset, hours=hour)
            rows.append({"start": stamp.timestamp() * 1000.0, "change": energy})
            # A local outdoor sensor reading LOCAL_OFFSET warmer than the forecast temperature
            local_rows.append({"start": stamp.timestamp() * 1000.0, "mean": _house_temp(day_offset) + LOCAL_OFFSET})

    def statistics(ids, start, end, period="hour", types=("change",)):
        """Statistics for the meter (change) or the local sensor (mean) between start and end."""
        source, entity = (local_rows, LOCAL) if types == ("mean",) else (rows, METER)
        return {entity: [r for r in source if start.timestamp() * 1000 <= r["start"] < end.timestamp() * 1000]}

    temperature_results = {}
    for day_offset in range(-8, 3):
        for hour in range(24):
            stamp = MIDNIGHT + timedelta(days=day_offset, hours=hour)
            temperature_results[stamp.isoformat()] = _house_temp(day_offset)
    base = SimpleNamespace(
        now_utc=NOW,
        components=_Components(storage),
        ha_interface=SimpleNamespace(get_statistics=statistics),
        temperature_results=temperature_results,
        minute_data_import_export=lambda *a, **k: {},
    )
    return base


def _archive_for(component):
    """Patch the archive fetch to return the synthetic temperatures for any requested range."""

    async def fake_archive(start_day, end_day):
        """Hourly temperatures for each day in the range."""
        out = {}
        day = start_day
        while day <= end_day:
            offset = (day - MIDNIGHT.date()).days
            for hour in range(24):
                out[datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)] = _house_temp(offset)
            day += timedelta(days=1)
        return out

    component.fetch_archive_temperatures = AsyncMock(side_effect=fake_archive)


def _test_helpers():
    """The pure helpers: daily means, sensor results, statistics rows, incrementing series, cumulative results."""
    failed = 0
    hourly = {MIDNIGHT - timedelta(days=1) + timedelta(hours=h): 4.0 for h in range(24)}
    hourly.update({MIDNIGHT + timedelta(hours=h): 8.0 for h in range(10)})
    means = daily_means_from_hourly(hourly, MIDNIGHT)
    failed = _check(failed, means.get(MIDNIGHT.date() - timedelta(days=1)) == 4.0, "a full day's mean should be 4.0, got {}".format(means))
    failed = _check(failed, MIDNIGHT.date() not in means, "a day with only 10 hours should be left out")

    parsed = parse_forecast_results({"2026-12-20T01:00:00+00:00": "3.5", "bad": 1, "2026-12-20T02:00:00": 4})
    failed = _check(failed, len(parsed) == 2 and parsed[datetime(2026, 12, 20, 2, tzinfo=timezone.utc)] == 4.0, "results should parse to 2 readings, naive taken as UTC, got {}".format(parsed))

    rows = [{"start": (MIDNIGHT - timedelta(days=1)).timestamp() * 1000, "change": 1.5}, {"start": (MIDNIGHT - timedelta(days=1, hours=-5)).isoformat(), "change": 2.0}, {"start": None, "change": 1.0}]
    days = hourly_from_statistics(rows, MIDNIGHT)
    yesterday = days[MIDNIGHT.date() - timedelta(days=1)]
    failed = _check(failed, yesterday[0] == 1.5 and yesterday[5] == 2.0 and yesterday[1] is None, "statistics rows should land in their hours with gaps as None, got {}".format(yesterday))

    minutes_now = 14 * 60
    series = {}
    total = 0.0
    for ago in range(minutes_now + 3 * 1440, -1, -1):
        series[ago] = total
        total += 0.01
    out = hourly_from_incrementing(series, minutes_now, 2)
    failed = _check(failed, abs(out[1][0] - 0.6) < 1e-6 and len(out[1]) == 24, "an hour of the incrementing series should be 0.6 kWh, got {}".format(out[1][:2]))

    results = cumulative_results([0.1, 0.2, 0.3], NOW)
    failed = _check(failed, results[NOW.isoformat()] == 0.0 and results[(NOW + timedelta(minutes=15)).isoformat()] == 0.6, "cumulative results should start at 0 and reach 0.6, got {}".format(results))
    return failed


def _test_exclude_ids():
    """heat_pump_exclude_ids: only while enabled, no duplicates, entities only."""
    failed = 0
    failed = _check(failed, heat_pump_exclude_ids(False, METER) == [], "disabled should exclude nothing")
    failed = _check(failed, heat_pump_exclude_ids(True, None) == [], "no meter should exclude nothing")
    failed = _check(failed, heat_pump_exclude_ids(True, METER) == [METER], "a string meter should be excluded")
    failed = _check(failed, heat_pump_exclude_ids(True, [METER, METER, "not an entity"]) == [METER], "duplicates and non-entities should be dropped")
    failed = _check(failed, heat_pump_exclude_ids(True, METER, already=[METER]) == [], "a meter already in load_exclude_energy should not be added twice")

    # Which meters: heat_pump_energy first, else load_exclude_energy's heat_pump entries
    exclude = {"heat_pump": "sensor.hp_one", "HeatPump_2": ["sensor.hp_two"], "heatpump": "sensor.hp_three", "heat_pump_hot_water": "sensor.dhw", "hot_tub": "sensor.tub"}
    failed = _check(failed, heat_pump_meters(METER, exclude) == [METER], "heat_pump_energy should win over load_exclude_energy")
    failed = _check(failed, heat_pump_meters([METER, "sensor.other"]) == [METER, "sensor.other"], "a list should be kept in order")
    found = heat_pump_meters(None, exclude)
    failed = _check(failed, found == ["sensor.hp_one", "sensor.hp_two", "sensor.hp_three"], "the heat_pump, HeatPump_2 and heatpump entries should be found, not hot water or the tub, got {}".format(found))
    failed = _check(failed, heat_pump_meters(None, None) == [] and heat_pump_meters(None, ["sensor.x"]) == [], "nothing set, or a list in place of names, should find none")
    failed = _check(failed, heat_pump_forecast_applied(True, False) and not heat_pump_forecast_applied(True, True) and not heat_pump_forecast_applied(False, False), "applied only when on and not read-only")
    return failed


def _test_run_with_history(my_predbat):
    """A full first run: bootstrap from statistics and archive, fit the curve, publish, and keep the table in storage."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = make_test_storage(my_predbat, tmpdir)
        component = MockHeatPumpForecast(_make_base(history_days=60, storage=storage))
        _archive_for(component)
        asyncio.run(component.run(0, True))
        sensor = component.published.get("sensor.predbat_heat_pump_forecast")
        failed = _check(failed, sensor is not None, "the forecast sensor should be published; logs {}".format(component.logs))
        if sensor is None:
            return failed
        attributes = sensor["attributes"]
        failed = _check(failed, attributes["mode"] == "curve", "60 days of history should give a curve, got {}".format(attributes["mode"]))
        failed = _check(failed, 9.0 <= attributes.get("curve_base", 0) <= 15.0, "the balance point should be near 12 C, got {}".format(attributes.get("curve_base")))
        results = attributes["results"]
        failed = _check(failed, results[NOW.isoformat()] == 0.0, "the forecast should start at 0 at the run time")
        failed = _check(failed, len(results) == 48 * 12 + 1, "48 hours of 5-minute steps should be published, got {}".format(len(results)))
        failed = _check(failed, attributes["applied"] is True, "the forecast should be applied when not read-only")
        points = attributes["points"]
        failed = _check(failed, len(points) == 60 and len(points[0]) == 5, "60 days of chart points should be published, got {}".format(len(points)))
        failed = _check(failed, all(point[4] is not None for point in points), "each point should have the curve's value")
        unheated = [point for point in points if point[3] == "off"]
        failed = _check(failed, all(point[3] in ("used", "off") for point in points) and len(unheated) < 10, "clean synthetic days should be used, or off in a long spell with no heating, got {}".format([point for point in points if point[3] != "used"]))
        failed = _check(failed, all(point[2] <= 2.01 and point[1] >= 12.0 for point in unheated), "only days with no heating should be off, got {}".format(unheated))
        curve_points = attributes["curve_points"]
        failed = _check(failed, curve_points and curve_points[-1][1] <= curve_points[0][1], "the curve points should fall towards the mild end")
        days_kwh = attributes["forecast_days_kwh"]
        for offset in range(3):
            day = MIDNIGHT.date() + timedelta(days=offset)
            expected = sum(_house_hourly(_house_temp(offset)))
            got = days_kwh.get(day.isoformat())
            failed = _check(failed, got is not None and abs(got - expected) < max(2.0, 0.1 * expected), "day {} should forecast about {:.1f} kWh, got {}".format(offset, expected, got))
        failed = _check(failed, abs(sensor["state"] - sum(_house_hourly(_house_temp(0))[15:]) - _house_hourly(_house_temp(0))[14] * 0.5) < 2.0, "the state should be the rest of today, got {}".format(sensor["state"]))

        # The table survives a restart, so the next start does not bootstrap again
        restarted = MockHeatPumpForecast(_make_base(history_days=0, storage=storage))
        restarted.fetch_archive_temperatures = AsyncMock(return_value={})
        asyncio.run(restarted.run(0, True))
        failed = _check(failed, restarted.bootstrapped and len(restarted.table) >= 60, "the restarted component should load the stored table, got {} days".format(len(restarted.table)))
        failed = _check(failed, restarted.published["sensor.predbat_heat_pump_forecast"]["attributes"]["mode"] == "curve", "the restarted component should still fit a curve")
    return failed


def _test_run_short_history_fallback(my_predbat):
    """With only 5 days of history the curve is not ready, and the recent average day is forecast instead."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        component = MockHeatPumpForecast(_make_base(history_days=5, storage=make_test_storage(my_predbat, tmpdir)))
        _archive_for(component)
        asyncio.run(component.run(0, True))
        attributes = component.published["sensor.predbat_heat_pump_forecast"]["attributes"]
        failed = _check(failed, attributes["mode"] == "fallback", "5 days should not be enough for a curve, got {}".format(attributes["mode"]))
        tomorrow = attributes["forecast_days_kwh"][(MIDNIGHT.date() + timedelta(days=1)).isoformat()]
        recent = np.mean([sum(_house_hourly(_house_temp(offset))) for offset in range(-5, 0)])
        failed = _check(failed, abs(tomorrow - recent) < 0.5, "the fallback should be the recent average day {:.1f}, got {}".format(recent, tomorrow))
    return failed


def _test_run_disabled():
    """Disabled, or with no meter, it publishes nothing."""
    failed = 0
    for component in (MockHeatPumpForecast(_make_base(), enable=False), MockHeatPumpForecast(_make_base(), entities=None)):
        asyncio.run(component.run(0, True))
        failed = _check(failed, not component.published, "a disabled component should publish nothing, got {}".format(component.published))
    return failed


def _test_run_no_statistics(my_predbat):
    """With no long-term statistics (no web socket) the bootstrap is skipped and the recent history fills the table."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        base = _make_base(history_days=0, storage=make_test_storage(my_predbat, tmpdir))
        base.ha_interface = SimpleNamespace(get_statistics=lambda *a, **k: None)
        minutes_now = 14 * 60 + 30
        series = {}
        total = 0.0
        for ago in range(minutes_now + 9 * 1440, -1, -1):
            series[ago] = total
            total += 0.02
        base.minute_data_import_export = lambda *a, **k: series
        component = MockHeatPumpForecast(base)
        component.fetch_archive_temperatures = AsyncMock(return_value={})
        asyncio.run(component.run(0, True))
        failed = _check(failed, len(component.table) == 8, "8 recent days should be in the table, got {}".format(len(component.table)))
        failed = _check(failed, any("no long-term statistics" in line for line in component.logs), "the missing statistics should be logged")
        failed = _check(failed, component.published["sensor.predbat_heat_pump_forecast"]["attributes"]["mode"] == "fallback", "8 days should forecast in fallback mode")
    return failed


def _test_recent_days_from_statistics(my_predbat):
    """Recent days come from the long-term statistics, so a meter reset in the state history does not zero them."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        base = _make_base(history_days=30, storage=make_test_storage(my_predbat, tmpdir))
        # State history across a meter reset: the counter drops from 12000 to 0 four days ago
        minutes_now = 14 * 60 + 30
        series = {ago: (12000.0 if ago > minutes_now + 4 * 1440 else 0.0) for ago in range(minutes_now + 9 * 1440, -1, -1)}
        base.minute_data_import_export = lambda *a, **k: series
        component = MockHeatPumpForecast(base)
        _archive_for(component)
        asyncio.run(component.run(0, True))
        for days_ago in (1, 2, 6):
            day = (MIDNIGHT.date() - timedelta(days=days_ago)).strftime("%Y-%m-%d")
            expected = sum(_house_hourly(_house_temp(-days_ago)))
            got = component.table.get(day, {}).get("energy")
            failed = _check(failed, got is not None and abs(got - expected) < 0.01, "{} should keep its statistics energy {:.1f}, got {}".format(day, expected, got))
    return failed


def _test_shadow_and_fallback_meter(my_predbat):
    """Read-only mode publishes as normal but says it is not applied; the meter can come from load_exclude_energy."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        component = MockHeatPumpForecast(_make_base(history_days=30, storage=make_test_storage(my_predbat, tmpdir)), entities=None, shadow=True, load_exclude_energy={"heat_pump": METER})
        _archive_for(component)
        asyncio.run(component.run(0, True))
        sensor = component.published.get("sensor.predbat_heat_pump_forecast")
        failed = _check(failed, sensor is not None, "the load_exclude_energy heat_pump entry should be used as the meter")
        if sensor:
            failed = _check(failed, sensor["attributes"]["applied"] is False, "read-only mode should publish applied False")
        failed = _check(failed, any("read-only" in line for line in component.logs), "read-only mode should be logged")
    return failed


def _test_forecast_check():
    """Tomorrow's forecast is kept as the day-ahead one, today's from its first run; complete days are checked against actual."""
    failed = 0
    component = MockHeatPumpForecast(_make_base(history_days=0))
    today = MIDNIGHT.date()
    tomorrow = today + timedelta(days=1)
    component.log_forecast({today: [1.0] * 24, tomorrow: [0.5] * 24}, today)
    component.log_forecast({today: [2.0] * 24, tomorrow: [0.75] * 24}, today)
    failed = _check(failed, component.forecast_log[today.isoformat()] == 24.0, "today's forecast should be kept from its first run, got {}".format(component.forecast_log))
    failed = _check(failed, component.forecast_log[tomorrow.isoformat()] == 18.0, "tomorrow's should be the latest, got {}".format(component.forecast_log))
    # A total kept without hours (an earlier version) gets today's hours from the next run, leaving the total alone
    component.forecast_log_hourly.pop(today.isoformat())
    component.log_forecast({today: [3.0] * 24, tomorrow: [0.75] * 24}, today)
    failed = _check(failed, component.forecast_log[today.isoformat()] == 24.0 and component.forecast_log_hourly[today.isoformat()] == [3.0] * 24, "today's hours should be filled in without changing its total")
    hourly = component.forecast_hourly(tomorrow)
    failed = _check(failed, list(hourly) == [today.isoformat(), tomorrow.isoformat()] and hourly[tomorrow.isoformat()] == [0.75] * 24, "yesterday's and today's day-ahead hourly forecasts should be kept, got {}".format(hourly))
    # Two days ago, yesterday, today and tomorrow are published, and pruning keeps them
    third, fourth, fifth = (today + timedelta(days=n) for n in (2, 3, 4))
    component.log_forecast({tomorrow: [9.0] * 24, third: [0.1] * 24, fourth: [0.4] * 24}, tomorrow)
    component.log_forecast({third: [9.0] * 24, fourth: [0.2] * 24}, third)
    component.prune_table(third)
    hourly = component.forecast_hourly(third)
    failed = _check(failed, list(hourly) == [day.isoformat() for day in (today, tomorrow, third, fourth)], "two days ago to tomorrow should be published, got {}".format(list(hourly)))
    failed = _check(failed, hourly[tomorrow.isoformat()] == [0.75] * 24 and hourly[third.isoformat()] == [0.1] * 24, "past days and today should stay as forecast the day before, got {}".format(hourly))
    component.log_forecast({third: [9.0] * 24, fourth: [0.3] * 24}, third)
    hourly = component.forecast_hourly(third)
    failed = _check(failed, hourly[fourth.isoformat()] == [0.3] * 24 and hourly[third.isoformat()] == [0.1] * 24, "tomorrow should follow the latest run while today does not change, got {}".format(hourly))
    component.prune_table(fourth)
    failed = _check(failed, today.isoformat() not in component.forecast_log_hourly and tomorrow.isoformat() in component.forecast_log_hourly, "hours older than two days should be dropped")
    for day in (third, fourth, fifth):
        component.forecast_log.pop(day.isoformat(), None)

    # A day later, yesterday is complete with 20 kWh used
    component.set_day(tomorrow, hourly=[20.0 / 24] * 24)
    rows, mae = component.forecast_check(tomorrow + timedelta(days=1))
    failed = _check(failed, [row["date"] for row in rows] == [tomorrow.isoformat()], "only the complete day with a forecast should be checked, got {}".format(rows))
    failed = _check(failed, rows and rows[0]["actual"] == 20.0 and mae == 2.0, "forecast 18 against actual 20 should be 2.0 out, got {} {}".format(rows, mae))
    component.report_check(rows)
    component.report_check(rows)
    failed = _check(failed, sum("forecast 18.0 kWh, actual 20.0 kWh" in line for line in component.logs) == 1, "the check should be logged once, got {}".format(component.logs))

    # Old entries are pruned with the table
    component.forecast_log["2020-01-01"] = 1.0
    component.prune_table(today)
    failed = _check(failed, "2020-01-01" not in component.forecast_log, "old forecasts should be pruned")
    return failed


def _test_point_status():
    """Chart points say which days the fit used: a stuck meter and an outlier are marked."""
    failed = 0
    component = MockHeatPumpForecast(_make_base(history_days=0))
    today = MIDNIGHT.date()
    for offset in range(1, 41):
        day = today - timedelta(days=offset)
        temp = _house_temp(-offset)
        component.set_day(day, temp=temp, hourly=_house_hourly(temp))
    stuck_day = today - timedelta(days=2)
    component.set_day(stuck_day, temp=3.0, hourly=[0.0] * 24)
    spike_day = today - timedelta(days=5)
    component.set_day(spike_day, temp=4.0, hourly=[5.0] * 24)
    records = component.records()
    from heat_pump_forecast import fit_heating_curve

    curve = fit_heating_curve(records, today)
    points = {point[0]: point for point in component.chart_points(today, curve)}
    failed = _check(failed, points[stuck_day.isoformat()][3] == "stuck", "the 0 kWh cold day should be marked stuck, got {}".format(points[stuck_day.isoformat()]))
    failed = _check(failed, points[spike_day.isoformat()][3] == "outlier", "the 120 kWh day should be marked an outlier, got {}".format(points[spike_day.isoformat()]))
    for beside in (today - timedelta(days=1), today - timedelta(days=3)):
        failed = _check(failed, points[beside.isoformat()][3] == "stuck", "the part-recorded day beside the outage should be marked stuck, got {}".format(points[beside.isoformat()]))
    off = [point for point in points.values() if point[3] == "off"]
    failed = _check(failed, off and all(point[2] <= 2.01 for point in off), "the middle of the long mild spell with no heating should be marked off, got {}".format(off))
    used = [point for point in points.values() if point[3] == "used"]
    failed = _check(failed, len(used) == 40 - 4 - len(off), "every other day should be used, got {}".format(len(used)))
    return failed


def _test_statistics_in_chunks():
    """A year of statistics is fetched 30 days at a time; with no web socket it stops after the first try."""
    failed = 0
    calls = []

    def answer(ids, start, end, period="hour", types=("change",)):
        """Record the span asked for and answer one row per day."""
        calls.append((start, end))
        return {METER: [{"start": (start + timedelta(days=n)).timestamp() * 1000, "change": 1.0} for n in range((end - start).days)]}

    base = _make_base(history_days=0)
    base.ha_interface = SimpleNamespace(get_statistics=answer)
    component = MockHeatPumpForecast(base)
    start = MIDNIGHT - timedelta(days=365)
    rows = component.fetch_statistics(start, MIDNIGHT)
    failed = _check(failed, len(calls) == 13 and all((end - begin).days <= 30 for begin, end in calls), "expected 13 chunks of up to 30 days, got {}".format([(end - begin).days for begin, end in calls]))
    failed = _check(failed, calls[0][0] == start and calls[-1][1] == MIDNIGHT and len(rows) == 365, "the chunks should cover the whole year without gaps, got {} rows".format(len(rows)))

    calls.clear()
    base.ha_interface = SimpleNamespace(get_statistics=lambda *a, **k: calls.append(1))
    failed = _check(failed, component.fetch_statistics(start, MIDNIGHT) is None and len(calls) == 1, "with no answer it should give up after one try, got {} calls".format(len(calls)))
    return failed


def _test_local_temperature_sensor(my_predbat):
    """
    A local outdoor sensor reading 1.5 C warm: its offset is learned, the curve is fitted on it (balance point 1.5 C
    higher), the forecast temperatures are shifted to match, and the forecast comes out the same as without it.
    """
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        plain = MockHeatPumpForecast(_make_base(history_days=60, storage=make_test_storage(my_predbat, tmpdir)))
        _archive_for(plain)
        asyncio.run(plain.run(0, True))
    with tempfile.TemporaryDirectory() as tmpdir:
        local = MockHeatPumpForecast(_make_base(history_days=60, storage=make_test_storage(my_predbat, tmpdir)), local=LOCAL)
        _archive_for(local)
        asyncio.run(local.run(0, True))
    plain_attributes = plain.published["sensor.predbat_heat_pump_forecast"]["attributes"]
    attributes = local.published["sensor.predbat_heat_pump_forecast"]["attributes"]
    failed = _check(failed, attributes["temperature_source"] == LOCAL, "the local sensor should be the temperature source, got {}".format(attributes.get("temperature_source")))
    failed = _check(
        failed, abs(attributes["local_offset"] - LOCAL_OFFSET) < 0.01 and attributes["local_offset_spread"] < 0.01, "the offset should be 1.5 with no spread, got {} {}".format(attributes.get("local_offset"), attributes.get("local_offset_spread"))
    )
    failed = _check(failed, abs(attributes["curve_base"] - plain_attributes["curve_base"] - LOCAL_OFFSET) <= 0.5, "the balance point should move up by the offset, got {} against {}".format(attributes["curve_base"], plain_attributes["curve_base"]))
    for day, kwh in plain_attributes["forecast_days_kwh"].items():
        failed = _check(failed, abs(attributes["forecast_days_kwh"][day] - kwh) < 0.05 * max(kwh, 1.0), "{} should forecast the same with the local sensor ({} against {})".format(day, attributes["forecast_days_kwh"][day], kwh))
    failed = _check(failed, any("reads +1.5 C from the forecast temperature" in line for line in local.logs), "the offset should be logged, got {}".format(local.logs))
    return failed


def _test_local_offset():
    """The offset needs OFFSET_MIN_DAYS days with both temperatures; a day the sensor missed is fitted at forecast + offset."""
    failed = 0
    today = MIDNIGHT.date()
    table = {(today - timedelta(days=n)).isoformat(): {"temp": 5.0, "temp_local": 5.0 + (0.5 if n % 2 else 1.5)} for n in range(1, 4)}
    failed = _check(failed, local_offset(table, today)[0] is None, "three days should not be enough")
    table.update({(today - timedelta(days=n)).isoformat(): {"temp": 5.0, "temp_local": 5.0 + (0.5 if n % 2 else 1.5)} for n in range(4, 11)})
    offset, spread, days = local_offset(table, today)
    failed = _check(failed, days == 10 and abs(offset - 1.0) < 0.01 and abs(spread - 0.5) < 0.01, "ten days alternating +0.5 and +1.5 should give 1.0 and 0.5, got {} {} {}".format(offset, spread, days))
    table[(today - timedelta(days=40)).isoformat()] = {"temp": 5.0, "temp_local": 25.0}
    failed = _check(failed, local_offset(table, today)[2] == 10, "days older than the window should not count")

    component = MockHeatPumpForecast(_make_base(history_days=0), local=LOCAL)
    component.table = {**table, (today - timedelta(days=11)).isoformat(): {"temp": 3.0, "energy": 10.0, "hourly": None}}
    component.offset = local_offset(component.table, today)
    record = {r.day: r for r in component.records()}[today - timedelta(days=11)]
    failed = _check(failed, abs(record.mean_temp - 4.0) < 0.01, "a day without the sensor should be fitted at forecast + offset (4.0), got {}".format(record.mean_temp))

    rows = [{"start": (MIDNIGHT - timedelta(days=1, hours=-h)).timestamp() * 1000, "mean": 2.0 + h * 0.1} for h in range(24)]
    means = daily_means_from_statistics(rows, MIDNIGHT)
    failed = _check(failed, abs(means[today - timedelta(days=1)] - 3.15) < 0.01, "the daily mean of the statistics should be 3.15, got {}".format(means))
    return failed


def _test_hourly_targets(my_predbat):
    """The forecast targets carry today's 24 hourly temperatures from local midnight, or None when an hour is missing."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        base = _make_base(history_days=60, storage=make_test_storage(my_predbat, tmpdir))
        for hour in range(24):
            base.temperature_results[(MIDNIGHT + timedelta(hours=hour)).isoformat()] = float(hour)
        del base.temperature_results[(MIDNIGHT + timedelta(days=1, hours=5)).isoformat()]
        component = MockHeatPumpForecast(base)
        _archive_for(component)
        asyncio.run(component.run(0, True))
        targets = {target[0]: target for target in component.forecast_targets(MIDNIGHT.date())}
        today = targets.get(MIDNIGHT.date())
        failed = _check(failed, today is not None and today[2] == [float(hour) for hour in range(24)], "today should carry its hourly temperatures, got {}".format(today))
        tomorrow = targets.get(MIDNIGHT.date() + timedelta(days=1))
        failed = _check(failed, tomorrow is not None and tomorrow[2] is None, "a day with a missing hour should have no hourly temperatures, got {}".format(tomorrow))
    return failed


def _test_runs_at_new_day(my_predbat):
    """Between the 30-minute runs the component waits, except that it runs as soon as a new day starts."""
    failed = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        base = _make_base(history_days=30, storage=make_test_storage(my_predbat, tmpdir))
        component = MockHeatPumpForecast(base)
        _archive_for(component)
        asyncio.run(component.run(0, True))
        calls = []
        component.update_recent = lambda today, days: calls.append(today)
        asyncio.run(component.run(5, False))
        failed = _check(failed, not calls, "a run 5 seconds later on the same day should wait")
        base.now_utc = base.now_utc + timedelta(days=1)
        asyncio.run(component.run(10, False))
        failed = _check(failed, len(calls) == 1, "the first call on a new day should run, got {} runs".format(len(calls)))
        asyncio.run(component.run(15, False))
        failed = _check(failed, len(calls) == 1, "the next call on that day should wait again, got {} runs".format(len(calls)))
    return failed


def _test_plan_column(my_predbat):
    """output.py: the live plan's JSON holds each slot's heat pump energy, and the HTML that third-party cards read does not change."""
    failed = 0
    step = {minute: 0.05 for minute in range(0, my_predbat.forecast_minutes + 30, 5)}
    none = {minute: 0.0 for minute in step}
    my_predbat.plan_debug = True
    my_predbat.prediction = Prediction(my_predbat, none, none, step, step)
    my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best = [], [], [], []
    my_predbat.run_prediction([], [], [], [], False, end_record=my_predbat.end_record, save="best")

    def plan(forecast, applied, publish=True):
        """The HTML and JSON plan with this heat pump forecast."""
        my_predbat.heat_pump_plan_forecast = forecast
        my_predbat.heat_pump_plan_applied = applied
        return my_predbat.publish_html_plan(none, none, step, step, my_predbat.end_record, publish=publish)

    now = my_predbat.minutes_now
    # 0.01 kWh a minute from now on, 0.3 kWh a half hour
    forecast = {minute: max(0, minute - now) * 0.01 for minute in range(0, now + my_predbat.forecast_minutes + 60)}
    html_off, raw_off = plan({}, False)
    html_on, raw_on = plan(forecast, True)
    html_shadow, raw_shadow = plan(forecast, False)
    _, raw_unpublished = plan(forecast, True, publish=False)

    failed = _check(failed, html_on == html_off and html_shadow == html_off, "the HTML plan should be the same with and without the heat pump forecast")
    failed = _check(failed, "heat_pump_in_load" not in raw_off and not any("heat_pump_load" in row for row in raw_off["rows"]), "with no forecast the JSON should have no heat pump fields")
    failed = _check(failed, not any("heat_pump_load" in row for row in raw_unpublished["rows"]), "plans other than the live one should have no heat pump fields")
    failed = _check(failed, raw_on["heat_pump_in_load"] is True and raw_shadow["heat_pump_in_load"] is False, "the JSON should say whether the load includes the forecast")
    values = [row["heat_pump_load"] for row in raw_on["rows"]]
    failed = _check(failed, len(values) > 4 and all(abs(value - 0.3) < 0.011 for value in values[1:-1]), "each half hour should hold 0.3 kWh, got {}".format(values[:5]))
    failed = _check(failed, abs(raw_on["totals"]["heat_pump_load"] - sum(values)) < 0.2, "the total should be the slots' sum, got {} against {}".format(raw_on["totals"]["heat_pump_load"], sum(values)))
    return failed


def _test_fetch_wiring(my_predbat):
    """fetch.py: the meter is excluded only while the forecast is on, and the published forecast is read back rebased to now and added with the named loads."""
    failed = 0
    saved_args = dict(my_predbat.args)
    saved_items = dict(my_predbat.ha_interface.dummy_items)
    try:
        my_predbat.args.pop("load_exclude_energy", None)
        my_predbat.args["heat_pump_energy"] = METER
        my_predbat.args["heat_pump_forecast_enable"] = False
        failed = _check(failed, my_predbat.load_exclude_entities() == [], "with the forecast off the meter must stay in the load")
        failed = _check(failed, my_predbat.fetch_heat_pump_forecast() == {}, "with the forecast off nothing should be read")

        my_predbat.args["heat_pump_forecast_enable"] = True
        my_predbat.args.pop("heat_pump_forecast_shadow", None)
        failed = _check(failed, my_predbat.load_exclude_entities() == [], "read-only should be the default, leaving the meter in the load")
        my_predbat.args["heat_pump_forecast_shadow"] = True
        failed = _check(failed, my_predbat.load_exclude_entities() == [], "in read-only mode the meter must stay in the load")
        failed = _check(failed, my_predbat.fetch_heat_pump_forecast() == {}, "in read-only mode nothing should be added")
        failed = _check(failed, my_predbat.heat_pump_plan_forecast == {}, "with no forecast published there should be nothing for the plan's column")
        my_predbat.args["heat_pump_forecast_shadow"] = False
        failed = _check(failed, my_predbat.load_exclude_entities() == [METER], "with the forecast on the meter should be excluded, got {}".format(my_predbat.load_exclude_entities()))
        my_predbat.args["load_exclude_energy"] = {"hot_tub": "sensor.hot_tub_energy", "heat_pump": METER}
        failed = _check(failed, my_predbat.load_exclude_entities() == ["sensor.hot_tub_energy", METER], "a meter already in load_exclude_energy should be listed once, got {}".format(my_predbat.load_exclude_entities()))

        midnight = my_predbat.midnight_utc
        start = midnight + timedelta(minutes=my_predbat.minutes_now)
        results = {(start + timedelta(minutes=5 * index)).isoformat(): round(0.1 * index, 2) for index in range(0, 48 * 12 + 1)}
        my_predbat.ha_interface.dummy_items["sensor.predbat_heat_pump_forecast"] = {"state": 1.0, "results": results}
        forecast = my_predbat.fetch_heat_pump_forecast()
        failed = _check(failed, forecast.get(my_predbat.minutes_now) == 0.0 and forecast.get(0) == 0.0, "the forecast should be zero up to now")
        failed = _check(failed, my_predbat.heat_pump_plan_forecast == forecast and my_predbat.heat_pump_plan_applied, "the plan's column should show the forecast, as part of the load")
        my_predbat.args["heat_pump_forecast_shadow"] = True
        failed = _check(failed, my_predbat.fetch_heat_pump_forecast() == {}, "in read-only mode a published forecast should still not be added")
        failed = _check(failed, my_predbat.heat_pump_plan_forecast == forecast and not my_predbat.heat_pump_plan_applied, "in read-only mode the plan's column should still show the forecast, as not part of the load")
        my_predbat.args["heat_pump_forecast_enable"] = False
        my_predbat.fetch_heat_pump_forecast()
        failed = _check(failed, my_predbat.heat_pump_plan_forecast == {}, "turning the forecast off should clear the plan's column")
        my_predbat.args["heat_pump_forecast_enable"] = True
        my_predbat.args["heat_pump_forecast_shadow"] = False
        later = forecast.get(my_predbat.minutes_now + 60)
        failed = _check(failed, later is not None and abs(later - 1.2) < 0.05, "an hour later should hold about 1.2 kWh, got {}".format(later))

        # It goes on top with the named loads, as energy per plan interval from now on, added to any named load already there
        saved_interval = my_predbat.plan_interval_minutes
        my_predbat.plan_interval_minutes = 30
        try:
            named = {my_predbat.minutes_now + 30: 0.5}
            adjust = my_predbat.add_heat_pump_forecast(named, forecast)
        finally:
            my_predbat.plan_interval_minutes = saved_interval
        failed = _check(failed, all(minute >= my_predbat.minutes_now for minute in adjust), "nothing should be added before now")
        hour = sum(adjust.get(minute, 0.0) for minute in range(my_predbat.minutes_now, my_predbat.minutes_now + 60)) / 30.0
        failed = _check(failed, abs(hour - (1.2 + 0.5 / 30.0)) < 0.05, "an hour of the adjustment should hold 1.2 kWh plus the named load's minute, got {}".format(hour))
        failed = _check(failed, my_predbat.add_heat_pump_forecast(named, {}) == named, "no forecast should leave the named loads alone")

        # With no heat_pump_energy, load_exclude_energy's heat_pump entry is the meter, and it is excluded once
        my_predbat.args.pop("heat_pump_energy", None)
        failed = _check(failed, my_predbat.heat_pump_settings() == (True, [METER]), "the heat_pump entry should be the meter, got {}".format(my_predbat.heat_pump_settings()))
        failed = _check(failed, my_predbat.load_exclude_entities() == ["sensor.hot_tub_energy", METER], "the fallback meter should be excluded once, got {}".format(my_predbat.load_exclude_entities()))
        failed = _check(failed, my_predbat.fetch_heat_pump_forecast().get(my_predbat.minutes_now + 60) is not None, "the forecast should be read with the fallback meter")
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)
    return failed


def run_heat_pump_component_tests(my_predbat):
    """Run the heat-pump forecast component and wiring tests, returning a failure count."""
    failed = 0
    for name, test in (
        ("helpers", lambda: _test_helpers()),
        ("exclude_ids", lambda: _test_exclude_ids()),
        ("run_with_history", lambda: _test_run_with_history(my_predbat)),
        ("run_short_history_fallback", lambda: _test_run_short_history_fallback(my_predbat)),
        ("run_disabled", lambda: _test_run_disabled()),
        ("run_no_statistics", lambda: _test_run_no_statistics(my_predbat)),
        ("recent_days_from_statistics", lambda: _test_recent_days_from_statistics(my_predbat)),
        ("shadow_and_fallback_meter", lambda: _test_shadow_and_fallback_meter(my_predbat)),
        ("forecast_check", lambda: _test_forecast_check()),
        ("point_status", lambda: _test_point_status()),
        ("statistics_in_chunks", lambda: _test_statistics_in_chunks()),
        ("local_offset", lambda: _test_local_offset()),
        ("local_temperature_sensor", lambda: _test_local_temperature_sensor(my_predbat)),
        ("hourly_targets", lambda: _test_hourly_targets(my_predbat)),
        ("runs_at_new_day", lambda: _test_runs_at_new_day(my_predbat)),
        ("fetch_wiring", lambda: _test_fetch_wiring(my_predbat)),
        ("plan_column", lambda: _test_plan_column(my_predbat)),
    ):
        print("  Running heat_pump_component {}...".format(name))
        result = test()
        if result:
            print("  heat_pump_component {}: {} failed".format(name, result))
        failed += result
    return failed
