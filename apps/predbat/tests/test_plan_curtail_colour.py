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
The plan's PV colour for curtail_on_negative_export_price (issue #3986): a slot is Lilac only where the plan expects
solar to be held back, never with the feature off, and not in a negative-price slot whose solar is all used.
"""

from const import (
    CURTAIL_MODE_EXCESS,
    CURTAIL_MODE_EXCESS_NEGATIVE_BUY,
    CURTAIL_MODE_OFF,
    CURTAIL_MODE_SOLAR_OFF,
    PV_COLOR_CURTAILED,
)
from prediction import Prediction
from tests.test_infra import reset_inverter, reset_rates
from utils import curtailed_pv_slot

# The first two hours of the plan carry the negative price
NEGATIVE_MINUTES = 120


def _check_curtailed_pv_slot():
    """The per-slot rule, case by case."""
    failed = False
    # (mode, pv kWh, export rate, import rate, in charge window, clipped kWh, expected)
    cases = [
        (CURTAIL_MODE_OFF, 1.0, -5, -5, True, 1.0, False),
        (CURTAIL_MODE_EXCESS, 0.0, -5, 10, False, 0.0, False),
        (CURTAIL_MODE_EXCESS, 1.0, -5, 10, False, 0.5, True),
        (CURTAIL_MODE_EXCESS, 1.0, -5, 10, False, 0.0, False),
        (CURTAIL_MODE_EXCESS, 1.0, 5, 10, False, 0.5, False),
        (CURTAIL_MODE_EXCESS, 1.0, 5, -5, True, 0.0, False),
        (CURTAIL_MODE_SOLAR_OFF, 1.0, -5, 10, False, 0.0, True),
        (CURTAIL_MODE_SOLAR_OFF, 1.0, 5, -5, True, 0.0, False),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 1.0, 5, -5, True, 0.0, True),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 1.0, 5, -5, False, 0.0, False),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 1.0, -5, 10, False, 0.5, True),
        (CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 1.0, -5, 10, False, 0.0, False),
    ]
    for mode, pv_kwh, rate_export, rate_import, in_charge_window, clipped_kwh, expected in cases:
        got = curtailed_pv_slot(mode, pv_kwh, rate_export, rate_import, in_charge_window, clipped_kwh)
        if got != expected:
            print("ERROR: curtailed_pv_slot{} should be {} got {}".format((mode, pv_kwh, rate_export, rate_import, in_charge_window, clipped_kwh), expected, got))
            failed = True
    return failed


def _plan_pv_colours(my_predbat, curtail_mode, soc_kw, pv_kw, load_kw, negative_export=False, negative_import=False, charge_window=False, negative_from=0, negative_to=NEGATIVE_MINUTES):
    """
    Plan 24 hours (save="best" also publishes the +8h and +12h SoC) with a flat PV and load, negative prices in the first NEGATIVE_MINUTES, and optionally a charge window
    over them; return {relative slot minute: pv_color}. negative_from/negative_to move the negative prices (relative minutes).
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

    pv_step = {minute: pv_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    load_step = {minute: load_kw / (60 / 5) for minute in range(0, my_predbat.forecast_minutes, 5)}
    reset_rates(my_predbat, 10.0, 5.0)
    for minute in range(my_predbat.minutes_now + negative_from, my_predbat.minutes_now + negative_to):
        if negative_export:
            my_predbat.rate_export[minute] = -5.0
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

    # The prediction takes the curtail mode from the base when it is built
    my_predbat.prediction = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    my_predbat.run_prediction(my_predbat.charge_limit_best, my_predbat.charge_window_best, [], [], False, end_record=my_predbat.end_record, save="best")
    _, raw_plan = my_predbat.publish_html_plan(pv_step, pv_step, load_step, load_step, my_predbat.end_record, publish=False)
    rows = raw_plan.get("rows", []) if raw_plan else []
    return {row["slot_minute"] - my_predbat.minutes_now: row["pv_color"] for row in rows}


def _check_plan(name, colours, expect_negative, expect_rest):
    """Check every slot in the negative-price window has (or lacks) the curtailed colour, and every later slot is the other way."""
    failed = False
    negative = [minute for minute in colours if 0 <= minute < NEGATIVE_MINUTES]
    rest = [minute for minute in colours if minute >= NEGATIVE_MINUTES]
    if not negative or not rest:
        print("ERROR: {}: the plan rendered {} negative-price and {} later slots, need some of each".format(name, len(negative), len(rest)))
        return True
    for minute in negative + rest:
        expect = expect_negative if minute < NEGATIVE_MINUTES else expect_rest
        if (colours[minute] == PV_COLOR_CURTAILED) != expect:
            print("ERROR: {}: slot +{} min has pv_color {}, expected {}curtailed".format(name, minute, colours[minute], "" if expect else "not "))
            failed = True
    if not failed:
        print("Test: {} - OK".format(name))
    return failed


def _check_plan_overlap(name, colours, negative_from, negative_to):
    """Check a row is coloured exactly when any of its minutes is in the negative-price span, so the tint agrees with the row's per-step curtailment calls."""
    failed = False
    minutes = sorted(colours)
    for index, minute in enumerate(minutes[:-1]):
        end = minutes[index + 1]
        expect = minute < negative_to and end > negative_from
        if (colours[minute] == PV_COLOR_CURTAILED) != expect:
            print("ERROR: {}: row +{} to +{} min has pv_color {}, expected {}curtailed".format(name, minute, end, colours[minute], "" if expect else "not "))
            failed = True
    if not failed:
        print("Test: {} - OK".format(name))
    return failed


def test_plan_curtail_colour(my_predbat):
    """Check the plan's PV colour marks only slots where solar is held back under curtail_on_negative_export_price."""
    print("**** Running plan curtailed PV colour tests ****")
    failed = _check_curtailed_pv_slot()

    # Full battery, 3 kW of PV over a 0.5 kW load: at a negative export price the surplus is held back
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, negative_export=True)
    failed |= _check_plan("curtail_excess, full battery, negative export", colours, True, False)

    # The same plan with the feature off is never coloured
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_OFF, 10.0, 3.0, 0.5, negative_export=True)
    failed |= _check_plan("off, full battery, negative export", colours, False, False)

    # A load bigger than the PV takes all of it, so nothing is held back even at a negative export price
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS, 0.0, 2.0, 3.0, negative_export=True)
    failed |= _check_plan("curtail_excess, load takes all PV", colours, False, False)

    # solar_production_off turns the PV off for every negative-export slot
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_SOLAR_OFF, 0.0, 2.0, 3.0, negative_export=True)
    failed |= _check_plan("solar_production_off, negative export", colours, True, False)

    # Negative import in a charge window: PV off in curtail_excess_and_negative_buy, untouched in curtail_excess
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 0.0, 2.0, 0.5, negative_import=True, charge_window=True)
    failed |= _check_plan("curtail_excess_and_negative_buy, negative import in a charge window", colours, True, False)
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS, 0.0, 2.0, 0.5, negative_import=True, charge_window=True)
    failed |= _check_plan("curtail_excess, negative import in a charge window", colours, False, False)

    # Negative import without a charge window leaves the PV on
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS_NEGATIVE_BUY, 0.0, 2.0, 0.5, negative_import=True)
    failed |= _check_plan("curtail_excess_and_negative_buy, negative import, no charge window", colours, False, False)

    # Negative export from part-way through one row to part-way through a later one: every row with a negative step is
    # coloured, as its curtail_export call is, including the row that opens positive and the row that ends positive
    colours = _plan_pv_colours(my_predbat, CURTAIL_MODE_EXCESS, 10.0, 3.0, 0.5, negative_export=True, negative_from=15, negative_to=NEGATIVE_MINUTES + 15)
    failed |= _check_plan_overlap("curtail_excess, negative export from part-way through a row", colours, 15, NEGATIVE_MINUTES + 15)

    my_predbat.curtail_mode = CURTAIL_MODE_OFF
    if failed:
        print("ERROR: test_plan_curtail_colour FAILED")
    else:
        print("test_plan_curtail_colour PASSED")
    return failed
