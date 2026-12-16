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
Tests for set_export_block_cheap_import (#3325): no export window is offered to the optimiser where the
slot's own import rate would refill the battery at a profit after losses.
"""

from const import EXPORT_MODE_FREEZE, EXPORT_MODE_IDLE, EXPORT_MODE_TARGET
from utils import pack_export_limit

_SNAPSHOT_FIELDS = (
    "minutes_now",
    "forecast_minutes",
    "rate_import",
    "rate_export",
    "rate_min",
    "rate_max",
    "rate_average",
    "rate_export_min",
    "rate_export_max",
    "rate_export_average",
    "rate_low_threshold",
    "rate_high_threshold",
    "rate_export_cost_threshold",
    "rate_export_candidate_threshold",
    "high_export_rates",
    "high_export_rates_tariff",
    "battery_loss",
    "battery_loss_discharge",
    "inverter_loss",
    "metric_battery_cycle",
    "manual_export_times",
    "manual_freeze_export_times",
    "set_export_block_cheap_import",
    "export_blocked_minutes",
)

NIGHT_RATE = 7.0
DAY_RATE = 30.0


def _is_night(minute):
    """The 7p band, 23:30-05:30, on a minutes-from-midnight scale."""
    minute_of_day = minute % 1440
    return minute_of_day < 330 or minute_of_day >= 1410


def _setup(my_predbat, night_rate=NIGHT_RATE, block=True):
    """Two-rate IOG-style import (7p 23:30-05:30, 30p otherwise), export 15p with a 25p 16:00-19:00 peak, fixed losses."""
    my_predbat.minutes_now = 0
    my_predbat.forecast_minutes = 24 * 60
    rate_import = {minute: (night_rate if _is_night(minute) else DAY_RATE) for minute in range(0, 48 * 60)}
    rate_export = {minute: (25.0 if 16 * 60 <= minute % 1440 < 19 * 60 else 15.0) for minute in range(0, 48 * 60)}
    my_predbat.rate_import = rate_import
    my_predbat.rate_export = rate_export
    my_predbat.rate_min, my_predbat.rate_max, my_predbat.rate_average, _, _ = my_predbat.rate_minmax(rate_import)
    my_predbat.rate_export_min, my_predbat.rate_export_max, my_predbat.rate_export_average, _, _ = my_predbat.rate_minmax(rate_export)
    my_predbat.rate_low_threshold = 0
    my_predbat.rate_high_threshold = 0
    my_predbat.battery_loss = 0.96
    my_predbat.battery_loss_discharge = 0.96
    my_predbat.inverter_loss = 0.96
    my_predbat.metric_battery_cycle = 0.5
    my_predbat.manual_export_times = []
    my_predbat.manual_freeze_export_times = []
    my_predbat.set_export_block_cheap_import = block
    my_predbat.set_rate_thresholds()
    my_predbat.scan_export_windows(alt_rates=my_predbat.rate_import)


def _night_minutes_offered(windows):
    """Every 5-minute step of the windows that falls in the 7p band."""
    return [minute for window in windows for minute in range(window["start"], window["end"], 5) if _is_night(minute)]


def _describe(windows):
    """Windows as (start, end, average) for an error message."""
    return [(window["start"], window["end"], window["average"]) for window in windows]


def test_cheap_import_slots_are_not_offered(my_predbat):
    """7p import against 15p export pays after losses (8.1p adjusted vs 13.3p), so no night window is a
    candidate; the 30p day and the 25p peak are, and the tariff's published windows are unchanged."""
    print("**** test_cheap_import_slots_are_not_offered ****")
    failed = False

    _setup(my_predbat, block=False)
    tariff_unblocked = _describe(my_predbat.high_export_rates_tariff)
    if not _night_minutes_offered(my_predbat.high_export_rates):
        print("ERROR: with the switch off the night export slots should be candidates - got {}".format(_describe(my_predbat.high_export_rates)))
        failed = True

    _setup(my_predbat, block=True)
    night = _night_minutes_offered(my_predbat.high_export_rates)
    if night:
        print("ERROR: export offered in 7p import slots at minutes {}".format(night[:10]))
        failed = True
    if not any(16 * 60 <= window["start"] < 19 * 60 for window in my_predbat.high_export_rates):
        print("ERROR: the 25p peak export should still be offered - got {}".format(_describe(my_predbat.high_export_rates)))
        failed = True
    if not any(6 * 60 <= window["start"] < 16 * 60 for window in my_predbat.high_export_rates):
        print("ERROR: the 15p day export (30p import) should still be offered - got {}".format(_describe(my_predbat.high_export_rates)))
        failed = True
    if _describe(my_predbat.high_export_rates_tariff) != tariff_unblocked:
        print("ERROR: the published tariff windows changed with the switch: {} vs {}".format(_describe(my_predbat.high_export_rates_tariff), tariff_unblocked))
        failed = True

    if not failed:
        print("PASS")
    return failed


def test_losses_decide_the_block(my_predbat):
    """14p import against 15p export is cheaper, but not after losses (15.7p adjusted vs 13.3p), so it is not blocked."""
    print("**** test_losses_decide_the_block ****")
    failed = False

    _setup(my_predbat, night_rate=14.0, block=True)
    if not _night_minutes_offered(my_predbat.high_export_rates):
        print("ERROR: a 14p/15p night is not a profit after losses and should stay a candidate - got {}".format(_describe(my_predbat.high_export_rates)))
        failed = True

    if not failed:
        print("PASS")
    return failed


def test_manual_export_slot_is_kept(my_predbat):
    """A manual export slot in the 7p band is the user's own choice and stays a candidate, whole."""
    print("**** test_manual_export_slot_is_kept ****")
    failed = False

    _setup(my_predbat, block=True)
    my_predbat.manual_export_times = [120]
    candidates = my_predbat.export_rates_without_cheap_import()
    kept = [minute for minute in range(120, 150) if minute in candidates]
    if len(kept) != 30:
        print("ERROR: the manual slot 02:00-02:30 should keep all 30 minutes, kept {}".format(len(kept)))
        failed = True
    if 150 in candidates or 90 in candidates:
        print("ERROR: night minutes outside the manual slot should still be blocked")
        failed = True

    if not failed:
        print("PASS")
    return failed


def test_previous_plan_with_blocked_export_is_detected(my_predbat):
    """exports_in_blocked_slot() flags a planned export or freeze in a blocked minute, so calculate_plan()
    does not keep an incumbent plan that exports there; idle windows, and windows outside the block, are fine."""
    print("**** test_previous_plan_with_blocked_export_is_detected ****")
    failed = False

    _setup(my_predbat, block=True)
    night_window = {"start": 60, "end": 90}
    day_window = {"start": 12 * 60, "end": 12 * 60 + 30}
    cases = [
        ("night target export", [night_window], [pack_export_limit(EXPORT_MODE_TARGET, 0)], True),
        ("night freeze export", [night_window], [pack_export_limit(EXPORT_MODE_FREEZE)], True),
        ("night idle window", [night_window], [pack_export_limit(EXPORT_MODE_IDLE)], False),
        ("day target export", [day_window], [pack_export_limit(EXPORT_MODE_TARGET, 0)], False),
    ]
    for name, windows, limits, expected in cases:
        got = my_predbat.exports_in_blocked_slot(windows, limits)
        if got != expected:
            print("ERROR: {} should give {}, got {}".format(name, expected, got))
            failed = True

    _setup(my_predbat, block=False)
    if my_predbat.exports_in_blocked_slot([night_window], [pack_export_limit(EXPORT_MODE_TARGET, 0)]):
        print("ERROR: with the switch off nothing is blocked")
        failed = True

    if not failed:
        print("PASS")
    return failed


def run_export_block_cheap_import_tests(my_predbat):
    """Run the set_export_block_cheap_import tests, restoring the shared fixture afterwards."""
    snapshot = {field: getattr(my_predbat, field) for field in _SNAPSHOT_FIELDS}
    try:
        failed = False
        failed |= test_cheap_import_slots_are_not_offered(my_predbat)
        failed |= test_losses_decide_the_block(my_predbat)
        failed |= test_manual_export_slot_is_kept(my_predbat)
        failed |= test_previous_plan_with_blocked_export_is_detected(my_predbat)
        return failed
    finally:
        for field, value in snapshot.items():
            setattr(my_predbat, field, value)
