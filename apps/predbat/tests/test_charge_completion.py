# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Charge timing regression tests using the battery and tariff prediction model."""

import json
from datetime import datetime, timedelta
from unittest.mock import patch

from pytz import timezone

from charge_completion import apply_charge_completion, charge_completion_periods, charge_completion_score, charge_completion_threshold, restore_charge_completion
from const import EXPORT_MODE_TARGET, PV_SCENARIO_NOMINAL
from tests.test_infra import prime_flat_prediction, reset_inverter, reset_rates, update_rates_export, update_rates_import
from utils import find_charge_rate, pack_export_limit

NIGHT_START = 22 * 60
NIGHT_END = 30 * 60


def window(start, end, rate=8.0):
    """Make an import or export window in absolute plan minutes."""
    return {"start": start, "end": end, "average": rate}


def setup_charge_completion(plan, windows, limits, rates=None, initial_soc=8.0, power=7.5, low_power=False, price_step=30, capacity=17.4, reserve_percent=10):
    """Configure a battery and an overnight tariff for one scenario."""
    reset_inverter(plan)
    plan.minutes_now = 21 * 60
    plan.now_utc = plan.midnight_utc + timedelta(minutes=plan.minutes_now)
    plan.plan_last_updated = plan.now_utc
    plan.plan_last_updated_minutes = plan.minutes_now
    plan.plan_valid = False
    plan.plan_preclip = None
    plan.plan_interval_minutes = price_step
    plan.forecast_minutes = 18 * 60
    plan.end_record = 17 * 60
    plan.calculate_best = True
    plan.calculate_best_charge = True
    plan.calculate_best_export = False
    plan.io_adjusted = {}
    plan.all_active_keep = {}
    plan.all_active_keep_max = {}
    plan.set_charge_freeze_only = False
    plan.set_charge_low_power = low_power
    plan.charge_low_power_margin = 10
    plan.set_reserve_enable = True
    plan.set_discharge_during_charge = False
    plan.soc_kw = initial_soc
    plan.soc_max = capacity
    plan.reserve = capacity * reserve_percent / 100
    plan.reserve_percent = reserve_percent
    plan.inverter_limit = power / 60.0
    plan.battery_rate_max_charge = power / 60.0
    plan.battery_rate_max_charge_dc = power / 60.0
    plan.battery_loss = 0.97
    plan.inverter_loss = 0.96
    plan.metric_battery_cycle = 0.75
    plan.charge_window_best = [item.copy() for item in windows]
    plan.charge_limit_best = limits.copy()
    plan.low_rates_tariff = rates if rates is not None else [window(minute, minute + price_step) for minute in range(NIGHT_START, NIGHT_END, price_step)]
    plan.low_rates = plan.low_rates_tariff
    reset_rates(plan, 25.0, 0)
    update_rates_import(plan, plan.low_rates_tariff)
    prime_flat_prediction(plan)
    return limits.copy(), [item.copy() for item in windows], [], []


def assert_held(plan, target, deadline, end=NIGHT_END):
    """Check that the requested energy is available from the deadline to the end of the period."""
    _, _, _, soc = charge_completion_score(plan, plan.charge_limit_best, plan.charge_window_best)
    for minute in range(deadline, end + 1, 5):
        assert soc[minute - plan.minutes_now] >= target - 0.02, (minute, soc.get(minute - plan.minutes_now), target)


def test_charge_completion_margins(create_plan):
    """Exercise zero, 30, 60 and 120 minutes, both tariff intervals and two target levels."""
    for margin, price_step, initial_soc, target, start in (
        (0, 30, 8.0, 17.4, 1710),
        (30, 30, 8.0, 17.4, 1710),
        (60, 15, 5.22, 14.0, 1710),
        (120, 15, 8.0, 17.4, 1710),
    ):
        plan = create_plan()
        base = setup_charge_completion(plan, [window(start, NIGHT_END)], [target], initial_soc=initial_soc, price_step=price_step)
        assert apply_charge_completion(plan, margin, base) == []
        if margin == 0:
            assert plan.charge_window_best == base[1]
            assert plan.charge_limit_best == base[0]
            continue
        deadline = NIGHT_END - margin
        adjusted = plan.charge_window_best[0]
        assert adjusted["start"] < start, adjusted
        assert adjusted["end"] == NIGHT_END
        assert adjusted["charge_complete_by"] == deadline
        assert plan.charge_limit_best == [target]
        assert_held(plan, target, deadline)
        print("  margin {} min, {}-min slots: {:.2f} to {:.2f} kWh held from {} to 06:00".format(margin, price_step, initial_soc, target, plan.time_abs_str(deadline)))


def test_charge_completion_fallback(create_plan):
    """Retain the normal schedule when there is too little time, power or cheap energy."""
    for rates, initial_soc, target, power, start, achievable, reason in (
        ([window(1770, 1800)], 15.0, 17.4, 7.5, 1770, True, "period_shorter_than_margin"),
        ([window(1695, 1800)], 12.0, 17.4, 1.5, 1725, False, "no_feasible_cost_neutral_schedule"),
        ([window(1320, 1710, 19.0), window(1710, 1800, 7.0)], 8.0, 17.4, 7.5, 1710, True, "no_feasible_cost_neutral_schedule"),
    ):
        plan = create_plan()
        base = setup_charge_completion(plan, [window(start, NIGHT_END, rates[-1]["average"])], [target], rates=rates, initial_soc=initial_soc, power=power)
        original = charge_completion_score(plan, base[0], base[1])
        misses = apply_charge_completion(plan, 60, base)
        assert len(misses) == 1 and misses[0]["target_kwh"] == target and misses[0]["reason"] == reason, misses
        assert plan.charge_window_best == base[1], plan.charge_window_best
        assert plan.charge_limit_best == base[0]
        nominal = charge_completion_score(plan, plan.charge_limit_best, plan.charge_window_best)
        assert nominal == original
        assert (nominal[3][NIGHT_END - plan.minutes_now] >= target - 0.02) == achievable
        print("  fallback {}: {:.1f} kW, {:.2f} kWh at 06:00, modelled cost unchanged ({:.2f} minor units)".format(misses[0]["reason"], power, nominal[3][NIGHT_END - plan.minutes_now], nominal[2]))


def test_charge_completion_deadline_before_available_charge(create_plan):
    """Replan during charging after the deadline, keeping the economic target and site limit."""
    plan = create_plan()
    chosen = window(270, 360)
    target = 14.0
    setup_charge_completion(plan, [chosen], [target], rates=[window(0, 360)], initial_soc=11.0, capacity=17.28, reserve_percent=15)
    plan.pv_forecast_minute = {}
    plan.pv_forecast_minute10 = {}
    plan.pv_forecast_minute90 = {}
    plan.load_minutes = {}
    plan.load_forecast = {minute: max(0, minute - 360) * 2.5 / 60 for minute in range(1500)}
    plan.minutes_now = 240
    plan.now_utc = plan.midnight_utc + timedelta(minutes=plan.minutes_now)
    plan.plan_last_updated_minutes = plan.minutes_now
    plan.plan_last_updated = plan.now_utc
    plan.expose_config("charge_completion_margin", 0)

    def economic_plan(*_args):
        """Fix the economic choice so the test observes the planner's timing decision."""
        plan.charge_window_best = [dict(chosen, target=target)]
        plan.charge_limit_best = [target]

    with patch.object(plan, "optimise_all_windows", side_effect=economic_plan):
        plan.calculate_plan(publish=False)
        ordinary_windows = [item.copy() for item in plan.charge_window_best]
        assert plan.charge_limit_best == [target]
        assert ordinary_windows[0]["end"] == 360
        # Replan at 05:10 with the target still ahead and reduced charging power.
        plan.minutes_now = 310
        plan.now_utc = plan.midnight_utc + timedelta(minutes=plan.minutes_now)
        plan.soc_kw = 12.0
        plan.battery_rate_max_charge = plan.battery_rate_max_charge_dc = 5.0 / 60
        plan.site_import_limit = 4.0 / 60
        plan.expose_config("charge_completion_margin", 60)
        with patch.object(plan, "dashboard_item", wraps=plan.dashboard_item) as dashboard:
            plan.calculate_plan()
            status = next(call.kwargs for call in dashboard.call_args_list if call.args[0] == plan.prefix + ".charge_completion_missed")
    assert status["state"] == 1, status
    assert status["attributes"]["periods"] == [{"deadline": plan.time_abs_str(300), "period_end": plan.time_abs_str(360), "target_kwh": target, "reason": "deadline_before_available_charge"}], status
    assert plan.charge_window_best == ordinary_windows, plan.charge_window_best
    assert plan.charge_limit_best == [target]
    forecast = plan.prediction.run_prediction(plan.charge_limit_best, plan.charge_window_best, [], [], PV_SCENARIO_NOMINAL, plan.end_record, save="best")
    soc = forecast[11]
    assert min(soc.values()) >= plan.reserve - 0.02
    assert abs(soc[50] - target) <= 0.02, soc[50]
    assert -5.0 <= min(plan.prediction.predict_battery_power.values()) < 0
    assert 0 < max(plan.prediction.predict_grid_power.values()) <= 4.0


def test_charge_completion_interruptions(create_plan):
    """Preserve a price gap, manual action and forced export in the overnight plan."""
    plan = create_plan()
    rates = [window(1320, 1515, 8.0), window(1575, 1620, 7.5), window(1620, 1800, 7.5)]
    planned = [window(1320, 1440, 8.0), window(1710, 1800, 7.5)]
    base = setup_charge_completion(plan, planned, [8.0, 17.4], rates=rates, initial_soc=4.0, price_step=15)
    plan.manual_demand_times = [1605]
    plan.export_window_best = [window(1530, 1545, 40.0)]
    plan.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 40)]
    apply_charge_completion(plan, 60, base)
    assert plan.charge_window_best[0]["end"] <= 1515
    assert plan.charge_window_best[-1]["start"] >= 1620
    assert plan.charge_window_best[-1]["start"] < 1710
    assert plan.export_window_best == [window(1530, 1545, 40.0)]
    assert_held(plan, 17.4, 1740)


def test_charge_completion_low_power(create_plan):
    """Verify the published low-power prediction and the normal maximum-rate fallback."""
    plan = create_plan()
    base = setup_charge_completion(plan, [window(1620, NIGHT_END)], [17.4], low_power=True)
    assert apply_charge_completion(plan, 60, base) == []
    adjusted = plan.charge_window_best[0]
    assert adjusted["charge_complete_by"] == 1740, adjusted
    assert_held(plan, 17.4, 1740)
    _, _, _, _, _, _, _, _, _, _, _, published_soc, *_ = plan.prediction.run_prediction(plan.charge_limit_best, plan.charge_window_best, [], [], PV_SCENARIO_NOMINAL, plan.end_record, save="best")
    assert published_soc[1740 - plan.minutes_now] >= 17.4 - 0.02

    max_rate = plan.battery_rate_max_charge
    requested_rate, _ = find_charge_rate(1750, 15.0, adjusted, 17.4, max_rate, 17.4, [], True, 10, 0, 1.0, 0.97, None)
    assert requested_rate == max_rate
    # 60 minutes to the new deadline, 120 to the window end. A 60-minute low-power
    # margin describes the same deadline and must not subtract another hour.
    requested, _ = find_charge_rate(1680, 15.0, adjusted, 17.4, max_rate, 17.4, [], True, 60, 0, 1.0, 0.97, None)
    assert 0 < requested < max_rate


def test_charge_completion_clipped_prediction(create_plan):
    """Keep the deadline only on charge windows whose original bounds survive prediction."""
    plan = create_plan()
    base = setup_charge_completion(plan, [window(1560, NIGHT_END)], [17.4], low_power=True)
    timed = dict(base[1][0], charge_complete_by=1740)
    export = window(1680, 1710)
    with patch.object(plan.prediction, "find_charge_window_optimised", wraps=plan.prediction.find_charge_window_optimised) as lookup:
        plan.prediction.run_prediction(base[0], [timed], [], [], PV_SCENARIO_NOMINAL, plan.end_record, save="charge_completion")
        assert lookup.call_args_list[0].args[0][0]["charge_complete_by"] == 1740
        lookup.reset_mock()
        plan.prediction.run_prediction(base[0], [timed], [export], [pack_export_limit(EXPORT_MODE_TARGET, 10)], PV_SCENARIO_NOMINAL, plan.end_record, save="charge_completion")
        clipped = lookup.call_args_list[0].args[0]
        assert [(part["start"], part["end"]) for part in clipped] == [(1560, 1680), (1710, NIGHT_END)], clipped
        assert all("charge_complete_by" not in part for part in clipped), clipped

        # A partial export blocks the entire slot only with export-on-charge disabled (#6553).
        plan.export_window_best = [window(1690, 1700)]
        plan.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 10)]
        for allow_shared, left, right in ((False, 1680, 1710), (True, 1690, 1700)):
            plan.calculate_export_oncharge = allow_shared
            plan.prediction.export_charge_slot_minutes = plan.export_charge_slot_minutes()
            lookup.reset_mock()
            plan.prediction.run_prediction(base[0], [timed], plan.export_window_best, plan.export_limits_best, PV_SCENARIO_NOMINAL, plan.end_record, save="charge_completion")
            clipped = lookup.call_args_list[0].args[0]
            assert [(part["start"], part["end"]) for part in clipped] == [(1560, left), (right, NIGHT_END)], clipped
            assert all("charge_complete_by" not in part for part in clipped), clipped
            assert charge_completion_periods(plan) == [(NIGHT_START, left), (right, NIGHT_END)]


def test_charge_completion_combined_refinement(create_plan):
    """Apply a deadline to a late selected charge inside one merged low-rate tariff window."""
    plan = create_plan()
    base = setup_charge_completion(plan, [window(1620, NIGHT_END)], [17.4], low_power=True, price_step=15)
    plan.low_rates_tariff, _, _ = plan.rate_scan_window(plan.rate_import, 5, 8.0, False)
    assert plan.combine_charge_slots and len(plan.low_rates_tariff) == 1
    _, _, _, ordinary = charge_completion_score(plan, base[0], base[1])
    assert ordinary[1740 - plan.minutes_now] < 17.4
    assert apply_charge_completion(plan, 60, base) == []
    assert plan.charge_window_best[0]["charge_complete_by"] == 1740
    assert_held(plan, 17.4, 1740)


def test_charge_completion_replan(create_plan):
    """Restore the normal plan from storage and hold a completed charge across a day change."""
    plan = create_plan()
    base = setup_charge_completion(plan, [window(1710, NIGHT_END)], [17.4])
    assert apply_charge_completion(plan, 60, base) == []
    start = plan.charge_window_best[0]["start"]
    plan.charge_window_best = json.loads(json.dumps(plan.charge_window_best))
    plan.now_utc = plan.midnight_utc + timedelta(days=1, hours=5)
    plan.minutes_now = 5 * 60
    plan.soc_kw = 17.4
    hold = restore_charge_completion(plan)
    assert hold == (start - 1440, 360, 17.4), hold
    assert plan.charge_limit_best == base[0]
    assert plan.charge_window_best[0]["start"] == base[1][0]["start"]

    # A fresh economic plan may have no charging left when SoC is already at target.
    plan = create_plan()
    base = setup_charge_completion(plan, [], [], rates=[window(0, 360)], initial_soc=17.4)
    plan.minutes_now = 300
    reset_rates(plan, 25.0, 0)
    update_rates_import(plan, plan.low_rates_tariff)
    prime_flat_prediction(plan)
    assert apply_charge_completion(plan, 60, base, hold) == []
    assert plan.charge_limit_best == [17.4], plan.charge_window_best
    assert plan.charge_window_best[0]["end"] == 360
    assert_held(plan, 17.4, 300, 360)
    restore_charge_completion(plan)
    plan.low_rates_tariff = [window(0, 330)]
    apply_charge_completion(plan, 60, base, hold)
    assert not plan.charge_window_best, plan.charge_window_best


def test_charge_completion_clock_change(create_plan):
    """Keep the original plan over both Prague transitions instead of shifting wall-clock slots."""
    local_tz = timezone("Europe/Prague")
    for day in (datetime(2026, 3, 28), datetime(2026, 10, 24)):
        plan = create_plan()
        with patch.object(plan, "local_tz", local_tz), patch.object(plan, "midnight_utc", local_tz.localize(day)):
            base = setup_charge_completion(plan, [window(1710, NIGHT_END)], [17.4])
            misses = apply_charge_completion(plan, 60, base)
            assert [miss["reason"] for miss in misses] == ["clock_change"], misses
            assert plan.charge_window_best == base[1]
            assert plan.charge_limit_best == base[0]
            print("  Prague {}, 22:00–06:00: original window retained, clock change reported".format(day.date()))


def test_charge_completion_profitable_peak(create_plan):
    """Leave a profitable peak-price charge and its separated export in the economic plan."""
    plan = create_plan()
    peak = window(1260, NIGHT_START, 559.0)
    export = window(1440, 1530, 1070.0)  # Synthetic OTE 11.00 CZK minus 0.30 CZK per kWh.
    base = setup_charge_completion(plan, [peak], [8.0], initial_soc=4.0)
    plan.metric_battery_cycle = 75
    plan.keep = 0
    update_rates_import(plan, [peak])
    update_rates_export(plan, [export])
    plan.export_window_best = [export]
    plan.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 10)]
    with patch.object(plan, "battery_rate_max_export", 7.5 / 60):
        prime_flat_prediction(plan)
    ordinary = charge_completion_score(plan, base[0], base[1])
    no_charge = charge_completion_score(plan, [], [])
    assert ordinary[1] < no_charge[1], (ordinary[1], no_charge[1])
    assert apply_charge_completion(plan, 60, base) == []
    assert plan.charge_window_best == [peak]
    assert plan.export_window_best == [export]
    print("  profitable peak: modelled bill CZK {:.2f} with peak charge vs {:.2f} without".format(ordinary[1] / 100, no_charge[1] / 100))


def test_charge_completion_full_overnight(create_plan):
    """Plan a 15% to 100% overnight charge, including the final modelled top-up."""
    capacity = 17.28
    initial_soc = 2.592
    deadline = NIGHT_END - 60
    for price_step, low_power, combine, solar_kw in ((30, False, False, 0), (15, True, False, 0), (15, True, True, 0), (15, True, True, 6)):
        plan = create_plan()
        with patch.dict(plan.args, {"currency_scale": 29}), patch.object(plan, "CONFIG_ITEMS", [item.copy() for item in plan.CONFIG_ITEMS]):
            plan.apply_currency_scale()
        assert plan.currency_scale == 29
        rates = [window(minute, minute + price_step, 301.0) for minute in range(NIGHT_START, NIGHT_END, price_step)]
        setup_charge_completion(plan, [], [], rates=rates, initial_soc=initial_soc, low_power=low_power, price_step=price_step, capacity=capacity, reserve_percent=15)
        plan.inverter_hybrid = True
        plan.battery_loss_discharge = 0.97
        plan.battery_rate_max_discharge = 7.5 / 60
        plan.discharge_rate_now = plan.battery_rate_max_discharge
        plan.metric_battery_cycle = 75
        reset_rates(plan, 559.0, 0)
        update_rates_import(plan, rates)
        plan.combine_charge_slots = combine
        plan.charge_slot_split = price_step
        plan.low_rates_tariff, _, _ = plan.rate_scan_window(plan.rate_import, 5, 301.0, False)
        plan.low_rates = plan.low_rates_tariff
        assert len(plan.low_rates_tariff) == (1 if combine else 480 // price_step)
        plan.rate_min_base = plan.rate_min
        plan.rate_max_base = plan.rate_max
        minutes = range(plan.minutes_now, plan.minutes_now + plan.forecast_minutes + 30)
        plan.pv_forecast_minute = {minute: solar_kw / 60 if 1980 <= minute < 2100 else 0 for minute in minutes}
        plan.pv_forecast_minute10 = plan.pv_forecast_minute.copy()
        plan.pv_forecast_minute90 = {}
        plan.load_minutes = {}
        # Feed the forecast input consumed by the planner, also used by LoadML. The synthetic
        # profile is 2.8 kW from 06:00 to 14:50. The PV case has load until 10:00
        # and 6 kW of PV from 09:00 to 11:00.
        plan.load_scaling = 1.05
        load_end = 2040 if solar_kw else 2330
        plan.load_forecast = {minute: max(0, min(minute, load_end) - NIGHT_END) * 2.8 / 60 for minute in minutes}
        plan.expose_config("charge_completion_margin", 0)
        plan.calculate_plan(publish=False)
        target = plan.charge_limit_best[-1]
        if solar_kw:
            assert plan.soc_kw < target < capacity, plan.charge_limit_best
        else:
            assert target == capacity, plan.charge_limit_best
        ordinary = charge_completion_score(plan, plan.charge_limit_best, plan.charge_window_best)
        if not combine:
            assert ordinary[3][deadline - plan.minutes_now] < capacity
        original_window = plan.charge_window_best[0].copy()

        plan.expose_config("charge_completion_margin", 60)
        plan.calculate_plan(publish=False)
        assert plan.charge_limit_best == [target], plan.charge_limit_best
        adjusted = plan.charge_window_best[0]
        assert adjusted["end"] == NIGHT_END, adjusted
        threshold = charge_completion_threshold(plan, target)
        if min(ordinary[3][minute - plan.minutes_now] for minute in range(deadline, NIGHT_END + 1, 5)) < threshold:
            assert adjusted["charge_complete_by"] == deadline, adjusted
        else:
            assert adjusted == original_window, adjusted
        forecast = plan.prediction.run_prediction(plan.charge_limit_best, plan.charge_window_best, [], [], PV_SCENARIO_NOMINAL, plan.end_record, save="best")
        minimum_soc = min(forecast[11][minute - plan.minutes_now] for minute in range(deadline, NIGHT_END + 1, 5))
        assert minimum_soc >= (target - 0.02 if solar_kw else target), (minimum_soc, adjusted)
        assert forecast[0] <= ordinary[2] + 0.02
        assert min(plan.prediction.predict_battery_power.values()) >= -7.5
        print(
            "  {}-min prices, low power {}, combine {}, load {:.2f} kWh, PV {:.2f} kWh: start {}, target {:.3f} kWh, minimum 05:00–06:00 {:.3f} kWh; {:.4f} kWh grid charge; bill CZK {:.4f} -> {:.4f}".format(
                price_step, low_power, combine, sum(plan.load_minutes_step.values()), sum(plan.pv_forecast_minute_step.values()), plan.time_abs_str(adjusted["start"]), target, minimum_soc, forecast[1], ordinary[2] / 100, forecast[0] / 100
            )
        )


def test_charge_completion_plan_entry(create_plan):
    """Run the planner entry point with and without the controls using the same economic seed."""
    plan = create_plan()
    chosen = window(1710, NIGHT_END)
    setup_charge_completion(plan, [chosen], [17.4])
    plan.pv_forecast_minute = {}
    plan.pv_forecast_minute10 = {}
    plan.pv_forecast_minute90 = {}
    plan.load_minutes = {}
    plan.load_forecast = {minute: max(0, minute - NIGHT_END) * 2.5 / 60 for minute in range(plan.minutes_now, plan.minutes_now + plan.forecast_minutes + 30)}

    def economic_plan(*_args):
        """Supply the economic choice while exercising the real clipping and timing passes."""
        plan.charge_window_best = [chosen.copy()]
        plan.charge_limit_best = [17.4]

    with patch.object(plan, "optimise_all_windows", side_effect=economic_plan):
        plan.calculate_plan(publish=False)
        assert "charge_complete_by" not in plan.charge_window_best[0]
        plan.expose_config("charge_completion_margin", 60)
        plan.calculate_plan(publish=False)
        assert plan.charge_window_best[0]["charge_complete_by"] == 1740, plan.charge_window_best
        plan.expose_config("charge_completion_margin", 0)
        plan.calculate_plan(recompute=False, publish=False)
        assert plan.charge_window_best[0]["start"] == 1710, plan.charge_window_best
        plan.expose_config("charge_completion_margin", 120)
        plan.battery_rate_max_charge = 0.5 / 60
        with patch.object(plan, "dashboard_item", wraps=plan.dashboard_item) as dashboard:
            plan.calculate_plan()
            status = next(call.kwargs for call in dashboard.call_args_list if call.args[0] == plan.prefix + ".charge_completion_missed")
            assert status["state"] == 1, status
            assert status["attributes"]["periods"][0]["reason"] == "no_feasible_cost_neutral_schedule", status
        plan.expose_config("charge_completion_margin", 0)


def run_charge_completion_tests(_plan):
    """Run each charge timing scenario with its own Predbat fixture."""
    from unit_test import create_predbat

    tests = (
        test_charge_completion_margins,
        test_charge_completion_fallback,
        test_charge_completion_deadline_before_available_charge,
        test_charge_completion_interruptions,
        test_charge_completion_low_power,
        test_charge_completion_clipped_prediction,
        test_charge_completion_combined_refinement,
        test_charge_completion_replan,
        test_charge_completion_clock_change,
        test_charge_completion_profitable_peak,
        test_charge_completion_full_overnight,
        test_charge_completion_plan_entry,
    )
    for test in tests:
        test(create_predbat)
        print("{} passed".format(test.__name__))
    return False
