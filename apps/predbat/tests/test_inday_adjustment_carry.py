# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
The in-day load adjustment must carry across midnight rather than being reset to 1.0.

load_today_comparison() already seeds tomorrow's factor from today's final value with full weight
for the first three hours of the day (the yesterday_adjustment blend in output.py), so a plan that
assumes 1.0 past midnight contradicts what Predbat itself will do a few hours later - which is what
oversizes the overnight charge.
"""

from const import PREDICT_STEP
from tests.test_infra import reset_inverter, reset_rates
from tests.test_single_debug import rebuild_load_pv_models

MINUTES_DAY = 24 * 60


def expected_carry(minute_absolute, scale_today):
    """The factor a slot should see: today in full, tomorrow decaying on the yesterday_weight curve, then 1.0."""
    day_offset = minute_absolute // MINUTES_DAY
    if day_offset == 0:
        return scale_today
    if day_offset > 1:
        return 1.0
    tod = minute_absolute % MINUTES_DAY
    weight = 1.0 if tod < 180 else (MINUTES_DAY - tod) / MINUTES_DAY
    return 1.0 + (scale_today - 1.0) * weight


def measure_factor(my_predbat, minutes_now, scale_today, minute, carry=0.0):
    """Run step_data_history over a flat 1.0 kWh/minute series and recover the factor applied at a slot."""
    flat = {i: 1.0 for i in range(0, 4 * MINUTES_DAY)}
    values = my_predbat.step_data_history(flat, minutes_now, forward=True, scale_today=scale_today, scale_fixed=1.0, scale_today_carry=carry)
    return values[minute] / float(PREDICT_STEP)


def _test_carried_part_fades_today(my_predbat):
    """
    The part of today's factor that came from yesterday fades through the rest of today, on the weight each slot will
    really have when it arrives, instead of applying to every slot as strongly as it does now.
    """
    print("Test 7: the part carried from yesterday fades through today")
    failed = False
    # minutes_now, factor now, carry (yesterday's final factor less 1), slot from midnight today, expected factor
    cases = [
        (60, 1.4, 0.4, 60, 1.4),
        (60, 1.4, 0.4, 20 * 60, 1.0667),
        (720, 1.25, 0.4, 720, 1.25),
        (720, 1.25, 0.4, 18 * 60, 1.15),
        (720, 1.25, 0.4, 23 * 60 + 55, 1.0514),
        # A very high yesterday and a very low today: 0.5 - 0.4965 would leave almost no load
        (720, 0.5, 1.0, 23 * 60 + 55, 0.5),
        # A very low yesterday and a very high today: 2.0 + 0.2483 would pass the 2x limit
        (720, 2.0, -0.5, 23 * 60 + 55, 2.0),
        # Tomorrow and later follow the factor now, whatever part of it was carried
        (720, 1.25, 0.4, MINUTES_DAY + 360, expected_carry(MINUTES_DAY + 360, 1.25)),
        (720, 1.25, 0.4, 2 * MINUTES_DAY + 600, 1.0),
    ]
    for minutes_now, scale_today, carry, minute_absolute, want in cases:
        factor = measure_factor(my_predbat, minutes_now, scale_today, minute_absolute - minutes_now, carry=carry)
        if abs(factor - want) > 1e-3:
            print("ERROR: now {} scale {} carry {} slot {} factor {:.4f} != expected {:.4f}".format(minutes_now, scale_today, carry, minute_absolute, factor, want))
            failed = True

    # With nothing carried the result is identical, including a factor outside the 0.5 - 2.0 limits
    flat = {i: 1.0 for i in range(0, 4 * MINUTES_DAY)}
    for scale_today in (0.7, 2.5):
        without = my_predbat.step_data_history(flat, 720, forward=True, scale_today=scale_today)
        if my_predbat.step_data_history(flat, 720, forward=True, scale_today=scale_today, scale_today_carry=0.0) != without:
            print("ERROR: a carry of 0 changed the result for a factor of {}".format(scale_today))
            failed = True
    if not failed:
        print("The carried part fades through today and nothing else moves")
    return failed


def _test_plan_uses_faded_factor(my_predbat):
    """All three load scenarios the plan is built from fade the carried part, and a debug replay rebuilds them the same way."""
    print("Test 8: the plan's load scenarios fade the carried part")
    failed = False
    names = ["load_minutes", "load_minutes_age", "load_forecast_only", "load_forecast", "days_previous", "days_previous_weight", "load_inday_adjustment", "load_inday_carry", "minutes_now"]
    names += ["load_scaling_dynamic", "manual_load_adjust", "dynamic_load_baseline", "house_load_additional_forecast_adjust"]
    saved = {name: getattr(my_predbat, name) for name in names}
    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10, 5)
        my_predbat.minutes_now = 60
        my_predbat.load_forecast_only = False
        my_predbat.load_forecast = {}
        my_predbat.load_minutes = {minute: (3000 - minute) * 0.2 for minute in range(0, 3001)}
        my_predbat.load_minutes_age = 1
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.dynamic_load_baseline = {}
        my_predbat.house_load_additional_forecast_adjust = {}
        my_predbat.load_inday_adjustment = 1.4
        my_predbat.load_inday_carry = 0.4
        my_predbat.calculate_plan(recompute=True)
        models = [("plan " + name, getattr(my_predbat, name)) for name in ("load_minutes_step", "load_minutes_step10", "load_minutes_step90")]
        # A debug replay rebuilds the first two itself and has to match the plan
        rebuild_load_pv_models(my_predbat)
        models += [("replayed " + name, getattr(my_predbat, name)) for name in ("load_minutes_step", "load_minutes_step10")]
        for name, steps in models:
            ratio = steps[20 * 60 - 60] / steps[0]
            # 1.0667 at 20:00 against 1.4 at 01:00
            if abs(ratio - 1.0667 / 1.4) > 0.002:
                print("ERROR: {} at 20:00 is {:.4f} of its 01:00 value, expected {:.4f}".format(name, ratio, 1.0667 / 1.4))
                failed = True
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    if not failed:
        print("All three load scenarios use the faded factor")
    return failed


def test_inday_adjustment_carry(my_predbat):
    """
    Test that step_data_history carries the in-day adjustment over midnight on the same decay curve
    load_today_comparison will use tomorrow, instead of resetting it to 1.0.
    """
    print("**** Running inday_adjustment_carry tests ****")
    failed = False

    original_forecast_minutes = my_predbat.forecast_minutes
    original_plan_interval = my_predbat.plan_interval_minutes
    original_minutes_now = my_predbat.minutes_now
    my_predbat.forecast_minutes = 3 * MINUTES_DAY
    my_predbat.plan_interval_minutes = 30
    my_predbat.minutes_now = 0
    scale_today = 0.7

    # ---------------------------------------------------------------
    # Test 1: today keeps the full adjustment
    # ---------------------------------------------------------------
    print("Test 1: today unchanged")
    factor = measure_factor(my_predbat, 0, scale_today, 1200)
    if abs(factor - scale_today) > 1e-4:
        print("ERROR: today's slot factor {:.4f} != {:.4f}".format(factor, scale_today))
        failed = True
    else:
        print("Today keeps the full in-day adjustment ({:.4f})".format(factor))

    # ---------------------------------------------------------------
    # Test 2: the adjustment survives midnight and is continuous across it
    # ---------------------------------------------------------------
    print("Test 2: continuous across midnight")
    before = measure_factor(my_predbat, 0, scale_today, MINUTES_DAY - PREDICT_STEP)
    after = measure_factor(my_predbat, 0, scale_today, MINUTES_DAY + PREDICT_STEP)
    if abs(after - 1.0) < 1e-6:
        print("ERROR: the in-day adjustment was reset to 1.0 immediately after midnight")
        failed = True
    elif abs(before - after) > 1e-3:
        print("ERROR: discontinuity across midnight, {:.4f} -> {:.4f}".format(before, after))
        failed = True
    else:
        print("Adjustment carries continuously across midnight ({:.4f} -> {:.4f})".format(before, after))

    # ---------------------------------------------------------------
    # Test 3: full weight through the overnight charge window, then decaying
    # ---------------------------------------------------------------
    print("Test 3: decay curve over tomorrow")
    for minute in (MINUTES_DAY, MINUTES_DAY + 120, MINUTES_DAY + 360, MINUTES_DAY + 720, MINUTES_DAY + 1200):
        factor = measure_factor(my_predbat, 0, scale_today, minute)
        want = expected_carry(minute, scale_today)
        if abs(factor - want) > 1e-3:
            print("ERROR: minute {} factor {:.4f} != expected {:.4f}".format(minute, factor, want))
            failed = True
    if not failed:
        overnight = measure_factor(my_predbat, 0, scale_today, MINUTES_DAY + 120)
        midday = measure_factor(my_predbat, 0, scale_today, MINUTES_DAY + 720)
        print("Tomorrow decays on the yesterday_weight curve (02:00 {:.4f}, 12:00 {:.4f})".format(overnight, midday))

    # ---------------------------------------------------------------
    # Test 4: the day after tomorrow is back to neutral
    # ---------------------------------------------------------------
    print("Test 4: day two is neutral")
    factor = measure_factor(my_predbat, 0, scale_today, 2 * MINUTES_DAY + 600)
    if abs(factor - 1.0) > 1e-4:
        print("ERROR: day-two factor {:.4f} != 1.0".format(factor))
        failed = True
    else:
        print("Day after tomorrow returns to a neutral factor")

    # ---------------------------------------------------------------
    # Test 5: the same curve applies when the plan starts mid-day
    # ---------------------------------------------------------------
    print("Test 5: mid-day plan start")
    minutes_now = 900  # 15:00
    my_predbat.forecast_minutes = 2 * MINUTES_DAY
    for minute in (0, 300, MINUTES_DAY - minutes_now, MINUTES_DAY - minutes_now + 300):
        factor = measure_factor(my_predbat, minutes_now, scale_today, minute)
        want = expected_carry(minute + minutes_now, scale_today)
        if abs(factor - want) > 1e-3:
            print("ERROR: mid-day start minute {} (absolute {}) factor {:.4f} != expected {:.4f}".format(minute, minute + minutes_now, factor, want))
            failed = True
    if not failed:
        print("Mid-day plan start follows the same absolute-time curve")

    # ---------------------------------------------------------------
    # Test 6: an adjustment of 1.0 leaves every slot untouched
    # ---------------------------------------------------------------
    print("Test 6: neutral adjustment is a no-op")
    my_predbat.forecast_minutes = 3 * MINUTES_DAY
    for minute in (600, MINUTES_DAY + 600, 2 * MINUTES_DAY + 600):
        factor = measure_factor(my_predbat, 0, 1.0, minute)
        if abs(factor - 1.0) > 1e-6:
            print("ERROR: neutral adjustment changed minute {} to {:.4f}".format(minute, factor))
            failed = True
    if not failed:
        print("A neutral in-day adjustment leaves the whole horizon untouched")

    failed |= _test_carried_part_fades_today(my_predbat)
    failed |= _test_plan_uses_faded_factor(my_predbat)

    my_predbat.forecast_minutes = original_forecast_minutes
    my_predbat.plan_interval_minutes = original_plan_interval
    my_predbat.minutes_now = original_minutes_now

    return failed
