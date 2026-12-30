# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for Plan.record_length(), which sets how far ahead the plan is scored (end_record).

The record runs forecast_plan_hours from the start of the next cheap charge and stops just before the repeat of
that charge, which is left outside the record and not scored. While a cheap window was running, the record used to
be anchored on that window's end, so it stopped just after the next window closed: the next window's charge was
scored but none of the load it covers, and the plan showed it as a freeze until the running window ended (#6877).
"""

DAY = 24 * 60


def hhmm(day, hour, minute=0):
    """Absolute minute for a day offset and a time of day."""
    return day * DAY + hour * 60 + minute


def daily_windows(start_hour, start_minute, length_minutes, price, days, first_day=0):
    """One charge window a day at the same time and price, as (start, end, price) tuples."""
    return [(hhmm(day, start_hour, start_minute), hhmm(day, start_hour, start_minute) + length_minutes, price) for day in range(first_day, first_day + days)]


def half_hour_slots(day_prices):
    """Half-hour charge windows from a list of {hour: price} per day, as (start, end, price) tuples."""
    windows = []
    for day, prices in enumerate(day_prices):
        for hour in sorted(prices):
            windows.append((hhmm(day, hour), hhmm(day, hour, 30), prices[hour]))
    return windows


def time_text(minute):
    """Format an absolute minute as day and time for messages."""
    day, rest = divmod(minute, DAY)
    return "d{} {:02d}:{:02d}".format(day, rest // 60, rest % 60)


# Intelligent Octopus Go: 23:30-05:30 every night. The running window started the night before, so it is listed from
# midnight today, and a car dispatch has extended it to 06:00 - the shape in the #6877 report.
IOG_RUNNING = [(0, hhmm(0, 6), 6.6)] + daily_windows(23, 30, 360, 6.6, 3)
IOG_AFTER = daily_windows(23, 30, 360, 6.6, 3)
# The same, but the running window was not extended, so it ends at 05:30 and started at 23:30 yesterday
IOG_RUNNING_PLAIN = [(hhmm(0, 23, 30) - DAY, hhmm(0, 5, 30), 6.6)] + daily_windows(23, 30, 360, 6.6, 3)
# Agile-like: half-hour charge windows each night and afternoon, the cheapest at 03:00
AGILE = half_hour_slots([{0: 12.0, 1: 12.0, 2: 12.0, 3: 5.0, 4: 12.0, 13: 12.0, 14: 12.0}] * 3)
# Agile-like where tomorrow's cheapest slot is at 01:00, so tomorrow's 03:00 slot is not a repeat of today's
AGILE_SHIFT = half_hour_slots([{0: 12.0, 1: 12.0, 2: 12.0, 3: 5.0, 4: 12.0, 13: 12.0, 14: 12.0}] + [{0: 12.0, 1: 5.0, 2: 12.0, 3: 12.0, 4: 12.0, 13: 12.0, 14: 12.0}] * 2)
# Cosy-like: two cheap windows a day, 04:00-07:00 and 13:00-16:00
COSY = sorted(daily_windows(4, 0, 180, 7.0, 3) + daily_windows(13, 0, 180, 7.0, 3))


def from_now(windows, minutes_now):
    """The windows the planner would still hold at minutes_now: any that have not yet ended."""
    return [window for window in windows if window[1] > minutes_now]


# (label, minutes_now, windows, best_price, forecast_hours, expected end_record as an absolute minute)
CASES = [
    # The #6877 report: inside the running window and just after it, the record ends at the same point
    ("IOG inside the running window", hhmm(0, 5, 45), IOG_RUNNING, 6.6, 48, hhmm(1, 23, 30)),
    ("IOG just after the running window", hhmm(0, 6, 5), IOG_AFTER, 6.6, 48, hhmm(1, 23, 30)),
    ("IOG early in the running window", hhmm(0, 0, 30), IOG_RUNNING, 6.6, 48, hhmm(1, 23, 30)),
    ("IOG inside a running window that was not extended", hhmm(0, 5, 15), IOG_RUNNING_PLAIN, 6.6, 48, hhmm(1, 23, 30)),
    ("IOG mid-afternoon", hhmm(0, 15), IOG_AFTER, 6.6, 48, hhmm(1, 23, 30)),
    # A shorter forecast still caps the record
    ("IOG inside the running window, forecast_hours 36", hhmm(0, 5, 45), IOG_RUNNING, 6.6, 36, hhmm(0, 5, 45) + 36 * 60),
    # Agile: anchored on the cheapest slot, never a dearer one, and stops before the cheapest slot's repeat
    ("Agile inside the cheapest slot", hhmm(0, 3, 10), AGILE, 5.0, 48, hhmm(2, 3)),
    ("Agile just after the cheapest slot", hhmm(0, 3, 35), AGILE, 5.0, 48, hhmm(2, 3)),
    ("Agile inside a dearer slot", hhmm(0, 13, 10), AGILE, 5.0, 48, hhmm(2, 3)),
    ("Agile mid-afternoon", hhmm(0, 15), AGILE, 5.0, 48, hhmm(2, 3)),
    ("Agile inside the cheapest slot, tomorrow's cheapest earlier", hhmm(0, 3, 10), AGILE_SHIFT, 5.0, 48, hhmm(2, 1)),
    # Two cheap windows a day
    ("Cosy inside the afternoon window", hhmm(0, 15), COSY, 7.0, 48, hhmm(2, 4)),
    ("Cosy just after the afternoon window", hhmm(0, 16, 5), COSY, 7.0, 48, hhmm(2, 4)),
    # With no cheap window after the minimum, the record keeps its minimum length
    ("IOG inside the running window, no window after tonight", hhmm(0, 5, 45), IOG_RUNNING[:2], 6.6, 48, hhmm(0, 5, 45) + DAY),
    # With no cheap window at all, the record runs to the end of the forecast
    ("No charge windows", hhmm(0, 15), [], 6.6, 48, hhmm(0, 15) + 48 * 60),
]


def run_record_length_case(my_predbat, label, minutes_now, windows, best_price, forecast_hours, limits=None):
    """Run record_length() for one case; returns the absolute end_record."""
    my_predbat.minutes_now = minutes_now
    my_predbat.forecast_minutes = forecast_hours * 60
    my_predbat.forecast_plan_hours = 24
    charge_window = [{"start": start, "end": end, "average": price} for start, end, price in from_now(windows, minutes_now)]
    charge_limit = limits if limits is not None else [my_predbat.soc_max] * len(charge_window)
    return my_predbat.record_length(charge_window, charge_limit, best_price) + minutes_now


def run_record_length_tests(my_predbat):
    """Run the record_length() tests. Returns True on failure."""
    print("**** Running record_length tests ****")
    failed = False

    # The cases change the forecast settings, so work on a throwaway instance rather than leave them for the tests after
    from unit_test import create_predbat

    my_predbat = create_predbat()

    for label, minutes_now, windows, best_price, forecast_hours, expected in CASES:
        end_record = run_record_length_case(my_predbat, label, minutes_now, windows, best_price, forecast_hours)
        if end_record != expected:
            print("ERROR: {}: end_record {} expected {}".format(label, time_text(end_record), time_text(expected)))
            failed = True

    # Every record with a cheap window after it ends on a window start, so no window is scored without its load
    for label, minutes_now, windows, best_price, forecast_hours, expected in CASES:
        if forecast_hours < 48 or not windows or label.endswith("no window after tonight"):
            continue
        end_record = run_record_length_case(my_predbat, label, minutes_now, windows, best_price, forecast_hours)
        if end_record not in [start for start, _end, _price in windows]:
            print("ERROR: {}: end_record {} is not the start of a charge window".format(label, time_text(end_record)))
            failed = True

    # The record must not move as the running window ends: check every 5 minutes across the end of the #6877 window
    ends = set()
    for minutes_now in range(hhmm(0, 5), hhmm(0, 7), 5):
        ends.add(run_record_length_case(my_predbat, "boundary", minutes_now, IOG_RUNNING, 6.6, 48))
    if ends != {hhmm(1, 23, 30)}:
        print("ERROR: end_record changes across the end of the running window: {}".format(sorted(time_text(end) for end in ends)))
        failed = True

    # A window with no charge limit set is not a cheap charge, so it does not anchor the record
    limits = [0] + [my_predbat.soc_max] * (len(IOG_RUNNING) - 1)
    end_record = run_record_length_case(my_predbat, "running window limit 0", hhmm(0, 5, 45), IOG_RUNNING, 6.6, 48, limits=limits)
    if end_record != hhmm(1, 23, 30):
        print("ERROR: running window with limit 0: end_record {} expected {}".format(time_text(end_record), time_text(hhmm(1, 23, 30))))
        failed = True

    if not failed:
        print("**** record_length tests passed ****")
    return failed
