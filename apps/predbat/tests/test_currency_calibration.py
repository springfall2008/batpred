"""Planner and prediction regressions for currency_scale."""

from types import SimpleNamespace
from unittest.mock import patch

from config import CURRENCY_UNITS
from const import EXPORT_MODE_IDLE, PV_SCENARIO_NOMINAL
from currency import round_currency
from prediction import Prediction
from tests.test_additional_load_forecast import configure_additional_load_test, set_additional_load_test_clock
from tests.test_infra import TestHAInterface, reset_inverter, reset_rates, update_rates_import, update_rates_export
from tests.test_iog_bird_in_hand import _scenario
from tests.test_kernel_parity import dual_run, kernel_available
from utils import pack_export_limit


def configured_predbat(scale):
    """Create an isolated run with equivalent local monetary inputs at each scale."""
    from unit_test import create_predbat

    base = create_predbat()
    for item in base.CONFIG_ITEMS:
        if item.get("unit") in CURRENCY_UNITS:
            base.args.pop(item["name"], None)
    base.args["currency_scale"] = scale
    base.args["expert_mode"] = True
    base.reset()
    base.update_time(print=False)
    base.ha_interface = TestHAInterface()
    base.ha_interface.base = base
    base.ha_interface.history_enable = False
    with patch.object(base, "load_previous_value_from_ha", return_value=None):
        base.load_user_config()
    for item in base.CONFIG_ITEMS:
        if item.get("type") == "input_number" and item.get("unit") in CURRENCY_UNITS and isinstance(item.get("value"), (int, float)):
            item["value"] *= scale
    base.fetch_config_options()
    return base


def run_currency_planner(scale, price_pair=(2.0, 30.0)):
    """Optimise the same six-hour physical problem and return plan/candidate evidence."""
    base = configured_predbat(scale)
    reset_inverter(base)
    base.minutes_now = 0
    base.now_utc = base.midnight_utc
    base.forecast_minutes = 360
    base.end_record = 360
    base.soc_max = 4.0
    base.soc_kw = 0.5
    base.best_soc_step = 0.25
    base.calculate_best_charge = base.calculate_best_export = True
    base.calculate_export_oncharge = True
    base.debug_enable = False
    base.prediction_kernel_enable = True
    base.rate_import = {}
    base.rate_export = {}
    reset_rates(base, 12 * scale, 5 * scale)
    charge = [{"start": i * 30, "end": 30 + i * 30, "average": price_pair[0] * scale} for i in range(3)]
    export = [{"start": 180 + i * 30, "end": 210 + i * 30, "average": price_pair[1] * scale} for i in range(3)]
    update_rates_import(base, charge)
    update_rates_export(base, export)
    base.rate_min_forward = base.rate_min_forward_calc(base.rate_import)
    base.rate_max_base = base.rate_max
    pv = {minute: 0.0 for minute in range(0, 360, 5)}
    load = {minute: 0.04 for minute in range(0, 360, 5)}
    base.prediction = Prediction(base, pv, pv, load, load)
    ordered, links, prices, price_links = base.sort_window_by_price_combined(charge, export)
    base.optimise_charge_windows_reset(reset_all=True)
    base.optimise_charge_windows_manual()
    result = base.optimise_charge_limit_price_threads(prices, price_links, links, 3, 3, [0] * 3, charge, export, [pack_export_limit(EXPORT_MODE_IDLE)] * 3, end_record=360, fast=True, quiet=True)
    # Actual candidate counts, not just elapsed time, catch a scale-dependent explosion.
    evidence = (len(prices), len(ordered), len(result[10]))
    return result, evidence


def test_currency_planner_equivalence():
    """Verify actual optimisation and thresholds at ordinary, zero and negative prices."""
    for pair in ((2, 30), (-2, 0), (0, 0), (12, 12)):
        reference, counts = run_currency_planner(1, pair)
        for scale in (8.5, 29):
            result, scaled_counts = run_currency_planner(scale, pair)
            assert result[:2] == reference[:2], (pair, scale, reference[:2], result[:2])
            assert scaled_counts == counts, (pair, scale, counts, scaled_counts)
            for index in (2, 3, 4, 9):
                # Each engine/metric boundary rounds at 1e-4 calibrated penny.
                assert abs(result[index] / scale - reference[index]) <= 0.0002, (pair, scale, index, result[index], reference[index])


def test_currency_iog_planner_equivalence():
    """A confirmed dispatch and the equivalent firm tariff retain their planning decisions at each scale."""
    reference = None
    for scale in (1, 8.5, 29):
        base = configured_predbat(scale)
        reset_inverter(base)
        base.forecast_minutes = 24 * 60
        base.battery_rate_max_discharge = 3.0 / 60.0
        base.discharge_rate_now = 3.0 / 60.0
        base.pv_metric10_weight = 0.15
        base.pv_metric90_weight = 0.15
        decisions = []
        for boosted in (False, True):
            decisions.append(_scenario(base, "currency IOG scale {} boosted {}".format(scale, boosted), 5.0, boosted=boosted))
        assert decisions[0][0] <= 5.0 and decisions[1][0] > 5.0, (scale, decisions)
        if reference is None:
            reference = decisions
        else:
            assert decisions == reference, (scale, decisions, reference)


def test_currency_manual_soc_target_floor():
    """Backport #6140 with its 1 minor-unit keep floor calibrated for manual SoC boundaries."""
    available, required_failure = kernel_available()
    assert not required_failure, "Prediction kernel required for currency calibration"
    for ceiling in (False, True):
        reference = None
        for scale in (1, 8.5, 29):
            base = configured_predbat(scale)
            reset_inverter(base)
            base.minutes_now = 0
            base.forecast_minutes = 60
            base.soc_max = 10.0
            base.soc_kw = 8.0 if ceiling else 2.0
            base.reserve = 0.0
            base.best_soc_keep = 0.0
            base.best_soc_keep_weight = 1.0
            base.cost_today_sofar = 0.0
            base.debug_enable = False
            base.all_active_keep = {} if ceiling else {minute: 50.0 for minute in range(60)}
            base.all_active_keep_max = {minute: 50.0 for minute in range(60)} if ceiling else {}
            pv = {minute: 0.0 for minute in range(0, 60, 5)}
            load = dict(pv)
            penalty = []
            for rate in (0.0, -5.0, 10.0):
                reset_rates(base, rate * scale, rate * scale)
                base.prediction_kernel_enable = False
                prediction = Prediction(base, pv, pv, load, load)
                actual = prediction.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, 60, cache=False)[8]
                penalty.append(actual / scale)
                if available:
                    assert not dual_run("currency_manual_soc_{}_{}_{}".format("max" if ceiling else "min", scale, rate), base, pv, pv, load, load, [], [], [], [], PV_SCENARIO_NOMINAL, 60)
            assert penalty[0] > 0, (scale, ceiling, penalty)
            assert abs(penalty[0] - penalty[1]) < 0.00025, (scale, ceiling, penalty)
            assert abs(penalty[2] - penalty[0] * 10) < 0.00025, (scale, ceiling, penalty)
            if reference is None:
                reference = penalty
            else:
                assert all(abs(a - b) < 0.00025 for a, b in zip(penalty, reference)), (scale, ceiling, penalty, reference)

            # Plain best_soc_keep remains rate-weighted; no manual/alert floor means no clamp.
            if not ceiling:
                base.all_active_keep = {}
                base.best_soc_keep = 5.0
                reset_rates(base, 0.0, 0.0)
                base.prediction_kernel_enable = False
                prediction = Prediction(base, pv, pv, load, load)
                assert prediction.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, 60, cache=False)[8] == 0


def test_currency_kernel_rounding():
    """Non-unit scales must not round native monetary results to fixed 4dp first."""
    from prediction_kernel import PkResult, kernel_result_tuple

    for scale in (1, 8.5, 29):
        pred = SimpleNamespace(currency_scale=scale, car_charging_soc_next=[], num_cars=0, iboost_enable=False, iboost_next=0)
        result = PkResult()
        raw_money = 0.000051 * scale
        result.final_metric = round(raw_money, 4) if scale == 1 else raw_money
        result.metric_keep = result.final_metric
        returned = kernel_result_tuple(pred, result, {})
        expected = round_currency(raw_money, scale)
        assert returned[0] == expected and returned[8] == expected, (scale, returned[:9], expected)
        if scale == 8.5:
            # Fixed 4dp native pre-rounding would lose a calibrated low-value boundary.
            double_rounded = round_currency(round(raw_money, 4), scale)
            assert double_rounded != expected, (double_rounded, expected)


def test_currency_iboost_missing_gas_rate():
    """Use the same gas fallback in the planner for both tariff comparisons."""
    for scale in (1, 29):
        base = configured_predbat(scale)
        base.minutes_now = 0
        base.plan_interval_minutes = 30
        base.forecast_minutes = 60
        base.iboost_smart = True
        base.iboost_today = 0
        base.iboost_max_energy = 2
        base.iboost_max_power = 2 / 60
        base.iboost_smart_min_length = 30
        base.iboost_rate_threshold = 99 * scale
        base.iboost_rate_threshold_export = 99 * scale
        base.iboost_gas_scale = 1
        base.rate_import = {0: 30 * scale, 30: 30 * scale}
        base.rate_export = dict(base.rate_import)
        base.rate_gas = {0: 7 * scale}

        for compare_import in (True, False):
            base.iboost_gas = compare_import
            base.iboost_gas_export = not compare_import
            slots = base.plan_iboost_smart()
            assert [(slot["start"], slot["end"]) for slot in slots] == [(30, 60)], (scale, compare_import, slots)


def test_currency_tariff_thresholds():
    """Calibrate automatic price margins without altering the input tariff samples."""
    for scale in (1, 8.5, 29):
        base = configured_predbat(scale)
        base.minutes_now = 0
        base.forecast_minutes = 60
        base.num_cars = 0
        base.rate_import = {minute: (12 if minute < 30 else 24) * scale for minute in range(60)}
        base.rate_export = {minute: (2 if minute < 30 else 8) * scale for minute in range(60)}
        base.rate_import_saving_minutes = set()
        base.rate_export_saving_minutes = set()
        base.rate_import_pre_saving = {}
        base.rate_export_pre_saving = {}
        base.rate_low_threshold = 0
        base.rate_high_threshold = 0
        base.alert_active_keep = {}
        base.manual_soc_keep = {}
        import_before = base.rate_import.copy()
        export_before = base.rate_export.copy()
        base.rate_scan(base.rate_import, print=False)
        base.rate_scan_export(base.rate_export, print=False)
        base.set_rate_thresholds()
        assert abs(base.rate_import_cost_threshold / scale - 23.5) < 1e-8
        assert abs(base.rate_import_pre_event_threshold / scale - 24.1) < 1e-8
        assert abs(base.rate_export_cost_threshold / scale - 2.5) < 1e-8
        assert abs(base.rate_export_candidate_threshold / scale - 1.9) < 1e-8
        assert base.rate_import == import_before and base.rate_export == export_before
        base.rate_low_threshold = 0.9
        base.rate_high_threshold = 1.1
        base.set_rate_thresholds()
        assert abs(base.rate_import_cost_threshold / scale - 16.2) < 1e-8
        assert abs(base.rate_export_cost_threshold / scale - 5.5) < 1e-8
        assert base.rate_import == import_before and base.rate_export == export_before


def test_currency_empty_rate_windows():
    """No qualifying tariff window must never replace a monetary threshold."""
    for scale in (1, 8.5, 29):
        base = configured_predbat(scale)
        base.minutes_now = 0
        base.forecast_minutes = 60
        base.rate_low_threshold = 0
        base.rate_high_threshold = 0
        base.rate_import_pre_event_end = None
        base.rate_import = {minute: (-5.2 if minute < 30 else -5.0) * scale for minute in range(60)}
        base.rate_export = {minute: (5.0 if minute < 30 else 5.2) * scale for minute in range(60)}
        base.rate_scan(base.rate_import, print=False)
        base.rate_scan_export(base.rate_export, print=False)

        import_threshold = -5.5 * scale
        base.rate_import_cost_threshold = import_threshold
        base.find_low_rate_windows()
        assert not base.low_rates_tariff
        assert base.rate_import_cost_threshold == import_threshold, "currency empty import threshold scale {}".format(scale)

        export_threshold = 5.5 * scale
        base.rate_export_cost_threshold = export_threshold
        base.rate_export_candidate_threshold = 4.9 * scale
        base.set_export_block_cheap_import = False
        base.scan_export_windows()
        assert not base.high_export_rates_tariff
        assert base.high_export_rates
        assert base.rate_export_cost_threshold == export_threshold, "currency empty export threshold scale {}".format(scale)

        # Existing windows still tighten the threshold to the actual rate.
        base.rate_import_cost_threshold = -5.1 * scale
        base.find_low_rate_windows()
        assert base.low_rates_tariff
        assert abs(base.rate_import_cost_threshold / scale + 5.2) < 1e-8
    windows, lowest, highest = base.rate_scan_window({}, 5, 0, False)
    assert windows == [] and lowest == float("inf") and highest == -float("inf"), "currency empty sentinel"

    print("PASS: currency empty rate windows")


def test_currency_flexible_load_equivalence():
    """Equivalent tariffs select the same flexible load and preserve its energy and metric."""
    for scale in (1, 8.5, 29):
        base = configured_predbat(scale)
        reset_inverter(base)
        configure_additional_load_test(base)
        set_additional_load_test_clock(base, 0)
        base.forecast_minutes = base.end_record = 120
        base.soc_max = 4.0
        base.soc_kw = base.cost_today_sofar = 0.0
        base.rate_import = {}
        base.rate_export = {}
        reset_rates(base, 30 * scale, 2 * scale)
        update_rates_import(base, [{"start": 30, "end": 60, "average": 5 * scale}])
        base.rate_min_forward = base.rate_min_forward_calc(base.rate_import)
        base.rate_export_max_forward = base.rate_export_max_forward_calc(base.rate_export)
        base.pv_metric10_weight = base.pv_metric90_weight = 0.15
        base.args["house_load_additional_forecast"] = [{"name": "dishwasher", "mode": "flexible", "start_time": "00:00", "end_time": "01:30", "duration": 0.5, "energy": 0.6}]
        base.house_load_additional_forecast_adjust, base.house_load_additional_forecasts = base.fetch_additional_load_forecast()
        pv = {minute: 0.0 for minute in range(0, 120, 5)}
        load = dict(pv)
        base.prediction = Prediction(base, pv, pv, load, load, pv_forecast_minute90_step=pv, load_minutes_step90=load)
        changed, selected, selected10, _, proposals = base.select_flexible_additional_loads(load, load, pv, pv)
        proposal = proposals["dishwasher"]
        assert changed and proposal["_selected_start_minutes"] == 30
        assert proposal["_candidate_count"] == 3
        assert {minute for minute, value in selected.items() if value > 0} == set(range(30, 60, 5))
        assert selected == selected10
        assert abs(sum(selected.values()) - 0.6) < 1e-8
        assert abs(proposal["_selected_metric"] / scale - 3.0) < 1e-8
        assert proposal["_baseline_metric"] == 0.0
    print("PASS: currency flexible load equivalence")


def run_currency_calibration_tests(my_predbat):
    """Run the planner, native parity and monetary precision regressions."""
    test_currency_planner_equivalence()
    test_currency_iog_planner_equivalence()
    test_currency_manual_soc_target_floor()
    test_currency_kernel_rounding()
    test_currency_iboost_missing_gas_rate()
    test_currency_tariff_thresholds()
    test_currency_empty_rate_windows()
    test_currency_flexible_load_equivalence()
    return False
