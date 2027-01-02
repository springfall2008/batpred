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
from utils import in_iboost_slot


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


def run_iboost_smart_remainder_test(my_predbat):
    """
    Regression test for plan_iboost_smart() booking what is left of iboost_max_energy as a run of its own, shorter
    than iboost_smart_min_length, wherever its window ranked (#6528). The maximum rarely divides into whole slots:
    4 kWh at 3 kW is 80 minutes, two 30 minute slots and 20 minutes over. The plan takes the cheapest way to place
    the remainder without a short run: book the window it did not fit and trim a run, or join a neighbouring slot,
    or run alone if the minimum allows. With none possible it is dropped. A maximum smaller than a window still runs.
    The gas gates can fail partway through a window: what is left of the window must not be a short run either.
    """
    failed = False
    print("**** Running Test: iboost_smart_remainder ****")
    reset_inverter(my_predbat)

    keys = ["minutes_now", "forecast_minutes", "plan_interval_minutes", "rate_import", "rate_export", "iboost_rate_threshold", "iboost_rate_threshold_export", "iboost_gas", "iboost_gas_export", "iboost_gas_scale", "rate_gas", "iboost_smart"]
    orig = {key: getattr(my_predbat, key) for key in keys}
    my_predbat.rate_export = {minute: 10.0 for minute in range(0, 48 * 60)}
    my_predbat.iboost_rate_threshold_export = 9999
    my_predbat.iboost_gas_scale = 1.0
    # Gas is 14p until 23:00 then 5p: with 10p electricity only the first slot of the 22:30-23:30 window passes its gate
    my_predbat.rate_gas = {minute: 14.0 if minute < 1380 else 5.0 for minute in range(0, 48 * 60)}
    my_predbat.iboost_smart = True
    my_predbat.iboost_slots = []
    my_predbat.iboost_today = 0
    my_predbat.iboost_max_power = 3 / 60

    # 00:00-01:00 is the cheapest hour, 05:00-05:30 the next cheapest slot, 01:00-01:30 is dear and the rest 20p
    hour_then_slot = {(0, 60): 5.0, (300, 330): 6.0, (60, 90): 25.0}
    # One cheap slot with a cheaper and a dearer neighbour; the next cheapest slot is too short to trim
    two_neighbours = {(120, 150): 5.0, (90, 120): 9.0, (150, 180): 12.0, (400, 430): 7.0}
    # One cheap slot with a dear neighbour after it and none before
    slot_then_slot = {(0, 30): 5.0, (300, 330): 6.0, (30, 60): 25.0}

    # A cheap hour, a slot over the threshold after it, then another cheap slot
    gap_after_hour = {(0, 60): 5.0, (60, 90): 50.0, (90, 120): 5.0}

    # The cheapest hour is dearer in its first half, so a trim comes off its start
    dear_start = {(0, 30): 6.0, (30, 60): 5.0, (300, 330): 7.0}

    # 10p from 22:30 and from 22:00, for the gas gates
    last_slot = {(1350, 1440): 10.0}
    last_hour = {(1320, 1440): 10.0}
    # Only the first slot of the 22:30 window passes, next to a cheaper run, and the 22:00 window is too dear on average
    after_run = {(1290, 1320): 0.0, (1320, 1350): 25.0, (1350, 1380): 10.0, (1380, 1410): 16.0}

    # (label, plan interval, rates, maximum kWh, min length, import rate threshold, expected runs, expected kWh, used today, smart),
    # then optionally (minutes now, gas gate on import, gas gate on export)
    cases = [
        ("books the cheaper free window and trims a run", 30, hour_then_slot, 4, 30, 9999, [(0, 50), (300, 330)], 4.0, 0, True),
        ("the #6528 settings: 15 minute slots, 30 minute minimum", 15, hour_then_slot, 4, 30, 9999, [(0, 50), (300, 330)], 4.0, 0, True),
        ("runs alone when the minimum allows", 30, hour_then_slot, 4, 0, 9999, [(0, 60), (300, 320)], 4.0, 0, True),
        ("trims when the neighbour is over the threshold", 30, hour_then_slot, 4, 30, 10, [(0, 50), (300, 330)], 4.0, 0, True),
        ("joins the cheaper of two neighbours", 30, two_neighbours, 2, 30, 9999, [(110, 150)], 2.0, 0, True),
        ("dropped when no choice keeps the minimum", 30, slot_then_slot, 2, 30, 10, [(0, 30)], 1.5, 0, True),
        ("a maximum smaller than a window still runs", 30, hour_then_slot, 2, 60, 9999, [(0, 40)], 2.0, 0, True),
        ("energy used today leaves less than a window: dropped, not a short run", 15, hour_then_slot, 3.6, 30, 9999, [], 0, 2.4, True),
        ("energy used today: the leftover is placed as usual", 15, hour_then_slot, 4.6, 30, 9999, [(0, 50), (300, 330)], 4.0, 0.6, True),
        ("without smart the earliest choice is taken", 30, hour_then_slot, 4, 30, 9999, [(0, 80)], 4.0, 0, False),
        ("without smart a leftover that keeps no minimum is dropped", 30, gap_after_hour, 3.5, 30, 10, [(0, 60)], 3.0, 0, False),
        ("trims the start of a run when that is dearer", 30, dear_start, 4, 30, 9999, [(10, 60), (300, 330)], 4.0, 0, True),
        ("a trim longer than a slot removes it from the end of the run", 15, hour_then_slot, 3.25, 30, 9999, [(0, 35), (300, 330)], 3.25, 0, True),
        ("a trim longer than a slot removes it from the start of the run", 15, dear_start, 3.25, 30, 9999, [(25, 60), (300, 330)], 3.25, 0, True),
        ("a trim that is not whole 5 minutes still meets the maximum", 30, hour_then_slot, 4.1, 30, 9999, [(0, 55), (300, 330)], 4.1, 0, True),
        ("what the trim leaves empties a one minute slot", 30, dear_start, 2.95, 30, 9999, [(30, 60), (300, 330)], 2.95, 0, True, 24, False, False),
        ("gas gate fails partway: no short run", 30, last_slot, 10, 60, 9999, [], 0, 0, True, 0, True, False),
        ("gas gate fails partway, smart off: no short run", 30, last_slot, 10, 60, 9999, [], 0, 0, False, 0, True, False),
        ("gas gate on export fails partway: no short run", 30, last_slot, 10, 60, 10, [], 0, 0, True, 0, False, True),
        ("gas gate fails partway: the whole windows before it are booked", 30, last_hour, 10, 60, 9999, [(1320, 1380)], 3.0, 0, True, 0, True, False),
        ("gas gate fails partway: a run of the minimum is booked", 30, last_slot, 10, 30, 9999, [(1350, 1380)], 1.5, 0, True, 0, True, False),
        ("gas gate fails partway: a short part joins a run already booked", 30, after_run, 10, 60, 9999, [(1260, 1380)], 6.0, 0, True, 0, True, False),
        ("gas gate fails partway: a maximum that fits still runs", 30, last_slot, 1.5, 60, 9999, [(1350, 1380)], 1.5, 0, True, 0, True, False),
        ("gas gate fails partway: a run under way is left to finish", 30, last_hour, 10, 60, 9999, [(1355, 1380)], 1.25, 0, True, 1355, True, False),
    ]
    try:
        for label, interval, rates, max_energy, min_length, threshold, expect_runs, expect_kwh, used_today, smart, *gas in cases:
            minutes_now, gas_import, gas_export = gas or (0, False, False)
            my_predbat.minutes_now = minutes_now
            my_predbat.forecast_minutes = 24 * 60 - minutes_now
            my_predbat.iboost_gas = gas_import
            my_predbat.iboost_gas_export = gas_export
            my_predbat.iboost_today = used_today
            my_predbat.iboost_smart = smart
            my_predbat.plan_interval_minutes = interval
            my_predbat.rate_import = {minute: 20.0 for minute in range(0, 48 * 60)}
            for (start, end), rate in rates.items():
                for minute in range(start, end):
                    my_predbat.rate_import[minute] = rate
            my_predbat.iboost_max_energy = max_energy
            my_predbat.iboost_smart_min_length = min_length
            my_predbat.iboost_rate_threshold = threshold
            slots = my_predbat.plan_iboost_smart()
            runs = []
            for slot in slots:
                if runs and runs[-1][1] == slot["start"]:
                    runs[-1] = (runs[-1][0], slot["end"])
                else:
                    runs.append((slot["start"], slot["end"]))
            kwh = round(sum(slot["kwh"] for slot in slots), 3)
            if runs != expect_runs or kwh != expect_kwh:
                print("ERROR: iboost_smart_remainder {}: expected runs {} and {} kWh, got {} and {} kWh: {}".format(label, expect_runs, expect_kwh, runs, kwh, slots))
                failed = True
    finally:
        for key, value in orig.items():
            setattr(my_predbat, key, value)
        my_predbat.iboost_slots = []
        my_predbat.iboost_today = 0
        my_predbat.iboost_max_energy = my_predbat.get_arg("iboost_max_energy")
        my_predbat.iboost_max_power = my_predbat.get_arg("iboost_max_power") / (60 * 1000)
        my_predbat.iboost_smart_min_length = my_predbat.get_arg("iboost_smart_min_length")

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
    failed |= run_iboost_smart_remainder_test(my_predbat)

    return failed
