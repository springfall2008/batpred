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

"""Component-level tests for LoadMLComponent (apps/predbat/load_ml_component.py).

The load_predictor.py MLP itself is covered by test_load_ml.py; these tests pin the
ComponentBase wrapper's own behaviour: initialisation guards, the data-fetch variants,
the run() gates, training outcome reporting, the history database guards and the
published entity. Everything runs against a MockBase stand-in, so no Home Assistant
or network access is involved.
"""

import asyncio
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone, timedelta
from functools import partial
from unittest.mock import AsyncMock, MagicMock, Mock

import numpy as np

from const import TIME_FORMAT, PREDICT_STEP
from fetch import Fetch
from load_ml_component import LoadMLComponent, DATABASE_VERSION
from load_predictor import MODEL_VERSION, FEATURE_Z_LIMIT, LOOKBACK_STEPS, OUTPUT_STEPS, HIDDEN_SIZES
from mock_base import MockBase


def _run_async(coro):
    """Run a coroutine to completion on a private event loop and close it afterwards."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _fixture_dir(name):
    """Return a fixed fixture directory under the system temp dir, cleared on entry.

    Generated files live here rather than in a TemporaryDirectory: the fixed path survives
    the run and is overwritten by later runs, so nothing is deleted while the coverage
    tool still needs it (the test_plugin_system.py precedent).
    """
    directory = os.path.join(tempfile.gettempdir(), "predbat_load_ml_component_fixtures", name)
    if os.path.isdir(directory):
        shutil.rmtree(directory)
    os.makedirs(directory, exist_ok=True)
    return directory


def _make_base(config_root=None, **args):
    """Build a MockBase whose log collects into a list and whose history methods are stubs."""
    base = MockBase(config_root=config_root, local_tz=timezone.utc, **args)
    base.log_messages = []
    base.log = base.log_messages.append
    base.prediction_started = False
    base.minute_data_load = MagicMock(return_value=({}, 0))
    base.minute_data_import_export = MagicMock(return_value=None)
    base.fetch_pv_forecast = MagicMock(return_value=({}, {}, {}))
    base.car_rate_capped = MagicMock(side_effect=lambda car_n, rate: rate)
    base.fill_load_from_power = MagicMock(side_effect=lambda load, power, **kwargs: load)
    return base


def _cumulative_load(days):
    """Build a backwards-format cumulative load dict: {minute: cumulative kWh}, 5-minute steps, 0.1 kWh per step."""
    load_minutes = {}
    cumulative = 0.0
    for minute in range(days * 24 * 60, -1, -PREDICT_STEP):
        cumulative += 0.1
        load_minutes[minute] = cumulative
    return load_minutes


def _write_model_file(filepath, training_timestamp, validation_mae=0.1):
    """Write a hand-crafted model file that LoadPredictor.load() accepts: correct metadata, zero weights."""
    metadata = {
        "model_version": MODEL_VERSION,
        "feature_z_limit": FEATURE_Z_LIMIT,
        "lookback_steps": LOOKBACK_STEPS,
        "output_steps": OUTPUT_STEPS,
        "hidden_sizes": HIDDEN_SIZES,
        "training_timestamp": training_timestamp.isoformat() if training_timestamp else None,
        "validation_mae": validation_mae,
    }
    save_dict = {"metadata_json": np.array(json.dumps(metadata))}
    for i in range(len(HIDDEN_SIZES) + 1):
        save_dict["weight_{}".format(i)] = np.zeros((1, 1))
        save_dict["bias_{}".format(i)] = np.zeros((1,))
        save_dict["m_weight_{}".format(i)] = np.zeros((1, 1))
        save_dict["v_weight_{}".format(i)] = np.zeros((1, 1))
        save_dict["m_bias_{}".format(i)] = np.zeros((1,))
        save_dict["v_bias_{}".format(i)] = np.zeros((1,))
    save_dict["adam_t"] = np.array([0])
    np.savez(filepath, **save_dict)


def _write_database_npz(filepath, metadata, channels):
    """Write a history-database npz with the given metadata and float channel arrays."""
    save_dict = {"metadata_json": np.array(json.dumps(metadata))}
    for name, values in channels.items():
        save_dict[name] = np.array(values, dtype=np.float64)
    np.savez_compressed(filepath, **save_dict)


def test_load_ml_component(my_predbat=None):
    """Run every LoadMLComponent sub-test and fail the suite if any of them fails."""
    sub_tests = [
        ("initialize_hold_and_calculating", _test_initialize_hold_and_calculating, "initialize() drops the car hold when car energy is reported as load; is_calculating mirrors the flag"),
        ("init_predictor_model_rejection", _test_init_predictor_model_rejection, "_init_predictor marks a stale model fallback and replaces a corrupt one"),
        ("incrementing_and_channel_helpers", _test_incrementing_and_channel_helpers, "get_from_incrementing wraps negative indexes; _shift_channel and the subtraction helpers"),
        ("car_subtraction_negative_window", _test_car_subtraction_negative_window, "car_subtraction with a negative smoothing window uses the raw car deltas"),
        ("fetch_load_data_variants", _test_fetch_load_data_variants, "_fetch_load_data car-hold, PV history and PV forecast branches"),
        ("get_predictions_guards", _test_get_predictions_guards, "_get_predictions guard branches and get_current_prediction"),
        ("log_prediction_input_table", _test_log_prediction_input_table, "_log_prediction_input_table logs one row per 5-minute sample"),
        ("run_gates", _test_run_gates, "run() disabled, waiting-for-data, insufficient-data, prediction-cycle wait and ML-work failure gates"),
        ("do_training_outcomes", _test_do_training_outcomes, "_do_training outcome reporting and _update_model_status mapping"),
        ("database_history_guards", _test_database_history_guards, "load_database_history guards and the non-NaN array format"),
        ("publish_entity_midnight_reset", _test_publish_entity_midnight_reset, "_publish_entity resets the cumulative series at midnight"),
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

    print("LoadMLComponent tests: {}/{} passed".format(passed_count, len(sub_tests)))
    if failed_tests:
        print("Failed tests:")
        for name, error in failed_tests:
            print("  - {}: {}".format(name, error))
        assert False, "load_ml_component: {} tests failed".format(len(failed_tests))


def _test_initialize_hold_and_calculating():
    """initialize() forces the car hold off when car energy is reported as load; is_calculating mirrors the flag."""
    base = _make_base(load_today=["sensor.load_today"], car_energy_reported_load=False)
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component.car_charging_hold is False
    assert component.car_energy_reported_load is False

    base_default = _make_base(load_today=["sensor.load_today"])
    component_default = LoadMLComponent(base_default, load_ml_enable=True)
    assert component_default.car_charging_hold is True

    assert component.is_calculating() is False
    component.load_ml_calculating = True
    assert component.is_calculating() is True


def _test_init_predictor_model_rejection():
    """_init_predictor marks a stale model as fallback, replaces a corrupt one and accepts a fresh valid model."""
    # Stale model: it loads fine but is older than ml_max_model_age_hours, so it is marked invalid
    directory = _fixture_dir("stale_model")
    _write_model_file(os.path.join(directory, "predbat_ml_model.npz"), datetime.now(timezone.utc) - timedelta(hours=100))
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component.model_valid is False
    assert component.model_status == "fallback_stale"
    assert component.initial_training_done is False
    assert any("Loaded model is invalid" in message for message in base.log_messages)

    # Corrupt model: the load fails, so the predictor is replaced with a fresh one
    directory = _fixture_dir("corrupt_model")
    corrupt_path = os.path.join(directory, "predbat_ml_model.npz")
    with open(corrupt_path, "wb") as handle:
        handle.write(b"this is not an npz file")
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component.predictor.model_initialized is False
    assert any("Failed to load model, reinitialising predictor" in message for message in base.log_messages)

    # Fresh valid model: active, and the training timestamp becomes last_train_time
    directory = _fixture_dir("fresh_model")
    _write_model_file(os.path.join(directory, "predbat_ml_model.npz"), datetime.now(timezone.utc))
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component.model_valid is True
    assert component.model_status == "active"
    assert component.initial_training_done is True
    assert component.last_train_time is not None


def _test_incrementing_and_channel_helpers():
    """get_from_incrementing wraps negative indexes and runs forwards; _shift_channel drops future keys."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)

    # A negative index wraps into the day: -5 minutes ago reads the 1435-minutes-back key
    data = {0: 10.0, 5: 8.0, 1435: 6.0, 1440: 3.0}
    assert component.get_from_incrementing(data, -5, PREDICT_STEP) == 3.0
    # The forwards direction takes the newer-over-older difference
    assert component.get_from_incrementing({0: 3.0, 5: 10.0}, 0, PREDICT_STEP, backwards=False) == 7.0

    # _shift_channel keeps historical keys, drops future (negative) ones and enforces max_minutes
    shifted = LoadMLComponent._shift_channel({-5: 1.0, 0: 2.0, 5: 3.0}, 10, 1000)
    assert shifted == {10: 2.0, 15: 3.0}
    assert LoadMLComponent._shift_channel({0: 1.0, 100: 2.0}, 10, 50) == {10: 1.0}
    # An elapsed time of zero or less returns the channel untouched
    assert LoadMLComponent._shift_channel({0: 1.0}, 0, 50) == {0: 1.0}

    # iboost_subtraction with no load history returns empty without reading the iboost series
    assert component.iboost_subtraction({}, {}) == {}
    assert component.iboost_subtraction({}, {0: 1.0}) == {}


def _test_car_subtraction_negative_window():
    """A negative smoothing window empties the median window, so the raw car deltas are used."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    load_cumulative = {0: 10.0, 5: 10.5, 10: 11.0}
    car_cumulative = {0: 1.0, 5: 1.5, 10: 2.0}
    result = component.car_subtraction(load_cumulative, car_cumulative, smoothing_window=-1)
    assert sorted(result.keys()) == [0, 5, 10]
    assert all(value >= 0 for value in result.values())
    # The cumulative total only grows as the scan walks from the oldest minute towards now
    assert result[10] <= result[5] <= result[0]

    # An empty car series is passed straight through
    assert component.car_subtraction(load_cumulative, {}) == load_cumulative


def _test_fetch_load_data_variants():
    """_fetch_load_data honours car_energy_reported_load=False, fetches PV history when configured and appends future PV forecast keys."""
    load_minutes = _cumulative_load(7)

    # car_energy_reported_load=False forces the car hold off even though the hold arg defaults to True
    base = _make_base(load_today=["sensor.load_today"], car_energy_reported_load=False)
    base.minute_data_load = MagicMock(return_value=(load_minutes, 7))
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=7)
    load_data, age, load_now, pv_data, temp_data, import_rates, export_rates = _run_async(component._fetch_load_data())
    assert load_data is not None and len(load_data) > 0
    assert age == 7
    assert load_now >= 0
    assert any("Car charging hold False, car energy reported load False" in message for message in base.log_messages)

    # A prediction tick during the load read must not shift the power peak or the warning by five minutes.
    base = _make_base(load_today=["sensor.load_today"], load_power=["sensor.load_power"])
    load_time = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
    base.now_utc = load_time

    def history(entity_id, days):
        """Advance the shared clock before ML requests power, keeping the sensor timestamps fixed."""
        if entity_id == "sensor.load_today":
            base.now_utc = load_time + timedelta(minutes=5)
            unit, samples = "kWh", [(1440, 0), (0, 12)]
        else:
            unit, samples = "W", [(1440, 300), (15, 300), (10, 1800), (5, 300), (0, 300)]
        return [[{"state": str(value), "last_updated": (load_time - timedelta(minutes=ago)).isoformat(), "attributes": {"unit_of_measurement": unit}} for ago, value in samples]]

    base.get_history_wrapper = history
    base.minute_data_load = partial(Fetch.minute_data_load, base)
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=1)
    _run_async(component._fetch_load_data())
    base.fill_load_from_power.assert_called_once()
    assert base.fill_load_from_power.call_args.kwargs["load_time"] == load_time
    power = base.fill_load_from_power.call_args.args[1]
    readings = [power[5], power[10], power[15]]
    assert readings == [300, 1800, 300], readings

    # A configured PV sensor adds a historical PV channel
    base = _make_base(load_today=["sensor.load_today"], pv_today=["sensor.pv_today"])
    base.minute_data_load = MagicMock(return_value=(load_minutes, 7))
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=7)
    pv_data = _run_async(component._fetch_load_data())[3]
    assert pv_data is not None and len(pv_data) > 0
    assert all(value >= 0 for value in pv_data.values())

    # A non-empty PV forecast adds negative (future) keys, each holding the energy of the whole 5-minute step.
    # fetch_pv_forecast() returns kWh per minute, so step -5 (now .. now+4) is the sum of five minutes, not one (GH#6588)
    base = _make_base(load_today=["sensor.load_today"])
    base.minute_data_load = MagicMock(return_value=(load_minutes, 7))
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_max_days_history=7)
    now = component.minutes_now
    forecast_minutes = {now - 1: 9.0}  # the minute before now is history, never part of a future step
    for offset in range(0, PREDICT_STEP):
        forecast_minutes[now + offset] = 0.1  # step -5: 5 x 0.1 = 0.5 kWh
        forecast_minutes[now + PREDICT_STEP + offset] = 0.05  # step -10: 5 x 0.05 = 0.25 kWh
    forecast_minutes[now + 2 * PREDICT_STEP] = 0.2  # a lone final minute still lands in step -15
    base.fetch_pv_forecast = MagicMock(return_value=(forecast_minutes, {}, {}))
    pv_data = _run_async(component._fetch_load_data())[3]
    assert pv_data[-PREDICT_STEP] == 0.5, pv_data[-PREDICT_STEP]
    assert pv_data[-2 * PREDICT_STEP] == 0.25, pv_data[-2 * PREDICT_STEP]
    assert pv_data[-3 * PREDICT_STEP] == 0.2, pv_data.get(-3 * PREDICT_STEP)
    assert -4 * PREDICT_STEP not in pv_data
    # The future steps carry the forecast's total energy, nothing more and nothing less
    future_total = sum(value for key, value in pv_data.items() if key < 0)
    assert abs(future_total - 0.95) < 1e-9, future_total


def _test_get_predictions_guards():
    """_get_predictions returns empty predictions on each guard; get_current_prediction mirrors the cache."""
    now = datetime.now(timezone.utc)

    # Disabled
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=False)
    assert component._get_predictions(now, now) == {}
    assert any("ML forecasting disabled" in message for message in base.log_messages)

    # No data ready
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    assert component._get_predictions(now, now) == {}
    assert any("No load data available for prediction" in message for message in base.log_messages)

    # Model not valid
    component.data_ready = True
    assert component._get_predictions(now, now) == {}
    assert any("Model not valid" in message for message in base.log_messages)

    # Predictor returns nothing, then raises
    component.model_valid = True
    component.predictor.predict = Mock(return_value={})
    assert component._get_predictions(now, now) == {}
    assert component.get_current_prediction() == {}
    assert any("Predictor returned no predictions" in message for message in base.log_messages)

    component.predictor.predict = Mock(side_effect=RuntimeError("boom"))
    assert component._get_predictions(now, now) == {}
    assert any("Prediction failed" in message for message in base.log_messages)

    # get_current_prediction mirrors whatever the cache holds
    component.current_predictions = {5: 1.0}
    assert component.get_current_prediction() == {5: 1.0}


def _test_log_prediction_input_table():
    """_log_prediction_input_table logs one row per 5-minute sample across the last 24 hours."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)
    component.load_data = {m: 0.1 for m in range(0, 1440, PREDICT_STEP)}
    component.pv_data = {m: 0.05 for m in range(0, 1440, PREDICT_STEP)}
    component.temperature_data = {m: 10.0 for m in range(0, 1440, PREDICT_STEP)}
    component.import_rates_data = {m: 25.0 for m in range(0, 1440, PREDICT_STEP)}
    component.export_rates_data = {m: 15.0 for m in range(0, 1440, PREDICT_STEP)}
    component._log_prediction_input_table(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc))
    assert any("Prediction input table" in message for message in base.log_messages)
    # The table logs one row per 5-minute sample; the 24h lookback from noon crosses midnight,
    # so the rows span two calendar days - count them by shape instead of date prefix.
    rows = [message for message in base.log_messages if len(message) > 2 and message[:2] == "  " and message[2].isdigit()]
    assert len(rows) == 288
    assert rows[0].startswith("  2025-12-31 12:05")
    assert rows[-1].startswith("  2026-01-01 12:00")


def _test_run_gates():
    """run() honours the disabled flag, waits for data, refuses to train on too little data, waits for a prediction cycle and survives ML-work failures."""
    # Disabled: the run records api_started and does nothing else
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=False)

    async def disabled_run():
        """Run one tick of a disabled component."""
        return await component.run(seconds=0, first=True)

    assert _run_async(disabled_run()) is True
    assert component.api_started is True
    assert component.data_ready is False

    # Waiting for data: the fetch yields nothing, so the run waits without erroring
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    component._fetch_load_data = AsyncMock(return_value=(None, 0, 0, None, None, None, None))

    async def waiting_run():
        """Run the first tick with a fetch that yields nothing."""
        return await component.run(seconds=0, first=True)

    assert _run_async(waiting_run()) is True
    assert component.data_ready is False
    assert any("Failed to fetch load data, no data was returned" in message for message in base.log_messages)
    assert any("Waiting for load data from sensors" in message for message in base.log_messages)

    # Insufficient data: under a day of history, no training is attempted
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    small = {m: 0.1 for m in range(0, 100, PREDICT_STEP)}
    component._fetch_load_data = AsyncMock(return_value=(small, 0, 5.0, None, None, None, None))

    async def insufficient_run():
        """Run the first tick with under a day of history."""
        return await component.run(seconds=0, first=True)

    assert _run_async(insufficient_run()) is True
    assert component.model_status == "insufficient_data"
    assert component.model_valid is False
    assert any("Insufficient data" in message for message in base.log_messages)

    # A prediction cycle in progress: the run waits for it to clear
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    big = {m: 0.1 for m in range(0, 3000, PREDICT_STEP)}
    component._fetch_load_data = AsyncMock(return_value=(big, 7, 5.0, None, None, None, None))
    component._do_training = AsyncMock()
    base.prediction_started = True
    component.model_status = "sentinel"

    async def clear_prediction_started():
        """Clear prediction_started shortly after the run begins waiting."""
        await asyncio.sleep(0.05)
        base.prediction_started = False

    async def started_run():
        """Run a tick while a prediction cycle appears to be in progress."""
        flipper = asyncio.ensure_future(clear_prediction_started())
        result = await component.run(seconds=30, first=False)
        await flipper
        return result

    assert _run_async(started_run()) is True
    assert component.load_ml_calculating is False
    # The real _update_model_status ran inside the try block and replaced the sentinel
    assert component.model_status == "not_initialized"
    assert any("Waiting for current prediction cycle" in message for message in base.log_messages)

    # ML work raises: the run logs the failure, clears the calculating flag and still reports success
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    component._fetch_load_data = AsyncMock(return_value=(big, 7, 5.0, None, None, None, None))
    component._do_training = AsyncMock()
    component._get_predictions = Mock(side_effect=RuntimeError("boom"))

    async def failing_run():
        """Run a tick whose prediction step raises."""
        return await component.run(seconds=30, first=False)

    assert _run_async(failing_run()) is True
    assert component.load_ml_calculating is False
    assert any("Failed during ML work" in message for message in base.log_messages)

    # Training raises: run() only launches it as a background task, so the failure cannot reach
    # run()'s own handler; _collect_training reports it once the task has finished
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=0)
    component._fetch_load_data = AsyncMock(return_value=(big, 7, 5.0, None, None, None, None))
    component._do_training = AsyncMock(side_effect=RuntimeError("boom"))

    async def failing_training_run():
        """Run a tick whose background training task raises, then collect the finished task."""
        result = await component.run(seconds=30, first=False)
        task = component.training_task
        assert task is not None, "run() should have launched training as a background task"
        await asyncio.wait([task])
        return result, component._collect_training()

    run_result, collected = _run_async(failing_training_run())
    assert run_result is True
    assert collected is True
    assert component.training_task is None
    assert component.load_ml_calculating is False
    assert any("Training task failed: boom" in message for message in base.log_messages)


def _test_do_training_outcomes():
    """_do_training reports missing data, short history, validation failure and exceptions; _update_model_status maps predictor state."""
    base = _make_base(load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True)

    # No data at all
    component.load_data = None

    async def no_data_training():
        """Train with no data at all."""
        await component._do_training(False)

    _run_async(no_data_training())
    assert any("No data for training" in message for message in base.log_messages)

    # Under three days of history warns, and a None validation MAE reports training failure
    component.load_data = {0: 0.1, 5: 0.2}
    component.load_data_age_days = 0
    component.predictor.train_curriculum = Mock(return_value=None)

    async def short_history_training():
        """Train on under three days of data with a predictor that fails."""
        await component._do_training(True)

    _run_async(short_history_training())
    assert any("Training with only 0 days" in message for message in base.log_messages)
    assert any("Training failed" in message for message in base.log_messages)
    assert component.initial_training_done is False
    assert component.last_train_time is None

    # Validation MAE above the threshold marks the model as fallback_validation
    component.predictor.train_curriculum = Mock(return_value=999.0)

    async def over_threshold_training():
        """Train to a validation MAE above the threshold."""
        await component._do_training(True)

    _run_async(over_threshold_training())
    assert component.model_valid is False
    assert component.model_status == "fallback_validation"
    assert component.initial_training_done is True
    assert component.last_train_time is not None
    assert any("Validation MAE" in message for message in base.log_messages)

    # A raising trainer is reported, not propagated
    component.predictor.train_curriculum = Mock(side_effect=RuntimeError("boom"))

    async def raising_training():
        """Train with a predictor that raises."""
        await component._do_training(True)

    _run_async(raising_training())
    assert any("Training exception" in message for message in base.log_messages)
    assert any("boom" in message for message in base.log_messages)

    # _update_model_status maps the predictor state onto the model status
    component.predictor.model_initialized = False
    component._update_model_status()
    assert component.model_status == "not_initialized"
    assert component.model_valid is False

    component.predictor.model_initialized = True
    component.predictor.weights = [np.zeros((1, 1))]
    component.predictor.training_timestamp = None
    component.predictor.validation_mae = None
    # Initialised weights alone may still be the random initialisation, so never "active"
    component.predictor.model_trained = False
    component._update_model_status()
    assert component.model_status != "active"
    assert component.model_valid is False

    component.predictor.model_trained = True
    component._update_model_status()
    assert component.model_status == "active"
    assert component.model_valid is True

    component.predictor.validation_mae = 999.0
    component._update_model_status()
    assert component.model_status == "fallback_validation_threshold"
    assert component.model_valid is False


def _test_database_history_guards():
    """load_database_history rejects missing, version-mismatched, step-mismatched and corrupt files, and reads the non-NaN format."""
    directory = _fixture_dir("database_history")
    base = _make_base(config_root=directory, load_today=["sensor.load_today"])
    component = LoadMLComponent(base, load_ml_enable=True, load_ml_database_days=90)
    database_path = component.database_filepath
    assert database_path is not None

    # Missing file: the run starts fresh
    _run_async(component.load_database_history())
    assert component.database_history_loaded is True
    assert component.load_data is None
    assert any("No database history file found" in message for message in base.log_messages)

    # save_database_history with no load data writes nothing
    component.load_data = None
    _run_async(component.save_database_history())
    assert not os.path.exists(database_path)

    # Version mismatch: the saved database is discarded
    _write_database_npz(database_path, {"version": 999, "step_minutes": PREDICT_STEP}, {"load": [1.0]})
    _run_async(component.load_database_history())
    assert component.load_data is None
    assert any("Database version mismatch" in message for message in base.log_messages)

    # Step-size mismatch: the saved database is discarded
    _write_database_npz(database_path, {"version": DATABASE_VERSION, "step_minutes": 7}, {"load": [1.0]})
    _run_async(component.load_database_history())
    assert component.load_data is None
    assert any("Database step size mismatch" in message for message in base.log_messages)

    # A database saved without the NaN sentinel keeps only the non-zero entries
    saved_utc = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    metadata = {
        "version": DATABASE_VERSION,
        "step_minutes": PREDICT_STEP,
        "saved_utc": saved_utc.isoformat(),
        "age_days": 2.0,
        "nan_sentinel": False,
        "iboost_subtracted": False,
    }
    channels = {"load": [0.0, 0.5, 0.0, 1.5], "pv": [1.0], "temp": [10.0], "import_rate": [25.0], "export_rate": [0.0, 15.0]}
    _write_database_npz(database_path, metadata, channels)
    _run_async(component.load_database_history())
    assert component.load_data == {5: 0.5, 15: 1.5}
    assert component.export_rates_data == {5: 15.0}
    assert component.data_ready is True
    assert component.load_data_age_days == 2.0
    assert component.last_data_fetch == saved_utc

    # A corrupt file resets every channel
    with open(database_path, "wb") as handle:
        handle.write(b"garbage")
    component.load_data = {0: 1.0}
    component.data_ready = True
    _run_async(component.load_database_history())
    assert component.load_data is None
    assert component.pv_data is None
    assert component.temperature_data is None
    assert component.import_rates_data is None
    assert component.export_rates_data is None
    assert component.data_ready is False
    assert any("Failed to load database history" in message for message in base.log_messages)


def _test_publish_entity_midnight_reset():
    """_publish_entity resets the cumulative series at midnight and publishes the stats."""
    base = _make_base(load_today=["sensor.load_today"])
    base.now_utc = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    component = LoadMLComponent(base, load_ml_enable=True)
    component.current_predictions = {0: 1.0, 60: 1.5, 480: 3.0, 840: 5.0}
    component._publish_entity()

    forecast = base.entities.get("sensor.predbat_load_ml_forecast")
    assert forecast is not None
    assert forecast["state"] == component.model_status
    results = forecast["attributes"]["results"]
    assert len(results) == 4
    ten_am_key = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc).strftime(TIME_FORMAT)
    midnight_key = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc).strftime(TIME_FORMAT)
    assert results[ten_am_key] == 1.0
    # The cumulative restarts from zero at the next midnight
    assert results[midnight_key] == 0.0

    stats = base.entities.get("sensor.predbat_load_ml_stats")
    assert stats is not None
    attributes = stats["attributes"]
    assert attributes["load_today"] == 0.0
    assert attributes["load_today_h1"] == 1.5
    assert attributes["load_today_h8"] == 3.0
    assert attributes["load_total"] == 5.0
    assert attributes["power_today_now"] == 12.0
    assert attributes["power_today_h1"] == 6.0
    assert attributes["power_today_h8"] == 18.0
    assert attributes["mae_kwh"] is None
    assert attributes["model_age_hours"] is None
