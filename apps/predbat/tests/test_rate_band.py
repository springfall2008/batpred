# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""
Tests for RateBand (rate_band.py): the low/high price range a rate source gives alongside its prices (#6721).
"""

from datetime import datetime, timedelta, timezone

from rate_band import RateBand

MIDNIGHT = datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc)


def _slot(start_minute, value, low=None, high=None, length=30):
    """A start / end / value slot (currency per kWh) with optional low / high keys."""
    slot = {
        "start": (MIDNIGHT + timedelta(minutes=start_minute)).isoformat(),
        "end": (MIDNIGHT + timedelta(minutes=start_minute + length)).isoformat(),
        "value": value,
    }
    if low is not None:
        slot["low"] = low
    if high is not None:
        slot["high"] = high
    return slot


def _check(label, got, expected):
    """Print an error and return True when got differs from expected."""
    if got != expected:
        print("ERROR: {}: expected {} got {}".format(label, expected, got))
        return True
    return False


def _test_from_minutes():
    """A minute keeps its price with its range, low and high are ordered, a missing end takes the price, and a minute without a range is left out."""
    band = RateBand.from_minutes({0: 10.0, 1: 10.0, 2: 10.0, 3: 10.0}, {0: 8.0, 1: 14.0, 3: 10.0}, {0: 12.0, 1: 9.0, 2: 13.0, 3: 10.0})
    failed = _check("minute 0", band.points.get(0), (10.0, 8.0, 12.0))
    failed |= _check("minute 1 swapped", band.points.get(1), (10.0, 9.0, 14.0))
    failed |= _check("minute 2 missing low", band.points.get(2), (10.0, 10.0, 13.0))
    failed |= _check("minute 3 no range", 3 in band.points, False)
    return failed


def _test_from_slots():
    """Slot low/high are scaled like the price and line up with it; slots without a range have none."""
    slots = [_slot(0, 0.20, low=0.15, high=0.30), _slot(30, 0.25)]
    band = RateBand.from_slots(slots, 2, MIDNIGHT, "value", "start", "end", 100.0)
    failed = _check("first slot start", band.points.get(0), (20.0, 15.0, 30.0))
    failed |= _check("first slot end", band.points.get(29), (20.0, 15.0, 30.0))
    failed |= _check("second slot has no range", 30 in band.points, False)
    failed |= _check("no band keys gives an empty band", len(RateBand.from_slots([_slot(0, 0.2)], 2, MIDNIGHT, "value", "start", "end", 100.0)), 0)
    bad = RateBand.from_slots([_slot(0, 0.2, low="n/a", high=True)], 2, MIDNIGHT, "value", "start", "end", 100.0)
    failed |= _check("unusable band values are ignored", len(bad), 0)
    return failed


def _test_merge_and_without():
    """The first band keeps its minutes; without() drops minutes another source supplies."""
    first = RateBand({0: (10.0, 9.0, 11.0)})
    second = RateBand({0: (20.0, 19.0, 21.0), 1: (20.0, 19.0, 21.0), 2: (20.0, 18.0, 22.0)})
    first.merge(second.without({2: 5.0}))
    failed = _check("first source wins", first.points.get(0), (10.0, 9.0, 11.0))
    failed |= _check("missing minute added", first.points.get(1), (20.0, 19.0, 21.0))
    failed |= _check("excluded minute dropped", 2 in first.points, False)
    return failed


def _test_reconcile():
    """Only minutes whose final rate is still the price the range came with keep it."""
    band = RateBand({0: (10.0, 9.0, 11.0), 1: (10.0, 9.0, 11.0), 2: (10.0, 9.0, 11.0)})
    ranges = band.reconcile({0: 10.0, 1: 5.0})
    failed = _check("unchanged minute", ranges.get(0), (9.0, 11.0))
    failed |= _check("replaced minute", 1 in ranges, False)
    failed |= _check("minute with no rate", 2 in ranges, False)
    failed |= _check("empty band", RateBand().reconcile({0: 10.0}), {})
    return failed


def test_rate_band(my_predbat=None):
    """Run the RateBand tests."""
    print("**** Running rate band tests ****")
    failed = False
    for name, fn in [("from_minutes", _test_from_minutes), ("from_slots", _test_from_slots), ("merge_and_without", _test_merge_and_without), ("reconcile", _test_reconcile)]:
        if fn():
            print("  FAIL: {}".format(name))
            failed = True
    return failed
