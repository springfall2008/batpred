# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Parity tests for the C++ prediction kernel.

Every scenario is run twice on identical inputs - once through the Python
engine (Prediction.run_prediction) and once through the C++ kernel - and the
full result tuples (including the per-step SoC prediction) must match to
within 1e-6, except the ten 4dp scalar results, which may differ by one unit in
the 4th decimal place (see ROUNDED_RESULT_TOLERANCE). A deterministic edge-case table pins each kernel branch and a
seeded random sweep covers the wider configuration space.

If the kernel shared library is not present the test attempts to build it with
build_kernel.sh; if that fails the test is skipped with a loud notice, unless
PREDBAT_KERNEL_REQUIRED=1 is set (CI) in which case it fails.
"""

import array
import copy
import ctypes
import gc
import os
import random
import signal
import subprocess
import sys
import threading
import time
from datetime import timedelta

import prediction_kernel
from car_cancel import CancelSlot, CarCancelTable, build_car_cancel_table
from const import PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90, MINUTE_WATT
from prediction import Prediction
from prediction_batch import export_end_soc_from_series, floor_export_limits
from prediction_kernel import create_kernel_context, run_prediction_kernel, load_kernel
from utils import remove_intersecting_windows, round_out_to_period, unpack_export_limit, net_settlement_value, NetSettlementSeed
from tests.test_infra import reset_inverter, reset_rates, FIXTURE_MINUTES_NOW
from tests.test_model import run_model_tests

# Tolerance for scalar and SoC comparisons; the kernel targets bit-exact results
PARITY_TOLERANCE = 1e-6
# The ten scalar results are rounded to 4dp by the kernel itself (round4_fast in prediction_kernel.cpp),
# which rounds the scaled double rather than the exact binary value as Python's round(x, 4) does, so a
# value that sits on a halfway point can come back one unit in the 4th decimal place away. Allow exactly
# that and no more - a real divergence in the simulation is still caught, and SoC and the integer
# soc_min_minute stay at PARITY_TOLERANCE.
ROUNDED_RESULT_TOLERANCE = 1.01e-4
UNROUNDED_RESULTS = ("soc_min_minute",)

RESULT_NAMES = [
    "final_metric",
    "import_kwh_battery",
    "import_kwh_house",
    "export_kwh",
    "soc_min",
    "final_soc",
    "soc_min_minute",
    "battery_cycle",
    "metric_keep",
    "final_iboost",
    "final_carbon_g",
]

# Attributes mutated by the parity scenarios that reset_inverter/reset_rates do not restore;
# snapshotted before the tests and restored afterwards so later tests see a clean predbat.
# One exception: the parity scenarios only ever read minutes_now - its entry exists for
# run_prediction_batch_tests, which pins the fixture clock while it runs and hands the caller's
# back through the snapshot mechanism this list drives (#5026). Dropping the entry would leave
# that module passing and only its own hand-back check failing, so it is documented here.
SCENARIO_STATE_ATTRS = [
    "minutes_now",
    "soc_max",
    "soc_kw",
    "reserve",
    "best_soc_min",
    "best_soc_keep",
    "best_soc_keep_weight",
    "battery_rate_max_charge",
    "battery_rate_max_charge_dc",
    "battery_rate_max_discharge",
    "battery_rate_max_export",
    "battery_rate_min",
    "charge_rate_now",
    "discharge_rate_now",
    "battery_rate_max_scaling",
    "battery_rate_max_scaling_discharge",
    "charge_scaling10",
    "battery_loss",
    "battery_loss_discharge",
    "inverter_hybrid",
    "inverter_loss",
    "inverter_freeze_export_discharge_rate",
    "inverter_limit",
    "export_limit",
    "pv_ac_limit",
    "site_import_limit",
    "inverter_can_charge_during_export",
    "inverter_support_feedin_first",
    "inverter_reserve_full_only_above_80",
    "set_charge_freeze",
    "set_reserve_enable",
    "set_export_freeze",
    "set_export_freeze_only",
    "set_charge_window",
    "set_export_window",
    "set_discharge_during_charge",
    "set_export_low_power",
    "calculate_export_on_pv",
    "battery_charge_power_curve",
    "battery_discharge_power_curve",
    "battery_temperature",
    "battery_temperature_prediction",
    "battery_temperature_charge_curve",
    "battery_temperature_discharge_curve",
    "battery_charge_rate_grid",
    "battery_discharge_rate_grid",
    "rate_max",
    "rate_import_tariff_max",
    "rate_import",
    "rate_export",
    "io_adjusted",
    "io_confirmed_credit",
    "all_active_keep",
    "all_active_keep_max",
    "carbon_enable",
    "carbon_intensity",
    "carbon_today_sofar",
    "num_cars",
    "car_charging_loss",
    "car_energy_reported_load",
    "car_charging_from_battery",
    "car_charging_soc",
    "car_charging_limit",
    "car_charging_slots",
    "iboost_enable",
    "iboost_solar",
    "iboost_solar_excess",
    "iboost_charging",
    "iboost_gas",
    "iboost_gas_export",
    "iboost_prevent_discharge",
    "iboost_on_export",
    "iboost_max_energy",
    "iboost_max_power",
    "iboost_min_power",
    "iboost_min_soc",
    "iboost_rate_threshold",
    "iboost_rate_threshold_export",
    "iboost_gas_scale",
    "iboost_today",
    "rate_gas",
    "iboost_plan",
    "end_record",
    "car_planned_by_predbat",
    "car_charging_guest",
    "car_force_hold_until",
    "rate_import_saving_minutes",
    "rate_max_base",
    "car_charging_now_slots",
    "metric_net_settlement_window_minutes",
    "net_settlement_seed",
]

# The switch that lets an export cancel a car slot - a config item rather than an attribute, so it is
# saved and restored on its own by run_kernel_parity_tests
CAR_CANCEL_SWITCH = "car_charging_cancel_for_export"
# The export rate a slot must reach to be cancellable, and the buy-back price when above 0
CAR_CANCEL_EXPORT_RATE = "car_charging_cancel_export_rate"


def snapshot_scenario_state(my_predbat):
    """Deep-copy the predbat attributes the parity scenarios mutate"""
    return {attr: copy.deepcopy(getattr(my_predbat, attr)) for attr in SCENARIO_STATE_ATTRS if hasattr(my_predbat, attr)}


def restore_scenario_state(my_predbat, state):
    """Restore attributes captured by snapshot_scenario_state"""
    for attr, value in state.items():
        setattr(my_predbat, attr, value)


def ensure_kernel_built():
    """Ensure a loadable kernel shared library is available, building one locally if necessary.

    Existence alone isn't enough to skip building - a candidate binary (e.g. a checked-in
    cross-built one) can be stale (parity revision mismatch) or corrupted - so this actually
    attempts to load before deciding a build is needed. Returns True once a usable library
    has been loaded, whether that was an existing candidate or a freshly built local one.
    """
    prediction_kernel.KERNEL_LOAD_TRIED = False
    prediction_kernel.KERNEL_LIB = None
    if load_kernel(log=print):
        return True

    build_script = os.path.join(os.path.dirname(os.path.abspath(prediction_kernel.__file__)), "build_kernel.sh")
    try:
        result = subprocess.run(["bash", build_script], capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            print("Kernel build failed: {}".format(result.stderr))
            return False
    except (OSError, subprocess.SubprocessError) as error:
        print("Kernel build failed: {}".format(error))
        return False

    prediction_kernel.KERNEL_LOAD_TRIED = False
    prediction_kernel.KERNEL_LIB = None
    return load_kernel(log=print) is not None


def make_windows(rng, minutes_now, forecast_minutes, count, align=5):
    """Generate a list of random windows within the forecast horizon"""
    windows = []
    for _ in range(count):
        start = minutes_now + rng.randrange(0, forecast_minutes - 60, align)
        length = rng.randrange(30, 8 * 60, align)
        windows.append({"start": start, "end": min(start + length, minutes_now + forecast_minutes), "average": round(rng.uniform(0, 40), 2)})
    return windows


def apply_random_scenario(my_predbat, rng, cancel_rng=None):
    """Randomise my_predbat's battery/inverter/rate configuration for one parity scenario

    With cancel_rng, car slot cancellation is drawn from it as well (see apply_random_car_cancel) and the
    car slot model and cancel table for the scenario are returned; otherwise (None, None). The switch is
    left off unless cancel_rng turns it on.
    """
    soc_max = rng.choice([4.8, 9.5, 10.0, 19.0, 50.0, 100.0])
    my_predbat.soc_max = soc_max
    my_predbat.soc_kw = round(rng.uniform(0, soc_max), 2)
    my_predbat.reserve = rng.choice([0.0, round(soc_max * 0.04, 2), round(rng.uniform(0, soc_max / 4), 2)])
    my_predbat.best_soc_min = rng.choice([0.0, my_predbat.reserve])
    my_predbat.best_soc_keep = rng.choice([0.0, round(rng.uniform(0, soc_max / 2), 2)])
    my_predbat.best_soc_keep_weight = round(rng.uniform(0, 1), 2)

    my_predbat.battery_rate_max_charge = rng.uniform(0.5, 5) / 60.0
    my_predbat.battery_rate_max_charge_dc = my_predbat.battery_rate_max_charge * rng.choice([1.0, 1.0, 1.5, 2.0])
    my_predbat.battery_rate_max_discharge = rng.uniform(0.5, 5) / 60.0
    my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge * rng.choice([1.0, 1.0, 0.5])
    my_predbat.battery_rate_min = rng.choice([0.0, 0.0, 0.05 / 60.0])
    my_predbat.charge_rate_now = my_predbat.battery_rate_max_charge * rng.choice([1.0, 0.5])
    my_predbat.discharge_rate_now = my_predbat.battery_rate_max_discharge * rng.choice([1.0, 0.5])
    my_predbat.battery_rate_max_scaling = rng.choice([1.0, round(rng.uniform(0.9, 1.0), 3)])
    my_predbat.battery_rate_max_scaling_discharge = rng.choice([1.0, round(rng.uniform(0.9, 1.0), 3)])
    my_predbat.charge_scaling10 = rng.choice([1.0, round(rng.uniform(0.8, 1.0), 3)])
    my_predbat.battery_loss = round(rng.uniform(0.9, 1.0), 3)
    my_predbat.battery_loss_discharge = round(rng.uniform(0.9, 1.0), 3)

    my_predbat.inverter_hybrid = rng.choice([True, False])
    my_predbat.inverter_loss = round(rng.uniform(0.8, 1.0), 3)
    my_predbat.inverter_limit = rng.uniform(1, 10) / 60.0
    my_predbat.export_limit = rng.uniform(0, 10) / 60.0
    my_predbat.pv_ac_limit = rng.choice([0.0, rng.uniform(1, 5) / 60.0])
    # A separate generator, seeded from a draw already made, so the main scenario stream is unchanged:
    # no limit in about a third of scenarios, otherwise one between 0.5 and 8 kW (#5490)
    site_rng = random.Random(int(my_predbat.inverter_limit * 1e9))
    my_predbat.site_import_limit = site_rng.choice([0.0, site_rng.uniform(0.5, 8) / 60.0, site_rng.uniform(0.5, 8) / 60.0])
    my_predbat.inverter_can_charge_during_export = rng.choice([True, False])
    # Derived from an existing draw rather than a new one, so the seeded scenario stream is
    # unchanged (see the inverter_freeze_export_discharge_rate note below). battery_loss's third
    # decimal is an even coin and is independent of everything the Feed-in First gate reads -
    # hybrid, inverter_can_charge_during_export, export_limit and set_export_freeze - so both
    # sides of the gate get exercised against every combination of those.
    my_predbat.inverter_support_feedin_first = (round(my_predbat.battery_loss * 1000) % 2) == 0
    # The Powerwall band-hold penalty (#6423), derived the same way so the seeded scenario stream is unchanged
    my_predbat.inverter_reserve_full_only_above_80 = (round(my_predbat.battery_loss_discharge * 1000) % 2) == 0

    my_predbat.set_charge_freeze = rng.choice([True, False])
    my_predbat.set_reserve_enable = rng.choice([True, False])
    my_predbat.set_export_freeze = rng.choice([True, False])
    my_predbat.set_export_freeze_only = rng.choice([True, False, False, False])
    # Exercise a non-zero value without consuming another RNG draw, preserving seeded scenarios.
    my_predbat.inverter_freeze_export_discharge_rate = (240.0 / MINUTE_WATT) if my_predbat.set_export_freeze else 0.0
    my_predbat.set_charge_window = rng.choice([True, True, False])
    my_predbat.set_export_window = rng.choice([True, True, False])
    my_predbat.set_discharge_during_charge = rng.choice([True, False])
    my_predbat.set_export_low_power = rng.choice([True, False])
    my_predbat.calculate_export_on_pv = rng.choice([True, False])

    # Random battery power curves (percent -> multiplier), sometimes empty
    if rng.random() < 0.5:
        my_predbat.battery_charge_power_curve = {percent: round(rng.uniform(0.05, 1.0), 2) for percent in range(rng.randint(90, 100), 101)}
    else:
        my_predbat.battery_charge_power_curve = {}
    if rng.random() < 0.5:
        my_predbat.battery_discharge_power_curve = {percent: round(rng.uniform(0.05, 1.0), 2) for percent in range(rng.randint(90, 100), 101)}
    else:
        my_predbat.battery_discharge_power_curve = {}
    my_predbat.apply_rate_grids()  # the engine reads the curves through the rate grids

    # Battery temperature model
    my_predbat.battery_temperature = rng.choice([20, 15, 8, 3, 0, -5])
    my_predbat.battery_temperature_prediction = {minute: max(my_predbat.battery_temperature - minute / (4 * 60.0), -10) for minute in range(0, my_predbat.forecast_minutes, 5)} if rng.random() < 0.5 else {}

    # Random rates in 30 minute blocks, occasional negative export/import rates
    for minute in range(0, my_predbat.forecast_minutes + my_predbat.minutes_now, 30):
        import_rate = round(rng.uniform(-5, 45), 2)
        export_rate = round(rng.uniform(0, 30), 2)
        for offset in range(30):
            my_predbat.rate_import[minute + offset] = import_rate
            my_predbat.rate_export[minute + offset] = export_rate
    my_predbat.rate_max = max(my_predbat.rate_import.values())
    my_predbat.rate_import_tariff_max = my_predbat.rate_max

    # Octopus intelligent adjusted slots and alerts
    my_predbat.io_adjusted = {}
    my_predbat.io_confirmed_credit = {}
    if rng.random() < 0.3:
        start = my_predbat.minutes_now + rng.randrange(0, my_predbat.forecast_minutes - 60, 5)
        for minute in range(start, start + 60):
            my_predbat.io_adjusted[minute] = True
        if rng.random() < 0.5:
            # A bird-in-hand credit over the dispatch, tapering per half hour as io_confirmed_credit_update() builds it
            my_predbat.io_confirmed_credit = {minute: 0.1 / (1 + (minute - start) // 30) for minute in range(start, start + 60)}
    my_predbat.all_active_keep = {}
    if rng.random() < 0.3:
        start = my_predbat.minutes_now + rng.randrange(0, my_predbat.forecast_minutes - 60, 5)
        for minute in range(start, start + 120):
            my_predbat.all_active_keep[minute] = rng.choice([20, 50, 100])
    # Derived entirely from the floor block above (same activation, same window, value transformed
    # from the already-drawn floor value) rather than new draws, so the seeded scenario stream for
    # everything after this point is unchanged - see the "derived from an existing draw" note above.
    my_predbat.all_active_keep_max = {}
    if my_predbat.all_active_keep:
        for minute, floor_value in my_predbat.all_active_keep.items():
            my_predbat.all_active_keep_max[minute] = 100 - floor_value

    # Carbon intensity
    my_predbat.carbon_enable = rng.random() < 0.3
    my_predbat.carbon_intensity = {minute: round(rng.uniform(0, 400), 1) for minute in range(0, my_predbat.forecast_minutes, 5)} if my_predbat.carbon_enable else {}
    my_predbat.carbon_today_sofar = round(rng.uniform(0, 2000), 1) if my_predbat.carbon_enable else 0

    # Cars
    my_predbat.num_cars = rng.choice([0, 0, 0, 1, 1, 2])
    my_predbat.car_charging_loss = round(rng.uniform(0.85, 1.0), 3)
    my_predbat.car_energy_reported_load = rng.choice([True, False])
    my_predbat.car_charging_from_battery = rng.choice([True, False])
    for car_n in range(my_predbat.num_cars):
        my_predbat.car_charging_soc[car_n] = round(rng.uniform(0, 30), 2)
        my_predbat.car_charging_limit[car_n] = round(rng.uniform(20, 80), 2)
        slots = []
        for _ in range(rng.randint(0, 3)):
            start = my_predbat.minutes_now + rng.randrange(0, my_predbat.forecast_minutes - 60, 30)
            length = rng.randrange(30, 4 * 60, 30)
            slots.append({"start": start, "end": start + length, "kwh": round(rng.uniform(1, 20), 2), "average": round(rng.uniform(5, 40), 2), "octopus": rng.choice([True, False])})
        my_predbat.car_charging_slots[car_n] = slots

    # iBoost
    my_predbat.iboost_enable = rng.random() < 0.4
    if my_predbat.iboost_enable:
        my_predbat.iboost_solar = rng.choice([True, False])
        my_predbat.iboost_solar_excess = rng.choice([True, False])
        my_predbat.iboost_charging = rng.choice([True, False])
        my_predbat.iboost_gas = rng.choice([True, False])
        my_predbat.iboost_gas_export = rng.choice([True, False])
        my_predbat.iboost_prevent_discharge = rng.choice([True, False])
        my_predbat.iboost_on_export = rng.choice([True, False])
        my_predbat.iboost_max_energy = round(rng.uniform(1, 20), 2)
        my_predbat.iboost_max_power = rng.uniform(1, 4) / 60.0
        my_predbat.iboost_min_power = rng.choice([0.0, rng.uniform(0, 1) / 60.0])
        my_predbat.iboost_min_soc = rng.choice([0, rng.randint(0, 100)])
        my_predbat.iboost_rate_threshold = rng.choice([9999, round(rng.uniform(0, 40), 2)])
        my_predbat.iboost_rate_threshold_export = rng.choice([9999, round(rng.uniform(0, 30), 2)])
        my_predbat.iboost_gas_scale = round(rng.uniform(0.5, 1.5), 2)
        my_predbat.iboost_today = round(rng.uniform(0, 5), 2)
        my_predbat.rate_gas = {minute: round(rng.uniform(2, 15), 2) for minute in range(0, my_predbat.forecast_minutes + my_predbat.minutes_now)} if rng.random() < 0.7 else {}
        if rng.random() < 0.5:
            plan = []
            for _ in range(rng.randint(1, 3)):
                start = my_predbat.minutes_now + rng.randrange(0, my_predbat.forecast_minutes - 60, 30)
                length = rng.randrange(30, 3 * 60, 30)
                plan.append({"start": start, "end": start + length, "kwh": round(rng.uniform(1, 10), 2)})
            my_predbat.iboost_plan = plan
        else:
            my_predbat.iboost_plan = []

    # Last, and from a generator of its own, so every configuration rng drew before is unchanged
    if cancel_rng is None:
        return None, None
    return apply_random_car_cancel(my_predbat, cancel_rng)


def set_car_cancel_switch(my_predbat, value):
    """Set the car slot cancellation switch the way the UI does"""
    my_predbat.expose_config(CAR_CANCEL_SWITCH, value, force=True)


def set_car_cancel_export_rate(my_predbat, value):
    """Set the car slot cancellation export rate threshold the way the UI does"""
    my_predbat.expose_config(CAR_CANCEL_EXPORT_RATE, value, force=True)


def apply_random_car_cancel(my_predbat, rng):
    """With probability 0.3 when there are cars, let exports cancel car slots in this scenario.

    Turns the switch on, picks the cars Predbat plans (and sometimes one a charger force-holds off), makes
    some slots Octopus dispatches over io_adjusted half hours - some with a confirmed-dispatch credit, some
    in a saving session - and sets rate_max_base apart from rate_max. Returns the car slot model and the
    cancel table the live plan would build for it, or (None, None) with the switch off.
    """
    enable = my_predbat.num_cars > 0 and rng.random() < 0.3
    set_car_cancel_switch(my_predbat, enable)
    set_car_cancel_export_rate(my_predbat, 0.0)
    my_predbat.car_charging_guest = {}
    if not enable:
        return None, None

    minutes_now = my_predbat.minutes_now
    num_cars = my_predbat.num_cars
    my_predbat.car_planned_by_predbat = {car_n for car_n in range(num_cars) if rng.random() < 0.7}
    my_predbat.car_force_hold_until = {}
    if rng.random() < 0.3:
        held = rng.randrange(num_cars)
        my_predbat.car_force_hold_until = {held: my_predbat.midnight_utc + timedelta(minutes=minutes_now + rng.randrange(5, 8 * 60, 5))}

    my_predbat.rate_max_base = rng.choice([my_predbat.rate_max, round(rng.uniform(20, 60), 2)])
    my_predbat.rate_import_saving_minutes = set()
    # Copies, so the scenario's own dicts are not edited in place
    my_predbat.io_adjusted = dict(my_predbat.io_adjusted)
    my_predbat.io_confirmed_credit = dict(my_predbat.io_confirmed_credit)
    for car_n in range(num_cars):
        for slot in my_predbat.car_charging_slots[car_n]:
            if rng.random() < 0.5:
                slot["octopus"] = True
            if rng.random() < 0.6:
                # A dispatch as the rate feed delivers it: io_adjusted over the slot rounded out to half hours
                start, end = round_out_to_period(slot["start"], slot["end"])
                credit = rng.choice([0.0, 0.0, 0.1])
                for minute in range(start, end):
                    my_predbat.io_adjusted[minute] = True
                    if credit:
                        my_predbat.io_confirmed_credit[minute] = credit
            if rng.random() < 0.15:
                start = slot["start"] // 30 * 30
                my_predbat.rate_import_saving_minutes.update(range(start, start + 30))
    # A few io_adjusted half hours that no slot covers
    for _ in range(rng.randint(0, 3)):
        start = minutes_now // 30 * 30 + rng.randrange(0, my_predbat.forecast_minutes, 30)
        for minute in range(start, start + 30):
            my_predbat.io_adjusted[minute] = True

    # A charge rate per car, so the buy-back floor sometimes lifts a cancelled slot's energy and sometimes does not
    my_predbat.car_charging_rate = [rng.choice([3.6, 7.4, 22.0]) for _ in range(num_cars)]
    # Sometimes an export rate threshold, which drops slots below it and sets the buy-back price. Drawn last, so the
    # draws above stay as they were for every seed
    set_car_cancel_export_rate(my_predbat, rng.choice([0.0, 0.0, round(rng.uniform(5, 40), 1)]))
    # Every car is cancellable but a guest's, so sometimes one car is a guest's. Drawn last, as the threshold is
    my_predbat.car_charging_guest = {rng.randrange(num_cars): "Fake"} if rng.random() < 0.3 else {}

    car_slots_model = my_predbat.car_charging_slots_model()
    return car_slots_model, build_car_cancel_table(my_predbat, car_slots_model, my_predbat.car_cancel_slots())


def cover_car_slots(rng, my_predbat, car_cancel, export_window, export_limits):
    """Add export windows over about half the cancellable slots: mostly target exports, which cancel, and some freezes, which do not.

    Edges are pulled either side of the slot so partial overlaps, touching ends and half-hour splits all
    turn up. Returns new lists; the ones passed in are not changed.
    """
    export_window = list(export_window)
    export_limits = list(export_limits)
    horizon_end = my_predbat.minutes_now + my_predbat.forecast_minutes
    for slot in car_cancel.slots:
        if rng.random() < 0.5:
            continue
        start = max(slot.start + rng.choice([-30, -5, 0, 0, 5, 25]), my_predbat.minutes_now)
        end = min(slot.end + rng.choice([-25, -5, 0, 0, 5, 30]), horizon_end)
        if end <= start:
            end = min(start + 5, horizon_end)
        if end <= start:
            continue
        export_window.append({"start": start, "end": end, "average": round(rng.uniform(0, 40), 2)})
        export_limits.append(unpack_export_limit(rng.choice([0.0, 0.0, round(rng.uniform(0, 98), 1), 99.0])))
    return export_window, export_limits


def make_step_data(my_predbat, rng=None, pv_kw=0.0, load_kw=0.0):
    """Build pv/load step dictionaries, random per slot when an rng is given"""
    pv_step = {}
    load_step = {}
    pv10_step = {}
    load10_step = {}
    for minute in range(0, my_predbat.forecast_minutes, 5):
        if rng:
            pv = round(rng.uniform(0, 0.4), 3) if rng.random() < 0.7 else 0.0
            load = round(rng.uniform(0, 0.5), 3)
            pv_step[minute] = pv
            load_step[minute] = load
            pv10_step[minute] = round(pv * rng.uniform(0.3, 1.0), 3)
            load10_step[minute] = round(load * rng.uniform(1.0, 1.2), 3)
        else:
            pv_step[minute] = pv_kw / 12.0
            load_step[minute] = load_kw / 12.0
            pv10_step[minute] = pv_kw / 24.0
            load10_step[minute] = load_kw / 12.0
    return pv_step, pv10_step, load_step, load10_step


def compare_results(name, python_result, kernel_result):
    """Compare the Python engine and kernel result tuples, returns True on failure"""
    failed = False
    for index, result_name in enumerate(RESULT_NAMES):
        python_value = python_result[index]
        kernel_value = kernel_result[index]
        tolerance = PARITY_TOLERANCE if result_name in UNROUNDED_RESULTS else ROUNDED_RESULT_TOLERANCE
        if abs(python_value - kernel_value) > tolerance:
            print("ERROR: Scenario {} mismatch on {}: python {} kernel {}".format(name, result_name, python_value, kernel_value))
            failed = True

    python_soc = python_result[11]
    kernel_soc = kernel_result[11]
    if sorted(python_soc.keys()) != sorted(kernel_soc.keys()):
        print("ERROR: Scenario {} predict_soc keys mismatch: python {} kernel {} entries".format(name, len(python_soc), len(kernel_soc)))
        failed = True
    else:
        for minute in python_soc:
            if abs(python_soc[minute] - kernel_soc[minute]) > PARITY_TOLERANCE:
                print("ERROR: Scenario {} predict_soc mismatch at minute {}: python {} kernel {}".format(name, minute, python_soc[minute], kernel_soc[minute]))
                failed = True
                break

    for index, item_name in [(12, "car_charging_soc_next"), (13, "iboost_next"), (14, "iboost_running"), (15, "iboost_running_solar"), (16, "iboost_running_full")]:
        if python_result[index] != kernel_result[index]:
            print("ERROR: Scenario {} mismatch on {}: python {} kernel {}".format(name, item_name, python_result[index], kernel_result[index]))
            failed = True
    return failed


def dual_run(name, my_predbat, pv_step, pv10_step, load_step, load10_step, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, pv90_step=None, load90_step=None, car_charging_slots=None, car_cancel=None):
    """Run one scenario through both engines and compare, returns True on failure

    car_charging_slots and car_cancel are handed to the Prediction as the live plan hands them over:
    the car slot model and the cancel table built from it (see apply_random_car_cancel).
    """
    # The cases and the fuzzer both express an export limit as the packed percentage the encoding
    # used to be. Normalise once here so both stay readable. Values the fuzzer draws in (99, 100)
    # become a 99% target: that interval used to decode as neither a freeze nor a target and left
    # the window inert (GH#4914), a state the mode field cannot represent, so the fuzzer now
    # explores the real boundary instead of the dead one.
    export_limits = [unpack_export_limit(limit) for limit in export_limits]
    # Python engine first (kernel disabled so run_prediction cannot dispatch)
    my_predbat.prediction_kernel_enable = False
    prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step, car_charging_slots=car_charging_slots, car_cancel=car_cancel)
    # export_floor=False: the pv10 export floor is applied before dispatch, not in the hot loop these compare
    python_result = prediction.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save=None, cache=False, export_floor=False)

    # Kernel run on the identical Prediction state
    prediction.kernel_handle = create_kernel_context(prediction)
    if not prediction.kernel_handle:
        print("ERROR: Scenario {} kernel context creation failed".format(name))
        return True
    kernel_result = run_prediction_kernel(prediction, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, 5, False)
    if kernel_result is None:
        print("ERROR: Scenario {} kernel run failed".format(name))
        return True

    failed = compare_results(name, python_result, kernel_result)

    # Also check the run_prediction dispatch glue path picks the kernel and agrees
    prediction.prediction_kernel_enable = True
    dispatch_result = prediction.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save=None, cache=False, export_floor=False)
    failed |= compare_results(name + "_dispatch", kernel_result, dispatch_result)

    if car_cancel is not None:
        # The live plan runs its fan-outs through pk_run_batch, which reads the cancel table from the same context
        batched = prediction_kernel.run_prediction_kernel_batch(prediction, [prediction_kernel.BatchJob(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, 5)])
        if batched is None or batched[0][0] is None:
            print("ERROR: Scenario {} kernel batch run failed".format(name))
            return True
        for field, result_name in enumerate(RESULT_NAMES):
            if batched[0][0][field] != kernel_result[field]:
                print("ERROR: Scenario {} batch differs on {}: batch {} single {}".format(name, result_name, batched[0][0][field], kernel_result[field]))
                failed = True
    return failed


def run_marshalling_tests():
    """Check the ctypes buffer helpers, returns True on failure.

    double_array/int32_array build their buffers with from_buffer, which returns a view over an
    array.array rather than a copy. If ctypes did not keep the backing object alive the kernel would
    read freed memory - silently, and only sometimes - so that guarantee is asserted here rather than
    assumed, along with the values surviving the round trip.
    """
    print("**** Running kernel marshalling tests ****")
    failed = False

    # The typecode chosen for the backing array must match the ctypes element exactly. from_buffer
    # only checks the buffer is large enough, so a wider backing type is accepted and then read as
    # interleaved garbage - a silent corruption rather than an exception.
    for name, typecode, ctype in (("DOUBLE_TYPECODE", prediction_kernel.DOUBLE_TYPECODE, ctypes.c_double), ("INT32_TYPECODE", prediction_kernel.INT32_TYPECODE, ctypes.c_int32)):
        if typecode is not None and array.array(typecode).itemsize != ctypes.sizeof(ctype):
            print("ERROR: {} is '{}' with itemsize {} but the ctypes element is {} bytes".format(name, typecode, array.array(typecode).itemsize, ctypes.sizeof(ctype)))
            failed = True

    for name, builder, values, typecode in (("double_array", prediction_kernel.double_array, [0.0, -1.5, 3.25, 1e6], prediction_kernel.DOUBLE_TYPECODE), ("int32_array", prediction_kernel.int32_array, [0, -7, 42, 100000], prediction_kernel.INT32_TYPECODE)):
        # Build from a temporary so the source list/array is unreferenced by the time it is read
        buffer = builder(list(values))
        gc.collect()
        got = [buffer[i] for i in range(len(values))]
        if got != values:
            print("ERROR: {} round trip expected {} but got {}".format(name, values, got))
            failed = True
        # Only the from_buffer path holds a view that needs its backing kept alive; the fallback
        # copies the values, so it has nothing to retain and is safe without _objects. Truthiness
        # rather than "is not None": an empty _objects would mean nothing is retained, which is just
        # as unsafe as the attribute being absent.
        if typecode is not None and not getattr(buffer, "_objects", None):
            print("ERROR: {} did not retain its backing buffer - the kernel could read freed memory".format(name))
            failed = True

        empty = builder([])
        if len(empty) != 0:
            print("ERROR: {}([]) should be empty, got length {}".format(name, len(empty)))
            failed = True

    # pk_run_batch's binding used to be missing its trailing n_threads entry in argtypes. That bug is invisible
    # to the batch parity test: ctypes silently accepts more call arguments than argtypes declares, and
    # a garbage thread count only changes how pk_run_batch splits work across threads - the results are
    # thread-count-independent by design. Only asserting the binding itself catches a regression here.
    if prediction_kernel.KERNEL_HAS_BATCH:
        expected_argtypes = (ctypes.c_int64, ctypes.POINTER(prediction_kernel.PkBatchJob), ctypes.c_int32, ctypes.POINTER(prediction_kernel.PkBatchResult), ctypes.c_int32)
        actual_argtypes = tuple(prediction_kernel.KERNEL_LIB.pk_run_batch.argtypes)
        if actual_argtypes != expected_argtypes:
            print("ERROR: pk_run_batch.argtypes is {} but the C++ signature (handle, jobs, n_jobs, results, n_threads) needs {}".format(actual_argtypes, expected_argtypes))
            failed = True
    else:
        print("SKIP: pk_run_batch argtypes check - kernel does not expose pk_run_batch")

    if not failed:
        print("PASS")
    return failed


def crossing_rate_grid(discharge):
    """A learned-style rate grid whose taper moves with temperature: 10..20 C, the taper starting 4% earlier per degree colder."""
    rows = []
    for degree in range(10, 21):
        knee = 50 + 4 * (degree - 10)
        if discharge:
            rows.append([0.4 if percent < 100 - knee else 1.0 for percent in range(101)])
        else:
            rows.append([1.0 if percent < knee else 0.35 for percent in range(101)])
    return {"temp_low": 10, "rows": rows, "zero_row": rows[-1]}


def run_edge_case_tests(my_predbat):
    """Deterministic scenarios pinning each kernel branch, returns True on failure"""
    failed = False
    minutes_now = my_predbat.minutes_now
    forecast_minutes = my_predbat.forecast_minutes
    full_window = [{"start": minutes_now, "end": minutes_now + forecast_minutes, "average": 10}]
    half_window = [{"start": minutes_now, "end": minutes_now + forecast_minutes // 2, "average": 10}]

    cases = [
        # name, config overrides, charge_limit, charge_window, export_window, export_limits, pv_kw, load_kw, end_record
        ("idle", {}, [], [], [], [], 0, 0, forecast_minutes),
        ("load_only", {}, [], [], [], [], 0, 1.0, forecast_minutes),
        ("pv_only", {}, [], [], [], [], 2.0, 0, forecast_minutes),
        ("pv_load_battery", {"soc_kw": 50.0}, [], [], [], [], 2.0, 1.0, forecast_minutes),
        ("charge_full", {}, [100.0], full_window, [], [], 0, 0.5, forecast_minutes),
        # Learned rate grids with a forecast that cools through their rows, so each step must pick its own curve row
        (
            "rate_grid_charge_cooling",
            {
                "battery_charge_rate_grid": crossing_rate_grid(False),
                "battery_discharge_rate_grid": crossing_rate_grid(True),
                "battery_temperature": 21,
                "battery_temperature_prediction": {minute: 21 - minute / 180.0 for minute in range(0, forecast_minutes, 5)},
            },
            [100.0],
            full_window,
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
        (
            "rate_grid_export_cooling",
            {
                "soc_kw": 100.0,
                "battery_charge_rate_grid": crossing_rate_grid(False),
                "battery_discharge_rate_grid": crossing_rate_grid(True),
                "battery_temperature": 21,
                "battery_temperature_prediction": {minute: 21 - minute / 180.0 for minute in range(0, forecast_minutes, 5)},
            },
            [],
            [],
            half_window,
            [0.0],
            0,
            0.5,
            forecast_minutes,
        ),
        ("charge_freeze", {"soc_kw": 50.0, "reserve": 4.0, "set_charge_freeze": True}, [4.0], full_window, [], [], 1.0, 0.5, forecast_minutes),
        ("charge_hybrid_pv", {"inverter_hybrid": True, "battery_rate_max_charge_dc": 2 / 60.0}, [100.0], full_window, [], [], 3.0, 0.5, forecast_minutes),
        # A manual cold cap stays absolute on a hybrid's DC path above the rated rate (entry 102 of the curve row)
        (
            "rate_grid_hybrid_dc_cold_cap",
            {"inverter_hybrid": True, "battery_rate_max_charge_dc": 6 / 60.0, "battery_temperature_charge_curve": {5: 0.02, 20: 1.0}, "battery_temperature": 5, "battery_temperature_prediction": {}},
            [100.0],
            full_window,
            [],
            [],
            5.0,
            0.5,
            forecast_minutes,
        ),
        ("export_full", {"soc_kw": 100.0}, [], [], half_window, [0.0], 0, 0.5, forecast_minutes),
        ("export_freeze", {"soc_kw": 100.0, "set_export_freeze": True}, [], [], half_window, [99.0], 1.0, 0.5, forecast_minutes),
        ("export_low_power", {"soc_kw": 100.0, "set_export_low_power": True}, [], [], half_window, [49.5], 0, 0.5, forecast_minutes),
        ("export_limited", {"soc_kw": 100.0, "export_limit": 0.5 / 60.0, "battery_rate_max_export": 2 / 60.0}, [], [], half_window, [0.0], 2.0, 0.2, forecast_minutes),
        ("export_no_charge_during", {"soc_kw": 100.0, "inverter_can_charge_during_export": False, "export_limit": 0.5 / 60.0}, [], [], half_window, [0.0], 3.0, 0.2, forecast_minutes),
        # Freeze Export with PV well past the export limit, either side of the Feed-in First gate:
        # one recaptures the overflow into the battery, the other clips it.
        ("export_freeze_feedin_first", {"soc_kw": 20.0, "set_export_freeze": True, "inverter_support_feedin_first": True, "export_limit": 0.5 / 60.0}, [], [], half_window, [99.0], 3.0, 0.2, forecast_minutes),
        ("export_freeze_no_feedin_first", {"soc_kw": 20.0, "set_export_freeze": True, "inverter_support_feedin_first": False, "export_limit": 0.5 / 60.0}, [], [], half_window, [99.0], 3.0, 0.2, forecast_minutes),
        (
            "export_freeze_feedin_first_hybrid",
            {"soc_kw": 20.0, "set_export_freeze": True, "inverter_support_feedin_first": True, "inverter_hybrid": True, "inverter_loss": 0.9, "battery_rate_max_charge_dc": 4 / 60.0, "export_limit": 0.5 / 60.0},
            [],
            [],
            half_window,
            [99.0],
            3.0,
            0.2,
            forecast_minutes,
        ),
        ("intersecting_windows", {"soc_kw": 50.0}, [100.0], full_window, half_window, [0.0], 1.0, 0.5, forecast_minutes),
        ("pv_ac_limit_clip", {"pv_ac_limit": 1 / 60.0}, [], [], [], [], 3.0, 0.2, forecast_minutes),
        ("site_import_limit_charge", {"soc_kw": 5.0, "site_import_limit": 1.5 / 60.0}, [100.0], full_window, [], [], 1.0, 0.5, forecast_minutes),
        ("site_import_limit_house_over", {"soc_kw": 5.0, "site_import_limit": 0.5 / 60.0}, [100.0], full_window, [], [], 1.0, 0.2, forecast_minutes),
        ("site_import_limit_hybrid", {"soc_kw": 5.0, "site_import_limit": 1.0 / 60.0, "inverter_hybrid": True, "inverter_loss": 0.95}, [100.0], full_window, [], [], 0.5, 2.0, forecast_minutes),
        # Hybrid at its inverter limit: PV the clamp would move to the AC side beyond what the inverter passes stays in the battery
        (
            "site_import_limit_hybrid_inverter_cap",
            {"soc_kw": 5.0, "site_import_limit": 1.0 / 60.0, "inverter_hybrid": True, "inverter_limit": 2.0 / 60.0, "battery_rate_max_charge": 6.0 / 60.0, "battery_rate_max_charge_dc": 6.0 / 60.0},
            [100.0],
            full_window,
            [],
            [],
            6.0,
            4.0,
            forecast_minutes,
        ),
        ("small_inverter", {"soc_kw": 50.0, "inverter_limit": 0.5 / 60.0}, [], [], [], [], 2.0, 2.0, forecast_minutes),
        ("keep_metric", {"best_soc_keep": 10.0, "best_soc_keep_weight": 0.5, "soc_kw": 5.0}, [], [], [], [], 0, 1.0, forecast_minutes),
        ("end_record_zero", {"soc_kw": 20.0}, [], [], [], [], 1.0, 1.0, 0),
        ("end_record_half", {"soc_kw": 20.0}, [], [], [], [], 1.0, 1.0, forecast_minutes // 2),
        ("misaligned_window", {"soc_kw": 50.0}, [100.0], [{"start": minutes_now + 3, "end": minutes_now + 63, "average": 10}], [], [], 0, 0.5, forecast_minutes),
        ("no_discharge_during_charge", {"soc_kw": 50.0, "set_discharge_during_charge": False}, [50.0], half_window, [], [], 0, 1.0, forecast_minutes),
        ("cold_battery", {"battery_temperature": 2, "soc_kw": 20.0}, [100.0], half_window, [], [], 1.0, 1.0, forecast_minutes),
        ("carbon", {"carbon_enable": True, "carbon_intensity": {minute: 100 + (minute % 60) for minute in range(0, forecast_minutes, 5)}, "carbon_today_sofar": 500.0, "soc_kw": 20.0}, [], [], [], [], 1.0, 1.0, forecast_minutes),
        (
            "car_charging",
            {
                "num_cars": 1,
                "car_charging_slots": [[{"start": minutes_now + 60, "end": minutes_now + 240, "kwh": 21.0, "average": 30, "octopus": True}], [], [], []],
                "car_charging_soc": [10, 0, 0, 0],
                "car_charging_limit": [50, 100, 100, 100],
                "car_charging_loss": 0.9,
                "soc_kw": 30.0,
            },
            [],
            [],
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
        (
            "car_not_reported",
            {"num_cars": 1, "car_energy_reported_load": False, "car_charging_slots": [[{"start": minutes_now, "end": minutes_now + 300, "kwh": 15.0, "average": 0, "octopus": False}], [], [], []], "car_charging_soc": [0, 0, 0, 0], "soc_kw": 50.0},
            [],
            [],
            [],
            [],
            2.0,
            0.5,
            forecast_minutes,
        ),
        (
            "car_no_charge_from_battery",
            {"num_cars": 1, "car_charging_from_battery": False, "car_charging_slots": [[{"start": minutes_now, "end": minutes_now + 300, "kwh": 15.0, "average": 0, "octopus": False}], [], [], []], "car_charging_soc": [0, 0, 0, 0], "soc_kw": 50.0},
            [],
            [],
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
        (
            "iboost_charging",
            {
                "iboost_enable": True,
                "iboost_charging": True,
                "iboost_max_energy": 5.0,
                "iboost_max_power": 3.0 / 60.0,
                "iboost_min_power": 0.0,
                "iboost_min_soc": 0,
                "iboost_rate_threshold": 9999,
                "iboost_rate_threshold_export": 9999,
                "iboost_today": 0.5,
                "iboost_plan": [],
            },
            [100.0],
            half_window,
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
        (
            "iboost_solar",
            {
                "iboost_enable": True,
                "iboost_solar": True,
                "iboost_solar_excess": False,
                "iboost_max_energy": 8.0,
                "iboost_max_power": 2.0 / 60.0,
                "iboost_min_power": 0.1 / 60.0,
                "iboost_min_soc": 10,
                "iboost_rate_threshold": 9999,
                "iboost_rate_threshold_export": 9999,
                "iboost_today": 0.0,
                "iboost_plan": [],
                "soc_kw": 50.0,
            },
            [],
            [],
            [],
            [],
            3.0,
            0.5,
            forecast_minutes,
        ),
        (
            "iboost_solar_excess",
            {
                "iboost_enable": True,
                "iboost_solar": True,
                "iboost_solar_excess": True,
                "iboost_max_energy": 8.0,
                "iboost_max_power": 2.0 / 60.0,
                "iboost_min_power": 0.1 / 60.0,
                "iboost_min_soc": 0,
                "iboost_rate_threshold": 9999,
                "iboost_rate_threshold_export": 9999,
                "iboost_today": 0.0,
                "iboost_plan": [],
                "soc_kw": 100.0,
            },
            [],
            [],
            [],
            [],
            3.0,
            0.2,
            forecast_minutes,
        ),
        (
            "iboost_gas",
            {
                "iboost_enable": True,
                "iboost_charging": True,
                "iboost_gas": True,
                "iboost_gas_scale": 1.1,
                "rate_gas": {minute: 7.0 for minute in range(forecast_minutes + minutes_now)},
                "iboost_max_energy": 5.0,
                "iboost_max_power": 3.0 / 60.0,
                "iboost_min_power": 0.0,
                "iboost_min_soc": 0,
                "iboost_rate_threshold": 9999,
                "iboost_rate_threshold_export": 9999,
                "iboost_today": 0.0,
                "iboost_plan": [],
            },
            [100.0],
            half_window,
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
        (
            "iboost_plan",
            {
                "iboost_enable": True,
                "iboost_plan": [{"start": minutes_now + 60, "end": minutes_now + 180, "kwh": 4.0}],
                "iboost_max_energy": 5.0,
                "iboost_max_power": 3.0 / 60.0,
                "iboost_min_power": 0.0,
                "iboost_min_soc": 0,
                "iboost_rate_threshold": 9999,
                "iboost_rate_threshold_export": 9999,
                "iboost_today": 0.0,
            },
            [],
            [],
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
    ]

    # An Intelligent dispatch assumed gone in PV10: the car keeps charging at the slot rate but no longer
    # holds the battery, and joins the grid balance after the battery has acted. Kept last because some
    # overrides persist into later cases: reset_inverter() removes the car (num_cars 0, slots cleared) at
    # the start of every case, including the pv90 block below, but car_charging_loss and
    # car_charging_limit_model stay set, harmless without a car. io_adjusted is cleared after the loop.
    dispatch_car = {
        "num_cars": 1,
        "car_charging_from_battery": False,
        "car_charging_slots": [[{"start": minutes_now, "end": minutes_now + 300, "kwh": 15.0, "average": 5, "octopus": True}], [], [], []],
        "car_charging_soc": [0, 0, 0, 0],
        "car_charging_limit": [100, 100, 100, 100],
        "car_charging_limit_model": None,
        "car_charging_loss": 0.9,
        "soc_kw": 50.0,
        "io_adjusted": {minute: 1 for minute in range(minutes_now, minutes_now + 300)},
        "rate_max": 40.0,
        "rate_import_tariff_max": 40.0,
    }
    cases += [
        ("car_dispatch_gone", dict(dispatch_car, car_energy_reported_load=True), [], [], [], [], 0, 0.5, forecast_minutes),
        ("car_dispatch_gone_pv_surplus", dict(dispatch_car, car_energy_reported_load=True), [], [], [], [], 3.0, 0.5, forecast_minutes),
        ("car_dispatch_gone_charging", dict(dispatch_car, car_energy_reported_load=True), [100.0], half_window, [], [], 0, 0.5, forecast_minutes),
        ("car_dispatch_gone_not_reported", dict(dispatch_car, car_energy_reported_load=False), [], [], [], [], 1.0, 0.5, forecast_minutes),
        # A confirmed dispatch run: a charge window storing energy in it earns the bird-in-hand credit, also as it hits the limit
        (
            "car_dispatch_confirmed_credit",
            dict(dispatch_car, car_energy_reported_load=True, soc_kw=40.0, io_confirmed_credit={minute: 0.1 / (1 + (minute - minutes_now) // 30) for minute in range(minutes_now, minutes_now + 300)}),
            [100.0],
            half_window,
            [],
            [],
            0,
            0.5,
            forecast_minutes,
        ),
    ]

    # A Powerwall hold in the 81-96% band charges its grid top-up losses to metric_keep (#6423): a charge hold, a
    # freeze charge, and the same hold with the flag off, which must add nothing
    band_hold = {"soc_kw": 93.0, "set_reserve_enable": True, "inverter_reserve_full_only_above_80": True, "inverter_loss": 0.96, "battery_loss": 0.95, "battery_loss_discharge": 0.95}
    cases += [
        ("band_hold_93", band_hold, [93.0], full_window, [], [], 0, 0.5, forecast_minutes),
        ("band_hold_93_pv", band_hold, [93.0], full_window, [], [], 1.0, 0.5, forecast_minutes),
        ("band_hold_freeze", dict(band_hold, soc_kw=90.0, set_charge_freeze=True, reserve=90.0, reserve_percent=90), [90.0], half_window, [], [], 0, 0.5, forecast_minutes),
        ("band_hold_flag_off", dict(band_hold, inverter_reserve_full_only_above_80=False), [93.0], full_window, [], [], 0, 0.5, forecast_minutes),
    ]

    for name, overrides, charge_limit, charge_window, export_window, export_limits, pv_kw, load_kw, end_record in cases:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.io_confirmed_credit = {}
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        for key, value in overrides.items():
            setattr(my_predbat, key, value)
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=pv_kw, load_kw=load_kw)
        for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10):
            failed |= dual_run(
                "{}_scenario_{}".format(name, pv_scenario),
                my_predbat,
                pv_step,
                pv10_step,
                load_step,
                load10_step,
                charge_limit[:],
                [dict(window) for window in charge_window],
                [dict(window) for window in export_window],
                export_limits[:],
                pv_scenario,
                end_record,
            )
    my_predbat.io_adjusted = {}
    my_predbat.io_confirmed_credit = {}

    # pv90: the kernel must select the p90 arrays, skip the pv10 charge de-rate, and skip the
    # io_adjusted worst-case import rate. Distinct series per scenario so a wrong selection shows up.
    #
    # Two profiles are needed because the three pv90-specific behaviours are not all observable in one:
    #  - "charge" is PV-rich with a charge window, so it pins the array selection (export volume differs
    #    per scenario) and the pv10 charge de-rate (final_soc differs), but every scenario ends up
    #    exporting, which makes import_rate - and therefore the io_adjusted substitution - unobservable.
    #  - "import" is load-dominated with an empty battery, so all three scenarios import and the
    #    io_adjusted worst-case rate substitution moves the metric. load90 must stay above pv90 here
    #    (load_kw > 4 * pv_kw, given the *0.5 / *2.0 p90 derivation below) or pv90 would export too.
    pv90_cases = [
        # name, pv_kw, load_kw, charge_limit, charge_window
        ("pv90_charge", 2.0, 0.5, [100.0], [{"start": minutes_now, "end": minutes_now + 120, "average": 5.0}]),
        ("pv90_import", 0.5, 3.0, [], []),
    ]
    for case_name, pv_kw, load_kw, charge_limit, charge_window in pv90_cases:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=pv_kw, load_kw=load_kw)
        pv90_step = {minute: value * 2.0 for minute, value in pv_step.items()}
        load90_step = {minute: value * 0.5 for minute, value in load_step.items()}
        my_predbat.charge_scaling10 = 0.5
        my_predbat.io_adjusted = {minute: 1 for minute in range(0, my_predbat.forecast_minutes + my_predbat.minutes_now)}
        # reset_rates leaves rate_max equal to the flat import rate, which would make the pv10 worst-case
        # substitution (import_rate = the tariff max) a no-op and hide a kernel that wrongly applied it to pv90.
        # A tariff max below the slot's own rate checks both engines keep the slot's rate as the floor (#5163).
        my_predbat.rate_max = 50.0
        for tariff_max, scenario in [(50.0, PV_SCENARIO_NOMINAL), (50.0, PV_SCENARIO_PV10), (50.0, PV_SCENARIO_PV90), (5.0, PV_SCENARIO_PV10)]:
            my_predbat.rate_import_tariff_max = tariff_max
            failed |= dual_run(
                "{}_scenario_{}_tariff_max_{}".format(case_name, scenario, tariff_max),
                my_predbat,
                pv_step,
                pv10_step,
                load_step,
                load10_step,
                charge_limit[:],
                [dict(window) for window in charge_window],
                [],
                [],
                scenario,
                my_predbat.forecast_minutes,
                pv90_step=pv90_step,
                load90_step=load90_step,
            )
        my_predbat.io_adjusted = {}

    failed |= run_car_cancel_edge_case_tests(my_predbat)
    failed |= run_net_settlement_semantic_tests(my_predbat)
    failed |= run_net_settlement_window_size_tests(my_predbat)
    failed |= run_net_settlement_today_cost_tests(my_predbat)
    failed |= run_net_settlement_edge_tests(my_predbat)
    return failed


def car_cancel_dispatch(rate_import, io_adjusted, start, end, rate=7.0):
    """Make start to end (rounded out to half hours) an Intelligent dispatch: off-peak and io_adjusted, as the rate feed delivers it"""
    first, last = round_out_to_period(start, end)
    for minute in range(first, last):
        rate_import[minute] = rate
        io_adjusted[minute] = True


def car_cancel_edge_cases(my_predbat):
    """The deterministic car slot cancellation cases: name, config overrides, charge limits and windows, export windows and limits, PV scenarios.

    The fixture clock is 12:00, so 18:00 (1080) is outside the fixed 23:30-05:30 Intelligent Go window,
    where a cancelled dispatch reverts to peak, and 00:00 (1440) is inside it, where it keeps its rate.
    """
    minutes_now = my_predbat.minutes_now
    horizon = minutes_now + my_predbat.forecast_minutes
    base = {
        "num_cars": 1,
        "car_charging_soc": [10.0, 0, 0, 0],
        "car_charging_limit": [100.0, 100.0, 100.0, 100.0],
        "car_charging_loss": 0.9,
        "car_energy_reported_load": True,
        "car_charging_from_battery": False,
        "car_charging_now_slots": [[], [], [], []],
        "car_planned_by_predbat": {0},
        "car_charging_guest": {},
        "car_force_hold_until": {},
        "rate_import_saving_minutes": set(),
        "rate_max_base": 30.0,
        "car_charging_rate": [7.4, 7.4, 7.4, 7.4],
        "rate_max": 40.0,
        "rate_import_tariff_max": 40.0,
        "soc_kw": 50.0,
    }
    nominal_pv10 = (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10)

    def dispatches(spans):
        """Fresh rate_import and io_adjusted dicts with each (start, end) in spans a dispatch"""
        rate_import = {minute: 10.0 for minute in range(horizon)}
        io_adjusted = {}
        for start, end in spans:
            car_cancel_dispatch(rate_import, io_adjusted, start, end)
        return {"rate_import": rate_import, "io_adjusted": io_adjusted}

    def car(start, end, kwh, octopus=True):
        """One car slot at 7p"""
        return {"start": start, "end": end, "kwh": kwh, "average": 7.0, "octopus": octopus}

    # The car is 10 kWh from full and three slots would buy 14 kWh each: the two cancelled ones are charged
    # the buy-back on the room left (capped across both by the running total), and the one between them
    # still charges, because a cancelled slot leaves the car's room alone
    penalty = dict(base, car_charging_soc=[40.0, 0, 0, 0], car_charging_limit=[50.0, 100, 100, 100], car_charging_slots=[[car(1080, 1140, 14.0, False), car(1200, 1260, 4.0, False), car(1300, 1330, 14.0, False)], [], [], []])
    # Cancelled dispatches at 18:00 (reverts, and banks no confirmed credit for the charge window storing in
    # it), at 21:00 in a saving session (keeps its own rate) and at 00:00 in the fixed window (keeps 7p);
    # the one at 19:00 is not exported over and keeps both its rate and the credit for its charge window
    revert_spans = [(1080, 1110), (1140, 1170), (1260, 1290), (1440, 1470)]
    revert = dict(
        base,
        car_charging_slots=[[car(start, end, 7.0) for start, end in revert_spans], [], [], []],
        io_confirmed_credit={minute: 0.1 for minute in range(1080, 1170)},
        rate_import_saving_minutes=set(range(1260, 1290)),
        **dispatches(revert_spans),
    )
    # Two dispatches share the 19:00 half hour: cancelling one keeps 7p for the half hour, cancelling both reverts it
    split = dict(base, car_charging_slots=[[car(1140, 1145, 1.0), car(1145, 1170, 5.0)], [], [], []], **dispatches([(1140, 1170)]))
    # A charger is holding the car off until 20:00, so its 18:00 dispatch is cancelled with no export at all
    forced = dict(
        base,
        car_planned_by_predbat=set(),
        car_force_hold_until={0: my_predbat.midnight_utc + timedelta(minutes=1200)},
        car_charging_slots=[[car(1080, 1140, 7.0), car(1260, 1320, 7.0)], [], [], []],
        **dispatches([(1080, 1140), (1260, 1320)]),
    )
    # In pv10 the cancelled 18:00 dispatch reverts to rate_max_base and is no longer a dispatch that can go
    # away, while the 19:00 one it is not cancelled with is assumed gone and pays the tariff maximum
    pv10 = dict(base, car_charging_slots=[[car(1080, 1140, 7.0), car(1140, 1200, 7.0)], [], [], []], **dispatches([(1080, 1200)]))
    # Small slots: a 0.4 kWh half hour and a 10-minute 0.1 kWh fragment, both charged the floor at 7.4 kW, and a
    # car 0.2 kWh from full whose floor the room left caps
    floor = dict(base, car_charging_slots=[[car(1080, 1110, 0.4, False), car(1200, 1210, 0.1, False)], [], [], []])
    floor_full = dict(floor, car_charging_soc=[49.8, 0, 0, 0], car_charging_limit=[50.0, 100, 100, 100])
    target = [0.0]
    return [
        ("car_cancel_penalty", penalty, [], [], [{"start": 1080, "end": 1140}, {"start": 1300, "end": 1330}], [0.0, 0.0], nominal_pv10),
        (
            "car_cancel_revert",
            revert,
            [100.0, 100.0],
            [{"start": 1095, "end": 1110, "average": 7.0}, {"start": 1150, "end": 1170, "average": 7.0}],
            [{"start": 1080, "end": 1095}, {"start": 1260, "end": 1290}, {"start": 1440, "end": 1470}],
            [0.0, 0.0, 0.0],
            nominal_pv10,
        ),
        ("car_cancel_split_half_hour_one", split, [], [], [{"start": 1140, "end": 1145}], target, nominal_pv10),
        ("car_cancel_split_half_hour_both", split, [], [], [{"start": 1140, "end": 1170}], target, nominal_pv10),
        ("car_cancel_forced", forced, [], [], [], [], nominal_pv10),
        ("car_cancel_floor", floor, [], [], [{"start": 1105, "end": 1110}, {"start": 1205, "end": 1210}], [0.0, 0.0], nominal_pv10),
        ("car_cancel_floor_car_full", floor_full, [], [], [{"start": 1080, "end": 1110}], target, nominal_pv10),
        ("car_cancel_pv10", pv10, [], [], [{"start": 1080, "end": 1110}], target, (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90)),
        ("car_cancel_pv10_not_reported", dict(pv10, car_energy_reported_load=False), [], [], [{"start": 1080, "end": 1110}], target, (PV_SCENARIO_PV10,)),
    ]


def run_car_cancel_edge_case_tests(my_predbat):
    """Deterministic car slot cancellation scenarios through both engines, returns True on failure.

    Each case also checks the Python engine scores it differently with the cancel table than without, so a
    case that stopped cancelling anything could not pass by comparing two runs of the unchanged engine.
    """
    failed = False
    for name, overrides, charge_limit, charge_window, export_window, export_limits, scenarios in car_cancel_edge_cases(my_predbat):
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.io_confirmed_credit = {}
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        for key, value in overrides.items():
            setattr(my_predbat, key, copy.deepcopy(value))
        set_car_cancel_switch(my_predbat, True)
        set_car_cancel_export_rate(my_predbat, 0.0)
        car_slots_model = my_predbat.car_charging_slots_model()
        car_cancel = build_car_cancel_table(my_predbat, car_slots_model, my_predbat.car_cancel_slots())
        if car_cancel is None:
            print("ERROR: Scenario {} built no cancel table".format(name))
            failed = True
            continue
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=0.0, load_kw=0.5)
        for pv_scenario in scenarios:
            case = "{}_scenario_{}".format(name, pv_scenario)
            failed |= dual_run(
                case,
                my_predbat,
                pv_step,
                pv10_step,
                load_step,
                load10_step,
                charge_limit[:],
                [dict(window) for window in charge_window],
                [dict(window) for window in export_window],
                export_limits[:],
                pv_scenario,
                my_predbat.forecast_minutes,
                car_charging_slots=car_slots_model,
                car_cancel=car_cancel,
            )
            limits = [unpack_export_limit(limit) for limit in export_limits]
            my_predbat.prediction_kernel_enable = False
            results = []
            for table in (car_cancel, None):
                prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step, car_charging_slots=car_slots_model, car_cancel=table)
                results.append(prediction.run_prediction(charge_limit[:], [dict(window) for window in charge_window], [dict(window) for window in export_window], limits, pv_scenario, my_predbat.forecast_minutes, cache=False, export_floor=False))
            if results[0][8] == results[1][8]:
                print("ERROR: Scenario {} cancels nothing: metric_keep {} with the table and without".format(case, results[0][8]))
                failed = True
    set_car_cancel_switch(my_predbat, False)
    set_car_cancel_export_rate(my_predbat, 0.0)
    my_predbat.io_adjusted = {}
    my_predbat.io_confirmed_credit = {}
    return failed


def run_cancel_context_tests():
    """set_cancel_context hands a matching cancel table to the kernel and refuses a mismatched one, returns True on failure"""
    failed = False
    n_steps = 4
    slots = [CancelSlot(0, 0, 10, 20, False), CancelSlot(0, 1, 30, 40, True)]

    def table(table_steps, slot_flat):
        """A two-slot table with the given horizon and slot lookup"""
        return CarCancelTable(slots, 0b10, table_steps, slot_flat, [0b01, 0, 0b11, 0], [0, 1, 0, 0], [-1.0, 30.0, 30.0, -1.0], 30.0, [7.4, 11.0])

    ctx = prediction_kernel.PkContext()
    if not prediction_kernel.set_cancel_context(ctx, None, n_steps, 1) or ctx.cancel_count != 0 or ctx.cancel_need_mask:
        print("ERROR: set_cancel_context without a table should leave cancel_count 0 and the pointers null")
        failed = True
    ctx = prediction_kernel.PkContext()
    if not prediction_kernel.set_cancel_context(ctx, table(n_steps, [0, -1, 1, 1]), n_steps, 1):
        print("ERROR: set_cancel_context refused a matching table")
        failed = True
    elif (
        (ctx.cancel_count, list(ctx.cancel_start[:2]), list(ctx.cancel_end[:2]), ctx.cancel_forced_mask, ctx.cancel_penalty_rate, list(ctx.cancel_floor_kw[:2])) != (2, [10, 30], [20, 40], 0b10, 30.0, [7.4, 11.0])
        or [ctx.cancel_need_mask[k] for k in range(n_steps)] != [0b01, 0, 0b11, 0]
        or [ctx.cancel_slot_flat[k] for k in range(n_steps)] != [0, -1, 1, 1]
    ):
        print("ERROR: set_cancel_context copied the table wrongly")
        failed = True
    for name, bad, num_cars in (("horizon", table(n_steps + 1, [0, -1, 1, 1]), 1), ("car count", table(n_steps, [0, -1, 1, 1]), 2)):
        logs = []
        if prediction_kernel.set_cancel_context(prediction_kernel.PkContext(), bad, n_steps, num_cars, log=logs.append):
            print("ERROR: set_cancel_context accepted a table built for another {}".format(name))
            failed = True
        elif len(logs) != 1 or not logs[0].startswith("Warn: "):
            print("ERROR: set_cancel_context refused a table built for another {} without one warning: {}".format(name, logs))
            failed = True
    return failed


def reset_net_settlement_base(my_predbat, minutes_now, import_rate=10.0, export_rate=5.0):
    """Put my_predbat into a known state for the net settlement tests.

    The edge-case table above lets its overrides leak from one case into the next, so everything the
    net settlement scenarios depend on is set explicitly here rather than inherited.
    """
    reset_inverter(my_predbat)
    # After reset_inverter, which pins minutes_now to the fixture clock, and before reset_rates so the
    # rate tables cover the shifted horizon
    my_predbat.minutes_now = minutes_now
    reset_rates(my_predbat, import_rate, export_rate)
    my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
    my_predbat.inverter_hybrid = False
    my_predbat.inverter_can_charge_during_export = True
    my_predbat.inverter_support_feedin_first = False
    my_predbat.inverter_freeze_export_discharge_rate = 0.0
    my_predbat.set_charge_freeze = False
    my_predbat.set_reserve_enable = False
    my_predbat.set_export_freeze = False
    my_predbat.set_export_freeze_only = False
    my_predbat.set_discharge_during_charge = True
    my_predbat.set_export_low_power = False
    my_predbat.battery_charge_power_curve = {}
    my_predbat.battery_discharge_power_curve = {}
    my_predbat.battery_temperature = 20
    my_predbat.battery_temperature_prediction = {}
    my_predbat.best_soc_keep = 0.0
    my_predbat.best_soc_keep_weight = 0.5
    my_predbat.io_adjusted = {}
    my_predbat.all_active_keep = {}
    my_predbat.all_active_keep_max = {}
    my_predbat.carbon_enable = False
    my_predbat.carbon_intensity = {}
    my_predbat.num_cars = 0
    my_predbat.car_energy_reported_load = True
    my_predbat.iboost_enable = False
    my_predbat.iboost_plan = []
    my_predbat.rate_gas = {}
    my_predbat.metric_net_settlement_window_minutes = 0
    my_predbat.net_settlement_seed = None


def make_mixed_step_data(my_predbat, pv_kw, load_kw, pv_minutes=20, period=60):
    """Step data where PV is on for pv_minutes of every period (relative to now), so import and export mix within an hour"""
    pv_step = {}
    load_step = {}
    for minute in range(0, my_predbat.forecast_minutes, 5):
        pv_step[minute] = (pv_kw / 12.0) if (minute % period) < pv_minutes else 0.0
        load_step[minute] = load_kw / 12.0
    pv10_step = {minute: value * 0.5 for minute, value in pv_step.items()}
    load10_step = {minute: value * 1.1 for minute, value in load_step.items()}
    pv90_step = {minute: value * 1.5 for minute, value in pv_step.items()}
    load90_step = {minute: value * 0.9 for minute, value in load_step.items()}
    return pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step


def run_net_settlement_semantic_tests(my_predbat):
    """Hand-computed net settlement totals for a battery that cannot move, returns True on failure.

    With the battery pinned (full, reserve = full) and a lossless inverter the grid flow per step is
    exactly load - pv, so the expected netted and un-netted costs can be worked out independently of
    the engine. Also checks that netting leaves the physical kWh and carbon figures untouched and that
    both engines agree with the hand calculation.
    """
    print("**** Running net settlement semantic tests ****")
    failed = False
    state = snapshot_scenario_state(my_predbat)
    try:
        for offset in (0, 25):
            minutes_now = FIXTURE_MINUTES_NOW + offset
            reset_net_settlement_base(my_predbat, minutes_now)
            if my_predbat.minutes_now != minutes_now:
                print("ERROR: net settlement semantic test could not set minutes_now to {}".format(minutes_now))
                failed = True
            my_predbat.soc_max = 10.0
            my_predbat.soc_kw = 10.0
            my_predbat.reserve = 10.0
            my_predbat.best_soc_min = 0.0
            my_predbat.inverter_loss = 1.0
            my_predbat.inverter_limit = 20 / 60.0
            my_predbat.export_limit = 20 / 60.0
            my_predbat.carbon_enable = True
            my_predbat.carbon_intensity = {minute: 100 + (minute % 60) for minute in range(0, my_predbat.forecast_minutes, 5)}
            pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step = make_mixed_step_data(my_predbat, pv_kw=3.0, load_kw=1.0)

            # Independent expectation: per wall-clock hour, import and export kWh, then price
            window_totals = {}
            gross = 0.0
            for minute in range(0, my_predbat.forecast_minutes, 5):
                diff = load_step[minute] - pv_step[minute]
                window = (minute + minutes_now) // 60
                totals = window_totals.setdefault(window, [0.0, 0.0])
                if diff > 0:
                    totals[0] += diff
                    gross += 10.0 * diff
                else:
                    totals[1] += -diff
                    gross -= 5.0 * -diff
            net = 0.0
            for imported, exported in window_totals.values():
                if imported >= exported:
                    net += (imported - exported) * 10.0
                else:
                    net -= (exported - imported) * 5.0
            expected = {0: my_predbat.cost_today_sofar + gross, 60: my_predbat.cost_today_sofar + net}
            if not net < gross:
                print("ERROR: net settlement semantic test offset {} is not exercising any netting (net {} gross {})".format(offset, net, gross))
                failed = True

            # Seeded variant: pretend 0.3kWh import and 0.5kWh export were already metered this hour
            seed_import, seed_export = 0.3, 0.5
            seed_window = minutes_now // 60
            seed_applied = net_settlement_value(seed_import, seed_import * 10.0, seed_export, seed_export * 5.0)
            first = window_totals[seed_window]
            first_gross_settled = net_settlement_value(first[0], first[0] * 10.0, first[1], first[1] * 5.0)
            first_seeded_settled = net_settlement_value(first[0] + seed_import, (first[0] + seed_import) * 10.0, first[1] + seed_export, (first[1] + seed_export) * 5.0)
            expected["seeded"] = expected[60] - first_gross_settled + first_seeded_settled - seed_applied

            results = {}
            for window in (0, 60, "seeded"):
                my_predbat.net_settlement_seed = (seed_window, seed_import, seed_import * 10.0, seed_export, seed_export * 5.0, seed_applied) if window == "seeded" else None
                window_minutes = 60 if window == "seeded" else window
                my_predbat.metric_net_settlement_window_minutes = window_minutes
                my_predbat.prediction_kernel_enable = False
                prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step)
                python_result = prediction.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes, save=None, cache=False)
                results[window] = python_result
                if abs(python_result[0] - expected[window]) > 1e-3:
                    print("ERROR: net settlement semantic offset {} window {}: python metric {} expected {}".format(offset, window, python_result[0], expected[window]))
                    failed = True
                prediction.kernel_handle = create_kernel_context(prediction)
                kernel_result = run_prediction_kernel(prediction, [], [], [], [], PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes, 5, False) if prediction.kernel_handle else None
                if kernel_result is None:
                    print("ERROR: net settlement semantic offset {} window {}: kernel run failed".format(offset, window))
                    failed = True
                else:
                    failed |= compare_results("net_semantic_{}_w{}".format(offset, window), python_result, kernel_result)

            # Only the cost may change - physical energy and carbon must not be netted
            for index, result_name in enumerate(RESULT_NAMES):
                if result_name in ("final_metric",):
                    continue
                if results[0][index] != results[60][index]:
                    print("ERROR: net settlement changed {} (offset {}): off {} on {}".format(result_name, offset, results[0][index], results[60][index]))
                    failed = True
    finally:
        # Hand the rest of the suite the state it would have seen without these tests
        restore_scenario_state(my_predbat, state)
    if not failed:
        print("PASS")
    return failed


def expected_window_settlement(import_kwh, import_cost, export_kwh, export_credit):
    """Independent restatement of the tariff for the tests (deliberately not utils.net_settlement_value):
    the winning direction's net kWh is priced at that direction's volume-weighted rate within the window"""
    if import_kwh >= export_kwh:
        return (import_kwh - export_kwh) * (import_cost / import_kwh) if import_kwh > 0 else 0.0
    return -(export_kwh - import_kwh) * (export_credit / export_kwh)


def run_net_settlement_window_size_tests(my_predbat):
    """Hand-computed netted cost for 15/30/60 minute windows, with flat rates and with rates changing
    every 15 minutes (so a 30/60 minute window has to average the rate of the winning direction),
    checked against both engines. Returns True on failure."""
    print("**** Running net settlement window size tests ****")
    failed = False
    state = snapshot_scenario_state(my_predbat)
    try:
        minutes_now = FIXTURE_MINUTES_NOW + 25
        for rate_profile in ("flat", "quarter"):
            for window in (15, 30, 60):
                reset_net_settlement_base(my_predbat, minutes_now)
                if rate_profile == "quarter":
                    quarter_import = [10.0, 22.0, 15.0, 31.0]
                    quarter_export = [4.0, 9.0, 13.0, 6.0]
                    for minute in range(my_predbat.forecast_minutes + minutes_now):
                        my_predbat.rate_import[minute] = quarter_import[(minute % 60) // 15]
                        my_predbat.rate_export[minute] = quarter_export[(minute % 60) // 15]
                    my_predbat.rate_max = max(quarter_import)
                # Battery pinned and lossless, so grid flow per step is exactly load - pv
                my_predbat.soc_max = 10.0
                my_predbat.soc_kw = 10.0
                my_predbat.reserve = 10.0
                my_predbat.best_soc_min = 0.0
                my_predbat.inverter_loss = 1.0
                my_predbat.inverter_limit = 20 / 60.0
                my_predbat.export_limit = 20 / 60.0
                # PV on for 10 of every 20 minutes, so every 15/30/60 minute window mixes import and export
                pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step = make_mixed_step_data(my_predbat, pv_kw=3.0, load_kw=1.0, pv_minutes=10, period=20)

                windows = {}
                gross = 0.0
                for minute in range(0, my_predbat.forecast_minutes, 5):
                    minute_absolute = minute + minutes_now
                    diff = load_step[minute] - pv_step[minute]
                    totals = windows.setdefault(minute_absolute // window, [0.0, 0.0, 0.0, 0.0])
                    if diff > 0:
                        totals[0] += diff
                        totals[1] += my_predbat.rate_import[minute_absolute] * diff
                        gross += my_predbat.rate_import[minute_absolute] * diff
                    else:
                        totals[2] += -diff
                        totals[3] += my_predbat.rate_export[minute_absolute] * -diff
                        gross -= my_predbat.rate_export[minute_absolute] * -diff
                expected = my_predbat.cost_today_sofar + sum(expected_window_settlement(*totals) for totals in windows.values())
                if not expected < my_predbat.cost_today_sofar + gross:
                    print("ERROR: window size test {} {} is not exercising any netting".format(rate_profile, window))
                    failed = True

                my_predbat.metric_net_settlement_window_minutes = window
                my_predbat.prediction_kernel_enable = False
                prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step)
                python_result = prediction.run_prediction([], [], [], [], PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes, save=None, cache=False)
                if abs(python_result[0] - expected) > 1e-3:
                    print("ERROR: window size test {} window {}: python metric {} expected {}".format(rate_profile, window, python_result[0], expected))
                    failed = True
                prediction.kernel_handle = create_kernel_context(prediction)
                kernel_result = run_prediction_kernel(prediction, [], [], [], [], PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes, 5, False) if prediction.kernel_handle else None
                if kernel_result is None or abs(kernel_result[0] - expected) > 1e-3:
                    print("ERROR: window size test {} window {}: kernel metric {} expected {}".format(rate_profile, window, kernel_result[0] if kernel_result else None, expected))
                    failed = True
    finally:
        restore_scenario_state(my_predbat, state)
    if not failed:
        print("PASS")
    return failed


def run_net_settlement_today_cost_tests(my_predbat):
    """today_cost() nets the metered day per wall-clock window and hands the current window on as the seed, returns True on failure"""
    print("**** Running net settlement today_cost tests ****")
    failed = False
    saved = {attr: getattr(my_predbat, attr, None) for attr in ("minutes_now", "rate_import", "rate_export", "metric_net_settlement_window_minutes", "net_settlement_seed", "carbon_enable", "num_cars")}
    try:
        minutes_now = 3 * 60 + 25
        my_predbat.minutes_now = minutes_now
        my_predbat.carbon_enable = False
        my_predbat.num_cars = 0
        # Rates change every 15 minutes, so 30/60 minute windows have to average them
        my_predbat.rate_import = {minute: [10.0, 30.0, 18.0, 25.0][(minute % 60) // 15] for minute in range(24 * 60)}
        my_predbat.rate_export = {minute: [5.0, 12.0, 7.0, 3.0][(minute % 60) // 15] for minute in range(24 * 60)}
        # Per-minute metered flows since midnight: export for 7 of every 20 minutes, import otherwise, so
        # 15, 30 and 60 minute windows all mix both directions
        import_minute = {}
        export_minute = {}
        for minute in range(minutes_now):
            if (minute % 20) < 7:
                import_minute[minute], export_minute[minute] = 0.0, 0.03
            else:
                import_minute[minute], export_minute[minute] = 0.02, 0.0
        # Incrementing series indexed by minutes ago, as minute_data_import_export produces
        import_today = {}
        export_today = {}
        total_import = total_export = 0.0
        for minute_back in range(minutes_now, -1, -1):
            minute = minutes_now - minute_back - 1
            if minute >= 0:
                total_import += import_minute[minute]
                total_export += export_minute[minute]
            import_today[minute_back] = total_import
            export_today[minute_back] = total_export
        load_today = {minute_back: 0.0 for minute_back in range(minutes_now + 1)}

        gross = sum(my_predbat.rate_import[m] * import_minute[m] - my_predbat.rate_export[m] * export_minute[m] for m in range(minutes_now))
        windows_by_size = {}
        net_by_size = {}
        for size in (15, 30, 60):
            windows = {}
            for minute in range(minutes_now):
                totals = windows.setdefault(minute // size, [0.0, 0.0, 0.0, 0.0])
                totals[0] += import_minute[minute]
                totals[1] += my_predbat.rate_import[minute] * import_minute[minute]
                totals[2] += export_minute[minute]
                totals[3] += my_predbat.rate_export[minute] * export_minute[minute]
            windows_by_size[size] = windows
            net_by_size[size] = sum(expected_window_settlement(*totals) for totals in windows.values())
            if not net_by_size[size] < gross:
                print("ERROR: today_cost test window {} is not exercising any netting (net {} gross {})".format(size, net_by_size[size], gross))
                failed = True

        for window, expected in ((0, gross), (15, net_by_size[15]), (30, net_by_size[30]), (60, net_by_size[60])):
            my_predbat.metric_net_settlement_window_minutes = window
            day_cost, _ = my_predbat.today_cost(import_today, export_today, {}, load_today, save=False)
            day_cost -= my_predbat.metric_standing_charge
            if abs(day_cost - expected) > 1e-6:
                print("ERROR: today_cost window {} gave {} expected {}".format(window, day_cost, expected))
                failed = True
            if window == 0 and my_predbat.net_settlement_seed is not None:
                print("ERROR: today_cost left a seed with netting off: {}".format(my_predbat.net_settlement_seed))
                failed = True
            if window:
                current = windows_by_size[window][minutes_now // window]
                expected_seed = (minutes_now // window, current[0], current[1], current[2], current[3], expected_window_settlement(*current))
                seed = my_predbat.net_settlement_seed
                if not isinstance(seed, NetSettlementSeed):
                    print("ERROR: today_cost seed is not a NetSettlementSeed: {!r}".format(seed))
                    failed = True
                if not seed or seed[0] != expected_seed[0] or any(abs(a - b) > 1e-9 for a, b in zip(seed[1:], expected_seed[1:])):
                    print("ERROR: today_cost seed {} expected {}".format(seed, expected_seed))
                    failed = True
        # At the top of an hour nothing is metered in the new window yet, so there is no seed
        my_predbat.minutes_now = 3 * 60
        my_predbat.metric_net_settlement_window_minutes = 60
        my_predbat.today_cost(import_today, export_today, {}, load_today, save=False)
        if my_predbat.net_settlement_seed is not None:
            print("ERROR: today_cost at the top of the hour left a seed: {}".format(my_predbat.net_settlement_seed))
            failed = True
    finally:
        for attr, value in saved.items():
            setattr(my_predbat, attr, value)
    if not failed:
        print("PASS")
    return failed


def run_net_settlement_edge_tests(my_predbat):
    """Parity of both engines with net settlement on, across window sizes, clock offsets and branches, returns True on failure"""
    print("**** Running net settlement parity tests ****")
    failed = False
    state = snapshot_scenario_state(my_predbat)
    forecast_minutes = my_predbat.forecast_minutes
    try:
        # name, window, minutes_now offset, rate profile, overrides, charge windows (relative start/end), charge_limit, export windows, export_limits, end_record
        cases = [
            ("net60_mixed", 60, 0, "flat", {"soc_kw": 20.0}, [], [], [], [], forecast_minutes),
            ("net60_offset", 60, 25, "flat", {"soc_kw": 20.0}, [], [], [], [], forecast_minutes),
            ("net60_half_rates", 60, 25, "half", {"soc_kw": 20.0}, [], [], [], [], forecast_minutes),
            ("net60_negative_export", 60, 10, "negative", {"soc_kw": 20.0}, [], [], [], [], forecast_minutes),
            ("net30_charge_export", 30, 10, "half", {"soc_kw": 50.0}, [(0, 180)], [100.0], [(300, 480)], [0.0], forecast_minutes),
            ("net15", 15, 5, "flat", {"soc_kw": 50.0}, [(60, 120)], [80.0], [(200, 260)], [20.0], forecast_minutes),
            ("net45_off_hour", 45, 0, "half", {"soc_kw": 30.0}, [], [], [(100, 400)], [10.0], forecast_minutes),
            ("net7_not_step_multiple", 7, 0, "flat", {"soc_kw": 30.0}, [(0, 120)], [60.0], [], [], forecast_minutes),
            ("net60_end_record_mid_window", 60, 25, "half", {"soc_kw": 20.0}, [(0, 120)], [60.0], [(240, 300)], [0.0], forecast_minutes // 2 + 35),
            ("net60_end_record_zero", 60, 25, "flat", {"soc_kw": 20.0}, [], [], [], [], 0),
            ("net1440_day", 1440, 25, "half", {"soc_kw": 40.0}, [(0, 240)], [100.0], [(600, 900)], [0.0], forecast_minutes),
            (
                "net60_car_not_reported",
                60,
                0,
                "flat",
                {
                    "num_cars": 1,
                    "car_energy_reported_load": False,
                    "car_charging_slots": [[{"start": 0, "end": 300, "kwh": 15.0, "average": 0, "octopus": False}], [], [], []],
                    "car_charging_soc": [0, 0, 0, 0],
                    "car_charging_limit": [100, 100, 100, 100],
                    "soc_kw": 50.0,
                },
                [],
                [],
                [],
                [],
                forecast_minutes,
            ),
            (
                "net60_car_premium",
                60,
                25,
                "flat",
                {
                    "num_cars": 1,
                    "car_energy_reported_load": True,
                    "car_charging_slots": [[{"start": 60, "end": 240, "kwh": 21.0, "average": 30, "octopus": True}], [], [], []],
                    "car_charging_soc": [10, 0, 0, 0],
                    "car_charging_limit": [50, 100, 100, 100],
                    "car_charging_loss": 0.9,
                    "soc_kw": 30.0,
                },
                [],
                [],
                [],
                [],
                forecast_minutes,
            ),
            ("net60_io_adjusted", 60, 25, "flat", {"soc_kw": 5.0, "rate_max": 50.0, "io_adjusted": "all"}, [(0, 180)], [50.0], [], [], forecast_minutes),
            ("net60_carbon_keep", 60, 25, "half", {"soc_kw": 5.0, "best_soc_keep": 10.0, "carbon_enable": True, "carbon_intensity": "hourly"}, [], [], [], [], forecast_minutes),
            # Current window seeded with already-metered flows (today_cost), import- and export-heavy
            ("net60_seed_import", 60, 25, "half", {"soc_kw": 20.0, "net_settlement_seed": (0, 1.2, 12.0, 0.2, 1.0)}, [], [], [(30, 90)], [0.0], forecast_minutes),
            ("net60_seed_export", 60, 25, "flat", {"soc_kw": 20.0, "net_settlement_seed": (0, 0.1, 1.0, 1.5, 7.5)}, [(0, 60)], [50.0], [], [], forecast_minutes),
            ("net30_seed_end_record_zero", 30, 10, "flat", {"soc_kw": 20.0, "net_settlement_seed": (0, 0.4, 4.0, 0.1, 0.5)}, [], [], [], [], 0),
            # A seed from another window, or with netting off, must be ignored
            ("net60_seed_stale", 60, 25, "flat", {"soc_kw": 20.0, "net_settlement_seed": (-1, 1.2, 12.0, 0.2, 1.0)}, [], [], [], [], forecast_minutes),
            ("net0_seed_ignored", 0, 25, "flat", {"soc_kw": 20.0, "net_settlement_seed": (0, 1.2, 12.0, 0.2, 1.0)}, [], [], [], [], forecast_minutes),
            # An Intelligent dispatch assumed gone in PV10: the car-gone import correction is netted with the
            # rest of the window. Kept last because car_charging_from_battery is not reset between cases.
            (
                "net60_car_dispatch_gone",
                60,
                25,
                "flat",
                {
                    "num_cars": 1,
                    "car_energy_reported_load": True,
                    "car_charging_from_battery": False,
                    "car_charging_slots": [[{"start": 0, "end": 300, "kwh": 15.0, "average": 5, "octopus": True}], [], [], []],
                    "car_charging_soc": [0, 0, 0, 0],
                    "car_charging_limit": [100, 100, 100, 100],
                    "car_charging_loss": 0.9,
                    "soc_kw": 20.0,
                    "rate_max": 40.0,
                    "io_adjusted": "all",
                },
                [],
                [],
                [(120, 240)],
                [0.0],
                forecast_minutes,
            ),
            (
                "net30_car_dispatch_gone_not_reported",
                30,
                10,
                "half",
                {
                    "num_cars": 1,
                    "car_energy_reported_load": False,
                    "car_charging_from_battery": False,
                    "car_charging_slots": [[{"start": 0, "end": 300, "kwh": 15.0, "average": 5, "octopus": True}], [], [], []],
                    "car_charging_soc": [0, 0, 0, 0],
                    "car_charging_limit": [100, 100, 100, 100],
                    "car_charging_loss": 0.9,
                    "soc_kw": 20.0,
                    "rate_max": 40.0,
                    "io_adjusted": "all",
                },
                [],
                [],
                [],
                [],
                forecast_minutes,
            ),
            # The same dispatch confirmed by the car (io_confirmed_credit): kept in PV10 with the dispatch_risk
            # premium on the house and battery import, which stays outside the netting in both engines
            (
                "net60_car_dispatch_risk",
                60,
                25,
                "half",
                {
                    "num_cars": 1,
                    "car_energy_reported_load": True,
                    "car_charging_from_battery": False,
                    "car_charging_slots": [[{"start": 0, "end": 300, "kwh": 15.0, "average": 5, "octopus": True}], [], [], []],
                    "car_charging_soc": [0, 0, 0, 0],
                    "car_charging_limit": [100, 100, 100, 100],
                    "car_charging_loss": 0.9,
                    "soc_kw": 20.0,
                    "rate_max": 40.0,
                    "io_adjusted": "all",
                    "io_confirmed_credit": "all",
                },
                [],
                [],
                [(120, 240)],
                [0.0],
                forecast_minutes,
            ),
        ]
        saved_io_confirmed_credit = getattr(my_predbat, "io_confirmed_credit", {})
        for name, window, offset, rate_profile, overrides, charge_rel, charge_limit, export_rel, export_limits, end_record in cases:
            minutes_now = FIXTURE_MINUTES_NOW + offset
            reset_net_settlement_base(my_predbat, minutes_now)
            my_predbat.io_confirmed_credit = saved_io_confirmed_credit
            if rate_profile != "flat":
                for minute in range(my_predbat.forecast_minutes + minutes_now):
                    if rate_profile == "half":
                        my_predbat.rate_import[minute] = 10.0 if (minute % 60) < 30 else 25.0
                        my_predbat.rate_export[minute] = 5.0 if (minute % 60) < 30 else 12.0
                    else:
                        my_predbat.rate_import[minute] = 10.0
                        my_predbat.rate_export[minute] = -3.0
                my_predbat.rate_max = max(my_predbat.rate_import.values())
            for key, value in overrides.items():
                if key == "io_adjusted":
                    value = {minute: 1 for minute in range(my_predbat.forecast_minutes + minutes_now)}
                elif key == "io_confirmed_credit":
                    value = {minute: 10.0 for minute in range(my_predbat.forecast_minutes + minutes_now)}
                elif key == "carbon_intensity":
                    value = {minute: 100 + (minute % 60) for minute in range(0, my_predbat.forecast_minutes, 5)}
                elif key == "net_settlement_seed":
                    # (window offset from the current window, import kWh, import cost, export kWh, export credit)
                    window_offset, seed_import, seed_import_cost, seed_export, seed_export_credit = value
                    seed_window = (minutes_now // window + window_offset) if window > 0 else (minutes_now // 60)
                    value = (seed_window, seed_import, seed_import_cost, seed_export, seed_export_credit, net_settlement_value(seed_import, seed_import_cost, seed_export, seed_export_credit))
                elif key == "car_charging_slots":
                    value = [[dict(slot, start=slot["start"] + minutes_now, end=slot["end"] + minutes_now) for slot in slots] for slots in value]
                setattr(my_predbat, key, value)
            my_predbat.metric_net_settlement_window_minutes = window
            charge_window = [{"start": minutes_now + start, "end": minutes_now + end, "average": 10} for start, end in charge_rel]
            export_window = [{"start": minutes_now + start, "end": minutes_now + end, "average": 10} for start, end in export_rel]
            pv_step, pv10_step, load_step, load10_step, pv90_step, load90_step = make_mixed_step_data(my_predbat, pv_kw=3.0, load_kw=1.0)
            for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90):
                failed |= dual_run(
                    "{}_scenario_{}".format(name, pv_scenario),
                    my_predbat,
                    pv_step,
                    pv10_step,
                    load_step,
                    load10_step,
                    charge_limit[:],
                    [dict(item) for item in charge_window],
                    [dict(item) for item in export_window],
                    export_limits[:],
                    pv_scenario,
                    end_record,
                    pv90_step=pv90_step,
                    load90_step=load90_step,
                )
        my_predbat.io_confirmed_credit = saved_io_confirmed_credit
    finally:
        # Hand the rest of the suite the state it would have seen without these tests
        restore_scenario_state(my_predbat, state)
    if not failed:
        print("PASS")
    return failed


def run_random_sweep_tests(my_predbat, count=150):
    """Seeded random configuration sweep comparing both engines, returns True on failure.

    Every seed is run against all three PV scenarios. Drawing one scenario per seed instead would
    trade away coverage of nominal and pv10 - the two scenarios every user runs at the default
    pv_metric90_weight of 0 - to buy coverage of pv90; running all three is strictly additive and
    the sweep is fast enough to absorb the 3x.
    """
    failed = False
    net_count = 0
    scenario_counts = {PV_SCENARIO_NOMINAL: 0, PV_SCENARIO_PV10: 0, PV_SCENARIO_PV90: 0}
    cancel_count = 0
    for seed in range(count):
        rng = random.Random(seed)
        # Car slot cancellation draws from a generator of its own, like the p90 series below, so the
        # configurations drawn from rng are the same as before it was added
        cancel_rng = random.Random(seed + 2000000)
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        car_slots_model, car_cancel = apply_random_scenario(my_predbat, rng, cancel_rng=cancel_rng)
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, rng=rng)

        # p90 series derived from a separate generator so the main rng stream - and therefore every
        # pre-existing random scenario - is unchanged by the addition of the pv90 case
        rng90 = random.Random(seed + 1000000)
        pv90_step = {minute: round(value * rng90.uniform(1.0, 2.0), 3) for minute, value in pv_step.items()}
        load90_step = {minute: round(value * rng90.uniform(0.5, 1.0), 3) for minute, value in load_step.items()}

        charge_window = make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(0, 3), align=rng.choice([5, 5, 30, 3]))
        charge_limit = [rng.choice([0.0, my_predbat.reserve, my_predbat.soc_max, round(rng.uniform(0, my_predbat.soc_max), 2)]) for _ in charge_window]
        export_window = make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(0, 3), align=rng.choice([5, 5, 30]))
        export_limits = [unpack_export_limit(rng.choice([100.0, 99.0, 0.0, round(rng.uniform(0, 100), 1)])) for _ in export_window]
        end_record = rng.choice([my_predbat.forecast_minutes, my_predbat.forecast_minutes - 30, rng.randrange(0, my_predbat.forecast_minutes, 5)])
        if car_cancel is not None:
            cancel_count += 1
            export_window, export_limits = cover_car_slots(cancel_rng, my_predbat, car_cancel, export_window, export_limits)

        # No scenario is drawn from rng here: the draw that used to sit at this position was the last
        # use of rng in the loop body, so looping the scenarios instead leaves every previously
        # generated configuration (windows, limits, end_record, step data) bit-for-bit unchanged.
        for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90):
            scenario_counts[pv_scenario] += 1
            failed |= dual_run(
                "random_{}_s{}".format(seed, pv_scenario),
                my_predbat,
                pv_step,
                pv10_step,
                load_step,
                load10_step,
                charge_limit,
                charge_window,
                export_window,
                export_limits,
                pv_scenario,
                end_record,
                pv90_step=pv90_step,
                load90_step=load90_step,
                car_charging_slots=car_slots_model,
                car_cancel=car_cancel,
            )
            if failed:
                print("Random sweep failed at seed {} scenario {}".format(seed, pv_scenario))
                break
        if failed:
            break

        # The same configuration once more with net settlement on. Drawn from its own generator so
        # the main rng stream - and every pre-existing scenario above - is unchanged. The random rates
        # change every 30 minutes, so 60+ minute windows also exercise a rate change inside a window.
        rng_net = random.Random(seed + 2000000)
        net_window = rng_net.choice([15, 30, 45, 60, 60, 60, 1440])
        net_scenario = rng_net.choice([PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90])
        my_predbat.metric_net_settlement_window_minutes = net_window
        my_predbat.net_settlement_seed = None
        if rng_net.random() < 0.5:
            seed_import = round(rng_net.uniform(0, 2), 3)
            seed_export = round(rng_net.uniform(0, 2), 3)
            seed_import_cost = round(seed_import * rng_net.uniform(-5, 45), 4)
            seed_export_credit = round(seed_export * rng_net.uniform(-5, 30), 4)
            my_predbat.net_settlement_seed = (my_predbat.minutes_now // net_window, seed_import, seed_import_cost, seed_export, seed_export_credit, net_settlement_value(seed_import, seed_import_cost, seed_export, seed_export_credit))
        net_count += 1
        failed |= dual_run(
            "random_{}_net{}_s{}".format(seed, net_window, net_scenario),
            my_predbat,
            pv_step,
            pv10_step,
            load_step,
            load10_step,
            charge_limit,
            charge_window,
            export_window,
            export_limits,
            net_scenario,
            end_record,
            pv90_step=pv90_step,
            load90_step=load90_step,
            car_charging_slots=car_slots_model,
            car_cancel=car_cancel,
        )
        my_predbat.metric_net_settlement_window_minutes = 0
        my_predbat.net_settlement_seed = None
        if failed:
            print("Random sweep failed at seed {} with net settlement window {}".format(seed, net_window))
            break
    print("Random sweep ran {} net settlement configurations".format(net_count))
    print(
        "Random sweep ran {} configurations: nominal {}, pv10 {}, pv90 {}, {} seeds cancelling car slots".format(
            sum(scenario_counts.values()), scenario_counts[PV_SCENARIO_NOMINAL], scenario_counts[PV_SCENARIO_PV10], scenario_counts[PV_SCENARIO_PV90], cancel_count
        )
    )
    set_car_cancel_switch(my_predbat, False)
    set_car_cancel_export_rate(my_predbat, 0.0)
    if not failed and count >= 100 and cancel_count < 5:
        print("ERROR: Random sweep only cancelled car slots in {} seeds - the draw no longer reaches the cancel table".format(cancel_count))
        failed = True
    return failed


def run_export_floor_parity_tests(my_predbat, count=60):
    """The kernel's export floor matches the Python rule exactly, returns True on failure.

    Three checks per seeded configuration: a single kernel run given floor SoCs agrees with the Python
    engine running limits floored by floor_export_limits (all three scenarios); a batched job given the
    same floor SoCs is bit-identical to that single run; and a batched job floored from its nominal
    twin's window-end SoCs in the same batch is bit-identical to a single run given those SoCs.
    """
    print("**** Running kernel export floor parity tests ****")
    failed = False
    checked = 0
    for seed in range(count):
        rng = random.Random(70000 + seed)
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        apply_random_scenario(my_predbat, rng)
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, rng=rng)
        charge_window = make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(0, 3))
        charge_limit = [round(rng.uniform(0, my_predbat.soc_max), 2) for _ in charge_window]
        export_window = make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(1, 4))
        export_limits = [unpack_export_limit(rng.choice([0.0, 0.0, round(rng.uniform(0, 60), 1), 99.0, 100.0])) for _ in export_window]
        floors = [rng.choice([-1.0, round(rng.uniform(0, my_predbat.soc_max), 3), round(rng.uniform(0, my_predbat.soc_max), 3)]) for _ in export_window]
        end_record = my_predbat.forecast_minutes

        my_predbat.prediction_kernel_enable = False
        prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
        floored = floor_export_limits(export_limits, floors, prediction.soc_max)
        prediction.kernel_handle = create_kernel_context(prediction)
        if not prediction.kernel_handle:
            print("ERROR: export floor parity kernel context creation failed")
            return True
        for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90):
            handle = prediction.kernel_handle
            prediction.kernel_handle = 0
            python_result = prediction.run_prediction(charge_limit, charge_window, export_window, floored, pv_scenario, end_record, save=None, cache=False, export_floor=False)
            prediction.kernel_handle = handle
            kernel_result = run_prediction_kernel(prediction, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, 5, False, export_floor_soc=floors)
            if kernel_result is None:
                print("ERROR: export floor parity kernel run failed at seed {}".format(seed))
                return True
            failed |= compare_results("export_floor_{}_s{}".format(seed, pv_scenario), python_result, kernel_result)

            if prediction_kernel.KERNEL_HAS_BATCH:
                # A batched job carrying the floor SoCs directly is bit-identical to the single run
                job = prediction_kernel.BatchJob(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, 5)
                job.export_floor_soc = floors
                batched = prediction_kernel.run_prediction_kernel_batch(prediction, [job], 1)
                if batched is None or batched[0][0] is None or tuple(batched[0][0][:11]) != tuple(kernel_result[:11]):
                    print("ERROR: seed {} scenario {} batched floor {} differs from the single run {}".format(seed, pv_scenario, batched[0][0][:11] if batched and batched[0][0] else batched, kernel_result[:11]))
                    failed = True

        if prediction_kernel.KERNEL_HAS_BATCH:
            # Floored from its nominal twin in the same batch, at every thread count
            twin = prediction_kernel.BatchJob(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record, 5)
            twin.need_export_end_soc = True
            single_twin = run_prediction_kernel(prediction, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, end_record, 5, False)
            twin_ends = export_end_soc_from_series(single_twin[11], export_window, prediction.minutes_now, export_limits)
            expect = run_prediction_kernel(prediction, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, end_record, 5, False, export_floor_soc=twin_ends)
            for n_threads in (1, 4):
                pv10 = prediction_kernel.BatchJob(charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_PV10, end_record, 5)
                pv10.floor_twin = twin
                batched = prediction_kernel.run_prediction_kernel_batch(prediction, [pv10, twin], n_threads)
                if batched is None or batched[0][0] is None or tuple(batched[0][0][:11]) != tuple(expect[:11]):
                    print("ERROR: seed {} at {} threads twin-floored pv10 {} differs from the single run {}".format(seed, n_threads, batched[0][0][:11] if batched and batched[0][0] else batched, expect[:11]))
                    failed = True
        checked += 1
        if failed:
            break
    if not failed:
        print("Export floor parity: {} configurations agree (single, batch, twin-floored batch)".format(checked))
    return failed


def make_intersecting_windows(rng, minutes_now, forecast_minutes):
    """Build a charge/export layout that deliberately exercises window clipping.

    The generic sweep places a handful of windows at random, so an export window landing strictly
    inside a charge window - the split case, and the subtlest part of the clipping - almost never
    comes up. Here export windows are positioned relative to the charge windows on purpose: covering
    them entirely, overlapping either end, sitting inside them, and touching exactly at a boundary.
    Short windows and short remnants are included because the 5 minute minimum only applies to
    remnants clipping itself created, never to a window that was left alone.
    """
    charge_window = []
    minute = minutes_now
    for _ in range(rng.randint(1, 5)):
        length = rng.choice([5, 10, 30, 60, 120, 240])
        end = min(minute + length, minutes_now + forecast_minutes)
        if end <= minute:
            break
        charge_window.append({"start": minute, "end": end, "average": round(rng.uniform(0, 40), 2)})
        minute = end + rng.choice([0, 0, 5, 30])
        if minute >= minutes_now + forecast_minutes:
            break

    export_window = []
    for window in charge_window:
        mode = rng.choice(["inside", "inside", "overlap_start", "overlap_end", "cover", "touch_start", "touch_end", "clear", "tiny_remnant"])
        start, end = window["start"], window["end"]
        span = end - start
        if mode == "inside" and span >= 20:
            dstart = start + rng.randrange(5, max(span - 10, 6), 5)
            dend = min(dstart + rng.choice([5, 10, 30]), end - 1)
            if dend <= dstart:
                continue
        elif mode == "overlap_start":
            dstart, dend = max(start - rng.choice([5, 30]), minutes_now), start + max(span // 3, 5)
        elif mode == "overlap_end":
            dstart, dend = end - max(span // 3, 5), end + rng.choice([5, 30])
        elif mode == "cover":
            dstart, dend = start, end
        elif mode == "touch_start":
            dstart, dend = max(start - 30, minutes_now), start
        elif mode == "touch_end":
            dstart, dend = end, end + 30
        elif mode == "tiny_remnant" and span >= 10:
            # Leave only a couple of minutes at the end, below the 5 minute minimum
            dstart, dend = start, end - rng.choice([1, 2, 3])
        else:
            dstart, dend = end + 60, end + 90
        dstart = max(min(dstart, minutes_now + forecast_minutes), minutes_now)
        dend = max(min(dend, minutes_now + forecast_minutes), dstart)
        if dend > dstart:
            export_window.append({"start": dstart, "end": dend, "average": round(rng.uniform(0, 40), 2)})

    export_window.sort(key=lambda w: w["start"])
    return charge_window, export_window


def run_clipping_parity_tests(my_predbat, count=250):
    """Compare both engines on layouts built to exercise window clipping, returns True on failure.

    The kernel clips intersecting charge windows itself (clip_intersecting_charge_windows in
    prediction_kernel.cpp) rather than having Python do it first, so this is the sweep that pins
    those two implementations together.
    """
    failed = False
    split_layouts = 0
    for seed in range(count):
        rng = random.Random(500000 + seed)
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        apply_random_scenario(my_predbat, rng)
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, rng=rng)

        charge_window, export_window = make_intersecting_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes)
        charge_limit = [rng.choice([0.0, my_predbat.reserve, my_predbat.soc_max, round(rng.uniform(0, my_predbat.soc_max), 2)]) for _ in charge_window]
        export_limits = [unpack_export_limit(rng.choice([100.0, 99.0, 0.0, round(rng.uniform(0, 100), 1)])) for _ in export_window]
        end_record = rng.choice([my_predbat.forecast_minutes, my_predbat.forecast_minutes - 30])

        # Count the layouts that actually split a charge window, so a generator that stopped
        # producing them would show up rather than silently weakening this sweep
        clipped_limits, clipped_windows = remove_intersecting_windows(charge_limit, charge_window, export_limits, export_window)
        if len(clipped_windows) > len(charge_window):
            split_layouts += 1

        for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10):
            failed |= dual_run(
                "clip_{}_s{}".format(seed, pv_scenario),
                my_predbat,
                pv_step,
                pv10_step,
                load_step,
                load10_step,
                charge_limit,
                charge_window,
                export_window,
                export_limits,
                pv_scenario,
                end_record,
            )
            if failed:
                print("Clipping sweep failed at seed {} scenario {}".format(seed, pv_scenario))
                print("   charge {} limits {}".format([(w["start"], w["end"]) for w in charge_window], charge_limit))
                print("   export {} limits {}".format([(w["start"], w["end"]) for w in export_window], export_limits))
                break
        if failed:
            break
    print("Clipping sweep ran {} layouts, {} of which split a charge window".format(count, split_layouts))
    if split_layouts == 0:
        print("ERROR: clipping sweep generated no window splits - the sweep is not exercising the split path")
        failed = True
    return failed


def make_multi_split_windows(rng, minutes_now, forecast_minutes):
    """Build a layout where each charge window has two to four export windows strictly inside it.

    make_intersecting_windows puts at most one export window against each charge window, so a charge
    window there clips to at most two segments. With k export windows inside it a charge window clips
    to k + 1 segments, which is the layout that overran the kernel's output buffers when they were
    sized at two segments per charge window. Gaps between the export windows are mostly 5 minutes or
    more, so most remnants survive the 5 minute minimum, with the odd short one to keep that rule in play.
    """
    charge_window = []
    export_window = []
    minute = minutes_now + rng.choice([0, 5, 30])
    for _ in range(rng.randint(1, 3)):
        length = rng.choice([120, 180, 240, 360])
        end = min(minute + length, minutes_now + forecast_minutes)
        if end - minute < 60:
            break
        charge_window.append({"start": minute, "end": end, "average": round(rng.uniform(0, 40), 2)})
        cursor = minute + rng.choice([2, 5, 10, 30])
        for _ in range(rng.randint(2, 4)):
            dstart = cursor
            dend = dstart + rng.choice([5, 10, 30])
            if dend >= end - 2:
                break
            export_window.append({"start": dstart, "end": dend, "average": round(rng.uniform(0, 40), 2)})
            cursor = dend + rng.choice([3, 5, 10, 30])
        minute = end + rng.choice([0, 5, 30])
        if minute >= minutes_now + forecast_minutes:
            break
    export_window.sort(key=lambda w: w["start"])
    return charge_window, export_window


def run_multi_split_parity_tests(my_predbat, count=80):
    """Compare both engines when one charge window is split by several export windows, returns True on failure.

    Pins clip_intersecting_charge_windows for layouts that clip to more than two segments per charge
    window, both through pk_run and through pk_run_batch, whose window setup is carried between jobs.
    """
    failed = False
    over_two = 0
    layouts = 0
    for seed in range(count):
        rng = random.Random(700000 + seed)
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.battery_rate_max_export = my_predbat.battery_rate_max_discharge
        apply_random_scenario(my_predbat, rng)
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, rng=rng)

        charge_window, export_window = make_multi_split_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes)
        if not charge_window:
            continue
        charge_limit = [rng.choice([my_predbat.reserve, my_predbat.soc_max, round(rng.uniform(0.1, my_predbat.soc_max), 2)]) for _ in charge_window]
        export_limits = [unpack_export_limit(rng.choice([99.0, 0.0, 0.0, round(rng.uniform(0, 100), 1)])) for _ in export_window]
        end_record = my_predbat.forecast_minutes

        layouts += 1
        _, clipped_windows = remove_intersecting_windows(charge_limit, charge_window, export_limits, export_window)
        if len(clipped_windows) > 2 * len(charge_window):
            over_two += 1

        for pv_scenario in (PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10):
            name = "multi_split_{}_s{}".format(seed, pv_scenario)
            failed |= dual_run(name, my_predbat, pv_step, pv10_step, load_step, load10_step, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record)

            # The batch path carries the clipped windows between jobs, so run the layout twice in one batch
            prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
            my_predbat.prediction_kernel_enable = False
            expect = prediction.run_prediction(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, save=None, cache=False, export_floor=False)
            prediction.kernel_handle = create_kernel_context(prediction)
            job = prediction_kernel.BatchJob(charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, 5)
            batched = prediction_kernel.run_prediction_kernel_batch(prediction, [job, job])
            if batched is None:
                print("ERROR: Scenario {} kernel batch run failed".format(name))
                failed = True
            else:
                # A batch returns no predict_soc series, so compare only the result fields
                for job_n, entry in enumerate(batched):
                    for index, result_name in enumerate(RESULT_NAMES):
                        tolerance = PARITY_TOLERANCE if result_name in UNROUNDED_RESULTS else ROUNDED_RESULT_TOLERANCE
                        if entry[0] is None or abs(expect[index] - entry[0][index]) > tolerance:
                            print("ERROR: Scenario {}_batch{} mismatch on {}: python {} kernel {}".format(name, job_n, result_name, expect[index], None if entry[0] is None else entry[0][index]))
                            failed = True
                            break
            if failed:
                print("Multi-split sweep failed at seed {} scenario {}".format(seed, pv_scenario))
                print("   charge {} limits {}".format([(w["start"], w["end"]) for w in charge_window], charge_limit))
                print("   export {} limits {}".format([(w["start"], w["end"]) for w in export_window], export_limits))
                break
        if failed:
            break
    print("Multi-split sweep ran {} layouts, {} of which clipped to more than two segments per charge window".format(layouts, over_two))
    if over_two == 0:
        print("ERROR: multi-split sweep never clipped past two segments per charge window - it is not exercising the case it exists for")
        failed = True
    return failed


def build_batch_jobs(my_predbat, rng, count, window_variants=1):
    """Build a list of BatchJob scenarios plus the Prediction they run against.

    window_variants controls how many distinct charge/export window lists the batch draws from, cycled
    by job index (job N uses variant N % window_variants). The default of 1 shares a single list across
    every job, as the real min/max fan-out does when it scans one window at a time. A caller wanting
    per-job window lists - to exercise run_prediction_kernel_batch's identity-keyed window memo, whose
    cache key is id(windows), not its content - passes a larger value.
    """
    apply_random_scenario(my_predbat, rng)
    pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, rng)
    my_predbat.prediction_kernel_enable = True
    prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
    prediction.kernel_handle = create_kernel_context(prediction)

    charge_windows = [make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(2, 5)) for _ in range(window_variants)]
    export_windows = [make_windows(rng, my_predbat.minutes_now, my_predbat.forecast_minutes, rng.randint(2, 5)) for _ in range(window_variants)]
    end_record = my_predbat.forecast_minutes

    jobs = []
    for index in range(count):
        charge_window = charge_windows[index % window_variants]
        export_window = export_windows[index % window_variants]
        charge_limit = [round(rng.uniform(0, my_predbat.soc_max), 2) for _ in charge_window]
        export_limits = [unpack_export_limit(rng.choice([100.0, 99.0, 0.0, round(rng.uniform(1, 99), 1)])) for _ in export_window]
        pv_scenario = rng.choice([PV_SCENARIO_NOMINAL, PV_SCENARIO_PV10, PV_SCENARIO_PV90])
        # Every third job asks for the SoC range over a charge window, as the min/max fan-out does
        range_window = charge_window[index % len(charge_window)] if (index % 3) == 0 else None
        start_step = -1
        end_step = -1
        if range_window is not None:
            start_step = max(int((range_window["start"] - my_predbat.minutes_now) / 5) * 5, 0) // 5
            end_step = int((range_window["end"] - my_predbat.minutes_now) / 5) * 5 // 5
        jobs.append(
            prediction_kernel.BatchJob(
                charge_limit,
                charge_window,
                export_window,
                export_limits,
                pv_scenario,
                end_record,
                5,
                soc_range_start_step=start_step,
                soc_range_end_step=end_step,
                want_range=range_window is not None,
                range_window=range_window,
                # Every other job also asks for the SoC at each export window's end, as optimise_export's
                # nominal trials do, so both shapes of job share a batch
                want_export_end_soc=(index % 2) == 1,
            )
        )
    return prediction, jobs


def build_batch_reference(prediction, jobs):
    """Run one pk_run per job to build the reference results run_prediction_kernel_batch is checked against.

    The SoC series is materialised (unlike the batch path) so the range can be scanned in Python
    exactly as thread_run_prediction_charge_min_max does, and the window-end SoCs read from it exactly
    as the Python fallback does. Returns None if a reference run itself fails.
    """
    reference = []
    for job in jobs:
        single = run_prediction_kernel(prediction, job.charge_limit, job.charge_window, job.export_window, job.export_limits, job.pv_scenario, job.end_record, 5, False)
        if single is None:
            print("ERROR: reference pk_run failed")
            return None
        if job.range_window is None:
            soc_range = (prediction.soc_max, 0)
        else:
            soc_range = prediction.scan_soc_range(single[11], job.range_window)
        export_end = export_end_soc_from_series(single[11], job.export_window, prediction.minutes_now, job.export_limits) if job.want_export_end_soc else None
        reference.append((single, soc_range, export_end))
    return reference


def check_batch_results(jobs, reference, batched, n_threads):
    """Compare one pk_run_batch call's results against the build_batch_reference() reference, returns True on failure"""
    if len(batched) != len(jobs):
        print("ERROR: pk_run_batch returned {} results for {} jobs".format(len(batched), len(jobs)))
        return True

    failed = False
    for index, (result_tuple, soc_range_min, soc_range_max, export_end) in enumerate(batched):
        single, (expect_min, expect_max), expect_export_end = reference[index]
        if export_end != expect_export_end:
            print("ERROR: job {} at {} threads window-end SoCs {} expected {}".format(index, n_threads, export_end, expect_export_end))
            failed = True
        if result_tuple is None:
            print("ERROR: job {} reported a non-zero status at {} threads".format(index, n_threads))
            failed = True
            continue
        for field, name in enumerate(RESULT_NAMES):
            if result_tuple[field] != single[field]:
                print("ERROR: job {} at {} threads differs on {}: batch {} single {}".format(index, n_threads, name, result_tuple[field], single[field]))
                failed = True
        # The batch never materialises the SoC series - that is what makes it affordable. Checked
        # against the single path rather than against an empty dict on its own, so this fails both
        # if the batch starts filling the series and if the reference stopped filling it (which
        # would make the batch's emptiness prove nothing).
        if result_tuple[11] or not single[11]:
            print("ERROR: job {} SoC series: batch has {} entries, single reference has {}".format(index, len(result_tuple[11]), len(single[11])))
            failed = True
        # car_charging_soc_next is recorded at minute 0, before any trial limit can move it, so it is
        # the same value for every job in the fan-out - comparing it job by job pins that the batch
        # assembles it like the single path does, but cannot catch a mis-routed result. That the
        # kernel fills it at all is asserted once per run in run_batch_parity_tests.
        for field, name in [(12, "car_charging_soc_next"), (13, "iboost_next"), (14, "iboost_running"), (15, "iboost_running_solar"), (16, "iboost_running_full")]:
            if result_tuple[field] != single[field]:
                print("ERROR: job {} at {} threads differs on {}: batch {} single {}".format(index, n_threads, name, result_tuple[field], single[field]))
                failed = True
        if soc_range_min != expect_min or soc_range_max != expect_max:
            print("ERROR: job {} at {} threads SoC range {} {} expected {} {}".format(index, n_threads, soc_range_min, soc_range_max, expect_min, expect_max))
            failed = True
    return failed


def run_batch_parity_tests(my_predbat, count=60):
    """Check pk_run_batch matches a loop of pk_run exactly, at every thread count, returns True on failure.

    The batch path is the only one Python will use after this refactor, and it is the only one that
    can run scenarios concurrently, so it is checked against the single-scenario path it replaces
    rather than against the Python engine (which run_random_sweep_tests already pins pk_run against).
    Results must be bit-identical, not merely close: the whole point of the fan-out is that plans do
    not change.
    """
    print("**** Running kernel batch parity tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(4321), count)
    if not prediction.kernel_handle:
        print("ERROR: batch parity kernel context creation failed")
        return True

    reference = build_batch_reference(prediction, jobs)
    if reference is None:
        return True

    failed = False
    # The per-job car_charging_soc_next comparison in check_batch_results is only worth anything if
    # the kernel actually fills that field - otherwise both sides are the Prediction's own baseline
    # copied through, and the comparison is two copies of the same list. Seed 4321 gives this
    # scenario cars; assert it rather than assume it, so changing the seed cannot silently hollow the
    # comparison out.
    if not prediction.num_cars:
        print("ERROR: batch parity scenario has no cars - the car_charging_soc_next comparison is vacuous")
        failed = True
    elif reference[0][0][12][: prediction.num_cars] == prediction.car_charging_soc_next[: prediction.num_cars]:
        print("ERROR: car_charging_soc_next was not filled by the kernel, it is the Prediction's baseline {}".format(prediction.car_charging_soc_next))
        failed = True

    for n_threads in (1, 2, 4, 8):
        batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
        if batched is None:
            print("ERROR: pk_run_batch failed at {} threads".format(n_threads))
            return True
        failed |= check_batch_results(jobs, reference, batched, n_threads)

    if not failed:
        print("Batch parity: {} scenarios bit-identical to pk_run at 1, 2, 4 and 8 threads".format(count))
    return failed


def run_batch_window_variant_tests(my_predbat, count=30, window_variants=6):
    """Check the batch's per-job window marshalling picks the right list, not a cached neighbour's.

    build_batch_jobs's default (window_variants=1) shares one charge/export window list across the
    whole batch, which exercises run_prediction_kernel_batch's window memo only on its cache-hit path:
    every job asks for the same id(windows), so a memo keyed on anything coarser than list identity
    would still pass. Task 4's real fan-out mixes windows freely between jobs, so here several distinct
    window lists are cycled across the jobs (some jobs sharing a list, most not) and checked against the
    same per-scenario pk_run reference run_batch_parity_tests uses - a job that picked up another list's
    start/end arrays would simulate the wrong charge/export times and show up as a wrong result.
    """
    print("**** Running kernel batch window variant tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(9876), count, window_variants=window_variants)
    if not prediction.kernel_handle:
        print("ERROR: batch window variant kernel context creation failed")
        return True

    distinct_charge = len({id(job.charge_window) for job in jobs})
    distinct_export = len({id(job.export_window) for job in jobs})
    if distinct_charge < 2 or distinct_export < 2:
        print("ERROR: batch window variant test only produced {} charge and {} export window list(s) - not exercising the memo".format(distinct_charge, distinct_export))
        return True

    reference = build_batch_reference(prediction, jobs)
    if reference is None:
        return True

    failed = False
    for n_threads in (1, 4):
        batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
        if batched is None:
            print("ERROR: pk_run_batch failed at {} threads".format(n_threads))
            return True
        failed |= check_batch_results(jobs, reference, batched, n_threads)

    if not failed:
        print("Batch window variant parity: {} scenarios across {} charge and {} export window lists bit-identical to pk_run".format(count, distinct_charge, distinct_export))
    return failed


def run_window_setup_cache_tests(my_predbat, seeds=(11, 22, 33), count=36):
    """Check the kernel's window setup carried between jobs of a batch never leaks from one job to another, returns True on failure.

    pk_run_one keeps a thread's window clipping and membership from one job to the next while the next
    job's buffers and enabled-limit pattern are the same. Real fan-outs hand every job of a trial the very
    same lists, so here jobs come in threes that share their charge and export limit lists (as a trial's
    nominal, pv10 and pv90 scenarios do) while the window lists are shared by the whole batch. Between
    trials the limits change the way a trial changes them: one limit moved but still enabled (the carried
    setup applies), a window switched off, everything off, an export window made idle or a freeze (the
    carried setup must not apply). Each batch is compared with the per-job pk_run reference, which never
    carries anything, at every thread count; later seeds build new lists after the earlier ones are freed,
    so a recycled buffer address with different contents is exercised too.
    """
    print("**** Running kernel window setup cache tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    failed = False
    checked = 0
    for seed in seeds:
        rng = random.Random(seed)
        prediction, jobs = build_batch_jobs(my_predbat, rng, count)
        if not prediction.kernel_handle:
            print("ERROR: window setup cache kernel context creation failed")
            return True
        for group in range(0, len(jobs), 3):
            trial = group // 3
            charge_limit = list(jobs[group].charge_limit)
            export_limits = list(jobs[group].export_limits)
            charge_mode = trial % 5
            if charge_limit:
                position = rng.randrange(len(charge_limit))
                if charge_mode == 1:
                    charge_limit[position] = round(rng.uniform(0.1, prediction.soc_max), 2)
                elif charge_mode == 2:
                    charge_limit[position] = 0.0
                elif charge_mode == 3:
                    charge_limit = [0.0] * len(charge_limit)
                elif charge_mode == 4:
                    charge_limit = [round(rng.uniform(0.1, prediction.soc_max), 2) for _ in charge_limit]
            export_mode = (trial // 2) % 4
            if export_limits and export_mode:
                position = rng.randrange(len(export_limits))
                export_limits[position] = unpack_export_limit([0.0, 99.0, 100.0][export_mode - 1])
            for job in jobs[group : group + 3]:
                job.charge_limit = charge_limit
                job.export_limits = export_limits
        reference = build_batch_reference(prediction, jobs)
        if reference is None:
            return True
        for n_threads in (1, 2, 4, 8):
            batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
            if batched is None:
                print("ERROR: pk_run_batch failed at {} threads".format(n_threads))
                return True
            failed |= check_batch_results(jobs, reference, batched, n_threads)
            checked += len(jobs)
    if not failed:
        print("Window setup cache: {} trial scenarios bit-identical to pk_run across limit, window-off and export-mode changes at 1, 2, 4 and 8 threads".format(checked))
    return failed


def run_batch_window_mutation_tests(my_predbat, count=12):
    """Check a batch never reuses window arrays built for a window list before it was changed, returns True on failure.

    run_prediction_kernel_batch takes each window list's start/end arrays from the identity-keyed bounds
    cache, which outlives the batch, so the same list serves batch after batch. That is only sound while
    every change to a window goes through set_window_start/set_window_end, which drop the cache. Here a
    batch warms the cache, every window list is then moved through the setters, and the same list objects
    are run again: the results must equal a fresh batch over deep copies (new lists, nothing cached for
    them) and must differ from the first batch, or the move would not have exercised anything. Different
    lists must also not share arrays, which the window variant tests already pin per batch.
    """
    print("**** Running kernel batch window mutation tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(2468), count, window_variants=2)
    if not prediction.kernel_handle:
        print("ERROR: batch window mutation kernel context creation failed")
        return True

    def summary(results):
        """The comparable part of a batch's results"""
        return [(entry[0][:11], entry[1], entry[2]) if entry[0] is not None else None for entry in results]

    before = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, 1)
    if before is None:
        print("ERROR: batch window mutation first batch failed")
        return True
    before = summary(before)

    moved = set()
    for job in jobs:
        for windows in (job.charge_window, job.export_window):
            if id(windows) in moved:
                continue
            moved.add(id(windows))
            for window in windows[:2]:
                prediction_kernel.set_window_start(window, window["start"] + 15)
                prediction_kernel.set_window_end(window, window["end"] + 15)

    after = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, 1)
    if after is None:
        print("ERROR: batch window mutation second batch failed")
        return True
    after = summary(after)

    copies = {}

    def copied(windows):
        """A deep copy of a window list, one per original so jobs that shared a list still share"""
        if id(windows) not in copies:
            copies[id(windows)] = [dict(window) for window in windows]
        return copies[id(windows)]

    fresh_jobs = []
    for job in jobs:
        fresh = prediction_kernel.BatchJob(
            job.charge_limit,
            copied(job.charge_window),
            copied(job.export_window),
            job.export_limits,
            job.pv_scenario,
            job.end_record,
            5,
            soc_range_start_step=job.soc_range_start_step,
            soc_range_end_step=job.soc_range_end_step,
            want_range=job.want_range,
            range_window=job.range_window,
            want_export_end_soc=job.want_export_end_soc,
        )
        fresh_jobs.append(fresh)
    fresh = prediction_kernel.run_prediction_kernel_batch(prediction, fresh_jobs, 1)
    if fresh is None:
        print("ERROR: batch window mutation fresh batch failed")
        return True
    fresh = summary(fresh)

    failed = False
    if after != fresh:
        bad = [index for index in range(len(jobs)) if after[index] != fresh[index]]
        print("ERROR: after moving the windows through the setters {} job(s) differ from a fresh batch over copies, first job {}".format(len(bad), bad[0]))
        failed = True
    if after == before:
        print("ERROR: moving the windows changed no result, so the test did not exercise the cache")
        failed = True
    if not failed:
        print("Batch window mutation: {} jobs after set_window_start/end match a fresh batch over copies".format(len(jobs)))
    return failed


def kernel_available():
    """Ensure the kernel library is built and loaded, returns (available, required_failure)"""
    if not ensure_kernel_built():
        if os.environ.get("PREDBAT_KERNEL_REQUIRED"):
            print("ERROR: Prediction kernel is required (PREDBAT_KERNEL_REQUIRED) but could not be built/loaded")
            return False, True
        print("WARNING: Prediction kernel not available ({}) - kernel tests SKIPPED".format(prediction_kernel.KERNEL_STATUS))
        return False, False
    return True, False


def run_model_kernel_tests(my_predbat):
    """Run the standard model test suite (run_model_tests) with the C++ prediction kernel enabled.

    Kernel-supported scenarios dispatch their predictions to the C++ kernel and the
    normal model asserts validate the results; unsupported scenarios (cars, iBoost,
    carbon, low-power charge) fall back to the Python engine as in production.
    Returns True on failure.
    """
    available, required_failure = kernel_available()
    if not available:
        return required_failure

    try:
        return run_model_tests(my_predbat, prediction_kernel=True)
    finally:
        my_predbat.prediction_kernel_enable = False


def run_soc_percent_walk_tests():
    """Check the kernel's walk to a SoC's percent bucket gives exactly upper_bound's answer, returns True on failure.

    The hot loop finds the bucket by walking from the previous step's percent instead of bisecting, which
    is only legitimate if it lands on the same bucket from any starting point. pk_verify_soc_percent_walk
    sweeps SoC densely, probes either side of every bucket boundary, and starts each lookup from the
    extremes, a random percent and the previous lookup's answer.
    """
    print("**** Running SoC percent walk tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_verify_soc_percent_walk"):
        print("SKIP: kernel does not expose pk_verify_soc_percent_walk")
        return False
    lib.pk_verify_soc_percent_walk.restype = ctypes.c_int32
    lib.pk_verify_soc_percent_walk.argtypes = [ctypes.c_double, ctypes.c_int32, ctypes.c_uint64]
    failed = False
    for soc_max in (0.5, 2.0, 4.8, 5.0, 9.5, 10.0, 13.5, 20.0, 25.6, 30.0, 100.0):
        for seed in (1, 987654321):
            bad = lib.pk_verify_soc_percent_walk(ctypes.c_double(soc_max), 100000, seed)
            if bad:
                print("ERROR: SoC percent walk disagrees with upper_bound in {} places for soc_max {} (seed {})".format(bad, soc_max, seed))
                failed = True
    if not failed:
        print("SoC percent walk matches upper_bound from every starting percent, boundaries included")
    return failed


def run_soc_percent_table_tests():
    """Check the kernel's SoC percent bucket table is exactly the round_py path it replaced.

    The hot loop maps SoC to a curve percent through precomputed bucket boundaries instead of
    round(soc, 1), which is only legitimate if the two agree for every SoC that can occur. The kernel
    exposes pk_verify_soc_percent_table for this: it sweeps the SoC range and, more importantly,
    probes either side of all 101 boundaries, which is the only place a disagreement could hide.

    A failure here means plans would silently diverge from the Python engine at a bucket edge, so it
    is checked across the range of battery sizes rather than one convenient value.
    """
    print("**** Running SoC percent table tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_verify_soc_percent_table"):
        print("SKIP: kernel does not expose pk_verify_soc_percent_table")
        return False

    lib.pk_verify_soc_percent_table.restype = ctypes.c_int32
    lib.pk_verify_soc_percent_table.argtypes = [ctypes.c_double, ctypes.c_int32]
    failed = False
    # Spread of real battery capacities, including awkward non-round ones where the percent
    # boundaries do not line up with tidy SoC values
    for soc_max in (0.5, 2.0, 4.8, 5.0, 9.5, 10.0, 13.5, 20.0, 25.6, 30.0, 100.0):
        bad = lib.pk_verify_soc_percent_table(ctypes.c_double(soc_max), 200000)
        if bad:
            print("ERROR: SoC percent table disagrees with round_py in {} places for soc_max {}".format(bad, soc_max))
            failed = True
    if not failed:
        print("SoC percent table matches round_py for every sampled SoC and every bucket boundary")
    return failed


def run_soc_table_memo_tests(my_predbat):
    """Check contexts built with alternating battery sizes each hold their own size's SoC percent table.

    pk_context_create copies the table from a memo keyed on soc_max instead of rebuilding it per
    context (about half a millisecond each, ~31 times a plan). A memo that handed one size's table to
    another would move SoC-to-percent bucket edges and so the charge curve the kernel reads. The sizes
    are interleaved so each lookup follows a build for a different size, every context's table is
    compared bit for bit with a fresh build, and each size is also run through both engines.
    """
    print("**** Running SoC table memo tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_verify_context_soc_table"):
        print("SKIP: kernel does not expose pk_verify_context_soc_table")
        return False
    lib.pk_verify_context_soc_table.restype = ctypes.c_int32
    lib.pk_verify_context_soc_table.argtypes = [ctypes.c_int64]

    saved_soc_max = my_predbat.soc_max
    saved_soc_kw = my_predbat.soc_kw
    saved_enable = my_predbat.prediction_kernel_enable
    failed = False
    try:
        pv_step, pv10_step, load_step, load10_step = make_step_data(my_predbat, pv_kw=2.0, load_kw=0.6)
        charge_window = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 240, "average": 7.5}]
        export_window = [{"start": my_predbat.minutes_now + 600, "end": my_predbat.minutes_now + 720, "average": 30.0}]
        my_predbat.prediction_kernel_enable = True
        for round_n in range(2):
            for soc_max in (9.5, 13.5, 4.8, 13.5, 25.6, 9.5):
                my_predbat.soc_max = soc_max
                my_predbat.soc_kw = soc_max / 2
                prediction = Prediction(my_predbat, pv_step, pv10_step, load_step, load10_step)
                if not prediction.kernel_handle:
                    print("ERROR: SoC table memo context creation failed for soc_max {}".format(soc_max))
                    return True
                bad = lib.pk_verify_context_soc_table(prediction.kernel_handle)
                if bad:
                    print("ERROR: round {} soc_max {}: context SoC table differs from a fresh build in {} entries".format(round_n, soc_max, bad))
                    failed = True
                charge_limit = [soc_max * 0.8]
                export_limits = [30.0]
                failed |= dual_run("soc_table_memo_{}_{}".format(round_n, soc_max), my_predbat, pv_step, pv10_step, load_step, load10_step, charge_limit, charge_window, export_window, export_limits, PV_SCENARIO_NOMINAL, my_predbat.forecast_minutes)
                my_predbat.prediction_kernel_enable = True
    finally:
        my_predbat.soc_max = saved_soc_max
        my_predbat.soc_kw = saved_soc_kw
        my_predbat.prediction_kernel_enable = saved_enable
    if not failed:
        print("SoC table memo: every context held its own soc_max's table and matched the Python engine")
    return failed


def run_round_py_tests():
    """Check the kernel's arithmetic round_py gives exactly the snprintf+strtod result it replaces.

    round_py mirrors CPython's round(x, n) and feeds the SoC series, the SoC range of a charge window,
    the window-end SoCs, iBoost and car SoCs. Its fast path is only legitimate if it is bit-identical to
    the correctly-rounded string round trip for every value that can reach it, so the kernel's
    pk_verify_round_py hook sweeps random values of every magnitude, probes a few representable steps either side of
    each decimal tie, and checks exact binary ties and signed zeros, for 0 to 6 digits.
    """
    print("**** Running kernel round_py tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_verify_round_py"):
        print("SKIP: kernel does not expose pk_verify_round_py")
        return False
    lib.pk_verify_round_py.restype = ctypes.c_int32
    lib.pk_verify_round_py.argtypes = [ctypes.c_int32, ctypes.c_uint64]
    failed = False
    for seed in (1, 20260824, 987654321):
        bad = lib.pk_verify_round_py(300000, seed)
        if bad:
            print("ERROR: kernel round_py differs from snprintf+strtod in {} cases (seed {})".format(bad, seed))
            failed = True
    if not failed:
        print("Kernel round_py matches snprintf+strtod bit for bit, ties and signed zeros included")
    return failed


def run_scratch_reuse_tests(my_predbat, batches=10):
    """Check a thread builds its scratch buffers once, not once per batch, returns True on failure.

    The scratch vectors are the only heap allocation a simulation makes - roughly 70KB once they have
    grown to n_steps - and a benchmark plan issues around 25,000 batch calls, so paying that per call
    is the difference between the allocator and the arithmetic being the bottleneck. The kernel
    exposes pk_scratch_construct_count for this: the count must stop growing with the number of
    batches rather than tracking it.
    """
    print("**** Running kernel scratch reuse tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_scratch_construct_count"):
        print("SKIP: kernel does not expose pk_scratch_construct_count")
        return False

    lib.pk_scratch_construct_count.restype = ctypes.c_int64
    lib.pk_scratch_construct_count.argtypes = []

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(99), 4)
    if not prediction.kernel_handle:
        print("ERROR: scratch reuse kernel context creation failed")
        return True

    # One batch first, so any first-touch allocation is already paid before the count is taken
    prediction_kernel.run_prediction_kernel_batch(prediction, jobs, 1)
    before = lib.pk_scratch_construct_count()
    for _ in range(batches):
        if prediction_kernel.run_prediction_kernel_batch(prediction, jobs, 1) is None:
            print("ERROR: scratch reuse batch call failed")
            return True
    grew = lib.pk_scratch_construct_count() - before

    if grew:
        print("ERROR: {} batches built {} scratch buffers - they should be reused, not rebuilt per call".format(batches, grew))
        return True
    print("Scratch reuse: {} batches on one thread built 0 further scratch buffers".format(batches))
    return False


def run_scratch_cross_context_tests(my_predbat, rounds=3):
    """Check a reused scratch cannot leak between contexts of different sizes, returns True on failure.

    One scratch now serves every batch a thread ever runs, and Predbat builds a fresh context each
    plan cycle - with a different n_steps whenever forecast_minutes changes. The buffers are only safe
    to reuse because every field is fully rewritten before it is read: build_window_membership assigns
    exactly n_steps entries and the clip helpers clear before pushing. If that ever stopped holding, a
    large context followed by a small one would read the large one's tail.

    So the contexts are deliberately run largest-first and then interleaved, and each must keep
    returning what it returned on its own.
    """
    print("**** Running kernel scratch cross-context tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    saved_forecast = my_predbat.forecast_minutes
    try:
        cases = []
        # Largest first: a later, smaller context is the one that would read a stale tail
        for forecast_minutes in (48 * 60, 12 * 60):
            my_predbat.forecast_minutes = forecast_minutes
            prediction, jobs = build_batch_jobs(my_predbat, random.Random(forecast_minutes), 6)
            if not prediction.kernel_handle:
                print("ERROR: cross-context kernel context creation failed for {} minutes".format(forecast_minutes))
                return True
            cases.append((forecast_minutes, prediction, jobs, build_batch_reference(prediction, jobs)))

        failed = False
        for round_n in range(rounds):
            for forecast_minutes, prediction, jobs, reference in cases:
                batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, 1)
                if batched is None:
                    print("ERROR: cross-context batch call failed for {} minutes".format(forecast_minutes))
                    return True
                for index, (result_tuple, soc_range_min, soc_range_max, export_end) in enumerate(batched):
                    single, (expect_min, expect_max), expect_export_end = reference[index]
                    if export_end != expect_export_end:
                        print("ERROR: round {} {} minutes job {} window-end SoCs {} want {}".format(round_n, forecast_minutes, index, export_end, expect_export_end))
                        failed = True
                    if result_tuple is None:
                        print("ERROR: round {} {} minutes job {} reported a non-zero status".format(round_n, forecast_minutes, index))
                        failed = True
                        continue
                    for field, name in enumerate(RESULT_NAMES):
                        if result_tuple[field] != single[field]:
                            print("ERROR: round {} {} minutes job {} differs on {}: got {} want {}".format(round_n, forecast_minutes, index, name, result_tuple[field], single[field]))
                            failed = True
                    if soc_range_min != expect_min or soc_range_max != expect_max:
                        print("ERROR: round {} {} minutes job {} SoC range {} {} want {} {}".format(round_n, forecast_minutes, index, soc_range_min, soc_range_max, expect_min, expect_max))
                        failed = True
            if failed:
                break

        if not failed:
            print("Scratch cross-context: {} rounds interleaving {} and {} minute contexts, all identical".format(rounds, cases[0][0], cases[1][0]))
        return failed
    finally:
        my_predbat.forecast_minutes = saved_forecast


def run_worker_reuse_tests(my_predbat, batches=10, n_threads=4):
    """Check threaded batches reuse parked workers instead of starting new ones, returns True on failure.

    A benchmark plan issues ~25,000 threaded batch calls with a median of six jobs each. Starting a
    thread per lane per call measured 201,545 threads and 1.5s of a 26s plan - more than the
    parallelism was returning, which is why threading was worth 1.6% before the pool. The kernel
    exposes pk_worker_thread_count for this: once warm, the count must stop growing with the number of
    batches.
    """
    print("**** Running kernel worker reuse tests ****")
    lib = prediction_kernel.KERNEL_LIB
    if not lib or not hasattr(lib, "pk_worker_thread_count"):
        print("SKIP: kernel does not expose pk_worker_thread_count")
        return False

    lib.pk_worker_thread_count.restype = ctypes.c_int64
    lib.pk_worker_thread_count.argtypes = []

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(1234), 8)
    if not prediction.kernel_handle:
        print("ERROR: worker reuse kernel context creation failed")
        return True

    # Warm first, so the pool has grown to n_threads before the count is taken
    prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
    before = lib.pk_worker_thread_count()
    for _ in range(batches):
        if prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads) is None:
            print("ERROR: worker reuse batch call failed")
            return True
    grew = lib.pk_worker_thread_count() - before

    if grew:
        print("ERROR: {} batches at {} threads started {} more workers - they should be reused, not restarted per call".format(batches, n_threads, grew))
        return True
    print("Worker reuse: {} batches at {} threads started 0 further workers".format(batches, n_threads))
    return False


def compare_batch_to_reference(label, batched, reference):
    """Compare a batch's results against a per-job pk_run reference, returns True on failure"""
    failed = False
    for index, (result_tuple, soc_range_min, soc_range_max, export_end) in enumerate(batched):
        single, (expect_min, expect_max), expect_export_end = reference[index]
        if export_end != expect_export_end:
            print("ERROR: {} job {} window-end SoCs {} want {}".format(label, index, export_end, expect_export_end))
            failed = True
        if result_tuple is None:
            print("ERROR: {} job {} reported a non-zero status".format(label, index))
            failed = True
            continue
        for field, name in enumerate(RESULT_NAMES):
            if result_tuple[field] != single[field]:
                print("ERROR: {} job {} differs on {}: got {} want {}".format(label, index, name, result_tuple[field], single[field]))
                failed = True
        if soc_range_min != expect_min or soc_range_max != expect_max:
            print("ERROR: {} job {} SoC range {} {} want {} {}".format(label, index, soc_range_min, soc_range_max, expect_min, expect_max))
            failed = True
    return failed


def run_pool_lane_tests(my_predbat):
    """Check lane allocation across batch and pool sizes, returns True on failure.

    The pool is sized by the largest thread count it has been asked for and never shrinks, so most
    batches use fewer lanes than there are workers - the median batch is six jobs against a pool built
    for more. Idle workers must sit out without touching the completion count, and a batch must never
    wait on a lane that was never dispatched. These combinations walk a batch smaller than the pool,
    the pool growing, the pool being asked for less than it has, and the single-job and single-thread
    bypasses.
    """
    print("**** Running kernel pool lane tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(2468), 8)
    if not prediction.kernel_handle:
        print("ERROR: pool lane kernel context creation failed")
        return True
    reference = build_batch_reference(prediction, jobs)

    failed = False
    for n_threads, n_jobs in ((16, 3), (8, 8), (2, 8), (16, 8), (4, 1), (1, 8), (3, 8)):
        subset = jobs[:n_jobs]
        batched = prediction_kernel.run_prediction_kernel_batch(prediction, subset, n_threads)
        if batched is None:
            print("ERROR: pool lane batch failed at {} threads {} jobs".format(n_threads, n_jobs))
            return True
        failed |= compare_batch_to_reference("threads={} jobs={}".format(n_threads, n_jobs), batched, reference[:n_jobs])

    if not failed:
        print("Pool lanes: 7 thread/job combinations all bit-identical to pk_run")
    return failed


def run_pool_concurrency_tests(my_predbat, rounds=400, n_threads=8):
    """Check two Python threads can dispatch batches at once, returns True on failure.

    ctypes releases the GIL, so predbat could enter pk_run_batch from two threads simultaneously. One
    shared pool cannot serve two batches at once - the published job pointers would race - so dispatch
    is serialised by a mutex. Nothing does this today, which is why it needs a test rather than an
    assumption: each thread checks its own job set against its own reference, so a crossed batch shows
    up as wrong values, not just a crash.

    The round count is load-bearing and was chosen by mutation, not taste. With the dispatch mutex
    deleted, 25 rounds over 4 lanes passes happily - the GIL keeps the two callers from overlapping
    often enough for the race to land - while 400 rounds over 8 lanes deadlocks within seconds and is
    caught by the join timeout below. The healthy case costs no measurable time either way, so do not
    trim these numbers to make the suite look faster.
    """
    print("**** Running kernel pool concurrency tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    sets = []
    for seed in (11, 22):
        prediction, jobs = build_batch_jobs(my_predbat, random.Random(seed), 6)
        if not prediction.kernel_handle:
            print("ERROR: pool concurrency kernel context creation failed")
            return True
        sets.append((prediction, jobs, build_batch_reference(prediction, jobs)))

    errors = []

    def hammer(label, prediction, jobs, reference):
        """Run many batches on one context and record any mismatch against its own reference"""
        for _ in range(rounds):
            batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
            if batched is None:
                errors.append("{}: batch call failed".format(label))
                return
            if compare_batch_to_reference(label, batched, reference):
                errors.append("{}: result mismatch".format(label))
                return

    workers = [threading.Thread(target=hammer, args=("concurrent-{}".format(n), prediction, jobs, reference)) for n, (prediction, jobs, reference) in enumerate(sets)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=120)
    for worker in workers:
        if worker.is_alive():
            print("ERROR: concurrent dispatch did not finish within 120s - suspect a deadlock")
            return True

    if errors:
        for error in errors:
            print("ERROR: {}".format(error))
        return True
    print("Pool concurrency: 2 threads x {} batches, all bit-identical to pk_run".format(rounds))
    return False


def run_pool_fork_tests(my_predbat, n_threads=4, timeout_s=60):
    """Check a batch still runs in a forked child, returns True on failure.

    Threads do not survive fork(), so a child inherits a pool whose workers do not exist. Without the
    pthread_atfork handler that drops the pool, the child's first batch waits forever on lanes that
    will never report - a hang, not a crash, which is why this test kills the child on a deadline and
    treats the timeout as the failure rather than waiting on it.
    """
    print("**** Running kernel pool fork tests ****")
    if not prediction_kernel.KERNEL_HAS_BATCH:
        print("SKIP: kernel does not expose pk_run_batch")
        return False

    if not hasattr(os, "fork"):
        print("SKIP: platform has no fork()")
        return False

    prediction, jobs = build_batch_jobs(my_predbat, random.Random(3690), 6)
    if not prediction.kernel_handle:
        print("ERROR: pool fork kernel context creation failed")
        return True
    reference = build_batch_reference(prediction, jobs)

    # Warm the pool in the parent, so the child inherits one whose workers are gone
    if prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads) is None:
        print("ERROR: pool fork parent warm-up batch failed")
        return True

    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        # Child: os._exit throughout, so the parent's buffers are never flushed twice
        try:
            batched = prediction_kernel.run_prediction_kernel_batch(prediction, jobs, n_threads)
            if batched is None:
                os._exit(3)
            os._exit(1 if compare_batch_to_reference("fork-child", batched, reference) else 0)
        except BaseException:
            os._exit(2)

    deadline = time.time() + timeout_s
    status = None
    while time.time() < deadline:
        waited, raw_status = os.waitpid(pid, os.WNOHANG)
        if waited == pid:
            status = raw_status
            break
        time.sleep(0.05)

    if status is None:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        print("ERROR: forked child did not finish within {}s - the inherited pool deadlocked".format(timeout_s))
        return True
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        print("ERROR: forked child exited with status {} (1 = mismatch, 2 = exception, 3 = batch failed)".format(status))
        return True

    print("Pool fork: a batch in a forked child matched pk_run")
    return False


def run_kernel_parity_tests(my_predbat):
    """Compare the C++ prediction kernel against the Python engine, returns True on failure"""
    print("**** Running kernel parity tests ****")

    available, required_failure = kernel_available()
    if not available:
        return required_failure

    state = snapshot_scenario_state(my_predbat)
    saved_switch = my_predbat.get_arg(CAR_CANCEL_SWITCH, False)
    saved_export_rate = my_predbat.get_arg(CAR_CANCEL_EXPORT_RATE, 0.0)
    try:
        failed = run_marshalling_tests()
        failed |= run_soc_percent_table_tests()
        failed |= run_soc_percent_walk_tests()
        failed |= run_soc_table_memo_tests(my_predbat)
        failed |= run_round_py_tests()
        failed |= run_cancel_context_tests()
        failed |= run_edge_case_tests(my_predbat)
        failed |= run_export_floor_parity_tests(my_predbat)
        if not failed:
            failed |= run_random_sweep_tests(my_predbat)
        if not failed:
            failed |= run_clipping_parity_tests(my_predbat)
        if not failed:
            failed |= run_multi_split_parity_tests(my_predbat)
        if not failed:
            failed |= run_batch_parity_tests(my_predbat)
        if not failed:
            failed |= run_batch_window_variant_tests(my_predbat)
        if not failed:
            failed |= run_window_setup_cache_tests(my_predbat)
        if not failed:
            failed |= run_batch_window_mutation_tests(my_predbat)
        if not failed:
            failed |= run_scratch_reuse_tests(my_predbat)
        if not failed:
            failed |= run_scratch_cross_context_tests(my_predbat)
        if not failed:
            failed |= run_worker_reuse_tests(my_predbat)
        if not failed:
            failed |= run_pool_lane_tests(my_predbat)
        if not failed:
            failed |= run_pool_concurrency_tests(my_predbat)
        if not failed:
            failed |= run_pool_fork_tests(my_predbat)
    finally:
        set_car_cancel_switch(my_predbat, saved_switch)
        set_car_cancel_export_rate(my_predbat, saved_export_rate)
        restore_scenario_state(my_predbat, state)

    if failed:
        print("**** Kernel parity tests FAILED ****")
    else:
        print("**** Kernel parity tests passed ****")
    return failed
