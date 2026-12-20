# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for the clipping exposure measure (clip_exposure.py) and the predbat.clip_exposure sensor."""

from clip_exposure import clip_charge_rate, clip_exposure

STEP = 5


def kw_steps(powers):
    """A stepped series (kWh per 5 minutes keyed by minutes from now) from a list of kW values."""
    return {index * STEP: power * STEP / 60.0 for index, power in enumerate(powers)}


def per_minute(kw):
    """kW as kWh per minute, the unit Predbat keeps limits and charge rates in."""
    return kw / 60.0


def close(value, expected):
    """True when value is within rounding of expected."""
    return abs(value - expected) < 1e-6


def check(failed, condition, message):
    """Print message and count a failure when condition is false."""
    if not condition:
        print("ERROR: " + message)
        return failed + 1
    return failed


def test_hybrid_inverter_limit():
    """A hybrid at its inverter limit: the excess, the refill after the window, and spare-over-load only."""
    failed = 0
    pv = kw_steps([6.5, 6.5, 2.0, 2.0, 2.0, 0.2])
    load = kw_steps([0.5] * 6)
    rates = {minute: 19.5 for minute in range(600, 700)}
    result = clip_exposure(pv, load, 6, 600, per_minute(5.5), per_minute(5.5), per_minute(4.4), True, rates)
    failed = check(failed, result["window_start"] == 600 and result["window_end"] == 610, "window should be 600-610, got {}-{}".format(result["window_start"], result["window_end"]))
    failed = check(failed, close(result["potential_kwh"], 2 * 1.0 * STEP / 60), "potential should be 1 kW over for 10 minutes, got {}".format(result["potential_kwh"]))
    failed = check(failed, close(result["potential_cost"], result["potential_kwh"] * 19.5), "potential cost should be at the export rate, got {}".format(result["potential_cost"]))
    failed = check(failed, result["unavoidable_kwh"] == 0, "nothing should be unavoidable under the charge rate, got {}".format(result["unavoidable_kwh"]))
    # Three steps of 1.5 kW spare; the last step has less PV than load and must not count against it
    failed = check(failed, close(result["refill_kwh"], 3 * 1.5 * STEP / 60), "refill should be the spare over load after the window, got {}".format(result["refill_kwh"]))
    failed = check(failed, close(result["refill_hours"], 0.25), "refill hours should count only steps with spare, got {}".format(result["refill_hours"]))
    return failed


def test_charge_rate_cap():
    """Solar over the limit by more than the battery can charge at is partly unavoidable."""
    failed = 0
    result = clip_exposure(kw_steps([11.0]), kw_steps([0.0]), 1, 0, per_minute(5.5), per_minute(5.5), per_minute(4.4), True, {})
    failed = check(failed, close(result["potential_kwh"], 4.4 * STEP / 60), "potential should be capped at the charge rate, got {}".format(result["potential_kwh"]))
    failed = check(failed, close(result["unavoidable_kwh"], 1.1 * STEP / 60), "the rest should be unavoidable, got {}".format(result["unavoidable_kwh"]))
    return failed


def test_hybrid_export_limit():
    """On a hybrid with a lower export limit, load raises what the AC side can pass."""
    failed = 0
    result = clip_exposure(kw_steps([5.0]), kw_steps([1.0]), 1, 0, per_minute(10.0), per_minute(3.0), per_minute(5.0), True, {})
    failed = check(failed, close(result["potential_kwh"], 1.0 * STEP / 60), "5 kW against 3 kW export plus 1 kW load should leave 1 kW over, got {}".format(result["potential_kwh"]))
    return failed


def test_hybrid_inverter_loss():
    """On a hybrid the export limit applies after the inverter's loss, so it passes more PV than export plus load."""
    failed = 0
    # 6 kW PV, 5 kW inverter, 3.68 kW export, 0.5 kW load, 4% loss: room is min(5, 4.18 / 0.96) = 4.354 kW
    result = clip_exposure(kw_steps([6.0]), kw_steps([0.5]), 1, 0, per_minute(5.0), per_minute(3.68), per_minute(5.0), True, {}, inverter_loss=0.96)
    failed = check(failed, close(result["potential_kwh"], (6.0 - 4.18 / 0.96) * STEP / 60), "excess should allow for the inverter loss, got {}".format(result["potential_kwh"]))
    # Just under (export + load) / loss is not over the limit at all
    result = clip_exposure(kw_steps([4.3]), kw_steps([0.5]), 1, 0, per_minute(5.0), per_minute(3.68), per_minute(5.0), True, {}, inverter_loss=0.96)
    failed = check(failed, result["window_start"] is None, "PV under (export + load) / loss should not open a window")
    return failed


def test_two_stretches():
    """Two stretches over the limit make one window; spare solar between them is not refill, only after the last."""
    failed = 0
    pv = kw_steps([6.5, 2.0, 6.5, 2.0])
    load = kw_steps([0.5] * 4)
    result = clip_exposure(pv, load, 4, 0, per_minute(5.5), per_minute(5.5), per_minute(4.4), True, {})
    failed = check(failed, result["window_start"] == 0 and result["window_end"] == 15, "window should span both stretches, got {}-{}".format(result["window_start"], result["window_end"]))
    failed = check(failed, close(result["potential_kwh"], 2 * 1.0 * STEP / 60), "both stretches should count, got {}".format(result["potential_kwh"]))
    failed = check(failed, close(result["refill_kwh"], 1.5 * STEP / 60), "only spare solar after the window is refill, got {}".format(result["refill_kwh"]))
    return failed


def test_charge_rate():
    """The charge rate the battery takes solar at, as prediction.py charges it from PV."""
    failed = 0
    ac, dc, limit = per_minute(3.0), per_minute(5.0), per_minute(4.0)
    failed = check(failed, close(clip_charge_rate(True, ac, dc, 1.0, limit), dc), "a hybrid should charge from PV at the DC rate when it is faster")
    failed = check(failed, close(clip_charge_rate(True, dc, ac, 1.0, limit), ac), "a hybrid should charge from PV at the DC rate when it is slower")
    failed = check(failed, close(clip_charge_rate(True, ac, dc, 0.5, limit), dc * 0.5), "the scaling should apply on a hybrid")
    failed = check(failed, close(clip_charge_rate(False, ac, dc, 1.0, limit), ac), "AC-coupled should charge at its AC rate under the inverter limit")
    # Scaling above 1 cannot take an AC-coupled battery past its inverter's limit
    failed = check(failed, close(clip_charge_rate(False, ac, dc, 2.0, limit), limit), "AC-coupled scaled charging should be capped at the inverter limit")
    return failed


def test_ac_coupled():
    """AC-coupled: pv_ac_limit clipping is not counted, the inverter limit does not clip PV, only export plus load does."""
    failed = 0
    result = clip_exposure(kw_steps([6.0]), kw_steps([1.0]), 1, 0, per_minute(3.0), per_minute(3.0), per_minute(5.0), False, {}, pv_ac_limit=per_minute(5.0))
    failed = check(failed, close(result["potential_kwh"], 1.0 * STEP / 60), "PV capped at 5 kW against 3 kW export plus 1 kW load should leave 1 kW, got {}".format(result["potential_kwh"]))
    return failed


def test_no_clipping():
    """No step over the limit gives no window and no refill."""
    failed = 0
    result = clip_exposure(kw_steps([3.0, 2.0]), kw_steps([0.5, 0.5]), 2, 0, per_minute(5.5), per_minute(5.5), per_minute(4.4), True, {})
    failed = check(failed, result["window_start"] is None and result["potential_kwh"] == 0 and result["refill_kwh"] == 0, "no clipping should give no window and no refill, got {}".format(result))
    return failed


def test_export_rates():
    """Each step is priced at its own export rate, and the best rate after the window is reported."""
    failed = 0
    rates = {minute: (10.0 if minute < 10 else 30.0) for minute in range(0, 30)}
    result = clip_exposure(kw_steps([6.5, 6.5, 2.0, 2.0]), kw_steps([0.5] * 4), 4, 0, per_minute(5.5), per_minute(5.5), per_minute(4.4), True, rates)
    failed = check(failed, close(result["potential_cost"], 2 * 1.0 * STEP / 60 * 10.0), "potential should be priced at 10p, got {}".format(result["potential_cost"]))
    failed = check(failed, close(result["refill_cost"], 2 * 1.5 * STEP / 60 * 30.0), "refill should be priced at 30p, got {}".format(result["refill_cost"]))
    failed = check(failed, result["export_rate_max_after"] == 30.0, "best export rate after should be 30p, got {}".format(result["export_rate_max_after"]))
    return failed


def test_publish(my_predbat):
    """publish_clip_exposure publishes the PV50 potential as the state and every scenario's figures as attributes."""
    failed = 0
    my_predbat.minutes_now = 24 * 60 - 4 * STEP
    my_predbat.inverter_hybrid = True
    my_predbat.inverter_limit = per_minute(5.5)
    my_predbat.export_limit = per_minute(5.5)
    my_predbat.battery_rate_max_charge = per_minute(4.4)
    my_predbat.battery_rate_max_charge_dc = per_minute(4.4)
    my_predbat.battery_rate_max_scaling = 1.0
    my_predbat.charge_scaling10 = 0.5
    my_predbat.inverter_loss = 1.0
    my_predbat.pv_ac_limit = 0.0
    my_predbat.rate_export = {minute: 19.5 for minute in range(0, 48 * 60)}
    my_predbat.load_minutes_step = kw_steps([0.5] * 4)
    # PV10 is 9 kW over 5 minutes: 3.5 kW over the limit, which the PV10 case can only take at half the 4.4 kW charge rate
    my_predbat.pv_forecast_minute10_step = kw_steps([9.0, 1.0, 1.0, 1.0])
    my_predbat.pv_forecast_minute_step = kw_steps([6.5, 2.0, 2.0, 2.0])
    my_predbat.pv_forecast_minute90_step = kw_steps([7.5, 7.5, 2.0, 2.0])
    my_predbat.publish_clip_exposure()
    item = my_predbat.dashboard_values.get(my_predbat.prefix + ".clip_exposure")
    if not item:
        print("ERROR: predbat.clip_exposure was not published")
        return 1
    attributes = item["attributes"]
    failed = check(failed, close(item["state"], 0.08), "state should be the PV50 potential (1 kW for 5 minutes, 0.08 kWh), got {}".format(item["state"]))
    failed = check(
        failed,
        close(attributes["pv10_potential_kwh"], 0.18) and close(attributes["pv10_unavoidable_kwh"], 0.11),
        "PV10 should charge at charge_scaling10 (2.2 kW of 3.5), got {} and {}".format(attributes["pv10_potential_kwh"], attributes["pv10_unavoidable_kwh"]),
    )
    failed = check(failed, attributes["pv50_window"] == "23:40-23:45", "PV50 window should be 23:40-23:45, got {}".format(attributes["pv50_window"]))
    failed = check(failed, close(attributes["pv90_potential_kwh"], 0.33), "PV90 potential should be 2 kW for 10 minutes (0.33 kWh), got {}".format(attributes["pv90_potential_kwh"]))
    failed = check(failed, close(attributes["pv50_refill_kwh"], 0.38), "PV50 refill should be 1.5 kW for 15 minutes (0.38 kWh), got {}".format(attributes["pv50_refill_kwh"]))
    # The steps run only to midnight: a series that went on past it must not count
    my_predbat.pv_forecast_minute_step = kw_steps([2.0] * 4 + [9.0] * 4)
    my_predbat.load_minutes_step = kw_steps([0.5] * 8)
    my_predbat.publish_clip_exposure()
    item = my_predbat.dashboard_values[my_predbat.prefix + ".clip_exposure"]
    failed = check(failed, item["state"] == 0 and item["attributes"]["pv50_window"] is None, "steps after midnight should not count, got {} and {}".format(item["state"], item["attributes"]["pv50_window"]))
    return failed


def test_calculate_plan_publishes():
    """calculate_plan publishes predbat.clip_exposure when it publishes, and leaves it alone with publish=False.

    annual.py and compare.py plan with publish=False and must not write the sensor.
    """
    # Imported here: unit_test imports this module, so a top level import would be circular
    import contextlib
    import io

    from unit_test import create_predbat
    from tests.test_infra import reset_inverter
    from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat

    failed = 0
    minutes_now = 8 * 60
    # A 5 kW hybrid with solar peaking at 7 kW from 11:00 to 13:00
    pv_day = [7.0 if 11 * 60 <= minute < 13 * 60 else (2.0 if 8 * 60 <= minute < 16 * 60 else 0.0) for minute in range(1440)]
    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": 10.0, "initial_soc_percent": 50.0, "rate_max_charge_kw": 4.0, "rate_max_discharge_kw": 4.0},
            "inverter": {"hybrid": True, "inverter_limit_kw": 5.0, "export_limit_kw": 5.0},
            "clock": {"minutes_now": minutes_now},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
        },
        "data": {
            "rate_import_day": [30.0] * 1440,
            "rate_export_day": [15.0] * 1440,
            "load_day_kwh": [0.5 / 60.0] * 1440,
            "pv_day_kw": pv_day,
        },
    }
    plan_predbat = create_predbat()
    entity = plan_predbat.prefix + ".clip_exposure"
    with contextlib.redirect_stdout(io.StringIO()):
        reset_inverter(plan_predbat)
        plan_predbat.read_debug_yaml(RANDOM_TEMPLATE)
        plan_predbat.config_root = "./"
        plan_predbat.save_restore_dir = "./"
        plan_predbat.load_user_config()
        apply_scenario_to_predbat(plan_predbat, scenario)
        plan_predbat.args["threads"] = 0
        plan_predbat.debug_enable = False
        plan_predbat.dashboard_values.pop(entity, None)
        plan_predbat.plan_valid = False
        plan_predbat.calculate_plan(recompute=True, publish=False)
    failed = check(failed, entity not in plan_predbat.dashboard_values, "calculate_plan(publish=False) should not publish {}".format(entity))
    with contextlib.redirect_stdout(io.StringIO()):
        plan_predbat.plan_valid = False
        plan_predbat.calculate_plan(recompute=True)
    item = plan_predbat.dashboard_values.get(entity)
    failed = check(failed, item is not None, "calculate_plan should publish {}".format(entity))
    if item:
        failed = check(failed, item["attributes"]["pv50_window"] is not None and item["state"] > 0, "a 7 kW peak on a 5 kW hybrid should show clipping, got {} {}".format(item["state"], item["attributes"]["pv50_window"]))
    return failed


def run_clip_exposure_tests(my_predbat):
    """Run the clipping exposure tests. Returns True on failure."""
    print("**** Running clipping exposure tests ****")
    failed = 0
    failed += test_hybrid_inverter_limit()
    failed += test_charge_rate_cap()
    failed += test_hybrid_export_limit()
    failed += test_hybrid_inverter_loss()
    failed += test_two_stretches()
    failed += test_charge_rate()
    failed += test_ac_coupled()
    failed += test_no_clipping()
    failed += test_export_rates()
    failed += test_publish(my_predbat)
    failed += test_calculate_plan_publishes()
    return failed > 0
