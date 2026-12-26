"""Extra dispatch charge-rate tests for EDF and Intelligent Go."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from car_cancel import CancelSlot, build_car_cancel_table
from const import PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10
from prediction import Prediction
from tests.test_car_cancel import _car
from tests.test_execute import ActiveTestInverter, run_execute_test
from tests.test_kraken import make_kraken_api
from tests.test_octopus_feed_withdrawn import _dispatch
from tests.test_plan_why_reason import _flat_soc, _get_row, _setup_baseline


def test_eligible_dispatch_minutes(bat):
    """Allow effective discounts only for identified tariffs and current rate data."""
    now = datetime(2026, 12, 13, 22, 30, tzinfo=timezone.utc)
    kraken = make_kraken_api()
    device = "device-1"
    kraken.intelligent_devices = {device: {"dispatches_fetched_at": (now - timedelta(minutes=2)).isoformat()}}
    with (
        patch.multiple(
            bat,
            set_charge_low_power=True,
            midnight_utc=now.replace(hour=0, minute=0),
            minutes_now=1350,
            forecast_minutes=1440,
            octopus_slots_planned={},
            now_utc_real=now,
            num_cars=1,
            io_adjusted={minute: True for minute in (1380, 1385, 1390, 1410, 1440, 1770)},
            rate_import=dict.fromkeys((1380, 1385, 1390, 1410, 1440, 1770), 7.0),
            edf_dispatch_base_rates=None,
            rate_import_saving_minutes={1385},
            rate_import_replicated={1390: "manual"},
            components=SimpleNamespace(get_component=lambda name: kraken if name == "kraken" else None),
            get_state_wrapper=lambda _, attribute: "E-1R-INTELLI-VAR-TEST" if attribute == "tariff" else None,
        ),
        patch.dict(bat.args, {"octopus_intelligent_slot": [kraken.dispatch_sensor_id(device)]}),
    ):
        bat.octopus_slots_planned[0] = [_dispatch(bat, 1380, 1800)]
        bat.args.pop("charge_low_power_dispatch_full_rate", None)
        assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")
        bat.args["charge_low_power_dispatch_full_rate"] = True
        assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")  # unrelated Kraken dispatch sensor
        bat.args["octopus_intelligent_slot"] = ["binary_sensor.iog_car"]
        assert set(bat.build_dispatch_full_rate_minutes("sensor.iog_rates")) == {1380, 1770}
        with patch.object(bat, "dynamic_load_car_effective", {0: True}):
            assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")
        with patch.object(bat, "minutes_now", 1395), patch.object(bat, "octopus_slots_planned", {0: [_dispatch(bat, 1380, 1385, kwh=0)]}):
            assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")
        for withdrawn in (None, [], [_dispatch(bat, 1380, 1410, source="bump-charge")]):
            with patch.object(bat, "octopus_slots_planned", {0: withdrawn}):
                assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")
        with patch.object(bat, "octopus_slots_planned", {0: [_dispatch(bat, 1380, 1410)]}):
            assert set(bat.build_dispatch_full_rate_minutes("sensor.iog_rates")) == {1380}
        direct = SimpleNamespace(get_entity_name=lambda kind, name, **kw: "sensor.direct" if kind == "sensor" else "binary_sensor.iog_car", dispatch_poll_time=now, intelligent_devices={device: {}}, device_id_to_index_suffix=lambda device: "1")
        with patch.object(bat, "components", SimpleNamespace(get_component=lambda name: direct if name == "octopus" else None)):
            assert set(bat.build_dispatch_full_rate_minutes("sensor.direct")) == {1380, 1770}
            direct.dispatch_poll_time = None
            assert not bat.build_dispatch_full_rate_minutes("sensor.direct")
        with patch.object(bat, "set_charge_low_power", False):
            assert not bat.build_dispatch_full_rate_minutes("sensor.iog_rates")
        with patch.object(bat, "get_state_wrapper", return_value=None):
            assert not bat.build_dispatch_full_rate_minutes("sensor.unknown_rates")

        bat.args["octopus_intelligent_slot"] = [kraken.dispatch_sensor_id(device)]
        with patch.object(bat, "edf_dispatch_base_rates", {1380: 23.4, 1410: 17.6, 1440: 7.0}):
            entity = kraken.get_entity_name("sensor", "import_rates")
            assert set(bat.build_dispatch_full_rate_minutes(entity)) == {1380, 1410}
            with patch.object(kraken, "dispatch_poll_failed", True, create=True):
                assert not bat.build_dispatch_full_rate_minutes(entity)
            with patch.object(bat, "edf_dispatch_base_rates", {1380: float("inf"), 1410: "bad"}):
                assert not bat.build_dispatch_full_rate_minutes(entity)
            # A fresh withdrawal or completed vehicle charge removes the later effective discounts.
            with patch.object(bat, "io_adjusted", {1380: True, 1440: True}):
                assert set(bat.build_dispatch_full_rate_minutes(entity)) == {1380}
            kraken.intelligent_devices[device]["dispatches_fetched_at"] = (now - timedelta(hours=1)).isoformat()
            assert not bat.build_dispatch_full_rate_minutes(entity)


def test_prediction_and_plan(bat):
    """Use the applied rate in the live plan and keep it out of historical replay."""
    pv, load = _setup_baseline(bat)
    start = bat.minutes_now
    firm = start + 60
    end = firm + 180
    windows = [{"start": start, "end": end, "average": 7.0}]
    limits = [8.0]
    bat.charge_window_best = windows
    bat.charge_limit_best = limits
    bat.export_window_best = []
    bat.export_limits_best = []
    with patch.multiple(
        bat,
        set_charge_window=True,
        set_charge_low_power=True,
        set_charge_low_power_solar_full_rate=False,
        charge_low_power_margin=10,
        soc_kw=2.0,
        battery_rate_max_charge=3.0 / 60,
        inverter_limit=3.0 / 60,
        io_adjusted=dict.fromkeys(range(start, firm), True),
        dispatch_full_rate_minutes=frozenset(range(start, firm)),
    ):
        pred = Prediction(bat, pv, pv, load, load)
        args = (limits, windows, [], [])
        pred.run_prediction(*args, PV_SCENARIO_NOMINAL, end_record=end - start, save="best")
        assert start in pred.predicted_dispatch_full_rate
        assert firm not in pred.predicted_dispatch_full_rate
        # Use a plausible below-target row on both sides to verify the two rate
        # labels independently of when this battery happened to reach its target.
        bat.predict_soc_best = _flat_soc(bat, 4.0)
        _, raw = bat.publish_html_plan(pv, pv, load, load, end - start, publish=False, prediction=pred)
        dispatch_row = _get_row(raw, start)
        firm_row = _get_row(raw, firm)
        full = float(dispatch_row["reasons"][0]["params"]["rate_kw"])
        slow = float(firm_row["reasons"][0]["params"]["rate_kw"])
        assert full > slow, (full, slow)
        assert dispatch_row["rowspan_state"] == 2 and not firm_row["skip_state_cell"]
        with patch.object(bat, "prediction", pred):
            # Replayed History at these same minute offsets has its own state and
            # a different midnight. Rendering cannot fall back to the live forecast.
            with patch.object(bat, "midnight_utc", bat.midnight_utc - timedelta(days=1)):
                _, history = bat.publish_html_plan(pv, pv, load, load, end - start, publish=False)
        historical = _get_row(history, start)
        assert float(historical["reasons"][0]["params"]["rate_kw"]) < full

        with patch.object(bat, "site_import_limit", 1.5 / 60):
            limited = Prediction(bat, pv, pv, load, load)
            limited.run_prediction(*args, PV_SCENARIO_NOMINAL, end_record=end - start, save="best")
            actual = limited.predicted_dispatch_full_rate[start] * 60
            assert 0 < actual <= 1.0 + 1e-6
            limited.run_prediction(*args, PV_SCENARIO_NOMINAL, end_record=end - start, save="saving")
            assert limited.predicted_dispatch_full_rate[start] * 60 == actual
            _, plan = bat.publish_html_plan(pv, pv, load, load, end - start, publish=False, prediction=limited)
            assert float(_get_row(plan, start)["reasons"][0]["params"]["rate_kw"]) == round(actual, 2)

        def run_trial(eligible):
            """Score the same candidate under unsaved optimisation semantics."""
            with patch.object(bat, "dispatch_full_rate_minutes", eligible):
                trial = Prediction(bat, pv, pv, load, load)
                return trial.run_prediction(*args, PV_SCENARIO_NOMINAL, end_record=end - start)

        assert run_trial(frozenset()) == run_trial(bat.dispatch_full_rate_minutes)
        pred.run_prediction(*args, PV_SCENARIO_PV10, end_record=end - start, save="best10")
        assert start in pred.predicted_dispatch_full_rate
        assert start + 35 not in pred.predicted_dispatch_full_rate

        car_slots = [[_car(start, firm)]]
        with patch.multiple(
            bat,
            num_cars=1,
            car_charging_rate=[7.4],
            rate_import_saving_minutes=set(),
            rate_max_base=30.0,
        ):
            table = build_car_cancel_table(bat, car_slots, [CancelSlot(0, 0, start, firm, True)], threshold=0)
        with patch.multiple(bat, num_cars=1, car_charging_rate=[7.4]):
            cancelled = Prediction(bat, pv, pv, load, load, car_charging_slots=car_slots, car_cancel=table)
            cancelled.run_prediction(*args, PV_SCENARIO_NOMINAL, end_record=end - start, save="test")
            assert start not in cancelled.predicted_dispatch_full_rate


def test_execute_dispatch_rate(bat):
    """Use the configured inverter maximum for only the dispatch part of a window."""
    start = 12 * 60
    end = start + 90
    with patch.multiple(bat, create=True, prediction=None, site_import_limit=0, num_inverters=1, inverters=[ActiveTestInverter(0, 0, 10.0, bat.now_utc)], dispatch_full_rate_minutes=frozenset({start})), patch.dict(bat.args, {"num_inverters": 1}):
        for minute, expected_rate, limit, allowed in ((start, 800, 0, None), (start, 2000, 0, 2000), (start + 30, 1200, 0, 2000), (start, 800, 12000, 800), (start, 0, 12000, 0)):
            bat.site_import_limit = limit / 60000
            bat.prediction = SimpleNamespace(midnight_utc=bat.midnight_utc, predicted_dispatch_full_rate={start: allowed / 60000} if allowed is not None else {})
            assert not run_execute_test(
                bat,
                "dispatch full-rate transition",
                charge_window_best=[{"start": start, "end": end, "average": 7.0}],
                charge_limit_best=[10.0],
                minutes_now=minute,
                set_charge_window=True,
                set_export_window=True,
                set_charge_low_power=True,
                soc_kw=9.0,
                battery_max_rate=2000,
                assert_charge_time_enable=True,
                assert_charge_start_time_minutes=-1,
                assert_charge_end_time_minutes=end,
                assert_status="Charging",
                assert_charge_rate=expected_rate,
            )


def run_dispatch_full_rate_tests(bat):
    """Exercise source qualification and each consumer of the charge-rate policy."""
    test_eligible_dispatch_minutes(bat)
    test_prediction_and_plan(bat)
    test_execute_dispatch_rate(bat)
    return False
