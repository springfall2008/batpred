# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
The plan summary's "The battery is currently at X% and is ..." line.

A freeze charge is stored as a charge limit equal to the reserve, and the summary used to print that reserve as if the
battery were heading there ("freeze charging to 0%"). It now says where the battery is held, its current SoC (GH#7080).
"""

from const import EXPORT_MODE_FREEZE, EXPORT_MODE_IDLE, EXPORT_MODE_TARGET
from tests.test_infra import reset_inverter, reset_rates
from utils import calc_percent_limit, pack_export_limit

MINUTES_NOW = 600


def _charge(limit, start=MINUTES_NOW, target=None):
    """Return the charge window and limit lists for one 30 minute charge window, limit and target in kWh."""
    window = {"start": start, "end": start + 30, "average": 10.0}
    if target is not None:
        window["target"] = target
    return [window], [limit]


def _export(mode, target=None, start=MINUTES_NOW):
    """Return the export window and limit lists for one 30 minute export window, target in percent."""
    return [{"start": start, "end": start + 30, "average": 5.0}], [pack_export_limit(mode, target)]


def test_charge_export_text(my_predbat):
    """The plan summary describes the active charge or export window, and a freeze charge says the SoC it holds."""
    print("**** Running charge export text tests ****")
    failed = False
    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.minutes_now = MINUTES_NOW
    my_predbat.soc_max = 10.0
    my_predbat.num_cars = 0
    my_predbat.predict_soc_best = {0: 9.5}
    my_predbat.predict_metric_best = {}
    reset_rates(my_predbat, 10.0, 5.0)
    flat_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, 5)}
    none = ([], [])

    cases = [
        # (label, reserve in kWh, (charge windows, limits), (export windows, limits), expected text)
        # The window target is the reserve too, as discard_unused_charge_slots() leaves it for a freeze
        ("freeze charge, 4% reserve", 0.4, _charge(0.4, target=0.4), none, "freeze charging (holding at 95%) for the next 30 minutes"),
        ("freeze charge, no stored target", 0.4, _charge(0.4), none, "freeze charging (holding at 95%) for the next 30 minutes"),
        # A limit of exactly 0 means no charge, so a freeze at a 0% reserve has a small limit that rounds to 0%
        ("freeze charge, 0% reserve", 0.01, _charge(0.01, target=0.01), none, "freeze charging (holding at 95%) for the next 30 minutes"),
        ("freeze charge, limit equals the reserve only as a percentage", 0.0, _charge(0.01, target=0.01), none, "freeze charging (holding at 95%) for the next 30 minutes"),
        ("charge", 0.4, _charge(10.0), none, "charging to 100% for the next 30 minutes"),
        ("charge with a predicted target", 0.4, _charge(10.0, target=9.8), none, "charging to 98% for the next 30 minutes"),
        ("freeze export", 0.4, none, _export(EXPORT_MODE_FREEZE), "freeze exporting for the next 30 minutes"),
        ("force export", 0.4, none, _export(EXPORT_MODE_TARGET, 20), "force exporting to 20% for the next 30 minutes"),
        ("charge later", 0.4, _charge(10.0, start=MINUTES_NOW + 60), none, "in eco mode for the next 1 hour"),
        ("freeze charge later", 0.4, _charge(0.4, start=MINUTES_NOW + 60), none, "in eco mode for the next 1 hour"),
        ("export later", 0.4, none, _export(EXPORT_MODE_TARGET, 20, start=MINUTES_NOW + 120), "in eco mode for the next 2 hours"),
        ("idle export window only", 0.4, none, _export(EXPORT_MODE_IDLE), "in eco mode"),
        ("nothing planned", 0.4, none, none, "in eco mode"),
    ]
    for label, reserve, (charge_windows, charge_limits), (export_windows, export_limits), expected in cases:
        my_predbat.reserve = reserve
        my_predbat.reserve_percent = calc_percent_limit(reserve, my_predbat.soc_max)
        my_predbat.charge_window_best = charge_windows
        my_predbat.charge_limit_best = charge_limits
        my_predbat.export_window_best = export_windows
        my_predbat.export_limits_best = export_limits
        text = my_predbat.short_textual_plan(0.0, 0, flat_step, flat_step, flat_step, flat_step, my_predbat.forecast_minutes, publish=False)
        line = next((line for line in text.split("\n") if line.startswith("- The battery is currently at")), None)
        expected_line = "- The battery is currently at 95% and is {}.".format(expected)
        if line == expected_line:
            print("  PASS: {}".format(label))
        else:
            print("  ERROR: {}: expected {!r}, got {!r}".format(label, expected_line, line))
            failed = True
    return failed
