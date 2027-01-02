# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for calculate_charge_late, which charges as late as it can within a period of one import price (#3566).

The scenario is the reporter's: an Octopus Cosy afternoon with a three hour cheap period, a battery that needs about an
hour of it, and solar that may turn out better than forecast. The plans are made by the real optimiser and simulated by
the real prediction, so a move is judged as it would be live.
"""

import contextlib
import io
from datetime import timedelta

from prediction import Prediction
from utils import clone_windows

CHEAP_START = 13 * 60
CHEAP_END = 16 * 60
CHEAP_RATE = 14.0
DAY_RATE = 28.0
EXPORT_RATE = 5.0
SOC_MAX = 10.0


def make_predbat(minutes_now=CHEAP_START, soc_percent=50.0, charge_kw=5.0, charge_late=True):
    """Return a fresh PredBat set up for the Cosy afternoon with almost no solar forecast, not yet planned."""
    # Imported here: unit_test imports this module, so a top level import would be circular
    from unit_test import create_predbat
    from tests.test_infra import reset_inverter
    from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat

    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": SOC_MAX, "initial_soc_percent": soc_percent, "rate_max_charge_kw": charge_kw, "rate_max_discharge_kw": 5.0},
            "inverter": {"hybrid": True, "inverter_limit_kw": 8.0, "export_limit_kw": 8.0},
            "clock": {"minutes_now": minutes_now},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
        },
        "data": {
            "rate_import_day": [CHEAP_RATE if CHEAP_START <= minute < CHEAP_END else DAY_RATE for minute in range(1440)],
            "rate_export_day": [EXPORT_RATE] * 1440,
            "load_day_kwh": [0.8 / 60.0] * 1440,
            "pv_day_kw": [0.0] * 1440,
        },
    }
    predbat = create_predbat()
    with contextlib.redirect_stdout(io.StringIO()):
        reset_inverter(predbat)
        predbat.read_debug_yaml(RANDOM_TEMPLATE)
        predbat.config_root = "./"
        predbat.save_restore_dir = "./"
        predbat.load_user_config()
        apply_scenario_to_predbat(predbat, scenario)
        predbat.args["threads"] = 0
        predbat.debug_enable = False
        predbat.set_charge_freeze = True
        predbat.set_charge_low_power = False
        predbat.calculate_charge_late = charge_late
        predbat.isCharging = False
        predbat.plan_valid = False
    return predbat


def make_plan(predbat):
    """Recompute the plan quietly."""
    with contextlib.redirect_stdout(io.StringIO()):
        predbat.calculate_plan(recompute=True, publish=False)


def set_plan(predbat, windows):
    """Put a hand-written charge plan of (start, end, limit) windows in force, with no exports."""
    predbat.charge_window_best = [{"start": start, "end": end, "average": predbat.rate_import[start], "target": limit} for start, end, limit in windows]
    predbat.charge_limit_best = [limit for _, _, limit in windows]
    predbat.export_window_best = []
    predbat.export_limits_best = []


def get_plan(predbat):
    """Return the charge plan in force as (start, end, limit) windows."""
    return [(window["start"], window["end"], limit) for window, limit in zip(predbat.charge_window_best, predbat.charge_limit_best)]


def first_charge_start(predbat):
    """Return the minute the plan first charges the battery, rather than holding it, in the cheap period."""
    return min(start for start, _, limit in get_plan(predbat) if start < CHEAP_END and limit > 0 and not predbat.is_freeze_charge(limit))


def outcome(predbat):
    """Simulate the plan in force on the forecast, returning (cost net of battery, SoC at the end of the cheap period)."""
    cost, _, _, _, _, soc, _, _, _, _, _ = predbat.run_prediction(predbat.charge_limit_best, predbat.charge_window_best, predbat.export_window_best, predbat.export_limits_best, False, end_record=predbat.end_record)
    return cost - soc * CHEAP_RATE, predbat.predict_soc[CHEAP_END - predbat.minutes_now]


def live_afternoon(charge_late, pv_kw):
    """
    Live through the cheap period with solar of pv_kw that is never forecast, replanning every half hour.

    Returns (import kWh, export kWh, SoC at the end), which is where the two orders of charging differ.
    """
    predbat = make_predbat(charge_late=charge_late)
    total_import = total_export = 0
    while predbat.minutes_now < CHEAP_END:
        make_plan(predbat)
        limit = next((limit for start, end, limit in get_plan(predbat) if start <= predbat.minutes_now < end), 0)
        pv_step = {minute: pv_kw / 12.0 for minute in range(0, predbat.forecast_minutes, 5)}
        predbat.prediction = Prediction(predbat, pv_step, pv_step, predbat.load_minutes_step, predbat.load_minutes_step)
        _, import_battery, import_house, export_kwh, _, soc, _, _, _, _, _ = predbat.run_prediction(predbat.charge_limit_best, predbat.charge_window_best, predbat.export_window_best, predbat.export_limits_best, False, end_record=30)
        total_import += import_battery + import_house
        total_export += export_kwh
        predbat.isCharging = limit > 0
        predbat.isCharging_Target = limit
        predbat.soc_kw = soc
        predbat.minutes_now += 30
        predbat.now_utc += timedelta(minutes=30)
    return total_import, total_export, predbat.soc_kw


def check(failed, ok, message):
    """Print message as an error when ok is False, returning the updated failure count."""
    if not ok:
        print("ERROR: {}".format(message))
        return failed + 1
    return failed


def test_plan_charges_late():
    """calculate_plan() charges at the end of the cheap period with the switch on, for the same forecast outcome and a better one if the sun comes out."""
    failed = 0
    early = make_predbat(charge_late=False)
    make_plan(early)
    late = make_predbat(charge_late=True)
    make_plan(late)

    early_start, late_start = first_charge_start(early), first_charge_start(late)
    print("Charge starts at minute {} with the switch off and {} with it on".format(early_start, late_start))
    failed = check(failed, early_start == CHEAP_START, "with the switch off the charge should start with the cheap period, got {}".format(early_start))
    failed = check(failed, late_start >= CHEAP_START + 60, "with the switch on the charge should wait at least an hour, got {}".format(late_start))

    early_cost, early_soc = outcome(early)
    late_cost, late_soc = outcome(late)
    failed = check(failed, abs(early_soc - late_soc) <= 0.05, "both plans should end the cheap period at the same level, got {} and {}".format(early_soc, late_soc))
    failed = check(failed, late_cost <= early_cost + 0.25, "charging late should cost no more on the forecast, got {} against {}".format(late_cost, early_cost))

    return failed


def test_solar_beats_forecast():
    """Lived through with replans, solar that was not forecast replaces the grid charge with the switch on, and is exported with it off."""
    failed = 0
    early_import, early_export, early_soc = live_afternoon(False, pv_kw=2.5)
    late_import, late_export, late_soc = live_afternoon(True, pv_kw=2.5)
    print("Solar beats the forecast: imported {:.2f}kWh exported {:.2f}kWh ending at {:.2f}kWh early, {:.2f}kWh {:.2f}kWh {:.2f}kWh late".format(early_import, early_export, early_soc, late_import, late_export, late_soc))
    failed = check(failed, late_soc >= early_soc - 0.1, "the battery should end the cheap period as full either way, got {} against {}".format(late_soc, early_soc))
    # Not all of it: the charge starts on a whole slot and is not stopped once running, so the last of the solar still finds the battery full
    failed = check(failed, late_import < early_import - 0.8, "charging late should import less, got {} against {}".format(late_import, early_import))
    failed = check(failed, late_export < early_export - 0.8, "charging late should export less, got {} against {}".format(late_export, early_export))

    # And on the dull afternoon that was forecast, waiting still fills the battery in time
    _, _, early_soc = live_afternoon(False, pv_kw=0.0)
    _, _, late_soc = live_afternoon(True, pv_kw=0.0)
    failed = check(failed, late_soc >= early_soc - 0.1, "the battery should be as full after a dull afternoon, got {} against {}".format(late_soc, early_soc))
    return failed


def test_replan_starts_from_the_optimised_plan(predbat):
    """Each recompute works out afresh how late the charge can go, so a kept plan is brought forward again when more charge is needed."""
    failed = 0
    late_start = first_charge_start(predbat)
    preclip = predbat.plan_preclip

    # The incumbent is kept (nothing changed), and is moved to the same place again rather than cut up further
    before = get_plan(predbat)
    make_plan(predbat)
    failed = check(failed, get_plan(predbat) == before, "an unchanged replan should give the same plan, got {} from {}".format(get_plan(predbat), before))
    failed = check(failed, all("late_limit" not in window for window in preclip[1]), "the pre-clip snapshot that plans are compared on should not be moved")

    # A battery that turns out emptier needs a longer charge, whichever plan is kept
    predbat.soc_kw = 1.0
    predbat.metric_min_improvement_plan = 1000.0
    make_plan(predbat)
    failed = check(failed, first_charge_start(predbat) < late_start, "a kept plan should start earlier for an emptier battery, got {} was {}".format(first_charge_start(predbat), late_start))

    # Turning the switch off puts a kept plan back
    predbat.calculate_charge_late = False
    make_plan(predbat)
    failed = check(failed, first_charge_start(predbat) == CHEAP_START, "with the switch turned off a kept plan should charge from the start again, got {}".format(first_charge_start(predbat)))
    failed = check(failed, all("late_limit" not in window for window in predbat.charge_window_best), "no window should still be marked as moved")
    return failed


def test_moves(predbat):
    """What is moved, and to where, for hand-written plans."""
    failed = 0
    reserve = predbat.reserve

    # 5 kWh at 5 kW less losses is just over an hour, so three half hours with the margin
    whole = [(CHEAP_START, CHEAP_END, SOC_MAX)]
    moved = [(CHEAP_START, CHEAP_END - 90, reserve), (CHEAP_END - 90, CHEAP_END, SOC_MAX)]
    set_plan(predbat, whole)
    predbat.optimise_charge_late()
    failed = check(failed, get_plan(predbat) == moved, "one window should be cut and its charge moved to the end, got {}".format(get_plan(predbat)))
    predbat.restore_late_charges()
    failed = check(failed, get_plan(predbat) == whole and predbat.charge_window_best[0]["target"] == SOC_MAX and "late_join" not in predbat.charge_window_best[0], "the window should be put back whole, got {}".format(predbat.charge_window_best))

    # Once the held part has expired only the charge is left, and it is put back as it is
    predbat.optimise_charge_late()
    del predbat.charge_window_best[0]
    del predbat.charge_limit_best[0]
    predbat.restore_late_charges()
    failed = check(failed, get_plan(predbat) == [(CHEAP_END - 90, CHEAP_END, SOC_MAX)], "the rest of an expired window should be kept, got {}".format(get_plan(predbat)))

    # A little in each slot is done in the last one that has the time for it (the second comment on #3566)
    set_plan(predbat, [(CHEAP_START, CHEAP_START + 30, 5.4), (CHEAP_START + 30, CHEAP_START + 60, 5.8), (CHEAP_START + 60, CHEAP_END, 6.2)])
    predbat.optimise_charge_late()
    failed = check(failed, [entry for entry in get_plan(predbat) if entry[2] != reserve] == [(CHEAP_END - 30, CHEAP_END, 6.2)], "a charge spread over the slots should be made in the last one, got {}".format(get_plan(predbat)))

    # A limit raised to a full battery because it was never reached must not become the target of a longer charge
    set_plan(predbat, [(CHEAP_START, CHEAP_START + 30, SOC_MAX), (CHEAP_START + 30, CHEAP_END, reserve)])
    _, soc_before = outcome(predbat)
    predbat.optimise_charge_late()
    _, soc_after = outcome(predbat)
    failed = check(failed, first_charge_start(predbat) > CHEAP_START and abs(soc_after - soc_before) <= 0.05, "an unreached limit should be moved without charging further, got {} and SoC {} was {}".format(get_plan(predbat), soc_after, soc_before))

    # A window merged across the end of the cheap period charges before the price goes up, and its hold after that is left alone
    set_plan(predbat, [(CHEAP_START, CHEAP_END + 60, SOC_MAX)])
    predbat.optimise_charge_late()
    merged = get_plan(predbat)
    split = merged[0][1]
    failed = check(
        failed,
        CHEAP_START < split <= CHEAP_END - 90 and merged == [(CHEAP_START, split, reserve), (split, CHEAP_END, SOC_MAX), (CHEAP_END, CHEAP_END + 60, SOC_MAX)],
        "a window that runs past the cheap period should only be moved inside it, got {}".format(merged),
    )
    predbat.restore_late_charges()
    failed = check(failed, get_plan(predbat) == [(CHEAP_START, CHEAP_END + 60, SOC_MAX)], "a window cut more than once should be put back whole, got {}".format(get_plan(predbat)))
    return failed


def test_not_moved(predbat):
    """The cases where a charge must stay where the optimiser put it."""
    failed = 0
    whole = [(CHEAP_START, CHEAP_END, SOC_MAX)]
    holding = [(CHEAP_START, CHEAP_END - 60, predbat.reserve), (CHEAP_END - 60, CHEAP_END - 30, SOC_MAX), (CHEAP_END - 30, CHEAP_END, SOC_MAX)]
    every_slot = {minute: True for minute in range(CHEAP_START, CHEAP_END)}
    cases = [
        ("the switch is off", whole, {"calculate_charge_late": False}),
        ("low power charging is on", whole, {"set_charge_low_power": True}),
        ("the inverter cannot freeze charge", whole, {"set_charge_freeze": False}),
        ("only the target SoC is controlled", whole, {"set_charge_window": False}),
        ("the charge is already running", whole, {"isCharging": True, "isCharging_Target": SOC_MAX}),
        ("the slots are Octopus Intelligent dispatches", whole, {"io_adjusted": every_slot}),
        ("the slots carry an alert", whole, {"all_active_keep": every_slot}),
        ("the slots are manual", whole, {"manual_charge_times": list(range(CHEAP_START, CHEAP_END, 30))}),
        ("the whole period is needed", whole, {"battery_rate_max_charge": 1.5 / 60.0, "battery_rate_max_charge_dc": 1.5 / 60.0}),
        ("a hold already comes first and the rest has no slack", holding, {}),
    ]
    for name, plan, settings in cases:
        saved = {key: getattr(predbat, key) for key in settings}
        saved_prediction = predbat.prediction
        for key, value in settings.items():
            setattr(predbat, key, value)
        # The prediction takes its settings when it is built
        predbat.prediction = Prediction(predbat, predbat.pv_forecast_minute_step, predbat.pv_forecast_minute10_step, predbat.load_minutes_step, predbat.load_minutes_step10, predbat.pv_forecast_minute90_step, predbat.load_minutes_step90)
        set_plan(predbat, plan)
        predbat.optimise_charge_late()
        failed = check(failed, get_plan(predbat) == plan, "nothing should move when {}, got {}".format(name, get_plan(predbat)))
        for key, value in saved.items():
            setattr(predbat, key, value)
        predbat.prediction = saved_prediction

    # Holding is reported as charging too, but the charge itself has not begun, so it can still be put off
    predbat.isCharging = True
    predbat.isCharging_Target = predbat.reserve
    set_plan(predbat, whole)
    predbat.optimise_charge_late()
    failed = check(failed, first_charge_start(predbat) == CHEAP_END - 90, "a hold that is running should not stop the charge being put off, got {}".format(get_plan(predbat)))
    predbat.isCharging = False

    # The plan as optimised must be what is restored: the caller's windows are not changed in place
    set_plan(predbat, whole)
    windows = predbat.charge_window_best
    copied = clone_windows(windows)
    predbat.optimise_charge_late()
    failed = check(failed, windows == copied, "the windows passed in should not be modified, got {}".format(windows))
    return failed


def test_follows_swap_setting(predbat):
    """How much worse a move may be comes from metric_min_improvement_swap, as it does for an export moved later."""
    failed = 0
    whole = [(CHEAP_START, CHEAP_END, SOC_MAX)]
    # Rises by a fraction of a penny per slot: still one price once rounded, but charging later costs slightly more
    rising = {minute: CHEAP_RATE - 0.004 + ((minute - CHEAP_START) // 30) * 0.0016 for minute in range(CHEAP_START, CHEAP_END)}
    flat_rates, saved_swap, saved_prediction = predbat.rate_import, predbat.metric_min_improvement_swap, predbat.prediction
    failed = check(failed, saved_swap == -0.25, "the tests should run with the default setting, got {}".format(saved_swap))
    cases = [
        # The latest start costs 0.2p more, all of it the PV10 scenario's, and the slot before it costs nothing
        ("flat", {}, -0.25, CHEAP_END - 90),
        ("flat", {}, -0.1, CHEAP_END - 120),
        ("flat", {}, 0.0, CHEAP_END - 120),
        ("flat", {}, 0.5, CHEAP_END - 120),
        ("rising", rising, -0.25, CHEAP_END - 90),
        ("rising", rising, 0.0, CHEAP_START),
        ("rising", rising, 0.5, CHEAP_START),
    ]
    for name, rates, swap, expected in cases:
        predbat.rate_import = {**flat_rates, **rates}
        predbat.metric_min_improvement_swap = swap
        # The prediction takes its rates when it is built
        predbat.prediction = Prediction(predbat, predbat.pv_forecast_minute_step, predbat.pv_forecast_minute10_step, predbat.load_minutes_step, predbat.load_minutes_step10, predbat.pv_forecast_minute90_step, predbat.load_minutes_step90)
        set_plan(predbat, whole)
        predbat.optimise_charge_late()
        failed = check(failed, first_charge_start(predbat) == expected, "with {} rates and metric_min_improvement_swap {} the charge should start at {}, got {}".format(name, swap, expected, get_plan(predbat)))
    predbat.rate_import, predbat.metric_min_improvement_swap, predbat.prediction = flat_rates, saved_swap, saved_prediction
    return failed


def run_charge_late_tests(my_predbat):
    """Run the calculate_charge_late tests. Returns True on failure."""
    print("**** Running charge late tests ****")
    failed = test_plan_charges_late()
    failed += test_solar_beats_forecast()
    predbat = make_predbat()
    make_plan(predbat)
    failed += test_moves(predbat)
    failed += test_not_moved(predbat)
    failed += test_follows_swap_setting(predbat)
    predbat = make_predbat()
    make_plan(predbat)
    failed += test_replan_starts_from_the_optimised_plan(predbat)
    if failed:
        print("**** Charge late tests FAILED ****")
    else:
        print("**** Charge late tests passed ****")
    return failed > 0
