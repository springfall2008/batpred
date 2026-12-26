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
from datetime import date, datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock
from zoneinfo import ZoneInfo

import numpy as np

from const import PREDICT_STEP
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
        ("shift_and_merge_channels", _test_shift_and_merge_channels, "_shift_channel, _merge_channel and _shift_fetch_data"),
        ("get_predictions_success", _test_get_predictions_success, "_get_predictions caches a predictor result"),
        ("run_startup_and_delay", _test_run_startup_and_delay, "run() startup fetch days from saved history and initial-training delay"),
        ("run_fine_tune_stale_refetch", _test_run_fine_tune_stale_refetch, "run() fine-tune log, stale re-fetch and finally cleanup"),
        ("fine_tune_single_pass", _test_fine_tune_single_pass, "_do_training makes one full-dataset pass for a fine-tune and the curriculum for the initial training"),
        ("database_round_trip", _test_database_round_trip, "save_database_history writes NaN-sentinel channels and load restores them"),
        ("database_iboost_mismatch", _test_database_iboost_mismatch, "load_database_history discards a database saved under different iBoost subtraction"),
        ("database_exclude_mismatch", _test_database_exclude_mismatch, "load_database_history discards the history and model when the loads taken out of it change"),
        ("run_retrains_after_discard", _test_run_retrains_after_discard, "run() starts an initial training after the history and model are discarded"),
        ("reset_select", _test_reset_select, "the reset select is published, queues a valid option and returns to Off"),
        ("reset_retrain", _test_reset_retrain, "Retrain from scratch discards the model and keeps the history"),
        ("reset_list_unusual", _test_reset_list_unusual, "List unusual days reports and notifies but changes nothing"),
        ("reset_remove_unusual", _test_reset_remove_unusual, "Remove unusual days drops only the faulty stored days, for good"),
        ("reset_remove_old", _test_reset_remove_old, "Remove days older than HA's history trims every channel"),
        ("reset_short_read", _test_reset_short_read, "Remove days older than HA's history does nothing when its fetch came back short"),
        ("reset_fetches_once", _test_reset_fetches_once, "an option that has read the history isn't followed by a second read"),
        ("reset_all", _test_reset_all, "Reset history and model leaves only what is fetched again"),
        ("reset_nothing_to_do", _test_reset_nothing_to_do, "the reset options leave the model alone when nothing is removed or the history can't be read"),
        ("unusual_days_few_days", _test_unusual_days_few_days, "no day is unusual until there are enough days to say what is typical"),
        ("unusual_days_slow_charger", _test_unusual_days_slow_charger, "two hours of 3.6 kW car charging on a quiet night is unusual, 2.3 kW and a busy day are not"),
        ("unusual_days_clock_change", _test_unusual_days_clock_change, "a high hour isn't averaged with its repeat when the clocks go back"),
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


RESET_SELECT = "select.predbat_load_ml_reset"
RESET_NOW = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
CAR_DAY = date(2026, 10, 30)  # A 7 kW car charge from 01:00 to 05:00, older than Home Assistant's history
SCALED_DAY = date(2026, 11, 2)  # Every reading four times too high, also older
BUSY_DAY = date(2026, 10, 28)  # A normal high-usage day: big meals and the washing
RECENT_CAR_DAY = date(2026, 11, 17)  # Another car charge, still inside Home Assistant's history
FAULTY_DAYS = (CAR_DAY, SCALED_DAY, RECENT_CAR_DAY)
HA_MINUTES = 10 * 24 * 60


def _local_start(minute):
    """The local time at which the load_data step for this many minutes ago started."""
    return (RESET_NOW - timedelta(minutes=minute + PREDICT_STEP)).astimezone(ZoneInfo("Europe/London"))


def _stored_load(days=30, faulty=FAULTY_DAYS):
    """Build stored load of about 14 kWh a day up to RESET_NOW, across the clocks going back on 25 October, with the faulty days given."""
    load = {}
    for minute in range(0, days * 24 * 60, PREDICT_STEP):
        start = _local_start(minute)
        hour, day = start.hour, start.date()
        energy = 0.3 if hour < 8 else (1.5 if 17 <= hour < 21 else 0.5)
        energy *= 0.8 + 0.1 * (day.toordinal() % 5)
        if day == BUSY_DAY and hour in (12, 13, 18):
            energy += 2.5
        if day in faulty:
            energy = energy * 4 if day == SCALED_DAY else energy + (7.0 if 1 <= hour < 5 else 0.0)
        load[minute] = energy / 12
    return load


def _make_reset_component(name, load=None, recent=None):
    """Build a trained component holding 30 days of history, of which Home Assistant can still give the last 10, with its files on disk."""
    base = _make_base(config_root=_fixture_dir(name), load_today=["sensor.load_today"])
    base.local_tz = ZoneInfo("Europe/London")
    base.now_utc = RESET_NOW.astimezone(base.local_tz)
    base.notifications = []
    base.call_notify = base.notifications.append
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=90)
    component.load_data = _stored_load() if load is None else load
    component.pv_data = {minute: 0.1 for minute in component.load_data}
    component.pv_data[-5] = 0.2  # a forecast
    component.temperature_data = {minute: 8.0 for minute in component.load_data}
    component.import_rates_data = {minute: 25.0 for minute in component.load_data}
    component._recompute_age_days()
    component.data_ready = True
    component.database_history_loaded = True
    component.last_data_fetch = base.now_utc
    component.initial_training_done = True
    component.model_valid = True
    component.last_train_time = base.now_utc
    component.current_predictions = {0: 1.0}
    component.normal_history_minutes = HA_MINUTES
    if recent is None:
        recent = {minute: energy for minute, energy in component.load_data.items() if minute < HA_MINUTES}
    component._fetch_load_data = AsyncMock(side_effect=lambda: (dict(recent), 10, 5.0, None, None, None, None))
    component._do_training = AsyncMock()
    component._get_predictions = Mock(return_value={})
    component._publish_entity = Mock()
    _run_async(component.save_database_history())
    with open(component.model_filepath, "wb") as handle:
        handle.write(b"model")
    return component


def _choose(component, option):
    """Choose an option on the reset select and let the next run() act on it."""
    _run_async(component.select_event(RESET_SELECT, option))
    assert component.base.entities[RESET_SELECT]["state"] == option
    assert _run_async(component.run(seconds=60, first=False)) is True
    assert component.base.entities[RESET_SELECT]["state"] == "Off"
    assert not any("failed" in message for message in component.base.log_messages), component.base.log_messages


def _saved_load(component):
    """The minutes of load in the history file, as a restart would read them."""
    with np.load(component.database_filepath, allow_pickle=False) as data:
        return {int(index) * PREDICT_STEP for index in np.nonzero(~np.isnan(data["load"]))[0]}


def _stored_days(minutes):
    """The local days with any of these load_data keys."""
    return {_local_start(minute).date() for minute in minutes}


def _assert_retrained(component):
    """The model, its file and its forecast are gone and an initial training was started."""
    assert component.initial_training_done is False and component.model_valid is False and component.last_train_time is None
    assert component.current_predictions == {}
    assert not os.path.exists(component.model_filepath)
    component._do_training.assert_awaited_once_with(True)


def _assert_model_kept(component):
    """The model and its file are untouched and no training was started."""
    assert component.initial_training_done is True
    assert component.last_train_time == component.now_utc
    assert component.current_predictions == {0: 1.0}
    assert os.path.exists(component.model_filepath)
    assert component._do_training.await_count == 0


def _test_reset_select():
    """The select is published with its options, takes only its own valid options, and is put back to Off."""
    component = _make_reset_component("reset_select")
    entities = component.base.entities
    before = dict(component.load_data)
    _run_async(component.run(seconds=0, first=True))
    assert entities[RESET_SELECT]["state"] == "Off"
    assert entities[RESET_SELECT]["attributes"]["options"] == ["Off", "Retrain from scratch", "List unusual days", "Remove unusual days", "Remove days older than HA's history", "Reset history and model"]

    # Published again later, as Home Assistant forgets it when it restarts
    del entities[RESET_SELECT]
    _run_async(component.run(seconds=60, first=False))
    assert RESET_SELECT not in entities
    _run_async(component.run(seconds=1800, first=False))
    assert entities[RESET_SELECT]["state"] == "Off"

    # Only an option of this select is taken
    _run_async(component.select_event("select.predbat_load_ml_other", "Reset history and model"))
    _run_async(component.select_event(RESET_SELECT, "Reset everything"))
    _run_async(component.select_event(RESET_SELECT, None))
    assert not component.reset_requests and entities[RESET_SELECT]["state"] == "Off"
    assert any("Reset everything is not an option" in message for message in component.base.log_messages)

    # Choosing one changes nothing until run() acts on it, which it doesn't on a first run, and Off withdraws it
    _run_async(component.select_event(RESET_SELECT, "Reset history and model"))
    _run_async(component.run(seconds=0, first=True))
    assert entities[RESET_SELECT]["state"] == "Reset history and model"
    _run_async(component.select_event(RESET_SELECT, "Off"))
    _run_async(component.run(seconds=60, first=False))
    assert entities[RESET_SELECT]["state"] == "Off"
    assert component.load_data == before
    _assert_model_kept(component)

    # A failure is logged, and still puts the select back to Off
    component._do_reset = AsyncMock(side_effect=ValueError("broken"))
    _run_async(component.select_event(RESET_SELECT, "List unusual days"))
    _run_async(component.run(seconds=60, first=False))
    assert entities[RESET_SELECT]["state"] == "Off" and not component.reset_requests
    assert any("'List unusual days' failed" in message and "broken" in message for message in component.base.log_messages)


def _test_reset_retrain():
    """Retrain from scratch discards the model and trains again on the same history."""
    component = _make_reset_component("reset_retrain")
    before = dict(component.load_data)
    _choose(component, "Retrain from scratch")
    _assert_retrained(component)
    assert component.load_data == before
    assert _saved_load(component) == set(before)


def _test_reset_list_unusual():
    """List unusual days names the days that would be removed and why, and leaves the history, its file and the model alone."""
    component = _make_reset_component("reset_list_unusual")
    before = dict(component.load_data)
    component.save_database_history = AsyncMock()
    _choose(component, "List unusual days")
    assert component.load_data == before
    assert component.save_database_history.await_count == 0
    _assert_model_kept(component)

    listed = [message for message in component.base.log_messages if "Unusual day " in message]
    assert len(listed) == 2, listed
    assert "Mon 2026-11-02" in listed[0] and "because of 17:00, 18:00, 19:00, 20:00, the day's total" in listed[0], listed
    assert "Fri 2026-10-30" in listed[1] and "45.28 kWh (typical 15.84), 7.36 kWh in the hour from 0" in listed[1], listed
    assert "because of 01:00, 02:00, 03:00, 04:00, the day's total" in listed[1], listed
    kept = [message for message in component.base.log_messages if "still inside Home Assistant's history" in message]
    assert len(kept) == 1 and kept[0].endswith(": 2026-11-17"), kept

    assert len(component.base.notifications) == 1
    notification = component.base.notifications[0]
    assert notification.startswith("Predbat: Load ML: 2 unusual days in the stored load history older than Home Assistant's own (10.0 days)\n")
    assert any("2 unusual days in the stored load history older than Home Assistant's own (10.0 days)" in message for message in component.base.log_messages)
    assert "2026-11-02" in notification and "2026-10-30" in notification and "2026-10-28" not in notification

    # A long list is cut short in the notification only
    component = _make_reset_component("reset_list_unusual", load=_stored_load(40, faulty=[CAR_DAY - timedelta(days=days) for days in range(12)]))
    _choose(component, "List unusual days")
    assert len([message for message in component.base.log_messages if "Unusual day " in message]) == 12
    assert component.base.notifications[0].count("\n") == 11 and component.base.notifications[0].endswith("and 2 more, see the log")


def _test_reset_remove_unusual():
    """Remove unusual days drops the car-like and mis-scaled days but not a busy one, and the next saves don't write them back."""
    component = _make_reset_component("reset_remove_unusual")
    before = dict(component.load_data)
    assert {CAR_DAY, SCALED_DAY} <= _stored_days(_saved_load(component))
    _choose(component, "Remove unusual days")
    _assert_retrained(component)
    assert len(component.base.notifications) == 1
    assert component.base.notifications[0].startswith("Predbat: Load ML: 2 unusual days removed from the stored load history older than Home Assistant's own (10.0 days)\n")

    kept = {minute: energy for minute, energy in before.items() if _local_start(minute).date() not in (CAR_DAY, SCALED_DAY)}
    assert component.load_data == kept
    assert {BUSY_DAY, RECENT_CAR_DAY} <= _stored_days(kept)
    assert _saved_load(component) == set(kept)
    # Training leaves the gaps out, rather than learning days without any load
    targets = component.predictor._create_dataset(component.load_data, component.now_utc)[1]
    assert len(targets) > 0 and targets.min() > 0

    # Nor do they come back with a later fetch and save, or a restart
    component.last_train_time = component.now_utc
    component.initial_training_done = True
    _run_async(component.run(seconds=1800, first=False))
    assert _saved_load(component) == set(kept)
    restarted = LoadMLComponent(component.base, load_ml_enable=True, load_ml_database_days=90)
    _run_async(restarted.load_database_history())
    assert set(restarted.load_data) == set(kept)

    # They were saved as soon as they were removed, not only once training had finished
    component = _make_reset_component("reset_remove_unusual")
    component._do_training = AsyncMock(side_effect=ValueError("stopped"))
    _run_async(component.select_event(RESET_SELECT, "Remove unusual days"))
    _run_async(component.run(seconds=60, first=False))
    assert _saved_load(component) == set(kept)


def _test_reset_remove_old():
    """Remove days older than HA's history keeps only what the last fetch read, after a full fetch, in every channel."""
    component = _make_reset_component("reset_remove_old")
    component.startup_fetch_days = 2
    _choose(component, "Remove days older than HA's history")
    _assert_retrained(component)
    recent = set(range(0, HA_MINUTES, PREDICT_STEP))
    assert component.startup_fetch_days is None
    assert set(component.load_data) == recent
    assert set(component.pv_data) == recent | {-5}
    assert set(component.temperature_data) == recent and set(component.import_rates_data) == recent
    assert component.export_rates_data is None
    assert component.load_data_age_days == 9
    assert _saved_load(component) == recent
    removed = "Removed the days older than Home Assistant's history (10.0 days), leaving 9 of 29 days"
    assert any(removed in message for message in component.base.log_messages), component.base.log_messages
    assert component.base.notifications == ["Predbat: Load ML: " + removed]


def _test_reset_short_read():
    """Remove days older than HA's history leaves everything alone when its fetch was over a day short of the last normal one, however often it is chosen."""

    def short_component(normal_days):
        """A component whose last normal full fetch read this many days, where a fetch now reads 10."""
        component = _make_reset_component("reset_short_read")
        component.normal_history_minutes = int(normal_days * 24 * 60)
        return component

    before = _stored_load()
    component = short_component(11.5)
    for _ in range(2):
        _choose(component, "Remove days older than HA's history")
        assert component.load_data == before and _saved_load(component) == set(before)
        _assert_model_kept(component)
        refused = "Nothing was removed, as only 10.0 days of Home Assistant's history could be read, but the last normal read had 11.5 days. Try again later"
        assert component.base.log_messages.count("Warn: ML Component: " + refused) == len(component.base.notifications)
        assert component.base.notifications[-1] == "Predbat: Load ML: " + refused
    assert len(component.base.notifications) == 2

    # The other two options go ahead, as a day they misjudge is only read again
    _choose(component, "Remove unusual days")
    assert not {CAR_DAY, SCALED_DAY} & _stored_days(component.load_data)

    # The recorder's daily purge is not a short read
    component = short_component(10.9)
    _choose(component, "Remove days older than HA's history")
    assert set(component.load_data) == set(range(0, HA_MINUTES, PREDICT_STEP))

    # With no normal full fetch yet there is nothing to compare with: a short one at startup doesn't count, the next one does
    component = short_component(0)
    component.startup_fetch_days = 2
    _run_async(component._do_fetch())
    component.startup_fetch_days = None
    _choose(component, "Remove days older than HA's history")
    assert component.load_data == before and component.normal_history_minutes == 0
    assert "no normal full read" in component.base.notifications[-1]
    _run_async(component.run(seconds=1800, first=False))
    assert component.normal_history_minutes == HA_MINUTES
    _choose(component, "Remove days older than HA's history")
    assert set(component.load_data) == set(range(0, HA_MINUTES, PREDICT_STEP))


def _test_reset_fetches_once():
    """An option that reads the history isn't followed by a second read in the same run, but the others still get theirs."""
    for option in ("List unusual days", "Remove unusual days", "Remove days older than HA's history", "Retrain from scratch", "Reset history and model"):
        component = _make_reset_component("reset_fetches_once")
        _choose(component, option)
        assert component._fetch_load_data.await_count == 1, option

    # On a periodic run too, which still publishes
    component = _make_reset_component("reset_fetches_once")
    _run_async(component.select_event(RESET_SELECT, "List unusual days"))
    _run_async(component.run(seconds=1800, first=False))
    assert component._fetch_load_data.await_count == 1 and component._publish_entity.call_count == 1

    # A reset clears what an earlier option read, so it is read again
    component = _make_reset_component("reset_fetches_once")
    _run_async(component.select_event(RESET_SELECT, "List unusual days"))
    _choose(component, "Reset history and model")
    assert component._fetch_load_data.await_count == 2
    assert set(component.load_data) == set(range(0, HA_MINUTES, PREDICT_STEP))


def _test_reset_all():
    """Reset history and model removes both files and starts again from what Home Assistant still has."""
    component = _make_reset_component("reset_all")
    _choose(component, "Reset history and model")
    _assert_retrained(component)
    recent = set(range(0, HA_MINUTES, PREDICT_STEP))
    assert set(component.load_data) == recent and component.pv_data is None and component.temperature_data is None
    assert _saved_load(component) == recent

    # With Home Assistant unavailable the old history is gone from memory and from disk just the same
    component = _make_reset_component("reset_all")
    component._fetch_load_data = AsyncMock(return_value=(None, 0, 0, None, None, None, None))
    _run_async(component.select_event(RESET_SELECT, "Reset history and model"))
    _run_async(component.run(seconds=60, first=False))
    assert component.load_data is None and component.data_ready is False and component.load_data_age_days == 0
    assert not os.path.exists(component.database_filepath) and not os.path.exists(component.model_filepath)


def _test_reset_nothing_to_do():
    """A good model isn't thrown away when no days are removed, and no days are when Home Assistant's history can't be read."""
    clean = _stored_load(faulty=())
    component = _make_reset_component("reset_nothing_to_do", load=dict(clean))
    _choose(component, "Remove unusual days")
    assert component.load_data == clean
    assert any("No unusual days in the stored load history" in message for message in component.base.log_messages)
    _assert_model_kept(component)

    component = _make_reset_component("reset_nothing_to_do", load=dict(clean), recent=clean)
    _choose(component, "Remove days older than HA's history")
    assert component.load_data == clean
    assert any("No stored days are older" in message for message in component.base.log_messages)
    _assert_model_kept(component)

    for option in ("List unusual days", "Remove unusual days", "Remove days older than HA's history"):
        component = _make_reset_component("reset_nothing_to_do")
        component.fetched_history_minutes = HA_MINUTES  # from an earlier fetch
        component._fetch_load_data = AsyncMock(return_value=(None, 0, 0, None, None, None, None))
        before = dict(component.load_data)
        _run_async(component.select_event(RESET_SELECT, option))
        _run_async(component.run(seconds=60, first=False))
        assert component.load_data == before
        assert any("'{}' did nothing".format(option) in message for message in component.base.log_messages)
        _assert_model_kept(component)


def _test_unusual_days_few_days():
    """With under a week of history nothing is typical yet, so no day is unusual."""
    component = _make_reset_component("unusual_days_few_days", load=_stored_load(6, faulty=(RECENT_CAR_DAY,)))
    assert component._find_unusual_days() == []
    assert any("Fewer than 7 full days" in message for message in component.base.log_messages)
    component = _make_reset_component("unusual_days_few_days", load=_stored_load(9, faulty=(RECENT_CAR_DAY,)))
    assert [day["date"] for day in component._find_unusual_days()] == [RECENT_CAR_DAY]


def _test_unusual_days_slow_charger():
    """Two hours of 3.6 kW car charging on a quiet night is found by its hours alone, but 2.3 kW charging and a busy day are not."""
    charge_day = date(2026, 10, 29)
    for rate, expected in ((3.6, [(charge_day, "02:00, 03:00")]), (2.3, [])):
        load = _stored_load(faulty=())
        for minute in load:
            start = _local_start(minute)
            if start.date() == charge_day and start.hour in (2, 3):
                load[minute] += rate / 12
        found = _make_reset_component("unusual_days_slow_charger", load=load)._find_unusual_days()
        assert [(day["date"], day["reason"]) for day in found] == expected, rate


def _test_unusual_days_clock_change():
    """An hour of 3.8 kW car charging in either of the two 01:00 hours when the clocks go back is found, and a normal such day is not."""
    clock_day = date(2026, 10, 25)
    for utc_hour in (0, 1, None):
        load = _stored_load(faulty=())
        for minute in load:
            start = _local_start(minute).astimezone(timezone.utc)
            if start.date() == clock_day and start.hour == utc_hour:
                load[minute] += 3.8 / 12
        found = _make_reset_component("unusual_days_clock_change", load=load)._find_unusual_days()
        assert [(day["date"], day["reason"]) for day in found] == ([] if utc_hour is None else [(clock_day, "01:00")]), utc_hour
