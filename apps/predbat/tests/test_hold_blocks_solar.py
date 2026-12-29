# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""The plan stores no solar during a hold or freeze charge on an inverter that holds in a 0A charge slot (#6333).

SolisCloud holds the battery (at a charge target, for a freeze charge, or for a car or iBoost) in a charge slot at 0A, as
any other current imports from the grid. The 0A was measured to stop solar charging as well (hold_blocks_solar in the
inverter definition), so with inverter_hold_blocks_solar set the prediction exports the solar left after the house instead of putting
it in the battery. Every other type, and every step that is not a hold, is predicted as before.
"""

import copy

from config import INVERTER_DEF
from inverter import Inverter
from tests.test_infra import reset_inverter, reset_rates
from tests.test_kernel_parity import snapshot_scenario_state, restore_scenario_state, make_step_data, kernel_available
from tests.test_execute import ActiveTestInverter
from prediction import Prediction
from const import PV_SCENARIO_NOMINAL, EXPORT_MODE_FREEZE
from utils import pack_export_limit

WINDOW_MINUTES = 120
PV_KW = 1.0
LOAD_KW = 0.4
SURPLUS_KWH = (PV_KW - LOAD_KW) * WINDOW_MINUTES / 60.0
SOC_START = 50.0
RESERVE = 4.0

# Result tuple fields from Prediction.run_prediction
EXPORT, FINAL_SOC = 3, 5


def run_window(my_predbat, flag, limit, kernel, export_limits=None, slot=None, **settings):
    """Predict the 2 hour window alone, from 50% of a 100kWh battery with 1 kW of solar over a 0.4 kW house.

    Args:
        flag: inverter_hold_blocks_solar
        limit: the charge window's target in kWh, or None for no charge window
        kernel: True to run the C++ kernel, False for the Python engine
        export_limits: packed limit list for an export window over the same 2 hours
        slot: "car" or "iboost" to have one of them running through the window
        settings: attributes to set on my_predbat

    Returns: tuple of (energy exported, change in the SoC), in kWh
    """
    reset_inverter(my_predbat)
    reset_rates(my_predbat, 30.0, 10.0)
    now = my_predbat.minutes_now
    my_predbat.io_confirmed_credit = {}
    my_predbat.soc_kw = SOC_START
    my_predbat.reserve = RESERVE
    my_predbat.reserve_percent = int(RESERVE)
    my_predbat.set_charge_freeze = True
    my_predbat.set_export_freeze = True
    my_predbat.set_discharge_during_charge = True
    my_predbat.inverter_hold_blocks_solar = flag
    my_predbat.prediction_kernel_enable = kernel
    if slot == "car":
        # Outside the CT clamp, so the car takes none of the solar and only its hold matters here
        my_predbat.num_cars = 1
        my_predbat.car_charging_from_battery = False
        my_predbat.car_energy_reported_load = False
        my_predbat.car_charging_soc[0] = 0
        my_predbat.car_charging_limit[0] = 100.0
        my_predbat.car_charging_slots[0] = [{"start": now, "end": now + WINDOW_MINUTES, "kwh": 4.0, "average": 30.0, "cost": 120.0}]
    elif slot == "iboost":
        my_predbat.iboost_enable = True
        my_predbat.iboost_prevent_discharge = True
        my_predbat.iboost_max_energy = 100.0
        my_predbat.iboost_max_power = 0.1 / 60.0
        my_predbat.iboost_plan = [{"start": now, "end": now + WINDOW_MINUTES, "kwh": 0.2, "average": 30.0, "cost": 6.0}]
    for name, value in settings.items():
        setattr(my_predbat, name, value)
    pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=PV_KW, load_kw=LOAD_KW)
    window = [{"start": now, "end": now + WINDOW_MINUTES, "average": 30.0}]
    prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
    result = prediction.run_prediction([limit] if limit is not None else [], window if limit is not None else [], window if export_limits else [], export_limits or [], PV_SCENARIO_NOMINAL, WINDOW_MINUTES, save=None, cache=False, export_floor=False)
    return result[EXPORT], result[FINAL_SOC] - SOC_START


def test_hold_stores_no_solar(my_predbat, kernel):
    """Each kind of hold exports the spare solar with the flag on, and stores it with the flag off."""
    failed = False
    hybrid = {"inverter_hybrid": True}
    for name, limit, slot, settings in (
        ("freeze_charge", RESERVE, None, {}),
        ("freeze_charge_hybrid", RESERVE, None, hybrid),
        ("at_target", SOC_START, None, {}),
        ("at_target_hybrid", SOC_START, None, hybrid),
        # Without discharge during charge a hold is not released above the target, so it still stores none
        ("above_target_no_discharge", 30.0, None, {"set_discharge_during_charge": False}),
        ("car", None, "car", {}),
        ("car_hybrid", None, "car", hybrid),
        ("iboost", None, "iboost", {}),
    ):
        surplus = SURPLUS_KWH - (0.2 if slot == "iboost" else 0)
        stored = run_window(my_predbat, False, limit, kernel, slot=slot, **settings)
        held = run_window(my_predbat, True, limit, kernel, slot=slot, **settings)
        if abs(stored[1] - surplus) > 0.01 or abs(stored[0]) > 0.01:
            print("ERROR: {} (kernel {}) with the flag off should store {:.2f} kWh and export none, got (export, stored) {}".format(name, kernel, surplus, stored))
            failed = True
        if abs(held[1]) > 0.001 or abs(held[0] - surplus) > 0.01:
            print("ERROR: {} (kernel {}) with the flag on should export {:.2f} kWh and store none, got (export, stored) {}".format(name, kernel, surplus, held))
            failed = True
    return failed


def test_hold_stores_no_clipped_solar(my_predbat, kernel):
    """Solar beyond the inverter's or the export limit is not put in the battery during a hold either."""
    failed = False
    freeze_export = [pack_export_limit(EXPORT_MODE_FREEZE)]
    for name, limit, slot, export_limits, settings in (
        ("inverter_limit", SOC_START, None, None, {"inverter_hybrid": True, "inverter_limit": 0.5 / 60.0}),
        ("export_limit", SOC_START, None, None, {"export_limit": 0.1 / 60.0}),
        # A car hold during a freeze export: the 0A slot stays open, so what the grid cannot take is lost
        ("freeze_export_car", None, "car", freeze_export, {"export_limit": 0.1 / 60.0, "inverter_support_feedin_first": True}),
        ("freeze_export_car_hybrid", None, "car", freeze_export, {"export_limit": 0.1 / 60.0, "inverter_support_feedin_first": True, "inverter_hybrid": True}),
    ):
        stored = run_window(my_predbat, False, limit, kernel, slot=slot, export_limits=export_limits, **settings)
        held = run_window(my_predbat, True, limit, kernel, slot=slot, export_limits=export_limits, **settings)
        if stored[1] < 0.1:
            print("ERROR: {} (kernel {}) with the flag off should store solar, or this shows nothing, got {}".format(name, kernel, stored))
            failed = True
        if abs(held[1]) > 0.001:
            print("ERROR: {} (kernel {}) with the flag on should store none, got {}".format(name, kernel, held))
            failed = True
    return failed


def test_other_steps_unchanged(my_predbat, kernel):
    """A step that is not a hold is predicted the same with the flag on, so solar still charges the battery there."""
    failed = False
    for name, limit, slot, settings in (
        ("demand", None, None, {}),
        ("window_off", 0.0, None, {}),
        ("charging", 90.0, None, {}),
        # More than 1% above its target there is no charge window: the battery covers the house, and can take solar
        ("above_target", 30.0, None, {}),
        ("car_allowed_battery", None, "car", {"car_charging_from_battery": True}),
        ("iboost_allowed_battery", None, "iboost", {"iboost_prevent_discharge": False}),
        # With no control of the charge window Predbat opens no slot to hold in
        ("no_window_control", SOC_START, None, {"set_charge_window": False, "set_discharge_during_charge": False}),
    ):
        off = run_window(my_predbat, False, limit, kernel, slot=slot, **settings)
        on = run_window(my_predbat, True, limit, kernel, slot=slot, **settings)
        if on != off or on[1] < 0.5:
            print("ERROR: {} (kernel {}) should store solar whatever the flag, got (export, stored) {} with it on and {} with it off".format(name, kernel, on, off))
            failed = True
    return failed


def fetch_fleet_flag(my_predbat, flags):
    """The inverter_hold_blocks_solar that fetch_inverter_data() gives for inverters with these inv_hold_blocks_solar values."""
    saved = (my_predbat.inverters, my_predbat.args.get("num_inverters"), my_predbat.inverter_hold_blocks_solar)
    try:
        inverters = []
        for inverter_id, flag in enumerate(flags):
            inverter = ActiveTestInverter(inverter_id, soc_kw=5, soc_max=10, now_utc=my_predbat.now_utc)
            # Always holding in a charge window, so only inv_hold_blocks_solar can make the difference
            inverter.inv_hold_in_charge_window = True
            inverter.inv_hold_blocks_solar = flag
            inverters.append(inverter)
        my_predbat.inverters = inverters
        my_predbat.args["num_inverters"] = len(inverters)
        my_predbat.fetch_inverter_data()
        return my_predbat.inverter_hold_blocks_solar
    finally:
        my_predbat.inverters, num_inverters, my_predbat.inverter_hold_blocks_solar = saved
        if num_inverters is None:
            my_predbat.args.pop("num_inverters", None)
        else:
            my_predbat.args["num_inverters"] = num_inverters


def test_fleet_flag_follows_inverters(my_predbat):
    """One inverter whose hold blocks solar means the plan stores no solar in a hold; none leaves it as it was."""
    failed = False
    for flags, expected in (((False, False), False), ((False, True), True), ((True,), True), ((False,), False)):
        fleet = fetch_fleet_flag(my_predbat, flags)
        if fleet is not expected:
            print("ERROR: inverters with hold_blocks_solar {} should give inverter_hold_blocks_solar {}, got {}".format(flags, expected, fleet))
            failed = True
    return failed


def test_hold_blocks_solar_definition(my_predbat, kernels):
    """
    Only SolisCloud sets hold_blocks_solar, and an inverter: block in apps.yaml can turn it off, which leaves the hold in the
    charge window alone and brings back the plan that stores solar in a hold. It does nothing without hold_in_charge_window.
    """
    failed = False
    opted_in = sorted(name for name, idef in INVERTER_DEF.items() if idef.get("hold_blocks_solar", False))
    if opted_in != ["SolisCloud"]:
        print("ERROR: hold_blocks_solar should be set for SolisCloud only, got {}".format(opted_in))
        failed = True

    saved_args = my_predbat.args
    saved_def = copy.deepcopy(INVERTER_DEF)
    try:
        for name, inverter_type, override, holds_in_window, blocks_solar in (
            ("default", "SolisCloud", None, True, True),
            ("override_off", "SolisCloud", {"hold_blocks_solar": False}, True, False),
            ("override_other_option", "SolisCloud", {"write_and_poll_sleep": 2}, True, True),
            ("override_list", "SolisCloud", [{"hold_blocks_solar": False}], True, False),
            ("no_window_hold", "SolisCloud", {"hold_in_charge_window": False}, False, False),
            ("timed_pause", "SolisCloud", {"has_timed_pause": True}, False, False),
            ("ge", "GE", None, False, False),
            ("tesla", "TESLA", None, False, False),
            ("custom_window_hold_only", "MINE", {"name": "MINE", "has_timed_pause": False, "hold_in_charge_window": True}, True, False),
            ("custom_both", "MINE", {"name": "MINE", "has_timed_pause": False, "hold_in_charge_window": True, "hold_blocks_solar": True}, True, True),
        ):
            # An inverter: block is written into the shared definitions, and an Inverter adds dummy entities to args
            INVERTER_DEF.clear()
            INVERTER_DEF.update(copy.deepcopy(saved_def))
            my_predbat.args = copy.deepcopy(saved_args)
            my_predbat.args["givtcp_rest"] = None
            my_predbat.args["inverter_type"] = [inverter_type]
            my_predbat.args.pop("inverter", None)
            if override is not None:
                my_predbat.args["inverter"] = override
            inverter = Inverter(my_predbat, 0, quiet=True)
            got = (inverter.inv_hold_in_charge_window, inverter.inv_hold_blocks_solar)
            if got != (holds_in_window, blocks_solar):
                print("ERROR: {} should give (inv_hold_in_charge_window, inv_hold_blocks_solar) {}, got {}".format(name, (holds_in_window, blocks_solar), got))
                failed = True
            my_predbat.args = saved_args
            fleet = fetch_fleet_flag(my_predbat, (inverter.inv_hold_blocks_solar,))
            for kernel in kernels:
                exported, stored = run_window(my_predbat, fleet, RESERVE, kernel)
                expected = (SURPLUS_KWH, 0.0) if blocks_solar else (0.0, SURPLUS_KWH)
                if abs(exported - expected[0]) > 0.01 or abs(stored - expected[1]) > 0.01:
                    print("ERROR: {} (kernel {}) freeze charge should give (export, stored) {}, got {}".format(name, kernel, expected, (exported, stored)))
                    failed = True
    finally:
        my_predbat.args = saved_args
        INVERTER_DEF.clear()
        INVERTER_DEF.update(saved_def)
    return failed


def run_hold_blocks_solar_tests(my_predbat):
    """Run the tests for a hold that stores no solar, in both prediction engines."""
    failed = False
    state = snapshot_scenario_state(my_predbat)
    saved_kernel = my_predbat.prediction_kernel_enable
    try:
        available, kernel_failed = kernel_available()
        failed |= kernel_failed
        kernels = [False, True] if available else [False]
        for kernel in kernels:
            failed |= test_hold_stores_no_solar(my_predbat, kernel)
            failed |= test_hold_stores_no_clipped_solar(my_predbat, kernel)
            failed |= test_other_steps_unchanged(my_predbat, kernel)
        failed |= test_fleet_flag_follows_inverters(my_predbat)
        failed |= test_hold_blocks_solar_definition(my_predbat, kernels)
    finally:
        restore_scenario_state(my_predbat, state)
        my_predbat.prediction_kernel_enable = saved_kernel
    return failed
