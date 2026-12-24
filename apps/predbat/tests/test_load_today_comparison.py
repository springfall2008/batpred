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
Unit tests for Output.load_today_comparison().

Covered scenarios
-----------------
1. None-guard regression: when filtered_today() cannot find a matching
   timestamp in load_adjusted_stamp or load_predict_stamp (because now_utc
   is not on a 5-minute boundary), it returns None.  Without the guard,
   dp2(None) raises:
       TypeError: type NoneType doesn't define __round__ method
   This test verifies the guard prevents the crash and the dashboard
   attributes are published as numeric values (0) rather than None.
2. Import-exceeds-load regression (batpred#4154, #2537): when grid import for
   a bucket is >= that bucket's raw house load (e.g. overnight battery
   charging pulling more than the house is drawing), the house's own genuine
   load must still be counted in the actual/predicted totals - only the
   import beyond the load was going to the battery. Previously the whole
   bucket's load was zeroed out of both totals whenever this happened.
"""

import re
from datetime import datetime, timedelta

import pytz

from const import TIME_FORMAT
from utils import MinuteArray

UTC = pytz.UTC


def build_cumulative(per_minute, size):
    """Build a backwards cumulative MinuteArray with a constant per-minute increment.

    get_from_incrementing(data, i) == per_minute for every in-range i, so any 5-minute
    (or other step) window sums to per_minute * step regardless of exactly which indices
    a caller's own offset convention picks.
    """
    data = {}
    data[size - 1] = 0.0
    for i in range(size - 2, -1, -1):
        data[i] = data[i + 1] + per_minute
    return MinuteArray(data, size)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _test_none_guard_no_crash(my_predbat, failed):
    """
    Verify load_today_comparison does not crash with TypeError when
    filtered_today returns None for load_so_far/load_today.

    Trigger: set now_utc to a non-5-minute-boundary timestamp.
    load_adjusted_stamp and load_predict_stamp only contain entries at
    exact 5-minute boundaries, so filtered_today(stamp=now_utc) returns None
    for load_so_far in both the load_energy_predicted and load_energy_adjusted
    dashboard items.
    """
    print("  test: None guard prevents crash when filtered_today returns None")

    # Save state that will be mutated
    saved_now_utc = my_predbat.now_utc
    saved_midnight_utc = my_predbat.midnight_utc
    saved_minutes_now = my_predbat.minutes_now

    # Use a fixed midnight so the test is deterministic
    midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

    # Set now_utc to 1 minute past midnight - NOT a 5-minute boundary.
    # load_adjusted_stamp / load_predict_stamp only have keys at 0, 5, 10, ...
    # minutes past midnight, so filtered_today(stamp=now_utc) returns None
    # for load_so_far, exercising the None guard in the dashboard_item call.
    my_predbat.midnight_utc = midnight_utc
    my_predbat.now_utc = midnight_utc + timedelta(minutes=1)
    my_predbat.minutes_now = 0  # 5-min aligned start of day

    # Call with empty dicts - no load/import history; save=True triggers
    # the dashboard_item calls that formerly crashed on dp2(None).
    try:
        my_predbat.load_today_comparison({}, {}, {}, {}, minutes_now=0, save=True)
    except TypeError as e:
        print("  ERROR: load_today_comparison raised TypeError: {}".format(e))
        failed = True
        my_predbat.now_utc = saved_now_utc
        my_predbat.midnight_utc = saved_midnight_utc
        my_predbat.minutes_now = saved_minutes_now
        return failed

    # Verify that the attributes published are numeric (not None/crashing)
    for entity_suffix in [".load_energy_adjusted", ".load_energy_predicted"]:
        entity_id = my_predbat.prefix + entity_suffix
        attrs = my_predbat.dashboard_values.get(entity_id, {}).get("attributes", {})
        for attr_name in ["today_so_far", "today", "today_remaining"]:
            attr_val = attrs.get(attr_name, None)
            if not isinstance(attr_val, (int, float)):
                print("  ERROR: {}.{} = {} (expected numeric, got {})".format(entity_suffix, attr_name, attr_val, type(attr_val)))
                failed = True

    if not failed:
        print("  PASS: No TypeError raised and all load_energy attributes are numeric")

    # Restore state
    my_predbat.now_utc = saved_now_utc
    my_predbat.midnight_utc = saved_midnight_utc
    my_predbat.minutes_now = saved_minutes_now

    return failed


def _test_import_exceeding_load_still_counted(my_predbat, failed):
    """
    Verify load genuinely consumed during a heavy-import (e.g. overnight charging) bucket
    is still counted in the "so far" actual/predicted totals, not zeroed just because grid
    import for that bucket was >= the raw house load.

    Asserted via the function's own diagnostic log line rather than the published dashboard
    states, since those blend "so far" with a predicted-for-the-rest-of-today tail and are not
    a clean, minimal readout of the specific total this fix changes.
    """
    print("  test: import >= raw load no longer zeros genuine consumption")

    # Save state that will be mutated
    saved = {
        "car_charging_hold": my_predbat.car_charging_hold,
        "car_charging_energy": my_predbat.car_charging_energy,
        "iboost_energy_subtract": my_predbat.iboost_energy_subtract,
        "iboost_energy_today": my_predbat.iboost_energy_today,
        "base_load": my_predbat.base_load,
        "load_forecast_only": my_predbat.load_forecast_only,
        "days_previous": my_predbat.days_previous,
        "days_previous_weight": my_predbat.days_previous_weight,
        "load_minutes_age": my_predbat.load_minutes_age,
        "now_utc": my_predbat.now_utc,
        "midnight_utc": my_predbat.midnight_utc,
        "minutes_now": my_predbat.minutes_now,
        "log": my_predbat.log,
    }

    captured = []
    my_predbat.log = lambda msg, quiet=True: captured.append(msg)

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 17  # not on a step=5 boundary, so "so far" cleanly covers 4 whole buckets
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        # Import: 0.1 kWh/min -> 0.5 kWh per 5-minute bucket
        import_minutes = build_cumulative(0.1, 3000)
        # House load: 0.05 kWh/min -> 0.25 kWh per 5-minute bucket, well below import,
        # so every "today so far" bucket trips the import >= raw-load condition.
        load_minutes = build_cumulative(0.05, 3000)
        load_forecast = {}

        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)

        expected_load = 0.25 * 4  # 4 whole buckets (minute 0,5,10,15) fall inside "so far"
        expected_ignored = (0.5 - 0.25) * 4  # excess import only, not the whole bucket

        actual_line = next((m for m in captured if m.startswith("Today's actual load so far")), None)
        predicted_line = next((m for m in captured if m.startswith("Today's predicted so far")), None)

        if actual_line is None or predicted_line is None:
            print("  ERROR: expected log lines not found - captured: {}".format(captured))
            failed = True
        else:
            actual_load = float(re.search(r"so far ([\d.]+)kWh", actual_line).group(1))
            actual_ignored = float(re.search(r"([\d.]+)kWh import ignored", actual_line).group(1))
            predicted_load = float(re.search(r"so far ([\d.]+)kWh", predicted_line).group(1))
            predicted_ignored = float(re.search(r"([\d.]+)kWh import ignored", predicted_line).group(1))

            if abs(actual_load - expected_load) > 0.01:
                print("  ERROR: actual load so far = {} (expected ~{})".format(actual_load, expected_load))
                failed = True
            if abs(actual_ignored - expected_ignored) > 0.01:
                print("  ERROR: actual import ignored = {} (expected ~{})".format(actual_ignored, expected_ignored))
                failed = True
            if abs(predicted_load - expected_load) > 0.01:
                print("  ERROR: predicted load so far = {} (expected ~{})".format(predicted_load, expected_load))
                failed = True
            if abs(predicted_ignored - expected_ignored) > 0.01:
                print("  ERROR: predicted import ignored = {} (expected ~{})".format(predicted_ignored, expected_ignored))
                failed = True

        if not failed:
            print("  PASS: genuine load during heavy-import buckets is counted, not zeroed ({:.2f}kWh, {:.2f}kWh excess ignored)".format(expected_load, expected_ignored))
    finally:
        my_predbat.car_charging_hold = saved["car_charging_hold"]
        my_predbat.car_charging_energy = saved["car_charging_energy"]
        my_predbat.iboost_energy_subtract = saved["iboost_energy_subtract"]
        my_predbat.iboost_energy_today = saved["iboost_energy_today"]
        my_predbat.base_load = saved["base_load"]
        my_predbat.load_forecast_only = saved["load_forecast_only"]
        my_predbat.days_previous = saved["days_previous"]
        my_predbat.days_previous_weight = saved["days_previous_weight"]
        my_predbat.load_minutes_age = saved["load_minutes_age"]
        my_predbat.now_utc = saved["now_utc"]
        my_predbat.midnight_utc = saved["midnight_utc"]
        my_predbat.minutes_now = saved["minutes_now"]
        my_predbat.log = saved["log"]

    return failed


def _test_load_scaling_applied_to_predicted(my_predbat, failed):
    """
    Regression test for issue #4496: the predicted load curve (which drives the
    today_remaining attribute on load_energy_predicted/load_energy_adjusted) must apply
    self.load_scaling, matching step_data_history() (fetch.py) - which builds the plan's own
    load_minutes_step as (value + load_extra) * scale_fixed, where scale_fixed includes
    load_scaling. Previously load_scaling was never applied in load_today_comparison, so with
    load_scaling != 1.0 the today_remaining attribute diverged from the plan's own remaining
    load total by exactly that factor. Confirmed against a real user report: their
    load_scaling of 1.05 produced a sensor value ~5.7% below the plan's own total, matching
    this factor almost exactly.
    """
    print("  test: load_scaling is applied to the predicted (today_remaining) load curve")

    saved = {
        "car_charging_hold": my_predbat.car_charging_hold,
        "car_charging_energy": my_predbat.car_charging_energy,
        "iboost_energy_subtract": my_predbat.iboost_energy_subtract,
        "iboost_energy_today": my_predbat.iboost_energy_today,
        "base_load": my_predbat.base_load,
        "load_forecast_only": my_predbat.load_forecast_only,
        "days_previous": my_predbat.days_previous,
        "days_previous_weight": my_predbat.days_previous_weight,
        "load_minutes_age": my_predbat.load_minutes_age,
        "load_scaling": my_predbat.load_scaling,
        "now_utc": my_predbat.now_utc,
        "midnight_utc": my_predbat.midnight_utc,
        "minutes_now": my_predbat.minutes_now,
    }

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 780  # 13:00, well clear of the day boundary
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        load_minutes = build_cumulative(0.02, 3000)  # 0.02 kWh/min -> 0.1 kWh per 5-min bucket
        load_forecast = {}
        import_minutes = build_cumulative(0.0, 3000)

        my_predbat.load_scaling = 1.0
        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        baseline_predicted = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"]
        baseline_adjusted = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_adjusted"]["attributes"]["today_remaining"]

        my_predbat.load_scaling = 1.5
        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        scaled_predicted = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"]
        scaled_adjusted = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_adjusted"]["attributes"]["today_remaining"]

        if baseline_predicted <= 0 or baseline_adjusted <= 0:
            print("  ERROR: baseline today_remaining should be positive for this to be a meaningful test, got predicted={} adjusted={}".format(baseline_predicted, baseline_adjusted))
            failed = True
        else:
            # Each sensor is checked against its own baseline - load_energy_adjusted applies its
            # own in-day-adjustment factor on top, so its baseline can legitimately differ from
            # load_energy_predicted's, but both must independently scale by load_scaling.
            expected_predicted = round(baseline_predicted * 1.5, 2)
            expected_adjusted = round(baseline_adjusted * 1.5, 2)
            if abs(scaled_predicted - expected_predicted) > 0.02:
                print("  ERROR: load_energy_predicted today_remaining with load_scaling=1.5 should be ~{} (1.5x baseline {}), got {}".format(expected_predicted, baseline_predicted, scaled_predicted))
                failed = True
            if abs(scaled_adjusted - expected_adjusted) > 0.02:
                print("  ERROR: load_energy_adjusted today_remaining with load_scaling=1.5 should be ~{} (1.5x baseline {}), got {}".format(expected_adjusted, baseline_adjusted, scaled_adjusted))
                failed = True
            if not failed:
                print("  PASS: today_remaining scales with load_scaling on both sensors (predicted {} -> {}, adjusted {} -> {} at 1.5x)".format(baseline_predicted, scaled_predicted, baseline_adjusted, scaled_adjusted))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def _test_load_scaling_dynamic_and_manual_adjust_applied_to_predicted(my_predbat, failed):
    """
    Follow-up regression test for issue #4496: the fix in _test_load_scaling_applied_to_predicted
    only applied the flat self.load_scaling, but step_data_history() (fetch.py) also applies
    self.load_scaling_dynamic (per-minute - saving-session/free-electricity-event scaling, and
    any per-window override from rates_import_override/the manual API) and self.manual_load_adjust
    (additive, per-minute). Confirmed against a real follow-up user report where a 1.5x
    load_scaling_dynamic override for a 2-hour "power up" event wasn't reflected in
    today_remaining at all even after the first fix landed.
    """
    print("  test: load_scaling_dynamic and manual_load_adjust are applied to the predicted (today_remaining) load curve")

    saved = {
        "car_charging_hold": my_predbat.car_charging_hold,
        "car_charging_energy": my_predbat.car_charging_energy,
        "iboost_energy_subtract": my_predbat.iboost_energy_subtract,
        "iboost_energy_today": my_predbat.iboost_energy_today,
        "base_load": my_predbat.base_load,
        "load_forecast_only": my_predbat.load_forecast_only,
        "days_previous": my_predbat.days_previous,
        "days_previous_weight": my_predbat.days_previous_weight,
        "load_minutes_age": my_predbat.load_minutes_age,
        "load_scaling": my_predbat.load_scaling,
        "load_scaling_dynamic": my_predbat.load_scaling_dynamic,
        "manual_load_adjust": my_predbat.manual_load_adjust,
        "now_utc": my_predbat.now_utc,
        "midnight_utc": my_predbat.midnight_utc,
        "minutes_now": my_predbat.minutes_now,
    }

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.0

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 780  # 13:00, well clear of the day boundary
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        load_minutes = build_cumulative(0.02, 3000)  # 0.02 kWh/min -> 0.1 kWh per 5-min bucket
        load_forecast = {}
        import_minutes = build_cumulative(0.0, 3000)

        # Baseline: no dynamic scaling, no manual adjustment
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        baseline_remaining = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"]

        # load_scaling_dynamic applied uniformly across every future minute at 2.0x - the whole
        # remaining-today total should double, exactly like the flat load_scaling test does
        my_predbat.load_scaling_dynamic = {minute: 2.0 for minute in range(minutes_now, 24 * 60, 5)}
        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        dynamic_scaled_remaining = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"]

        expected_dynamic = round(baseline_remaining * 2.0, 2)
        if abs(dynamic_scaled_remaining - expected_dynamic) > 0.02:
            print("  ERROR: today_remaining with load_scaling_dynamic=2.0 across the day should be ~{} (2x baseline {}), got {}".format(expected_dynamic, baseline_remaining, dynamic_scaled_remaining))
            failed = True
        else:
            print("  PASS: today_remaining scales with load_scaling_dynamic ({} -> {} at 2x)".format(baseline_remaining, dynamic_scaled_remaining))

        # manual_load_adjust applied additively at a single future minute
        my_predbat.load_scaling_dynamic = {}
        manual_adjust_minute = minutes_now + 60
        manual_adjust_kwh = 6.0
        my_predbat.manual_load_adjust = {manual_adjust_minute: manual_adjust_kwh}
        my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        manual_adjusted_remaining = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"]

        expected_delta = manual_adjust_kwh * 5 / float(my_predbat.plan_interval_minutes)
        expected_manual = round(baseline_remaining + expected_delta, 2)
        if abs(manual_adjusted_remaining - expected_manual) > 0.02:
            print("  ERROR: today_remaining with a manual_load_adjust of {}kWh at minute {} should be ~{} (baseline {} + {:.2f}), got {}".format(manual_adjust_kwh, manual_adjust_minute, expected_manual, baseline_remaining, expected_delta, manual_adjusted_remaining))
            failed = True
        else:
            print("  PASS: today_remaining reflects manual_load_adjust ({} -> {}, +{:.2f}kWh)".format(baseline_remaining, manual_adjusted_remaining, expected_delta))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def _test_named_additional_load_in_predicted(my_predbat, failed):
    """
    Named loads (house_load_additional_forecast) are added to the plan unscaled, after load_scaling and the
    in-day adjustment. The predicted and adjusted totals must include them the same way, and the divergence
    ratio, which compares actual load with the raw model, must not move.
    """
    print("  test: named additional loads are counted, unscaled, in the predicted and adjusted totals")

    names = ["car_charging_hold", "car_charging_energy", "iboost_energy_subtract", "iboost_energy_today", "base_load", "load_forecast_only", "days_previous", "days_previous_weight", "load_minutes_age"]
    names += ["load_scaling", "load_scaling_dynamic", "manual_load_adjust", "house_load_additional_forecast_adjust", "now_utc", "midnight_utc", "minutes_now", "calculate_inday_adjustment", "plan_interval_minutes"]
    saved = {name: getattr(my_predbat, name) for name in names}

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 2.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.calculate_inday_adjustment = True
        my_predbat.plan_interval_minutes = 30

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 780  # 13:00
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        load_minutes = build_cumulative(0.02, 3000)
        import_minutes = build_cumulative(0.0, 3000)

        def run(adjust):
            """Run the comparison with the given named-load adjustment and return the published values."""
            my_predbat.house_load_additional_forecast_adjust = adjust
            my_predbat.load_today_comparison(load_minutes, {}, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
            values = my_predbat.dashboard_values
            return (
                values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["today_remaining"],
                values[my_predbat.prefix + ".load_energy_adjusted"]["attributes"]["today_remaining"],
                values[my_predbat.prefix + ".load_inday_adjustment"]["state"],
            )

        base_predicted, base_adjusted, base_factor = run({})
        # 1.2 kWh over 15:00-17:00: the adjustment map holds kWh per 30-minute plan slot for each minute
        predicted, adjusted, factor = run({minute: 0.3 for minute in range(15 * 60, 17 * 60)})

        if abs(predicted - (base_predicted + 1.2)) > 0.02:
            print("  ERROR: predicted today_remaining should rise by the unscaled 1.2 kWh named load ({} -> {}), got {}".format(base_predicted, round(base_predicted + 1.2, 2), predicted))
            failed = True
        if abs(adjusted - (base_adjusted + 1.2)) > 0.02:
            print("  ERROR: adjusted today_remaining should rise by the unscaled 1.2 kWh named load ({} -> {}), got {}".format(base_adjusted, round(base_adjusted + 1.2, 2), adjusted))
            failed = True
        if factor != base_factor:
            print("  ERROR: a named load should not change the in-day adjustment factor, {} -> {}".format(base_factor, factor))
            failed = True
        if not failed:
            print("  PASS: named loads add 1.2 kWh to predicted ({} -> {}) and adjusted ({} -> {}), factor unchanged".format(base_predicted, predicted, base_adjusted, adjusted))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def _test_named_load_that_ran_does_not_move_divergence(my_predbat, failed):
    """
    A named load that has run today is in the actual load but not in the model it is compared with. The divergence
    ratio takes it out, so a named load does not also scale up the rest of the day's forecast.
    """
    print("  test: a named load that has run does not change the in-day divergence")

    names = ["car_charging_hold", "car_charging_energy", "iboost_energy_subtract", "iboost_energy_today", "base_load", "load_forecast_only", "days_previous", "days_previous_weight", "load_minutes_age"]
    names += ["load_scaling", "load_scaling_dynamic", "manual_load_adjust", "house_load_additional_forecast_adjust", "now_utc", "midnight_utc", "minutes_now", "calculate_inday_adjustment", "plan_interval_minutes"]
    saved = {name: getattr(my_predbat, name) for name in names}

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.calculate_inday_adjustment = True
        my_predbat.plan_interval_minutes = 30

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 780  # 13:00
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        # Today's history has a 2 kWh named load over 09:00-11:00 (120-239 minutes before 13:00) on top of a flat 0.02 kWh/minute
        size = 3000
        data = {size - 1: 0.0}
        for i in range(size - 2, -1, -1):
            data[i] = data[i + 1] + 0.02 + (2.0 / 120 if 120 <= i < 240 else 0.0)
        load_minutes = MinuteArray(data, size)
        import_minutes = build_cumulative(0.0, size)

        def factor(adjust):
            """Run the comparison with the given named-load adjustment and return the divergence."""
            my_predbat.house_load_additional_forecast_adjust = adjust
            my_predbat.load_today_comparison(load_minutes, {}, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
            return my_predbat.dashboard_values[my_predbat.prefix + ".load_inday_adjustment"]["state"]

        unexplained = factor({})
        # The same 2 kWh as a named load: 0.5 kWh per 30-minute plan slot for each minute of 09:00-11:00
        explained = factor({minute: 0.5 for minute in range(9 * 60, 11 * 60)})
        baseline_data = build_cumulative(0.02, size)
        my_predbat.house_load_additional_forecast_adjust = {}
        my_predbat.load_today_comparison(baseline_data, {}, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
        baseline = my_predbat.dashboard_values[my_predbat.prefix + ".load_inday_adjustment"]["state"]

        if not unexplained > baseline:
            print("  ERROR: unexplained extra load should raise the in-day factor ({} vs baseline {})".format(unexplained, baseline))
            failed = True
        if abs(explained - baseline) > 0.5:
            print("  ERROR: a named load that ran should leave the in-day factor at the baseline {}, got {} (unexplained {})".format(baseline, explained, unexplained))
            failed = True
        if not failed:
            print("  PASS: in-day factor {} with the named load, {} without it, baseline {}".format(explained, unexplained, baseline))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def _test_heat_pump_forecast_does_not_move_divergence(my_predbat, failed):
    """
    The heat-pump forecast (#6157) goes on top with the named loads while its meter is taken out of the load history. It
    starts at now, so the in-day comparison of the rest of the house is unchanged by it. Put into load_forecast instead,
    it would dilute the factor, and the factor would then scale the heat pump by the rest of the house's divergence.
    """
    print("  test: the heat-pump forecast does not change the in-day divergence")

    names = ["car_charging_hold", "car_charging_energy", "iboost_energy_subtract", "iboost_energy_today", "base_load", "load_forecast_only", "days_previous", "days_previous_weight", "load_minutes_age"]
    names += ["load_scaling", "load_scaling_dynamic", "manual_load_adjust", "house_load_additional_forecast_adjust", "now_utc", "midnight_utc", "minutes_now", "calculate_inday_adjustment", "plan_interval_minutes"]
    saved = {name: getattr(my_predbat, name) for name in names}

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.house_load_additional_forecast_adjust = {}
        my_predbat.calculate_inday_adjustment = True
        my_predbat.plan_interval_minutes = 30

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        minutes_now = 900  # 15:00
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now

        # The load history is the rest of the house only, a steady 0.02 kWh/minute, with today running 25% over it
        size = 3000
        data = {size - 1: 0.0}
        for i in range(size - 2, -1, -1):
            data[i] = data[i + 1] + (0.025 if i < minutes_now else 0.02)
        load_minutes = MinuteArray(data, size)
        import_minutes = build_cumulative(0.0, size)

        def factor(load_forecast, load_adjust):
            """Run the comparison with the given load forecast and named-load adjustment and return the divergence."""
            my_predbat.house_load_additional_forecast_adjust = load_adjust
            my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
            return my_predbat.dashboard_values[my_predbat.prefix + ".load_inday_adjustment"]["state"]

        baseline = factor({}, {})
        # As fetch_heat_pump_forecast() builds it: cumulative from midnight, zero up to now, 0.03 kWh/minute after
        forecast = {minute: (0.03 * (minute - minutes_now) if minute >= minutes_now else 0.0) for minute in range(0, 2 * 24 * 60 + 1)}
        on_top = factor({}, my_predbat.add_heat_pump_forecast({}, forecast))
        # The same forecast put into load_forecast, which the named-load route avoids
        in_load_forecast = factor(forecast, {})

        if abs(on_top - baseline) > 0.01:
            print("  ERROR: the heat-pump forecast should leave the in-day factor at {}, got {}".format(baseline, on_top))
            failed = True
        if not in_load_forecast < baseline - 1:
            print("  ERROR: in load_forecast the heat pump should dilute the factor ({} vs {}), so this test would catch it".format(in_load_forecast, baseline))
            failed = True
        if not failed:
            print("  PASS: in-day factor {} with the heat-pump forecast on top, {} without, {} through load_forecast".format(on_top, baseline, in_load_forecast))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


def _test_predicted_today_stable_across_the_day(my_predbat, failed):
    """
    Follow-up regression test for issue #4496: load_energy_predicted's state/"today" total
    (the whole midnight-to-midnight forecast, as opposed to "today_remaining") must not drift
    as minutes_now advances through the day when load_scaling != 1.0. The two fixes above
    (#4506, #4511) applied load_scaling/load_scaling_dynamic/manual_load_adjust to future
    minutes only, correctly fixing today_remaining, but load_total_pred - the same accumulator
    the whole-day "today" total was read from - summed those scaled future buckets alongside
    unscaled past buckets. As minutes_now advanced, buckets kept flipping from the scaled group
    to the unscaled one, so the published "today" total silently shrank (with load_scaling > 1)
    or grew (with load_scaling < 1) even though nothing about the underlying forecast changed -
    exactly the "prediction drops from 11.5kWh to 11.3kWh by 08:00" regression a user reported
    after taking the #4511 fix. This asserts the whole-day total is identical whether computed
    at the start of the day or partway through it, given the same underlying load model.
    """
    print("  test: load_energy_predicted's whole-day 'today' total is stable as minutes_now advances")

    saved = {
        "car_charging_hold": my_predbat.car_charging_hold,
        "car_charging_energy": my_predbat.car_charging_energy,
        "iboost_energy_subtract": my_predbat.iboost_energy_subtract,
        "iboost_energy_today": my_predbat.iboost_energy_today,
        "base_load": my_predbat.base_load,
        "load_forecast_only": my_predbat.load_forecast_only,
        "days_previous": my_predbat.days_previous,
        "days_previous_weight": my_predbat.days_previous_weight,
        "load_minutes_age": my_predbat.load_minutes_age,
        "load_scaling": my_predbat.load_scaling,
        "load_scaling_dynamic": my_predbat.load_scaling_dynamic,
        "manual_load_adjust": my_predbat.manual_load_adjust,
        "now_utc": my_predbat.now_utc,
        "midnight_utc": my_predbat.midnight_utc,
        "minutes_now": my_predbat.minutes_now,
    }

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.05
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}

        midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
        my_predbat.midnight_utc = midnight_utc

        load_minutes = build_cumulative(0.02, 3000)  # 0.02 kWh/min -> 0.1 kWh per 5-min bucket
        load_forecast = {}
        import_minutes = build_cumulative(0.0, 3000)

        # Same day, same underlying load model, only minutes_now differs: at midnight (nothing
        # elapsed yet) and again mid-afternoon (most of the day elapsed).
        today_at_midnight = None
        today_mid_afternoon = None
        for minutes_now in (0, 900):  # 00:00 and 15:00
            my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
            my_predbat.minutes_now = minutes_now
            my_predbat.load_today_comparison(load_minutes, load_forecast, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)
            attrs = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]
            state = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["state"]
            if minutes_now == 0:
                today_at_midnight = attrs["today"]
                state_at_midnight = state
            else:
                today_mid_afternoon = attrs["today"]
                state_mid_afternoon = state

        if today_at_midnight <= 0:
            print("  ERROR: today total at midnight should be positive for this to be a meaningful test, got {}".format(today_at_midnight))
            failed = True
        elif abs(today_mid_afternoon - today_at_midnight) > 0.02:
            print("  ERROR: 'today' total drifted as minutes_now advanced - midnight {} vs 15:00 {} (load_scaling=1.05 constant throughout)".format(today_at_midnight, today_mid_afternoon))
            failed = True
        elif abs(state_mid_afternoon - state_at_midnight) > 0.02:
            print("  ERROR: state drifted as minutes_now advanced - midnight {} vs 15:00 {} (load_scaling=1.05 constant throughout)".format(state_at_midnight, state_mid_afternoon))
            failed = True
        else:
            print("  PASS: 'today' total and state stayed flat across the day ({} at 00:00, {} at 15:00)".format(today_at_midnight, today_mid_afternoon))
    finally:
        for key, value in saved.items():
            setattr(my_predbat, key, value)

    return failed


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _test_yesterday_factor_read_at_yesterday_end_on_clock_change(my_predbat, failed):
    """GH#5760: on a clock-change day the in-day adjustment carries yesterday's final factor, not one from an hour off.

    The load_inday_adjustment history is keyed by real elapsed time while minutes_now counts wall-clock minutes. At 02:00
    GMT on the autumn change day (wall minutes 120, real 180 since local midnight) yesterday's factor has full weight, so
    the result is yesterday's 23:59 BST value (150% -> 1.5), not today's 00:59 BST one (80% -> 0.8).
    """
    print("  test: yesterday's in-day factor read at yesterday's end on a clock-change day (GH#5760)")
    london = pytz.timezone("Europe/London")
    saved = {name: getattr(my_predbat, name) for name in ("now_utc", "midnight_utc", "minutes_now", "local_tz", "calculate_inday_adjustment", "load_inday_carry", "log")}
    saved_history = my_predbat.__dict__.get("get_history_wrapper")
    prefix = my_predbat.prefix

    def _stamp(when_utc):
        """Format a UTC time as Home Assistant history stamps it."""
        return when_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")

    history = [[{"state": str(value), "last_updated": _stamp(when)} for when, value in [(datetime(2026, 10, 24, 12, 0), 120.0), (datetime(2026, 10, 24, 22, 59), 150.0), (datetime(2026, 10, 24, 23, 59), 80.0)]]]

    def _get_history_wrapper(entity_id, days=30, required=True, tracked=True):
        """Return the canned history for the entity under test."""
        return history if entity_id == prefix + ".load_inday_adjustment" else None

    try:
        my_predbat.log = lambda *a, **kw: None
        my_predbat.local_tz = london
        my_predbat.calculate_inday_adjustment = True
        now_local = london.normalize(london.localize(datetime(2026, 10, 25, 2, 0)))
        my_predbat.now_utc = now_local
        my_predbat.midnight_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        my_predbat.minutes_now = int((now_local - my_predbat.midnight_utc).total_seconds() / 60)
        my_predbat.get_history_wrapper = _get_history_wrapper
        result = my_predbat.load_today_comparison({}, {}, {}, {}, minutes_now=my_predbat.minutes_now, save=False)
        if abs(result - 1.5) > 0.001:
            print("  ERROR: expected yesterday's final factor 1.5 on the autumn change day, got {}{}".format(result, " - today's early factor" if abs(result - 0.8) < 0.001 else ""))
            failed = True
        else:
            print("  PASS: yesterday's final in-day factor used on the clock-change day")
        if abs(my_predbat.load_inday_carry - 0.5) > 0.001:
            print("  ERROR: expected a carry of 0.5 from yesterday's final factor on the autumn change day, got {}".format(my_predbat.load_inday_carry))
            failed = True
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        if saved_history is None:
            my_predbat.__dict__.pop("get_history_wrapper", None)
        else:
            my_predbat.get_history_wrapper = saved_history
    return failed


def _test_carry_recorded_and_faded_in_adjusted_curve(my_predbat, failed):
    """
    The comparison records how much of today's factor came from yesterday, and the adjusted curve on the chart fades it
    slot by slot exactly as the plan does. With the in-day adjustment off, or LoadML as the source, nothing is carried.
    """
    print("  test: yesterday's part of the in-day factor is recorded and fades in the adjusted curve")
    names = ["car_charging_hold", "car_charging_energy", "iboost_energy_subtract", "iboost_energy_today", "base_load", "load_forecast_only", "days_previous", "days_previous_weight", "load_minutes_age"]
    names += ["load_scaling", "load_scaling_dynamic", "manual_load_adjust", "house_load_additional_forecast_adjust", "now_utc", "midnight_utc", "minutes_now", "calculate_inday_adjustment", "plan_interval_minutes"]
    names += ["load_inday_carry", "args"]
    saved = {name: getattr(my_predbat, name) for name in names}
    saved_history = my_predbat.__dict__.get("get_history_wrapper")
    history_entity = my_predbat.prefix + ".load_inday_adjustment"
    midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    minutes_now = 60  # 01:00
    history = [[{"state": "150.0", "last_updated": (midnight_utc - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S+00:00")}]]

    def _get_history_wrapper(entity_id, days=30, required=True, tracked=True):
        """Return yesterday's factor of 150% for the in-day adjustment."""
        return history if entity_id == history_entity else None

    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.house_load_additional_forecast_adjust = {}
        my_predbat.calculate_inday_adjustment = True
        my_predbat.plan_interval_minutes = 30
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now
        my_predbat.get_history_wrapper = _get_history_wrapper
        my_predbat.args = {**saved["args"], "load_ml_enable": False, "load_ml_source": False}

        per_step = 1.0  # 0.2 kWh per minute
        load_minutes = build_cumulative(per_step / 5, 3000)
        import_minutes = build_cumulative(0.0, 3000)

        def run():
            """Run the comparison at 01:00 and return today's factor."""
            return my_predbat.load_today_comparison(load_minutes, {}, {}, import_minutes, minutes_now=minutes_now, step=5, save=True)

        result = run()
        if abs(result - 1.5) > 0.001 or abs(my_predbat.load_inday_carry - 0.5) > 0.001:
            print("  ERROR: expected factor 1.5 and carry 0.5 at 01:00, got {} and {}".format(result, my_predbat.load_inday_carry))
            failed = True
        curve = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_adjusted"]["attributes"]["results"]
        # At 20:00 a sixth of yesterday's 50% is left: 1.5 + 0.5 * (1/6 - 1)
        for minute, literal in ((65, 1.5), (20 * 60, 1.0833)):
            stamps = [(midnight_utc + timedelta(minutes=when)).strftime(TIME_FORMAT) for when in (minute - 5, minute)]
            got = curve[stamps[1]] - curve[stamps[0]]
            want = per_step * my_predbat.inday_adjustment_at(minute, result, my_predbat.load_inday_carry, minutes_now)
            if abs(got - want) > 0.002 or abs(got - per_step * literal) > 0.002:
                print("  ERROR: adjusted curve step at minute {} is {:.4f}, plan would use {:.4f}, expected {:.4f}".format(minute, got, want, per_step * literal))
                failed = True

        for label, inday, load_ml in (("in-day adjustment off", False, False), ("LoadML as the source", True, True)):
            my_predbat.calculate_inday_adjustment = inday
            my_predbat.args = {**saved["args"], "load_ml_enable": load_ml, "load_ml_source": load_ml}
            my_predbat.load_inday_carry = 0.5
            result = run()
            if result != 1.0 or my_predbat.load_inday_carry != 0.0:
                print("  ERROR: with {} expected factor 1.0 and carry 0.0, got {} and {}".format(label, result, my_predbat.load_inday_carry))
                failed = True
        if not failed:
            print("  PASS: carry recorded, faded in the adjusted curve, and cleared when the adjustment does not apply")
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        if saved_history is None:
            my_predbat.__dict__.pop("get_history_wrapper", None)
        else:
            my_predbat.get_history_wrapper = saved_history
    return failed


def _test_two_low_days_stay_low(my_predbat, failed):
    """
    When yesterday and today are both very low, such as on a holiday, the factor is held at its 0.5 limit. The fade must
    not start from that limit and climb: with yesterday's part gone, today's own measurement still says 0.5 or less.
    """
    print("  test: two very low days running do not lift the evening forecast off the 0.5 limit")
    names = ["car_charging_hold", "car_charging_energy", "iboost_energy_subtract", "iboost_energy_today", "base_load", "load_forecast_only", "days_previous", "days_previous_weight", "load_minutes_age"]
    names += ["load_scaling", "load_scaling_dynamic", "manual_load_adjust", "house_load_additional_forecast_adjust", "now_utc", "midnight_utc", "minutes_now", "calculate_inday_adjustment", "plan_interval_minutes"]
    names += ["load_inday_carry", "metric_inday_adjust_damping", "args"]
    saved = {name: getattr(my_predbat, name) for name in names}
    saved_history = my_predbat.__dict__.get("get_history_wrapper")
    history_entity = my_predbat.prefix + ".load_inday_adjustment"
    midnight_utc = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    minutes_now = 15 * 60
    history = [[{"state": "50.0", "last_updated": (midnight_utc - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S+00:00")}]]
    size = 3000
    # 0.02 kWh a minute yesterday, 30% of it today
    data = {size - 1: 0.0}
    for i in range(size - 2, -1, -1):
        data[i] = data[i + 1] + (0.006 if i < minutes_now else 0.02)

    try:
        for name, value in dict(car_charging_hold=False, car_charging_energy=None, iboost_energy_subtract=False, iboost_energy_today=None, base_load=0.0, load_forecast_only=False, days_previous=[1], days_previous_weight=[1.0], load_minutes_age=1).items():
            setattr(my_predbat, name, value)
        for name, value in dict(load_scaling=1.0, load_scaling_dynamic={}, manual_load_adjust={}, house_load_additional_forecast_adjust={}, calculate_inday_adjustment=True, plan_interval_minutes=30, metric_inday_adjust_damping=0.95).items():
            setattr(my_predbat, name, value)
        my_predbat.midnight_utc = midnight_utc
        my_predbat.now_utc = midnight_utc + timedelta(minutes=minutes_now)
        my_predbat.minutes_now = minutes_now
        my_predbat.get_history_wrapper = lambda entity_id, days=30, required=True, tracked=True: history if entity_id == history_entity else None
        my_predbat.args = {**saved["args"], "load_ml_enable": False, "load_ml_source": False}
        result = my_predbat.load_today_comparison(MinuteArray(data, size), {}, {}, build_cumulative(0.0, size), minutes_now=minutes_now, step=5, save=False)
        # Without yesterday the blend comes to 0.54. Taking all of yesterday's part off the limited factor instead would
        # give 0.5 + 0.5 * 0.375 = 0.69
        last = my_predbat.inday_adjustment_at(23 * 60 + 55, result, my_predbat.load_inday_carry, minutes_now)
        if result != 0.5 or abs(last - 0.538) > 0.01:
            print("  ERROR: expected the factor at its 0.5 limit now and 0.538 at 23:55, got {} and {:.3f}".format(result, last))
            failed = True
        else:
            print("  PASS: the last slot of a second low day stays at {:.3f}".format(last))
        # The clocks go back: the 25th hour is past the end of the blend, with nothing of yesterday left to fade
        my_predbat.inday_yesterday_weight = lambda minutes: 0.0
        my_predbat.load_today_comparison(MinuteArray(data, size), {}, {}, build_cumulative(0.0, size), minutes_now=minutes_now, step=5, save=False)
        if my_predbat.load_inday_carry != 0.0:
            print("  ERROR: with no weight left nothing should be carried, got {}".format(my_predbat.load_inday_carry))
            failed = True
    finally:
        my_predbat.__dict__.pop("inday_yesterday_weight", None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
        if saved_history is None:
            my_predbat.__dict__.pop("get_history_wrapper", None)
        else:
            my_predbat.get_history_wrapper = saved_history
    return failed


def _run_comparison_at(my_predbat, now_local):
    """Run load_today_comparison at now_local with a constant 0.1 kWh per 5 minutes, returning the midnight_utc it used."""
    names = (
        "car_charging_hold",
        "car_charging_energy",
        "iboost_energy_subtract",
        "iboost_energy_today",
        "base_load",
        "load_forecast_only",
        "days_previous",
        "days_previous_weight",
        "load_minutes_age",
        "load_scaling",
        "load_scaling_dynamic",
        "manual_load_adjust",
        "now_utc",
        "midnight_utc",
        "minutes_now",
        "local_tz",
    )
    saved = {name: getattr(my_predbat, name) for name in names}
    try:
        my_predbat.car_charging_hold = False
        my_predbat.car_charging_energy = None
        my_predbat.iboost_energy_subtract = False
        my_predbat.iboost_energy_today = None
        my_predbat.base_load = 0.0
        my_predbat.load_forecast_only = False
        my_predbat.days_previous = [1]
        my_predbat.days_previous_weight = [1.0]
        my_predbat.load_minutes_age = 1
        my_predbat.load_scaling = 1.0
        my_predbat.load_scaling_dynamic = {}
        my_predbat.manual_load_adjust = {}
        my_predbat.local_tz = pytz.timezone("Europe/London")
        my_predbat.now_utc = now_local
        my_predbat.midnight_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        my_predbat.minutes_now = int((now_local - my_predbat.midnight_utc).total_seconds() / 60)
        midnight_utc = my_predbat.midnight_utc
        my_predbat.load_today_comparison(build_cumulative(0.02, 3000), {}, {}, build_cumulative(0.0, 3000), minutes_now=my_predbat.minutes_now, step=5, save=True)
        return midnight_utc
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)


def _test_clock_change_day_edges(my_predbat, failed):
    """GH#5760: the spring day starts an hour into the plan axis, and the row loop stops where yesterday's data runs out."""
    print("  test: load_today_comparison covers the real day either side of a clock change (GH#5760)")
    london = pytz.timezone("Europe/London")

    # 12:00 BST on the spring change day: 23 real hours of 0.02 kWh per minute. Counting from minute 0 would add an hour (28.8)
    _run_comparison_at(my_predbat, london.normalize(london.localize(datetime(2027, 3, 28, 12, 0))))
    actual = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_actual"]["state"]
    if abs(actual - 27.6) > 0.001:
        print("  ERROR: expected 27.6 kWh for the 23-hour spring day, got {}".format(actual))
        failed = True
    else:
        print("  PASS: spring day counted from its real start")

    # 00:30 BST before the autumn change: rows after minute 1465 would read yesterday's data beyond the point it exists
    midnight_utc = _run_comparison_at(my_predbat, london.normalize(london.localize(datetime(2026, 10, 25, 0, 30))))
    results = my_predbat.dashboard_values[my_predbat.prefix + ".load_energy_predicted"]["attributes"]["results"]
    last_kept = (midnight_utc + timedelta(minutes=1465)).strftime(TIME_FORMAT)
    first_dropped = (midnight_utc + timedelta(minutes=1470)).strftime(TIME_FORMAT)
    if last_kept not in results or first_dropped in results:
        print("  ERROR: expected the rows to end at {}, last row was {}".format(last_kept, max(results)))
        failed = True
    else:
        print("  PASS: rows stop where yesterday's data runs out")
    return failed


def test_load_today_comparison(my_predbat):
    """
    Unit tests for load_today_comparison() covering the None-guard fix
    for dp2() calls when filtered_today() returns None, the
    import-exceeds-load regression (batpred#4154, #2537), the
    load_scaling/load_scaling_dynamic/manual_load_adjust-not-applied
    regression (#4496), and the whole-day "today" total drifting as
    minutes_now advances (#4496 follow-up).
    """
    failed = False
    print("**** Running load_today_comparison tests ****")

    failed = _test_none_guard_no_crash(my_predbat, failed)
    failed = _test_import_exceeding_load_still_counted(my_predbat, failed) or failed
    failed = _test_load_scaling_applied_to_predicted(my_predbat, failed) or failed
    failed = _test_load_scaling_dynamic_and_manual_adjust_applied_to_predicted(my_predbat, failed) or failed
    failed = _test_named_additional_load_in_predicted(my_predbat, failed) or failed
    failed = _test_named_load_that_ran_does_not_move_divergence(my_predbat, failed) or failed
    failed = _test_heat_pump_forecast_does_not_move_divergence(my_predbat, failed) or failed
    failed = _test_predicted_today_stable_across_the_day(my_predbat, failed) or failed
    failed = _test_yesterday_factor_read_at_yesterday_end_on_clock_change(my_predbat, failed) or failed
    failed = _test_carry_recorded_and_faded_in_adjusted_curve(my_predbat, failed) or failed
    failed = _test_two_low_days_stay_low(my_predbat, failed) or failed
    failed = _test_clock_change_day_edges(my_predbat, failed) or failed

    return failed
