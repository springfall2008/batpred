# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Charge timing regression tests using the battery and tariff prediction model."""

import json
from datetime import timedelta
from unittest.mock import patch

from charge_completion import apply_charge_completion, charge_completion_score, restore_charge_completion
from const import EXPORT_MODE_TARGET, PV_SCENARIO_NOMINAL
from tests.test_infra import prime_flat_prediction, reset_inverter, reset_rates, update_rates_import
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


def test_charge_completion_margins(plan):
    """Exercise zero, 30, 60 and 120 minutes, both tariff intervals and two target levels."""
    for margin, price_step, initial_soc, target, start in (
        (0, 30, 8.0, 17.4, 1710),
        (30, 30, 8.0, 17.4, 1710),
        (60, 15, 5.22, 14.0, 1710),
        (120, 15, 8.0, 17.4, 1710),
    ):
        base = setup_charge_completion(plan, [window(start, NIGHT_END)], [target], initial_soc=initial_soc, price_step=price_step)
        apply_charge_completion(plan, margin, False, base)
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


def test_charge_completion_fallback(plan):
    """Retain the normal schedule when there is too little time, power or cheap energy."""
    for rates, initial_soc, target, power, start, achievable in (
        ([window(1770, 1800)], 15.0, 17.4, 7.5, 1770, True),
        ([window(1695, 1800)], 12.0, 17.4, 1.5, 1725, False),
        ([window(1320, 1710, 19.0), window(1710, 1800, 7.0)], 8.0, 17.4, 7.5, 1710, True),
    ):
        base = setup_charge_completion(plan, [window(start, NIGHT_END, rates[-1]["average"])], [target], rates=rates, initial_soc=initial_soc, power=power)
        original = charge_completion_score(plan, base[0], base[1])
        apply_charge_completion(plan, 60, False, base)
        assert plan.charge_window_best == base[1], plan.charge_window_best
        assert plan.charge_limit_best == base[0]
        nominal = charge_completion_score(plan, plan.charge_limit_best, plan.charge_window_best)
        assert nominal == original
        assert (nominal[3][NIGHT_END - plan.minutes_now] >= target - 0.02) == achievable


def test_charge_completion_interruptions(plan):
    """Preserve a price gap, manual action and forced export in the overnight plan."""
    rates = [window(1320, 1515, 8.0), window(1575, 1620, 7.5), window(1620, 1800, 7.5)]
    planned = [window(1320, 1440, 8.0), window(1710, 1800, 7.5)]
    base = setup_charge_completion(plan, planned, [8.0, 17.4], rates=rates, initial_soc=4.0, price_step=15)
    plan.manual_demand_times = [1605]
    plan.export_window_best = [window(1530, 1545, 40.0)]
    plan.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 40)]
    apply_charge_completion(plan, 60, False, base)
    assert plan.charge_window_best[0]["end"] <= 1515
    assert plan.charge_window_best[-1]["start"] >= 1620
    assert plan.charge_window_best[-1]["start"] < 1710
    assert plan.export_window_best == [window(1530, 1545, 40.0)]
    assert_held(plan, 17.4, 1740)


def test_charge_completion_early_start(plan):
    """Start at the tariff opening when selected, and retain later, cheaper charging otherwise."""
    base = setup_charge_completion(plan, [window(1710, NIGHT_END)], [17.4])
    apply_charge_completion(plan, 0, True, base)
    assert plan.charge_window_best[0]["start"] == NIGHT_START
    assert_held(plan, 17.4, 1440)

    base = setup_charge_completion(plan, [window(1710, NIGHT_END, 7.0)], [17.4], rates=[window(NIGHT_START, 1710, 19.0), window(1710, NIGHT_END, 7.0)])
    apply_charge_completion(plan, 0, True, base)
    assert plan.charge_window_best[0]["start"] == 1710

    base = setup_charge_completion(plan, [], [])
    apply_charge_completion(plan, 60, True, base)
    assert not plan.charge_window_best

    base = setup_charge_completion(plan, [window(1710, NIGHT_END)], [17.4])
    plan.all_active_keep_max = dict.fromkeys(range(1320, 1710), 50)
    prime_flat_prediction(plan)
    apply_charge_completion(plan, 0, True, base)
    assert plan.charge_window_best[0]["start"] == 1710


def test_charge_completion_low_power(plan):
    """Verify the published low-power prediction and the normal maximum-rate fallback."""
    base = setup_charge_completion(plan, [window(1620, NIGHT_END)], [17.4], low_power=True)
    apply_charge_completion(plan, 60, False, base)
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


def test_charge_completion_replan(plan):
    """Restore the normal plan from storage and hold a completed charge across a day change."""
    base = setup_charge_completion(plan, [window(1425, NIGHT_END)], [17.4])
    apply_charge_completion(plan, 60, True, base)
    plan.charge_window_best = json.loads(json.dumps(plan.charge_window_best))
    plan.now_utc = plan.midnight_utc + timedelta(days=1, hours=5)
    plan.minutes_now = 5 * 60
    plan.soc_kw = 17.4
    hold = restore_charge_completion(plan)
    assert hold == (-120, 360, 17.4), hold
    assert plan.charge_limit_best == base[0]
    assert plan.charge_window_best[0]["start"] == base[1][0]["start"]

    # A fresh economic plan may have no charging left when SoC is already at target.
    base = setup_charge_completion(plan, [], [], rates=[window(0, 360)], initial_soc=17.4)
    plan.minutes_now = 300
    reset_rates(plan, 25.0, 0)
    update_rates_import(plan, plan.low_rates_tariff)
    prime_flat_prediction(plan)
    apply_charge_completion(plan, 60, True, base, hold)
    assert plan.charge_limit_best == [17.4], plan.charge_window_best
    assert plan.charge_window_best[0]["end"] == 360
    assert_held(plan, 17.4, 300, 360)
    restore_charge_completion(plan)
    plan.low_rates_tariff = [window(0, 330)]
    apply_charge_completion(plan, 60, True, base, hold)
    assert not plan.charge_window_best, plan.charge_window_best


def test_charge_completion_full_overnight(plan):
    """Plan a 15% to 100% overnight charge, including the final modelled top-up."""
    capacity = 17.28
    initial_soc = 2.592
    deadline = NIGHT_END - 60
    for price_step, low_power in ((30, False), (15, True)):
        rates = [window(minute, minute + price_step, 3.01) for minute in range(NIGHT_START, NIGHT_END, price_step)]
        setup_charge_completion(plan, [], [], rates=rates, initial_soc=initial_soc, low_power=low_power, price_step=price_step, capacity=capacity, reserve_percent=15)
        plan.inverter_hybrid = True
        plan.battery_loss_discharge = 0.97
        plan.battery_rate_max_discharge = 7.5 / 60
        plan.discharge_rate_now = plan.battery_rate_max_discharge
        reset_rates(plan, 5.59, 0)
        update_rates_import(plan, rates)
        plan.rate_min_base = plan.rate_min
        plan.rate_max_base = plan.rate_max
        plan.pv_forecast_minute = {}
        plan.pv_forecast_minute10 = {}
        plan.pv_forecast_minute90 = {}
        plan.load_minutes = {}
        # Daytime demand makes it worthwhile to use the whole battery. The input profile
        # is 2.8 kW from 06:00 to 14:50, with zero PV and zero overnight load.
        plan.load_scaling = 1.05
        plan.load_forecast = {minute: max(0, min(minute, 2330) - NIGHT_END) * 2.8 / 60 for minute in range(plan.minutes_now, plan.minutes_now + plan.forecast_minutes + 30)}
        plan.expose_config("charge_completion_margin", 0)
        plan.calculate_plan(publish=False)
        assert plan.charge_limit_best[-1] == capacity, plan.charge_limit_best
        ordinary = charge_completion_score(plan, plan.charge_limit_best, plan.charge_window_best)
        assert ordinary[3][deadline - plan.minutes_now] < capacity

        plan.expose_config("charge_completion_margin", 60)
        plan.calculate_plan(publish=False)
        assert plan.charge_limit_best == [capacity], plan.charge_limit_best
        adjusted = plan.charge_window_best[0]
        assert adjusted["charge_complete_by"] == deadline and adjusted["end"] == NIGHT_END, adjusted
        forecast = plan.prediction.run_prediction(plan.charge_limit_best, plan.charge_window_best, [], [], PV_SCENARIO_NOMINAL, plan.end_record, save="best")
        for minute in range(deadline, NIGHT_END + 1, 5):
            assert forecast[11][minute - plan.minutes_now] == capacity, (minute, forecast[11][minute - plan.minutes_now], adjusted)
        assert forecast[0] <= ordinary[2] + 0.02
        assert min(plan.prediction.predict_battery_power.values()) >= -7.5
        print("  {}-minute prices, low power {}: {:.3f} kWh at 05:00 and 06:00, {:.4f} kWh imported for charging".format(price_step, low_power, capacity, forecast[1]))
    plan.expose_config("charge_completion_margin", 0)


def test_charge_completion_plan_entry(plan):
    """Run the planner entry point with and without the controls using the same economic seed."""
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


def run_charge_completion_tests(_plan):
    """Run the charge timing scenarios on an isolated Predbat instance."""
    from unit_test import create_predbat

    plan = create_predbat()
    tests = (
        test_charge_completion_margins,
        test_charge_completion_fallback,
        test_charge_completion_interruptions,
        test_charge_completion_early_start,
        test_charge_completion_low_power,
        test_charge_completion_replan,
        test_charge_completion_full_overnight,
        test_charge_completion_plan_entry,
    )
    for test in tests:
        test(plan)
        print("{} passed".format(test.__name__))
    return False
