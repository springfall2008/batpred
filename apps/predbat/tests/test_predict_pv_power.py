# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from prediction import Prediction
from tests.test_infra import reset_inverter


def _run_flat_pv(my_predbat, plan_interval_minutes, flat_pv_kw):
    """
    Run a real run_prediction(save="best") with a known, flat PV forecast and return the
    resulting Prediction object so predict_pv_power can be inspected.
    """
    my_predbat.plan_interval_minutes = plan_interval_minutes
    reset_inverter(my_predbat)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.end_record = my_predbat.forecast_minutes

    per_minute_kwh = flat_pv_kw / 60.0
    horizon = my_predbat.forecast_minutes + my_predbat.minutes_now + 10
    my_predbat.pv_forecast_minute = {m: per_minute_kwh for m in range(0, horizon)}
    my_predbat.pv_forecast_minute10 = dict(my_predbat.pv_forecast_minute)
    my_predbat.load_minutes_step = {m: 0.0 for m in range(0, horizon)}
    my_predbat.load_minutes_step10 = dict(my_predbat.load_minutes_step)

    pv_step = {m: per_minute_kwh * 5 for m in range(0, horizon, 5)}
    load_step = {m: 0.0 for m in range(0, horizon, 5)}
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)

    my_predbat.run_prediction([], [], [], [], False, end_record=my_predbat.end_record, save="best")
    return my_predbat.prediction


def test_predict_pv_power_matches_input_regardless_of_plan_interval(my_predbat):
    """
    Regression test for issue #4361: predict_pv_power (which feeds pv_power_best, the source of
    the "PV Power (Predicted)" trace on the LoadMLPower chart) must report the same instantaneous
    kW as the underlying flat PV forecast, regardless of plan_interval_minutes.

    Root cause: the formula converts two summed PREDICT_STEP (5-min) energy chunks into an
    instantaneous kW reading via a 60/(2*step) constant - PR #2865 (2025-11-07) accidentally
    replaced that constant with self.plan_interval_minutes, which is unrelated to how many raw
    5-minute steps are being summed. That made the reported PV power scale with
    plan_interval_minutes/30 - correct only for the 30-minute default, and exactly half for
    anyone on 15-minute plan intervals (as in #4361), a third for 10-minute, etc.
    """
    print("**** Running predict_pv_power plan-interval-independence test ****")
    failed = False

    # my_predbat is a shared fixture reused by every test module in the suite - save everything
    # this test mutates and restore it afterwards so later tests (e.g. model_kernel, which assumes
    # the 30-minute default) aren't left running against a stale plan_interval_minutes. Some of
    # these (load_minutes_step*, prediction) aren't set until a real update_pred() cycle or
    # calculate_plan() runs, so on a fresh fixture they may not exist as attributes at all -
    # restoring them to None in that case would still leave the fixture in a worse state than
    # before (an attribute that exists but is None, instead of not existing), so track presence
    # and delete rather than assign None when the attribute was absent to begin with.
    attrs_to_restore = ["plan_interval_minutes", "forecast_minutes", "end_record", "pv_forecast_minute", "pv_forecast_minute10", "load_minutes_step", "load_minutes_step10", "prediction"]
    had_attr = {name: hasattr(my_predbat, name) for name in attrs_to_restore}
    original_value = {name: getattr(my_predbat, name, None) for name in attrs_to_restore if had_attr[name]}

    try:
        flat_pv_kw = 4.0
        for plan_interval_minutes in [30, 15, 10]:
            pred = _run_flat_pv(my_predbat, plan_interval_minutes, flat_pv_kw)
            values = list(pred.predict_pv_power.values())
            # Skip the first/last couple of samples in case of edge alignment effects, check a mid-horizon one
            sample = values[len(values) // 2]
            if abs(sample - flat_pv_kw) > 0.01:
                print("ERROR: plan_interval_minutes={} flat PV input={}kW but predict_pv_power sample={}kW".format(plan_interval_minutes, flat_pv_kw, sample))
                failed = True
            else:
                print("  plan_interval_minutes={}: predict_pv_power={}kW (expected {}kW) - OK".format(plan_interval_minutes, sample, flat_pv_kw))
    finally:
        for name in attrs_to_restore:
            if had_attr[name]:
                setattr(my_predbat, name, original_value[name])
            else:
                try:
                    delattr(my_predbat, name)
                except AttributeError:
                    pass

    if failed:
        print("Test: predict_pv_power_matches_input_regardless_of_plan_interval FAILED")
    else:
        print("Test: predict_pv_power_matches_input_regardless_of_plan_interval PASSED")

    return failed


def _run_clipping_case(my_predbat, pv_kw_steps, **settings):
    """
    Run a 24 hour save="best" prediction with no house load and a PV forecast that repeats pv_kw_steps (kW per
    5-minute step), with settings applied over the reset inverter. Returns the Prediction object.
    """
    reset_inverter(my_predbat)
    for name, value in settings.items():
        setattr(my_predbat, name, value)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.end_record = my_predbat.forecast_minutes
    horizon = my_predbat.forecast_minutes + my_predbat.minutes_now + 10
    pv_step = {m: pv_kw_steps[(m // 5) % len(pv_kw_steps)] * 5 / 60.0 for m in range(0, horizon, 5)}
    load_step = {m: 0.0 for m in range(0, horizon, 5)}
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.run_prediction([], [], [], [], False, end_record=my_predbat.end_record, save="best")
    return my_predbat.prediction


def test_predict_pv_power_after_clipping(my_predbat):
    """
    #4112 - predbat.pv_power_after_clipping_best is the PV forecast less the solar the simulation clips: equal to the
    forecast while the battery takes the excess, down at the limit once it cannot, and in step with Clip kWh.
    """
    print("**** Running predict_pv_power_after_clipping test ****")
    failed = False
    limit = 3.68
    # A 3.68kW inverter whose 5kWh battery can charge at 5.76kW
    base = {"inverter_limit": limit / 60.0, "battery_rate_max_charge": 5.76 / 60.0, "battery_rate_max_charge_dc": 5.76 / 60.0, "charge_rate_now": 5.76 / 60.0, "soc_max": 5.0}
    hybrid = dict(base, inverter_hybrid=True)
    # (name, PV kW per step, settings, expected kW early on, expected kW at mid-horizon)
    cases = [
        ("hybrid, battery fills then PV clips at inverter_limit", [5.0], dict(hybrid, soc_kw=0.0), 5.0, limit),
        ("hybrid, battery full from the start", [5.0], dict(hybrid, soc_kw=5.0), limit, limit),
        ("hybrid, PV under the limit never clips", [3.0], dict(hybrid, soc_kw=5.0), 3.0, 3.0),
        # Alternate steps of 5kW and 2kW average 3.5kW, under the limit, but each 5kW step still loses 1.32kW
        ("hybrid, cloud model steps either side of the limit", [5.0, 2.0], dict(hybrid, soc_kw=5.0), (limit + 2.0) / 2, (limit + 2.0) / 2),
        ("AC-coupled, export limit with a full battery", [5.0], dict(base, soc_kw=5.0, export_limit=2.5 / 60.0), 2.5, 2.5),
        ("AC-coupled, pv_ac_limit", [5.0], dict(base, soc_kw=0.0, pv_ac_limit=4.0 / 60.0), 4.0, 4.0),
        ("no export allowed and a full battery clips everything", [5.0], dict(hybrid, soc_kw=5.0, export_limit=0.0), 0.0, 0.0),
    ]
    for name, pv_kw_steps, settings, expect_early, expect_mid in cases:
        pred = _run_clipping_case(my_predbat, pv_kw_steps, **settings)
        forecast = pred.predict_pv_power
        published = my_predbat.dashboard_values.get(my_predbat.prefix + ".pv_power_after_clipping_best", {}).get("attributes", {}).get("results")
        if published is None:
            print("ERROR: {}: pv_power_after_clipping_best was not published".format(name))
            failed = True
            continue
        after = pred.predict_pv_power_after_clipping
        if list(after) != list(forecast):
            print("ERROR: {}: timestamps differ from predict_pv_power".format(name))
            failed = True
            continue
        values = list(after.values())
        for label, value, expected in [("early", values[2], expect_early), ("mid-horizon", values[len(values) // 2], expect_mid)]:
            if abs(value - expected) > 0.01:
                print("ERROR: {}: {} PV after clipping should be {}kW, got {}kW".format(name, label, expected, value))
                failed = True
        if any(value > forecast[stamp] or value < 0 for stamp, value in after.items()):
            print("ERROR: {}: PV after clipping should stay between 0 and the forecast".format(name))
            failed = True

        # The area between the two lines is what the plan's Clip kWh column adds up to, within one step's PV because
        # each sample averages two steps and the horizon's first and last steps are only counted once
        gap_kwh = sum(forecast[stamp] - value for stamp, value in after.items()) * 5 / 60.0
        clip_kwh = max(pred.predict_clipped_best.values())
        if abs(gap_kwh - clip_kwh) > max(pv_kw_steps) * 5 / 60.0 + 0.05:
            print("ERROR: {}: gap between the lines is {}kWh but the plan clips {}kWh".format(name, gap_kwh, clip_kwh))
            failed = True

        if published != my_predbat.filtered_times(after):
            print("ERROR: {}: pv_power_after_clipping_best results should be the series after clipping".format(name))
            failed = True
        # The web chart leaves the line out when the published series are equal, so they must match exactly if nothing is clipped
        unclipped = published == my_predbat.dashboard_values[my_predbat.prefix + ".pv_power_best"]["attributes"]["results"]
        if unclipped != (clip_kwh == 0):
            print("ERROR: {}: published series equal to pv_power_best is {} with {}kWh clipped".format(name, unclipped, clip_kwh))
            failed = True

    print("Test: predict_pv_power_after_clipping {}".format("FAILED" if failed else "PASSED"))
    return failed


def run_predict_pv_power_tests(my_predbat):
    """Run all predict_pv_power regression tests."""
    failed = False
    failed |= test_predict_pv_power_matches_input_regardless_of_plan_interval(my_predbat)
    failed |= test_predict_pv_power_after_clipping(my_predbat)
    return failed
