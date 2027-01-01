# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt: on

"""Fast, quick-suite tests for LoadMLComponent plumbing the slow test_load_ml monopolises.

The slow test trains real models. These pin the component's own data plumbing with
MockBase stubs and hand-crafted fixtures: car/iBoost subtraction, _fetch_load_data
subtraction and future-channel branches, channel shifting, _get_predictions success,
run() startup/fine-tune/stale-refetch branches, and database history save/load round
trips. No training, no network, all deterministic.
"""

import json
import os
import threading
from datetime import datetime, timezone, timedelta
from functools import partial
from unittest.mock import AsyncMock, MagicMock, Mock

import numpy as np

from const import PREDICT_STEP
from fetch import Fetch
from load_ml_component import LoadMLComponent, DATABASE_VERSION
import load_ml_component
from tests.test_load_ml_component import _make_base, _run_async, _cumulative_load, _write_database_npz, _fixture_dir


def test_load_ml_component_quick(my_predbat=None):
    """Run every fast LoadMLComponent sub-test and fail the suite if any of them fails."""
    sub_tests = [
        ("car_subtraction_interpolation", _test_car_subtraction_interpolation, "car_subtraction gap interpolation and median smoothing"),
        ("iboost_subtraction", _test_iboost_subtraction, "iboost_subtraction floors each step at zero"),
        ("fetch_guards", _test_fetch_guards, "_fetch_load_data no sensor, empty history and exception guards"),
        ("fetch_startup_and_power", _test_fetch_startup_and_power, "_fetch_load_data startup fetch cap and load_power fill"),
        ("fetch_subtractions", _test_fetch_subtractions, "_fetch_load_data iBoost, car and load_exclude_energy subtraction"),
        ("fetch_car_threshold", _test_fetch_car_threshold, "_fetch_load_data car-rate threshold subtraction when no car series"),
        ("restart_keeps_clean_rows", _test_restart_keeps_clean_rows, "the short fetch after a restart takes the car out of the load, leaving clean stored rows clean"),
        ("short_series_not_stored", _test_short_series_not_stored, "load older than a subtracted series is not stored and does not replace a stored row"),
        ("clock_moves_during_fetch", _test_clock_moves_during_fetch, "series subtracted from the load are keyed from the same time as it, even if the clock moves on during the fetch"),
        ("missing_series_not_stored", _test_missing_series_not_stored, "no load is stored while a subtracted sensor has no history, but recent rows are still predicted from"),
        ("gap_while_charging", _test_gap_while_charging, "a gap filled from load_power while the car charged unmetered is not stored"),
        ("coarse_counter_after_charging", _test_coarse_counter_after_charging, "a whole kWh load counter standing still after the car finished is not taken for unmetered charging"),
        ("fetch_future_channels", _test_fetch_future_channels, "_fetch_load_data temperature and rate future channels plus rate history merge"),
        ("shift_and_merge_channels", _test_shift_and_merge_channels, "_shift_channel, _merge_channel and _shift_fetch_data"),
        ("get_predictions_success", _test_get_predictions_success, "_get_predictions caches a predictor result"),
        ("run_startup_and_delay", _test_run_startup_and_delay, "run() startup fetch days from saved history and initial-training delay"),
        ("run_fine_tune_stale_refetch", _test_run_fine_tune_stale_refetch, "run() fine-tune log, stale re-fetch and finally cleanup"),
        ("fine_tune_single_pass", _test_fine_tune_single_pass, "_do_training makes one full-dataset pass for a fine-tune and the curriculum for the initial training"),
        ("database_round_trip", _test_database_round_trip, "save_database_history writes NaN-sentinel channels and load restores them"),
        ("database_iboost_mismatch", _test_database_iboost_mismatch, "load_database_history discards a database saved under different iBoost subtraction"),
        ("database_exclude_mismatch", _test_database_exclude_mismatch, "load_database_history discards the history and model when the loads taken out of it change"),
        ("run_retrains_after_discard", _test_run_retrains_after_discard, "run() starts an initial training after the history and model are discarded"),
        ("discard_then_short_series", _test_discard_then_short_series, "after the history is discarded, the fresh fetch stores only the load the newly excluded sensor covers"),
    ]

    failed_tests = []
    passed_count = 0
    for name, test_func, description in sub_tests:
        print("  Running {}: {}...".format(name, description), end=" ")
        try:
            test_func()
            print("PASS")
            passed_count += 1
        except Exception as e:
            import traceback

            print("FAIL: {}".format(e))
            traceback.print_exc()
            failed_tests.append((name, str(e)))

    print("LoadMLComponent quick tests: {}/{} passed".format(passed_count, len(sub_tests)))
    if failed_tests:
        print("Failed tests:")
        for name, error in failed_tests:
            print("  - {}: {}".format(name, error))
        assert False, "load_ml_component_quick: {} tests failed".format(len(failed_tests))


def _cumulative(rising_per_step, max_minute):
    """Return a backwards cumulative dict rising by rising_per_step every 5 minutes."""
    data = {}
    total = 0.0
    for minute in range(max_minute, -1, -PREDICT_STEP):
        total += rising_per_step
        data[minute] = total
    return data


def _test_car_subtraction_interpolation():
    """car_subtraction interpolates car gaps, smooths deltas and subtracts no more than the load."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    load = _cumulative(0.2, 120)
    car = {0: 2.0, 30: 1.4, 35: 1.3, 120: 0.0}  # backwards-cumulative; 30-minute gap between 0 and 30 to interpolate

    result = component.car_subtraction(load, car, step=PREDICT_STEP, interpolate_gaps=True, max_gap_minutes=60, smoothing_window=3)

    assert result
    # Built backwards from the oldest minute, so values shrink as minute increases.
    values = [result[minute] for minute in sorted(result)]
    assert values == sorted(values, reverse=True)
    assert result[0] < load[0]  # total load minus car energy is less than the load total
    assert component.car_subtraction(load, {}) is load
    assert component.car_subtraction({}, car) == {}


def _test_iboost_subtraction():
    """iboost_subtraction removes the diverter delta from each step, flooring at zero."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    load = _cumulative(0.1, 60)
    iboost = _cumulative(0.04, 60)

    result = component.iboost_subtraction(load, iboost, step=PREDICT_STEP)
    assert abs(result[0] - 0.06 * 13) < 1e-9  # 13 steps of (0.1 - 0.04), accumulated backwards to minute 0
    assert component.iboost_subtraction({}, iboost) == {}
    # A diverter delta larger than the load delta floors the step at zero, not negative.
    assert component.iboost_subtraction(_cumulative(0.01, 10), _cumulative(0.5, 10))[0] == 0.0


def _test_fetch_guards():
    """_fetch_load_data returns the failure tuple for no sensor, empty history and exceptions."""
    base = _make_base()
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component.ml_load_sensor == []
    assert _run_async(component._fetch_load_data()) == (None, 0, 0, None, None, None, None)

    base = _make_base(load_today=["sensor.load_today"])
    base.minute_data_load = MagicMock(return_value=({}, 0))
    component = LoadMLComponent(base, load_ml_enable=True)
    assert _run_async(component._fetch_load_data()) == (None, 0, 0, None, None, None, None)
    assert any("Failed to convert load history" in message for message in base.log_messages)

    base = _make_base(load_today=["sensor.load_today"])
    base.minute_data_load = MagicMock(side_effect=RuntimeError("boom"))
    component = LoadMLComponent(base, load_ml_enable=True)
    assert _run_async(component._fetch_load_data()) == (None, 0, 0, None, None, None, None)
    assert any("Failed to fetch load data" in message for message in base.log_messages)


def _test_fetch_startup_and_power():
    """_fetch_load_data caps the first fetch at startup_fetch_days and fills load from power."""
    base = _make_base(load_today=["sensor.load_today"], load_power=["sensor.load_power"])
    load_minutes = _cumulative_load(7)
    requested = []

    def fake_minute_data_load(now, entity, days, **kwargs):
        """Record the fetch and return load history, or empty power data for load_power."""
        requested.append((entity, days))
        return (load_minutes, 7) if entity == "load_today" else ({}, 7)

    base.minute_data_load = MagicMock(side_effect=fake_minute_data_load)
    # The power fill returns a series at 0.3 kWh per step (the history is 0.1), so the result shows whether it was used.
    base.fill_load_from_power = MagicMock(side_effect=lambda load, power, **kwargs: {minute: value * 3 for minute, value in load.items()})
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=7)
    component.startup_fetch_days = 3
    result = _run_async(component._fetch_load_data())

    assert requested[0] == ("load_today", 3)
    assert component.startup_fetch_days is None
    assert result[0] is not None
    assert base.fill_load_from_power.called
    assert abs(result[0][0] - 0.3) < 1e-3, result[0][0]


def _test_fetch_subtractions():
    """_fetch_load_data subtracts iBoost, car and load_exclude_energy series from the load."""
    base = _make_base(load_today=["sensor.load_today"], iboost_energy_today=["sensor.iboost"], car_charging_energy=["sensor.car"], load_exclude_energy={"extra": "sensor.extra_kwh"})
    load_minutes = _cumulative(0.2, 1000)
    imported = {}

    def fake_import_export(days, now, entity, **kwargs):
        """Return a rising series for each subtraction sensor, keyed by entity name."""
        if entity == "iboost_energy_today":
            imported["iboost"] = True
            return _cumulative(0.04, 1000)
        if entity == "car_charging_energy":
            imported["car"] = True
            return _cumulative(0.05, 1000)
        if isinstance(entity, list) and "sensor.extra_kwh" in entity:
            imported["exclude"] = True
            return _cumulative(0.02, 1000)
        return {}

    base.minute_data_load = MagicMock(return_value=(load_minutes, 7))
    base.minute_data_import_export = MagicMock(side_effect=fake_import_export)
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=7)
    result = _run_async(component._fetch_load_data())

    assert result[0] is not None and len(result[0]) > 0
    # Each step is 0.2 load - 0.04 iBoost - 0.02 excluded - 0.05 car; dropping any one subtraction changes it.
    assert all(abs(energy - 0.09) < 1e-3 for energy in result[0].values()), sorted(set(result[0].values()))
    assert imported == {"iboost": True, "car": True, "exclude": True}
    assert any("Applying iBoost energy subtraction" in message for message in base.log_messages)
    assert any("Removing load_exclude_energy" in message for message in base.log_messages)
    assert any("Car charging subtraction applied" in message for message in base.log_messages)


def _test_fetch_car_threshold():
    """Without a car series, _fetch_load_data caps car-sized load steps at the car rate."""
    base = _make_base(load_today=["sensor.load_today"])
    # 1.0 kWh per step clears the 6 kW car threshold, so the car delta is subtracted.
    base.minute_data_load = MagicMock(return_value=(_cumulative(1.0, 600), 1))
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=1)
    result = _run_async(component._fetch_load_data())

    assert result[0] is not None
    assert any("Car charging hold True" in message for message in base.log_messages)
    # Each 1.0 kWh step loses the capped car rate (7.5 kW = 0.625 kWh per 5 minutes).
    assert abs(result[0][0] - (1.0 - 7.5 * PREDICT_STEP / 60.0)) < 1e-6


HOUSE_STEP = 0.02  # kWh the house uses in 5 minutes (0.24 kW)
CAR_STEP = 0.3  # kWh the car takes in 5 minutes (3.6 kW, under the 6 kW car_charging_threshold)
DAY = 24 * 60


def _counter(step_energy, oldest, outage=None, reset=False):
    """
    A kWh counter as {minutes ago: reading}, rising by step_energy(minute) in each 5 minutes.

    It is neither read nor rising in the outage, (newest, oldest), after which it carries on, or starts again from zero with reset.
    """
    readings = {}
    total = 0.0
    for minute in range(oldest, -1, -PREDICT_STEP):
        if outage and outage[0] < minute < outage[1]:
            continue
        if outage and reset and minute == outage[0]:
            total = 0.0
        readings[minute] = round(total, 4)
        if not (outage and minute == outage[1]):
            total += step_energy(minute - PREDICT_STEP)
    return readings


def _recorder_component(sensors, **args):
    """
    Build a component whose histories are read by the real Fetch code from sensors, {entity id: (unit, {minutes ago: reading})}.

    As Home Assistant does, a read opens with the state at the start of its window, which is just inside the days asked for.
    """
    base = _make_base(load_today=["sensor.load_today"], **args)
    base.now_utc = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
    base.midnight_utc = base.now_utc.replace(hour=0)
    base.minutes_now = 12 * 60
    base.load_power_warn_lock = threading.Lock()
    base.load_power_warned = {}

    def history(entity_id, days=30, required=True, tracked=True):
        """Return one sensor's records, oldest first, or an empty history for a sensor that is not recorded."""
        unit, readings = sensors.get(entity_id, ("", {}))
        window = days * DAY - 1
        before = [minute for minute in readings if minute > window]
        kept = {minute: value for minute, value in readings.items() if minute <= window}
        if before:
            kept[window] = readings[min(before)]
        return [[{"state": str(kept[minute]), "last_updated": (base.now_utc - timedelta(minutes=minute)).isoformat(), "attributes": {"unit_of_measurement": unit}} for minute in sorted(kept, reverse=True)]]

    base.get_history_wrapper = history
    for name in ("minute_data_load", "minute_data_import_export", "fill_load_from_power", "load_counter_quantum", "new_load_power_runs"):
        setattr(base, name, partial(getattr(Fetch, name), base))
    return LoadMLComponent(base, load_ml_enable=True)


def _store_rows(component, days, energy=HOUSE_STEP):
    """Give a component the load rows a fetch half an hour ago stored."""
    component.load_data = {minute: energy for minute in range(0, days * DAY, PREDICT_STEP)}
    component.last_data_fetch = component.now_utc - timedelta(minutes=30)
    component.data_ready = True


def _coverage_warnings(component):
    """The warnings logged about a subtracted series falling short of the load."""
    return [message for message in component.base.log_messages if "is not stored for training" in message]


def _test_restart_keeps_clean_rows():
    """After a restart only two days are read; the car charging in them must come out of the load, not replace clean stored rows (GH#6263)."""

    def charging(minute):
        """The car charged from five hours ago until two hours ago."""
        return CAR_STEP if 120 <= minute < 300 else 0.0

    sensors = {
        "sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP + charging(minute), 9 * DAY)),
        "sensor.car": ("kWh", _counter(charging, 9 * DAY)),
    }
    component = _recorder_component(sensors, car_charging_energy=["sensor.car"])
    _store_rows(component, 30)
    component.startup_fetch_days = 2
    _run_async(component._do_fetch())

    assert len(component.load_data) == 30 * DAY / PREDICT_STEP + 6, "every row should be stored, got {}".format(len(component.load_data))
    assert max(component.load_data.values()) < 2 * HOUSE_STEP, "car charging was stored: {}".format(max(component.load_data.values()))
    assert abs(component.load_minutes_now - 144 * HOUSE_STEP) < CAR_STEP, component.load_minutes_now
    assert not _coverage_warnings(component) and not component.load_data_estimates


def _test_short_series_not_stored():
    """Load older than a car, iBoost or load_exclude_energy series still holds that energy, so is never stored."""

    def running(minute):
        """The car (or other load) ran for two hours a day ago and again five days ago."""
        return CAR_STEP if DAY <= minute < DAY + 120 or 5 * DAY <= minute < 5 * DAY + 120 else 0.0

    recorded = 3 * DAY + 600  # a sensor first recorded 3 days and 10 hours ago
    sensors = {
        "sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP + running(minute), 9 * DAY)),
        "sensor.other": ("kWh", _counter(running, recorded)),
    }
    for setting, value in (("car_charging_energy", ["sensor.other"]), ("iboost_energy_today", "sensor.other"), ("load_exclude_energy", {"heat_pump": "sensor.other"})):
        for days_stored in (0, 30):
            component = _recorder_component(sensors, **{setting: value})
            if days_stored:
                _store_rows(component, days_stored)
            _run_async(component._do_fetch())
            older = [component.load_data[minute] for minute in range(5 * DAY, 5 * DAY + 120, PREDICT_STEP) if minute in component.load_data]
            assert older == [HOUSE_STEP] * (24 if days_stored else 0), "{}: energy that could not be subtracted was stored: {}".format(setting, older)
            # The first reading of a run is spread back over the time the counter was still, so a step of it is not matched
            covered = sum(component.load_data[minute] for minute in range(DAY, DAY + 120, PREDICT_STEP))
            assert covered < 24 * HOUSE_STEP + 1.1 * CAR_STEP, "{}: the energy the series does cover should be subtracted: {}".format(setting, covered)
            # Covered to the minute rather than in whole days, and older rows only as they were stored before
            assert recorded - PREDICT_STEP in component.load_data, "{}: the load the series covers should be stored".format(setting)
            assert (recorded in component.load_data) == bool(days_stored), "{}: only rows already stored should reach further back".format(setting)
            warnings = _coverage_warnings(component)
            assert len(warnings) == 1 and setting in warnings[0], warnings

    # The warning is logged once until the series recovers
    _run_async(component._do_fetch())
    assert len(_coverage_warnings(component)) == 1
    sensors["sensor.other"] = ("kWh", _counter(running, 9 * DAY))
    _run_async(component._do_fetch())
    assert not component.coverage_warned

    # With the car hold off the car is left in the load, so how far back it was recorded does not matter
    sensors["sensor.other"] = ("kWh", _counter(running, recorded))
    component = _recorder_component(sensors, car_charging_energy=["sensor.other"], car_charging_hold=False)
    _run_async(component._do_fetch())
    assert abs(component.load_data[5 * DAY] - HOUSE_STEP - CAR_STEP) < 0.01 and not _coverage_warnings(component)


def _test_clock_moves_during_fetch():
    """The main loop moving the clock on after the load is read must not shift what is subtracted from it, or how far back that covers."""

    def running(minute):
        """The car (or other load) ran for two hours a day ago."""
        return CAR_STEP if DAY <= minute < DAY + 120 else 0.0

    recorded = 3 * DAY + 600  # a sensor first recorded 3 days and 10 hours ago
    sensors = {
        "sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP + running(minute), 9 * DAY)),
        "sensor.other": ("kWh", _counter(running, recorded)),
    }
    for setting, value in (("car_charging_energy", ["sensor.other"]), ("iboost_energy_today", "sensor.other"), ("load_exclude_energy", {"heat_pump": "sensor.other"})):
        fetched = {}
        for moved in (0, 10):
            component = _recorder_component(sensors, **{setting: value})
            base = component.base
            read_load = base.minute_data_load
            # The records keep the times they were made at, whatever the clock says when they are read
            histories = {entity_id: base.get_history_wrapper(entity_id) for entity_id in sensors}
            base.get_history_wrapper = lambda entity_id, days=30, histories=histories, **kwargs: histories.get(entity_id, [[]])

            def load_then_tick(*args, base=base, read_load=read_load, moved=moved, **kwargs):
                """Read the load, then move the clock on as the main loop does on its own thread."""
                result = read_load(*args, **kwargs)
                base.now_utc += timedelta(minutes=moved)
                return result

            base.minute_data_load = load_then_tick
            fetched[moved] = _run_async(component._fetch_load_data())[0]
            assert base.now_utc.minute == moved, "the clock should have moved during the fetch"
        assert max(fetched[0]) == recorded - PREDICT_STEP, "{}: only the load the series covers should be stored, got back to {}".format(setting, max(fetched[0]))
        assert max(fetched[10]) == max(fetched[0]), "{}: load from before the series starts was stored, back to {}".format(setting, max(fetched[10]))
        assert fetched[10] == fetched[0], "{}: the energy was subtracted from the wrong steps".format(setting)


def _test_missing_series_not_stored():
    """While a sensor to subtract has no history nothing is stored, but the forecast is not made as if there had been no load."""
    sensors = {
        "sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP + (CAR_STEP if minute < 60 else 0.0), 9 * DAY)),
        "sensor.car": ("kWh", _counter(lambda minute: CAR_STEP if minute < 60 else 0.0, 9 * DAY)),
    }
    for cars in (["sensor.gone"], ["sensor.car", "sensor.gone"]):
        component = _recorder_component(sensors, car_charging_energy=cars)
        _store_rows(component, 30)
        _run_async(component._do_fetch())
        assert min(component.load_data) == 30 and set(component.load_data.values()) == {HOUSE_STEP}, "the stored rows should only have moved on by half an hour"
        assert len(_coverage_warnings(component)) == 1

        component.model_valid = True
        component.predictor.predict = Mock(return_value={0: 1.0})
        component._get_predictions(component.now_utc, component.midnight_utc)
        rows = component.predictor.predict.call_args.args[0]
        assert min(rows) == 0 and all(rows[minute] > 0 for minute in range(0, DAY, PREDICT_STEP)), "the last day's load should have no holes to predict from"
        assert rows[30] == HOUSE_STEP, "a stored row should be used before an estimate"
        assert min(component.load_data) == 30, "an estimate must not be stored"

    # A new install has nothing stored, so waits for the sensor rather than training on the car
    component = _recorder_component(sensors, car_charging_energy=["sensor.gone"])
    _run_async(component._do_fetch())
    assert component.load_data == {} and component.load_data_age_days == 0

    # Under a day of load history nothing is stored whatever is subtracted, so there is nothing to warn of until there is a day
    for hours, warned in ((20, 0), (26, 1)):
        young = {"sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP, hours * 60))}
        for cars in (["sensor.gone"], None):
            component = _recorder_component(young, **({"car_charging_energy": cars} if cars else {}))
            _run_async(component._do_fetch())
            assert len(component.load_data) == (0 if hours < 24 or cars else DAY / PREDICT_STEP), "{} hours of history with {} stored {} rows".format(hours, cars, len(component.load_data))
            assert len(_coverage_warnings(component)) == (warned if cars else 0), "{} hours of history with {} warned {}".format(hours, cars, _coverage_warnings(component))

    # A setting that names no sensor has nothing to wait for, nor has a pattern that matched none
    for cars in ([None], ["re:(sensor.charger_[0-9]+_energy)"]):
        component = _recorder_component(sensors, car_charging_energy=cars)
        _run_async(component._do_fetch())
        assert min(component.load_data) == 0 and not _coverage_warnings(component)


def _test_gap_while_charging():
    """Home Assistant going down while the car charges leaves a gap that load_power fills with the car still in it (GH#6263)."""
    outage = (300, 420)
    gap = range(outage[0], outage[1], PREDICT_STEP)

    def charging(minute):
        """The car charged from nine hours ago until Home Assistant came back five hours ago."""
        return CAR_STEP if 300 <= minute < 540 else 0.0

    def stopped(minute):
        """The car charged from nine hours ago until just before the load sensor stopped."""
        return CAR_STEP if 420 <= minute < 540 else 0.0

    def run(car_energy, car_outage, power_outage, stored, reset=True, newest=0, house=lambda minute: HOUSE_STEP):
        """
        Fetch three days of history in which the load sensor stopped for the outage, into a component holding rows of the stored energy.

        With newest, the fetch is made that many minutes earlier in the day.
        """
        power = {minute: (house(minute) + car_energy(minute)) * 12000 for minute in range(0, 3 * DAY + 1, PREDICT_STEP) if not (power_outage and outage[0] < minute < outage[1])}
        sensors = {
            "sensor.load_today": ("kWh", _counter(lambda minute: house(minute) + car_energy(minute), 3 * DAY, outage=outage, reset=reset)),
            "sensor.car": ("kWh", _counter(car_energy, 3 * DAY, outage=car_outage, reset=reset)),
            "sensor.load_power": ("W", power),
        }
        sensors = {name: (unit, {minute - newest: value for minute, value in readings.items() if minute >= newest}) for name, (unit, readings) in sensors.items()}
        component = _recorder_component(sensors, car_charging_energy=["sensor.car"], load_power=["sensor.load_power"])
        _store_rows(component, 1, energy=stored)
        _run_async(component._do_fetch())
        filled = any("filling using power integration" in message for message in component.base.log_messages)
        assert filled == reset, "the gap should only be filled from load_power when the load sensor's reading fell: {}".format(component.base.log_messages)
        return component

    def left_out(component):
        """Whether the fetch logged leaving out load filled while the car charged unmetered."""
        return any("while the car was charging but its meter had stopped" in message for message in component.base.log_messages)

    # The counters carried on from the same reading: the next rise is spread over the gap, so there is nothing to fill (#6649)
    component = run(charging, outage, True, stored=HOUSE_STEP, reset=False)
    assert max(component.load_data.values()) < CAR_STEP / 2 and not left_out(component)

    # They started again from zero. What is in the gap was never metered, so it goes, including rows an earlier fetch stored
    component = run(charging, outage, True, stored=HOUSE_STEP + CAR_STEP)
    kept = [minute for minute in gap if minute in component.load_data]
    assert not kept, "rows filled with the car's charging were stored: {}".format({minute: component.load_data[minute] for minute in kept})
    assert max(component.load_data[minute] for minute in range(0, DAY, PREDICT_STEP) if minute in component.load_data) < CAR_STEP / 2
    assert len([minute for minute in range(0, DAY, PREDICT_STEP) if minute not in component.load_data]) <= len(gap) + 2, "only the gap and the step either side should go"
    assert component.load_minutes_now < 150 * HOUSE_STEP, "today's load should not count the charging: {}".format(component.load_minutes_now)
    assert left_out(component)

    # The sensors are still down, an hour into the gap: the newest rows are predicted from without the charging
    component = run(charging, outage, True, stored=HOUSE_STEP, newest=360)
    assert min(component.load_data) == 65, "the gap up to now should not be stored, got {}".format(min(component.load_data))
    assert all(component.load_data_estimates[minute] < 2 * HOUSE_STEP for minute in range(0, 65, PREDICT_STEP)), component.load_data_estimates

    # Only the load sensor stopped: the car's meter still takes the charging out of the filled load, so the rows are good
    component = run(charging, None, False, stored=HOUSE_STEP)
    assert all(component.load_data[minute] < CAR_STEP / 2 for minute in range(0, DAY, PREDICT_STEP)), "the gap should be stored without the car"
    assert not left_out(component)

    # The car had finished: load_power is the house alone, so the filled rows are good
    component = run(stopped, outage, False, stored=0.0)
    assert not left_out(component)
    # car_subtraction() looks two steps either way, so the first two steps of the gap still lose a little to the charging before it
    assert all(abs(component.load_data[minute] - HOUSE_STEP) < 0.01 for minute in gap[:-2]), [component.load_data.get(minute) for minute in gap]

    # So they are when the house alone uses over half the car's rate, something in it runs briefly at more than that rate as
    # the car stops, or something runs for longer later in the gap
    busy = 0.6 * CAR_STEP
    for house in (lambda minute: busy, lambda minute: 2 * CAR_STEP if minute == 415 else HOUSE_STEP, lambda minute: CAR_STEP if 315 <= minute < 375 else HOUSE_STEP):
        component = run(stopped, outage, False, stored=0.0, house=house)
        assert not left_out(component), "the house's own load was taken for the car"
        assert all(minute in component.load_data for minute in range(0, DAY, PREDICT_STEP)), "clean rows were left out or deleted"

    # The charging is still found on top of a house using that much, and only the charging is taken out of the estimates
    component = run(charging, outage, True, stored=busy, house=lambda minute: busy)
    assert not [minute for minute in gap if minute in component.load_data] and left_out(component)
    component = run(charging, outage, True, stored=busy, newest=360, house=lambda minute: busy)
    assert min(component.load_data) == 65, min(component.load_data)
    # car_subtraction() has already taken some of the charging out of the oldest few steps of the gap, so those are estimated low
    assert all(abs(component.load_data_estimates[minute] - busy) < 0.01 for minute in range(0, 50, PREDICT_STEP)), component.load_data_estimates

    # The car's meter kept going for the first hour of the gap: only the load from where it stopped is left out
    component = run(charging, (300, 360), False, stored=HOUSE_STEP)
    missing = [minute for minute in range(0, DAY, PREDICT_STEP) if minute not in component.load_data]
    assert left_out(component) and set(range(300, 360, PREDICT_STEP)) <= set(missing) <= set(range(295, 370, PREDICT_STEP)), missing


def _test_coarse_counter_after_charging():
    """A whole kWh load counter stands still up to now after the car finishes; a house using half the car's rate must not be taken for the car."""
    car, house, finished = 0.125, 0.07, 45  # 1.5 kW and 0.84 kW, and the car finished 45 minutes ago

    def charging(minute):
        """The car charged from nine hours ago until it finished."""
        return car if finished <= minute < 540 else 0.0

    energy = _counter(lambda minute: house + charging(minute), 3 * DAY)
    # Whole units, the last of them reached five minutes before the car finished
    whole = {minute: float(int(value - energy[finished + PREDICT_STEP] + 1000.0001)) for minute, value in energy.items()}
    assert whole[0] == whole[finished + PREDICT_STEP] > whole[finished + 2 * PREDICT_STEP]
    sensors = {
        "sensor.load_today": ("kWh", whole),
        "sensor.car": ("kWh", _counter(charging, 3 * DAY)),
        "sensor.load_power": ("W", {minute: (house + charging(minute)) * 12000 for minute in energy}),
    }
    component = _recorder_component(sensors, car_charging_energy=["sensor.car"], load_power=["sensor.load_power"])
    _store_rows(component, 1, energy=house)
    _run_async(component._do_fetch())
    assert any("filling using power integration" in message for message in component.base.log_messages), "the counter should be filled from load_power up to now"
    assert not component.load_unmetered, "the house's own load was taken for the car: {}".format(sorted(component.load_unmetered))
    assert all(minute in component.load_data for minute in range(0, DAY, PREDICT_STEP)), "clean rows were left out or deleted"
    assert not component.load_data_estimates


def _test_fetch_future_channels():
    """_fetch_load_data builds temperature and rate channels and merges rate history in."""
    base = _make_base(load_today=["sensor.load_today"])
    base.minute_data_load = MagicMock(return_value=(_cumulative_load(2), 2))
    base.entities["sensor.predbat_temperature"] = {"attributes": {"results": {"2026-01-01T00:00:00+00:00": 10.0}}}
    base.entities["predbat.rates"] = {"attributes": {"results": {"2026-01-01T00:00:00+00:00": 25.0}}}
    base.entities["predbat.rates_export"] = {"attributes": {"results": {"2026-01-01T00:00:00+00:00": 5.0}}}
    base.minute_data_import_export = MagicMock(return_value={minute: 99.0 for minute in range(0, 3000)})

    minute_data_calls = []
    original_minute_data = load_ml_component.minute_data

    def fake_minute_data(data_array, *args, **kwargs):
        """Record the call and return one synthetic point per input row."""
        minute_data_calls.append(data_array)
        return ({0: data_array[0]["state"]}, 1)

    load_ml_component.minute_data = fake_minute_data
    try:
        component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=2)
        result = _run_async(component._fetch_load_data())
    finally:
        load_ml_component.minute_data = original_minute_data

    assert len(minute_data_calls) == 3  # temperature, import rates, export rates
    assert result[4] == {0: 10.0}
    assert result[5][0] == 25.0 and result[6][0] == 5.0
    # Rate history fills minutes the future channel did not provide.
    assert result[5].get(100) == 99.0


def _test_shift_and_merge_channels():
    """_shift_channel drops future keys, _merge_channel prefers new values, _shift_fetch_data re-anchors all channels."""
    assert LoadMLComponent._shift_channel({}, 30, 1440) == {}
    assert LoadMLComponent._shift_channel({0: 1.0}, 0, 1440) == {0: 1.0}
    assert LoadMLComponent._shift_channel({0: 1.0, -5: 2.0, 30: 3.0}, 30, 1440) == {30: 1.0, 60: 3.0}
    assert LoadMLComponent._shift_channel({0: 1.0}, 30, 30) == {}  # beyond max_history_minutes

    assert LoadMLComponent._merge_channel(None, {0: 1.0}) == {0: 1.0}
    assert LoadMLComponent._merge_channel({0: 1.0, 5: 2.0}, {5: 9.0}) == {0: 1.0, 5: 9.0}

    base = _make_base(load_today=["sensor.load_today"])
    base.now_utc = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=1)
    component.last_data_fetch = component.now_utc - timedelta(minutes=30)
    component.load_data = {0: 1.0, -5: 2.0}
    component.pv_data = {0: 3.0}
    component.temperature_data = {0: 4.0}
    component.import_rates_data = {0: 5.0}
    component.export_rates_data = {0: 6.0}
    component._shift_fetch_data()
    assert component.load_data == {30: 1.0} and component.pv_data == {30: 3.0}
    assert component.last_data_fetch == component.now_utc
    assert component.load_data_age_days == 0


def _test_get_predictions_success():
    """_get_predictions caches and returns a non-empty predictor result."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    component.data_ready = True
    component.model_valid = True
    component.predictor.predict = Mock(return_value={5: 1.0, 10: 2.0})
    now = datetime.now(timezone.utc)

    assert component._get_predictions(now, now) == {5: 1.0, 10: 2.0}
    assert component.current_predictions == {5: 1.0, 10: 2.0}
    assert any("Generated 2 predictions" in message for message in base.log_messages)


def _make_run_component(base, **overrides):
    """Build a component whose fetch/training/prediction work is stubbed for run() tests."""
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    component._fetch_load_data = AsyncMock(return_value=({m: 0.1 for m in range(0, 3000, PREDICT_STEP)}, 7, 5.0, None, None, None, None))
    component._do_training = AsyncMock()
    component._get_predictions = Mock(return_value={})
    component._publish_entity = Mock()
    component.save_database_history = AsyncMock()
    for name, value in overrides.items():
        setattr(component, name, value)
    return component


def _test_run_startup_and_delay():
    """run() derives startup_fetch_days from a loaded database and delays initial training on the first tick."""
    base = _make_base(load_today=["sensor.load_today"])
    component = _make_run_component(base, load_ml_database_days=90, ml_max_days_history=7, initial_training_done=True, database_history_loaded=False)

    async def load_history():
        """Pretend the saved database already spans the full window."""
        component.database_history_loaded = True
        component.data_ready = True
        component.load_data_age_days = 7
        component.last_data_fetch = component.now_utc - timedelta(days=3)

    component.load_database_history = load_history
    assert _run_async(component.run(seconds=0, first=True)) is True
    assert component.startup_fetch_days == 5
    assert any("No training needed" in message for message in base.log_messages)

    # First tick before any training: defer with a success timestamp instead of failing.
    base = _make_base(load_today=["sensor.load_today"])
    component = _make_run_component(base, initial_training_done=False)
    assert _run_async(component.run(seconds=0, first=True)) is True
    assert any("Initial training is required, delaying" in message for message in base.log_messages)
    assert component._do_training.await_count == 0


def _test_run_fine_tune_stale_refetch():
    """run() fine-tunes on a stale model, re-fetches after training and always clears the calculating flag."""
    base = _make_base(load_today=["sensor.load_today"])
    component = _make_run_component(base, initial_training_done=True)
    component.last_train_time = component.now_utc - timedelta(seconds=component.ml_retrain_interval_seconds)
    component.last_data_fetch = datetime.now(timezone.utc) - timedelta(minutes=10)
    fetch_calls = []

    async def counting_fetch():
        """Count _do_fetch calls and mark the fetch as ready but ten minutes stale."""
        fetch_calls.append(component.now_utc)
        component.data_ready = True
        component.load_data_age_days = 7
        component.last_data_fetch = component.now_utc - timedelta(minutes=10)

    component._do_fetch = counting_fetch
    assert _run_async(component.run(seconds=30, first=False)) is True
    assert component._do_training.await_count == 1
    assert len(fetch_calls) == 2  # the scheduled fetch plus the stale re-fetch
    assert component.load_ml_calculating is False
    assert any("Starting fine-tune training" in message for message in base.log_messages)
    assert any("stale after training" in message for message in base.log_messages)
    assert component.save_database_history.await_count == 0  # load_ml_database_days=0


def _test_fine_tune_single_pass():
    """A fine-tune is one train() over the whole history; only the initial training walks the curriculum (GH#3896).

    The predictor is real apart from train() itself, so the passes counted are the ones train_curriculum() would make.
    """
    history = {minute: 0.1 for minute in range(0, 60 * 24 * 60 + 1, PREDICT_STEP)}  # 60 days
    for is_initial, expected_passes in ((False, 1), (True, 9)):  # initial: 8 windows of up to 57 days, then the full pass
        base = _make_base(load_today=["sensor.load_today"])
        component = LoadMLComponent(base, load_ml_enable=True)
        component.load_data = dict(history)
        component.load_data_age_days = 60
        component.pv_data = {0: 0.2, -5: 0.3}
        component.predictor.train = Mock(return_value=0.05)
        component.predictor.train_curriculum = Mock(wraps=component.predictor.train_curriculum)

        _run_async(component._do_training(is_initial))

        calls = component.predictor.train.call_args_list
        assert len(calls) == expected_passes, "is_initial={}: expected {} training passes, got {}".format(is_initial, expected_passes, len(calls))
        assert component.predictor.train_curriculum.call_count == int(is_initial)
        # The last pass, which for a fine-tune is the only one, sees all the data as of now
        assert calls[-1].args == (history, base.now_utc)
        assert calls[-1].kwargs["pv_minutes"] == component.pv_data
        assert calls[-1].kwargs["epochs"] == (component.ml_epochs_initial if is_initial else component.ml_epochs_update)
        if is_initial:
            assert max(calls[0].args[0]) == 22 * 24 * 60, "the smallest of the last 8 windows is the oldest 22 days"
        else:
            assert calls[-1].kwargs["is_initial"] is False
        assert component.last_train_time is not None
        assert component.model_status == "active"


def _test_database_round_trip():
    """save_database_history writes finite historical values as NaN-sentinel arrays; load restores them."""
    directory = _fixture_dir("database_round_trip")
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=1)
    component.load_data = {0: 0.1, 5: 0.2, -5: 9.9, 10: "bad", 15: None, 20: float("inf")}
    component.pv_data = {0: 1.5}
    component.temperature_data = None
    component.import_rates_data = {0: 25.0}
    component.export_rates_data = None
    _run_async(component.save_database_history())
    assert os.path.exists(component.database_filepath)

    with np.load(component.database_filepath, allow_pickle=False) as data:
        metadata = json.loads(str(data["metadata_json"]))
        assert metadata["version"] == DATABASE_VERSION
        assert metadata["iboost_subtracted"] is False
        assert np.isnan(data["load"][2])  # "bad" was dropped
        assert data["load"][0] == 0.1 and data["load"][1] == 0.2

    component.load_data = None
    component.data_ready = False
    _run_async(component.load_database_history())
    assert set(component.load_data) == {0, 5}  # float32 storage: compare keys, values approximately
    assert abs(component.load_data[0] - 0.1) < 1e-6 and abs(component.load_data[5] - 0.2) < 1e-6
    assert component.pv_data == {0: 1.5}
    assert component.temperature_data == {}
    assert component.data_ready is True


def _test_database_iboost_mismatch():
    """A database saved with iBoost subtraction is discarded when the current setup does not subtract."""
    directory = _fixture_dir("database_iboost_mismatch")
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=90)
    saved_utc = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    _write_database_npz(
        component.database_filepath,
        {"version": DATABASE_VERSION, "step_minutes": PREDICT_STEP, "saved_utc": saved_utc.isoformat(), "age_days": 2.0, "nan_sentinel": True, "iboost_subtracted": True},
        {"load": [0.1, 0.2], "pv": [1.0], "temp": [10.0], "import_rate": [25.0], "export_rate": [5.0]},
    )
    assert component.iboost_subtract_active() is False
    component.initial_training_done = True
    component.model_valid = True
    component.last_train_time = component.now_utc
    _run_async(component.load_database_history())
    assert component.load_data is None
    assert any("iBoost subtraction mismatch" in message for message in base.log_messages)
    # The model learnt from the discarded rows, so it goes with them
    assert component.model_valid is False and component.initial_training_done is False and component.last_train_time is None


def _reload_database(name, before, after, old_file=False):
    """Save a history under one set of settings and load it into a trained component under another; returns that component."""
    directory = _fixture_dir(name)
    component = LoadMLComponent(_make_base(config_root=directory, load_today=["sensor.load_today"], **before), load_ml_enable=True, load_ml_database_days=1)
    component.load_data = {minute: 0.25 for minute in range(0, 1440, 5)}
    component.load_data_age_days = 1.0
    _run_async(component.save_database_history())
    if old_file:
        with np.load(component.database_filepath, allow_pickle=False) as data:
            arrays = {key: data[key] for key in data.files}
        metadata = json.loads(str(arrays["metadata_json"]))
        for key in ("load_excluded", "load_car_subtracted", "load_iboost_subtracted"):
            metadata.pop(key, None)
        arrays["metadata_json"] = np.array(json.dumps(metadata))
        np.savez_compressed(component.database_filepath, **arrays)
    reloaded = LoadMLComponent(_make_base(config_root=directory, load_today=["sensor.load_today"], **after), load_ml_enable=True, load_ml_database_days=1)
    reloaded.initial_training_done = True
    reloaded.model_valid = True
    reloaded.last_train_time = reloaded.now_utc
    return reloaded


def _test_database_exclude_mismatch():
    """The saved history and model go when a load starts or stops being excluded: old rows would still hold, or lack, its energy."""
    pump, car = "sensor.heat_pump_energy", "sensor.car_energy"
    excluded = {"load_exclude_energy": {"heat_pump": pump}}
    iboost = {"iboost_energy_today": "sensor.immersion"}
    iboost_excluded = {"load_exclude_energy": {"hot_water": "sensor.immersion"}}
    cases = [
        ("nothing changed", excluded, excluded, False, True),
        ("a load is excluded", {}, excluded, False, False),
        ("a load is no longer excluded", excluded, {}, False, False),
        ("a second load is excluded", excluded, {"load_exclude_energy": {"heat_pump": pump, "hot_water": "sensor.immersion"}}, False, False),
        ("only the name changes", excluded, {"load_exclude_energy": {"ashp": pump}}, False, True),
        ("a load moves from car_charging_energy", {"car_charging_energy": [car, pump]}, {"car_charging_energy": [car], **excluded}, False, True),
        ("the car energy was not being subtracted", {"car_charging_energy": [car, pump], "car_charging_hold": False}, excluded, False, False),
        ("the iBoost sensor is no longer excluded as well", {**iboost, **iboost_excluded}, iboost, False, True),
        ("the iBoost sensor is excluded as well", {"iboost_energy_today": ["sensor.immersion"]}, {**iboost, **iboost_excluded}, False, True),
        ("a load is excluded while iBoost is subtracted", iboost, {**iboost, **excluded}, False, False),
        ("the iBoost energy is not being subtracted", {**iboost, "iboost_energy_subtract": False}, {**iboost, **iboost_excluded, "iboost_energy_subtract": False}, False, False),
        ("a file from before this was recorded", {}, excluded, True, True),
    ]
    for name, before, after, old_file, keep in cases:
        component = _reload_database("database_exclude_mismatch", before, after, old_file)
        _run_async(component.load_database_history())
        assert bool(component.load_data) == keep, "When {}: history kept should be {}".format(name, keep)
        assert component.model_valid == keep and component.initial_training_done == keep, "When {}: model kept should be {}".format(name, keep)
        warned = any("loads taken out of the history have changed" in message for message in component.base.log_messages)
        assert warned != keep, "When {}: the change should be logged only when the history goes".format(name)


def _test_run_retrains_after_discard():
    """After a discard the first run() only fetches, waiting for the initial training rather than predicting, and the next one trains from scratch."""
    component = _reload_database("run_retrains_after_discard", {}, {"load_exclude_energy": {"heat_pump": "sensor.heat_pump_energy"}})
    component.last_train_time = component.now_utc

    async def fetched():
        """Stand in for a fetch that found enough history."""
        component.load_data = {minute: 0.1 for minute in range(0, 3 * 1440, 5)}
        component.load_data_age_days = 3.0
        component.data_ready = True

    component._do_fetch = AsyncMock(side_effect=fetched)
    component._do_training = AsyncMock()
    component._get_predictions = MagicMock(return_value={})
    _run_async(component.run(0, True))
    component._do_training.assert_not_called()
    component._get_predictions.assert_not_called()
    _run_async(component.run(60, False))
    component._do_training.assert_called_once()
    assert component._do_training.call_args.args[0] is True, "the training after a discard should be an initial one, got {}".format(component._do_training.call_args)


def _test_discard_then_short_series():
    """Excluding a load starts the history again, and the fetch that refills it still leaves out load the new sensor does not cover (GH#6263)."""

    def running(minute):
        """The heat pump ran for two hours a day ago and again five days ago."""
        return CAR_STEP if DAY <= minute < DAY + 120 or 5 * DAY <= minute < 5 * DAY + 120 else 0.0

    recorded = 3 * DAY + 600  # the heat pump's sensor was first recorded 3 days and 10 hours ago
    sensors = {
        "sensor.load_today": ("kWh", _counter(lambda minute: HOUSE_STEP + running(minute), 9 * DAY)),
        "sensor.heat_pump": ("kWh", _counter(running, recorded)),
    }
    directory = _fixture_dir("discard_then_short_series")
    before = _recorder_component(sensors, config_root=directory)
    _store_rows(before, 30, energy=HOUSE_STEP + CAR_STEP)
    before.load_data_age_days = 29
    _run_async(before.save_database_history())

    excluded = {"config_root": directory, "load_exclude_energy": {"heat_pump": "sensor.heat_pump"}}
    component = _recorder_component(sensors, **excluded)
    component.initial_training_done = True
    component.model_valid = True
    component.last_train_time = component.now_utc
    _run_async(component.run(0, True))
    assert component.initial_training_done is False and component.model_valid is False, "the model should go with the discarded history"
    assert max(component.load_data) == recorded - PREDICT_STEP, "only the load the sensor covers should be stored, got back to {}".format(max(component.load_data))
    # The first reading of a run is spread back over the time the counter was still, so a step of it is not matched
    stored = sum(component.load_data.values())
    assert stored < len(component.load_data) * HOUSE_STEP + 1.1 * CAR_STEP, "the heat pump's energy was stored: {}".format(stored)
    assert len(_coverage_warnings(component)) == 1

    # Once saved, that history matches the settings, so the next start keeps it
    _run_async(component.save_database_history())
    restarted = _recorder_component(sensors, **excluded)
    _run_async(restarted.load_database_history())
    assert restarted.load_data and set(restarted.load_data) == set(component.load_data), "the refilled history should be kept on the next start"
