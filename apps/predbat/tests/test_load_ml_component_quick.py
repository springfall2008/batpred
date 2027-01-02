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
from datetime import datetime, timezone, timedelta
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
        ("fetch_future_channels", _test_fetch_future_channels, "_fetch_load_data temperature and rate future channels plus rate history merge"),
        ("fetch_startup_forecast_window", _test_fetch_startup_forecast_window, "first fetch after a restart reads the whole temperature and rate forecast and keeps the saved PV history"),
        ("shift_and_merge_channels", _test_shift_and_merge_channels, "_shift_channel, _merge_channel and _shift_fetch_data"),
        ("get_predictions_success", _test_get_predictions_success, "_get_predictions caches a predictor result"),
        ("run_startup_and_delay", _test_run_startup_and_delay, "run() startup fetch days from saved history and initial-training delay"),
        ("run_fine_tune_stale_refetch", _test_run_fine_tune_stale_refetch, "run() fine-tune log, stale re-fetch and finally cleanup"),
        ("fine_tune_single_pass", _test_fine_tune_single_pass, "_do_training makes one full-dataset pass for a fine-tune and the curriculum for the initial training"),
        ("database_round_trip", _test_database_round_trip, "save_database_history writes NaN-sentinel channels and load restores them"),
        ("database_iboost_mismatch", _test_database_iboost_mismatch, "load_database_history discards a database saved under different iBoost subtraction"),
        ("database_exclude_mismatch", _test_database_exclude_mismatch, "load_database_history discards the history and model when the loads taken out of it change"),
        ("run_retrains_after_discard", _test_run_retrains_after_discard, "run() starts an initial training after the history and model are discarded"),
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


def _test_fetch_startup_forecast_window():
    """Test that the short first fetch after loading the saved history keeps the forecasts and the PV history.

    Home Assistant answers from a moment after the component's clock, so the oldest record of an N day read is just
    under N days old and its age reads N - 1 whole days. The two day start-up fetch lost a day to the load and another
    to the PV, and with no days left the temperature and rates were read no further than now, so the first prediction
    carried the current values forward for the whole 48 hours. The real minute_data_load is used, as it does the rounding.
    """
    now_utc = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
    midnight_utc = datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
    horizon_minutes = 48 * 60
    pv_step = 0.05

    class MockBase:
        """Minimal PredBat stand-in with sensor history that starts just inside the days asked for."""

        minute_data_load = Fetch.minute_data_load

        def __init__(self, pv_days_short):
            """Set up the mock at 2026-01-10 12:00, with PV history this many days shorter than the load's (None for no PV history)."""
            self.pv_days_short = pv_days_short
            self.prefix = "predbat"
            self.config_root = None
            self.now_utc = now_utc
            self.midnight_utc = midnight_utc
            self.minutes_now = 720
            self.local_tz = timezone.utc
            self.args = {}
            self.log_messages = []
            self.prediction_started = False

        def log(self, msg):
            """Record a log message."""
            self.log_messages.append(msg)

        def record_status(self, message, had_errors=False, **kwargs):
            """No failures are expected."""
            raise AssertionError("Unexpected status: {}".format(message))

        def get_arg(self, key, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
            """Return canned config values for the keys the component reads."""
            return {
                "load_today": ["sensor.load_today"],
                "pv_today": ["sensor.pv_today"],
                "load_power": None,
                "car_charging_energy": None,
                "load_scaling": 1.0,
                "car_charging_energy_scale": 1.0,
            }.get(key, default)

        def car_rate_capped(self, car_n, rate):
            """Pass-through: no car_charging_max_rate cap in this test."""
            return rate

        def get_history_wrapper(self, entity_id, days=30, **kwargs):
            """A steadily rising counter, read a few seconds after now_utc as Home Assistant is."""
            if entity_id == "sensor.pv_today":
                if self.pv_days_short is None:
                    return []
                days = days - self.pv_days_short
            start = now_utc + timedelta(seconds=5) - timedelta(days=days)
            return [[{"state": str(round(step * pv_step, 4)), "last_updated": (start + timedelta(minutes=5 * step)).isoformat(), "attributes": {"unit_of_measurement": "kWh"}} for step in range(days * 24 * 12)]]

        def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
            """Hourly temperature and rate forecasts from yesterday to four days ahead, valued by their hour."""
            if attribute == "results":
                return {(midnight_utc + timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%S%z"): float(hour) for hour in range(-24, 4 * 24)}
            return default

        def fetch_pv_forecast(self):
            """No PV forecast."""
            return {}, {}, {}

        def minute_data_import_export(self, days, now_utc, entity, scale=1.0, increment=False, smoothing=False, required_unit=None, pad=True, required=True):
            """No recorded rates or other sensors."""
            return {}

    def first_fetch(pv_days_short, saved_days_ago=0, pv_sensor=True):
        """Run the first cycle after a restart and return the component."""
        mock_base = MockBase(pv_days_short)
        component = LoadMLComponent(mock_base, load_ml_enable=True, load_ml_max_days_history=28, load_ml_database_days=90)
        component.ml_pv_sensor = ["sensor.pv_today"] if pv_sensor else []

        async def fake_load_database_history():
            """Stand in for the saved file: a full history saved a moment ago."""
            saved = {minute: pv_step for minute in range(0, 28 * 24 * 60 + 1, 5)}
            component.database_history_loaded = True
            component.load_data = dict(saved)
            component.pv_data = dict(saved)
            component.load_data_age_days = 28
            component.last_data_fetch = mock_base.now_utc - timedelta(days=saved_days_ago)
            component.data_ready = True

        component.load_database_history = fake_load_database_history
        _run_async(component.run(0, True))

        errors = [message for message in mock_base.log_messages if "Error" in message]
        assert not errors, f"The first fetch must not fail, got {errors}"
        return component

    component = first_fetch(pv_days_short=0)

    for name, data in (("temperature", component.temperature_data), ("import rate", component.import_rates_data), ("export rate", component.export_rates_data)):
        missing = [minute for minute in range(5, horizon_minutes + 1, 5) if -minute not in (data or {})]
        assert not missing, f"The first fetch must read the {name} forecast over the whole horizon, {len(missing)} of {horizon_minutes // 5} steps are missing"
        ahead = data[-(24 * 60 + 30)]
        assert 36 <= ahead <= 37, f"The {name} 24.5 hours ahead should be tomorrow's midday value, got {ahead}"

    # The saved PV history must be left as recorded wherever no PV history was read, with nothing for the missing part nor a
    # day's energy piled into one step: as long as the load's, a day shorter, under a day long, and none at all
    for pv_days_short, saved_days_ago in ((0, 0), (1, 0), (2, 0), (None, 0), (0, 3), (1, 3), (None, 3)):
        component = first_fetch(pv_days_short, saved_days_ago)
        first_minute = 60 if pv_days_short == 0 or saved_days_ago == 0 else (saved_days_ago + 1) * 24 * 60
        wrong = {minute: energy for minute, energy in component.pv_data.items() if first_minute <= minute < 28 * 24 * 60 and abs(energy - pv_step) > 0.01}
        assert not wrong, f"PV {pv_days_short} days short, saved {saved_days_ago} days ago: {len(wrong)} steps of PV history changed, such as {sorted(wrong.items())[:3]}"
        biggest = max(energy for minute, energy in component.pv_data.items() if minute >= 0)
        assert biggest < pv_step * 3, f"PV {pv_days_short} days short, saved {saved_days_ago} days ago: a step holds {biggest} kWh"

    # With the PV sensor taken out of apps.yaml, the PV history saved before must not stay in use
    component = first_fetch(pv_days_short=0, pv_sensor=False)
    kept = [minute for minute, energy in (component.pv_data or {}).items() if minute >= 0 and energy]
    assert not kept, f"With no PV sensor the saved PV history must be cleared, {len(kept)} steps were kept"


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
