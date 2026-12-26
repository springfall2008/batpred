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
from saving_baseline import SavingBaseline
from tests.test_infra import reset_inverter, reset_rates
from utils import curtail_control_slot, pack_export_limit
from const import EXPORT_MODE_FREEZE
from datetime import datetime
import pytz

# The first two hours of the plan carry the negative price
NEGATIVE_MINUTES = 120


def _check_curtail_control_slot():
    """The per-slot rule, case by case."""
    failed = False
    # (mode, export rate, import rate, in charge window, charging, SoC rising, hybrid, grid fills, DC headroom W, expected)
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
        # A charge window that is charging fills an AC-coupled battery from the grid, so export blocks
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, -5, -5, True, True, True, False, False, 0, (CURTAIL_EXPORT_BLOCK, 0, CURTAIL_SOLAR_OFF_FULL, 0)),
        (CURTAIL_MODE_EXCESS, -5, 10, True, True, True, False, True, 0, (CURTAIL_EXPORT_BLOCK, 0, CURTAIL_SOLAR_OFF, None)),
        (CURTAIL_MODE_EXCESS, -5, 10, True, False, True, False, True, 0, (CURTAIL_EXPORT_FILLING, None, CURTAIL_SOLAR_OFF, None)),
    ]
    for mode, rate_export, rate_import, in_window, charging, soc_rising, hybrid, grid_fills, headroom, expected in cases:
        got = curtail_control_slot(mode, rate_export, rate_import, in_window, charging, soc_rising, hybrid, grid_fills, headroom)
        if got != expected:
            print("ERROR: curtail_control_slot{} should be {} got {}".format((mode, rate_export, rate_import, in_window, charging, soc_rising, hybrid, grid_fills, headroom), expected, got))
            failed = True
    return failed


def _plan_sensors(my_predbat, curtail_mode, soc_kw, pv_kw, load_kw, hybrid, negative_export=False, negative_import=False, charge_window=False, ac_kw=1.0, dc_kw=2.0, export_rate=-5.0, clock=None, negative_from=0, window_from=0):
    """
    Plan 24 hours with a flat PV and load, negative prices in the first NEGATIVE_MINUTES, and optionally a charge window
    over them; return the published (curtail_export, curtail_solar) items, None for one not published. clock, a
    localised now, sets the clock as update_time() would, after reset_inverter() puts the fixture's back.
    negative_from starts the negative prices that many minutes from now, for a price that changes part-way through a row,
    and window_from does the same for the charge window.
    """
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    reset_inverter(my_predbat)
    if clock is not None:
        my_predbat.local_tz = clock.tzinfo
        my_predbat.now_utc = clock
        my_predbat.midnight_utc = clock.replace(hour=0, minute=0, second=0, microsecond=0)
        my_predbat.minutes_now = int((clock - my_predbat.midnight_utc).total_seconds() / 60)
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
    for minute in range(my_predbat.minutes_now + negative_from, my_predbat.minutes_now + NEGATIVE_MINUTES):
        if negative_export:
            my_predbat.rate_export[minute] = export_rate
        if negative_import:
            my_predbat.rate_import[minute] = -5.0

    if charge_window:
        my_predbat.charge_window_best = [{"start": my_predbat.minutes_now + window_from, "end": my_predbat.minutes_now + NEGATIVE_MINUTES, "average": -5.0}]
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


def _plan_rows(my_predbat, pv_kw, load_kw, curtail_control=True):
    """The live plan's JSON rows for the plan _plan_sensors() just made, as the web UI receives them."""
    pv_step = {minute: pv_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    load_step = {minute: load_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    _, raw_plan = my_predbat.publish_html_plan(pv_step, pv_step, load_step, load_step, my_predbat.end_record, publish=False, curtail_control=curtail_control)
    return raw_plan["rows"]


def _check_rows(name, rows, key, first, later):
    """The first row carries the call `first`; rows after the negative price carry `later`."""
    after = [row.get(key) for row in rows if row["slot_minute"] >= rows[0]["slot_minute"] + NEGATIVE_MINUTES + 60]
    if not rows or rows[0].get(key) != first or not after or any(value != later for value in after):
        print("ERROR: {}: {} first {} expected {}, later {} expected all {}".format(name, key, rows[0].get(key) if rows else None, first, sorted(set(map(str, after))), later))
        return True
    print("Test: {} - OK".format(name))
    return False


def _publish_on_display_rates(my_predbat, pv_kw, load_kw, import_rate, export_rate):
    """
    Publish the plan _plan_sensors() just made again as calculate_plan() does with a joined saving session (#2090):
    saving_display_begin() swaps in display rates, here import_rate and export_rate over the first NEGATIVE_MINUTES.
    Returns the curtail sensors, the first plan row, the textual plan, the plan's export by minute, and the export of a
    Prediction built during the swap, as calculate_marginal_costs() builds them.
    """
    names = ("saving_baseline", "octopus_saving_slots", "saving_plan_force_replan", "saving_display_saved", "rate_import_display", "rate_export_display", "prediction_kernel_enable")
    saved = {name: getattr(my_predbat, name) for name in names}
    real_get_arg = my_predbat.get_arg
    minutes = range(my_predbat.minutes_now, my_predbat.minutes_now + NEGATIVE_MINUTES)
    rate_import = {**my_predbat.rate_import, **{minute: import_rate for minute in minutes}}
    rate_export = {**my_predbat.rate_export, **{minute: export_rate for minute in minutes}}
    planner = (my_predbat.rate_import, my_predbat.rate_export)
    pv_step = {minute: pv_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    load_step = {minute: load_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    plan = (my_predbat.charge_limit_best, my_predbat.charge_window_best, [], [], False)
    try:
        my_predbat.get_arg = lambda name, *args, **kwargs: True if name == "octopus_event_baseline" else real_get_arg(name, *args, **kwargs)
        my_predbat.saving_display_rates = lambda import_kwh_time, export_kwh_time: (rate_import, rate_export)
        my_predbat.saving_baseline = SavingBaseline()
        my_predbat.octopus_saving_slots = [{"rate": 16.0}]
        my_predbat.saving_plan_force_replan = False
        my_predbat.prediction_kernel_enable = True
        my_predbat.saving_display_begin()
        if my_predbat.rate_export is not rate_export or my_predbat.prediction.rate_export is not rate_export:
            raise AssertionError("the display rates should be swapped in")
        my_predbat.run_prediction(*plan, end_record=my_predbat.end_record, save="best")
        row = _plan_rows(my_predbat, pv_kw, load_kw)[0]
        text = _plan_text(my_predbat)
        built_during = Prediction(my_predbat, pv_step, pv_step, load_step, load_step).run_prediction(*plan, end_record=my_predbat.end_record)[3]
    finally:
        my_predbat.saving_display_end()
        for name in ("get_arg", "saving_display_rates"):
            my_predbat.__dict__.pop(name, None)
        for name, value in saved.items():
            setattr(my_predbat, name, value)
    if (my_predbat.rate_import, my_predbat.rate_export) != planner:
        raise AssertionError("the planner's rates should be put back")
    sensors = [my_predbat.dashboard_values.get("sensor." + my_predbat.prefix + entity) for entity in ("_curtail_export", "_curtail_solar")]
    return sensors[0], sensors[1], row, text, dict(my_predbat.predict_export_best), built_during


def _check_display_rates(my_predbat):
    """
    Curtailment follows the rates the plan was made with, not the saving session display rates swapped in while it is
    published (#2090), whose sign comes from spreading the session's reward over the net import: the sensors, plan row,
    textual plan and energy flows are the same as without the swap, whichever way the display rates go.
    """
    failed = False
    for name, mode, soc_kw, hybrid, prices, display, expected_export, expected_solar in (
        ("positive price, export", CURTAIL_MODE_EXCESS, 10.0, False, {}, (10.0, -1.0), CURTAIL_EXPORT_OFF, CURTAIL_SOLAR_OFF),
        ("positive price, solar_production_off", CURTAIL_MODE_SOLAR_OFF, 10.0, True, {}, (10.0, -1.0), CURTAIL_EXPORT_OFF, CURTAIL_SOLAR_OFF),
        ("positive price, negative buy", CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 10.0, True, {"charge_window": True}, (-3.0, -1.0), CURTAIL_EXPORT_OFF, CURTAIL_SOLAR_OFF),
        ("negative price, export", CURTAIL_MODE_EXCESS, 10.0, False, {"negative_export": True}, (10.0, 3.0), CURTAIL_EXPORT_BLOCK, CURTAIL_SOLAR_OFF),
        ("negative price, negative buy", CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 10.0, True, {"negative_import": True, "charge_window": True}, (3.0, 5.0), CURTAIL_EXPORT_OFF, CURTAIL_SOLAR_OFF_FULL),
    ):
        _plan_sensors(my_predbat, mode, soc_kw, 3.0, 0.5, hybrid, **prices)
        planned_export = dict(my_predbat.predict_export_best)
        planned_row = _plan_rows(my_predbat, 3.0, 0.5)[0]
        final_export = my_predbat.prediction.run_prediction(my_predbat.charge_limit_best, my_predbat.charge_window_best, [], [], False, end_record=my_predbat.end_record)[3]
        planner_rates = (my_predbat.rate_import[my_predbat.minutes_now], my_predbat.rate_export[my_predbat.minutes_now])
        export, solar, row, text, published_export, built_during = _publish_on_display_rates(my_predbat, 3.0, 0.5, *display)
        name = "saving session display rates, " + name
        failed |= _check(name + ", curtail_export", export, expected_export, rate_import=planner_rates[0], rate_export=planner_rates[1])
        failed |= _check(name + ", curtail_solar", solar, expected_solar)
        for key in ("curtail_export", "curtail_solar", "pv_color"):
            if row.get(key) != planned_row.get(key):
                print("ERROR: {}: row {} {} expected {}".format(name, key, row.get(key), planned_row.get(key)))
                failed = True
        curtailed = (expected_export, expected_solar) != (CURTAIL_EXPORT_OFF, CURTAIL_SOLAR_OFF)
        if ("because the" in text) != curtailed:
            print("ERROR: {}: textual plan {!r}".format(name, text))
            failed = True
        if published_export != planned_export:
            print("ERROR: {}: the published run exports {} kWh, the plan {}".format(name, max(published_export.values()), max(planned_export.values())))
            failed = True
        if abs(built_during - final_export) > 0.01:
            print("ERROR: {}: a Prediction built during the swap exports {} kWh, the plan {}".format(name, built_during, final_export))
            failed = True
    return failed


def _plan_text(my_predbat):
    """The textual plan for the plan _plan_sensors() just made."""
    flat = {minute: 0.1 for minute in range(0, my_predbat.forecast_minutes, 5)}
    return my_predbat.short_textual_plan(0.0, 0, flat, flat, flat, flat, my_predbat.end_record, publish=False)


def _check_text(name, text, expected, absent=None):
    """The textual plan includes `expected` and, when given, not `absent`."""
    if expected not in text or (absent is not None and absent in text):
        print("ERROR: {}: textual plan should have {!r}{} - got {!r}".format(name, expected, "" if absent is None else " and not {!r}".format(absent), text))
        return True
    print("Test: {} - OK".format(name))
    return False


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

    # The lilac PV colour uses the same unrounded rate, so that row's PV is tinted too (dp2 would make it -0.0)
    rows = _plan_rows(my_predbat, 3.0, 0.5)
    if rows[0].get("curtail_export") != CURTAIL_EXPORT_BLOCK or rows[0].get("pv_color") != "#C8A2C8":
        print("ERROR: tiny negative rate row: curtail_export {} pv_color {}".format(rows[0].get("curtail_export"), rows[0].get("pv_color")))
        failed = True
    else:
        print("Test: tiny negative rate, PV tinted - OK")

    # AC-coupled, empty battery, a charge window charging it over the negative export price: the SoC rises from the
    # grid, not PV, so export blocks rather than filling (the plan has export at 0 there)
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 0.0, 3.0, 0.5, False, negative_export=True, charge_window=True)
    # The battery is still filling throughout, so soc_full_at isn't the window's start
    failed |= _check("AC-coupled grid charge blocks", export, CURTAIL_EXPORT_BLOCK, export_limit_w=0, in_charge_window=True, soc_full_at=None)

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

    # The solar is off and the house runs on the battery, so the SoC falls from 50%: that is not full, nor is it at the
    # reserve, where the SoC is flat. From a full battery it is full now, although it falls from there
    for name, soc_kw, full in (("falling SoC", 5.0, False), ("empty battery", 0.0, False), ("full battery, then falling", 10.0, True)):
        export, _ = _plan_sensors(my_predbat, CURTAIL_MODE_SOLAR_OFF, soc_kw, 3.0, 0.5, True, negative_export=True)
        failed |= _check("solar_production_off, {}".format(name), export, CURTAIL_EXPORT_BLOCK, soc_full_at=lambda v: (v is not None) == full)

    # Filling from PV, 1 kWh short: full part-way through the negative price, when the planned state goes to block
    export, _ = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 9.0, 3.0, 0.5, False, negative_export=True)
    failed |= _check("AC-coupled fills", export, CURTAIL_EXPORT_FILLING, planned=lambda v: len(v) == 2 and v[1]["state"] == CURTAIL_EXPORT_BLOCK and v[1]["start"] == export["attributes"]["soc_full_at"])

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

    # The plan's JSON rows carry the same calls for the web UI's Action column
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, False, negative_export=True)
    rows = _plan_rows(my_predbat, 3.0, 0.5)
    failed |= _check_rows("plan rows, export blocked", rows, "curtail_export", CURTAIL_EXPORT_BLOCK, CURTAIL_EXPORT_OFF)
    failed |= _check_rows("plan rows, solar on", rows, "curtail_solar", CURTAIL_SOLAR_OFF, CURTAIL_SOLAR_OFF)
    # The curtail reason comes first, so the explanation doesn't say the surplus goes to the grid
    if rows[0]["reasons"][0] != {"code": "curtail_export_block", "params": {"curtail_rate": "-5.00"}} or any(reason["code"].startswith("curtail_") for row in rows[-3:] for reason in row["reasons"]):
        print("ERROR: plan rows curtail reason {} / last rows {}".format(rows[0]["reasons"][:1], [row["reasons"] for row in rows[-3:]]))
        failed = True
    else:
        print("Test: plan rows, curtail reason first - OK")
    if any("curtail_export" in row for row in _plan_rows(my_predbat, 3.0, 0.5, curtail_control=False)):
        print("ERROR: plan rows carry curtail calls when not asked for (History, compare)")
        failed = True
    failed |= _check_text("text, export curtailed now", _plan_text(my_predbat), "- Export is curtailed for the next 2 hours because the export rate is negative (-5.0")

    # A freeze export while export is curtailed doesn't say the surplus goes to the grid
    my_predbat.export_window_best = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + NEGATIVE_MINUTES, "average": -5.0}]
    my_predbat.export_limits_best = [pack_export_limit(EXPORT_MODE_FREEZE)]
    codes = [reason["code"] for reason in _plan_rows(my_predbat, 3.0, 0.5)[0]["reasons"]]
    if codes[:2] != ["curtail_export_block", "freeze_export_curtailed"]:
        print("ERROR: freeze export while curtailed, reasons {}".format(codes))
        failed = True
    else:
        print("Test: freeze export while curtailed, reasons - OK")
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []

    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_SOLAR_OFF, 5.0, 3.0, 0.5, True, negative_export=True)
    failed |= _check_text("text, solar off now", _plan_text(my_predbat), "- Solar is turned off for the next 2 hours because the export rate is negative (-5.0")
    rows = _plan_rows(my_predbat, 3.0, 0.5)
    failed |= _check_rows("plan rows, solar off", rows, "curtail_solar", CURTAIL_SOLAR_OFF_FULL, CURTAIL_SOLAR_OFF)
    if rows[0]["reasons"][0]["code"] != "curtail_solar_off_full":
        print("ERROR: solar off reason {}".format(rows[0]["reasons"][:1]))
        failed = True

    # A price that turns negative part-way through the first row: the row carries the call, and its reason quotes the
    # negative rate behind it, not the positive one the row opens at
    for mode, hybrid, prices, code, params in (
        (CURTAIL_MODE_EXCESS, False, {"negative_export": True}, "curtail_export_block", {"curtail_rate": "-5.00"}),
        (CURTAIL_MODE_SOLAR_OFF, True, {"negative_export": True}, "curtail_solar_off_full", {"curtail_rate": "-5.00"}),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, True, {"negative_import": True, "charge_window": True}, "curtail_solar_headroom", {"curtail_rate": "-5.00", "pv_limit_kw": "1.0"}),
    ):
        _plan_sensors(my_predbat, mode, 0.0 if prices.get("charge_window") else 10.0, 3.0, 0.5, hybrid, negative_from=10, **prices)
        row = _plan_rows(my_predbat, 3.0, 0.5)[0]
        opens_at = row["import_rate"] if prices.get("negative_import") else row["export_rate"]
        if opens_at < 0 or row["reasons"][0] != {"code": code, "params": params}:
            print("ERROR: price negative part-way through a row: opens at {}, reason {} expected {} {}".format(opens_at, row["reasons"][:1], code, params))
            failed = True
        else:
            print("Test: price negative part-way through a row, {} - OK".format(code))

    # With both rates negative the row's reason quotes the one that turns the solar off in the mode, even when the other is
    # lower: the import rate (-5) in curtail_excess_and_negative_buy, and the export rate in solar_production_off
    for mode, export_rate, expected in ((CURTAIL_MODE_EXCESS_NEGATIVE_BUY, -6.0, "-5.00"), (CURTAIL_MODE_SOLAR_OFF, -2.0, "-2.00")):
        _plan_sensors(my_predbat, mode, 10.0, 3.0, 0.5, True, negative_import=True, negative_export=True, charge_window=True, export_rate=export_rate)
        reason = _plan_rows(my_predbat, 3.0, 0.5)[0]["reasons"][0]
        if reason != {"code": "curtail_solar_off_full", "params": {"curtail_rate": expected}}:
            print("ERROR: both rates negative, mode {}: reason {} expected curtail_solar_off_full at {}".format(mode, reason, expected))
            failed = True
        else:
            print("Test: both rates negative, mode {}, reason quotes {} - OK".format(mode, expected))

    # The next curtailment names what starts it. In curtail_excess_and_negative_buy that is the charge window when the import
    # rate is negative already, and the import rate when that is what changes, even with the export rate negative as well
    window = "when a charge window starts at a negative import rate (-5.0"
    turns = "when the import rate turns negative (-5.0"
    for name, soc_kw, load_kw, negative_from, negative_export, expected, absent in (
        ("window starts, solar off", 10.0, 0.5, 0, False, "- Solar will be turned off in 1 hour " + window, "turns negative"),
        ("window starts, headroom", 0.0, 0.5, 0, False, "- Solar will be limited in 1 hour " + window, "turns negative"),
        ("import rate turns", 10.0, 0.5, 60, False, "- Solar will be turned off in 1 hour " + turns, "charge window starts"),
        ("both rates turn", 10.0, 0.5, 60, True, "- Solar will be turned off in 1 hour " + turns, "export rate turns"),
    ):
        _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, soc_kw, 0.5, load_kw, True, negative_import=True, negative_export=negative_export, charge_window=True, negative_from=negative_from, window_from=60)
        failed |= _check_text("text, " + name, _plan_text(my_predbat), expected, absent)
    # Now, with both rates negative, it is the import rate that has the solar off in this mode
    _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 10.0, 0.5, 0.5, True, negative_import=True, negative_export=True, charge_window=True)
    failed |= _check_text("text, solar off now by the import rate", _plan_text(my_predbat), "- Solar is turned off for the next 2 hours because the import rate is negative (-5.0")
    # solar_production_off acts on the export rate
    _plan_sensors(my_predbat, CURTAIL_MODE_SOLAR_OFF, 10.0, 0.5, 0.5, True, negative_export=True, negative_import=True, negative_from=60)
    failed |= _check_text("text, export rate turns", _plan_text(my_predbat), "- Solar will be turned off in 1 hour when the export rate turns negative (-5.0")

    # Positive prices: nothing in the text
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 5.0, 3.0, 0.5, True)
    text = _plan_text(my_predbat)
    if "curtail" in text.lower() or "Solar is" in text or "Solar will" in text:
        print("ERROR: positive prices put curtailment in the text: {!r}".format(text))
        failed = True

    failed |= _check_display_rates(my_predbat)

    # On a clock-change day the sensor times follow the wall clock of each slot, as the plan rows do (GH#1566): at 00:30 BST
    # on 25 Oct 2026 a 2-hour negative-export span ends at 01:30 GMT, after the clocks go back, not 02:30 at BST's offset
    london = pytz.timezone("Europe/London")
    saved_clock = {field: getattr(my_predbat, field) for field in ("local_tz", "now_utc", "midnight_utc", "minutes_now")}
    try:
        now = london.normalize(london.localize(datetime(2026, 10, 25, 0, 30)))
        export, _ = _plan_sensors(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, False, negative_export=True, clock=now)
        failed |= _check("clock change day, planned end", export, CURTAIL_EXPORT_BLOCK, planned=lambda v: len(v) == 1 and v[0]["end"] == "2026-10-25T01:30:00+0000", next_change="2026-10-25T01:30:00+0000")
    finally:
        for field, value in saved_clock.items():
            setattr(my_predbat, field, value)

    # Switching the mode off sets sensors left from when it was on to off, once
    _plan_sensors(my_predbat, CURTAIL_MODE_SOLAR_OFF, 5.0, 3.0, 0.5, True, negative_export=True)
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_OFF, 0.0, 3.0, 0.5, False, negative_export=True)
    failed |= _check("mode off clears export", export, CURTAIL_EXPORT_OFF, mode="off", planned=[])
    failed |= _check("mode off clears solar", solar, CURTAIL_SOLAR_OFF, mode="off", planned=[])

    # Once off, mode off publishes neither sensor
    export, solar = _plan_sensors(my_predbat, CURTAIL_MODE_OFF, 0.0, 3.0, 0.5, False, negative_export=True)
    if "curtail" in _plan_text(my_predbat).lower():
        print("ERROR: mode off put curtailment in the text")
        failed = True
    if any("curtail_export" in row or "curtail_solar" in row for row in _plan_rows(my_predbat, 3.0, 0.5)):
        print("ERROR: mode off put curtail calls in the plan rows")
        failed = True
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
