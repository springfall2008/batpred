# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

from datetime import datetime, timedelta, timezone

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

    # A small dip away from local midnight is still a glitch, not a reset: 23:59 UTC is 00:59 CET
    now = datetime(2024, 12, 3, 2, 0, tzinfo=CET)
    history = [
        {"state": "0.3", "last_updated": "2024-12-02T23:00:03+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.5", "last_updated": "2024-12-02T23:30:00+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.45", "last_updated": "2024-12-02T23:59:30+00:00", "attributes": {"unit_of_measurement": "kWh"}},
        {"state": "0.6", "last_updated": "2024-12-03T00:30:00+00:00", "attributes": {"unit_of_measurement": "kWh"}},
    ]
    got = today_from(history, now)
    if got != 0.3:
        print("ERROR: dip at 00:59 local - counted today {} expected 0.3 (0.3 -> 0.6, the dip ignored)".format(got))
        failed = True

    return failed
