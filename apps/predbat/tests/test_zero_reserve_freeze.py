# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""A freeze charge has to work when set_reserve_min is 0% (#7073).

The plan stores a freeze charge as a charge limit equal to the reserve and an unused charge window as a limit of 0.
With a reserve of exactly 0 the two were the same, so every freeze was dropped, manual or automatic, with no warning.

Each test takes its reserve from the real fetch_inverter_data() over an inverter with a 0% reserve, then plans on the
committed agile1 template with the real optimiser.
"""

import io
import contextlib
from tests.test_execute import ActiveTestInverter, run_execute_test
from tests.test_infra import reset_inverter
from tests.test_kernel_parity import kernel_available
from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat
from utils import calc_percent_limit

MINUTES_NOW = 12 * 60
MANUAL_LATER = 14 * 60
CHEAP_END = 17 * 60
PEAK_END = 23 * 60
SOLAR_START = (24 + 8) * 60  # 08:00 tomorrow
BATTERY_KWH = 10.0
SOC_KWH = 6.0


def _day(fn):
    """Build a 1440-value per-minute daily profile from a function of minute-of-day"""
    return [fn(minute) for minute in range(1440)]


def _fetch_zero_reserve(my_predbat, soc_max=BATTERY_KWH, soc_kw=SOC_KWH):
    """Run the real fetch_inverter_data() over one inverter whose reserve is 0%, and return that inverter"""
    my_predbat.args["num_inverters"] = 1
    my_predbat.num_inverters = 1
    inverter = ActiveTestInverter(0, soc_kw=soc_kw, soc_max=soc_max, now_utc=my_predbat.now_utc)
    my_predbat.inverters = [inverter]
    my_predbat.fetch_inverter_data()
    return inverter


def _plan(rate_import, manual_freeze=None, kernel=False, charge_freeze=True):
    """
    Plan 24 hours from midday with a 0% reserve and return the instance.

    A 10 kWh battery at 60% runs a 1 kW house, with solar only from 08:00 tomorrow. rate_import is a function of
    minute-of-day, export pays 5p. charge_freeze is the set_charge_freeze switch.
    """
    # Imported here rather than at module scope: unit_test imports this module, so a top level import would be circular
    from unit_test import create_predbat

    my_predbat = create_predbat()
    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": BATTERY_KWH, "initial_soc_percent": 100.0 * SOC_KWH / BATTERY_KWH, "rate_max_charge_kw": 3.0, "rate_max_discharge_kw": 3.0},
            "inverter": {"hybrid": True, "inverter_limit_kw": 5.0, "export_limit_kw": 5.0},
            "clock": {"minutes_now": MINUTES_NOW},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
        },
        "data": {
            "rate_import_day": _day(rate_import),
            "rate_export_day": _day(lambda minute: 5.0),
            "load_day_kwh": _day(lambda minute: 1.0 / 60.0),
            "pv_day_kw": _day(lambda minute: 4.0 if 8 * 60 <= minute < 12 * 60 else 0.0),
        },
    }
    with contextlib.redirect_stdout(io.StringIO()):
        reset_inverter(my_predbat)
        my_predbat.read_debug_yaml(RANDOM_TEMPLATE)
        my_predbat.config_root = "./"
        my_predbat.save_restore_dir = "./"
        my_predbat.load_user_config()
        my_predbat.manual_freeze_charge_times = list(manual_freeze or [])
        _fetch_zero_reserve(my_predbat)
        apply_scenario_to_predbat(my_predbat, scenario)
        my_predbat.set_charge_freeze = charge_freeze
        my_predbat.args["threads"] = 0
        my_predbat.prediction_kernel_enable = kernel
        my_predbat.plan_valid = False
        my_predbat.debug_enable = False
        my_predbat.calculate_plan(recompute=True)
    return my_predbat


def _freeze_windows(my_predbat):
    """The plan's freeze charge windows as (start, end) pairs"""
    return [(window["start"], window["end"]) for window, limit in zip(my_predbat.charge_window_best, my_predbat.charge_limit_best) if limit > 0 and my_predbat.is_freeze_charge(limit)]


def _plan_states(my_predbat):
    """The State shown on each plan table row, keyed by the row's start minute from midnight"""
    with contextlib.redirect_stdout(io.StringIO()):
        raw_plan = my_predbat.publish_html_plan(my_predbat.pv_forecast_minute_step, my_predbat.pv_forecast_minute10_step, my_predbat.load_minutes_step, my_predbat.load_minutes_step10, my_predbat.end_record, publish=False)[1]
    return {row["slot_minute"]: row["state"] for row in raw_plan["rows"]}


def test_fetch_floors_plan_reserve_only(my_predbat):
    """The plan's reserve is never 0 but still reads as 0%, for any battery size, and the inverter's own is untouched"""
    print("**** test_fetch_floors_plan_reserve_only ****")
    failed = False
    for soc_max in (1.0, 2.2, 5.12, 9.04, 13.5, 100.0):
        inverter = _fetch_zero_reserve(my_predbat, soc_max=soc_max, soc_kw=soc_max / 2)
        if my_predbat.reserve <= 0 or my_predbat.reserve > 0.01:
            print("ERROR: {} kWh battery: the plan reserve should be just above 0, got {}".format(soc_max, my_predbat.reserve))
            failed = True
        if my_predbat.reserve != round(my_predbat.reserve, 3):
            print("ERROR: {} kWh battery: the plan reserve {} does not survive rounding to 3 decimal places".format(soc_max, my_predbat.reserve))
            failed = True
        if my_predbat.reserve_percent != 0 or calc_percent_limit(my_predbat.reserve, soc_max) != 0:
            print("ERROR: {} kWh battery: the plan reserve should still be 0%, got {}%".format(soc_max, my_predbat.reserve_percent))
            failed = True
        if inverter.reserve != 0 or inverter.reserve_percent != 0:
            print("ERROR: {} kWh battery: the inverter's own reserve changed to {} kWh {}%".format(soc_max, inverter.reserve, inverter.reserve_percent))
            failed = True

    # A reserve that is set is not altered
    inverter = _fetch_zero_reserve(my_predbat)
    inverter.reserve = 0.4
    my_predbat.fetch_inverter_data()
    if my_predbat.reserve != 0.4 or my_predbat.reserve_percent != 4:
        print("ERROR: a 4% reserve should be left at 0.4 kWh, got {} kWh {}%".format(my_predbat.reserve, my_predbat.reserve_percent))
        failed = True
    return failed


def test_manual_freeze_planned(kernel):
    """A manual freeze slot is planned as a hold on a flat tariff, where nothing else would put one there"""
    print("**** test_manual_freeze_planned kernel {} ****".format(kernel))
    failed = False
    planned = _plan(lambda minute: 20.0, manual_freeze=[MANUAL_LATER], kernel=kernel)
    slot = (MANUAL_LATER, MANUAL_LATER + planned.plan_interval_minutes)
    freezes = _freeze_windows(planned)
    if freezes != [slot]:
        print("ERROR: the only freeze charge planned should be the manual slot {}, got {}".format(slot, freezes))
        failed = True

    state = _plan_states(planned).get(MANUAL_LATER, "")
    if "FrzChrg" not in state and "HoldChrg" not in state:
        print("ERROR: the manual freeze slot should be shown as a hold, got '{}'".format(state))
        failed = True

    soc_start = planned.predict_soc_best.get(slot[0] - MINUTES_NOW)
    soc_end = planned.predict_soc_best.get(slot[1] - MINUTES_NOW)
    if soc_start is None or soc_end is None or abs(soc_start - soc_end) > 0.05:
        print("ERROR: the battery should hold through the manual freeze slot, SoC went from {} to {}".format(soc_start, soc_end))
        failed = True
    return failed


def test_optimiser_chooses_freeze(kernel):
    """With no manual slot the optimiser can hold the battery in cheap hours to run the house through the peak"""
    print("**** test_optimiser_chooses_freeze kernel {} ****".format(kernel))
    planned = _plan(lambda minute: 38.0 if MINUTES_NOW <= minute < CHEAP_END else (45.0 if CHEAP_END <= minute < PEAK_END else 40.0), kernel=kernel)
    freezes = _freeze_windows(planned)
    if not freezes:
        print("ERROR: no freeze charge was planned before the peak, windows {} limits {}".format(planned.charge_window_best, planned.charge_limit_best))
        return True
    if not any(start < CHEAP_END for start, _ in freezes):
        print("ERROR: the freeze charge should be before the peak, got {}".format(freezes))
        return True
    return False


def test_unused_windows_still_dropped():
    """On a flat tariff nothing is worth holding for, and none of the unused windows (limit 0) is published"""
    print("**** test_unused_windows_still_dropped ****")
    planned = _plan(lambda minute: 20.0, kernel=kernel_available()[0])
    freezes = _freeze_windows(planned)
    unused = [window for window, limit in zip(planned.charge_window_best, planned.charge_limit_best) if limit <= 0]
    if freezes or unused:
        print("ERROR: no freeze or unused window should be left in the plan, got freezes {} and unused windows {}".format(freezes, unused))
        return True
    before_solar = [window for window in planned.charge_window_best if window["start"] < SOLAR_START]
    if before_solar:
        print("ERROR: no charge window should be planned before tomorrow's solar, got {}".format(before_solar))
        return True
    return False


def test_off_chosen_with_freeze_disabled(kernel):
    """
    With set_charge_freeze off, a window that is not worth charging in can still be turned off (a limit of 0).

    optimise_charge_limit() removes the reserve from the levels it tries when freeze is off. At a reserve of exactly 0
    that removed "off" as well, so the search could only return a limit above 0.

    This is checked on the limit itself, as is_freeze_charge() cannot tell the two apart: it compares percentages, so
    at a 0% reserve it is True for a limit of 0 (unused) as well as for a real freeze at the floored reserve.
    """
    print("**** test_off_chosen_with_freeze_disabled kernel {} ****".format(kernel))
    failed = False
    planned = _plan(lambda minute: 20.0, kernel=kernel, charge_freeze=False)
    before_solar = [(window["start"], window["end"], limit) for window, limit in zip(planned.charge_window_best, planned.charge_limit_best) if window["start"] < SOLAR_START]
    if before_solar:
        print("ERROR: no charge window should be planned before tomorrow's solar with freeze off, got {}".format(before_solar))
        failed = True

    # The search itself, on one window that arrives set to a full charge
    window = [{"start": MANUAL_LATER, "end": MANUAL_LATER + planned.plan_interval_minutes, "average": 20.0}]
    best_soc = planned.optimise_charge_limit(0, 1, [BATTERY_KWH], window, [], [], end_record=planned.end_record)[0]
    if best_soc != 0:
        print("ERROR: a charge window that is not worth using should be turned off with a limit of 0, got {}".format(best_soc))
        failed = True
    return failed


def test_execute_freezes():
    """A manual freeze over the current slot is carried out as a freeze charge, with the reserve at the SoC"""
    print("**** test_execute_freezes ****")
    planned = _plan(lambda minute: 20.0, manual_freeze=[MINUTES_NOW], kernel=kernel_available()[0])
    windows = planned.charge_window_best
    limits = planned.charge_limit_best
    # Executed on a clean instance, as the template's settings are not what run_execute_test expects
    from unit_test import create_predbat

    executor = create_predbat()
    reset_inverter(executor)
    executor.args["num_inverters"] = 1
    executor.inverters = [ActiveTestInverter(0, 0, 10.0, executor.now_utc)]
    return run_execute_test(
        executor,
        "zero_reserve_freeze",
        charge_window_best=windows,
        charge_limit_best=limits,
        set_charge_window=True,
        set_export_window=True,
        soc_kw=SOC_KWH,
        soc_max=BATTERY_KWH,
        reserve=0,
        minutes_now=MINUTES_NOW,
        has_timed_pause=False,
        assert_status="Freeze charging",
        assert_discharge_rate=0,
        assert_reserve=61,
        assert_soc_target=100,
        assert_immediate_soc_target=60,
    )


def run_zero_reserve_freeze_tests(my_predbat):
    """Run the zero reserve freeze charge tests. Returns True on failure.

    my_predbat is deliberately unused - each test builds its own instance, so none inherits or leaves behind state on
    the shared fixture.
    """
    print("**** Running zero reserve freeze charge tests ****")
    from unit_test import create_predbat

    failed = test_fetch_floors_plan_reserve_only(create_predbat())
    for kernel in [False] + ([True] if kernel_available()[0] else []):
        failed |= test_manual_freeze_planned(kernel)
        failed |= test_optimiser_chooses_freeze(kernel)
        failed |= test_off_chosen_with_freeze_disabled(kernel)
    failed |= test_unused_windows_still_dropped()
    failed |= test_execute_freezes()
    if not failed:
        print("PASS")
    return failed
