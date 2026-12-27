# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from datetime import datetime

import yaml

from utils import yaml_time_to_string


def assert_rates(rates, start_minute, end_minute, expect_rate):
    """
    Assert rates
    """
    end_minute = min(end_minute, len(rates))
    for minute in range(start_minute, end_minute):
        if rates[minute] != expect_rate:
            print("ERROR: Rate at minute {} should be {} got {}".format(minute, expect_rate, rates[minute]))
            results_short = {}
            for i in range(0, 48 * 60, 30):
                results_short[i] = rates[i]
            print("Rates: {}".format(results_short))
            return 1
    return 0


def test_basic_rates(my_predbat):
    """
    Test for basic rates function

    rates = basic_rates(self, info, rtype, prev=None, rate_replicate={}):
    """
    failed = 0

    old_midnight_utc = my_predbat.midnight_utc
    my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime("2025-07-05T00:00:00", "%Y-%m-%dT%H:%M:%S"))

    print("*** Running test: Simple rate1")
    simple_rate = [
        {"rate": 5},
        {
            "rate": 10,
            "start": "17:00:00",
            "end": "19:00:00",
        },
    ]
    results = my_predbat.basic_rates(simple_rate, "import")
    results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)

    failed |= assert_rates(results, 0, 17 * 60, 5)
    failed |= assert_rates(results, 17 * 60, 19 * 60, 10)
    failed |= assert_rates(results, 19 * 60, 24 * 60 + 17 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 17 * 60, 24 * 60 + 19 * 60, 10)

    print("*** Running test: Simple rate2")
    simple_rate2 = [{"rate": 5}, {"rate": 10, "start": "17:00:00", "end": "19:00:00", "day_of_week": 7}, {"rate": 9, "start": "17:00:00", "end": "19:00:00", "day_of_week": "5,6"}]
    results = my_predbat.basic_rates(simple_rate2, "import")
    results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)

    failed |= assert_rates(results, 0, 17 * 60, 5)
    failed |= assert_rates(results, 17 * 60, 19 * 60, 9)
    failed |= assert_rates(results, 19 * 60, 24 * 60 + 17 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 17 * 60, 24 * 60 + 19 * 60, 10)

    print("*** Running test: Simple rate3")
    simple_rate3 = [
        {"rate": 10, "start": "01:00:00", "end": "17:00:00"},
        {
            "rate": 5,
            "start": "17:00:00",
            "end": "01:00:00",
        },
    ]
    results = my_predbat.basic_rates(simple_rate3, "import")
    results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)
    failed |= assert_rates(results, 0, 1 * 60, 5)
    failed |= assert_rates(results, 1 * 60, 17 * 60, 10)
    failed |= assert_rates(results, 17 * 60, 25 * 60, 5)
    failed |= assert_rates(results, 25 * 60, 17 * 60 + 24 * 60, 10)
    failed |= assert_rates(results, 17 * 60 + 24 * 60, 48 * 60, 5)

    print("*** Running test: Simple rate4")
    rate_override = [{"start": "12:00:00", "end": "13:00:00", "rate_increment": 1}]
    results = my_predbat.basic_rates(simple_rate2, "import")
    results = my_predbat.basic_rates(rate_override, "import", prev=results)
    failed |= assert_rates(results, 0, 12 * 60, 5)
    failed |= assert_rates(results, 12 * 60, 13 * 60, 6)
    failed |= assert_rates(results, 13 * 60, 17 * 60, 5)
    failed |= assert_rates(results, 17 * 60, 19 * 60, 9)
    failed |= assert_rates(results, 19 * 60, 24 * 60 + 12 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 12 * 60, 24 * 60 + 13 * 60, 6)
    failed |= assert_rates(results, 24 * 60 + 13 * 60, 24 * 60 + 17 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 17 * 60, 24 * 60 + 19 * 60, 10)

    print("*** Running test: Simple rate5")
    rate_override = [{"start": "12:00:00", "end": "13:00:00", "rate_increment": 1, "date": my_predbat.midnight_utc.strftime("%Y-%m-%d")}]
    print(rate_override)
    results = my_predbat.basic_rates(simple_rate2, "import")
    results = my_predbat.basic_rates(rate_override, "import", prev=results)
    failed |= assert_rates(results, 0, 12 * 60, 5)
    failed |= assert_rates(results, 12 * 60, 13 * 60, 6)
    failed |= assert_rates(results, 13 * 60, 17 * 60, 5)
    failed |= assert_rates(results, 17 * 60, 19 * 60, 9)
    failed |= assert_rates(results, 19 * 60, 24 * 60 + 12 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 12 * 60, 24 * 60 + 13 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 13 * 60, 24 * 60 + 17 * 60, 5)
    failed |= assert_rates(results, 24 * 60 + 17 * 60, 24 * 60 + 19 * 60, 10)

    # Test 6: Midnight-spanning off-peak with day_of_week (Dutch tariff scenario)
    # Weekdays: 07:00-22:00 = 14 cent (peak), 22:00-07:00 = 8 cent (off-peak spans midnight)
    # Weekends: All day 8 cent flat rate
    # Simulate Saturday afternoon at 14:00
    print("*** Running test: Simple rate6 - Midnight spanning with day_of_week (Saturday afternoon)")
    my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime("2025-07-05T00:00:00", "%Y-%m-%dT%H:%M:%S"))  # Saturday (day 6)
    old_minutes_now = my_predbat.minutes_now
    my_predbat.minutes_now = 14 * 60  # 14:00 Saturday afternoon
    # Tests 6 and 7 also assert the third day - pin the forecast length so it lies inside the horizon,
    # and the future rate offset so any replicated minute is comparable against the tariff's own rates
    old_forecast_minutes = my_predbat.forecast_minutes
    old_rate_offset_import = my_predbat.metric_future_rate_offset_import
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.metric_future_rate_offset_import = 0
    dutch_rate = [
        {"start": "07:00:00", "end": "22:00:00", "rate": 14.0, "day_of_week": "1,2,3,4,5"},  # Weekday peak
        {"start": "22:00:00", "end": "07:00:00", "rate": 8.0, "day_of_week": "1,2,3,4,5"},  # Weekday off-peak (spans midnight)
        {"rate": 8.0, "day_of_week": "6,7"},  # Weekend flat rate
    ]
    results = my_predbat.basic_rates(dutch_rate, "import")
    results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)

    # Day 1 (Saturday): All day = 8 (weekend flat rate)
    failed |= assert_rates(results, 0, 24 * 60, 8)  # All day Saturday = 8

    # Day 2 (Sunday): All day = 8 (weekend flat rate)
    failed |= assert_rates(results, 24 * 60, 48 * 60, 8)  # All day Sunday = 8

    # Day 3 (Monday): the weekday pattern must survive 48 hours out (issue #5168). basic_rates()
    # used to seed that day with a write that ignored day_of_week, so the weekend rule, being
    # processed last, flattened Monday to the weekend rate and erased the weekday peak
    failed |= assert_rates(results, 48 * 60, 48 * 60 + 7 * 60, 8)  # 00:00-07:00 off-peak
    failed |= assert_rates(results, 48 * 60 + 7 * 60, 48 * 60 + 22 * 60, 14)  # 07:00-22:00 peak
    failed |= assert_rates(results, 48 * 60 + 22 * 60, 72 * 60, 8)  # 22:00-24:00 off-peak

    # Test 7: Monday (weekday) - peak/off-peak pattern
    print("*** Running test: Simple rate7 - Weekday peak/off-peak pattern")
    my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime("2025-07-07T00:00:00", "%Y-%m-%dT%H:%M:%S"))  # Monday (day 1)
    my_predbat.minutes_now = 14 * 60  # 14:00 Monday afternoon
    results = my_predbat.basic_rates(dutch_rate, "import")
    results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)

    # Day 1 (Monday): 00:00-07:00 = 8 (off-peak from previous night), 07:00-22:00 = 14 (peak), 22:00-24:00 = 8 (off-peak)
    failed |= assert_rates(results, 0, 7 * 60, 8)  # 00:00-07:00 off-peak
    failed |= assert_rates(results, 7 * 60, 22 * 60, 14)  # 07:00-22:00 peak
    failed |= assert_rates(results, 22 * 60, 24 * 60, 8)  # 22:00-24:00 off-peak

    # Day 2 (Tuesday): Same pattern as Monday
    failed |= assert_rates(results, 24 * 60, 24 * 60 + 7 * 60, 8)  # 00:00-07:00 off-peak
    failed |= assert_rates(results, 24 * 60 + 7 * 60, 24 * 60 + 22 * 60, 14)  # 07:00-22:00 peak
    failed |= assert_rates(results, 24 * 60 + 22 * 60, 48 * 60, 8)  # 22:00-24:00 off-peak

    # Day 3 (Wednesday): same again with midnight on a weekday, where the weekend rule must leave
    # the third day alone rather than flatten it (issue #5168)
    failed |= assert_rates(results, 48 * 60, 48 * 60 + 7 * 60, 8)  # 00:00-07:00 off-peak
    failed |= assert_rates(results, 48 * 60 + 7 * 60, 48 * 60 + 22 * 60, 14)  # 07:00-22:00 peak
    failed |= assert_rates(results, 48 * 60 + 22 * 60, 72 * 60, 8)  # 22:00-24:00 off-peak

    my_predbat.minutes_now = old_minutes_now
    my_predbat.midnight_utc = old_midnight_utc
    my_predbat.forecast_minutes = old_forecast_minutes
    my_predbat.metric_future_rate_offset_import = old_rate_offset_import

    # Test 8: predbat_manual_api rate override only marks the actually-overridden window in
    # rate_replicate, not the whole day (issue #2578). get_manual_api() returns each override
    # wrapped as {"index": ..., "value": {...}} - before the fix, basic_rates() used that wrapper
    # directly as if it were the flat {"start", "end", "rate"} shape, so every lookup missed,
    # falling through to the "00:00:00" start/end default (which wraps to a full 24-hour range
    # since end<=start) and rate_increment=True/rate=0 (a real no-op on the rate value, but not on
    # the marker) - silently flagging every minute of the day as overridden.
    print("*** Running test: Manual API rate override marker scoping (issue #2578)")
    old_manual_api = my_predbat.manual_api
    my_predbat.manual_api = ["rates_import_override?start=17:00:00&end=19:00:00&rate=0"]
    try:
        info = my_predbat.get_arg("rates_import_override", [], indirect=False)
        base_rates = {minute: 25.0 for minute in range(-24 * 60, 48 * 60)}
        rate_replicate = {}
        results = my_predbat.basic_rates(info, "rates_import_override", base_rates, rate_replicate)

        if results.get(17 * 60 + 30) != 0.0:
            print(f"ERROR: Expected the overridden rate at 17:30 to be 0.0, got {results.get(17 * 60 + 30)}")
            failed = 1
        if results.get(10 * 60) != 25.0:
            print(f"ERROR: Expected the unaffected rate at 10:00 to stay 25.0, got {results.get(10 * 60)}")
            failed = 1
        if 10 * 60 in rate_replicate:
            print(f"ERROR: Expected minute 10:00 to NOT be marked as overridden, got {rate_replicate.get(10 * 60)!r}")
            failed = 1
        if 17 * 60 + 30 not in rate_replicate:
            print("ERROR: Expected minute 17:30 to be marked as overridden")
            failed = 1
        # Every 24-hour period the override recurs in should mark exactly its own 120-minute
        # window (17:00-19:00), never the whole day either side of it
        for minute in (0, 6 * 60, 16 * 60 + 59, 19 * 60, 20 * 60, 23 * 60 + 59):
            if minute in rate_replicate:
                print(f"ERROR: Minute {minute} outside the override window should not be marked, got {rate_replicate.get(minute)!r}")
                failed = 1
    finally:
        my_predbat.manual_api = old_manual_api

    # Test 9: manual API override is actually applied when it isn't already present in `info`
    # (e.g. rates_import, which - unlike rates_import_override - get_arg() never pre-merges).
    # This is the append branch of basic_rates()'s manual_items dedup loop.
    print("*** Running test: Manual API override applied when not pre-merged into info")
    old_manual_api = my_predbat.manual_api
    my_predbat.manual_api = ["rates_import?start=17:00:00&end=19:00:00&rate=3.5"]
    try:
        base_rates = {minute: 25.0 for minute in range(-24 * 60, 48 * 60)}
        rate_replicate = {}
        results = my_predbat.basic_rates([], "rates_import", base_rates, rate_replicate)

        if results.get(17 * 60 + 30) != 3.5:
            print(f"ERROR: Expected manual API override rate 3.5 at 17:30, got {results.get(17 * 60 + 30)}")
            failed = 1
        if results.get(10 * 60) != 25.0:
            print(f"ERROR: Expected the unaffected rate at 10:00 to stay 25.0, got {results.get(10 * 60)}")
            failed = 1
    finally:
        my_predbat.manual_api = old_manual_api

    # Test 10: a manual API override with an empty rate value (e.g. "...&rate=" with nothing after
    # the "=") must not crash basic_rates() - it should be treated as a bad rate and skipped.
    print("*** Running test: Manual API override with empty rate value does not crash")
    old_manual_api = my_predbat.manual_api
    my_predbat.manual_api = ["rates_import?start=17:00:00&end=19:00:00&rate="]
    try:
        base_rates = {minute: 25.0 for minute in range(-24 * 60, 48 * 60)}
        rate_replicate = {}
        try:
            results = my_predbat.basic_rates([], "rates_import", base_rates, rate_replicate)
        except IndexError as e:
            print(f"ERROR: basic_rates() raised IndexError on an empty manual API rate value: {e}")
            failed = 1
        else:
            if results.get(17 * 60 + 30) != 25.0:
                print(f"ERROR: Expected the bad override to be skipped, leaving 25.0 at 17:30, got {results.get(17 * 60 + 30)}")
                failed = 1
    finally:
        my_predbat.manual_api = old_manual_api

    # Test 11: include_manual_api=False (used by tariff comparison and annual replay, which
    # simulate a tariff other than the live one) must keep the live system's manual API overrides
    # out of the simulated result, even though `info` doesn't already contain them.
    print("*** Running test: include_manual_api=False keeps live overrides out of simulated tariffs")
    old_manual_api = my_predbat.manual_api
    my_predbat.manual_api = ["rates_import_override?start=17:00:00&end=19:00:00&rate=0"]
    try:
        base_rates = {minute: 25.0 for minute in range(-24 * 60, 48 * 60)}
        rate_replicate = {}
        results = my_predbat.basic_rates([], "rates_import_override", base_rates, rate_replicate, include_manual_api=False)

        if results.get(17 * 60 + 30) != 25.0:
            print(f"ERROR: Live manual API override leaked into a simulated tariff at 17:30, got {results.get(17 * 60 + 30)}")
            failed = 1
    finally:
        my_predbat.manual_api = old_manual_api

    # Test 12: a manual API override in the flat "command=value" shorthand form (rather than the
    # documented "command?start=...&end=...&rate=..." form) is not a usable rate override - it
    # must be reported via record_status(had_errors=True), not silently dropped.
    print("*** Running test: Manual API override in unsupported shorthand form is reported, not silently dropped")
    old_manual_api = my_predbat.manual_api
    old_had_errors = my_predbat.had_errors
    my_predbat.manual_api = ["rates_import=5"]
    my_predbat.had_errors = False
    try:
        base_rates = {minute: 25.0 for minute in range(-24 * 60, 48 * 60)}
        rate_replicate = {}
        results = my_predbat.basic_rates([], "rates_import", base_rates, rate_replicate)

        if not my_predbat.had_errors:
            print("ERROR: Expected had_errors to be set when a shorthand-form manual API rate override is ignored")
            failed = 1
        if results.get(10 * 60) != 25.0:
            print(f"ERROR: Expected the unusable override to be ignored, leaving 25.0 at 10:00, got {results.get(10 * 60)}")
            failed = 1
    finally:
        my_predbat.manual_api = old_manual_api
        my_predbat.had_errors = old_had_errors

    # Test 13: the export config from issue #5168 - weekday rules covering the day plus a weekend
    # catch-all. The weekend rule is processed last, and before the fix its seeding write for the
    # day beyond the ones basic_rates() modelled ignored day_of_week, so it flattened that day to
    # the weekend rate and the weekday peaks vanished 48 hours out
    print("*** Running test: Weekend day_of_week rule must not flatten future weekdays (issue #5168)")
    saved_midnight_utc = my_predbat.midnight_utc
    my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime("2025-07-06T00:00:00", "%Y-%m-%dT%H:%M:%S"))  # Sunday, so the third day is Tuesday
    try:
        weekend_catch_all = [
            {"start": "00:00:00", "end": "06:59:59", "rate": 11.5, "day_of_week": "1,2,3,4,5"},
            {"start": "07:00:00", "end": "08:59:59", "rate": 23.0, "day_of_week": "1,2,3,4,5"},
            {"start": "09:00:00", "end": "16:59:59", "rate": 11.5, "day_of_week": "1,2,3,4,5"},
            {"start": "17:00:00", "end": "20:59:59", "rate": 23.0, "day_of_week": "1,2,3,4,5"},
            {"start": "21:00:00", "end": "23:59:59", "rate": 11.5, "day_of_week": "1,2,3,4,5"},
            {"start": "00:00:00", "end": "23:59:59", "rate": 11.5, "day_of_week": "6,7"},
        ]
        results = my_predbat.basic_rates(weekend_catch_all, "export")
        results, results_replicated = my_predbat.rate_replicate(results, is_import=False, is_gas=False)

        # Day 3 (Tuesday) must keep the weekday peaks. The rules end on :59:59, which floors to the
        # :59 minute, and the window excludes its end minute - so each rule leaves its final minute
        # (06:59, 08:59, ...) to rate_replicate(). Assert the interiors, which the rules write
        failed |= assert_rates(results, 48 * 60, 48 * 60 + 6 * 60 + 59, 11.5)  # 00:00-07:00 off-peak
        failed |= assert_rates(results, 48 * 60 + 7 * 60, 48 * 60 + 8 * 60 + 59, 23.0)  # 07:00-09:00 peak
        failed |= assert_rates(results, 48 * 60 + 9 * 60, 48 * 60 + 16 * 60 + 59, 11.5)  # 09:00-17:00 off-peak
        failed |= assert_rates(results, 48 * 60 + 17 * 60, 48 * 60 + 20 * 60 + 59, 23.0)  # 17:00-21:00 peak
        failed |= assert_rates(results, 48 * 60 + 21 * 60, 48 * 60 + 23 * 60 + 59, 11.5)  # 21:00-24:00 off-peak
    finally:
        my_predbat.midnight_utc = saved_midnight_utc

    # Test 14: every day out to the end of the horizon rate_replicate() covers keeps its own weekday's
    # pattern, whichever order the rules are listed in. rate_replicate() fills a missing minute from
    # the same time of day 24 hours earlier and knows nothing about day_of_week, so any day left to
    # it takes the previous day's pattern - Monday copying Sunday's flat rate, say. The weekday
    # off-peak differs from the weekend rate so the early hours of the midnight-spanning window are
    # checked too, and the peak carries a load_scaling to check that write follows the same days
    print("*** Running test: day_of_week honoured on every day of the horizon, in either rule order (issue #5168)")
    saved_midnight_utc = my_predbat.midnight_utc
    saved_forecast_minutes = my_predbat.forecast_minutes
    saved_rate_offset_import = my_predbat.metric_future_rate_offset_import
    saved_load_scaling_dynamic = my_predbat.load_scaling_dynamic
    # rate_replicate() then runs to the end of the fifth day, and replicated minutes stay comparable
    my_predbat.forecast_minutes = 72 * 60
    my_predbat.metric_future_rate_offset_import = 0
    try:
        weekday_rules = [
            {"start": "07:00:00", "end": "22:00:00", "rate": 14.0, "day_of_week": "1,2,3,4,5", "load_scaling": 1.5},
            {"start": "22:00:00", "end": "07:00:00", "rate": 12.0, "day_of_week": "1,2,3,4,5"},
        ]
        weekend_rule = [{"rate": 8.0, "day_of_week": "6,7"}]
        for midnight in ("2025-07-04", "2025-07-05"):  # Friday and Saturday
            for rules in (weekday_rules + weekend_rule, weekend_rule + weekday_rules):
                my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime(midnight, "%Y-%m-%d"))
                my_predbat.load_scaling_dynamic = {}
                results = my_predbat.basic_rates(rules, "import")
                results, results_replicated = my_predbat.rate_replicate(results, is_import=True, is_gas=False)
                for day in range(5):
                    day_start = day * 24 * 60
                    if (my_predbat.midnight_utc.weekday() + day) % 7 >= 5:
                        failed |= assert_rates(results, day_start, day_start + 24 * 60, 8.0)
                        expect_scaling = None
                    else:
                        failed |= assert_rates(results, day_start, day_start + 7 * 60, 12.0)
                        failed |= assert_rates(results, day_start + 7 * 60, day_start + 22 * 60, 14.0)
                        failed |= assert_rates(results, day_start + 22 * 60, day_start + 24 * 60, 12.0)
                        expect_scaling = 1.5
                    scaling = my_predbat.load_scaling_dynamic.get(day_start + 12 * 60)
                    if scaling != expect_scaling:
                        print("ERROR: load_scaling at noon on day {} from midnight {} should be {} got {}".format(day, midnight, expect_scaling, scaling))
                        failed = 1
    finally:
        my_predbat.midnight_utc = saved_midnight_utc
        my_predbat.forecast_minutes = saved_forecast_minutes
        my_predbat.metric_future_rate_offset_import = saved_rate_offset_import
        my_predbat.load_scaling_dynamic = saved_load_scaling_dynamic

    # Test 15: yesterday's minutes are filtered against yesterday's weekday. The day offset was
    # int(minute / 1440), which truncates towards zero, so every minute of yesterday bar its first
    # was checked against today's weekday instead
    print("*** Running test: yesterday's rates follow yesterday's day_of_week")
    saved_midnight_utc = my_predbat.midnight_utc
    my_predbat.midnight_utc = my_predbat.local_tz.localize(datetime.strptime("2025-07-07T00:00:00", "%Y-%m-%dT%H:%M:%S"))  # Monday, so yesterday is Sunday
    try:
        results = my_predbat.basic_rates([{"rate": 14.0, "day_of_week": "1,2,3,4,5"}, {"rate": 8.0, "day_of_week": "6,7"}], "import")
        failed |= assert_rates(results, -24 * 60, 0, 8.0)
        failed |= assert_rates(results, 0, 24 * 60, 14.0)
    finally:
        my_predbat.midnight_utc = saved_midnight_utc

    # Test 16: a rate_increment rule adds to the rate already there on every day it is stamped on,
    # including the days past the two modelled explicitly - the seeding write for the third day
    # used to assign the bare increment there
    print("*** Running test: rate_increment adds to the base rate on every day")
    results = my_predbat.basic_rates([{"rate": 10.0}, {"start": "17:00:00", "end": "19:00:00", "rate_increment": 5.0}], "import")
    for day in range(3):
        failed |= assert_rates(results, day * 24 * 60 + 17 * 60, day * 24 * 60 + 19 * 60, 15.0)
        failed |= assert_rates(results, day * 24 * 60 + 19 * 60, day * 24 * 60 + 20 * 60, 10.0)

    # Test 17: unquoted times in apps.yaml. YAML 1.1 reads 16:00:00 as the integer 57600 and 23:30 as 1410, but
    # leaves 06:00:00 a string, and basic_rates() raised on the integers. That aborted every update cycle for a
    # live rate, and the whole tariff comparison for a compare_list entry
    print("*** Running test: Unquoted times that YAML reads as integers")
    unquoted = yaml.safe_load("[{rate: 9, start: 00:00:00, end: 16:00:00}, {rate: 16, start: 16:00:00, end: 19:00:00}, {rate: 9, start: 19:00, end: 24:00:00}]")
    if not isinstance(unquoted[1]["start"], int):
        print("ERROR: this test needs YAML to read an unquoted 16:00:00 as an integer, got {!r}".format(unquoted[1]["start"]))
        failed = 1
    quoted = [{"rate": 9, "start": "00:00:00", "end": "16:00:00"}, {"rate": 16, "start": "16:00:00", "end": "19:00:00"}, {"rate": 9, "start": "19:00", "end": "24:00:00"}]
    results = my_predbat.basic_rates(unquoted, "rates_export")
    failed |= assert_rates(results, 0, 16 * 60, 9)
    failed |= assert_rates(results, 16 * 60, 19 * 60, 16)
    failed |= assert_rates(results, 19 * 60, 24 * 60, 9)
    if results != my_predbat.basic_rates(quoted, "rates_export"):
        print("ERROR: unquoted times should give the same rates as quoted ones")
        failed = 1

    # Every time YAML turns into an integer converts back to the time that was written
    for minute in range(60, 24 * 60 + 1):
        for text in ("{}:{:02d}".format(minute // 60, minute % 60), "{}:{:02d}:00".format(minute // 60, minute % 60)):
            expected = "{:02d}:{:02d}".format(minute // 60, minute % 60) + (":00" if text.count(":") == 2 else "")
            value = yaml.safe_load(text)
            if yaml_time_to_string(value) != expected:
                print("ERROR: time {} read by YAML as {!r} should convert to {} got {}".format(text, value, expected, yaml_time_to_string(value)))
                failed = 1

    # An integer that is not a time is warned about and skipped, not raised on
    results = my_predbat.basic_rates([{"rate": 5}, {"rate": 10, "start": 8, "end": 2000}], "import")
    failed |= assert_rates(results, 0, 24 * 60, 5)

    # A missing forecast still uses the established empty-forecast placeholders.
    start = my_predbat.minutes_now
    negative_rates = {start: -30, start + 1: -10}
    assert my_predbat.rate_minmax(negative_rates) == (-30, -10, -20, start, start + 1)
    assert my_predbat.rate_minmax({start: 200000})[:3] == (200000, 200000, 200000)
    assert my_predbat.rate_minmax({}) == (99999, 0, 0, 0, 0)
    assert my_predbat.rate_minmax_excluding_saving({start: -30, start + 1: 100}, {start + 1}, negative_rates) == (-30, -10, -20)

    # Two distinct windows on each side of the old rate scan bounds.
    for prices, threshold, find_high in (((100, 120), 99, True), ((-120, -100), -99, False)):
        rates = {start + index * 60 + minute: price for index, price in enumerate(prices) for minute in range(30)}
        windows, lowest, highest = my_predbat.rate_scan_window(rates, 5, threshold, find_high, start_minute=start)
        actual = ([window["average"] for window in windows], lowest, highest)
        expected = (list(prices), min(prices), max(prices))
        if actual != expected:
            print("ERROR: rate scan expected {}, got {}".format(expected, actual))
            failed = 1

    # An empty rate scan returns infinite bounds, not tariff prices.
    actual = my_predbat.rate_scan_window({}, 5, 0, False, start_minute=start)
    assert actual == ([], float("inf"), -float("inf")), "Empty rate scan returned {}".format(actual)

    return failed
