"""Extra dispatch charge-rate tests for EDF and Intelligent Go."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from car_cancel import CancelSlot, build_car_cancel_table
from const import PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10
from octopus import OctopusAPI
from prediction import Prediction
from tests.test_car_cancel import _car, _plan_scenario
from tests.test_execute import ActiveTestInverter, run_execute_test
from tests.test_fetch_sensor_data import _cycle_stubs, _run_fetch
from tests.test_infra import reset_inverter
from tests.test_kraken import make_kraken_api
from tests.test_octopus_feed_withdrawn import _dispatch
from tests.test_plan_why_reason import _flat_soc, _get_row, _render, _setup_baseline
from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat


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
        bat.args["charge_low_power_dispatch_full_rate"] = False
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
            with patch.object(kraken, "dispatch_poll_failed", True):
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
            _, plan = bat.publish_html_plan(pv, pv, load, load, end - start, publish=False, prediction=cancelled)
            assert float(_get_row(plan, start)["reasons"][0]["params"]["rate_kw"]) < full


def test_execute_dispatch_rate(bat):
    """Use the configured inverter maximum for only the dispatch part of a window."""
    start = 12 * 60
    end = start + 90
    with patch.multiple(bat, prediction=None, site_import_limit=0, num_inverters=1, inverters=[ActiveTestInverter(0, 0, 10.0, bat.now_utc)], dispatch_full_rate_minutes=frozenset({start})), patch.dict(bat.args, {"num_inverters": 1}):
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


def test_dispatch_poll_state():
    """Startup and a failed refresh cannot authorise an extra dispatch. A later poll can."""
    from unit_test import create_predbat

    bat = create_predbat()
    assert bat.prediction is None
    assert not Prediction().dispatch_full_rate_minutes
    direct = OctopusAPI(bat, key="key", account_id="account", automatic=False)
    kraken = make_kraken_api()
    device = "car-1"
    kraken.intelligent_devices = {device: {}}
    sensors = {kraken.dispatch_sensor_id(device)}
    assert direct.dispatch_poll_time is None
    assert not kraken.dispatch_schedules_fresh(sensors, datetime.now(timezone.utc))
    devices = {"devices": [{"id": device, "deviceType": "ELECTRIC_VEHICLES", "status": {"current": "LIVE"}}]}
    settings = {"devices": [{"id": device, "status": {"isSuspended": False}, "chargingPreferences": {}}]}
    direct.async_get_vehicle_catalogue = AsyncMock(return_value={})
    for success in (True, False, True):
        dispatches = {"flexPlannedDispatches": []} if success else None
        direct.async_graphql_query = AsyncMock(side_effect=[devices, dispatches, settings])
        asyncio.run(direct.async_get_intelligent_devices("account", "meter"))
        assert (direct.dispatch_poll_time is not None) == success
        kraken.async_graphql_query = AsyncMock(return_value=dispatches)
        asyncio.run(kraken.async_fetch_dispatches())
        assert kraken.dispatch_schedules_fresh(sensors, datetime.now(timezone.utc)) == success


def test_dispatch_plan_reuse():
    """A reused charge window still publishes a fresh nominal allowance before inverter execution."""
    from unit_test import create_predbat

    bat = create_predbat()
    reset_inverter(bat)
    bat.read_debug_yaml(RANDOM_TEMPLATE)
    bat.config_root = bat.save_restore_dir = "./"
    bat.load_user_config()
    scenario = _plan_scenario(0)
    scenario["params"]["battery"]["initial_soc_percent"] = 30
    apply_scenario_to_predbat(bat, scenario)
    bat.battery_rate_max_charge_dc = bat.battery_rate_max_charge
    bat.set_charge_low_power_solar_full_rate = False
    bat.calculate_best = bat.calculate_best_charge = True
    bat.combine_charge_slots = bat.set_charge_window = bat.set_charge_low_power = True
    bat.set_read_only = bat.calculate_savings = False
    bat.calculate_best_export = bat.set_export_window = False
    bat.prediction_kernel_enable = True
    bat.args["threads"] = 0
    bat.car_charging_now_slots = [[]]
    bat.car_charging_rate = [2.3]
    bat.car_planned_by_predbat = set()
    bat.car_force_hold_until = {}
    bat.num_inverters = 1
    inverter = ActiveTestInverter(0, bat.soc_kw, bat.soc_max, bat.now_utc)
    inverter.battery_rate_max_charge = inverter.battery_rate_max_discharge = inverter.battery_rate_max_export = bat.battery_rate_max_charge
    bat.inverters = [inverter]
    start = datetime(2026, 12, 13, 20, 30, tzinfo=timezone.utc)
    entity = "sensor.iog_import"
    args = {"load_today": "sensor.load", "metric_octopus_import": entity, "rates_export": [{"rate": 0.0}], "octopus_intelligent_slot": ["binary_sensor.ev"], "octopus_slot_low_rate": True, "charge_low_power_dispatch_full_rate": True}
    stubs = _cycle_stubs(bat, [], [])
    for name in ("calculate_plan", "execute_plan", "update_time", "update_saving_session_plan"):
        del stubs[name]

    def cars(save=True):
        """Supply a real dispatch joining the fixed overnight window."""
        slots = [_dispatch(bat, 1230, 1410, kwh=6.9)]
        bat.octopus_slots_planned = {0: slots}
        bat.octopus_slots = [slots]
        bat.car_charging_slots = [bat.load_octopus_slots(0, slots, False)]

    fetch = bat.fetch_sensor_data
    history = bat.load_minutes

    def sensor_data():
        """Keep the scenario's household load when there is no live history."""
        changed = fetch()
        bat.load_minutes = history
        return changed

    def cycles(app):
        """Run the scheduler with real planning, publishing and inverter rate selection."""
        midnight = start.replace(hour=0, minute=0)
        rates = [{"valid_from": (midnight + timedelta(minutes=m)).isoformat(), "valid_to": (midnight + timedelta(minutes=m + 30)).isoformat(), "value_inc_vat": 7 if m % 1440 < 330 or m % 1440 >= 1410 else 30} for m in range(0, 2880, 30)]
        app.ha_interface.dummy_items[entity] = {"state": "on", "rates": rates, "tariff": "E-1R-INTELLI-VAR-TEST"}
        previous = None
        for age in (0, 5):
            inverter.charge_rate = 0
            result = app.update_pred(plan_at=start + timedelta(minutes=age), scheduled_bookkeeping=False)
            assert result == {"executed": True, "recomputed": age == 0}
            assert app.prediction is not previous
            assert app.plan_last_updated == start
            assert app.prediction.predicted_dispatch_full_rate[app.minutes_now] > 0
            assert inverter.charge_rate == round(inverter.battery_rate_max_charge * 60000)
            previous = app.prediction

    _run_fetch(bat, args=args, patches={**stubs, "fetch_sensor_data": sensor_data, "fetch_sensor_data_cars": cars}, call=cycles)


def test_dispatch_cells():
    """Vary the actual five-minute prediction inside a two-hour dispatch and its tooltip."""
    from unit_test import create_predbat

    bat = create_predbat()
    pv, load = _setup_baseline(bat)
    start = bat.minutes_now
    firm = start + 120
    bat.charge_window_best = [{"start": start, "end": firm + 120, "average": 7.0}]
    bat.charge_limit_best = [8.0]
    bat.export_window_best = []
    bat.export_limits_best = []
    bat.set_charge_window = bat.set_charge_low_power = True
    bat.set_charge_low_power_solar_full_rate = False
    bat.soc_kw = 2.0
    bat.inverter_loss = bat.battery_loss = 1.0
    bat.battery_rate_max_charge = bat.inverter_limit = 3 / 60
    bat.io_adjusted = dict.fromkeys(range(start, firm), True)
    bat.dispatch_full_rate_minutes = frozenset(bat.io_adjusted)
    bat.predict_soc_best = _flat_soc(bat, 4.0)

    def render(pred):
        """Render the charge window with this saved forecast."""
        return bat.publish_html_plan(pv, pv, load, load, 240, publish=False, prediction=pred)

    for case, expected in (("flat", "1.50"), ("rounding", "1.50"), ("varying", "0.00-1.50"), ("zero", "0.00"), ("solar", "1.50-2.55"), ("taper", "1.68-3.00")):
        bat.site_import_limit = 0 if case == "taper" else 2 / 60
        bat.battery_charge_power_curve = {i: 1 - (i - 20) * 0.01 for i in range(20, 101)} if case == "taper" else {}
        bat.inverter_hybrid = True
        for m in range(0, 120, 5):
            load[m] = (2.0 if case == "zero" else 0.5) / 12
            pv[m] = (m // 30) * 0.35 / 12 if case == "solar" else 0.0
        if case == "varying":
            load[5] = 2 / 12  # No headroom between row starts. Include it in the range.
            load[30] = 1 / 12
        if case == "rounding":
            load[30] += 0.00001
        pred = Prediction(bat, pv, pv, load, load)
        pred.run_prediction(bat.charge_limit_best, bat.charge_window_best, [], [], PV_SCENARIO_NOMINAL, end_record=240, save="best")
        for interval in (30, 15, 10):
            bat.plan_interval_minutes = interval
            html, raw = render(pred)
            row = _get_row(raw, start)
            assert row["rowspan_state"] == 120 // interval and _get_row(raw, start + interval)["skip_state_cell"], case
            assert "rowspan={} bgcolor=#3AEE85>Chrg".format(120 // interval) in html
            assert row["reasons"][0]["params"]["rate_kw"] == expected, case
            assert expected + "kW" in _render(row, raw["reason_templates"]), case
            assert not _get_row(raw, firm)["skip_state_cell"]

    bat.plan_interval_minutes = 30
    with patch.object(bat, "dispatch_full_rate_minutes", {}):
        ordinary = Prediction(bat, pv, pv, load, load)
        ordinary.run_prediction(bat.charge_limit_best, bat.charge_window_best, [], [], PV_SCENARIO_NOMINAL, end_record=240, save="best")
        _, unsplit = render(ordinary)
        assert _get_row(unsplit, start)["rowspan_state"] == 8
    bat.predict_soc_best = {minute: 8.0 if minute >= 60 else 4.0 for minute in bat.predict_soc_best}
    _, held = render(pred)
    assert _get_row(held, start)["rowspan_state"] == 2
    assert _get_row(held, start + 60)["state"] == "HoldChrg"
    bat.export_window_best = [{"start": start + 30, "end": start + 60, "average": 30.0}]
    bat.export_limits_best = [50.0]
    _, split = render(pred)
    assert _get_row(split, start)["rowspan_state"] == 0
    assert not _get_row(split, start + 30)["skip_state_cell"]


def run_dispatch_full_rate_tests(bat):
    """Exercise source qualification and each consumer of the charge-rate policy."""
    test_dispatch_poll_state()
    test_eligible_dispatch_minutes(bat)
    test_prediction_and_plan(bat)
    test_execute_dispatch_rate(bat)
    test_dispatch_plan_reuse()
    test_dispatch_cells()
    return False
