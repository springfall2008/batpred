# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for the calculate_export_on_pv deprecation warning (GH#6841).

The switch's penalty on forced exports while PV is generating was removed, so the switch no longer changes the plan.
Turning it Off logs a deprecation warning once, re-armed when it is turned back On.
"""


def _warnings(logged):
    """Return the calculate_export_on_pv deprecation warnings among the logged messages."""
    return [message for message in logged if message.startswith("Warn: calculate_export_on_pv is deprecated")]


def run_calculate_export_on_pv_deprecated_tests(my_predbat):
    """Check the warning fires once while Off, stays quiet while On, and re-arms after being turned back On."""
    failed = False
    logged = []
    real_log = my_predbat.log
    saved = (my_predbat.calculate_export_on_pv, my_predbat.calculate_export_on_pv_warned)
    saved_args = dict(my_predbat.args)
    my_predbat.log = logged.append
    try:
        my_predbat.calculate_export_on_pv_warned = False
        steps = [
            (True, 0, "On (the default) should not warn"),
            (False, 1, "turning it Off should warn"),
            (False, 0, "staying Off should not warn again every cycle"),
            (True, 0, "turning it back On should not warn"),
            (False, 1, "turning it Off again should warn again"),
        ]
        for value, expected, description in steps:
            logged.clear()
            my_predbat.calculate_export_on_pv = value
            my_predbat.warn_calculate_export_on_pv_deprecated()
            found = len(_warnings(logged))
            if found != expected:
                print("ERROR: calculate_export_on_pv={}: {} - got {} warnings, expected {}".format(value, description, found, expected))
                failed = True

        # The warning names the replacement settings
        my_predbat.calculate_export_on_pv_warned = False
        logged.clear()
        my_predbat.calculate_export_on_pv = False
        my_predbat.warn_calculate_export_on_pv_deprecated()
        warnings = _warnings(logged)
        for name in ("pv_metric10_weight", "metric_min_improvement_export", "metric_battery_cycle"):
            if not warnings or name not in warnings[0]:
                print("ERROR: calculate_export_on_pv deprecation warning should mention {}: {}".format(name, warnings))
                failed = True

        # fetch_config_options() reads the switch and runs the check
        my_predbat.calculate_export_on_pv_warned = False
        my_predbat.args["calculate_export_on_pv"] = False
        my_predbat.load_user_config()
        logged.clear()
        my_predbat.fetch_config_options()
        if my_predbat.calculate_export_on_pv or len(_warnings(logged)) != 1:
            print("ERROR: fetch_config_options() with calculate_export_on_pv Off should log the deprecation warning once, got calculate_export_on_pv {} warnings {}".format(my_predbat.calculate_export_on_pv, _warnings(logged)))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.log = real_log
        my_predbat.calculate_export_on_pv, my_predbat.calculate_export_on_pv_warned = saved
    return failed
