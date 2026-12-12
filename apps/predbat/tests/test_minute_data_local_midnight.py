# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

from datetime import datetime, timedelta, timezone

import pytz

from utils import minute_data, get_now_from_cumulative

CET = timezone(timedelta(hours=1))


def daily_counter_history(reset_utc, prev_total, readings):
    """A daily kWh counter as Home Assistant records it: yesterday's last value, the reset to 0 just after
    local midnight, then today's readings, each (UTC time string, value)"""
    history = [{"state": str(prev_total), "last_updated": "2024-12-02T10:27:40+00:00", "attributes": {"unit_of_measurement": "kWh"}}]
    history.append({"state": "0.0", "last_updated": reset_utc, "attributes": {"unit_of_measurement": "kWh"}})
    for stamp, value in readings:
        history.append({"state": str(value), "last_updated": stamp, "attributes": {"unit_of_measurement": "kWh"}})
    return history


def today_from(history, now):
    """kWh counted today, as Fetch reads a cumulative history (export_today_now and friends)"""
    data, _ = minute_data(history, 2, now, "state", "last_updated", backwards=True, smoothing=True, clean_increment=True, required_unit="kWh")
    minutes_today = now.hour * 60 + now.minute
    return round(get_now_from_cumulative(data, minutes_today, backwards=True), 3)


EXPORT_READINGS = [
    ("2024-12-03T17:01:11+00:00", 0.01),
    ("2024-12-03T17:05:13+00:00", 0.11),
    ("2024-12-03T17:10:14+00:00", 0.23),
    ("2024-12-03T17:15:14+00:00", 0.41),
    ("2024-12-03T17:20:15+00:00", 0.61),
]


def test_minute_data_local_midnight(my_predbat):
    """
    A daily counter that resets at local midnight keeps what it counts after the reset, in a time zone ahead of UTC.

    The reset of a counter that read less than 1 kWh is recognised only near midnight. That check read the record's UTC
    clock, so in CET (midnight = 23:00 UTC) the reset looked like a small dip, was flattened to yesterday's total, and
    the new day's readings counted only once they passed it.
    """
    failed = False
    print("**** Testing minute_data local midnight reset ****")

    # CET: reset at 00:00:03 local = 23:00:03 UTC, yesterday ended at 0.67 kWh, 0.61 kWh counted by 18:20 local
    now = datetime(2024, 12, 3, 18, 20, tzinfo=CET)
    history = daily_counter_history("2024-12-02T23:00:03+00:00", 0.67, EXPORT_READINGS)
    got = today_from(history, now)
    if got != 0.61:
        print("ERROR: CET reset below 1 kWh - counted today {} expected 0.61".format(got))
        failed = True

    # The same day in UTC (midnight = 00:00 UTC) already worked and must stay the same
    now_utc = datetime(2024, 12, 3, 17, 20, tzinfo=timezone.utc)
    readings_utc = [(stamp.replace("T17:", "T16:"), value) for stamp, value in EXPORT_READINGS]
    history_utc = daily_counter_history("2024-12-03T00:00:03+00:00", 0.67, readings_utc)
    got = today_from(history_utc, now_utc)
    if got != 0.61:
        print("ERROR: UTC reset below 1 kWh - counted today {} expected 0.61".format(got))
        failed = True

    # Europe/London in summer time: local midnight is 23:00 UTC (pytz zone, as Predbat passes it)
    london = pytz.timezone("Europe/London")
    now = london.localize(datetime(2024, 7, 3, 18, 20))
    readings_bst = [(stamp.replace("2024-12-03", "2024-07-03"), value) for stamp, value in EXPORT_READINGS]
    history = daily_counter_history("2024-07-02T23:00:03+00:00", 0.67, readings_bst)
    got = today_from(history, now)
    if got != 0.61:
        print("ERROR: BST reset at local midnight - counted today {} expected 0.61".format(got))
        failed = True

    # ...and a counter that resets on UTC midnight there (an inverter clock without DST), 01:00 local: still a reset
    readings_utc_clock = [(stamp.replace("2024-12-03T17:", "2024-07-03T16:"), value) for stamp, value in EXPORT_READINGS]
    history = daily_counter_history("2024-07-03T00:00:03+00:00", 0.67, readings_utc_clock)
    got = today_from(history, london.localize(datetime(2024, 7, 3, 17, 20)))
    if got != 0.61:
        print("ERROR: BST, counter resetting at UTC midnight - counted today {} expected 0.61".format(got))
        failed = True

    # West of UTC: America/New_York, local midnight 05:00 UTC
    new_york = pytz.timezone("America/New_York")
    readings_ny = [(stamp.replace("T17:", "T22:"), value) for stamp, value in EXPORT_READINGS]
    history = daily_counter_history("2024-12-03T05:00:03+00:00", 0.67, readings_ny)
    got = today_from(history, new_york.localize(datetime(2024, 12, 3, 17, 20)))
    if got != 0.61:
        print("ERROR: New York reset at local midnight - counted today {} expected 0.61".format(got))
        failed = True

    # A glitch to 0 at midday (away from midnight on both clocks) is still not a reset: only the real rise counts
    now = datetime(2024, 12, 3, 14, 0, tzinfo=CET)
    history = [
        {"state": "0.2", "last_updated": "2024-12-02T23:00:03+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.5", "last_updated": "2024-12-03T10:30:00+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.0", "last_updated": "2024-12-03T11:00:30+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.6", "last_updated": "2024-12-03T12:30:00+00:00", "attributes": {"unit_of_measurement": "kWh"}},
    ]
    got = today_from(history, now)
    if got != 0.4:
        print("ERROR: glitch to 0 at midday - counted today {} expected 0.4 (0.2 -> 0.6, the glitch ignored)".format(got))
        failed = True

    return failed
