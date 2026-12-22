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
Dynamic load car-not-charging detection.

With octopus_intelligent_dynamic on (the default), an Octopus Intelligent car inside one of its dispatch slots that is not actually
charging has every future slot cancelled (kwh 0, which releases "Hold for car" and the predicted car
load) and, for an Octopus Intelligent dispatch, loses the dispatch's cheap rate too - so the house
battery is not planned around a slot Octopus may bill at the full rate. The cancellation is
re-derived every cycle and ends as soon as the car leaves its slots or starts charging again.

Evidence is car_charging_now when it is a real entity (2 minute grace), otherwise the low-load test
when the car is inside the CT clamp (10 minute grace), otherwise nothing. Only slots Octopus
Intelligent charging built are affected - Predbat-led charging is never cancelled.
"""

import copy
import shutil
import tempfile
from datetime import datetime, timedelta

from tests.test_infra import run_async, MockStorageComponents, make_test_storage

TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
SENSOR = "binary_sensor.car_charging_now_test"
SENSOR_1 = "binary_sensor.car_charging_now_test_1"
LOAD_POWER = ["sensor.load_power_test_0", "sensor.load_power_test_1"]
LOAD_POWER_EXTRA = "sensor.load_power_test_bypass"

STATE_FIELDS = (
    "num_cars",
    "minutes_now",
    "now_utc_real",
    "now_utc",
    "car_charging_slots",
    "car_energy_reported_load",
    "car_charging_threshold",
    "battery_rate_max_discharge",
    "load_last_period",
    "metric_dynamic_load_adjust",
    "octopus_intelligent_dynamic",
    "dynamic_load_car_run",
    "dynamic_load_car_charge_from",
    "dynamic_load_car_confirmed",
    "dynamic_load_car_confirmed_periods",
    "octopus_slots_planned",
    "octopus_slots_held",
    "dynamic_load_car_saved",
    "octopus_slots",
    "io_adjusted",
    "rate_max_base",
    "rate_min_base",
    "forecast_minutes",
    "update_pending",
    "dynamic_load_car_since",
    "dynamic_load_car_cancelled",
    "car_cancelled_for_export",
    "dynamic_load_car_sensors",
    "dynamic_load_car_warned",
    "dynamic_load_car_warned_iog_off",
    "dynamic_load_car_warned_dynamic_off",
    "dynamic_load_car_effective",
    "dynamic_load_car_stripped",
    "load_minutes",
    "octopus_intelligent_trust_slots",
    "car_force_hold_until",
    "plan_replace_forced",
)


def _slots():
    """
    Fresh car slots as the fetch would rebuild them each cycle: one dispatch in progress from 13:50 - so the
    3 minute start band has passed by 14:00, where most tests start - and a later one from 15:00.
    """
    return [{"start": 830, "end": 870, "kwh": 3.5, "octopus": True}, {"start": 900, "end": 930, "kwh": 3.5, "octopus": True}]


def _at(my_predbat, minute, seconds=0):
    """
    Move the clock to minute past midnight (plus seconds), as update_time() would: minutes_now is
    floored to the 5 minute PREDICT_STEP while now_utc_real stays exact.
    """
    my_predbat.now_utc_real = my_predbat.midnight_utc + timedelta(minutes=minute, seconds=seconds)
    my_predbat.minutes_now = int(minute / 5) * 5
    return my_predbat.now_utc_real


def _cycle(my_predbat, minute, seconds=0, slots=None, save=True, read_at=None):
    """
    One fetch cycle for car 0: rebuild its slots, then run the early (pre-rates) check. The sensors are read
    at read_at, by default at the cycle's own clock rather than the wall clock.
    """
    _at(my_predbat, minute, seconds)
    my_predbat.car_charging_slots = [copy.deepcopy(slots if slots is not None else _slots())] + [[] for _ in range(my_predbat.num_cars - 1)]
    return my_predbat.dynamic_load_car_check(save=save, read_at=read_at if read_at is not None else my_predbat.now_utc_real)


def _sensor(my_predbat, state):
    """
    Point car_charging_now at a real entity reporting state, or remove the entity when state is None.
    """
    if state is None:
        my_predbat.args.pop("car_charging_now", None)
        my_predbat.dynamic_load_car_refresh_sensors()
        return
    my_predbat.args["car_charging_now"] = SENSOR
    my_predbat.ha_interface.dummy_items[SENSOR] = state
    my_predbat.dynamic_load_car_refresh_sensors()


def _reset(my_predbat):
    """
    A single car with dynamic load on and no detection state carried over.
    """
    my_predbat.num_cars = 1
    my_predbat.metric_dynamic_load_adjust = False
    my_predbat.octopus_intelligent_dynamic = True
    my_predbat.dynamic_load_car_run = {}
    my_predbat.dynamic_load_car_charge_from = {}
    my_predbat.dynamic_load_car_confirmed = {}
    my_predbat.dynamic_load_car_confirmed_periods = {}
    my_predbat.octopus_slots_planned = {}
    my_predbat.octopus_slots_held = {}
    my_predbat.dynamic_load_car_saved = {}
    my_predbat.car_energy_reported_load = False
    my_predbat.car_charging_threshold = 3.0 / 60.0
    my_predbat.battery_rate_max_discharge = 5.0 / 60.0
    my_predbat.load_last_period = 3.0
    my_predbat.dynamic_load_car_since = {}
    my_predbat.dynamic_load_car_cancelled = {}
    my_predbat.car_cancelled_for_export = {}
    my_predbat.dynamic_load_car_effective = {}
    my_predbat.update_pending = False
    my_predbat.octopus_intelligent_trust_slots = True
    my_predbat.load_minutes = {0: 10.0, 5: 9.9}


def _kwh(my_predbat):
    """
    kWh of car 0's slots after the check.
    """
    return [slot["kwh"] for slot in my_predbat.car_charging_slots[0]]


def _check(name, condition, detail=""):
    """
    Print an error for a failed condition and return whether it failed.
    """
    if not condition:
        print("ERROR: {} {}".format(name, detail))
        return True
    return False


def _run(my_predbat):
    """
    The individual scenarios.
    """
    failed = False
    saved_sensor = my_predbat.args.get("car_charging_now", None)
    had_sensor = "car_charging_now" in my_predbat.args

    try:
        # Sensor: two minutes of "not charging" inside a slot cancels this and every later slot
        print("Test 1: car_charging_now off for 2 minutes cancels the slots")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        changed = _cycle(my_predbat, 840, 10)
        failed |= _check("t1 first sighting", not changed and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        changed = _cycle(my_predbat, 841, 30)
        failed |= _check("t1 inside grace", not changed and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        # Nothing withdrawn yet, so the incumbent plan is still comparable and must compete on its metric
        failed |= _check("t1 no forced replace inside grace", not my_predbat.plan_replace_forced, "forced {}".format(my_predbat.plan_replace_forced))
        changed = _cycle(my_predbat, 842, 10)
        failed |= _check("t1 after grace", changed and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        # The dispatch rate has gone, so the plan made at it must not be kept on its metric (#6361)
        failed |= _check("t1 cancel forces the next replan to take the new plan", my_predbat.plan_replace_forced, "forced {}".format(my_predbat.plan_replace_forced))
        changed = _cycle(my_predbat, 845)
        failed |= _check("t1 stays cancelled without a second replan", (not changed) and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        # Charging again resets straight away
        print("Test 2: car_charging_now on again resumes the slots")
        _sensor(my_predbat, "on")
        changed = _cycle(my_predbat, 847)
        failed |= _check("t2 resume", changed and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        # Resuming restores the rate, so a replan competes normally - calculate_plan() clears the flag, not the check
        my_predbat.plan_replace_forced = False
        _cycle(my_predbat, 848)
        failed |= _check("t2 resumed car does not force a replace", not my_predbat.plan_replace_forced, "forced {}".format(my_predbat.plan_replace_forced))

        # Leaving the slots resets, even though the car is still not charging
        print("Test 3: leaving the car slots resets the cancellation")
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 850)
        _cycle(my_predbat, 855)
        failed |= _check("t3 cancelled first", _kwh(my_predbat) == [0, 0], "kwh {}".format(_kwh(my_predbat)))
        changed = _cycle(my_predbat, 875)
        failed |= _check("t3 reset outside slot", changed and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t3 since cleared", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))

        # Unknown readings neither start the clock nor clear a cancellation
        print("Test 4: unavailable car_charging_now is no evidence either way")
        _reset(my_predbat)
        _sensor(my_predbat, "unavailable")
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 850)
        failed |= _check("t4 no cancel on unknown", _kwh(my_predbat) == [3.5, 3.5] and my_predbat.dynamic_load_car_since.get(0) is None, "kwh {}".format(_kwh(my_predbat)))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 850)
        _cycle(my_predbat, 855)
        _sensor(my_predbat, "unavailable")
        changed = _cycle(my_predbat, 860)
        failed |= _check("t4 unknown keeps cancellation", (not changed) and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        # An unknown stretch is no evidence either way: the car may have been charging through it, so a
        # "not charging" reading after it starts a fresh grace period rather than resuming the old one
        print("Test 4c: an unavailable reading restarts the grace clock")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 840)
        _sensor(my_predbat, "unavailable")
        _cycle(my_predbat, 841)
        _sensor(my_predbat, "off")
        changed = _cycle(my_predbat, 842, 30)
        failed |= _check("t4c not cancelled on the old sighting", (not changed) and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        changed = _cycle(my_predbat, 844, 30)
        failed |= _check("t4c cancelled after a fresh grace", changed and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        # A static literal is not a sensor, and without the CT clamp there is no load evidence either
        # A configured entity HA does not have (deleted, renamed, integration reloading) resolves to the
        # read's default - that must be no evidence, not a "not charging" reading (#5229 review)
        print("Test 4b: a car_charging_now entity missing from HA is no evidence")
        _reset(my_predbat)
        my_predbat.args["car_charging_now"] = "binary_sensor.car_charging_now_missing"
        my_predbat.ha_interface.dummy_items.pop("binary_sensor.car_charging_now_missing", None)
        my_predbat.dynamic_load_car_refresh_sensors()
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 850)
        failed |= _check("t4b missing entity", _kwh(my_predbat) == [3.5, 3.5] and my_predbat.dynamic_load_car_since.get(0) is None, "kwh {} since {}".format(_kwh(my_predbat), my_predbat.dynamic_load_car_since.get(0)))

        print("Test 5: a literal car_charging_now is not evidence")
        _reset(my_predbat)
        my_predbat.args["car_charging_now"] = "off"
        my_predbat.dynamic_load_car_refresh_sensors()
        my_predbat.load_last_period = 0.2
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 860)
        failed |= _check("t5 literal ignored", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))

        # Load method: only when the car is inside the CT clamp, and only after 10 minutes
        print("Test 6: low load inside the CT clamp cancels 10 minutes into the dispatch")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        dispatch_1400 = [{"start": 840, "end": 870, "kwh": 3.5, "octopus": True}]
        _cycle(my_predbat, 840, slots=dispatch_1400)
        changed = _cycle(my_predbat, 845, slots=dispatch_1400)
        failed |= _check("t6 not at 5 minutes", (not changed) and _kwh(my_predbat) == [3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        changed = _cycle(my_predbat, 850, slots=dispatch_1400)
        failed |= _check("t6 cancels at 10 minutes", changed and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        my_predbat.load_last_period = 4.0
        changed = _cycle(my_predbat, 855, slots=dispatch_1400)
        failed |= _check("t6 load back up resumes", changed and _kwh(my_predbat) == [3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        # A load_forecast-only install has no load_today history and a hard-coded load_last_period of 0,
        # which is not evidence of anything (#5229 review)
        print("Test 6c: no load history is not low-load evidence")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_minutes = {}
        my_predbat.load_last_period = 0
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 855)
        failed |= _check("t6c no load data", _kwh(my_predbat) == [3.5, 3.5] and my_predbat.dynamic_load_car_since.get(0) is None, "kwh {}".format(_kwh(my_predbat)))

        print("Test 6b: the load test is not used just after midnight, when load_today resets")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        early_slots = [{"start": 0, "end": 30, "kwh": 3.5, "octopus": True}]
        _cycle(my_predbat, 0, slots=early_slots)
        _cycle(my_predbat, 5, slots=early_slots)
        failed |= _check("t6b no clock before 00:05", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))

        print("Test 7: low load with the car outside the CT clamp is not evidence")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = False
        my_predbat.load_last_period = 0.5
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 860)
        failed |= _check("t7 no load evidence outside CT", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))

        print("Test 8: a wired sensor wins over the load test")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 860)
        failed |= _check("t8 sensor says charging", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))

        print("Test 9: octopus_intelligent_dynamic off does nothing and clears state")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 845)
        my_predbat.octopus_intelligent_dynamic = False
        changed = _cycle(my_predbat, 850)
        failed |= _check("t9 off", changed and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 10: compare.py runs (save=False) apply the cancellation but do not advance it")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 840, save=False)
        failed |= _check("t10 no clock started", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 845)
        _cycle(my_predbat, 850, save=False)
        failed |= _check("t10 applied when saved state is cancelled", _kwh(my_predbat) == [0, 0], "kwh {}".format(_kwh(my_predbat)))
        # A car that has since resumed charging, or left its slot, is not cancelled in a comparison run
        # just because the live state has not been re-derived yet (#5229 review)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 851, save=False)
        failed |= _check("t10 not applied once charging again", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 875, save=False)
        failed |= _check("t10 not applied outside the slot", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))
        failed |= _check("t10 saved state untouched", my_predbat.dynamic_load_car_cancelled.get(0, False), "cancelled {}".format(my_predbat.dynamic_load_car_cancelled))
        # ...and the rates in that comparison run follow the same decision as its slots (#5229 review)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 851, save=False)
        failed |= _check("t10 comparison rates follow the run's own decision", my_predbat.dynamic_load_car_effective.get(0) is False, "effective {}".format(my_predbat.dynamic_load_car_effective))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 852, save=False)
        failed |= _check("t10 comparison rates cancelled with its slots", my_predbat.dynamic_load_car_effective.get(0) is True and _kwh(my_predbat) == [0, 0], "effective {} kwh {}".format(my_predbat.dynamic_load_car_effective, _kwh(my_predbat)))

        # Predbat-led charging is a different mechanism: Predbat itself decides when the car charges, and
        # its slot sensor drives the charger - cancelling it would stop the very charge it is waiting to
        # see. Only slots Octopus Intelligent charging built are ever cancelled.
        print("Test 11: a car Predbat plans itself is never cancelled, by the sensor or the load")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        own = [{"start": 840, "end": 870, "kwh": 3.5}, {"start": 900, "end": 930, "kwh": 3.5}]
        _cycle(my_predbat, 840, slots=own)
        changed = _cycle(my_predbat, 850, slots=own)
        failed |= _check("t11 sensor", (not changed) and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        _cycle(my_predbat, 840, slots=own)
        _cycle(my_predbat, 855, slots=own)
        failed |= _check("t11 load", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))

        # Every car is decided in the one call, including one whose slots have gone this cycle
        print("Test 11a: a cancelled car with no slots this cycle is cleared")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 845)
        changed = _cycle(my_predbat, 850, slots=[])
        failed |= _check("t11a cleared", changed and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} cancelled {}".format(changed, my_predbat.dynamic_load_car_cancelled))

        # car_charging_slots shorter than num_cars must not raise out of the fetch (#5229 review)
        print("Test 11b: fewer car slot lists than cars")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        _at(my_predbat, 840)
        my_predbat.num_cars = 2
        my_predbat.dynamic_load_car_cancelled = {1: True}
        my_predbat.car_charging_slots = [_slots()]
        try:
            my_predbat.dynamic_load_car_check(save=False)
            my_predbat.dynamic_load_car_cancelled = {1: True}
            my_predbat.dynamic_load_car_check()
        except IndexError as exc:
            failed |= _check("t11b no IndexError", False, str(exc))

        failed |= _run_edges(my_predbat)
        failed |= _run_rates(my_predbat)
        failed |= _run_poll(my_predbat)
        failed |= _run_untrusted(my_predbat)
        failed |= _run_kwh_cancelled(my_predbat)
        failed |= _run_confirmed_half_hour(my_predbat)
        failed |= _run_short_dispatch(my_predbat)
        failed |= _run_persistence(my_predbat)
        failed |= _run_any_car(my_predbat)
    finally:
        if had_sensor:
            my_predbat.args["car_charging_now"] = saved_sensor
        else:
            my_predbat.args.pop("car_charging_now", None)
        my_predbat.ha_interface.dummy_items.pop(SENSOR, None)
        my_predbat.ha_interface.dummy_items.pop(SENSOR_1, None)

    return failed


def _sensors(my_predbat, state_0, state_1):
    """
    Two cars, each with its own car_charging_now entity reporting the given state.
    """
    my_predbat.num_cars = 2
    my_predbat.args["car_charging_now"] = [SENSOR, SENSOR_1]
    my_predbat.ha_interface.dummy_items[SENSOR] = state_0
    my_predbat.ha_interface.dummy_items[SENSOR_1] = state_1
    my_predbat.dynamic_load_car_refresh_sensors()


def _run_any_car(my_predbat):
    """
    Any car charging confirms an Octopus car's dispatch. Octopus links the dispatch to one car, but with
    two chargers Predbat cannot tell which one that car is plugged into - automatic charger set-up
    numbers them by serial - so the car it calls 0 can read idle while the dispatch's car charges on
    the charger it calls 1 (#5726).
    """
    failed = False

    print("Test 70: another car charging keeps an Octopus car's dispatch")
    _reset(my_predbat)
    _sensors(my_predbat, "off", "on")
    _cycle(my_predbat, 840, 10)
    changed = _cycle(my_predbat, 845)
    failed |= _check("t70 not cancelled", (not changed) and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))
    failed |= _check("t70 no grace clock", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    # The half hour is confirmed as the car's own sensor would confirm it, keeping the house's cheap rate to its end
    expected = my_predbat.midnight_utc + timedelta(minutes=870)
    failed |= _check("t70 half hour confirmed", my_predbat.dynamic_load_car_confirmed.get(0) == expected, "confirmed {}".format(my_predbat.dynamic_load_car_confirmed.get(0)))

    print("Test 71: another car charging resumes a cancelled dispatch")
    _reset(my_predbat)
    _sensors(my_predbat, "off", "off")
    _cycle(my_predbat, 840, 10)
    _cycle(my_predbat, 845)
    failed |= _check("t71 cancelled while both idle", _kwh(my_predbat) == [0, 0], "kwh {}".format(_kwh(my_predbat)))
    my_predbat.ha_interface.dummy_items[SENSOR_1] = "on"
    changed = _cycle(my_predbat, 850)
    failed |= _check("t71 resumed", changed and _kwh(my_predbat) == [3.5, 3.5] and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {} kwh {}".format(changed, _kwh(my_predbat)))

    print("Test 72: another car charging confirms a car with no sensor of its own")
    _reset(my_predbat)
    _sensors(my_predbat, "off", "on")
    my_predbat.args["car_charging_now"] = ["off", SENSOR_1]
    my_predbat.dynamic_load_car_refresh_sensors()
    my_predbat.octopus_intelligent_trust_slots = False
    changed = _cycle(my_predbat, 840, 10)
    failed |= _check("t72 trusted", not my_predbat.dynamic_load_car_cancelled.get(0, True) and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

    my_predbat.num_cars = 1
    return failed


def _dispatch(my_predbat, start_minute, end_minute):
    """
    A raw Octopus dispatch entry covering start_minute to end_minute past midnight.
    """
    start = my_predbat.midnight_utc + timedelta(minutes=start_minute)
    end = my_predbat.midnight_utc + timedelta(minutes=end_minute)
    return {"start": start.strftime(TIME_FORMAT), "end": end.strftime(TIME_FORMAT), "charge_in_kwh": 2.0, "source": "smart-charge", "location": "AT_HOME"}


def _run_edges(my_predbat):
    """
    Only readings well inside a dispatch count as "not charging": a sensor reading from 3 minutes after the
    dispatch starts (the car and charger waking up), a 5 minute load window only when it lies entirely
    inside the dispatch. There is no band at the end - a dispatch is over at its real end.
    """
    failed = False
    print("Test 30: no sensor 'not charging' in the first 3 minutes, cancel at start + 5")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    at_1400 = [{"start": 840, "end": 870, "kwh": 3.5, "octopus": True}]
    _cycle(my_predbat, 840, 30, slots=at_1400)
    changed = _cycle(my_predbat, 842, 50, slots=at_1400)
    failed |= _check("t30 inside the start band", (not changed) and my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    changed = _cycle(my_predbat, 843, 10, slots=at_1400)
    failed |= _check("t30 clock starts at start + 3", (not changed) and my_predbat.dynamic_load_car_since.get(0) is not None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    changed = _cycle(my_predbat, 845, 10, slots=at_1400)
    failed |= _check("t30 cancelled at start + 5", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))

    print("Test 30b: charging counts inside the start band")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    my_predbat.octopus_intelligent_trust_slots = False
    _cycle(my_predbat, 840, 20, slots=at_1400)
    _sensor(my_predbat, "on")
    changed = _cycle(my_predbat, 840, 50, slots=at_1400)
    failed |= _check("t30b trusted on charging at start + 0:50", changed and not my_predbat.dynamic_load_car_cancelled.get(0, True), "changed {}".format(changed))
    my_predbat.octopus_intelligent_trust_slots = True

    print("Test 31: back-to-back slots are one dispatch - no start band at the half hour")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    back_to_back = [{"start": 810, "end": 840, "kwh": 3.5, "octopus": True}, {"start": 840, "end": 870, "kwh": 3.5, "octopus": True}]
    _cycle(my_predbat, 840, 30, slots=back_to_back)
    changed = _cycle(my_predbat, 842, 40, slots=back_to_back)
    failed |= _check("t31 cancelled across the join", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))

    # An in-progress dispatch's start can be advanced to now each cycle, so the band counts from the
    # earliest start seen for the dispatch (identified by its end, which does not move)
    print("Test 32: a dispatch whose start drifts to now keeps its first start")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    _cycle(my_predbat, 840, 30, slots=[{"start": 840, "end": 870, "kwh": 3.5, "octopus": True}])
    _cycle(my_predbat, 843, 30, slots=[{"start": 843, "end": 870, "kwh": 3.0, "octopus": True}])
    failed |= _check("t32 band counted from 14:00", my_predbat.dynamic_load_car_since.get(0) is not None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    changed = _cycle(my_predbat, 845, 40, slots=[{"start": 845, "end": 870, "kwh": 2.7, "octopus": True}])
    failed |= _check("t32 cancelled", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))

    # The dispatch that prompted this: two Octopus entries, 15:55-16:00 and 16:00:00-16:01:22 (6.5 minutes)
    print("Test 33: a 6.5 minute dispatch is cancelled at start + 5")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    short = [{"start": 955, "end": 960, "kwh": 0.57, "octopus": True}, {"start": 960, "end": 961.37, "kwh": 0.16, "octopus": True}]
    _cycle(my_predbat, 955, 5, slots=short)
    _cycle(my_predbat, 958, 10, slots=short)
    changed = _cycle(my_predbat, 960, 15, slots=short)
    failed |= _check("t33 cancelled at 16:00:15", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
    changed = _cycle(my_predbat, 961, 30, slots=short)
    failed |= _check("t33 over at 16:01:30", changed and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {}".format(changed))

    # Live sequence: cancelled at 16:42 against the planned 16:30-17:00 entry; at 16:43 Octopus replaced it
    # with a started entry 16:40:39-17:00. Judged on minutes_now floored to 16:40 that looked like leaving
    # the slot, so the cancellation was dropped although car_charging_now never changed
    print("Test 33b: a planned dispatch turning into a started one keeps the cancellation")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    planned = [{"start": 990, "end": 1020, "kwh": 2.2, "octopus": True}]
    _cycle(my_predbat, 997, slots=planned)
    changed = _cycle(my_predbat, 1002, 4, slots=planned)
    failed |= _check("t33b cancelled at 16:42", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
    started = [{"start": 1000 + 39 / 60, "end": 1020, "kwh": 1.96, "octopus": True}]
    changed = _cycle(my_predbat, 1003, 5, slots=started)
    failed |= _check("t33b still cancelled at 16:43", (not changed) and my_predbat.dynamic_load_car_cancelled.get(0) and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

    print("Test 34: a load window counts only once it lies inside the dispatch")
    _reset(my_predbat)
    _sensor(my_predbat, None)
    my_predbat.car_energy_reported_load = True
    my_predbat.load_last_period = 0.5
    off_grid = [{"start": 843, "end": 890, "kwh": 5.0, "octopus": True}]
    _cycle(my_predbat, 845, slots=off_grid)
    failed |= _check("t34 14:40-14:45 window straddles the start", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    # Cycles run a few seconds either side of the 5 minute mark: 14:50:40 then 14:55:05 is 4m25s on the
    # exact clock but one full window on the grid, and the load grace is timed on the grid
    changed = _cycle(my_predbat, 850, 40, slots=off_grid)
    failed |= _check("t34 first full window", (not changed) and my_predbat.dynamic_load_car_since.get(0) is not None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    changed = _cycle(my_predbat, 855, 5, slots=off_grid)
    failed |= _check("t34 two windows cancel, on the 5 minute grid", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))

    print("Test 35: dynamic load off does not stop it, octopus_intelligent_dynamic off does")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    my_predbat.metric_dynamic_load_adjust = False
    _cycle(my_predbat, 840)
    changed = _cycle(my_predbat, 845)
    failed |= _check("t35 works with dynamic load off", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
    _reset(my_predbat)
    my_predbat.octopus_intelligent_dynamic = False
    my_predbat.octopus_intelligent_trust_slots = False
    changed = _cycle(my_predbat, 825)
    failed |= _check("t35 switch off, trust Off ignored", (not changed) and not my_predbat.dynamic_load_car_cancelled.get(0, False) and _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))
    return failed


def _run_rates(my_predbat):
    """
    The cheap rate of a cancelled car's dispatch is never applied, and a discount the rate feed
    delivered for it is stripped before the rates are replicated.
    """
    failed = False
    saved_low_rate = my_predbat.args.get("octopus_slot_low_rate", None)
    saved_slot_max = my_predbat.args.get("octopus_slot_max", None)
    try:
        print("Test 12: rate_add_io_slots skips the future minutes of a cancelled car")
        _reset(my_predbat)
        _at(my_predbat, 840)
        my_predbat.forecast_minutes = 2 * 24 * 60
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 48
        my_predbat.rate_min_base = 4.0
        my_predbat.rate_max_base = 30.0
        my_predbat.dynamic_load_car_effective = {0: True}
        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(0, rates, [_dispatch(my_predbat, 810, 900)])
        failed |= _check("t12 past minute keeps its discount", rates[820] == 4.0, "rate {}".format(rates[820]))
        failed |= _check("t12 future minute not discounted", rates[840] == 10.0 and rates[899] == 10.0, "rates {} {}".format(rates[840], rates[899]))

        my_predbat.dynamic_load_car_effective = {}
        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(0, rates, [_dispatch(my_predbat, 810, 900)])
        failed |= _check("t12 not cancelled is discounted", rates[840] == 4.0, "rate {}".format(rates[840]))

        print("Test 13: a feed-side discount for a cancelled car's dispatch is stripped")
        _reset(my_predbat)
        _at(my_predbat, 840)
        my_predbat.num_cars = 2
        my_predbat.rate_max_base = 30.0
        my_predbat.dynamic_load_car_effective = {0: True}
        my_predbat.octopus_slots = [[_dispatch(my_predbat, 810, 930), _dispatch(my_predbat, 1410, 1440)], [_dispatch(my_predbat, 900, 930)]]
        rates = {minute: 25.0 for minute in range(0, 2 * 24 * 60)}
        my_predbat.io_adjusted = {}
        for minute in list(range(810, 930)) + list(range(1410, 1440)):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t13 future stripped", rates[850] == 30.0 and 850 not in my_predbat.io_adjusted, "rate {} marker {}".format(rates[850], my_predbat.io_adjusted.get(850)))
        failed |= _check("t13 past kept", rates[820] == 7.0 and my_predbat.io_adjusted.get(820), "rate {}".format(rates[820]))
        failed |= _check("t13 other car's dispatch kept", rates[910] == 7.0 and my_predbat.io_adjusted.get(910), "rate {}".format(rates[910]))
        failed |= _check("t13 fixed window kept", rates[1420] == 7.0 and my_predbat.io_adjusted.get(1420), "rate {}".format(rates[1420]))

        # The feed marks whole 30 minute rate periods, and rate_add_io_slots() rounds a dispatch out to
        # them too - a dispatch off the half hour must strip the whole period (#5229 review)
        print("Test 13b: a dispatch off the half hour strips its whole 30 minute periods")
        my_predbat.octopus_slots = [[_dispatch(my_predbat, 967, 997)], []]
        my_predbat.io_adjusted = {}
        for minute in range(960, 1020):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t13b leading edge stripped", rates[962] == 30.0, "rate {}".format(rates[962]))
        failed |= _check("t13b trailing edge stripped", rates[1010] == 30.0, "rate {}".format(rates[1010]))
        my_predbat.octopus_slots = [[_dispatch(my_predbat, 810, 930), _dispatch(my_predbat, 1410, 1440)], [_dispatch(my_predbat, 900, 930)]]

        # A cancelled car's dispatch that runs into the fixed 23:30-05:30 window: the part outside it goes
        # back to the full rate, the part inside keeps the tariff's own off-peak rate through both the
        # feed strip and rate_add_io_slots() - which only ever lowers a rate, so skipping it changes nothing
        print("Test 13c: a cancelled dispatch straddling 23:30 keeps the off-peak rate inside the window")
        my_predbat.num_cars = 1
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 48
        my_predbat.rate_min_base = 4.0
        dispatch = [_dispatch(my_predbat, 1380, 1470)]
        my_predbat.octopus_slots = [dispatch]
        rates = {minute: 25.0 for minute in range(0, 2 * 24 * 60)}
        for minute in list(range(1410, 1440)) + list(range(1440, 1440 + 330)):
            rates[minute] = 7.0
        # Worst case: the feed flags the whole dispatch as adjusted, including the minutes inside the window
        my_predbat.io_adjusted = {}
        for minute in range(1380, 1470):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        rates = my_predbat.rate_add_io_slots(0, rates, dispatch)
        failed |= _check("t13c 23:00-23:30 back to the full rate", rates[1380] == 30.0 and rates[1409] == 30.0, "rates {} {}".format(rates[1380], rates[1409]))
        failed |= _check("t13c 23:30-00:30 still off-peak", all(rates[minute] == 7.0 for minute in range(1410, 1470)), "rates {}".format(sorted(set(rates[minute] for minute in range(1410, 1470)))))
        my_predbat.num_cars = 2
        my_predbat.octopus_slots = [[_dispatch(my_predbat, 810, 930), _dispatch(my_predbat, 1410, 1440)], [_dispatch(my_predbat, 900, 930)]]

        print("Test 13d: the feed strip logs when what it strips changes, not every cycle")
        my_predbat.dynamic_load_car_effective = {0: True}
        my_predbat.dynamic_load_car_stripped = 0
        logged = []
        saved_log = my_predbat.log
        my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
        try:
            for _ in range(3):
                my_predbat.io_adjusted = {minute: True for minute in range(840, 870)}
                my_predbat.dynamic_load_car_strip_feed_rates({minute: 7.0 for minute in range(0, 2 * 24 * 60)})
        finally:
            my_predbat.log = saved_log
        strip_logs = [message for message in logged if "removed the dispatch rate" in message]
        failed |= _check("t13d logged once", len(strip_logs) == 1, "logged {}".format(strip_logs))

        my_predbat.dynamic_load_car_effective = {}
        rates[850] = 7.0
        my_predbat.io_adjusted[850] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t13 nothing cancelled is a no-op", rates[850] == 7.0 and my_predbat.io_adjusted.get(850), "rate {}".format(rates[850]))
    finally:
        for key, value in (("octopus_slot_low_rate", saved_low_rate), ("octopus_slot_max", saved_slot_max)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
    return failed


def _run_poll(my_predbat):
    """
    The 15 second loop asks for a replan as soon as a cancel or resume is due, rather than waiting
    for the next 5 minute cycle.
    """
    failed = False
    print("Test 14: the poll asks for a replan once the grace has run out")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    _cycle(my_predbat, 840, 5)
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=841))
    failed |= _check("t14 not yet due", (not due) and not my_predbat.update_pending, "due {}".format(due))
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=842, seconds=10))
    failed |= _check("t14 due after grace", due and my_predbat.update_pending, "due {}".format(due))

    print("Test 15: the poll starts the clock itself when the slot began between cycles")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    later = [{"start": 840, "end": 870, "kwh": 3.5, "octopus": True}]
    _cycle(my_predbat, 835, slots=later)
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=843, seconds=20))
    failed |= _check("t15 clock started", (not due) and my_predbat.dynamic_load_car_since.get(0) is not None, "due {} since {}".format(due, my_predbat.dynamic_load_car_since.get(0)))
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=845, seconds=30))
    failed |= _check("t15 due", due, "due {}".format(due))

    print("Test 16: the poll asks for a replan when a cancelled car starts charging")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    _cycle(my_predbat, 840)
    _cycle(my_predbat, 845)
    my_predbat.update_pending = False
    _sensor(my_predbat, "on")
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=846))
    failed |= _check("t16 resume due", due and my_predbat.update_pending, "due {}".format(due))

    # "In a slot" is judged on the exact clock, not minutes_now floored to 5 minutes: a dispatch ending off
    # the 5 minute grid (12:23-12:37) is over at 12:37:10, when the car stops because the dispatch ended.
    # Judged on the floored 12:35 it still looked in the slot, and the stop was taken as not charging.
    print("Test 18: a dispatch ending off the 5 minute grid is over at its real end")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    odd = [{"start": 743, "end": 757, "kwh": 1.6, "octopus": True}]
    _cycle(my_predbat, 746, 30, slots=odd)
    changed = _cycle(my_predbat, 748, 40, slots=odd)
    failed |= _check("t18 cancelled inside the dispatch", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
    my_predbat.update_pending = False
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=757, seconds=10))
    failed |= _check("t18 poll: over at 12:37:10", due, "due {}".format(due))
    changed = _cycle(my_predbat, 757, 25, slots=odd)
    failed |= _check("t18 check agrees it is over", changed and not my_predbat.dynamic_load_car_cancelled.get(0, False), "changed {}".format(changed))

    print("Test 18a: a dispatch starting off the grid is in the slot from its real start")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    _cycle(my_predbat, 743, 30, slots=odd)
    failed |= _check("t18a run seen at 12:23:30", my_predbat.dynamic_load_car_run.get(0, {}).get("start") == 743, "run {}".format(my_predbat.dynamic_load_car_run))

    # Between cycles the poll reads the previous cycle's slots and its midnight_utc together, so after
    # midnight a new-day slot built at 23:55 (minute 1440 on that axis) is where the poll's minute lands
    print("Test 18b: the poll across midnight uses the same axis as the slots it reads")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    midnight_slots = [{"start": 1440, "end": 1470, "kwh": 3.5, "octopus": True}]
    _cycle(my_predbat, 1435, slots=midnight_slots)
    my_predbat.update_pending = False
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=1443, seconds=30))
    failed |= _check("t18b not due at 00:03:30", not due, "due {}".format(due))
    failed |= _check("t18b clock started in the new-day slot", my_predbat.dynamic_load_car_since.get(0) is not None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=1445, seconds=40))
    failed |= _check("t18b due after the grace in the new-day slot", due, "due {}".format(due))

    # The poll runs every 15 seconds: it must not read car_charging_now through get_arg(index=...),
    # which warns every time for a second car sharing a single (non-list) sensor (#5229 review)
    print("Test 18c: the poll does not re-resolve car_charging_now for every car every 15 seconds")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    my_predbat.num_cars = 2
    my_predbat.dynamic_load_car_refresh_sensors()
    _at(my_predbat, 840)
    my_predbat.car_charging_slots = [_slots(), _slots()]
    my_predbat.dynamic_load_car_check()
    logged = []
    saved_log = my_predbat.log
    my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
    try:
        my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=841))
        my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=841, seconds=15))
    finally:
        my_predbat.log = saved_log
    warnings = [message for message in logged if "incorrectly setup" in message]
    failed |= _check("t18c no per-poll config warnings", not warnings, "logged {}".format(warnings))

    print("Test 17: the poll does nothing with octopus_intelligent_dynamic off")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    _cycle(my_predbat, 840)
    my_predbat.octopus_intelligent_dynamic = False
    due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=845))
    failed |= _check("t17 off", not due, "due {}".format(due))
    return failed


def _cancelled(my_predbat):
    """
    kwh_cancelled of car 0's slots after the check (None where a slot was not cancelled).
    """
    return [slot.get("kwh_cancelled") for slot in my_predbat.car_charging_slots[0]]


def _run_untrusted(my_predbat):
    """
    octopus_intelligent_trust_slots Off: Octopus Intelligent slots start untrusted and are only
    trusted once the car is seen charging in one, until it stops or the slot ends.
    """
    failed = False
    try:
        print("Test 19: trust Off - Octopus slots start untrusted, even with dynamic load off")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        my_predbat.metric_dynamic_load_adjust = False
        my_predbat.octopus_intelligent_trust_slots = False
        changed = _cycle(my_predbat, 825)
        failed |= _check("t19 untrusted outside a slot", changed and _kwh(my_predbat) == [0, 0] and _cancelled(my_predbat) == [3.5, 3.5], "changed {} kwh {} cancelled {}".format(changed, _kwh(my_predbat), _cancelled(my_predbat)))
        changed = _cycle(my_predbat, 840)
        failed |= _check("t19 still untrusted in a slot while not charging", (not changed) and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 20: trust Off - the car seen charging in a slot trusts it and the later ones, straight away")
        _sensor(my_predbat, "on")
        changed = _cycle(my_predbat, 841)
        failed |= _check("t20 trusted on charging", changed and _kwh(my_predbat) == [3.5, 3.5] and _cancelled(my_predbat) == [None, None], "changed {} kwh {} cancelled {}".format(changed, _kwh(my_predbat), _cancelled(my_predbat)))

        print("Test 21: trust Off - the car stopping for the grace period cancels them again")
        _sensor(my_predbat, "off")
        changed = _cycle(my_predbat, 845)
        failed |= _check("t21 inside grace", (not changed) and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        changed = _cycle(my_predbat, 847)
        failed |= _check("t21 after grace", changed and _kwh(my_predbat) == [0, 0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 22: trust Off - leaving the slot goes back to untrusted, even while charging")
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 850)
        changed = _cycle(my_predbat, 875)
        failed |= _check("t22 untrusted after the slot", changed and _kwh(my_predbat) == [3.5, 0] and my_predbat.dynamic_load_car_cancelled.get(0), "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 23: trust Off does not touch slots Predbat planned itself")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        my_predbat.metric_dynamic_load_adjust = False
        my_predbat.octopus_intelligent_trust_slots = False
        own_slots = [{"start": 840, "end": 870, "kwh": 3.5}, {"start": 900, "end": 930, "kwh": 3.5}]
        _cycle(my_predbat, 840, slots=own_slots)
        _cycle(my_predbat, 850, slots=own_slots)
        failed |= _check("t23 own slots untouched", _kwh(my_predbat) == [3.5, 3.5], "kwh {}".format(_kwh(my_predbat)))

        print("Test 24: trust Off with no evidence source never trusts the slots")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = False
        my_predbat.octopus_intelligent_trust_slots = False
        _cycle(my_predbat, 840)
        _cycle(my_predbat, 855)
        failed |= _check("t24 no evidence stays untrusted", _kwh(my_predbat) == [0, 0], "kwh {}".format(_kwh(my_predbat)))

        print("Test 25: trust Off - the poll asks for a replan when the car starts charging, not when the slot ends")
        _reset(my_predbat)
        _sensor(my_predbat, "off")
        my_predbat.octopus_intelligent_trust_slots = False
        _cycle(my_predbat, 840)
        my_predbat.update_pending = False
        _sensor(my_predbat, "on")
        due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=842))
        failed |= _check("t25 due on charging", due, "due {}".format(due))
        _cycle(my_predbat, 842)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 845)
        _cycle(my_predbat, 850)
        my_predbat.update_pending = False
        due = my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=875))
        failed |= _check("t25 not due leaving the slot already untrusted", not due, "due {}".format(due))

        # A cycle with no Octopus slots listed must not trust the car: the stored decision carries into the start band
        # of the next dispatch, which gives no evidence, so that dispatch was trusted until the grace ran out (#6820)
        print("Test 25b: trust Off - a cycle with no slots listed does not trust the next dispatch")
        saved_iog_25b = my_predbat.octopus_intelligent_charging
        had_slot_sensor_25b = "octopus_intelligent_slot" in my_predbat.args
        saved_slot_sensor_25b = my_predbat.args.get("octopus_intelligent_slot")
        try:
            _reset(my_predbat)
            _sensor(my_predbat, "off")
            my_predbat.octopus_intelligent_trust_slots = False
            my_predbat.octopus_intelligent_charging = True
            my_predbat.args["octopus_intelligent_slot"] = "binary_sensor.octopus_intelligent_slot_test"
            my_predbat.dynamic_load_car_cancelled = {0: True}
            dispatch = [{"start": 854, "end": 930, "kwh": 9.71, "octopus": True}]
            _cycle(my_predbat, 840, slots=[])
            failed |= _check("t25b untrusted with no slots listed", my_predbat.dynamic_load_car_cancelled.get(0) is True, "cancelled {}".format(my_predbat.dynamic_load_car_cancelled))
            # The dispatch begins at 14:14: inside the start band the sensor reading off is no evidence either way
            _cycle(my_predbat, 855, 3, slots=dispatch)
            failed |= _check("t25b new dispatch untrusted in its start band", _kwh(my_predbat) == [0] and my_predbat.dynamic_load_car_effective.get(0) is True, "kwh {} effective {}".format(_kwh(my_predbat), my_predbat.dynamic_load_car_effective))
            _sensor(my_predbat, "on")
            changed = _cycle(my_predbat, 861, 3, slots=dispatch)
            failed |= _check("t25b trusted once seen charging", changed and _kwh(my_predbat) == [9.71], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

            print("Test 25c: trust On - a car on Intelligent with no slots listed is still trusted")
            _reset(my_predbat)
            _sensor(my_predbat, "off")
            changed = _cycle(my_predbat, 840, slots=[])
            failed |= _check("t25c trusted with no slots", (not changed) and my_predbat.dynamic_load_car_cancelled.get(0) is False, "changed {} cancelled {}".format(changed, my_predbat.dynamic_load_car_cancelled))

            print("Test 25d: trust Off - a car not on Intelligent with no slots listed is still trusted")
            _reset(my_predbat)
            _sensor(my_predbat, "off")
            my_predbat.octopus_intelligent_trust_slots = False
            my_predbat.args.pop("octopus_intelligent_slot", None)
            changed = _cycle(my_predbat, 840, slots=[])
            failed |= _check("t25d no slot sensor trusted", (not changed) and my_predbat.dynamic_load_car_cancelled.get(0) is False, "changed {} cancelled {}".format(changed, my_predbat.dynamic_load_car_cancelled))
            my_predbat.args["octopus_intelligent_slot"] = "binary_sensor.octopus_intelligent_slot_test"
            my_predbat.octopus_intelligent_charging = False
            changed = _cycle(my_predbat, 845, slots=[])
            failed |= _check("t25d Intelligent charging off trusted", (not changed) and my_predbat.dynamic_load_car_cancelled.get(0) is False, "changed {} cancelled {}".format(changed, my_predbat.dynamic_load_car_cancelled))
        finally:
            my_predbat.octopus_intelligent_charging = saved_iog_25b
            if had_slot_sensor_25b:
                my_predbat.args["octopus_intelligent_slot"] = saved_slot_sensor_25b
            else:
                my_predbat.args.pop("octopus_intelligent_slot", None)

        print("Test 27: trust Off warns about an Intelligent car with nothing to confirm its slots, once")
        saved_iog = my_predbat.octopus_intelligent_charging
        try:
            _reset(my_predbat)
            _sensor(my_predbat, None)
            my_predbat.octopus_intelligent_charging = True
            my_predbat.octopus_intelligent_trust_slots = False
            my_predbat.car_energy_reported_load = False
            my_predbat.dynamic_load_car_warned = []
            had_slot_sensor_27 = "octopus_intelligent_slot" in my_predbat.args
            saved_slot_sensor_27 = my_predbat.args.get("octopus_intelligent_slot")
            my_predbat.args["octopus_intelligent_slot"] = "binary_sensor.octopus_intelligent_slot_test"
            cars = my_predbat.dynamic_load_car_check_config()
            failed |= _check("t27 no evidence warned", cars == [0] and my_predbat.dynamic_load_car_warned == [0], "cars {}".format(cars))
            my_predbat.car_energy_reported_load = True
            failed |= _check("t27 CT clamp is evidence", my_predbat.dynamic_load_car_check_config() == [], "cars {}".format(my_predbat.dynamic_load_car_warned))
            my_predbat.car_energy_reported_load = False
            _sensor(my_predbat, "off")
            failed |= _check("t27 sensor is evidence", my_predbat.dynamic_load_car_check_config() == [], "cars {}".format(my_predbat.dynamic_load_car_warned))
            # A second car with no Intelligent slot sensor of its own has no Intelligent slots to distrust
            print("Test 27c: only cars on Octopus Intelligent are warned about")
            _sensor(my_predbat, None)
            my_predbat.num_cars = 2
            my_predbat.dynamic_load_car_refresh_sensors()
            failed |= _check("t27c mixed install", my_predbat.dynamic_load_car_check_config() == [0], "cars {}".format(my_predbat.dynamic_load_car_warned))
            my_predbat.num_cars = 1
            if had_slot_sensor_27:
                my_predbat.args["octopus_intelligent_slot"] = saved_slot_sensor_27
            else:
                my_predbat.args.pop("octopus_intelligent_slot", None)
            my_predbat.octopus_intelligent_trust_slots = True
            failed |= _check("t27 trust On never warns", my_predbat.dynamic_load_car_check_config() == [], "cars {}".format(my_predbat.dynamic_load_car_warned))

            # Off only governs slots Octopus Intelligent charging turns into the car plan - with it off,
            # the dispatch rate overlay is untouched, so say so rather than silently not applying (#5229 review)
            print("Test 27d: trust Off with octopus_intelligent_dynamic off warns that it has no effect")
            my_predbat.octopus_intelligent_trust_slots = False
            my_predbat.octopus_intelligent_dynamic = False
            logged = []
            saved_log = my_predbat.log
            my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
            try:
                my_predbat.dynamic_load_car_warned_dynamic_off = False
                my_predbat.dynamic_load_car_check_config()
                my_predbat.dynamic_load_car_check_config()
            finally:
                my_predbat.log = saved_log
            dynamic_off = [message for message in logged if "octopus_intelligent_dynamic" in message]
            failed |= _check("t27d warned once", len(dynamic_off) == 1, "logged {}".format(logged))
            my_predbat.octopus_intelligent_dynamic = True

            print("Test 27b: trust Off with Octopus Intelligent charging off warns that it has no effect")
            _sensor(my_predbat, "off")
            my_predbat.octopus_intelligent_trust_slots = False
            my_predbat.octopus_intelligent_charging = False
            had_slot_sensor = "octopus_intelligent_slot" in my_predbat.args
            saved_slot_sensor = my_predbat.args.get("octopus_intelligent_slot")
            my_predbat.args["octopus_intelligent_slot"] = "binary_sensor.octopus_intelligent_slot_test"
            logged = []
            saved_log = my_predbat.log
            my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
            try:
                my_predbat.dynamic_load_car_warned_iog_off = False
                my_predbat.dynamic_load_car_check_config()
                first = [message for message in logged if "octopus_intelligent_charging" in message]
                my_predbat.dynamic_load_car_check_config()
                again = [message for message in logged if "octopus_intelligent_charging" in message]
            finally:
                my_predbat.log = saved_log
                if had_slot_sensor:
                    my_predbat.args["octopus_intelligent_slot"] = saved_slot_sensor
                else:
                    my_predbat.args.pop("octopus_intelligent_slot", None)
            failed |= _check("t27b warned once", len(first) == 1 and len(again) == 1, "logged {}".format(logged))
        finally:
            my_predbat.octopus_intelligent_charging = saved_iog
            my_predbat.dynamic_load_car_warned = []
    finally:
        my_predbat.octopus_intelligent_trust_slots = True
    return failed


def _run_kwh_cancelled(my_predbat):
    """
    A cancelled slot keeps the kWh it had in kwh_cancelled, so the plan can still show it with a "?".
    """
    failed = False
    print("Test 26: a cancelled slot records its kWh in kwh_cancelled")
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    slots = [{"start": 830, "end": 870, "kwh": 3.5, "octopus": True}, {"start": 900, "end": 930, "kwh": 0.0, "octopus": True}]
    _cycle(my_predbat, 840, slots=slots)
    _cycle(my_predbat, 845, slots=slots)
    failed |= _check("t26 recorded", _kwh(my_predbat) == [0, 0] and _cancelled(my_predbat) == [3.5, None], "kwh {} cancelled {}".format(_kwh(my_predbat), _cancelled(my_predbat)))
    failed |= _check("t26 helper", my_predbat.car_charge_slot_kwh_cancelled(830, 870) == 3.5 and my_predbat.car_charge_slot_kwh(830, 870) == 0, "cancelled {}".format(my_predbat.car_charge_slot_kwh_cancelled(830, 870)))
    _sensor(my_predbat, "on")
    _cycle(my_predbat, 850, slots=slots)
    failed |= _check("t26 gone once resumed", _cancelled(my_predbat) == [None, None], "cancelled {}".format(_cancelled(my_predbat)))

    # The published car plan stays self-consistent for a cancelled slot: no cost for energy the plan no
    # longer counts, and the cancelled kWh alongside so the attributes say why kWh is 0 (#5229 review)
    print("Test 26b: a cancelled slot is published with no cost and its kwh_cancelled")
    _sensor(my_predbat, "off")
    priced = [{"start": 830, "end": 870, "kwh": 3.5, "average": 7.0, "cost": 24.5, "soc": 10.0, "octopus": True}]
    _cycle(my_predbat, 840, slots=priced)
    _cycle(my_predbat, 845, slots=priced)
    failed |= _check("t26b cost zeroed", my_predbat.car_charging_slots[0][0].get("cost") == 0, "slot {}".format(my_predbat.car_charging_slots[0][0]))
    my_predbat.publish_car_plan()
    planned = my_predbat.get_state_wrapper("binary_sensor." + my_predbat.prefix + "_car_charging_slot", attribute="planned") or []
    first = planned[0] if planned else {}
    failed |= _check("t26b published", first.get("kwh") == 0 and first.get("cost") == 0 and first.get("kwh_cancelled") == 3.5, "planned {}".format(planned))
    return failed


def _run_confirmed_half_hour(my_predbat):
    """
    A car seen charging in a dispatch that then stops part-way through a half hour - it reached its
    planned kWh - still has its slots cancelled, but the house keeps the cheap rate to the end of that
    half hour, which Octopus bills off-peak once the dispatch has started (GH#5316). Later half hours of
    the dispatch lose it as before.
    """
    failed = False
    saved_low_rate = my_predbat.args.get("octopus_slot_low_rate", None)
    saved_slot_max = my_predbat.args.get("octopus_slot_max", None)
    try:
        print("Test 40: a car that charged then stopped in a half hour keeps that half hour cheap")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        my_predbat.forecast_minutes = 2 * 24 * 60
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 48
        my_predbat.rate_min_base = 4.0
        my_predbat.rate_max_base = 30.0
        # One dispatch 06:30-07:30, as Octopus plans a long one
        slots = [{"start": 390, "end": 450, "kwh": 3.0, "octopus": True}]
        _cycle(my_predbat, 395, slots=slots)
        failed |= _check("t40 charging trusted", not my_predbat.dynamic_load_car_cancelled.get(0, False))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 402, slots=slots)
        logged = []
        saved_log = my_predbat.log
        my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
        try:
            changed = _cycle(my_predbat, 404, 30, slots=slots)
        finally:
            my_predbat.log = saved_log
        keep_logs = [message for message in logged if "keeping the dispatch rate until" in message]
        failed |= _check("t40 logs the kept half hour", len(keep_logs) == 1, "logged {}".format(logged))
        failed |= _check("t40 car's slots still cancelled", changed and my_predbat.dynamic_load_car_cancelled.get(0) and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t40 strip from 07:00", my_predbat.dynamic_load_car_strip_from(0) == 420, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))

        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(0, rates, [_dispatch(my_predbat, 390, 450)])
        failed |= _check("t40 rest of the half hour cheap", all(rates[minute] == 4.0 for minute in range(400, 420)), "rates {}".format(sorted(set(rates[minute] for minute in range(400, 420)))))
        failed |= _check("t40 next half hour not cheap", all(rates[minute] == 10.0 for minute in range(420, 450)), "rates {}".format(sorted(set(rates[minute] for minute in range(420, 450)))))

        my_predbat.octopus_slots = [[_dispatch(my_predbat, 390, 450)]]
        rates = {minute: 25.0 for minute in range(0, 2 * 24 * 60)}
        my_predbat.io_adjusted = {}
        for minute in range(390, 450):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t40 feed keeps the rest of the half hour", rates[410] == 7.0 and my_predbat.io_adjusted.get(410), "rate {}".format(rates[410]))
        failed |= _check("t40 feed strips the next half hour", rates[425] == 30.0 and 425 not in my_predbat.io_adjusted, "rate {}".format(rates[425]))

        print("Test 41: once that half hour is over the rate is stripped from now")
        _cycle(my_predbat, 425, slots=slots)
        failed |= _check("t41 strip from now", my_predbat.dynamic_load_car_strip_from(0) == 425, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))
        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(0, rates, [_dispatch(my_predbat, 390, 450)])
        failed |= _check("t41 rest of the dispatch not cheap", all(rates[minute] == 10.0 for minute in range(425, 450)), "rates {}".format(sorted(set(rates[minute] for minute in range(425, 450)))))
        _cycle(my_predbat, 460, slots=slots)
        failed |= _check("t41 nothing stripped once the dispatch is over", my_predbat.dynamic_load_car_strip_from(0) is None, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))

        print("Test 42: a comparison run does not record the confirmation")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 395, slots=slots, save=False)
        failed |= _check("t42 not recorded", my_predbat.dynamic_load_car_confirmed.get(0) is None, "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))

        print("Test 43: the load test confirms the half hour its reading covers, not the one it is read in")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        # Dispatch 06:30-08:00; the car charges until 07:00, and the 07:00:20 cycle reads 06:55-07:00's load
        long_slots = [{"start": 390, "end": 480, "kwh": 6.0, "octopus": True}]
        my_predbat.load_last_period = 4.0
        _cycle(my_predbat, 420, 20, slots=long_slots)
        failed |= _check("t43 confirms 06:30-07:00", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        my_predbat.load_last_period = 0.5
        _cycle(my_predbat, 425, slots=long_slots)
        changed = _cycle(my_predbat, 435, slots=long_slots)
        failed |= _check("t43 cancelled", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
        failed |= _check("t43 07:00-07:30 not kept", my_predbat.dynamic_load_car_strip_from(0) == 435, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))

        print("Test 44: load that is not low but below the car's charging rate trusts the slot without keeping the half hour")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        # 2.8 kW: not low (the car threshold here is 3 kW, low is under 85% of it) - a cooker, not a car
        my_predbat.load_last_period = 2.8
        _cycle(my_predbat, 400, slots=long_slots)
        failed |= _check("t44 trusted", not my_predbat.dynamic_load_car_cancelled.get(0, False) and _kwh(my_predbat) == [6.0], "kwh {}".format(_kwh(my_predbat)))
        failed |= _check("t44 not confirmed", my_predbat.dynamic_load_car_confirmed.get(0) is None, "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))

        print("Test 45: trust Off - a dispatch that ends part-way through the half hour the car charged in keeps it cheap")
        _reset(my_predbat)
        my_predbat.octopus_intelligent_trust_slots = False
        _sensor(my_predbat, "on")
        # Octopus shortens the dispatch to 06:30-06:45 as the car finishes, so by 06:46 the car is outside any
        # dispatch and, with trust Off, back to not trusted
        short_slots = [{"start": 390, "end": 405, "kwh": 1.3, "octopus": True}]
        _cycle(my_predbat, 395, slots=short_slots)
        failed |= _check("t45 charging trusted", not my_predbat.dynamic_load_car_cancelled.get(0, False))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 406, slots=short_slots)
        failed |= _check("t45 untrusted outside the dispatch", my_predbat.dynamic_load_car_cancelled.get(0) is True, "cancelled {}".format(my_predbat.dynamic_load_car_cancelled))
        failed |= _check("t45 strip from 07:00", my_predbat.dynamic_load_car_strip_from(0) == 420, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))
        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(0, rates, [_dispatch(my_predbat, 390, 405)])
        failed |= _check("t45 rest of the half hour cheap", all(rates[minute] == 4.0 for minute in range(405, 420)), "rates {}".format(sorted(set(rates[minute] for minute in range(405, 420)))))

        print("Test 46: the 15 second poll confirms the half hour too, between plan cycles")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        # The dispatch starts at 06:31, after the 06:30 cycle, and the car has stopped again by the 06:35 one:
        # only the poll ever sees it charging
        late_slots = [{"start": 391, "end": 450, "kwh": 3.0, "octopus": True}]
        _cycle(my_predbat, 390, slots=late_slots)
        failed |= _check("t46 not confirmed before the dispatch", my_predbat.dynamic_load_car_confirmed.get(0) is None, "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=392))
        failed |= _check("t46 poll confirms 06:30-07:00", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        _sensor(my_predbat, "off")
        my_predbat.dynamic_load_car_poll(now=my_predbat.midnight_utc + timedelta(minutes=394, seconds=30))
        changed = _cycle(my_predbat, 397, slots=late_slots)
        failed |= _check("t46 cancelled", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
        failed |= _check("t46 strip from 07:00", my_predbat.dynamic_load_car_strip_from(0) == 420, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))

        print("Test 47: two cancelled cars - a half hour one of them charged in stays cheap whatever the other's dispatch covers")
        _reset(my_predbat)
        _at(my_predbat, 404)
        my_predbat.num_cars = 2
        # Both cars have a 06:30-07:30 dispatch and both are cancelled; only car 0 was seen charging, until 06:41
        my_predbat.dynamic_load_car_effective = {0: True, 1: True}
        my_predbat.dynamic_load_car_confirmed = {0: my_predbat.midnight_utc + timedelta(minutes=420)}
        failed |= _check(
            "t47 strip from", my_predbat.dynamic_load_car_strip_from(0) == 420 and my_predbat.dynamic_load_car_strip_from(1) == 400, "strip from {} {}".format(my_predbat.dynamic_load_car_strip_from(0), my_predbat.dynamic_load_car_strip_from(1))
        )
        both = [_dispatch(my_predbat, 390, 450)]
        rates = {minute: 10.0 for minute in range(0, 2 * 24 * 60)}
        rates = my_predbat.rate_add_io_slots(1, rates, both)
        failed |= _check("t47 car 1 alone gives no cheap rate", all(rates[minute] == 10.0 for minute in range(400, 450)), "rates {}".format(sorted(set(rates[minute] for minute in range(400, 450)))))
        rates = my_predbat.rate_add_io_slots(0, rates, both)
        failed |= _check(
            "t47 car 0 keeps its half hour cheap", all(rates[minute] == 4.0 for minute in range(400, 420)) and all(rates[minute] == 10.0 for minute in range(420, 450)), "rates {}".format(sorted(set(rates[minute] for minute in range(400, 450))))
        )

        my_predbat.octopus_slots = [both, both]
        rates = {minute: 25.0 for minute in range(0, 2 * 24 * 60)}
        my_predbat.io_adjusted = {}
        for minute in range(390, 450):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t47 feed keeps the rest of the half hour", rates[410] == 7.0 and my_predbat.io_adjusted.get(410), "rate {}".format(rates[410]))
        failed |= _check("t47 feed strips the next half hour", rates[425] == 30.0 and 425 not in my_predbat.io_adjusted, "rate {}".format(rates[425]))
        # A third car that is not cancelled at all is still trusted for its own dispatch, as before
        my_predbat.num_cars = 3
        my_predbat.octopus_slots = [both, both, [_dispatch(my_predbat, 420, 450)]]
        for minute in range(390, 450):
            rates[minute] = 7.0
            my_predbat.io_adjusted[minute] = True
        rates = my_predbat.dynamic_load_car_strip_feed_rates(rates)
        failed |= _check("t47 a trusted car's dispatch is kept", rates[425] == 7.0 and my_predbat.io_adjusted.get(425), "rate {}".format(rates[425]))

        print("Test 48: a charging reading in the first 2 minutes of a half hour trusts the slot but does not confirm the half hour")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 410, slots=slots)
        failed |= _check("t48 06:30-07:00 confirmed", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        # The car stopped at 06:59:50 but the sensor still shows it charging at 07:00:05 and 07:01:50
        for seconds in (5, 110):
            _cycle(my_predbat, 420, seconds, slots=slots)
            failed |= _check("t48 trusted at 07:00:{:02d}".format(seconds), not my_predbat.dynamic_load_car_cancelled.get(0, False))
            failed |= _check("t48 07:00-07:30 not confirmed at {}s".format(seconds), my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 422, 30, slots=slots)
        changed = _cycle(my_predbat, 425, slots=slots)
        failed |= _check("t48 cancelled", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
        failed |= _check("t48 stripped from now", my_predbat.dynamic_load_car_strip_from(0) == 425, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))
        # Still charging 2 minutes in is the car, not the sensor lagging
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 422, slots=slots)
        failed |= _check("t48 confirmed 2 minutes in", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=450), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
    finally:
        for key, value in (("octopus_slot_low_rate", saved_low_rate), ("octopus_slot_max", saved_slot_max)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
    return failed


def _run_short_dispatch(my_predbat):
    """
    A one-minute dispatch is only given the cheap rate in a half hour the car was seen charging in
    (OCTOPUS_SLOT_MIN_MINUTES). Every confirmed half hour is kept, not only the latest, so the blip's half
    hour stays cheap once a later one is confirmed too - otherwise the day's cost would step up.
    """
    failed = False
    saved_low_rate = my_predbat.args.get("octopus_slot_low_rate", None)
    saved_slot_max = my_predbat.args.get("octopus_slot_max", None)
    try:
        print("Test 55: a car seen charging in a one-minute dispatch makes its half hour cheap")
        _reset(my_predbat)
        _sensor(my_predbat, "on")
        my_predbat.forecast_minutes = 2 * 24 * 60
        my_predbat.args["octopus_slot_low_rate"] = True
        my_predbat.args["octopus_slot_max"] = 48
        my_predbat.rate_min_base = 4.0
        my_predbat.rate_max_base = 30.0
        blip = [_dispatch(my_predbat, 853, 854)]
        rates = my_predbat.rate_add_io_slots(0, {minute: 10.0 for minute in range(0, 2 * 24 * 60)}, blip)
        failed |= _check("t55 not cheap before the car is seen", all(rates[minute] == 10.0 for minute in range(840, 870)), "rates {}".format(sorted(set(rates[minute] for minute in range(840, 870)))))

        # The 15 second poll catches the car charging at 14:13:20, inside the blip
        my_predbat.car_charging_slots = [[{"start": 853, "end": 854, "kwh": 0.1, "octopus": True}]]
        my_predbat.octopus_slots_planned = {0: blip}
        my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=850)  # the last cycle's clock
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 853, 20))
        failed |= _check("t55 half hour confirmed", my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))
        # ...and holds it, as no 5 minute cycle sees the blip running and Octopus lists it as completed only later
        failed |= _check("t55 half hour held by the poll", my_predbat.midnight_utc + timedelta(minutes=840) in my_predbat.octopus_slots_held.get(0, {}), "held {}".format(my_predbat.octopus_slots_held))
        print("Test 55b: the held half hour keeps the blip cheap once it has gone from the planned dispatches")
        _at(my_predbat, 855)
        my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=855)
        held = my_predbat.octopus_held_dispatches(0, [], [])
        rates = my_predbat.rate_add_io_slots(0, {minute: 10.0 for minute in range(0, 2 * 24 * 60)}, held)
        failed |= _check("t55b held half hour cheap", len(held) == 1 and all(rates[minute] == 4.0 for minute in range(840, 870)), "held {} rates {}".format(held, sorted(set(rates[minute] for minute in range(840, 870)))))
        my_predbat.octopus_slots_planned = {}
        my_predbat.octopus_slots_held = {}

        # Charging again in a later dispatch confirms 15:00-15:30 as well, without losing 14:00-14:30
        _cycle(my_predbat, 905, slots=[{"start": 900, "end": 930, "kwh": 3.0, "octopus": True}])
        failed |= _check("t55 latest confirmation moved on", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=930), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        rates = my_predbat.rate_add_io_slots(0, {minute: 10.0 for minute in range(0, 2 * 24 * 60)}, blip + [_dispatch(my_predbat, 960, 961)])
        failed |= _check("t55 completed blip still cheap", all(rates[minute] == 4.0 for minute in range(840, 870)), "rates {}".format(sorted(set(rates[minute] for minute in range(840, 870)))))
        failed |= _check("t55 later unconfirmed blip not cheap", all(rates[minute] == 10.0 for minute in range(960, 990)), "rates {}".format(sorted(set(rates[minute] for minute in range(960, 990)))))

        print("Test 56: confirmed half hours older than two days are dropped")
        old = my_predbat.midnight_utc - timedelta(days=3)
        my_predbat.dynamic_load_car_confirmed_periods[0].add(old)
        _cycle(my_predbat, 910, slots=[{"start": 900, "end": 930, "kwh": 3.0, "octopus": True}])
        failed |= _check("t56 old half hour pruned", old not in my_predbat.dynamic_load_car_confirmed_periods[0], "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))

        # A sensor reading in the first DYNAMIC_LOAD_CAR_CONFIRM_MINUTES of a half hour can still show a car that
        # stopped just before the boundary, so it does not confirm - unless the sensor was seen to go from idle to
        # charging since the boundary, which a stopped car's sensor never does (GH#6354)
        def confirmed_after(slots, readings):
            """
            Reset, then poll car 0 at each (minute, seconds, sensor state) in turn with slots, and return whether
            14:00-14:30 was confirmed.
            """
            _reset(my_predbat)
            my_predbat.car_charging_slots = [slots]
            for minute, seconds, state in readings:
                _sensor(my_predbat, state)
                my_predbat.dynamic_load_car_poll(_at(my_predbat, minute, seconds))
            return my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set())

        one_minute = [{"start": 840, "end": 841, "kwh": 0.1, "octopus": True}]
        two_minute = [{"start": 840, "end": 842, "kwh": 0.2, "octopus": True}]
        print("Test 57: a charge seen starting since the boundary confirms in the first 2 minutes")
        failed |= _check("t57 14:00-14:01 idle 14:00:10, charging 14:00:30", confirmed_after(one_minute, [(840, 10, "off"), (840, 30, "on")]))
        failed |= _check("t57 14:00-14:02 idle to 14:01:30, charging 14:01:45 (the #6354 log)", confirmed_after(two_minute, [(840, 15, "off"), (841, 30, "off"), (841, 45, "on")]))
        failed |= _check("t57 14:00-14:01 idle 13:59:45, charging 14:00:00", confirmed_after(one_minute, [(839, 45, "off"), (840, 0, "on")]))
        failed |= _check("t57 14:00-14:03 idle 14:00:10, charging 14:01:30", confirmed_after([{"start": 840, "end": 843, "kwh": 0.3, "octopus": True}], [(840, 10, "off"), (841, 15, "off"), (841, 30, "on")]))

        print("Test 57b: the car must be seen inside the dispatch - a reading after it ends does not confirm")
        failed |= _check("t57b 14:00-14:02 not confirmed at 14:02:30", not confirmed_after(two_minute, [(840, 15, "off"), (842, 30, "on")]))

        print("Test 57c: a sensor still showing a car that stopped before the boundary does not confirm")
        # A separate 13:30-13:59 dispatch: the car stops at 13:59 but the sensor still reads charging at 14:00:30
        lagging = [{"start": 810, "end": 839, "kwh": 3.0, "octopus": True}] + one_minute
        failed |= _check("t57c charging since 13:58:30 not confirmed at 14:00:30", not confirmed_after(lagging, [(838, 0, "off"), (838, 30, "on"), (840, 30, "on")]))
        # ...the same for a dispatch running across the boundary, whatever its slots now say
        failed |= _check("t57c 13:50-14:01 charging since 13:50 not confirmed at 14:00:30", not confirmed_after(one_minute, [(830, 0, "off"), (830, 30, "on"), (840, 30, "on")]))

        print("Test 57d: with no idle reading since Predbat started, the guard stays")
        failed |= _check("t57d charging at the first reading not confirmed at 14:00:30", not confirmed_after(one_minute, [(840, 30, "on")]))
        failed |= _check("t57d ...but still confirmed from 14:02", confirmed_after([{"start": 840, "end": 843, "kwh": 0.3, "octopus": True}], [(842, 15, "on")]))

        print("Test 57e: an unavailable reading is no evidence of the car going idle")
        failed |= _check("t57e unavailable then charging not confirmed at 14:00:30", not confirmed_after(one_minute, [(840, 10, "unavailable"), (840, 30, "on")]))

        print("Test 57f: once confirmed, a 14:00-14:02 dispatch is no longer too short to be cheap (GH#6354)")
        _reset(my_predbat)
        my_predbat.car_charging_slots = [list(two_minute)]
        failed |= _check("t57f too short before the car is seen", my_predbat.dispatch_too_short(0, 840, 842))
        confirmed_after(two_minute, [(840, 15, "off"), (841, 30, "off"), (841, 45, "on")])
        failed |= _check("t57f cheap once seen inside it", not my_predbat.dispatch_too_short(0, 840, 842))

        def two_cars_confirmed_after(readings):
            """
            Reset to two cars, car 0 with a 14:00-14:01 dispatch, poll at each (minute, seconds, car 0 state, car 1
            state) in turn, and return whether car 0's 14:00-14:30 was confirmed.
            """
            _reset(my_predbat)
            for minute, seconds, state_0, state_1 in readings:
                _sensors(my_predbat, state_0, state_1)
                my_predbat.car_charging_slots = [list(one_minute), []]
                my_predbat.dynamic_load_car_poll(_at(my_predbat, minute, seconds))
            return my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set())

        print("Test 57g: car 1 seen starting confirms car 0's dispatch in the same poll")
        # The dispatch's car can be on the charger Predbat calls 1 (dynamic_load_any_car_charging_now())
        failed |= _check("t57g confirmed at car 1's first charging reading", two_cars_confirmed_after([(840, 10, "off", "off"), (840, 25, "off", "on")]))

        print("Test 57h: any car seen starting will do, even with another charging since before the boundary")
        failed |= _check("t57h car 1 charging throughout, car 0 starts at 14:00:30", two_cars_confirmed_after([(840, 10, "off", "on"), (840, 30, "on", "on")]))
        failed |= _check("t57h car 1 charging throughout, car 0 idle: not confirmed", not two_cars_confirmed_after([(840, 10, "off", "on"), (840, 30, "off", "on")]))

        print("Test 57i: after a gap in the readings, the first charging reading is not a fresh start")
        failed |= _check("t57i idle 13:58, next reading charging 14:00:30", not confirmed_after(one_minute, [(838, 0, "off"), (840, 30, "on")]))

        print("Test 57j: starts are judged on the clock-skewed clock the half hour is judged on")
        saved_skew = my_predbat.args.get("clock_skew", None)
        try:
            my_predbat.args["clock_skew"] = -1
            # Real 14:00:10 / 14:00:30 is 13:59:10 / 13:59:30 skewed: a start before the boundary
            failed |= _check("t57j start before the skewed boundary not confirmed", not confirmed_after(one_minute, [(840, 10, "off"), (840, 30, "on"), (841, 10, "on")]))
            failed |= _check("t57j start after the skewed boundary confirmed", confirmed_after(one_minute, [(841, 10, "off"), (841, 30, "on")]))
        finally:
            if saved_skew is None:
                my_predbat.args.pop("clock_skew", None)
            else:
                my_predbat.args["clock_skew"] = saved_skew

        print("Test 57k: the cycle on the boundary confirms a start it reads, dated when it read it")
        # Poll idle at 13:59:45; the 14:00 cycle reads the sensor at 14:00:20, after its fetch, and the car has started
        confirmed_after(one_minute, [(839, 45, "off")])
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 840, 0, slots=one_minute, read_at=my_predbat.midnight_utc + timedelta(minutes=840, seconds=20))
        failed |= _check("t57k start dated at the reading", my_predbat.dynamic_load_car_charge_from[0]["from"] == my_predbat.midnight_utc + timedelta(minutes=840, seconds=20), "state {}".format(my_predbat.dynamic_load_car_charge_from))
        failed |= _check("t57k confirmed by the cycle", my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))
        # ...and a later poll still counts it, though the poll waited while the cycle planned
        _sensor(my_predbat, "on")
        my_predbat.dynamic_load_car_confirmed_periods = {}
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 50))
        failed |= _check("t57k ...and the first poll after the plan", my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))

        print("Test 57k2: a cycle whose clock is not the wall clock (plan_once, a replay) records no starts")
        confirmed_after(one_minute, [(839, 45, "off")])
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 840, 0, slots=one_minute, read_at=my_predbat.midnight_utc + timedelta(days=1, minutes=840, seconds=20))
        failed |= _check("t57k2 start unrecorded", not my_predbat.dynamic_load_car_charge_from[0]["charging"], "state {}".format(my_predbat.dynamic_load_car_charge_from))
        failed |= _check("t57k2 not confirmed", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))
        # ...but keeps an idle reading, dated by the earlier of the two clocks: a plan time ahead of the wall clock must
        # not make an idle reading taken at 13:59:00 look as though it was taken after the boundary
        confirmed_after(one_minute, [])
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 840, 5, slots=one_minute, read_at=my_predbat.midnight_utc + timedelta(minutes=839))
        failed |= _check("t57k2 idle dated by the earlier clock", my_predbat.dynamic_load_car_charge_from[0]["idle_at"] == my_predbat.midnight_utc + timedelta(minutes=839), "state {}".format(my_predbat.dynamic_load_car_charge_from))
        _sensor(my_predbat, "on")
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 30))
        failed |= _check(
            "t57k2 ...so a charge 90s after it is not fresh", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods)
        )

        print("Test 57k3: a start the cycle reads after the dispatch has ended does not confirm it")
        # Poll idle at 14:00:10; a cycle begins at 14:00:15, inside the 14:00-14:01 dispatch, but its fetch is slow and
        # reads the car charging only at 14:02:30
        confirmed_after(one_minute, [(840, 10, "off")])
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 840, 15, slots=one_minute, read_at=my_predbat.midnight_utc + timedelta(minutes=842, seconds=30))
        failed |= _check("t57k3 not confirmed", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))

        print("Test 57k4: by default the cycle dates its readings by the wall clock")
        confirmed_after(one_minute, [])
        _sensor(my_predbat, "off")
        my_predbat.now_utc_real = datetime.now(my_predbat.local_tz) - timedelta(seconds=1)
        my_predbat.dynamic_load_car_check()
        failed |= _check(
            "t57k4 live cycle dated after its own clock",
            my_predbat.dynamic_load_car_charge_from[0]["idle_at"] > my_predbat.midnight_utc + timedelta(minutes=my_predbat.dynamic_load_car_minute(my_predbat.now_utc_real)),
            "state {}".format(my_predbat.dynamic_load_car_charge_from),
        )
        my_predbat.now_utc_real = datetime.now(my_predbat.local_tz) - timedelta(days=1)
        my_predbat.dynamic_load_car_check()
        failed |= _check(
            "t57k4 replayed cycle dated by its own clock",
            my_predbat.dynamic_load_car_charge_from[0]["idle_at"] == my_predbat.midnight_utc + timedelta(minutes=my_predbat.dynamic_load_car_minute(my_predbat.now_utc_real)),
            "state {}".format(my_predbat.dynamic_load_car_charge_from),
        )

        print("Test 57l: the cycle that plans on the boundary bridges the poll's pause with its idle reading")
        # Poll idle at 13:59:45; the 14:00 cycle reads idle and plans until 14:01:10 with the poll paused; the car
        # started at 14:00:20 and the first poll after the plan sees it charging at 14:01:15, inside 14:00-14:02
        two_minute_cycle = [{"start": 840, "end": 842, "kwh": 0.2, "octopus": True}]
        confirmed_after(two_minute_cycle, [(839, 45, "off")])
        _cycle(my_predbat, 840, 0, slots=two_minute_cycle)
        _sensor(my_predbat, "on")
        my_predbat.car_charging_slots = [list(two_minute_cycle)]
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 841, 15))
        failed |= _check("t57l confirmed after the plan", my_predbat.midnight_utc + timedelta(minutes=870) in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "state {}".format(my_predbat.dynamic_load_car_charge_from))
        failed |= _check("t57l ...but not without the cycle's idle reading", not confirmed_after(two_minute_cycle, [(839, 45, "off"), (841, 15, "on")]))

        print("Test 57m: a car seen starting that has since stopped no longer counts")
        # Car 1 starts at 14:00:15 and stops by 14:00:30; car 0's sensor still shows a charge that ended before 14:00.
        # The confirmation car 1's start gave at 14:00:15 is cleared to see what the 14:00:30 poll alone decides
        two_cars_confirmed_after([(840, 0, "on", "off"), (840, 15, "on", "on")])
        for state_1 in ("off", "unavailable"):
            my_predbat.dynamic_load_car_confirmed_periods = {}
            my_predbat.dynamic_load_car_charge_from[1] = {"entity": my_predbat.dynamic_load_car_sensors[1], "charging": True, "idle_at": None, "from": my_predbat.midnight_utc + timedelta(minutes=840, seconds=15)}
            _sensors(my_predbat, "on", state_1)
            my_predbat.car_charging_slots = [list(one_minute), []]
            my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 30))
            failed |= _check(
                "t57m car 1 now {} does not confirm car 0".format(state_1),
                my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()),
                "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods),
            )

        print("Test 57n: readings of a sensor the car no longer uses do not count")
        # Car 0 is seen starting at 14:00:15 on its old sensor (no dispatch yet), then car_charging_now is changed to an
        # entity still showing a charge that ended before 14:00, and a 14:00-14:01 dispatch is listed
        _reset(my_predbat)
        my_predbat.car_charging_slots = [[]]
        _sensor(my_predbat, "off")
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 5))
        _sensor(my_predbat, "on")
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 15))
        my_predbat.args["car_charging_now"] = SENSOR_1
        my_predbat.ha_interface.dummy_items[SENSOR_1] = "on"
        my_predbat.dynamic_load_car_refresh_sensors()
        my_predbat.car_charging_slots = [list(one_minute)]
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 30))
        failed |= _check("t57n changed sensor not confirmed at 14:00:30", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "state {}".format(my_predbat.dynamic_load_car_charge_from))
        # ...nor does the old sensor's idle reading make the new one's first charging reading a start
        _reset(my_predbat)
        my_predbat.car_charging_slots = [list(one_minute)]
        _sensor(my_predbat, "off")
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 5))
        my_predbat.args["car_charging_now"] = SENSOR_1
        my_predbat.ha_interface.dummy_items[SENSOR_1] = "on"
        my_predbat.dynamic_load_car_refresh_sensors()
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 15))
        failed |= _check("t57n old sensor's idle reading does not count", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "state {}".format(my_predbat.dynamic_load_car_charge_from))

        print("Test 57o: readings from before dynamic load was switched off do not count once it is back on")
        confirmed_after(one_minute, [(840, 5, "off")])
        my_predbat.octopus_intelligent_dynamic = False
        _cycle(my_predbat, 840, 20, slots=one_minute)
        failed |= _check("t57o switched off clears the readings", my_predbat.dynamic_load_car_charge_from == {}, "state {}".format(my_predbat.dynamic_load_car_charge_from))
        my_predbat.octopus_intelligent_dynamic = True
        _sensor(my_predbat, "on")
        my_predbat.car_charging_slots = [list(one_minute)]
        my_predbat.dynamic_load_car_poll(_at(my_predbat, 840, 40))
        failed |= _check(
            "t57o charging after switching back on not a fresh start", my_predbat.midnight_utc + timedelta(minutes=870) not in my_predbat.dynamic_load_car_confirmed_periods.get(0, set()), "state {}".format(my_predbat.dynamic_load_car_charge_from)
        )
    finally:
        for key, value in (("octopus_slot_low_rate", saved_low_rate), ("octopus_slot_max", saved_slot_max)):
            if value is None:
                my_predbat.args.pop(key, None)
            else:
                my_predbat.args[key] = value
    return failed


def _restart(my_predbat):
    """
    Lose the in-memory dispatch-check state, as a restart does, then restore it from storage.
    """
    my_predbat.dynamic_load_car_confirmed = {}
    my_predbat.dynamic_load_car_confirmed_periods = {}
    my_predbat.dynamic_load_car_since = {}
    my_predbat.dynamic_load_car_cancelled = {}
    my_predbat.dynamic_load_car_run = {}
    my_predbat.dynamic_load_car_charge_from = {}
    my_predbat.dynamic_load_car_saved = {}
    # reset() clears it at start-up, before the state is restored
    my_predbat.plan_replace_forced = False
    my_predbat.dynamic_load_car_load()


def _run_persistence(my_predbat):
    """
    The dispatch-check state is saved to storage whenever it changes and restored after a restart, so a
    restart part-way through a dispatch neither loses the kept half hour (GH#5316) nor restarts the start
    band or the cancellation. The grace period does start again, as after any stretch with no evidence.
    """
    failed = False
    saved_components = my_predbat.components
    tmpdir = tempfile.mkdtemp()
    try:
        storage = make_test_storage(my_predbat, tmpdir)
        saves = []
        backend_save = storage.backend.save

        async def counting_save(module, filename, data, **kwargs):
            """Count the writes, then make them."""
            saves.append(filename)
            return await backend_save(module, filename, data, **kwargs)

        storage.backend.save = counting_save
        slots = [{"start": 390, "end": 450, "kwh": 3.0, "octopus": True}]

        print("Test 49: the confirmed half hour and the dispatch run survive a restart, the grace clock starts again")
        _reset(my_predbat)
        my_predbat.components = MockStorageComponents(storage)
        _sensor(my_predbat, "on")
        _cycle(my_predbat, 395, slots=slots)
        _sensor(my_predbat, "off")
        _cycle(my_predbat, 402, slots=slots)
        since = my_predbat.dynamic_load_car_since.get(0)
        failed |= _check("t49 grace clock started", since is not None)
        _at(my_predbat, 403)
        _restart(my_predbat)
        failed |= _check("t49 confirmed restored", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        # Every confirmed half hour too, which a short dispatch's rate is priced from after it is over
        failed |= _check("t49 confirmed half hours restored", my_predbat.dynamic_load_car_confirmed_periods.get(0) == {my_predbat.midnight_utc + timedelta(minutes=420)}, "periods {}".format(my_predbat.dynamic_load_car_confirmed_periods))
        failed |= _check("t49 grace clock not restored", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since))
        failed |= _check("t49 run restored", my_predbat.dynamic_load_car_run.get(0) == {"start": 390, "end": 450}, "run {}".format(my_predbat.dynamic_load_car_run))
        failed |= _check("t49 still trusted", my_predbat.dynamic_load_car_cancelled.get(0) is False, "cancelled {}".format(my_predbat.dynamic_load_car_cancelled))
        failed |= _check("t49 a trusted dispatch does not force a replan", my_predbat.plan_replace_forced is False, "forced {}".format(my_predbat.plan_replace_forced))
        # The car may have charged while Predbat was down, so the grace runs from the first reading after the restart
        changed = _cycle(my_predbat, 404, 30, slots=slots)
        failed |= _check("t49 not cancelled on the old clock", not changed and not my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
        changed = _cycle(my_predbat, 406, 30, slots=slots)
        failed |= _check("t49 cancelled after a fresh grace", changed and my_predbat.dynamic_load_car_cancelled.get(0), "changed {}".format(changed))
        failed |= _check("t49 strip from 07:00", my_predbat.dynamic_load_car_strip_from(0) == 420, "strip from {}".format(my_predbat.dynamic_load_car_strip_from(0)))

        print("Test 50: a cancellation survives a restart, with no evidence either way after it")
        _sensor(my_predbat, "unavailable")
        _at(my_predbat, 407)
        _restart(my_predbat)
        failed |= _check("t50 cancelled restored", my_predbat.dynamic_load_car_cancelled.get(0) is True, "cancelled {}".format(my_predbat.dynamic_load_car_cancelled))
        # The restored plan may have been made at the dispatch rate before the cancellation was acted on, and the
        # check sees no transition after the restart to arm the replan itself (#6363 review)
        failed |= _check("t50 a restored cancellation forces the next replan", my_predbat.plan_replace_forced is True, "forced {}".format(my_predbat.plan_replace_forced))
        my_predbat.plan_replace_forced = False
        _cycle(my_predbat, 408, slots=slots)
        failed |= _check("t50 still cancelled", my_predbat.dynamic_load_car_cancelled.get(0) and _kwh(my_predbat) == [0], "kwh {}".format(_kwh(my_predbat)))
        failed |= _check("t50 a cancellation carried on is not re-armed every cycle", my_predbat.plan_replace_forced is False, "forced {}".format(my_predbat.plan_replace_forced))

        print("Test 51: state is only written when it changes - not for a sensor flapping between unavailable and off")
        count = len(saves)
        _cycle(my_predbat, 409, slots=slots)
        my_predbat.dynamic_load_car_poll(my_predbat.now_utc_real)
        failed |= _check("t51 no write when unchanged", len(saves) == count, "saves {} was {}".format(len(saves), count))
        for step, state in enumerate(["off", "unavailable", "off", "unavailable"]):
            _sensor(my_predbat, state)
            my_predbat.dynamic_load_car_poll(my_predbat.midnight_utc + timedelta(minutes=409, seconds=15 * (step + 1)))
        failed |= _check("t51 no write for a flapping sensor", len(saves) == count, "saves {} was {}".format(len(saves), count))

        print("Test 52: state from a dispatch that is over is not restored, and a confirmation is not kept once its half hour is over")
        _cycle(my_predbat, 425, slots=slots)
        saved = run_async(storage.load("predbat", "dynamic_load_car"))
        failed |= _check("t52 expired confirmation not saved", saved["cars"]["0"]["confirmed"] is None and saved["cars"]["0"]["run"] is not None, "saved {}".format(saved))
        _at(my_predbat, 455)
        _restart(my_predbat)
        failed |= _check(
            "t52 nothing restored",
            not my_predbat.dynamic_load_car_confirmed and not my_predbat.dynamic_load_car_cancelled and not my_predbat.dynamic_load_car_run and not my_predbat.dynamic_load_car_since,
            "confirmed {} cancelled {} run {}".format(my_predbat.dynamic_load_car_confirmed, my_predbat.dynamic_load_car_cancelled, my_predbat.dynamic_load_car_run),
        )
        failed |= _check("t52 a cancellation from a dispatch that is over does not force a replan", my_predbat.plan_replace_forced is False, "forced {}".format(my_predbat.plan_replace_forced))

        print("Test 53: what is still current is judged on the clock_skew clock the times were recorded on")
        saved_skew = my_predbat.args.get("clock_skew", None)
        try:
            _reset(my_predbat)
            my_predbat.components = MockStorageComponents(storage)
            _sensor(my_predbat, "on")
            # With the clock 5 minutes fast, 06:52 real is 06:57 on the plan's clock
            my_predbat.args["clock_skew"] = 5
            _cycle(my_predbat, 387, slots=slots)
            failed |= _check("t53 confirmed 06:30-07:00 on the skewed clock", my_predbat.dynamic_load_car_confirmed.get(0) == my_predbat.midnight_utc + timedelta(minutes=420), "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
            # Real 06:57 is 07:02 on the plan's clock: that half hour is over
            _at(my_predbat, 417)
            _restart(my_predbat)
            failed |= _check("t53 over on the skewed clock is not restored", my_predbat.dynamic_load_car_confirmed.get(0) is None, "confirmed {}".format(my_predbat.dynamic_load_car_confirmed))
        finally:
            if saved_skew is None:
                my_predbat.args.pop("clock_skew", None)
            else:
                my_predbat.args["clock_skew"] = saved_skew

        print("Test 54: a comparison run, a car with no dispatch and a missing or broken store write and restore nothing")
        tmpdir2 = tempfile.mkdtemp()
        try:
            storage2 = make_test_storage(my_predbat, tmpdir2)
            _reset(my_predbat)
            my_predbat.components = MockStorageComponents(storage2)
            _sensor(my_predbat, "on")
            _cycle(my_predbat, 395, slots=slots, save=False)
            _cycle(my_predbat, 395, slots=[])
            failed |= _check("t54 nothing written", run_async(storage2.load("predbat", "dynamic_load_car")) is None)
            run_async(storage2.save("predbat", "dynamic_load_car", ["not", "a", "dict"], format="json"))
            _restart(my_predbat)
            run_async(storage2.save("predbat", "dynamic_load_car", {"cars": {"x": 1, "0": {"confirmed": "junk", "run": {"start": "junk"}}}}, format="json"))
            _restart(my_predbat)
            failed |= _check("t54 junk ignored", not my_predbat.dynamic_load_car_confirmed and not my_predbat.dynamic_load_car_run, "confirmed {} run {}".format(my_predbat.dynamic_load_car_confirmed, my_predbat.dynamic_load_car_run))
            for components in (None, MockStorageComponents(None)):
                my_predbat.components = components
                _cycle(my_predbat, 395, slots=slots)
                _restart(my_predbat)
        finally:
            shutil.rmtree(tmpdir2, ignore_errors=True)
    finally:
        my_predbat.components = saved_components
        shutil.rmtree(tmpdir, ignore_errors=True)
    return failed


def _load_power(my_predbat, states):
    """
    Point load_power at one entity per state (in watts), or remove it when states is None.
    """
    for entity in LOAD_POWER:
        my_predbat.ha_interface.dummy_items.pop(entity, None)
    if states is None:
        my_predbat.args.pop("load_power", None)
        return
    my_predbat.args["load_power"] = LOAD_POWER[: len(states)]
    for entity, state in zip(LOAD_POWER, states):
        my_predbat.ha_interface.dummy_items[entity] = state


def _run_live_load(my_predbat):
    """
    The low-load test also needs the live load_power to be low before it counts as "not charging": the
    5 minute figure lags a car that is ramping up, and a cloud inverter's late readings (GH#5461).
    """
    failed = False
    dispatch = [{"start": 840, "end": 900, "kwh": 7.0, "octopus": True}]
    had_inverter_type = "inverter_type" in my_predbat.args
    saved_inverter_type = my_predbat.args.get("inverter_type", None)
    try:
        print("Test 60: a low 5 minute figure with live load at the car's rate does not cancel")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        # GH#5461: last period 4.80kW against a 6kW threshold, inverter load power 7410W
        my_predbat.load_last_period = 4.8
        _load_power(my_predbat, [7410])
        _cycle(my_predbat, 845, slots=dispatch)
        changed = _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t60 not cancelled", (not changed) and _kwh(my_predbat) == [7.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t60 no clock", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
        _cycle(my_predbat, 855, slots=dispatch)
        failed |= _check("t60 still not cancelled", _kwh(my_predbat) == [7.0], "kwh {}".format(_kwh(my_predbat)))

        print("Test 61: a low 5 minute figure and low live load cancels")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        _load_power(my_predbat, [650])
        _cycle(my_predbat, 845, slots=dispatch)
        changed = _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t61 cancelled", changed and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 62: live load is summed across inverters")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        _load_power(my_predbat, [3700, 3700])
        _cycle(my_predbat, 845, slots=dispatch)
        _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t62 not cancelled", _kwh(my_predbat) == [7.0], "kwh {}".format(_kwh(my_predbat)))

        print("Test 63: an unavailable load_power is no evidence, and restarts the grace")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        _load_power(my_predbat, [300])
        _cycle(my_predbat, 845, slots=dispatch)
        _load_power(my_predbat, ["unavailable"])
        changed = _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t63 not cancelled", (not changed) and _kwh(my_predbat) == [7.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t63 clock cleared", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
        # One inverter of two unreadable is no total either
        _load_power(my_predbat, [300, "unknown"])
        _cycle(my_predbat, 855, slots=dispatch)
        failed |= _check("t63 partial reading", my_predbat.dynamic_load_car_since.get(0) is None, "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
        # An entity HA does not have
        _load_power(my_predbat, [300])
        my_predbat.ha_interface.dummy_items.pop(LOAD_POWER[0], None)
        _cycle(my_predbat, 860, slots=dispatch)
        failed |= _check("t63 missing entity", my_predbat.dynamic_load_car_since.get(0) is None and _kwh(my_predbat) == [7.0], "since {}".format(my_predbat.dynamic_load_car_since.get(0)))

        print("Test 64: without load_power the 5 minute figure decides alone")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.load_last_period = 0.5
        _load_power(my_predbat, None)
        _cycle(my_predbat, 845, slots=dispatch)
        changed = _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t64 cancelled", changed and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 65: live load at the car's rate does not resume a cancelled car while the 5 minute figure is low")
        _load_power(my_predbat, [7400])
        changed = _cycle(my_predbat, 855, slots=dispatch)
        failed |= _check("t65 stays cancelled", (not changed) and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 66: low is under 85% of the car charging threshold")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        _load_power(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 5.2
        failed |= _check("t66 5.2kW is not low", my_predbat.dynamic_load_classify() == "baseline", "status {}".format(my_predbat.dynamic_load_classify()))
        _cycle(my_predbat, 845, slots=dispatch)
        _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t66 not cancelled", _kwh(my_predbat) == [7.0], "kwh {}".format(_kwh(my_predbat)))
        my_predbat.load_last_period = 5.0
        failed |= _check("t66 5.0kW is low", my_predbat.dynamic_load_classify() == "low", "status {}".format(my_predbat.dynamic_load_classify()))
        # ...and the live figure is judged against the same cut-off
        _load_power(my_predbat, [5200])
        _cycle(my_predbat, 855, slots=dispatch)
        _cycle(my_predbat, 860, slots=dispatch)
        failed |= _check("t66 live 5.2kW holds the slots", _kwh(my_predbat) == [7.0], "kwh {}".format(_kwh(my_predbat)))
        _load_power(my_predbat, [5000])
        _cycle(my_predbat, 865, slots=dispatch)
        _cycle(my_predbat, 870, slots=dispatch)
        failed |= _check("t66 live 5.0kW cancels", _kwh(my_predbat) == [0], "kwh {}".format(_kwh(my_predbat)))

        # Solis splits the house load across load_power (main) and load_power_1 (bypass/backup), and the
        # inverter sums the two - a car on the bypass side shows only on the second (#5462 review)
        print("Test 67: an inverter's extra load_power_1 sensor is part of the live load")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        my_predbat.args["inverter_type"] = "GS"
        my_predbat.args["load_power_1"] = [LOAD_POWER_EXTRA]
        _load_power(my_predbat, [400])
        my_predbat.ha_interface.dummy_items[LOAD_POWER_EXTRA] = 7200
        _cycle(my_predbat, 845, slots=dispatch)
        changed = _cycle(my_predbat, 850, slots=dispatch)
        failed |= _check("t67 not cancelled", (not changed) and _kwh(my_predbat) == [7.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t67 total", my_predbat.dynamic_load_car_live_load() == (True, 7.6), "live {}".format(my_predbat.dynamic_load_car_live_load()))
        # An unreadable extra sensor leaves no total
        my_predbat.ha_interface.dummy_items[LOAD_POWER_EXTRA] = "unavailable"
        failed |= _check("t67 unavailable extra", my_predbat.dynamic_load_car_live_load() == (True, None), "live {}".format(my_predbat.dynamic_load_car_live_load()))
        _cycle(my_predbat, 855, slots=dispatch)
        failed |= _check("t67 no evidence", my_predbat.dynamic_load_car_since.get(0) is None and _kwh(my_predbat) == [7.0], "since {}".format(my_predbat.dynamic_load_car_since.get(0)))
        # Both low cancels
        my_predbat.ha_interface.dummy_items[LOAD_POWER_EXTRA] = 100
        _cycle(my_predbat, 860, slots=dispatch)
        _cycle(my_predbat, 865, slots=dispatch)
        failed |= _check("t67 both low cancels", _kwh(my_predbat) == [0], "kwh {}".format(_kwh(my_predbat)))
        # The extra sensor left out of apps.yaml counts as nothing, as the inverter reads it
        my_predbat.args.pop("load_power_1", None)
        failed |= _check("t67 extra not set", my_predbat.dynamic_load_car_live_load() == (True, 0.4), "live {}".format(my_predbat.dynamic_load_car_live_load()))
        # An inverter type with one load sensor does not read load_power_1 at all
        my_predbat.args["load_power_1"] = [LOAD_POWER_EXTRA]
        my_predbat.ha_interface.dummy_items[LOAD_POWER_EXTRA] = 7200
        my_predbat.args["inverter_type"] = "GE"
        failed |= _check("t67 single load sensor type", my_predbat.dynamic_load_car_live_load() == (True, 0.4), "live {}".format(my_predbat.dynamic_load_car_live_load()))
    finally:
        _load_power(my_predbat, None)
        my_predbat.args.pop("load_power_1", None)
        my_predbat.ha_interface.dummy_items.pop(LOAD_POWER_EXTRA, None)
        if had_inverter_type:
            my_predbat.args["inverter_type"] = saved_inverter_type
        else:
            my_predbat.args.pop("inverter_type", None)
    return failed


def _run_force_hold(my_predbat):
    """A car a charger is force-holding is never cancelled for not charging, and the grace clock restarts after."""
    failed = False
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    my_predbat.car_force_hold_until = {0: _at(my_predbat, 840) + timedelta(minutes=30)}
    for minute, seconds in ((840, 10), (842, 10), (845, 0)):
        changed = _cycle(my_predbat, minute, seconds)
        failed |= _check("force hold {}".format(minute), not changed and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
    failed |= _check("force hold clock", 0 not in my_predbat.dynamic_load_car_since, str(my_predbat.dynamic_load_car_since))
    my_predbat.car_force_hold_until = {}
    changed = _cycle(my_predbat, 846, 0)
    failed |= _check("after hold first sighting", not changed and _kwh(my_predbat) == [3.5, 3.5])
    changed = _cycle(my_predbat, 848, 10)
    failed |= _check("after hold grace passed", changed and _kwh(my_predbat) == [0, 0])
    return failed


def _run_stale_load(my_predbat):
    """
    A cloud inverter polled every 15 minutes (#6471): a low window with no reading newer than its start is no evidence,
    so the reading from before a dispatch cannot cancel a car that has started charging. A grace period already running is
    kept through such a window, and the next newer reading decides it.
    """
    failed = False
    dispatch = [{"start": 840, "end": 960, "kwh": 14.0, "octopus": True}]
    had_skew = "clock_skew" in my_predbat.args
    saved_skew = my_predbat.args.pop("clock_skew", None)
    saved_reading_at = my_predbat.load_reading_at
    try:
        midnight = my_predbat.midnight_utc

        print("Test 80: low load and no reading since before the dispatch does not cancel")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        # The last poll was at 13:59, before the dispatch started at 14:00
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=839), 2100)}
        for minute in (845, 850, 855):
            changed = _cycle(my_predbat, minute, slots=dispatch)
            failed |= _check("t80 {} not cancelled".format(minute), (not changed) and _kwh(my_predbat) == [14.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t80 no clock", my_predbat.dynamic_load_car_since.get(0) is None, str(my_predbat.dynamic_load_car_since))

        print("Test 81: a newer low reading starts the grace period, a stale window keeps it, the next newer low reading cancels")
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=854), 2100)}
        _cycle(my_predbat, 855, slots=dispatch)
        since = my_predbat.dynamic_load_car_since.get(0)
        failed |= _check("t81 clock started", since == midnight + timedelta(minutes=855), "since {}".format(since))
        for minute in (860, 865):
            changed = _cycle(my_predbat, minute, slots=dispatch)
            failed |= _check("t81 {} kept".format(minute), (not changed) and my_predbat.dynamic_load_car_since.get(0) == since, "changed {} since {}".format(changed, my_predbat.dynamic_load_car_since.get(0)))
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=869), 2100)}
        changed = _cycle(my_predbat, 870, slots=dispatch)
        failed |= _check("t81 cancelled", changed and _kwh(my_predbat) == [0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))

        print("Test 82: a newer reading that is not low ends the grace period")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=854), 2100)}
        _cycle(my_predbat, 855, slots=dispatch)
        _cycle(my_predbat, 860, slots=dispatch)
        my_predbat.load_last_period = 7.0
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=869), 2100)}
        changed = _cycle(my_predbat, 870, slots=dispatch)
        failed |= _check("t82 not cancelled", (not changed) and _kwh(my_predbat) == [14.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t82 clock cleared", my_predbat.dynamic_load_car_since.get(0) is None, str(my_predbat.dynamic_load_car_since))

        print("Test 83: the window is on the real clock - load_minutes is built from the skewed now against real history times")
        my_predbat.args["clock_skew"] = 2
        _at(my_predbat, 870)
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=865, seconds=30), 2100)}
        failed |= _check("t83 fresh", my_predbat.dynamic_load_car_load_age() == "fresh", my_predbat.dynamic_load_car_load_age())
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=864, seconds=30), 2100)}
        failed |= _check("t83 awaiting", my_predbat.dynamic_load_car_load_age() == "awaiting", my_predbat.dynamic_load_car_load_age())
        my_predbat.args.pop("clock_skew", None)
        my_predbat.load_reading_at = {}
        failed |= _check("t83 no cloud source", my_predbat.dynamic_load_car_load_age() == "fresh")

        print("Test 83b: a component thread adding or removing its entry mid-check does not break the check")
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=865, seconds=30), 2100)}
        expected = my_predbat.dynamic_load_car_load_age()
        real_minutes_of = my_predbat.dynamic_load_car_minutes_of

        def minutes_of_while_inserting(read_at):
            """Stand in for the GE Cloud thread writing the dict while the plan thread is part way through it."""
            my_predbat.load_reading_at["other"] = (read_at, 2100)
            return real_minutes_of(read_at)

        my_predbat.dynamic_load_car_minutes_of = minutes_of_while_inserting
        try:
            age = my_predbat.dynamic_load_car_load_age()
            failed |= _check("t83b concurrent write", age == expected, "{} expected {}".format(age, expected))
        except RuntimeError as e:
            failed |= _check("t83b concurrent write", False, "raised {}".format(e))
        finally:
            del my_predbat.dynamic_load_car_minutes_of

        print("Test 84: a source that has stopped reporting is no evidence, and restarts a running grace period")
        _reset(my_predbat)
        _sensor(my_predbat, None)
        my_predbat.car_energy_reported_load = True
        my_predbat.car_charging_threshold = 6.0 / 60.0
        my_predbat.battery_rate_max_discharge = 8.0 / 60.0
        my_predbat.load_last_period = 0.6
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=854), 2100)}
        _cycle(my_predbat, 855, slots=dispatch)
        failed |= _check("t84 clock started", my_predbat.dynamic_load_car_since.get(0) is not None, str(my_predbat.dynamic_load_car_since))
        # 35 minutes on with no newer reading (a 429 hold, say): down
        changed = _cycle(my_predbat, 895, slots=dispatch)
        failed |= _check("t84 down", my_predbat.dynamic_load_car_load_age() == "down", my_predbat.dynamic_load_car_load_age())
        failed |= _check("t84 not cancelled", (not changed) and _kwh(my_predbat) == [14.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
        failed |= _check("t84 clock restarted", my_predbat.dynamic_load_car_since.get(0) is None, str(my_predbat.dynamic_load_car_since))
        # The first reading after it is low: a fresh grace period, not an instant cancellation
        my_predbat.load_reading_at = {"gecloud": (midnight + timedelta(minutes=899), 2100)}
        changed = _cycle(my_predbat, 900, slots=dispatch)
        failed |= _check("t84 fresh start", (not changed) and _kwh(my_predbat) == [14.0], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
    finally:
        my_predbat.load_reading_at = saved_reading_at
        my_predbat.args.pop("clock_skew", None)
        if had_skew:
            my_predbat.args["clock_skew"] = saved_skew
    return failed


def _run_cancelled_for_export(my_predbat):
    """
    A car whose slot the plan has cancelled for an export is not charging because something - the user's own automation on
    binary_sensor.predbat_car_charging_cancelled - is holding it off, so it is never judged a failed dispatch inside that slot.
    """
    failed = False
    _reset(my_predbat)
    _sensor(my_predbat, "off")
    my_predbat.car_cancelled_for_export = {0: [(840, 870)]}
    for minute, seconds in ((840, 10), (842, 10), (845, 0)):
        changed = _cycle(my_predbat, minute, seconds)
        failed |= _check("cancelled for export {}".format(minute), not changed and _kwh(my_predbat) == [3.5, 3.5], "changed {} kwh {}".format(changed, _kwh(my_predbat)))
    failed |= _check("cancelled for export clock", 0 not in my_predbat.dynamic_load_car_since, str(my_predbat.dynamic_load_car_since))
    # Once the slot is no longer cancelled the check runs again, from a fresh grace period
    my_predbat.car_cancelled_for_export = {}
    changed = _cycle(my_predbat, 846, 0)
    failed |= _check("after cancel first sighting", not changed and _kwh(my_predbat) == [3.5, 3.5])
    changed = _cycle(my_predbat, 848, 10)
    failed |= _check("after cancel grace passed", changed and _kwh(my_predbat) == [0, 0])
    return failed


def test_dynamic_load_car_not_charging(my_predbat):
    """
    Dynamic load cancels the car slots, and their cheap rate, while a car in its slot is not charging.
    """
    print("*** Running test: Dynamic load car not charging")
    saved_state = {field: copy.deepcopy(getattr(my_predbat, field, None)) for field in STATE_FIELDS}
    # The fixture's apps.yaml sets load_power, which the load test would read live: the scenarios that
    # want it set it themselves (_run_live_load()), the rest judge the 5 minute figure alone
    had_load_power = "load_power" in my_predbat.args
    saved_load_power = my_predbat.args.pop("load_power", None)
    try:
        failed = _run(my_predbat)
        failed |= _run_force_hold(my_predbat)
        failed |= _run_cancelled_for_export(my_predbat)
        failed |= _run_live_load(my_predbat)
        failed |= _run_stale_load(my_predbat)
    finally:
        if had_load_power:
            my_predbat.args["load_power"] = saved_load_power
        for field, value in saved_state.items():
            setattr(my_predbat, field, value)
    print("*** Dynamic load car not charging test {}".format("FAILED" if failed else "PASSED"))
    return failed
