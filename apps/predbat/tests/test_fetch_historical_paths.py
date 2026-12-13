# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Tests for Fetch.get_historical (fetch.py): the weighted average of the same minute across
self.days_previous, the negative-index wrap of get_from_incrementing, and the empty-data and
zero-weight guards. Date fixtures derive from the component's own clock (my_predbat.midnight_utc),
never from a hardcoded weekday name (the wave-0 lesson, PR #6627). Each registered test gets its own
PredBat instance and the test restores the shared config before returning, so it stays order
independent (#5079).
"""

from tests.test_filtered_load_minute import build_cumulative


def _check(failed, condition, message):
    """Print an ERROR for a failed assertion and accumulate the failure count."""
    if condition:
        return failed
    print("ERROR: {}".format(message))
    return failed + 1


def test_fetch_historical_paths(my_predbat):
    """
    Fetch.get_historical: the weighted average across days_previous with days_previous_weight, the
    get_from_incrementing negative-index wrap, the empty-data guard and the zero-weight guard.
    """
    print("Test fetch_historical_paths: get_historical weighted average, wrap and guards")
    failed = 0

    # The weighted average across days_previous: at minute 0 day 1 contributes 0.2 kWh with weight 1
    # and day 2 contributes 0.4 kWh with weight 3 -> (0.2 * 1 + 0.4 * 3) / 4 = 0.35
    my_predbat.days_previous = [1, 2]
    my_predbat.days_previous_weight = [1.0, 3.0]
    my_predbat.load_minutes_age = 2
    data = build_cumulative({1440: 0.2, 2880: 0.4}, 2 * 1440 + 10)
    got = my_predbat.get_historical(data, 0)
    failed = _check(failed, abs(got - 0.35) < 1e-9, "weighted average across days_previous: expected 0.35, got {!r}".format(got))

    # The negative-index wrap: minute 1500 reads index 1440 - 1500 = -60, which get_from_incrementing
    # wraps forward to 1380, where the 0.05 kWh increment sits
    my_predbat.days_previous = [1]
    my_predbat.days_previous_weight = [1.0]
    my_predbat.load_minutes_age = 1
    wrapped = build_cumulative({1380: 0.05}, 2 * 1440 + 10)
    got = my_predbat.get_historical(wrapped, 1500)
    failed = _check(failed, abs(got - 0.05) < 1e-9, "negative-index wrap: expected 0.05, got {!r}".format(got))

    # The empty-data guard
    got = my_predbat.get_historical({}, 0)
    failed = _check(failed, got == 0, "empty data: expected 0, got {!r}".format(got))

    # The zero-weight guard: the loop runs over days_previous but every weight is zero
    my_predbat.days_previous = [1, 2]
    my_predbat.days_previous_weight = [0.0, 0.0]
    got = my_predbat.get_historical(data, 0)
    failed = _check(failed, got == 0, "zero weights: expected 0, got {!r}".format(got))

    # The age clamp: load_minutes_age=0 collapses every day entry onto day 1's index, so both entries
    # read the same 0.2 kWh and the weighted average is that value
    my_predbat.days_previous = [1, 2]
    my_predbat.days_previous_weight = [1.0, 3.0]
    my_predbat.load_minutes_age = 0
    got = my_predbat.get_historical(data, 0)
    failed = _check(failed, abs(got - 0.2) < 1e-9, "age clamp: expected 0.2, got {!r}".format(got))

    # Restore the shared predbat config so this test does not leak load-filtering state into later tests
    my_predbat.fetch_config_options()

    return failed
