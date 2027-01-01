# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
from tests.test_infra import reset_rates2, reset_inverter


def run_iboost_smart_test(test_name, my_predbat, today=0, max_energy=1, max_power=1, min_length=0, expect_cost=0, expect_kwh=0, expect_time=0):
    failed = False
    print("**** Running Test: {} ****".format(test_name))

    my_predbat.iboost_smart = True
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = today
    my_predbat.iboost_max_energy = max_energy
    my_predbat.iboost_max_power = max_power / 60
    my_predbat.iboost_smart_min_length = min_length

    slots = my_predbat.plan_iboost_smart()
    total_kwh = 0
    total_cost = 0
    total_time = 0
    for slot in slots:
        total_kwh += slot["kwh"]
        total_cost += slot["cost"]
        total_time += slot["end"] - slot["start"]
    if total_time != expect_time:
        print("ERROR: Iboost total time should be {} got {}".format(expect_time, total_time))
        print(slots)
        failed = True
    if total_kwh != expect_kwh:
        print("ERROR: Iboost total kwh should be {} got {}".format(expect_kwh, total_kwh))
        print(slots)
        failed = True
    if total_cost != expect_cost:
        print(slots)
        print("ERROR: Iboost total cost should be {} got {}".format(expect_cost, total_cost))
        failed = True

    my_predbat.iboost_smart = False
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0

    return failed


def run_iboost_smart_average_test(my_predbat):
    """
    Regression test for plan_iboost_smart() averaging the rate across every sub-slot of an
    iboost_smart_min_length window, rather than repeating the rate at the window's start minute (GH#4817)
    """
    failed = False
    reset_inverter(my_predbat)

    orig_minutes_now = my_predbat.minutes_now
    orig_forecast_minutes = my_predbat.forecast_minutes
    my_predbat.minutes_now = 0
    my_predbat.forecast_minutes = 120

    import_rate = 10.0
    export_rate = 5.0
    reset_rates2(my_predbat, import_rate, export_rate)

    my_predbat.iboost_smart = True
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0
    my_predbat.iboost_max_energy = 2
    my_predbat.iboost_max_power = 2 / 60
    my_predbat.iboost_smart_min_length = 60

    slots = my_predbat.plan_iboost_smart()

    total_kwh = 0
    total_cost = 0
    total_time = 0
    for slot in slots:
        total_kwh += slot["kwh"]
        total_cost += slot["cost"]
        total_time += slot["end"] - slot["start"]

    # The first window (minutes 0-60) is half an hour at import_rate and half an hour at import_rate * 2,
    # so its true average is import_rate * 1.5. The bug repeated the rate at the window's start minute
    # (import_rate) for every sub-slot instead, under-pricing the window.
    expect_kwh = 2
    expect_time = 60
    expect_cost = import_rate * 1.5 * expect_kwh

    if total_time != expect_time:
        print("ERROR: Iboost average test total time should be {} got {}".format(expect_time, total_time))
        print(slots)
        failed = True
    if total_kwh != expect_kwh:
        print("ERROR: Iboost average test total kwh should be {} got {}".format(expect_kwh, total_kwh))
        print(slots)
        failed = True
    if total_cost != expect_cost:
        print("ERROR: Iboost average test total cost should be {} got {} (rate averaging across the min-length window is broken)".format(expect_cost, total_cost))
        print(slots)
        failed = True

    my_predbat.iboost_smart = False
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0
    my_predbat.iboost_max_energy = my_predbat.get_arg("iboost_max_energy")
    my_predbat.iboost_max_power = my_predbat.get_arg("iboost_max_power") / (60 * 1000)
    my_predbat.iboost_smart_min_length = my_predbat.get_arg("iboost_smart_min_length")
    my_predbat.minutes_now = orig_minutes_now
    my_predbat.forecast_minutes = orig_forecast_minutes

    return failed


def run_iboost_holiday_pause_tests(my_predbat):
    """
    plan_iboost_smart() makes no slot before iboost_start_minute, the midnight that ends a holiday pause, in the
    smart and the energy rates only modes, and plans the days after it as normal with their whole daily budget
    """
    failed = False
    reset_inverter(my_predbat)

    orig_minutes_now = my_predbat.minutes_now
    orig_forecast_minutes = my_predbat.forecast_minutes
    orig_holiday_days_left = my_predbat.holiday_days_left
    day = 24 * 60

    # Noon today to noon in two days: the second half of today, all of tomorrow and the first half of the day after.
    # Today is cheap and the later days are not, so with no pause the smart mode fills today first
    my_predbat.minutes_now = 12 * 60
    my_predbat.forecast_minutes = 48 * 60
    cheap_rate = 5.0
    normal_rate = 10.0
    reset_rates2(my_predbat, normal_rate, 5.0)
    for minute in range(0, my_predbat.minutes_now + my_predbat.forecast_minutes + day):
        my_predbat.rate_import[minute] = cheap_rate if minute < day else normal_rate

    my_predbat.iboost_max_energy = 2
    my_predbat.iboost_max_power = 1 / 60
    my_predbat.iboost_smart_min_length = 0

    def day_totals(slots):
        """kWh planned in each of the three days of the plan"""
        totals = [0.0, 0.0, 0.0]
        for slot in slots:
            totals[slot["start"] // day] += slot["kwh"]
        return totals

    # name, holiday_days_left, pause switch, iboost_start_minute, iboost_today, expected kWh per day, expected cost
    cases = [
        ("no_holiday", 0, False, 0, 0, [2.0, 2.0, 2.0], 2 * cheap_rate + 4 * normal_rate),
        ("switch_off_holiday_active", 1, False, 0, 0, [2.0, 2.0, 2.0], 2 * cheap_rate + 4 * normal_rate),
        ("switch_on_no_holiday", 0, True, 0, 0, [2.0, 2.0, 2.0], 2 * cheap_rate + 4 * normal_rate),
        ("today_blocked", 1, True, day, 0, [0.0, 2.0, 2.0], 4 * normal_rate),
        ("today_blocked_part_used", 1, True, day, 1.5, [0.0, 2.0, 2.0], 4 * normal_rate),
        ("part_used_no_pause", 0, False, 0, 1.5, [0.5, 2.0, 2.0], 0.5 * cheap_rate + 4 * normal_rate),
        ("ends_inside_plan", 2, True, 2 * day, 0, [0.0, 0.0, 2.0], 2 * normal_rate),
        ("ends_after_plan", 5, True, 5 * day, 0, [0.0, 0.0, 0.0], 0),
    ]
    for smart in [True, False]:
        for name, holiday_days_left, holiday_pause, start_minute, today, expect_totals, expect_cost in cases:
            test_name = "iboost_holiday_{}_{}".format("smart" if smart else "rates", name)
            print("**** Running Test: {} ****".format(test_name))
            my_predbat.iboost_smart = smart
            my_predbat.holiday_days_left = holiday_days_left
            my_predbat.iboost_holiday_pause = holiday_pause
            my_predbat.iboost_start_minute = start_minute
            my_predbat.iboost_today = today

            slots = my_predbat.plan_iboost_smart()
            totals = day_totals(slots)
            cost = sum(slot["cost"] for slot in slots)
            early = [slot for slot in slots if slot["start"] < start_minute]
            if early:
                print("ERROR: {} has slots before the end of the pause at minute {}: {}".format(test_name, start_minute, early))
                failed = True
            if totals != expect_totals:
                print("ERROR: {} kWh per day should be {} got {}".format(test_name, expect_totals, totals))
                print(slots)
                failed = True
            if cost != expect_cost:
                print("ERROR: {} cost should be {} got {}".format(test_name, expect_cost, cost))
                print(slots)
                failed = True
            if start_minute and slots and slots[0]["start"] != start_minute:
                print("ERROR: {} first slot should start as the pause ends at minute {} got {}".format(test_name, start_minute, slots[0]["start"]))
                failed = True
            if my_predbat.iboost_today != today:
                print("ERROR: {} changed iboost_today from {} to {}".format(test_name, today, my_predbat.iboost_today))
                failed = True

    my_predbat.iboost_smart = False
    my_predbat.iboost_today = 0
    my_predbat.iboost_holiday_pause = False
    my_predbat.iboost_start_minute = 0
    my_predbat.holiday_days_left = orig_holiday_days_left
    my_predbat.iboost_max_energy = my_predbat.get_arg("iboost_max_energy")
    my_predbat.iboost_max_power = my_predbat.get_arg("iboost_max_power") / (60 * 1000)
    my_predbat.iboost_smart_min_length = my_predbat.get_arg("iboost_smart_min_length")
    my_predbat.minutes_now = orig_minutes_now
    my_predbat.forecast_minutes = orig_forecast_minutes

    return failed


def run_iboost_smart_tests(my_predbat):
    """
    Test for Iboost smart
    """
    failed = False
    reset_inverter(my_predbat)

    import_rate = 10.0
    export_rate = 5.0
    reset_rates2(my_predbat, import_rate, export_rate)
    my_predbat.low_rates, lowest, highest = my_predbat.rate_scan_window(my_predbat.rate_import, 5, my_predbat.rate_import_cost_threshold, False)

    failed |= run_iboost_smart_test("iboost1", my_predbat, today=0, max_energy=5, max_power=1, min_length=0, expect_cost=import_rate * 5 * 2, expect_kwh=5 * 2, expect_time=5 * 2 * 60)
    failed |= run_iboost_smart_test("iboost2", my_predbat, today=4.9, max_energy=5, max_power=1, min_length=0, expect_cost=import_rate * (0.1 + 5), expect_kwh=(0.1 + 5), expect_time=10 + 5 * 60)
    failed |= run_iboost_smart_test("iboost3", my_predbat, today=4.95, max_energy=5, max_power=1, min_length=0, expect_cost=import_rate * (0.05 + 5), expect_kwh=(0.05 + 5), expect_time=5 + 5 * 60)
    failed |= run_iboost_smart_average_test(my_predbat)
    failed |= run_iboost_holiday_pause_tests(my_predbat)

    return failed
