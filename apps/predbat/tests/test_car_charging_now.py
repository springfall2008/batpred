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
car_charging_now is evidence that the car is drawing power, never a slot.

It holds the battery for the car ("Hold for car", see test_execute.py) and, with dynamic load on,
models the car's load for the rest of the current plan interval - but it never adds a slot to the
published car plan or an Octopus Intelligent dispatch. Those come only from the Predbat car planner
or from Octopus. A slot added from car_charging_now drove binary_sensor.predbat_car_charging_slot,
which an automation uses to start the charger, so the charge kept itself going into peak rates.
"""

import copy

from const import CAR_CHARGING_LIMIT_UNCAPPED, PREDICT_STEP
from prediction import Prediction
from tests.test_infra import reset_inverter

SENSOR = "binary_sensor.car_charging_now_test"

STATE_FIELDS = (
    "num_cars",
    "minutes_now",
    "car_charging_now",
    "car_charging_planned",
    "car_charging_soc",
    "car_charging_limit",
    "car_charging_rate",
    "car_charging_loss",
    "car_charging_plan_smart",
    "car_charging_plan_max_price",
    "car_charging_plan_time",
    "car_charging_slots",
    "car_charging_now_slots",
    "car_charging_from_battery",
    "car_charging_hold",
    "car_charging_energy",
    "car_charging_threshold",
    "car_energy_reported_load",
    "set_charge_window",
    "update_pending",
    "dynamic_load_car_sensors",
    "metric_dynamic_load_adjust",
    "load_last_period",
    "load_last_status",
    "dynamic_load_baseline",
    "battery_rate_max_discharge",
    "low_rates",
    "octopus_slots",
    "octopus_intelligent_charging",
    "car_charging_manual_soc",
    "car_charging_battery_size",
    "car_charging_limit_model",
    "car_charging_soc_next",
    "dispatch_timeline_pending",
    "car_charging_exclusive",
    "car_charging_planned_response",
    "car_charging_now_response",
    "car_charging_plan_smart",
    "car_charging_battery_size",
)
IOG_SENSOR = "binary_sensor.octopus_intelligent_slot_test"
SAVED_ARGS = ("car_charging_now", "octopus_intelligent_slot", "car_charging_now_response")


def _check(name, condition, detail=""):
    """
    Print an error for a failed condition and return whether it failed.
    """
    if not condition:
        print("ERROR: {} {}".format(name, detail))
        return True
    return False


def _car(my_predbat, charging_now):
    """
    A single car, plugged in and with room for charge, reporting charging_now.
    """
    my_predbat.num_cars = 1
    my_predbat.car_charging_now = [charging_now]
    my_predbat.car_charging_planned = [True]
    my_predbat.car_charging_soc = [0.0]
    my_predbat.car_charging_limit = [50.0]
    my_predbat.car_charging_rate = [7.2]
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_charging_plan_smart = [False]
    my_predbat.car_charging_plan_max_price = [0]
    my_predbat.car_charging_plan_time = ["07:00:00"]
    my_predbat.car_charging_slots = [[]]
    my_predbat.car_charging_now_slots = [[]]
    my_predbat.car_charging_from_battery = False
    my_predbat.set_charge_window = True


def _sensor(my_predbat, state):
    """
    Point car_charging_now at a real entity reporting state, or remove it when state is None.
    """
    if state is None:
        my_predbat.args.pop("car_charging_now", None)
    else:
        my_predbat.args["car_charging_now"] = SENSOR
        my_predbat.ha_interface.dummy_items[SENSOR] = state
    my_predbat.dynamic_load_car_refresh_sensors()


def _run_plan(my_predbat):
    """
    The Predbat car planner never adds a slot of its own for a car that is charging now.
    """
    failed = False
    print("Test 1: charging now with no low-rate slots plans nothing")
    _car(my_predbat, True)
    my_predbat.minutes_now = 12 * 60
    plan = my_predbat.plan_car_charging(0, [])
    failed |= _check("t1 no slot", plan == [], "plan {}".format(plan))

    print("Test 2: charging now only plans the low-rate slots")
    low_rates = [{"start": 14 * 60, "end": 15 * 60, "average": 7.0}]
    plan = my_predbat.plan_car_charging(0, low_rates)
    failed |= _check("t2 low-rate slot only", [slot["start"] for slot in plan] == [14 * 60], "plan {}".format(plan))
    return failed


def _run_iog(my_predbat):
    """
    With Octopus Intelligent, a car charging outside any dispatch gets no pretend dispatch - and so
    neither a car slot nor the cheap rate a real dispatch would bring.
    """
    failed = False
    print("Test 17: charging now adds no Octopus Intelligent dispatch")
    _car(my_predbat, True)
    my_predbat.minutes_now = 12 * 60
    my_predbat.octopus_intelligent_charging = True
    my_predbat.octopus_slots = [[]]
    my_predbat.car_charging_manual_soc = [False]
    my_predbat.car_charging_battery_size = [100.0]
    my_predbat.dispatch_timeline_pending = []
    my_predbat.args["octopus_intelligent_slot"] = IOG_SENSOR
    my_predbat.ha_interface.dummy_items[IOG_SENSOR] = "off"
    my_predbat.fetch_sensor_data_cars(save=False)
    failed |= _check("t17 no dispatch", my_predbat.octopus_slots == [[]], "octopus_slots {}".format(my_predbat.octopus_slots))
    failed |= _check("t17 no car slot", my_predbat.car_charging_slots == [[]], "slots {}".format(my_predbat.car_charging_slots))

    # The sensor says the car is drawing power, which outranks a modelled SoC saying it is full - as it
    # does for execute_plan()'s hold - so the prediction's fill clamp is lifted for that car and the
    # hold is modelled too (#5245 review)
    print("Test 18: a car charging now is not treated as full by the prediction")
    failed |= _check("t18 uncapped", my_predbat.car_charging_limit_model == [CAR_CHARGING_LIMIT_UNCAPPED], "model {}".format(my_predbat.car_charging_limit_model))
    _car(my_predbat, False)
    my_predbat.octopus_slots = [[]]
    my_predbat.car_charging_manual_soc = [False]
    my_predbat.car_charging_battery_size = [100.0]
    my_predbat.dispatch_timeline_pending = []
    my_predbat.fetch_sensor_data_cars(save=False)
    failed |= _check("t18 not charging, real limit", my_predbat.car_charging_limit_model is None, "model {}".format(my_predbat.car_charging_limit_model))
    return failed


def _run_poll(my_predbat):
    """
    The 15 second loop replans as soon as a car_charging_now entity flips, so the hold follows it.
    """
    failed = False
    _car(my_predbat, False)
    my_predbat.metric_dynamic_load_adjust = False

    print("Test 3: a car that starts charging asks for a replan")
    _sensor(my_predbat, "on")
    my_predbat.update_pending = False
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t3 due", due and my_predbat.update_pending, "due {}".format(due))

    print("Test 4: no change, no replan")
    my_predbat.car_charging_now = [True]
    my_predbat.update_pending = False
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t4 not due", (not due) and not my_predbat.update_pending, "due {}".format(due))

    print("Test 5: a car that stops charging asks for a replan")
    _sensor(my_predbat, "off")
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t5 due", due and my_predbat.update_pending, "due {}".format(due))

    print("Test 6: unavailable is no evidence")
    _sensor(my_predbat, "unavailable")
    my_predbat.update_pending = False
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t6 not due", (not due) and not my_predbat.update_pending, "due {}".format(due))

    # The plan models a car charging now whether or not there is a hold to apply, so a flip always
    # changes the plan (#5245 review)
    print("Test 7: the poll replans even when the car may charge from the battery - the plan models the car")
    _sensor(my_predbat, "off")
    my_predbat.car_charging_from_battery = True
    my_predbat.update_pending = False
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t7 due", due and my_predbat.update_pending, "due {}".format(due))
    my_predbat.car_charging_from_battery = False

    print("Test 8: no poll without a real entity")
    _sensor(my_predbat, None)
    my_predbat.update_pending = False
    due = my_predbat.car_charging_now_poll()
    failed |= _check("t8 not due", (not due) and not my_predbat.update_pending, "due {}".format(due))
    return failed


def _dynamic(my_predbat, charging_now, load_kw=1.0, slots=None):
    """
    Run dynamic_load() at 12:10, mid-way through the 12:00-12:30 plan interval.
    """
    reset_inverter(my_predbat)
    _car(my_predbat, charging_now)
    my_predbat.minutes_now = 12 * 60 + 10
    my_predbat.battery_rate_max_discharge = 5.0 / 60.0
    my_predbat.car_charging_threshold = 3.0 / 60.0
    my_predbat.car_energy_reported_load = True
    my_predbat.car_charging_hold = False
    my_predbat.car_charging_energy = None
    my_predbat.load_last_status = "baseline"
    my_predbat.load_last_period = load_kw
    if slots is not None:
        my_predbat.car_charging_slots = [slots]
    my_predbat.dynamic_load()


def _run_dynamic(my_predbat):
    """
    With dynamic load on, a car charging now is modelled for the rest of the interval - for the
    prediction and the export windows only, never in the published car plan.
    """
    failed = False
    now = 12 * 60 + 10
    end = 12 * 60 + 30
    expected_kwh = 7.2 * (end - now) / 60

    print("Test 9: charging now models the car to the end of the interval")
    my_predbat.metric_dynamic_load_adjust = True
    _dynamic(my_predbat, True)
    now_slots = my_predbat.car_charging_now_slots[0]
    failed |= _check("t9 one slot", len(now_slots) == 1, "slots {}".format(now_slots))
    if len(now_slots) == 1:
        failed |= _check("t9 bounds", now_slots[0]["start"] == now and now_slots[0]["end"] == end, "slot {}".format(now_slots[0]))
        failed |= _check("t9 kwh", abs(now_slots[0]["kwh"] - expected_kwh) < 0.001, "slot {}".format(now_slots[0]))
    failed |= _check("t9 published plan untouched", my_predbat.car_charging_slots == [[]], "slots {}".format(my_predbat.car_charging_slots))
    model = my_predbat.car_charging_slots_model()
    failed |= _check("t9 model includes it", len(model[0]) == 1 and model[0][0]["start"] == now, "model {}".format(model))

    # The model is always a fresh outer list, with or without charging-now slots, so a caller that
    # edits it can never edit the published car plan (#5245 review)
    print("Test 9b: the model never hands back the published car plan's own list")
    saved_now_slots = my_predbat.car_charging_now_slots
    my_predbat.car_charging_now_slots = [[]]
    model_empty = my_predbat.car_charging_slots_model()
    failed |= _check("t9b copy without now-slots", model_empty is not my_predbat.car_charging_slots and model_empty == my_predbat.car_charging_slots, "model {}".format(model_empty))
    model_empty[0].append({"start": 0, "end": 30, "kwh": 1.0})
    failed |= _check("t9b editing it leaves the plan alone", my_predbat.car_charging_slots == [[]], "slots {}".format(my_predbat.car_charging_slots))
    my_predbat.car_charging_now_slots = saved_now_slots

    print("Test 10: an export window over the charging car is blocked, a later one is not")
    failed |= _check("t10 hit", my_predbat.hit_car_window(now, end + 30), "")
    failed |= _check("t10 miss", not my_predbat.hit_car_window(end + 60, end + 90), "")

    print("Test 11: the live prediction models it, a replay built without it does not")
    step = PREDICT_STEP
    pv_step = {minute: 0.0 for minute in range(0, my_predbat.forecast_minutes, step)}
    load_step = {minute: 0.1 for minute in range(0, my_predbat.forecast_minutes, step)}
    pred = Prediction(my_predbat, pv_step, pv_step, load_step, load_step, car_charging_slots=model)
    failed |= _check("t11 live", pred.car_charging_slots == model, "slots {}".format(pred.car_charging_slots))
    pred = Prediction(my_predbat, pv_step, pv_step, load_step, load_step)
    failed |= _check("t11 replay", pred.car_charging_slots == [[]], "slots {}".format(pred.car_charging_slots))

    print("Test 12: not charging now, nothing modelled")
    _dynamic(my_predbat, False)
    failed |= _check("t12 none", my_predbat.car_charging_now_slots == [[]], "slots {}".format(my_predbat.car_charging_now_slots))

    # The plan models the car whether or not dynamic load is on: execute_plan() holds the battery for
    # it either way, and an export window the plan picked over it would skip that hold (#5245 review).
    # Only the high-load baseline - a dynamic load feature - is left alone.
    print("Test 13: dynamic load off still models the car and blocks export over it, but sets no baseline")
    my_predbat.metric_dynamic_load_adjust = False
    _dynamic(my_predbat, True, load_kw=12.0)
    failed |= _check("t13 modelled", len(my_predbat.car_charging_now_slots[0]) == 1, "slots {}".format(my_predbat.car_charging_now_slots))
    failed |= _check("t13 export blocked", my_predbat.hit_car_window(now, end + 30), "")
    failed |= _check("t13 no baseline", not my_predbat.dynamic_load_baseline, "baseline {}".format(my_predbat.dynamic_load_baseline))
    my_predbat.metric_dynamic_load_adjust = True

    print("Test 14: a planned slot already covering now models the car, so nothing is added")
    _dynamic(my_predbat, True, slots=[{"start": 12 * 60, "end": 13 * 60, "kwh": 7.2}])
    failed |= _check("t14 none", my_predbat.car_charging_now_slots == [[]], "slots {}".format(my_predbat.car_charging_now_slots))

    print("Test 15: a covering slot with no energy left does not model the car, so it is added")
    _dynamic(my_predbat, True, slots=[{"start": 12 * 60, "end": 13 * 60, "kwh": 0}])
    failed |= _check("t15 added", len(my_predbat.car_charging_now_slots[0]) == 1, "slots {}".format(my_predbat.car_charging_now_slots))

    print("Test 16: the car's load is taken out of the high-load baseline, so it is not counted twice")
    _dynamic(my_predbat, True, load_kw=12.0)
    expected_baseline = (12.0 - 7.2) / 60 * PREDICT_STEP
    values = list(my_predbat.dynamic_load_baseline.values())
    failed |= _check("t16 baseline", values and all(abs(value - expected_baseline) < 0.001 for value in values), "baseline {}".format(my_predbat.dynamic_load_baseline))
    return failed


POWER_SENSOR = "sensor.car_charging_power_test"


def _power(my_predbat, state, unit="kW"):
    """
    Point car_charging_now at a charging power sensor reporting state in unit.
    """
    my_predbat.args["car_charging_now"] = POWER_SENSOR
    item = {"state": state}
    if unit:
        item["unit_of_measurement"] = unit
    my_predbat.ha_interface.dummy_items[POWER_SENSOR] = item
    my_predbat.dynamic_load_car_refresh_sensors()


def _run_power(my_predbat):
    """
    car_charging_now can be a charging power sensor (some chargers, e.g. Wallbox, have no "charging"
    sensor): a number is a power, converted to watts from its unit, and 500W or more is charging - above a
    charger's standby draw (a GivEnergy charger reads 270W while suspended), below the smallest charge.
    """
    failed = False
    print("Test 19: the car_charging_now parser")
    my_predbat.car_charging_now_response = ["yes", "on", "enable", "true"]
    cases = [
        (True, True),
        (False, False),
        ("on", True),
        ("off", False),
        ("Charging", False),
        (500.0, True),
        (499.0, False),
        ("270", False),
        ("7200", True),
        ("0", False),
        (None, None),
        ("unavailable", None),
        ("unknown", None),
    ]
    for raw, expected in cases:
        value = my_predbat.car_charging_now_value(raw)
        failed |= _check("t19 {!r}".format(raw), value is expected, "got {!r}".format(value))

    print("Test 20: a kW power sensor is read in watts, every cycle and live")
    _car(my_predbat, False)
    _power(my_predbat, "7.2")
    my_predbat.get_car_charging_planned()
    failed |= _check("t20 cycle charging", my_predbat.car_charging_now == [True], "now {}".format(my_predbat.car_charging_now))
    failed |= _check("t20 live charging", my_predbat.car_charging_now_reading(0) is True, "")
    _power(my_predbat, "0.1")
    my_predbat.get_car_charging_planned()
    failed |= _check("t20 cycle 100W is not charging", my_predbat.car_charging_now == [False], "now {}".format(my_predbat.car_charging_now))
    failed |= _check("t20 live 100W is not charging", my_predbat.car_charging_now_reading(0) is False, "")

    print("Test 21: a power sensor with no unit is taken as watts")
    _power(my_predbat, "600", unit=None)
    failed |= _check("t21 600W", my_predbat.car_charging_now_reading(0) is True, "")
    _power(my_predbat, "450", unit=None)
    failed |= _check("t21 450W", my_predbat.car_charging_now_reading(0) is False, "")

    print("Test 22: the poll replans when the power crosses the threshold, not when it just moves")
    _car(my_predbat, True)
    my_predbat.update_pending = False
    _power(my_predbat, "6.8")
    failed |= _check("t22 still charging", not my_predbat.car_charging_now_poll(), "")
    _power(my_predbat, "0.05")
    failed |= _check("t22 stopped", my_predbat.car_charging_now_poll(), "")
    my_predbat.ha_interface.dummy_items.pop(POWER_SENSOR, None)
    return failed


def _run_default_response(my_predbat):
    """
    With car_charging_now_response unset, a charger status sensor reading "Charging" (e.g. a Zappi's
    plug_status) counts as charging. It did not before (GH#5335), so the Octopus Intelligent check
    cancelled the car's dispatch while it charged and the house battery lost the dispatch rate.
    """
    failed = False
    print("Test 23: the default car_charging_now_response accepts a charger's Charging status")
    _car(my_predbat, False)
    my_predbat.args.pop("car_charging_now_response", None)
    for state, expected in (("Charging", True), ("EV Connected", False), ("on", True), ("off", False)):
        _sensor(my_predbat, state)
        my_predbat.get_car_charging_planned()
        failed |= _check("t23 cycle {!r}".format(state), my_predbat.car_charging_now == [expected], "now {}".format(my_predbat.car_charging_now))
        failed |= _check("t23 live {!r}".format(state), my_predbat.car_charging_now_reading(0) is expected, "")

    print("Test 24: a car_charging_now_response set in apps.yaml replaces the default rather than adding to it")
    my_predbat.args["car_charging_now_response"] = ["yes", "on", "true"]
    _sensor(my_predbat, "Charging")
    my_predbat.get_car_charging_planned()
    failed |= _check("t24 Charging not in the set list", my_predbat.car_charging_now == [False], "now {}".format(my_predbat.car_charging_now))
    _sensor(my_predbat, None)
    return failed


def test_car_charging_now(my_predbat):
    """
    car_charging_now holds the battery and feeds the model, but never adds a car slot.
    """
    print("*** Running test: car_charging_now")
    saved_state = {field: copy.deepcopy(getattr(my_predbat, field, None)) for field in STATE_FIELDS}
    saved_args = {key: copy.deepcopy(my_predbat.args[key]) for key in SAVED_ARGS if key in my_predbat.args}
    try:
        failed = _run_plan(my_predbat)
        failed |= _run_poll(my_predbat)
        failed |= _run_dynamic(my_predbat)
        failed |= _run_iog(my_predbat)
        failed |= _run_power(my_predbat)
        failed |= _run_default_response(my_predbat)
    finally:
        for field, value in saved_state.items():
            setattr(my_predbat, field, value)
        for key in SAVED_ARGS:
            if key in saved_args:
                my_predbat.args[key] = saved_args[key]
            else:
                my_predbat.args.pop(key, None)
        my_predbat.ha_interface.dummy_items.pop(SENSOR, None)
        my_predbat.ha_interface.dummy_items.pop(IOG_SENSOR, None)
        my_predbat.ha_interface.dummy_items.pop(POWER_SENSOR, None)
        my_predbat.dynamic_load_car_refresh_sensors()
    print("*** car_charging_now test {}".format("FAILED" if failed else "PASSED"))
    return failed
