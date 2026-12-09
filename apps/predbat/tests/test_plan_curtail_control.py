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
The curtail_export and curtail_solar sensors (issue #3986): what the plan wants done with export and solar now, for
site automations to follow. Export fills an AC-coupled battery before it blocks; solar keeps a hybrid's DC headroom
while the grid charges it at a negative buy price.
"""

from const import (
    CURTAIL_EXPORT_BLOCK,
    CURTAIL_EXPORT_FILLING,
    CURTAIL_EXPORT_OFF,
    CURTAIL_MODE_EXCESS,
    CURTAIL_MODE_EXCESS_NEGATIVE_BUY,
    CURTAIL_MODE_OFF,
    CURTAIL_MODE_SOLAR_OFF,
    CURTAIL_SOLAR_HEADROOM,
    CURTAIL_SOLAR_OFF,
    CURTAIL_SOLAR_OFF_FULL,
)
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates
from utils import curtail_control_slot

# The first two hours of the plan carry the negative price
NEGATIVE_MINUTES = 120


def _check_curtail_control_slot():
    """The per-slot rule, case by case."""
    failed = False
    # (mode, export rate, import rate, in charge window, charging, battery taking PV, hybrid, grid fills, DC headroom W, expected)
    cases = [
        (CURTAIL_MODE_OFF, -5, -5, True, True, True, True, False, 5.0, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, 5, 10, False, False, True, False, True, 0, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, -5, 10, False, False, True, False, True, 0, (CURTAIL_EXPORT_FILLING, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, -5, 10, False, False, False, False, True, 0, (CURTAIL_EXPORT_BLOCK, 0, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, -5, 10, False, False, True, True, True, 0, (CURTAIL_EXPORT_BLOCK, 0, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, 5, -5, True, True, True, True, False, 5.0, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_SOLAR_OFF, -5, 10, False, False, False, True, True, 0, (CURTAIL_EXPORT_BLOCK, 0, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_SOLAR_OFF, 5, -5, True, True, True, True, False, 5.0, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, True, True, True, True, False, 5200, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_HEADROOM, 5200)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, True, True, True, True, True, 5200, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, True, False, False, True, True, 5200, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, True, True, True, False, False, 5200, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, True, True, True, True, False, 0, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 5, -5, False, False, True, True, True, 5200, (CURTAIL_EXPORT_OFF, None, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, -5, -5, True, True, True, False, False, 0, (CURTAIL_EXPORT_FILLING, None, CURTAIL_SOLAR_OFF_FULL, 0)),
    ]
    for mode, rate_export, rate_import, in_window, charging, taking_pv, hybrid, grid_fills, headroom, expected in cases:
        got = curtail_control_slot(mode, rate_export, rate_import, in_window, charging, taking_pv, hybrid, grid_fills, headroom)
        if got != expected:
            print("ERROR: curtail_control_slot{} should be {} got {}".format((mode, rate_export, rate_import, in_window, charging, taking_pv, hybrid, grid_fills, headroom), expected, got))
            failed = True
    return failed


def _plan_sensors(my_predbat, curtail_mode, soc_kw, pv_kw, load_kw, hybrid, negative_export=False, negative_import=False, charge_window=False, ac_kw=1.0, dc_kw=2.0, export_rate=-5.0):
    """
    Plan 24 hours with a flat PV and load, negative prices in the first NEGATIVE_MINUTES, and optionally a charge window
    over them; return the published (curtail_export, curtail_solar) items, None for one not published.
    """
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    reset_inverter(my_predbat)
    my_predbat.inverter_limit = 10 / 60.0
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.end_record = 24 * 60
    my_predbat.soc_max = 10.0
    my_predbat.soc_kw = soc_kw
    my_predbat.curtail_mode = curtail_mode
    my_predbat.inverter_hybrid = hybrid
    my_predbat.battery_rate_max_charge = ac_kw / 60.0
    my_predbat.battery_rate_max_charge_dc = dc_kw / 60.0

    pv_step = {minute: pv_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    load_step = {minute: load_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    reset_rates(my_predbat, 10.0, 5.0)
    for minute in range(my_predbat.minutes_now, my_predbat.minutes_now + NEGATIVE_MINUTES):
        if negative_export:
            my_predbat.rate_export[minute] = export_rate
        if negative_import:
            my_predbat.rate_import[minute] = -5.0

    if charge_window:
        my_predbat.charge_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + NEGATIVE_MINUTES, "average": -5.0}]
        my_predbat.charge_limit_best = [my_predbat.soc_max]
    else:
        my_predbat.charge_window_best = []
        my_predbat.charge_limit_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []

    export_entity = "sensor." + my_predbat.prefix + "_curtail_export"
    solar_entity = "sensor." + my_predbat.prefix + "_curtail_solar"
    my_predbat.dashboard_values.pop(export_entity, None)
    my_predbat.dashboard_values.pop(solar_entity, None)
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.run_prediction(my_predbat.charge_limit_best, my_predbat.charge_window_best, [], [], False, end_record=my_predbat.end_record, save="best")
    return my_predbat.dashboard_values.get(export_entity), my_predbat.dashboard_values.get(solar_entity)


def _check(name, item, state, **attributes):
    """Check a published sensor's state and some of its attributes."""
    if item is None:
        print("ERROR: {}: sensor not published".format(name))
        return True
    failed = False
    if item["state"] != state:
        print("ERROR: {}: state {} expected {}".format(name, item["state"], state))
        failed = True
    for key, value in attributes.items():
        got = item["attributes"].get(key)
        if callable(value):
            if not value(got):
                print("ERROR: {}: attribute {} = {} fails its check".format(name, key, got))
                failed = True
        elif got != value:
            print("ERROR: {}: attribute {} = {} expected {}".format(name, key, got, value))
            failed = True
    if not failed:
        print("Test: {} - OK".format(name))
    return failed


def test_plan_curtail_control(my_predbat):
    """Check the curtail_export and curtail_solar sensors published from the plan."""
    print("**** Running plan curtailment control sensor tests ****")
    failed = _check_curtail_control_slot()

    # AC-coupled, empty battery, 3 kW of PV over a 0.5 kW load at a negative export price: the battery is still taking
    # PV, so export is left open (filling) rather than blocked; it blocks once the plan has the battery full
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 0.0, 3.0, 0.5, False, negative_export=True)
    failed |= _check("AC-coupled filling", export, CURTAIL_EXPORT_FILLING, export_limit_w=None, mode="curtail_excess", inverter_hybrid=False, rate_export=-5.0, battery_charge_w=lambda v: v is not None and v > 0)
    failed |= _check("AC-coupled filling, solar", solar, CURTAIL_SOLAR_OFF, pv_limit_w=None, planned=[])
    failed |= _check("AC-coupled filling, planned", export, CURTAIL_EXPORT_FILLING, planned=lambda v: bool(v) and v[0]["state"] == CURTAIL_EXPORT_FILLING, next_change=lambda v: v is not None)

    # The same with a full battery blocks export straight away
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, False, negative_export=True)
    failed |= _check("AC-coupled full", export, CURTAIL_EXPORT_BLOCK, export_limit_w=0, soc_full_at=lambda v: v is not None, planned=lambda v: len(v) == 1 and v[0]["state"] == CURTAIL_EXPORT_BLOCK)

    # A tiny negative export rate (Amber has sent -0.00106 c/kWh) still blocks, and the published rate is not rounded
    # to -0.0, so an automation reading rate_export sees the same sign as the state
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, False, negative_export=True, export_rate=-0.00106)
    failed |= _check("tiny negative rate", export, CURTAIL_EXPORT_BLOCK, rate_export=lambda v: v is not None and v < 0, soc_full_at=lambda v: v is not None)

    # A hybrid charges ahead of its export limit, so it blocks even while the battery fills
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 0.0, 3.0, 0.5, True, negative_export=True)
    failed |= _check("hybrid filling blocks", export, CURTAIL_EXPORT_BLOCK, export_limit_w=0)

    # Positive prices: both off
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 5.0, 3.0, 0.5, True)
    failed |= _check("positive prices, export", export, CURTAIL_EXPORT_OFF, export_limit_w=None, planned=[], soc_full_at=None)
    failed |= _check("positive prices, solar", solar, CURTAIL_SOLAR_OFF, pv_limit_w=None)

    # solar_production_off at a negative export price turns the solar off
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_SOLAR_OFF, 5.0, 3.0, 0.5, True, negative_export=True)
    failed |= _check("solar_production_off", solar, CURTAIL_SOLAR_OFF_FULL, pv_limit_w=0, next_change=lambda v: v is not None)

    # Negative buy, hybrid AC 1 kW / DC 2 kW charging from empty: the grid alone cannot fill 10 kWh in 2 hours, so the
    # solar is limited to the 1 kW of DC headroom
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 0.0, 3.0, 0.0, True, negative_import=True, charge_window=True)
    failed |= _check("negative buy, hybrid headroom", solar, CURTAIL_SOLAR_HEADROOM, pv_limit_w=1000, in_charge_window=True, rate_import=-5.0)

    # The same AC-coupled turns the solar off
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 0.0, 3.0, 0.0, False, negative_import=True, charge_window=True)
    failed |= _check("negative buy, AC-coupled", solar, CURTAIL_SOLAR_OFF_FULL, pv_limit_w=0)

    # Holding at a full battery turns the solar off on a hybrid too
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 10.0, 3.0, 0.0, True, negative_import=True, charge_window=True)
    failed |= _check("negative buy, hybrid holding", solar, CURTAIL_SOLAR_OFF_FULL, pv_limit_w=0)

    # Mode off publishes neither sensor
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_OFF, 0.0, 3.0, 0.5, False, negative_export=True)
    if export is not None or solar is not None:
        print("ERROR: mode off published the curtailment sensors")
        failed = True
    else:
        print("Test: mode off publishes nothing - OK")

    my_predbat.curtail_mode = CURTAIL_MODE_OFF
    if failed:
        print("ERROR: test_plan_curtail_control FAILED")
    else:
        print("test_plan_curtail_control PASSED")
    return failed
