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
from utils import dp2, in_iboost_slot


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


def run_iboost_smart_duplicate_slots_test(my_predbat):
    """
    Regression test for plan_iboost_smart() booking the same slot more than once when iboost_smart_min_length is
    longer than the plan interval (#6309). The windows then overlap, and the duplicate check tested a variable left
    over from an earlier loop, so it never fired. Each copy counted against iboost_max_energy, but the prediction
    (in_iboost_slot()) applies only the first, so the plan boosted less than the maximum. The slots must stay on the
    plan interval grid when minutes_now is not, or the first window's slots overlap the next window's.
    """
    failed = False
    print("**** Running Test: iboost_duplicate_slots ****")
    reset_inverter(my_predbat)

    orig_minutes_now = my_predbat.minutes_now
    orig_forecast_minutes = my_predbat.forecast_minutes
    orig_rate_import = my_predbat.rate_import
    orig_rate_export = my_predbat.rate_export
    my_predbat.forecast_minutes = 6 * 60

    # A flat rate, so every window costs the same and they are taken in time order, overlapping
    import_rate = 10.0
    my_predbat.rate_import = {minute: import_rate for minute in range(0, 48 * 60)}
    my_predbat.rate_export = {minute: 0 for minute in range(0, 48 * 60)}

    # The rate and gas gates are pinned open, so no earlier test's settings can stop a slot being booked
    orig_gates = {key: getattr(my_predbat, key) for key in ["iboost_rate_threshold", "iboost_rate_threshold_export", "iboost_gas", "iboost_gas_export", "iboost_smart"]}
    my_predbat.iboost_rate_threshold = 9999
    my_predbat.iboost_rate_threshold_export = 9999
    my_predbat.iboost_gas = False
    my_predbat.iboost_gas_export = False
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0
    my_predbat.iboost_max_energy = 3
    my_predbat.iboost_max_power = 1 / 60

    try:
        # minutes_now is wall-clock time, so usually not on the plan interval grid: 605 is 5 minutes past one.
        # From 1430 the plan crosses midnight, so day 0 has only 10 minutes (1/6 kWh) and day 1 its full 3 kWh
        for smart in [True, False]:
            for minutes_now, expect_kwh in [(0, 3), (605, 3), (1430, 3.167)]:
                for min_length in [0, 60, 120]:
                    my_predbat.iboost_smart = smart
                    my_predbat.minutes_now = minutes_now
                    my_predbat.iboost_smart_min_length = min_length
                    slots = my_predbat.plan_iboost_smart()
                    label = "smart {} minutes_now {} min_length {}".format(smart, minutes_now, min_length)
                    planned_kwh = round(sum(slot["kwh"] for slot in slots), 3)
                    # The energy the prediction applies, minute by minute
                    applied_kwh = round(sum(in_iboost_slot(minute, slots) for minute in range(minutes_now, minutes_now + my_predbat.forecast_minutes)) / 60, 3)
                    booked = [minute for slot in slots for minute in range(slot["start"], slot["end"])]
                    if len(booked) != len(set(booked)):
                        print("ERROR: iboost_duplicate_slots {}: a minute was booked more than once: {}".format(label, slots))
                        failed = True
                    if any(slot["start"] < minutes_now for slot in slots):
                        print("ERROR: iboost_duplicate_slots {}: a slot starts before now: {}".format(label, slots))
                        failed = True
                    if planned_kwh != expect_kwh or applied_kwh != expect_kwh:
                        print("ERROR: iboost_duplicate_slots {}: expected {} kWh planned and applied, got {} planned and {} applied: {}".format(label, expect_kwh, planned_kwh, applied_kwh, slots))
                        failed = True
    finally:
        for key, value in orig_gates.items():
            setattr(my_predbat, key, value)
        my_predbat.iboost_slots = []
        my_predbat.iboost_today = 0
        my_predbat.iboost_max_energy = my_predbat.get_arg("iboost_max_energy")
        my_predbat.iboost_max_power = my_predbat.get_arg("iboost_max_power") / (60 * 1000)
        my_predbat.iboost_smart_min_length = my_predbat.get_arg("iboost_smart_min_length")
        my_predbat.minutes_now = orig_minutes_now
        my_predbat.forecast_minutes = orig_forecast_minutes
        my_predbat.rate_import = orig_rate_import
        my_predbat.rate_export = orig_rate_export

    return failed


def run_iboost_smart_min_length_5_test(my_predbat):
    """
    iboost_smart_min_length can go down to 5 minutes for 5-minute plan slots (5-minute wholesale pricing such as
    Amber, with a resistive element that can run in short bursts), and is still rounded up to the plan interval
    """
    failed = False
    print("**** Running Test: iboost_min_length_5 ****")

    from config import CONFIG_ITEMS

    item = [entry for entry in CONFIG_ITEMS if entry["name"] == "iboost_smart_min_length"][0]
    if item["min"] > 5 or 5 % item["step"] != 0 or 30 % item["step"] != 0:
        print("ERROR: iboost_smart_min_length must allow 5 minutes and multiples of 30, got min {} step {}".format(item["min"], item["step"]))
        failed = True

    reset_inverter(my_predbat)
    orig_minutes_now = my_predbat.minutes_now
    orig_forecast_minutes = my_predbat.forecast_minutes
    orig_plan_interval = my_predbat.plan_interval_minutes

    import_rate = 10.0
    export_rate = 5.0
    reset_rates2(my_predbat, import_rate, export_rate)

    # minutes_now is wall-clock time, so usually off the plan interval grid: 607 is 10:07
    for plan_interval, expect_min_slot, minutes_now in [(5, 5, 0), (30, 30, 0), (5, 5, 607), (30, 30, 607)]:
        label = "{} minute slots, minutes_now {}".format(plan_interval, minutes_now)
        my_predbat.plan_interval_minutes = plan_interval
        my_predbat.minutes_now = minutes_now
        my_predbat.forecast_minutes = 12 * 60
        my_predbat.iboost_smart = True
        my_predbat.iboost_slots = []
        my_predbat.iboost_today = 0
        my_predbat.iboost_max_energy = 1
        my_predbat.iboost_max_power = 3 / 60
        my_predbat.iboost_smart_min_length = 5

        slots = sorted(my_predbat.plan_iboost_smart(), key=lambda slot: slot["start"])
        total_kwh = dp2(sum(slot["kwh"] for slot in slots))
        booked = [minute for slot in slots for minute in range(slot["start"], slot["end"])]
        lengths = [slot["end"] - slot["start"] for slot in slots]

        # 1 kWh at 3 kW is 20 minutes: four 5-minute slots, or one 30-minute slot cut to 20 minutes
        if total_kwh != 1:
            print("ERROR: iboost min length 5 with {} should plan 1 kWh got {}".format(label, total_kwh))
            print(slots)
            failed = True
        if len(set(booked)) != len(booked):
            print("ERROR: iboost min length 5 with {} booked a minute twice".format(label))
            print(slots)
            failed = True
        if max(lengths) != min(expect_min_slot, 20):
            print("ERROR: iboost min length 5 with {} should book slots of up to {} minutes got {}".format(label, min(expect_min_slot, 20), lengths))
            print(slots)
            failed = True
        # The first slot starts now and runs to the next grid point (607-610 is 3 minutes); every later slot starts on
        # the plan interval grid, and no slot runs past the end of its plan interval
        if slots and slots[0]["start"] != minutes_now:
            print("ERROR: iboost min length 5 with {} should start the first slot now got {}".format(label, slots))
            failed = True
        for slot in slots:
            grid_start = slot["start"] - slot["start"] % plan_interval
            if slot is not slots[0] and slot["start"] != grid_start:
                print("ERROR: iboost min length 5 with {} booked a slot off the plan interval grid: {}".format(label, slot))
                failed = True
            if slot["end"] > grid_start + plan_interval:
                print("ERROR: iboost min length 5 with {} booked a slot past the end of its plan interval: {}".format(label, slot))
                failed = True

    my_predbat.iboost_smart = False
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0
    my_predbat.iboost_max_energy = my_predbat.get_arg("iboost_max_energy")
    my_predbat.iboost_max_power = my_predbat.get_arg("iboost_max_power") / (60 * 1000)
    my_predbat.iboost_smart_min_length = my_predbat.get_arg("iboost_smart_min_length")
    my_predbat.plan_interval_minutes = orig_plan_interval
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
    failed |= run_iboost_smart_duplicate_slots_test(my_predbat)
    failed |= run_iboost_smart_min_length_5_test(my_predbat)

    return failed
