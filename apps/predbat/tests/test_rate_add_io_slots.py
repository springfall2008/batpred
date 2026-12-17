# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import json
from datetime import datetime, timedelta, timezone
from tests.test_infra import reset_rates
from const import REPEAT_FULL_LOG_SECONDS
from utils import RepeatLogGate


def run_rate_add_io_slots_test(testname, my_predbat, slots, octopus_slot_low_rate, octopus_slot_max, expected_rates, expected_slots_per_day=None):
    """
    Run a single test for rate_add_io_slots
    """
    failed = False
    print("**** Running Test: rate_add_io_slots {} ****".format(testname))

    # Setup
    my_predbat.args["octopus_slot_low_rate"] = octopus_slot_low_rate
    my_predbat.args["octopus_slot_max"] = octopus_slot_max

    # Create a fresh rates dict with default values (10p/kWh)
    # Extend to cover 3 days to handle multi-day tests
    rates = {}
    for minute in range(-96 * 60, max(my_predbat.forecast_minutes, 3 * 24 * 60)):
        rates[minute] = 10.0

    # Run the function
    result_rates = my_predbat.rate_add_io_slots(0, rates, slots)

    # Check that expected rates were applied
    for minute, expected_rate in expected_rates.items():
        actual_rate = result_rates.get(minute, None)
        if actual_rate != expected_rate:
            print("ERROR: Minute {} should have rate {} but got {}".format(minute, expected_rate, actual_rate))
            failed = True

    return failed


def run_rate_add_io_flag_case(testname, my_predbat, slots, octopus_slot_low_rate, octopus_slot_max, flagged, unflagged, night=None, car_cancelled=False, feed_flags=None, night_rate=None):
    """
    Run rate_add_io_slots over a 10p day with an optional fixed off-peak window at rate_min_base, and
    check which minutes end up in io_adjusted.

    night is a (start, end) minute range already priced at rate_min_base by the tariff (or at
    night_rate when given); feed_flags are io_adjusted markers the rate feed set before the overlay ran.
    """
    print("**** Running Test: rate_add_io_slots io_adjusted {} ****".format(testname))
    failed = False
    my_predbat.args["octopus_slot_low_rate"] = octopus_slot_low_rate
    my_predbat.args["octopus_slot_max"] = octopus_slot_max

    rates = {}
    for minute in range(-96 * 60, max(my_predbat.forecast_minutes, 3 * 24 * 60)):
        rates[minute] = 10.0
    if night:
        for minute in range(night[0], night[1]):
            rates[minute] = my_predbat.rate_min_base if night_rate is None else night_rate

    my_predbat.io_adjusted = dict(feed_flags or {})
    my_predbat.dynamic_load_car_effective = {0: car_cancelled}
    my_predbat.rate_add_io_slots(0, rates, slots)

    for minute in flagged:
        if not my_predbat.io_adjusted.get(minute, False):
            print("ERROR: {}: minute {} should be flagged io_adjusted but is not".format(testname, minute))
            failed = True
    for minute in unflagged:
        if my_predbat.io_adjusted.get(minute, False):
            print("ERROR: {}: minute {} should not be flagged io_adjusted but is".format(testname, minute))
            failed = True
    if night_rate is not None:
        # An off-peak minute the dispatch did not lower keeps its own tariff rate, neither rounded nor raised
        for minute in range(night[0], night[1]):
            if rates[minute] != night_rate:
                print("ERROR: {}: off-peak minute {} should keep its tariff rate {} but is {}".format(testname, minute, night_rate, rates[minute]))
                failed = True
                break
    return failed


def run_rate_add_io_slots_flag_tests(my_predbat, midnight_utc, time_format):
    """
    rate_add_io_slots() marks the minutes a dispatch made cheaper in io_adjusted, the way the Octopus
    Energy integration's rate feed marks them with is_intelligent_adjusted: only a rate the dispatch
    actually lowered, so minutes already off-peak by tariff, over the daily cap, left at their rate
    by octopus_slot_low_rate off, or withheld from a cancelled car stay unmarked. Without the marker
    the PV10 "slot goes away" re-pricing never sees these dispatches.
    """
    failed = False
    saved_io_adjusted = my_predbat.io_adjusted
    saved_effective = my_predbat.dynamic_load_car_effective
    try:
        # Dispatch 21:30-01:00 running on into a fixed 23:30-05:30 off-peak window: only the
        # dispatch-only part before 23:30 was lowered by the dispatch
        start = midnight_utc + timedelta(hours=21, minutes=30)
        end = midnight_utc + timedelta(hours=25)
        slots = [{"start": start.strftime(time_format), "end": end.strftime(time_format), "charge_in_kwh": 20.0, "source": "smart-charge", "location": "AT_HOME"}]
        failed |= run_rate_add_io_flag_case("flag_dispatch_only_minutes", my_predbat, slots, True, 12, flagged=range(1290, 1410), unflagged=range(1410, 1500), night=(1410, 1770))

        # The tariff feed is not rounded but rate_min_base is (5.2314p vs 5.23p): the fixed window is
        # still off-peak by tariff, not lowered by the dispatch, so it stays unmarked (#5392)
        failed |= run_rate_add_io_flag_case("flag_unrounded_night_unmarked", my_predbat, slots, True, 12, flagged=range(1290, 1410), unflagged=range(1410, 1500), night=(1410, 1770), night_rate=my_predbat.rate_min_base + 0.0014)

        # The same either side of a half-penny boundary, where rounding both sides would still differ
        failed |= run_rate_add_io_flag_case("flag_half_penny_night_unmarked", my_predbat, slots, True, 12, flagged=range(1290, 1410), unflagged=range(1410, 1500), night=(1410, 1770), night_rate=my_predbat.rate_min_base + 0.0051)

        # A tariff rate just below rate_min_base (its minimum rounded up) is not raised to it
        failed |= run_rate_add_io_flag_case("flag_rounded_up_night_not_raised", my_predbat, slots, True, 12, flagged=range(1290, 1410), unflagged=range(1410, 1500), night=(1410, 1770), night_rate=my_predbat.rate_min_base - 0.0036)

        # Rate feed markers set before the overlay are kept
        failed |= run_rate_add_io_flag_case("flag_keeps_feed_markers", my_predbat, slots, True, 12, flagged=[3000, 3001], unflagged=[], night=(1410, 1770), feed_flags={3000: True, 3001: True})

        # Over the daily cap: the first two blocks are lowered and marked, the rest stay at the day rate
        start = midnight_utc + timedelta(hours=14)
        end = start + timedelta(hours=3)
        slots = [{"start": start.strftime(time_format), "end": end.strftime(time_format), "charge_in_kwh": 20.0, "source": "smart-charge", "location": "AT_HOME"}]
        failed |= run_rate_add_io_flag_case("flag_over_cap_unmarked", my_predbat, slots, True, 2, flagged=range(840, 900), unflagged=range(900, 1020))

        # octopus_slot_low_rate off: the dispatch keeps the tariff rate, nothing was lowered
        failed |= run_rate_add_io_flag_case("flag_low_rate_off_unmarked", my_predbat, slots, False, 12, flagged=[], unflagged=range(840, 1020))

        # Cancelled car: its future dispatch minutes are not given the cheap rate, so not marked
        failed |= run_rate_add_io_flag_case("flag_cancelled_car_unmarked", my_predbat, slots, True, 12, flagged=[], unflagged=range(840, 1020), car_cancelled=True)
    finally:
        my_predbat.io_adjusted = saved_io_adjusted
        my_predbat.dynamic_load_car_effective = saved_effective
    return failed


def run_rate_add_io_slots_tests(my_predbat):
    """
    Test for rate_add_io_slots - the function that adds Octopus Intelligent slots to rates
    and enforces the 6-hour (12 x 30-min slot) daily limit

    Every case overwrites the octopus_slot_* args and, now that the overlay marks the minutes it
    lowers, adds to io_adjusted. All tests share one PredBat fixture, so start from a clean
    io_adjusted and put everything back afterwards (#5079).
    """
    saved_args = {key: my_predbat.args[key] for key in ("octopus_slot_low_rate", "octopus_slot_max") if key in my_predbat.args}
    saved_io_adjusted = my_predbat.io_adjusted
    saved_effective = my_predbat.dynamic_load_car_effective
    saved_slot_log = my_predbat.io_slot_log_gate
    original_forecast_minutes = my_predbat.forecast_minutes
    saved_octopus_slots = my_predbat.octopus_slots
    my_predbat.io_adjusted = {}
    # The cap is shared with the other cars' dispatches (#5215), so none left by an earlier test may count here
    my_predbat.octopus_slots = [[] for _ in range(len(saved_octopus_slots))]
    try:
        failed = run_rate_add_io_slots_cases(my_predbat)
    finally:
        for key in ("octopus_slot_low_rate", "octopus_slot_max"):
            if key in saved_args:
                my_predbat.args[key] = saved_args[key]
            else:
                my_predbat.args.pop(key, None)
        my_predbat.io_adjusted = saved_io_adjusted
        my_predbat.dynamic_load_car_effective = saved_effective
        my_predbat.io_slot_log_gate = saved_slot_log
        my_predbat.forecast_minutes = original_forecast_minutes
        my_predbat.octopus_slots = saved_octopus_slots

    if failed:
        print("\n**** rate_add_io_slots tests: FAILED ****")
    else:
        print("\n**** rate_add_io_slots tests: PASSED ****")

    return failed


def run_rate_add_io_slots_cases(my_predbat):
    """Run every rate_add_io_slots case; run_rate_add_io_slots_tests() owns the fixture state."""
    failed = 0

    TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
    now_utc = my_predbat.now_utc
    now_utc = now_utc.replace(minute=0, second=0, microsecond=0, hour=10)
    my_predbat.minutes_now = int((now_utc - my_predbat.midnight_utc).total_seconds() / 60)
    midnight_utc = my_predbat.midnight_utc

    # Extend forecast_minutes for multi-day tests
    my_predbat.forecast_minutes = 3 * 24 * 60  # 3 days

    reset_rates(my_predbat, 10, 5)
    my_predbat.rate_min = 4
    my_predbat.rate_min_base = 4

    # Test 1: Simple single slot within limit
    print("\n**** Test 1: Single 30-min slot ****")
    slot_start = midnight_utc + timedelta(hours=2)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]

    expected_rates = {}
    for minute in range(120, 150):  # 02:00 - 02:30
        expected_rates[minute] = 4.0  # Should be rate_min

    failed |= run_rate_add_io_slots_test("test1_single_slot", my_predbat, slots, True, 12, expected_rates)

    # Test 2: Multiple slots under the daily limit (6 hours = 12 x 30-min slots)
    print("\n**** Test 2: Multiple slots under daily limit ****")
    slots = []
    expected_rates = {}
    for i in range(6):  # 6 x 30-min slots = 3 hours, well under limit
        slot_start = midnight_utc + timedelta(hours=i)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        for minute in range(i * 60, i * 60 + 30):
            expected_rates[minute] = 4.0

    failed |= run_rate_add_io_slots_test("test2_under_limit", my_predbat, slots, True, 12, expected_rates)

    # Test 3: Exactly at the daily limit (12 x 30-min slots = 6 hours)
    print("\n**** Test 3: Exactly at daily limit (12 slots) ****")
    slots = []
    expected_rates = {}
    for i in range(12):  # 12 x 30-min slots = 6 hours
        slot_start = midnight_utc + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        for minute in range(i * 30, (i + 1) * 30):
            expected_rates[minute] = 4.0

    failed |= run_rate_add_io_slots_test("test3_at_limit", my_predbat, slots, True, 12, expected_rates)

    # Test 4: Over the daily limit - 14 slots, only first 12 should be cheap
    print("\n**** Test 4: Over daily limit (14 slots, only 12 should be cheap) ****")
    slots = []
    expected_rates = {}
    for i in range(14):  # 14 x 30-min slots = 7 hours, over limit
        slot_start = midnight_utc + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        for minute in range(i * 30, (i + 1) * 30):
            if i < 12:  # Only first 12 slots get cheap rate
                expected_rates[minute] = 4.0
            else:
                expected_rates[minute] = 10.0  # Stays at default rate

    failed |= run_rate_add_io_slots_test("test4_over_limit", my_predbat, slots, True, 12, expected_rates)

    # Test 5: Bump-charge slots should be ignored (not count toward limit)
    print("\n**** Test 5: Bump-charge slots ignored ****")
    slot_start = midnight_utc + timedelta(hours=2)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "bump-charge", "location": "AT_HOME"}]

    # Bump-charge slots should not modify rates
    expected_rates = {}
    for minute in range(120, 150):
        expected_rates[minute] = 10.0  # Should stay at default, not changed

    failed |= run_rate_add_io_slots_test("test5_bump_charge", my_predbat, slots, True, 12, expected_rates)

    # Test 6: octopus_slot_low_rate=False - rates not modified
    print("\n**** Test 6: octopus_slot_low_rate=False ****")
    slot_start = midnight_utc + timedelta(hours=2)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]

    # With octopus_slot_low_rate=False, rates should not be changed
    expected_rates = {}
    for minute in range(120, 150):
        expected_rates[minute] = 10.0  # Should stay at default

    failed |= run_rate_add_io_slots_test("test6_low_rate_false", my_predbat, slots, False, 12, expected_rates)

    # Test 7: octopus_slot_low_rate=False must derive the assumed price from the `rates` argument, not
    # self.rate_import. Regression tied to fetch's atomic publish: self.rate_import now holds the
    # previous cycle's data during the rebuild. Stage a stale self.rate_import (99p) distinct from the
    # 10p working rates and require the slot to keep the 10p working value.
    print("\n**** Test 7: octopus_slot_low_rate=False uses rates arg, not self.rate_import ****")
    saved_rate_import, saved_rate_min = my_predbat.rate_import, my_predbat.rate_min
    my_predbat.rate_import = {minute: 99.0 for minute in range(-96 * 60, max(my_predbat.forecast_minutes, 3 * 24 * 60))}
    my_predbat.rate_min = 99.0  # so even the fallback is 99: the only way to see 10 is reading `rates`
    slot_start = midnight_utc + timedelta(hours=2)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]
    expected_rates = {minute: 10.0 for minute in range(120, 150)}  # from the 10p rates arg, not the 99p stale self.rate_import
    failed |= run_rate_add_io_slots_test("test7_low_rate_false_uses_rates_arg", my_predbat, slots, False, 12, expected_rates)
    my_predbat.rate_import, my_predbat.rate_min = saved_rate_import, saved_rate_min

    # Test 7: Custom octopus_slot_max value (e.g., 6 slots = 3 hours)
    print("\n**** Test 7: Custom slot max (6 slots) ****")
    slots = []
    expected_rates = {}
    for i in range(10):  # 10 x 30-min slots
        slot_start = midnight_utc + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        for minute in range(i * 30, (i + 1) * 30):
            if i < 6:  # Only first 6 slots get cheap rate with custom limit
                expected_rates[minute] = 4.0
            else:
                expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test7_custom_max", my_predbat, slots, True, 6, expected_rates)

    # Test 8: Slots spanning multiple days - each day has its own limit
    print("\n**** Test 8: Slots spanning multiple days ****")
    slots = []
    expected_rates = {}

    # Add 8 slots on day 0 (today)
    for i in range(8):
        slot_start = midnight_utc + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        for minute in range(i * 30, (i + 1) * 30):
            expected_rates[minute] = 4.0  # All 8 should be cheap (under 12 limit)

    # Add 8 slots on day 1 (tomorrow)
    for i in range(8):
        slot_start = midnight_utc + timedelta(days=1, minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        day1_minute = 1440 + i * 30
        for minute in range(day1_minute, day1_minute + 30):
            expected_rates[minute] = 4.0  # All 8 should be cheap (separate day limit)

    failed |= run_rate_add_io_slots_test("test8_multi_day", my_predbat, slots, True, 12, expected_rates)

    # Test 9: Yesterday slots (negative minutes) - day -1 has its own limit
    print("\n**** Test 9: Yesterday slots (negative minutes) ****")
    slots = []
    expected_rates = {}

    # Add 14 slots yesterday (should only get 12 cheap)
    for i in range(14):
        slot_start = midnight_utc - timedelta(days=1) + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        yesterday_minute = -1440 + i * 30
        for minute in range(yesterday_minute, yesterday_minute + 30):
            if i < 12:  # Only first 12 slots get cheap rate
                expected_rates[minute] = 4.0
            else:
                expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test9_yesterday", my_predbat, slots, True, 12, expected_rates)

    # Test 10: Location not AT_HOME on a slot that hasn't happened yet should be ignored.
    # (minutes_now is 10:00, so a 14:00 slot is still to come.)  A genuinely-away car would
    # otherwise have the planner import against a cheap window that never materialises.
    print("\n**** Test 10: Non-home location on a future slot ignored ****")
    slot_start = midnight_utc + timedelta(hours=14)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AWAY"}]

    expected_rates = {}
    for minute in range(840, 870):
        expected_rates[minute] = 10.0  # Should stay at default (not AT_HOME, and not yet completed)

    failed |= run_rate_add_io_slots_test("test10_away_location_future", my_predbat, slots, True, 12, expected_rates)

    # Test 11: Day boundary test - slot exactly at midnight
    print("\n**** Test 11: Slot at midnight boundary ****")
    slot_start = midnight_utc  # Exactly midnight
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]

    expected_rates = {}
    for minute in range(0, 30):  # 00:00 - 00:30 is day 0
        expected_rates[minute] = 4.0

    failed |= run_rate_add_io_slots_test("test11_midnight_boundary", my_predbat, slots, True, 12, expected_rates)

    # Test 12: Verify minute -1 is day -1, not day -2 (floor division test)
    print("\n**** Test 12: Minute -1 should be day -1 ****")
    # Create a slot from 23:30 yesterday to 00:00 today
    slot_start = midnight_utc - timedelta(minutes=30)  # 23:30 yesterday
    slot_end = midnight_utc  # 00:00 today
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]

    expected_rates = {}
    for minute in range(-30, 0):  # -30 to -1 should all be day -1
        expected_rates[minute] = 4.0

    failed |= run_rate_add_io_slots_test("test12_floor_division", my_predbat, slots, True, 12, expected_rates)

    # Test 13: Partial slot spanning multiple 30-min periods (Issue #3328)
    # IOG slot from 19:30 to 20:15 (45 mins) should make BOTH 19:30-20:00 AND 20:00-20:30 off-peak
    print("\n**** Test 13: Partial slot spanning multiple 30-min periods (Issue #3328) ****")
    slot_start = midnight_utc + timedelta(hours=19, minutes=30)  # 19:30
    slot_end = slot_start + timedelta(minutes=45)  # 20:15 (45 mins = spans into second 30-min slot)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 5.76, "source": "smart-charge", "location": "AT_HOME"}]

    expected_rates = {}
    # First 30-min slot: 19:30-20:00 (minutes 1170-1199) - fully covered, should be cheap
    for minute in range(1170, 1200):
        expected_rates[minute] = 4.0
    # Second 30-min slot: 20:00-20:30 (minutes 1200-1229) - partially covered (20:00-20:15), should ALSO be cheap
    for minute in range(1200, 1230):
        expected_rates[minute] = 4.0  # Expected behavior: entire 30-min slot should be off-peak

    failed |= run_rate_add_io_slots_test("test13_partial_slot_issue3328", my_predbat, slots, True, 12, expected_rates)

    # Test 14: Another partial slot example - tiny overlap within a 30-min slot should make entire slot off-peak
    print("\n**** Test 14: Tiny overlap (within one 30-min slot) should still make entire 30-min slot off-peak ****")
    slot_start = midnight_utc + timedelta(hours=13, minutes=37, seconds=11)  # 13:37:11
    slot_end = slot_start + timedelta(minutes=1, seconds=16)  # 13:38:27 (fully within the same 5-min and 30-min slot)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 0.16, "source": "smart-charge", "location": "AT_HOME"}]

    # The dispatch is under OCTOPUS_SLOT_MIN_MINUTES, so it only makes 13:30-14:00 (minutes 810-839) cheap
    # once dynamic load has seen the car charging in that half hour - until then the half hour keeps its rate
    saved_periods = my_predbat.dynamic_load_car_confirmed_periods
    my_predbat.dynamic_load_car_confirmed_periods = {}
    failed |= run_rate_add_io_slots_test("test14_tiny_overlap_issue3328_unconfirmed", my_predbat, slots, True, 12, {minute: 10.0 for minute in range(810, 840)})
    my_predbat.dynamic_load_car_confirmed_periods = {0: {midnight_utc + timedelta(minutes=840)}}
    failed |= run_rate_add_io_slots_test("test14_tiny_overlap_issue3328", my_predbat, slots, True, 12, {minute: 4.0 for minute in range(810, 840)})
    my_predbat.dynamic_load_car_confirmed_periods = saved_periods

    # Test 15: Midday-to-midday cap boundary
    # 14 slots starting at 22:00 today (minute 1320) and crossing midnight into the early hours of tomorrow.
    # All slots fall within the same midday-to-midday period (noon today → noon tomorrow), so the
    # 12-slot cap applies across midnight and only the first 12 slots should be cheap.
    # Under the old midnight-to-midnight logic, today would have 4 cheap slots and tomorrow 10
    # cheap slots (each under the limit), so ALL 14 would be cheap — the opposite of what we want.
    print("\n**** Test 15: Midday-to-midday cap spans midnight ****")
    slots = []
    expected_rates = {}
    for i in range(14):
        slot_start = midnight_utc + timedelta(minutes=1320 + i * 30)  # From 22:00, each 30 min
        slot_end = slot_start + timedelta(minutes=30)
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"})
        start_minute = 1320 + i * 30
        for minute in range(start_minute, start_minute + 30):
            if i < 12:  # First 12 slots (22:00 – 04:00) are cheap; last 2 are not
                expected_rates[minute] = 4.0
            else:
                expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test15_midday_to_midday_boundary", my_predbat, slots, True, 12, expected_rates)

    # Test 16: Duplicate slot detection — completed (location=AT_HOME) and planned (no location)
    # for the same time range.  The planned slot arrives second in the list; because the
    # completed slot already claimed every minute via saved_slots, the planned slot should
    # be a no-op: rates unchanged, cap counter not incremented a second time.
    print("\n**** Test 16: Completed slot overrides duplicate planned slot ****")
    slot_start_16 = midnight_utc + timedelta(hours=14, minutes=30)  # 14:30
    slot_end_16 = slot_start_16 + timedelta(minutes=30)  # 15:00
    slots = [
        # Completed dispatch (location set) — arrives first, is the authoritative record
        {"start": slot_start_16.strftime(TIME_FORMAT), "end": slot_end_16.strftime(TIME_FORMAT), "charge_in_kwh": 2.49, "source": "unknown", "location": "AT_HOME"},
        # Planned dispatch (no location) for the same block — should be fully suppressed
        {"start": slot_start_16.strftime(TIME_FORMAT), "end": slot_end_16.strftime(TIME_FORMAT), "charge_in_kwh": 3.72, "source": "SMART", "location": ""},
    ]
    expected_rates_16 = {}
    for minute in range(870, 900):  # 14:30–15:00 should be cheap
        expected_rates_16[minute] = 4.0
    failed |= run_rate_add_io_slots_test("test16_completed_overrides_planned", my_predbat, slots, True, 12, expected_rates_16)

    # Test 17: Duplicate slot does not consume a second slot from the cap budget.
    # Cap is set to 2.  First slot (14:30–15:00) comes as completed+planned duplicate.
    # Second distinct slot (15:00–15:30) is purely planned.
    # Without dedup, the duplicate would spend 2 of the 2 cap slots and the second
    # distinct slot would be priced at rate_max.  With dedup, only 1 cap slot is used
    # for 14:30–15:00, leaving room for 15:00–15:30 to also be cheap.
    print("\n**** Test 17: Duplicate slot does not consume extra cap budget ****")
    slot_start_17a = midnight_utc + timedelta(hours=14, minutes=30)
    slot_end_17a = slot_start_17a + timedelta(minutes=30)
    slot_start_17b = slot_end_17a
    slot_end_17b = slot_start_17b + timedelta(minutes=30)
    slots_17 = [
        {"start": slot_start_17a.strftime(TIME_FORMAT), "end": slot_end_17a.strftime(TIME_FORMAT), "charge_in_kwh": 2.49, "source": "unknown", "location": "AT_HOME"},
        {"start": slot_start_17a.strftime(TIME_FORMAT), "end": slot_end_17a.strftime(TIME_FORMAT), "charge_in_kwh": 3.72, "source": "SMART", "location": ""},
        {"start": slot_start_17b.strftime(TIME_FORMAT), "end": slot_end_17b.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "SMART", "location": ""},
    ]
    expected_rates_17 = {}
    for minute in range(870, 930):  # Both 14:30–15:00 and 15:00–15:30 should be cheap
        expected_rates_17[minute] = 4.0
    failed |= run_rate_add_io_slots_test("test17_dup_does_not_waste_cap", my_predbat, slots_17, True, 2, expected_rates_17)

    # Test 18: Zero kWh slot in the past does not consume cap budget or get the cheap rate.
    # A dispatch that delivered (or was withdrawn / never actually happened and simply hasn't been
    # metered as) zero kWh shouldn't eat into the day's slot cap the way a genuine dispatch does.
    # 13 slots yesterday (all fully in the past), index 4 is zero kWh: without the fix, all 13
    # compete for the 12-slot cap and the 13th (chronologically last) loses out; with the fix the
    # zero-kWh slot is skipped entirely, leaving 12 real slots - all of which fit under the cap.
    print("\n**** Test 18: Zero kWh slot in the past does not consume cap budget ****")
    slots = []
    expected_rates = {}
    for i in range(13):
        slot_start = midnight_utc - timedelta(days=1) + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        kwh = 0 if i == 4 else 2.5
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"})
        yesterday_minute = -1440 + i * 30
        for minute in range(yesterday_minute, yesterday_minute + 30):
            expected_rates[minute] = 10.0 if i == 4 else 4.0  # the zero-kWh slot itself is left at the default rate

    failed |= run_rate_add_io_slots_test("test18_zero_kwh_past_excluded", my_predbat, slots, True, 12, expected_rates)

    # Test 19: Zero kWh slot in the future still counts toward the cap and gets the cheap rate -
    # the Test 18 exclusion is scoped to slots that have already happened, not ones still to come
    # (a future planned dispatch's kWh is usually synthesised rather than genuinely zero, but the
    # cap logic must not rely on that - it should treat a future zero-kWh slot the same as before).
    print("\n**** Test 19: Zero kWh slot in the future is not excluded ****")
    slots = []
    expected_rates = {}
    for i in range(13):  # 13 slots today, starting at 13:00 (after minutes_now=10:00, and after the
        # midday cap boundary so all 13 land in the same midday-to-midday period), zero-kwh at index 4
        slot_start = midnight_utc + timedelta(hours=13) + timedelta(minutes=i * 30)
        slot_end = slot_start + timedelta(minutes=30)
        kwh = 0 if i == 4 else 2.5
        slots.append({"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"})
        start_minute = 780 + i * 30  # 13:00 = minute 780
        for minute in range(start_minute, start_minute + 30):
            expected_rates[minute] = 4.0 if i < 12 else 10.0  # the zero-kWh slot at i=4 still consumes a cap slot

    failed |= run_rate_add_io_slots_test("test19_zero_kwh_future_not_excluded", my_predbat, slots, True, 12, expected_rates)

    # Test 20: The midday cap boundary must not re-stamp the day-rate tail of an overnight window.
    # The cap counter is keyed on the current minute, so a dispatch window that starts in the evening
    # and runs past noon the next day fills its budget against day -1 (21:00-03:00) and is then handed
    # a *fresh* budget at 12:00, re-stamping 12:00-15:00 at the off-peak rate in the middle of the
    # day-rate block. Reported on Octopus Intelligent Go (8p off-peak / 33.72p day): the planner saw
    # "Best charge window [12:00-13:30 @ 8.0p]", exported the battery into a 10.08p outgoing window at
    # 11:00-12:00 and bought it back at the real 33.72p.
    # Here 4.0 stands for the off-peak rate and 10.0 for the day rate.
    print("\n**** Test 20: Midday reset must not stamp the day-rate tail of an overnight window ****")
    slot_start = midnight_utc - timedelta(hours=3)  # 21:00 yesterday, minute -180
    slot_end = midnight_utc + timedelta(hours=15)  # 15:00 today, minute 900
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 124.04, "source": "smart-charge", "location": "AT_HOME"}]

    expected_rates = {}
    for minute in range(-180, 180):  # 21:00 -> 03:00: the first 12 slots, legitimately off-peak
        expected_rates[minute] = 4.0
    for minute in range(720, 900):  # 12:00 -> 15:00: day rate, must NOT be re-stamped off-peak
        expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test20_midday_reset_stamps_day_rate", my_predbat, slots, True, 12, expected_rates)

    # Test 21: A completed dispatch is priced off-peak whatever location it is reported at (issue #4946).
    # Octopus bills completed smart-charge energy at the off-peak rate regardless of location, and the
    # label is not stable - the same completed dispatch can be relabelled AT_HOME to AWAY hours later,
    # which used to un-stamp the cheap rate and step the day's reported cost up on an hour with no import.
    print("\n**** Test 21: Completed AWAY dispatch is still off-peak (issue #4946) ****")
    slot_start = midnight_utc + timedelta(hours=2)  # 02:00, fully in the past (minutes_now is 10:00)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AWAY"}]

    expected_rates = {}
    for minute in range(120, 150):
        expected_rates[minute] = 4.0  # Completed, so priced the same as AT_HOME

    failed |= run_rate_add_io_slots_test("test21_completed_away_is_off_peak", my_predbat, slots, True, 12, expected_rates)

    # Test 22: The same holds for the other non-home label Octopus reports, UNABLE_TO_IDENTIFY
    print("\n**** Test 22: Completed UNABLE_TO_IDENTIFY dispatch is still off-peak ****")
    slot_start = midnight_utc + timedelta(hours=3)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "UNABLE_TO_IDENTIFY"}]

    expected_rates = {}
    for minute in range(180, 210):
        expected_rates[minute] = 4.0

    failed |= run_rate_add_io_slots_test("test22_completed_unknown_location_is_off_peak", my_predbat, slots, True, 12, expected_rates)

    # Test 23: An in-progress AWAY dispatch has not completed yet, so it keeps the location test -
    # the relaxation is scoped to slots that have finished, not ones that merely started.
    # Anchored on minutes_now rather than a wall-clock hour so the slot straddles "now" by
    # construction. (minutes_now is in fact a fixed 600 here - both it and the slot times are built
    # from the same aware midnight_utc, which despite its name is local midnight - but pinning the
    # boundary case to minutes_now keeps the test honest if that harness setup ever changes.)
    print("\n**** Test 23: In-progress AWAY dispatch still ignored ****")
    in_progress_start = my_predbat.minutes_now - 15  # started 15 minutes ago, runs 15 minutes more
    slot_start = midnight_utc + timedelta(minutes=in_progress_start)
    slot_end = slot_start + timedelta(minutes=30)
    slots = [{"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AWAY"}]

    expected_rates = {}
    block_start = (in_progress_start // 30) * 30
    block_end = ((in_progress_start + 30 + 29) // 30) * 30
    for minute in range(block_start, block_end):  # every 30-min block the slot would round out to
        expected_rates[minute] = 10.0  # Should stay at default - not completed, and not AT_HOME

    failed |= run_rate_add_io_slots_test("test23_in_progress_away_ignored", my_predbat, slots, True, 12, expected_rates)

    # Test 24: The bump-charge / BOOST exclusions are unaffected by the completed-dispatch relaxation -
    # their cost doesn't change, so they must stay excluded even once location no longer blocks them
    print("\n**** Test 24: Completed bump-charge / BOOST still excluded ****")
    slot_start = midnight_utc + timedelta(hours=4)
    slot_end = slot_start + timedelta(minutes=30)
    boost_start = midnight_utc + timedelta(hours=5)
    boost_end = boost_start + timedelta(minutes=30)
    slots = [
        {"start": slot_start.strftime(TIME_FORMAT), "end": slot_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "bump-charge", "location": "AWAY"},
        {"start": boost_start.strftime(TIME_FORMAT), "end": boost_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "BOOST", "location": "AWAY"},
    ]

    expected_rates = {}
    for minute in range(240, 270):  # 04:00 - 04:30 bump-charge
        expected_rates[minute] = 10.0
    for minute in range(300, 330):  # 05:00 - 05:30 BOOST
        expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test24_completed_bump_charge_still_excluded", my_predbat, slots, True, 12, expected_rates)

    # Test 24b: A boost running now, as Octopus lists it - a planned dispatch of type BOOST at home - is billed
    # at the day rate, so the house is not planned to charge in it. The same window with no source, as Ohme's
    # session slots carried it, was priced off-peak and had the battery charged from the grid at peak rate,
    # which is why the car slots on Octopus Intelligent now come from Octopus's own sensor.
    print("\n**** Test 24b: A boost in progress is not off-peak, the same slot with no source is ****")
    boost_start = midnight_utc + timedelta(minutes=my_predbat.minutes_now - 10)
    boost_end = boost_start + timedelta(minutes=100)
    block_start = ((my_predbat.minutes_now - 10) // 30) * 30
    for source, rate in (("BOOST", 10.0), (None, 4.0)):
        slot = {"start": boost_start.strftime(TIME_FORMAT), "end": boost_end.strftime(TIME_FORMAT), "charge_in_kwh": 12.7, "location": "AT_HOME"}
        if source:
            slot["source"] = source
        expected_rates = {minute: rate for minute in range(block_start, block_start + 30)}
        failed |= run_rate_add_io_slots_test("test24b_boost_in_progress_source_{}".format(source), my_predbat, [slot], True, 12, expected_rates)

    # Test 25: A completed non-home dispatch consumes the day's low-rate budget, so a later planned
    # AT_HOME slot in the same midday-to-midday period goes over the cap. This is the other half of
    # the #4946 relaxation: once a completed AWAY dispatch is billed off-peak it must also spend a
    # block, and load_octopus_slots() shares the same predicate so its counter agrees (test in
    # test_octopus_slots.py). Both slots sit in period -1: the cap is keyed on the slot start, so
    # 13:00 yesterday and 11:00 today are the same midday-to-midday window.
    print("\n**** Test 25: Completed AWAY dispatch consumes cap budget ****")
    completed_start = midnight_utc - timedelta(days=1) + timedelta(hours=13)  # 13:00 yesterday, minute -660
    completed_end = completed_start + timedelta(hours=1)  # two 30-min blocks, the whole cap
    planned_start = midnight_utc + timedelta(hours=11)  # 11:00 today, still ahead of the midday boundary
    planned_end = planned_start + timedelta(minutes=30)
    slots = [
        # completed_dispatches are merged ahead of planned_dispatches by fetch.py, and this
        # function does not sort, so the completed slot claims the budget first
        {"start": completed_start.strftime(TIME_FORMAT), "end": completed_end.strftime(TIME_FORMAT), "charge_in_kwh": 5.0, "source": "smart-charge", "location": "AWAY"},
        {"start": planned_start.strftime(TIME_FORMAT), "end": planned_end.strftime(TIME_FORMAT), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"},
    ]

    expected_rates = {}
    for minute in range(-660, -600):  # the completed AWAY dispatch is priced off-peak
        expected_rates[minute] = 4.0
    for minute in range(660, 690):  # ...and the planned slot is over the 2-block cap, so day rate
        expected_rates[minute] = 10.0

    failed |= run_rate_add_io_slots_test("test25_completed_away_consumes_cap", my_predbat, slots, True, 2, expected_rates)

    failed |= run_rate_add_io_slots_flag_tests(my_predbat, midnight_utc, TIME_FORMAT)
    failed |= run_rate_add_io_slots_log_test(my_predbat, midnight_utc, TIME_FORMAT)
    failed |= run_cap_minutes_tests(my_predbat, midnight_utc, TIME_FORMAT)
    failed |= run_cap_actual_charging_tests(my_predbat, midnight_utc, TIME_FORMAT)
    failed |= run_shared_cap_tests(my_predbat, midnight_utc, TIME_FORMAT)
    failed |= run_rate_add_io_short_slot_tests(my_predbat, midnight_utc, TIME_FORMAT)
    return failed


def run_rate_add_io_short_case(testname, my_predbat, slots, octopus_slot_max, confirmed, expected_rates):
    """
    Run rate_add_io_slots over a 10p day with car half hours confirmed charging as given
    ({car_n: [end minute of each confirmed half hour]}) and check the rates.
    """
    my_predbat.dynamic_load_car_confirmed_periods = {car_n: {my_predbat.midnight_utc + timedelta(minutes=end) for end in ends} for car_n, ends in confirmed.items()}
    return run_rate_add_io_slots_test(testname, my_predbat, slots, True, octopus_slot_max, expected_rates)


def run_rate_add_io_short_slot_tests(my_predbat, midnight_utc, time_format):
    """
    A dispatch shorter than OCTOPUS_SLOT_MIN_MINUTES (Octopus now issues one-minute ones) is not given the
    low rate, nor any of the daily cap, unless dynamic load saw the car charging in its half hour.
    """
    failed = False

    def dispatch(start_minute, end_minute):
        """A raw AT_HOME smart-charge dispatch from start_minute to end_minute past midnight."""
        start = midnight_utc + timedelta(minutes=start_minute)
        end = midnight_utc + timedelta(minutes=end_minute)
        return {"start": start.strftime(time_format), "end": end.strftime(time_format), "charge_in_kwh": 0.1, "source": "smart-charge", "location": "AT_HOME"}

    expensive_1400 = {minute: 10.0 for minute in range(840, 870)}
    cheap_1400 = {minute: 4.0 for minute in range(840, 870)}
    saved_periods = my_predbat.dynamic_load_car_confirmed_periods
    saved_billing = my_predbat.args.get("intelligent_dispatch_billing")
    try:
        print("\n**** Short dispatches: unconfirmed one-minute dispatches are not low rate ****")
        # 14:13-14:14, still to come at 10:00
        failed |= run_rate_add_io_short_case("short_future_unconfirmed", my_predbat, [dispatch(853, 854)], 12, {}, expensive_1400)
        failed |= run_rate_add_io_short_case("short_exactly_minimum", my_predbat, [dispatch(853, 858)], 12, {}, cheap_1400)
        failed |= run_rate_add_io_short_case("short_future_confirmed", my_predbat, [dispatch(853, 854)], 12, {0: [870]}, cheap_1400)
        # Seen charging in a different half hour, or a different car seen charging: not this dispatch
        failed |= run_rate_add_io_short_case("short_other_half_hour_confirmed", my_predbat, [dispatch(853, 854)], 12, {0: [900]}, expensive_1400)
        failed |= run_rate_add_io_short_case("short_other_car_confirmed", my_predbat, [dispatch(853, 854)], 12, {1: [870]}, expensive_1400)
        # 08:13-08:14, already over: the completed-dispatch exemption does not override the short test
        failed |= run_rate_add_io_short_case("short_completed_unconfirmed", my_predbat, [dispatch(493, 494)], 12, {}, {minute: 10.0 for minute in range(480, 510)})
        failed |= run_rate_add_io_short_case("short_completed_confirmed", my_predbat, [dispatch(493, 494)], 12, {0: [510]}, {minute: 4.0 for minute in range(480, 510)})
        # An unconfirmed short dispatch spends none of the cap: with one slot (30 minutes) a day, 15:00-15:29
        # leaves a minute for 16:00-16:05 - which the blip would otherwise have taken
        expected = dict(expensive_1400)
        expected.update({minute: 4.0 for minute in range(900, 930)})
        expected.update({minute: 4.0 for minute in range(960, 990)})
        failed |= run_rate_add_io_short_case("short_does_not_spend_cap", my_predbat, [dispatch(853, 854), dispatch(900, 929), dispatch(960, 965)], 1, {}, expected)
        # Under the window billing rule the whole planned window is billed off-peak, car charging or not
        my_predbat.args["intelligent_dispatch_billing"] = "window"
        failed |= run_rate_add_io_short_case("short_window_billing", my_predbat, [dispatch(853, 854)], 12, {}, cheap_1400)
    finally:
        my_predbat.dynamic_load_car_confirmed_periods = saved_periods
        if saved_billing is None:
            my_predbat.args.pop("intelligent_dispatch_billing", None)
        else:
            my_predbat.args["intelligent_dispatch_billing"] = saved_billing
    return failed


def run_cap_minutes_case(testname, my_predbat, slots, octopus_slot_max, expected_rates, expected_car_slots):
    """
    Run one set of dispatches through both cap counters: rate_add_io_slots() for the rates and
    load_octopus_slots() for the car plan, whose slots are checked as (start, end, average)
    """
    failed = run_rate_add_io_slots_test(testname, my_predbat, slots, True, octopus_slot_max, expected_rates)
    car_slots = [(slot["start"], slot["end"], slot["average"]) for slot in my_predbat.load_octopus_slots(0, slots, False)]
    if car_slots != expected_car_slots:
        print("ERROR: {} car slots should be {} but got {}".format(testname, expected_car_slots, car_slots))
        failed = True
    return failed


def run_cap_minutes_tests(my_predbat, midnight_utc, time_format):
    """
    The daily cap is counted in the minutes of each dispatch as Octopus sends them, not in the half
    hours they touch, and the rates and the car plan count it the same way (#5510)

    Now is 10:00, so everything here from midnight to midday shares one midday-to-midday budget.
    """
    failed = False
    saved = {key: getattr(my_predbat, key) for key in ("num_cars", "car_charging_soc", "car_charging_limit", "car_charging_loss", "rate_max_base")}
    my_predbat.num_cars = 1
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [100.0]
    my_predbat.car_charging_loss = 1.0
    my_predbat.rate_max_base = 10

    def dispatch(start, end, kwh=2.0):
        """A smart-charge dispatch at home between two (hour, minute) times today"""
        start_time = midnight_utc + timedelta(hours=start[0], minutes=start[1])
        end_time = midnight_utc + timedelta(hours=end[0], minutes=end[1])
        return {"start": start_time.strftime(time_format), "end": end_time.strftime(time_format), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"}

    def rates_for(*spans):
        """Expected rates from (start, end, rate) spans of minutes"""
        return {minute: rate for start, end, rate in spans for minute in range(start, end)}

    try:
        # A 10-minute completed dispatch uses 10 minutes of a 30-minute cap, not all of it: the 20
        # minutes planned at 10:30 still fit, and only the dispatch after that is over the cap
        print("\n**** Cap minutes: a short completed dispatch uses only its own minutes ****")
        slots = [dispatch((0, 10), (0, 20)), dispatch((10, 30), (10, 50)), dispatch((11, 0), (11, 10))]
        failed |= run_cap_minutes_case("cap_minutes_short_completed", my_predbat, slots, 1, rates_for((0, 30, 4.0), (630, 660, 4.0), (660, 690, 10.0)), [(630, 650, 4), (660, 670, 10)])

        # Two completed dispatches in one half hour use their 10 minutes between them, in both counters
        print("\n**** Cap minutes: two dispatches in one half hour ****")
        slots = [dispatch((0, 5), (0, 10)), dispatch((0, 20), (0, 25)), dispatch((10, 30), (10, 50)), dispatch((11, 0), (11, 10))]
        failed |= run_cap_minutes_case("cap_minutes_two_in_half_hour", my_predbat, slots, 1, rates_for((0, 30, 4.0), (630, 660, 4.0), (660, 690, 10.0)), [(630, 650, 4), (660, 670, 10)])

        # A completed dispatch inside the planned one still running: the minutes they share are counted
        # once, 30 in all, so with a 60-minute cap the 20 and then the 10 minutes that follow both fit
        print("\n**** Cap minutes: overlapping completed and planned dispatches ****")
        slots = [dispatch((9, 45), (9, 55), 1.0), dispatch((9, 45), (10, 15), 3.0), dispatch((10, 30), (10, 50)), dispatch((11, 0), (11, 10)), dispatch((11, 30), (11, 40))]
        expected_rates = rates_for((570, 630, 4.0), (630, 660, 4.0), (660, 690, 4.0), (690, 720, 10.0))
        failed |= run_cap_minutes_case("cap_minutes_overlap", my_predbat, slots, 2, expected_rates, [(595, 615, 4), (630, 650, 4), (660, 670, 4), (690, 700, 10)])

        # A dispatch that crosses the point the budget runs out: the car plan splits at that minute,
        # and the rates keep the whole of the half hour it falls in cheap but nothing after it
        print("\n**** Cap minutes: a dispatch crossing the end of the budget ****")
        slots = [dispatch((10, 40), (11, 20), 4.0), dispatch((11, 30), (12, 0), 3.0)]
        failed |= run_cap_minutes_case("cap_minutes_crossing", my_predbat, slots, 1, rates_for((630, 690, 4.0), (690, 720, 10.0)), [(640, 670, 4), (670, 680, 10), (690, 720, 10)])

        # One 7-hour dispatch against the 6-hour cap: the first 6 hours are cheap and the 7th is not
        print("\n**** Cap minutes: a single 7-hour dispatch ****")
        slots = [dispatch((10, 30), (17, 30), 7.0)]
        failed |= run_cap_minutes_case("cap_minutes_seven_hours", my_predbat, slots, 12, rates_for((630, 990, 4.0), (990, 1050, 10.0)), [(630, 990, 4), (990, 1050, 10)])

        # The same off the half hour: the car plan splits 6 hours in, at 16:40, and the rates keep the
        # half hour that falls in cheap to 17:00
        print("\n**** Cap minutes: a single 7-hour dispatch off the half hour ****")
        slots = [dispatch((10, 40), (17, 40), 7.0)]
        failed |= run_cap_minutes_case("cap_minutes_seven_hours_offset", my_predbat, slots, 12, rates_for((630, 1020, 4.0), (1020, 1080, 10.0)), [(640, 1000, 4), (1000, 1060, 10)])

        # A dispatch still running that Octopus has zeroed the kWh of: the car plan only has its load
        # from now on, but it uses the budget from its own start, as it does in the rates. Its 60
        # minutes are the whole cap, so the dispatch after it is over the cap in both
        print("\n**** Cap minutes: a running zero kWh dispatch counts from its start ****")
        slots = [dispatch((9, 30), (10, 30), 0.0), dispatch((11, 0), (11, 20))]
        failed |= run_cap_minutes_case("cap_minutes_running_zero_kwh", my_predbat, slots, 2, rates_for((570, 630, 4.0), (660, 690, 10.0)), [(600, 630, 4), (660, 680, 10)])

        # The same with a completed dispatch inside the part already gone: the minutes they share are
        # counted once, 60 in all, so with a 90-minute cap the next 20 minutes fit and then 10 more
        print("\n**** Cap minutes: a running zero kWh dispatch over a completed one ****")
        slots = [dispatch((9, 40), (9, 50), 1.0), dispatch((9, 30), (10, 30), 0.0), dispatch((11, 0), (11, 20)), dispatch((11, 30), (11, 50))]
        expected_rates = rates_for((570, 630, 4.0), (660, 690, 4.0), (690, 720, 4.0))
        failed |= run_cap_minutes_case("cap_minutes_running_zero_kwh_overlap", my_predbat, slots, 3, expected_rates, [(600, 630, 4), (660, 680, 4), (690, 700, 4), (700, 710, 10)])

        # Last night's dispatches are in the same midday-to-midday period as this morning's, so the car plan counts them
        # against the cap as the rates do (#6483). A completed hour yesterday evening uses the whole 60-minute cap, so the
        # dispatch planned at 10:30 is over the cap in both
        print("\n**** Cap minutes: a completed dispatch before midnight ****")
        slots = [dispatch((-2, 0), (-1, 0)), dispatch((10, 30), (11, 0))]
        failed |= run_cap_minutes_case("cap_minutes_pre_midnight", my_predbat, slots, 2, rates_for((-120, -60, 4.0), (630, 660, 10.0)), [(630, 660, 10)])

        # A dispatch across midnight counts from its own start, not from midnight: 23:00-01:00 uses 90 minutes of a
        # 90-minute cap by 00:30, so its last half hour and the dispatch at 10:30 are over the cap in both
        print("\n**** Cap minutes: a dispatch across midnight ****")
        slots = [dispatch((-1, 0), (1, 0), 4.0), dispatch((10, 30), (10, 50))]
        failed |= run_cap_minutes_case("cap_minutes_across_midnight", my_predbat, slots, 3, rates_for((-60, 30, 4.0), (30, 60, 10.0), (630, 660, 10.0)), [(630, 650, 10)])
        # ...and the published figures count it the same way: all 90 minutes used, nothing planned fits
        saved_slots = my_predbat.octopus_slots
        my_predbat.octopus_slots = [slots]
        try:
            usage = my_predbat.octopus_cap_usage()
        finally:
            my_predbat.octopus_slots = saved_slots
        if usage is None or (usage["used"], usage["planned"], usage["period_start"]) != (90, 0, -720):
            print("ERROR: cap_minutes_across_midnight_usage: expected 90 minutes used and none planned from -720 but got {}".format(usage))
            failed = True

        # A zero kWh dispatch still running since 23:00 counts from 23:00 too, though only its part from now is planned: its
        # 690 minutes are the whole 690-minute cap, so the dispatch at 11:00 is over the cap in both
        print("\n**** Cap minutes: a running zero kWh dispatch from before midnight ****")
        slots = [dispatch((-1, 0), (10, 30), 0.0), dispatch((11, 0), (11, 20))]
        failed |= run_cap_minutes_case("cap_minutes_running_from_before_midnight", my_predbat, slots, 23, rates_for((-60, 630, 4.0), (660, 690, 10.0)), [(600, 630, 4), (660, 680, 10)])

        # The part before midnight keeps its share of the dispatch's energy, so the minutes of it beyond the cap are costed
        # at the peak rate with that energy: 3 kWh over 22:00-23:00 against a 30-minute cap leaves 22:30-23:00 over, at 0.05 kWh a minute
        my_predbat.args["octopus_slot_max"] = 1
        over_cap = my_predbat.octopus_over_cap_minutes(0, [dispatch((-2, 0), (-1, 0), 3.0)])
        if sorted(over_cap) != list(range(-90, -60)) or any(abs(kwh - 0.05) > 1e-9 for kwh in over_cap.values()):
            print("ERROR: cap_minutes_pre_midnight_over_cap: expected 22:30-23:00 over the cap at 0.05 kWh a minute but got {}".format(over_cap))
            failed = True

        # A completed dispatch before midnight that delivered nothing never happened, as in the rates, so it uses none of it
        print("\n**** Cap minutes: a zero kWh dispatch before midnight ****")
        slots = [dispatch((-2, 0), (-1, 0), 0.0), dispatch((10, 30), (10, 50))]
        failed |= run_cap_minutes_case("cap_minutes_pre_midnight_zero_kwh", my_predbat, slots, 1, rates_for((-120, -60, 10.0), (630, 660, 4.0)), [(630, 650, 4)])
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def run_cap_actual_charging_tests(my_predbat, midnight_utc, time_format):
    """
    Octopus counts the time the car actually charged towards the daily cap ("the actual amount of time the car is charged
    for is what's counted towards the 6 hour cap"), but reports completed dispatches in whole half hours. A past minute
    Predbat's own record shows no car charging through uses none of the cap (#6252).

    Now is 10:00, so everything here from midnight to midday shares one midday-to-midday budget. The record is fed a
    reading every minute, as the 15 second poll and each cycle would, by octopus_cap_record().
    """
    failed = False
    keys = (
        "num_cars",
        "car_charging_soc",
        "car_charging_limit",
        "car_charging_loss",
        "rate_max_base",
        "now_utc",
        "now_utc_real",
        "octopus_slots",
        "octopus_cap_runs",
        "octopus_cap_saved",
        "octopus_cap_last",
        "octopus_cap_idle",
        "octopus_cap_idle_midnight",
        "octopus_cap_idle_reason",
        "octopus_cap_published",
        "dynamic_load_car_sensors",
        "car_charging_now_read_at",
        "midnight_utc",
        "components",
    )
    saved = {key: getattr(my_predbat, key) for key in keys}
    my_predbat.car_charging_now_read_at = {}
    saved_slot_max = my_predbat.args.get("octopus_slot_max")
    my_predbat.num_cars = 1
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [100.0]
    my_predbat.car_charging_loss = 1.0
    my_predbat.rate_max_base = 10
    minutes_now = my_predbat.minutes_now
    my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
    my_predbat.now_utc_real = my_predbat.now_utc
    my_predbat.components = None
    live = {}  # car_n -> its live car_charging_now reading: True charging, False not, None no evidence
    my_predbat.car_charging_now_reading = lambda car_n: live.get(car_n, False)

    def dispatch(start, end, kwh=2.0):
        """A smart-charge dispatch at home between two (hour, minute) times today"""
        start_time = midnight_utc + timedelta(hours=start[0], minutes=start[1])
        end_time = midnight_utc + timedelta(hours=end[0], minutes=end[1])
        return {"start": start_time.strftime(time_format), "end": end_time.strftime(time_format), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"}

    def rates_for(*spans):
        """Expected rates from (start, end, rate) spans of minutes"""
        return {minute: rate for start, end, rate in spans for minute in range(start, end)}

    def spans(*charging, unknown=()):
        """A car's reading at a minute: charging in each (start, end) span, no evidence in each unknown span, else not"""

        def reading(minute):
            if any(start <= minute < end for start, end in charging):
                return True
            if any(start <= minute < end for start, end in unknown):
                return None
            return False

        return reading

    def load(*cars, slot_cars=None, slot_max=1, sensors=None, first=-720, skip=(), restart_at=None, read=()):
        """
        Feed the record a reading every minute from first to now, skipping the minutes in skip, with each car's reading
        from its function in cars (see spans()), and, for each function in read, when car n's component last read its charger (in minutes), then load the idle minutes. Every car has dispatches, or only those in
        slot_cars, and a sensor, or only those in sensors; octopus_slot_max is slot_max. At restart_at the record is saved
        and loaded again, as a restart does
        """
        my_predbat.args["octopus_slot_max"] = slot_max
        my_predbat.num_cars = max(len(cars), 1)
        my_predbat.octopus_slots = [["dispatch"] if slot_cars is None or car_n in slot_cars else [] for car_n in range(my_predbat.num_cars)]
        my_predbat.dynamic_load_car_sensors = {car_n: "binary_sensor.car_charging_{}".format(car_n) for car_n in range(len(cars)) if sensors is None or car_n in sensors}
        my_predbat.octopus_cap_runs = []
        my_predbat.octopus_cap_saved = None
        my_predbat.octopus_cap_last = None
        my_predbat.car_charging_now_read_at = {}
        for minute in range(first, minutes_now + 1):
            if minute in skip:
                continue
            if minute == restart_at:
                my_predbat.octopus_cap_save()
                my_predbat.octopus_cap_runs = []
                my_predbat.octopus_cap_last = None
                my_predbat.octopus_cap_load()
            for car_n, reading in enumerate(cars):
                live[car_n] = reading(minute)
            for car_n, read_minute in enumerate(read):
                my_predbat.car_charging_now_read_at["binary_sensor.car_charging_{}".format(car_n)] = (midnight_utc + timedelta(minutes=read_minute(minute))).timestamp()
            my_predbat.octopus_cap_record(midnight_utc + timedelta(minutes=minute), save=bool(my_predbat.components))
        my_predbat.octopus_cap_idle = my_predbat.octopus_cap_idle_load()
        my_predbat.octopus_cap_idle_midnight = my_predbat.midnight_utc

    def check_idle(testname, expected_idle, expected_busy):
        """Check the minutes that should, and should not, use none of the cap"""
        idle = my_predbat.octopus_cap_idle_minutes() or set()
        wrong = [minute for minute in expected_idle if minute not in idle] + [minute for minute in expected_busy if minute in idle]
        if wrong:
            print("ERROR: {} minutes {} are wrongly idle or not".format(testname, wrong))
            return True
        return False

    def check_none(testname):
        """Check there is nothing to go by"""
        if my_predbat.octopus_cap_idle_minutes() is not None:
            print("ERROR: {} should give no idle minutes".format(testname))
            return True
        return False

    settled = minutes_now - 10  # The last 10 minutes count, as a late charging reading may still cut them
    try:
        # A completed half hour, 08:00-08:30, the car charged the first 10 minutes of: it uses 10 minutes of a 30-minute
        # cap, so the 20 minutes planned at 10:30 still fit and only the 10 at 11:00 are over the cap. The 10 minutes
        # before the reading ahead of the charge count too, as a charger can report a charge late
        slots = [dispatch((8, 0), (8, 30)), dispatch((10, 30), (10, 50)), dispatch((11, 0), (11, 10))]
        print("\n**** Cap actual charging: a completed half hour charged for 10 minutes ****")
        load(spans((480, 490)))
        failed |= check_idle("cap_actual_ten_minutes", list(range(-720, 469)) + list(range(490, settled)), list(range(469, 490)) + list(range(settled, minutes_now + 30)))
        failed |= run_cap_minutes_case("cap_actual_ten_minutes", my_predbat, slots, 1, rates_for((480, 510, 4.0), (630, 660, 4.0), (660, 690, 10.0)), [(630, 650, 4), (660, 670, 10)])
        # ...and the published sensor shows 10 minutes used and the 20 planned at 10:30, which leaves nothing
        my_predbat.octopus_slots = [slots]
        my_predbat.publish_octopus_cap()
        used = my_predbat.get_state_wrapper(my_predbat.prefix + ".octopus_cap_used")
        attributes = {name: my_predbat.get_state_wrapper(my_predbat.prefix + ".octopus_cap_used", attribute=name) for name in ("planned_minutes", "cap_minutes", "remaining_minutes")}
        if used != 10 or attributes != {"planned_minutes": 20, "cap_minutes": 30, "remaining_minutes": 0}:
            print("ERROR: cap_actual_sensor: expected 10 minutes used, 20 planned of 30 but got {} {}".format(used, attributes))
            failed = True
        # ...but with octopus_slot_low_rate off no dispatch is priced cheap, so the car plan counts none, and the sensor
        # is cleared rather than showing the whole cap left
        saved_low_rate = my_predbat.args.get("octopus_slot_low_rate")
        my_predbat.args["octopus_slot_low_rate"] = False
        try:
            my_predbat.publish_octopus_cap()
        finally:
            if saved_low_rate is None:
                my_predbat.args.pop("octopus_slot_low_rate", None)
            else:
                my_predbat.args["octopus_slot_low_rate"] = saved_low_rate
        used = my_predbat.get_state_wrapper(my_predbat.prefix + ".octopus_cap_used")
        if used != 0 or my_predbat.octopus_cap_published:
            print("ERROR: cap_actual_sensor_no_low_rate: expected the sensor cleared to 0, got {}".format(used))
            failed = True

        # Last night's dispatch counts in the minutes the car charged in too (#6483): of 22:00-23:00 yesterday the car charged
        # the first 20 minutes, so with a 60-minute cap the 30 minutes planned at 10:30 still fit, in both counters
        print("\n**** Cap actual charging: a dispatch before midnight charged for 20 minutes ****")
        pre_midnight_slots = [dispatch((-2, 0), (-1, 0)), dispatch((10, 30), (11, 0))]
        load(spans((-120, -100)))
        failed |= check_idle("cap_actual_pre_midnight", list(range(-100, -60)), list(range(-120, -100)))
        failed |= run_cap_minutes_case("cap_actual_pre_midnight", my_predbat, pre_midnight_slots, 2, rates_for((-120, -60, 4.0), (630, 660, 4.0)), [(630, 660, 4)])
        my_predbat.octopus_slots = [pre_midnight_slots]
        usage = my_predbat.octopus_cap_usage()
        if usage is None or (usage["used"], usage["planned"]) != (20, 30):
            print("ERROR: cap_actual_pre_midnight_usage: expected 20 minutes used and 30 planned but got {}".format(usage))
            failed = True

        # Without a car_charging_now sensor every minute counts, as before
        print("\n**** Cap actual charging: no sensor ****")
        load(spans((480, 490)), sensors=[])
        failed |= check_none("cap_actual_no_sensor")
        failed |= run_cap_minutes_case("cap_actual_no_sensor", my_predbat, slots, 1, rates_for((480, 510, 4.0), (630, 690, 10.0)), [(630, 650, 10), (660, 670, 10)])

        # Nothing before the first reading is known, nor while the sensor was unknown or unavailable, nor in the 10 minutes
        # before either
        print("\n**** Cap actual charging: no evidence ****")
        load(spans((480, 490), unknown=[(540, 550)]), first=300)
        failed |= check_idle("cap_actual_unknown", list(range(300, 469)) + list(range(490, 529)) + list(range(550, settled)), list(range(-720, 300)) + list(range(469, 490)) + list(range(529, 550)))

        # A gap in the readings of up to 5 minutes (the poll skipped while the plan is calculated) is bridged; a longer
        # one (HA unreachable, a long cycle) counts, as the car may have charged in it, and so do the 10 minutes before
        # it, as a charge that started just before the gap and was reported late can no longer cut them
        print("\n**** Cap actual charging: gaps in the readings ****")
        load(spans(), skip=range(400, 404))
        failed |= check_idle("cap_actual_short_gap", range(-720, settled), [])
        load(spans(), skip=range(400, 410))
        failed |= check_idle("cap_actual_long_gap", list(range(-720, 389)) + list(range(410, settled)), range(389, 410))
        # ...and when the first reading after a gap longer than the lag is charging, which cuts back only 10 minutes from itself
        load(spans((412, 420)), skip=range(400, 412))
        failed |= check_idle("cap_actual_long_gap_charging", list(range(-720, 389)) + list(range(420, settled)), range(389, 420))

        # A restart keeps the record through storage, but the time Predbat was down is not known even when short, and the
        # last 10 minutes before it come off, as a charge reported late can no longer cut them
        print("\n**** Cap actual charging: restart ****")
        store = {}

        class FakeStorage:
            """Storage that keeps what it is given"""

            async def save(self, module, filename, data, format="yaml", expiry=None):
                """Keep data"""
                store[(module, filename)] = json.loads(json.dumps(data))
                return True

            async def load(self, module, filename):
                """Give back what was kept"""
                return store.get((module, filename))

        fake_storage = FakeStorage()
        my_predbat.components = type("Components", (), {"get_component": lambda self, name: fake_storage if name == "storage" else None})()
        try:
            load(spans((480, 490)), restart_at=520)
            failed |= check_idle("cap_actual_restart", list(range(-720, 469)) + list(range(490, 509)) + list(range(520, settled)), list(range(469, 490)) + list(range(509, 520)))
            if not store.get(("predbat", "octopus_cap")):
                print("ERROR: cap_actual_restart: the record was not saved")
                failed = True

            # A cut that failed to save is saved again on the next cycle, though the record has not changed since
            print("\n**** Cap actual charging: a failed save is tried again ****")
            load(spans())
            my_predbat.octopus_cap_save()
            fail_saves = [True]
            real_save = FakeStorage.save

            async def failing_save(self, module, filename, data, format="yaml", expiry=None):
                """Fail while fail_saves is set"""
                if fail_saves:
                    return False
                return await real_save(self, module, filename, data, format=format, expiry=expiry)

            FakeStorage.save = failing_save
            try:
                live[0] = True
                my_predbat.octopus_cap_record(midnight_utc + timedelta(minutes=minutes_now + 1))
                fail_saves.clear()
                my_predbat.octopus_cap_record(midnight_utc + timedelta(minutes=minutes_now + 2), save="cycle")
            finally:
                FakeStorage.save = real_save
            saved_runs = (store.get(("predbat", "octopus_cap")) or {}).get("runs")
            if saved_runs != my_predbat.octopus_cap_runs:
                print("ERROR: cap_actual_save_retry: saved {} but the record is {}".format(saved_runs, my_predbat.octopus_cap_runs))
                failed = True
        finally:
            my_predbat.components = None

        # Built for today's midnight_utc, so never read with the clock a day back (calculate_yesterday() re-running the car plan)
        print("\n**** Cap actual charging: yesterday's clock ****")
        load(spans((480, 490)))
        my_predbat.midnight_utc = midnight_utc - timedelta(days=1)
        failed |= check_none("cap_actual_yesterday")
        my_predbat.midnight_utc = midnight_utc

        # Any car charging is charging for the cap, whichever car has the dispatches, as Predbat cannot tell which charger
        # the dispatched car is on
        print("\n**** Cap actual charging: two cars ****")
        load(spans((480, 490)), spans((490, 500)))
        failed |= check_idle("cap_actual_two_cars", list(range(-720, 469)) + list(range(500, settled)), range(469, 500))
        load(spans((480, 490)), spans((490, 500)), slot_cars=[0])
        failed |= check_idle("cap_actual_two_cars_one_iog", list(range(-720, 469)) + list(range(500, settled)), range(469, 500))
        # ...a car with dispatches but no sensor could be charging in any minute
        load(spans((480, 490)), spans(), sensors=[0])
        failed |= check_none("cap_actual_two_cars_no_sensor")
        # ...including when it only had dispatches after the record was taken without it
        load(spans((480, 490)), spans(), slot_cars=[0], sensors=[0])
        my_predbat.octopus_slots = [["dispatch"], ["dispatch"]]
        my_predbat.octopus_cap_idle = my_predbat.octopus_cap_idle_load()
        failed |= check_none("cap_actual_late_car_no_sensor")
        # ...but a car with no dispatches and no sensor does not stop the saving
        load(spans((480, 490)), spans(), slot_cars=[0], sensors=[0])
        failed |= check_idle("cap_actual_other_car_no_sensor", list(range(-720, 469)) + list(range(490, settled)), range(469, 490))

        # A sensor whose component noted it read the charger a minute before each reading (note_car_charging_now_read())
        # shows the charger as it was 2 minutes back, with a minute for the charger passing a change on: only 2 minutes are
        # cut before a charge start, and only the last 2 are unsettled, rather than 10 (#6532)
        print("\n**** Cap actual charging: a sensor read a minute before ****")
        fast_settled = minutes_now - 2
        load(spans((480, 490)), read=[lambda minute: minute - 1])
        failed |= check_idle("cap_actual_read", list(range(-720, 477)) + list(range(490, fast_settled)), list(range(477, 490)) + list(range(fast_settled, minutes_now + 30)))
        # ...two charge starts, the second after a 7-minute pause, as on the night in #6532: each loses 2 minutes, not 10
        load(spans((480, 490), (497, 505)), read=[lambda minute: minute - 1])
        failed |= check_idle("cap_actual_read_restart", list(range(490, 494)) + list(range(505, fast_settled)), list(range(477, 490)) + list(range(494, 505)))
        # ...a charge the sensor shows from 07:57, read only at 08:01 as the poll waited for the plan, is cut from what the
        # reading before it (07:56) showed
        load(spans((477, 490)), skip=range(477, 481), read=[lambda minute: minute - 1])
        failed |= check_idle("cap_actual_read_poll_paused", list(range(-720, 474)) + list(range(490, fast_settled)), range(474, 490))
        # ...and so is a longer gap in the readings
        load(spans(), skip=range(400, 410), read=[lambda minute: minute - 1])
        failed |= check_idle("cap_actual_read_gap", list(range(-720, 397)) + list(range(410, fast_settled)), range(397, 410))
        # ...but readings the component last had from the charger at 07:30 show nothing after 07:29, however often they
        # are read, so a charge at 08:00 cuts back to then, more than 10 minutes
        load(spans((480, 490)), read=[lambda minute: min(minute - 1, 450)])
        failed |= check_idle("cap_actual_read_stalled", list(range(-720, 449)), range(449, 490))
        # ...and with a second car on a sensor no component reads, every charge start cuts 10 minutes, as that car may
        # already be charging unreported, and the latest 10 minutes stay unsettled
        load(spans((480, 490)), spans(), read=[lambda minute: minute - 1])
        failed |= check_idle("cap_actual_read_and_unread", list(range(-720, 469)) + list(range(490, settled)), list(range(469, 490)) + list(range(settled, minutes_now)))

        # The 15 second poll adds a reading on the real clock, and nothing before the first cycle has set midnight_utc
        print("\n**** Cap actual charging: the poll ****")
        load(spans())
        before = [list(run) for run in my_predbat.octopus_cap_runs]
        my_predbat.midnight_utc = None
        my_predbat.octopus_cap_poll()
        my_predbat.midnight_utc = midnight_utc
        if my_predbat.octopus_cap_runs != before:
            print("ERROR: cap_actual_poll: the poll recorded before midnight_utc was set")
            failed = True
        my_predbat.octopus_cap_poll()
        if not my_predbat.octopus_cap_last or abs(my_predbat.octopus_cap_last[0] - datetime.now(timezone.utc).timestamp()) > 60:
            print("ERROR: cap_actual_poll: the poll should record on the real clock, got {}".format(my_predbat.octopus_cap_last))
            failed = True

        # With no cap (octopus_slot_max 48, the default off IOG-SMB tariffs) nothing is recorded
        print("\n**** Cap actual charging: no cap ****")
        load(spans((480, 490)), slot_max=48)
        failed |= check_none("cap_actual_no_cap")
        if my_predbat.octopus_cap_runs:
            print("ERROR: cap_actual_no_cap: nothing should be recorded")
            failed = True
        # ...and the cap used sensor, published before, is cleared rather than left showing the last figures
        my_predbat.octopus_cap_published = True
        my_predbat.publish_octopus_cap()
        if my_predbat.get_state_wrapper(my_predbat.prefix + ".octopus_cap_used") != 0:
            print("ERROR: cap_actual_no_cap: octopus_cap_used should be cleared to 0")
            failed = True

        # Under the window billing rule the whole planned window is billed whether the car charges or not, so it is counted whole
        print("\n**** Cap actual charging: window billing rule ****")
        load(spans((480, 490)))
        saved_billing = my_predbat.args.get("intelligent_dispatch_billing")
        my_predbat.args["intelligent_dispatch_billing"] = "window"
        try:
            failed |= run_cap_minutes_case("cap_actual_window_billing", my_predbat, slots, 1, rates_for((480, 510, 4.0), (630, 690, 10.0)), [(630, 650, 10), (660, 670, 10)])
        finally:
            if saved_billing is None:
                my_predbat.args.pop("intelligent_dispatch_billing", None)
            else:
                my_predbat.args["intelligent_dispatch_billing"] = saved_billing

        # A completed hour, 08:00-09:00, charged 08:00-08:20 and 08:41-08:55, against a 30-minute cap: the pause, but for
        # the 10 minutes before the reading ahead of the second charge (08:30-08:40), still fits while the budget lasts, the
        # budget runs out at 08:40, and both half hours stay cheap as the car charged in each inside it. The car is billed at
        # peak from 08:40, counted as charging from then, to 08:55 (not the idle 08:55-09:00), and the plan after is over it
        print("\n**** Cap actual charging: the budget runs out inside a completed dispatch ****")
        slots = [dispatch((8, 0), (9, 0)), dispatch((10, 30), (10, 50))]
        load(spans((480, 500), (521, 535)))
        failed |= run_cap_minutes_case("cap_actual_runs_out", my_predbat, slots, 1, rates_for((480, 540, 4.0), (630, 660, 10.0)), [(630, 650, 10)])
        over_cap = sorted(minute for minute in my_predbat.octopus_over_cap_minutes(0, slots) if minute < minutes_now)
        if over_cap != list(range(520, 535)):
            print("ERROR: cap_actual_runs_out: past over-cap minutes should be 520-534 but got {}".format(over_cap))
            failed = True
    finally:
        my_predbat.__dict__.pop("car_charging_now_reading", None)
        for key, value in saved.items():
            setattr(my_predbat, key, value)
        if saved_slot_max is None:
            my_predbat.args.pop("octopus_slot_max", None)
        else:
            my_predbat.args["octopus_slot_max"] = saved_slot_max

    return failed


def run_shared_cap_case(testname, my_predbat, car_slots, octopus_slot_max, expected_rates, expected_car_slots):
    """
    Run every car's dispatches through rate_add_io_slots() and then load_octopus_slots(), car by car,
    checking the rates they build between them and each car's plan as (start, end, average). Fetch plans
    the cars before it builds the rates, but both work the cap out from octopus_slots alone, not from each other
    """
    failed = False
    print("**** Running Test: rate_add_io_slots {} ****".format(testname))
    my_predbat.args["octopus_slot_low_rate"] = True
    my_predbat.args["octopus_slot_max"] = octopus_slot_max
    my_predbat.octopus_slots = [list(slots) for slots in car_slots]
    rates = {minute: 10.0 for minute in range(-96 * 60, 3 * 24 * 60)}
    for car_n in range(len(car_slots)):
        rates = my_predbat.rate_add_io_slots(car_n, rates, my_predbat.octopus_slots[car_n])
    for minute, expected_rate in expected_rates.items():
        if rates.get(minute) != expected_rate:
            print("ERROR: {} minute {} should have rate {} but got {}".format(testname, minute, expected_rate, rates.get(minute)))
            failed = True
    for car_n in range(len(car_slots)):
        plan = [(slot["start"], slot["end"], slot["average"]) for slot in my_predbat.load_octopus_slots(car_n, my_predbat.octopus_slots[car_n], False)]
        if plan != expected_car_slots[car_n]:
            print("ERROR: {} car {} slots should be {} but got {}".format(testname, car_n, expected_car_slots[car_n], plan))
            failed = True
    return failed


def run_shared_cap_tests(my_predbat, midnight_utc, time_format):
    """
    The daily cap is per account, so with two cars on Intelligent Octopus Go their dispatches share one
    allowance, used up earliest first whichever car they are for, in the rates and the car plans alike (#5215)

    Now is 10:00 and the dispatches here are from 13:00 on, in the midday-to-midday period from today's noon,
    but for the across-midday case, which has one starting in the period before.
    """
    failed = False
    saved = {
        key: getattr(my_predbat, key)
        for key in (
            "num_cars",
            "car_charging_soc",
            "car_charging_limit",
            "car_charging_loss",
            "car_charging_rate",
            "rate_max_base",
            "octopus_slots",
            "octopus_surplus",
            "dynamic_load_car_effective",
            "dynamic_load_car_confirmed",
            "dynamic_load_car_confirmed_periods",
            "minutes_now",
            "rate_min_base",
            "rate_import",
        )
    }
    my_predbat.dynamic_load_car_effective = {}  # Neither car cancelled by dynamic load, whatever an earlier test left
    my_predbat.minutes_now = 10 * 60
    my_predbat.rate_min_base = 4
    my_predbat.num_cars = 2
    my_predbat.car_charging_soc = [0.0, 0.0]
    my_predbat.car_charging_limit = [100.0, 100.0]
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_charging_rate = [7.4, 7.4]
    my_predbat.rate_max_base = 10
    my_predbat.octopus_surplus = set()

    def dispatch(start, end, kwh=2.0):
        """A smart-charge dispatch at home between two (hour, minute) times today"""
        start_time = midnight_utc + timedelta(hours=start[0], minutes=start[1])
        end_time = midnight_utc + timedelta(hours=end[0], minutes=end[1])
        return {"start": start_time.strftime(time_format), "end": end_time.strftime(time_format), "charge_in_kwh": kwh, "source": "smart-charge", "location": "AT_HOME"}

    def rates_for(*spans):
        """Expected rates from (start, end, rate) spans of minutes"""
        return {minute: rate for start, end, rate in spans for minute in range(start, end)}

    try:
        # 40 minutes each against a 60-minute cap: car 0's come first and all fit, leaving 20 for car 1.
        # Its plan splits 20 minutes in, and the rates keep the half hour that falls in cheap but not the next
        print("\n**** Shared cap: two cars cannot use more than one allowance ****")
        car_slots = [[dispatch((13, 0), (13, 40))], [dispatch((14, 0), (14, 40))]]
        expected_rates = rates_for((780, 840, 4.0), (840, 870, 4.0), (870, 900, 10.0))
        failed |= run_shared_cap_case("shared_cap_one_allowance", my_predbat, car_slots, 2, expected_rates, [[(780, 820, 4)], [(840, 860, 4), (860, 880, 10)]])

        # Car 1's dispatch at 13:00 comes before car 0's at 15:00, so it takes the whole 60-minute cap,
        # though car 0 is priced and planned first
        print("\n**** Shared cap: earliest dispatch first, whichever car ****")
        car_slots = [[dispatch((15, 0), (16, 0))], [dispatch((13, 0), (14, 0))]]
        expected_rates = rates_for((780, 840, 4.0), (900, 960, 10.0))
        failed |= run_shared_cap_case("shared_cap_earliest_first", my_predbat, car_slots, 2, expected_rates, [[(900, 960, 10)], [(780, 840, 4)]])

        # Car 1's hour last night is in the same midday-to-midday period as car 0's dispatch this morning, and takes the
        # whole 60-minute cap, so car 0's is over the cap in its plan as in the rates (#6483)
        print("\n**** Shared cap: another car's dispatch before midnight ****")
        car_slots = [[dispatch((10, 30), (11, 0))], [dispatch((-2, 0), (-1, 0))]]
        expected_rates = rates_for((-120, -60, 4.0), (630, 660, 10.0))
        failed |= run_shared_cap_case("shared_cap_pre_midnight", my_predbat, car_slots, 2, expected_rates, [[(630, 660, 10)], []])

        # The cars' dispatches take turns, so the budget runs out part-way through car 0's second one
        print("\n**** Shared cap: dispatches interleaved between the cars ****")
        car_slots = [[dispatch((13, 0), (13, 30)), dispatch((15, 0), (15, 40))], [dispatch((14, 0), (14, 30)), dispatch((16, 0), (16, 30))]]
        expected_rates = rates_for((780, 810, 4.0), (840, 870, 4.0), (900, 930, 4.0), (930, 960, 10.0), (960, 990, 10.0))
        failed |= run_shared_cap_case("shared_cap_interleaved", my_predbat, car_slots, 3, expected_rates, [[(780, 810, 4), (900, 930, 4), (930, 940, 10)], [(840, 870, 4), (960, 990, 10)]])

        # The allowance is in clock time: both cars charging 13:00-14:00 use 60 minutes of it, not 120, so with
        # a 90-minute cap car 0's 14:00 dispatch still fits and car 1's at 14:30 is the one over the cap
        print("\n**** Shared cap: fully overlapping dispatches use the allowance once ****")
        car_slots = [[dispatch((13, 0), (14, 0)), dispatch((14, 0), (14, 30))], [dispatch((13, 0), (14, 0)), dispatch((14, 30), (15, 0))]]
        expected_rates = rates_for((780, 870, 4.0), (870, 900, 10.0))
        failed |= run_shared_cap_case("shared_cap_full_overlap", my_predbat, car_slots, 3, expected_rates, [[(780, 840, 4), (840, 870, 4)], [(780, 840, 4), (870, 900, 10)]])

        # Car 1's 13:30-14:30 overlaps car 0's 13:00-14:00 by half an hour: that half hour is cheap for car 1
        # without using more of the 60-minute cap, and the half hour after it is over the cap
        print("\n**** Shared cap: a partial overlap ****")
        car_slots = [[dispatch((13, 0), (14, 0))], [dispatch((13, 30), (14, 30))]]
        expected_rates = rates_for((780, 840, 4.0), (840, 870, 10.0))
        failed |= run_shared_cap_case("shared_cap_partial_overlap", my_predbat, car_slots, 2, expected_rates, [[(780, 840, 4)], [(810, 840, 4), (840, 870, 10)]])

        # Two dispatches from the same minute go to the lower car first. Counted in clock time they share
        # their first half hour, so the 30-minute cap ends at 13:30 whichever car comes first
        print("\n**** Shared cap: dispatches starting at the same minute ****")
        car_slots = [[dispatch((13, 0), (13, 30))], [dispatch((13, 0), (14, 0))]]
        expected_rates = rates_for((780, 810, 4.0), (810, 840, 10.0))
        expected_plans = [[(780, 810, 4)], [(780, 810, 4), (810, 840, 10)]]
        failed |= run_shared_cap_case("shared_cap_same_start", my_predbat, car_slots, 1, expected_rates, expected_plans)
        failed |= run_shared_cap_case("shared_cap_same_start_swapped", my_predbat, car_slots[::-1], 1, expected_rates, expected_plans[::-1])

        # Car 0's 10:30-13:00 belongs to the period up to midday and has 60 minutes of it, car 1's 12:30-13:30
        # to the next. The half hour from 12:30 that car 1 is granted is cheap for car 0 too, though car 0
        # was over its own period's cap there, so its plan agrees with the rates
        print("\n**** Shared cap: an overlap across midday ****")
        car_slots = [[dispatch((10, 30), (13, 0), 5.0)], [dispatch((12, 30), (13, 30))]]
        expected_rates = rates_for((630, 690, 4.0), (690, 750, 10.0), (750, 810, 4.0))
        failed |= run_shared_cap_case("shared_cap_across_midday", my_predbat, car_slots, 2, expected_rates, [[(630, 690, 4), (690, 750, 10), (750, 780, 4)], [(750, 810, 4)]])

        # Another car's dispatch that is not billed off-peak - away from home, or a bump charge - uses none of the cap
        print("\n**** Shared cap: another car's away and bump-charge dispatches use none of it ****")
        away = dict(dispatch((13, 0), (13, 30)), location="AWAY")
        bump = dict(dispatch((13, 30), (14, 0)), source="bump-charge")
        car_slots = [[dispatch((14, 0), (15, 0))], [away, bump]]
        expected_rates = rates_for((780, 840, 10.0), (840, 900, 4.0))
        # A tariff rate unlike rate_max_base, so the bump charge is seen to be priced at the tariff, not over the cap
        my_predbat.rate_import = {**my_predbat.rate_import, **{minute: 7.0 for minute in range(780, 840)}}
        failed |= run_shared_cap_case("shared_cap_not_billed_off_peak", my_predbat, car_slots, 2, expected_rates, [[(840, 900, 4)], [(810, 840, 7.0)]])

        # A car dynamic load has cancelled gets no cheap rate from now, so its dispatch uses none of the cap and the
        # other car's later one gets it all. Rates only: the car plan still counts a cancelled car's minutes (#5215)
        print("\n**** Shared cap: a cancelled car's dispatch uses none of it in the rates ****")
        my_predbat.args["octopus_slot_max"] = 2
        my_predbat.dynamic_load_car_effective = {1: True}
        my_predbat.dynamic_load_car_confirmed = {}
        my_predbat.octopus_slots = [[dispatch((14, 0), (15, 0))], [dispatch((13, 0), (14, 0))]]
        rates = {minute: 10.0 for minute in range(-96 * 60, 3 * 24 * 60)}
        for car_n in range(2):
            rates = my_predbat.rate_add_io_slots(car_n, rates, my_predbat.octopus_slots[car_n])
        for minute, expected_rate in rates_for((780, 840, 10.0), (840, 900, 4.0)).items():
            if rates.get(minute) != expected_rate:
                print("ERROR: shared_cap_cancelled_car minute {} should have rate {} but got {}".format(minute, expected_rate, rates.get(minute)))
                failed = True
        my_predbat.dynamic_load_car_effective = {}

        # Another car's dispatch too short to trust (#5657) is judged against that car's own charging: car 1's
        # unconfirmed one-minute 13:13-13:14 is not cheap and uses none of the 30-minute cap, so car 0's 13:30-14:00
        # gets all of it - even though car 0 itself was seen charging in the 13:00 half hour
        print("\n**** Shared cap: another car's short unconfirmed dispatch uses none of it ****")
        my_predbat.dynamic_load_car_confirmed_periods = {0: {midnight_utc + timedelta(minutes=810)}}
        # A tariff rate unlike rate_max_base and rate_min_base, so car 1's short dispatch is seen to be priced at the tariff
        my_predbat.rate_import = {**my_predbat.rate_import, **{minute: 7.0 for minute in range(780, 840)}}
        car_slots = [[dispatch((13, 30), (14, 0))], [dispatch((13, 13), (13, 14), 0.1)]]
        expected_rates = rates_for((780, 810, 10.0), (810, 840, 4.0))
        failed |= run_shared_cap_case("shared_cap_short_unconfirmed", my_predbat, car_slots, 1, expected_rates, [[(810, 840, 4)], [(793, 794, 7.0)]])
        my_predbat.dynamic_load_car_confirmed_periods = {}

        # The same one-minute dispatch held as running (octopus_held_dispatches()) is exempt from the short test,
        # so it is cheap and its minute comes out of the 30-minute cap before car 0's half hour
        print("\n**** Shared cap: another car's short held dispatch uses its minute ****")
        car_slots = [[dispatch((13, 30), (14, 0))], [dict(dispatch((13, 13), (13, 14), 0.1), held=True)]]
        expected_rates = rates_for((780, 810, 4.0), (810, 840, 4.0))
        failed |= run_shared_cap_case("shared_cap_short_held", my_predbat, car_slots, 1, expected_rates, [[(810, 839, 4), (839, 840, 10)], [(793, 794, 4)]])

        # A second car with no dispatches leaves the first exactly as it is on its own
        print("\n**** Shared cap: a second car with no dispatches changes nothing ****")
        car_slots = [[dispatch((13, 0), (13, 40)), dispatch((14, 0), (14, 40))], []]
        expected_rates = rates_for((780, 840, 4.0), (840, 870, 4.0), (870, 900, 10.0))
        failed |= run_shared_cap_case("shared_cap_second_car_idle", my_predbat, car_slots, 2, expected_rates, [[(780, 820, 4), (840, 860, 4), (860, 880, 10)], []])
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def run_rate_add_io_slots_log_test(my_predbat, midnight_utc, time_format):
    """The slot list is logged in full when it changes and at least hourly, and as one line when it repeats."""
    print("\n**** Test: Intelligent slot list logged only when it changes ****")
    failed = False
    slot_start = midnight_utc + timedelta(hours=2)
    slots = [{"start": slot_start.strftime(time_format), "end": (slot_start + timedelta(minutes=30)).strftime(time_format), "charge_in_kwh": 2.5, "source": "smart-charge", "location": "AT_HOME"}]
    lines = []
    # Put back whatever was there: another test may have left its own log on the shared fixture
    missing = object()
    previous_log = my_predbat.__dict__.get("log", missing)
    my_predbat.log = lambda message, *args, **kwargs: lines.append(str(message))
    try:
        my_predbat.io_slot_log_gate = RepeatLogGate(REPEAT_FULL_LOG_SECONDS)

        def run(slot_list):
            """Run rate_add_io_slots and return the slot lines it logged."""
            lines.clear()
            my_predbat.rate_add_io_slots(0, {minute: 10.0 for minute in range(-24 * 60, 3 * 24 * 60)}, slot_list)
            return [line for line in lines if line.startswith("Octopus: Intelligent slot") and "for day" not in line]

        first = run(slots)
        if len(first) != 1 or "Intelligent slot at" not in first[0]:
            print("ERROR: the first slot list should be logged in full, got {}".format(first))
            failed = True
        repeat = run(slots)
        if len(repeat) != 1 or "same as logged in full at" not in repeat[0] or "1 half-hour slot lines" not in repeat[0]:
            print("ERROR: an unchanged slot list should be one line, got {}".format(repeat))
            failed = True
        changed = [dict(slots[0], charge_in_kwh=3.0)]
        if not any("amount 3.0" in line for line in run(changed)):
            print("ERROR: a changed slot list should be logged in full")
            failed = True
        for entry, (logged_at, wall) in list(my_predbat.io_slot_log_gate.logged.items()):
            my_predbat.io_slot_log_gate.logged[entry] = (logged_at - REPEAT_FULL_LOG_SECONDS, wall)
        if not any("Intelligent slot at" in line for line in run(changed)):
            print("ERROR: an unchanged slot list should be logged in full again after an hour")
            failed = True
        if run([]):
            print("ERROR: no slots should log no slot lines, as before")
            failed = True
    finally:
        if previous_log is missing:
            del my_predbat.log
        else:
            my_predbat.log = previous_log
    return failed
