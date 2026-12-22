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
car_charging_plan_enable (apps.yaml, per car, default True) turns Predbat's own car planning off.

A charger integration wires car_charging_planned to its plug sensor whether or not anything will
start the charger, and with car_charging_from_battery off a planned car slot holds the battery. Where
nothing drives the charger, that is a hold for a charge that never comes while the house imports. With
car_charging_plan_enable False the car gets no planned slots, so the only hold left is the one
car_charging_now gives while the car is actually charging. Octopus Intelligent cars are untouched:
Octopus plans those, not Predbat.
"""

IOG_SENSOR = "binary_sensor.octopus_energy_intelligent_dispatching_test"
LOW_RATES = [
    {"start": 60, "end": 120, "average": 5.0},
    {"start": 1440, "end": 1500, "average": 5.0},
]
SAVED_ARGS = ("car_charging_plan_enable", "octopus_intelligent_slot")
SWITCH = "input_boolean.car_planning_test"


def _check(name, condition, detail=""):
    """
    Print an error for a failed condition and return whether it failed.
    """
    if not condition:
        print("ERROR: {} {}".format(name, detail))
        return True
    return False


def _cars(my_predbat, count, plan_enable):
    """
    count plugged-in cars with room for charge and cheap windows to charge in.
    """
    my_predbat.num_cars = count
    my_predbat.car_charging_planned = [True] * count
    my_predbat.car_charging_now = [False] * count
    my_predbat.car_charging_plan_enable = list(plan_enable)
    my_predbat.car_charging_plan_smart = [False] * count
    my_predbat.car_charging_plan_max_price = [0] * count
    my_predbat.car_charging_plan_time = ["23:59:00"] * count
    my_predbat.car_charging_battery_size = [100.0] * count
    my_predbat.car_charging_limit = [100.0] * count
    my_predbat.car_charging_rate = [7.4] * count
    my_predbat.car_charging_soc = [50.0] * count
    my_predbat.car_charging_soc_next = [None] * count
    my_predbat.car_charging_exclusive = [False] * count
    my_predbat.car_charging_slots = [[] for _ in range(count)]
    my_predbat.car_charging_loss = 1.0
    my_predbat.octopus_intelligent_charging = True
    my_predbat.low_rates = list(LOW_RATES)
    my_predbat.low_rates_tariff = my_predbat.low_rates


def _read(my_predbat, count, value):
    """
    The per-car car_charging_plan_enable that get_car_charging_planned reads from apps.yaml value (None: not set).
    """
    my_predbat.num_cars = count
    if value is None:
        my_predbat.args.pop("car_charging_plan_enable", None)
    else:
        my_predbat.args["car_charging_plan_enable"] = value
    my_predbat.get_car_charging_planned()
    return my_predbat.car_charging_plan_enable


def test_car_charging_plan_enable(my_predbat):
    """
    car_charging_plan_enable reads per car with a default of True, and when False Predbat plans no car slots.
    """
    print("**** Running car_charging_plan_enable tests ****")
    failed = False
    saved = {arg: my_predbat.args.get(arg) for arg in SAVED_ARGS}
    try:
        print("Test 1: not set in apps.yaml, planning is on for every car")
        failed |= _check("default", _read(my_predbat, 2, None) == [True, True], my_predbat.car_charging_plan_enable)

        print("Test 2: a single value applies to every car")
        failed |= _check("single false", _read(my_predbat, 2, False) == [False, False], my_predbat.car_charging_plan_enable)

        print("Test 3: a list sets each car")
        failed |= _check("list", _read(my_predbat, 2, [True, False]) == [True, False], my_predbat.car_charging_plan_enable)

        print("Test 3b: text values and a switch read as true/false - quoted 'false' or 'off' is off, never bool('off')")
        failed |= _check("quoted false", _read(my_predbat, 2, "false") == [False, False], my_predbat.car_charging_plan_enable)
        failed |= _check("quoted off", _read(my_predbat, 2, "off") == [False, False], my_predbat.car_charging_plan_enable)
        failed |= _check("list of text", _read(my_predbat, 2, ["off", "on"]) == [False, True], my_predbat.car_charging_plan_enable)
        my_predbat.ha_interface.dummy_items[SWITCH] = "off"
        failed |= _check("switch off", _read(my_predbat, 2, SWITCH) == [False, False], my_predbat.car_charging_plan_enable)
        my_predbat.ha_interface.dummy_items[SWITCH] = "on"
        failed |= _check("switch on", _read(my_predbat, 2, SWITCH) == [True, True], my_predbat.car_charging_plan_enable)

        print("Test 4: planning on, a plugged-in car is planned")
        my_predbat.args.pop("octopus_intelligent_slot", None)
        _cars(my_predbat, 1, [True])
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("planned when on", 0 in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 5: planning off, a plugged-in car gets no slots")
        _cars(my_predbat, 1, [False])
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("no slots when off", my_predbat.car_charging_slots[0] == [], my_predbat.car_charging_slots)
        failed |= _check("not planned by Predbat", 0 not in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 6: planning off, a car charging now still gets no slots - its hold comes from car_charging_now")
        _cars(my_predbat, 1, [False])
        my_predbat.car_charging_now = [True]
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("no slots when charging now", my_predbat.car_charging_slots[0] == [], my_predbat.car_charging_slots)
        failed |= _check("not planned when charging now", 0 not in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 7: per car, only the car with planning on is planned")
        _cars(my_predbat, 2, [True, False])
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("car 0 planned", my_predbat.car_planned_by_predbat == {0}, my_predbat.car_planned_by_predbat)
        failed |= _check("car 1 no slots", my_predbat.car_charging_slots[1] == [], my_predbat.car_charging_slots)

        print("Test 7b: a list shorter than num_cars leaves the cars past its end on, the default")
        failed |= _check("short list", _read(my_predbat, 3, [False, False]) == [False, False, True], my_predbat.car_charging_plan_enable)

        print("Test 9: a car whose charger owns the plans (evcc) is not planned for charging now alone - it is charging on its own, from the sun")
        _cars(my_predbat, 1, [True])
        my_predbat.car_charging_planned = [False]
        my_predbat.car_charging_now = [True]
        my_predbat.car_charging_plan_external = {0}
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("external no plan, no slots", my_predbat.car_charging_slots[0] == [], my_predbat.car_charging_slots)
        failed |= _check("external no plan, not planned", 0 not in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 9b: plugged in with no plan from its charger, the log says so rather than calling the car unplugged")
        _cars(my_predbat, 1, [True])
        my_predbat.car_charging_planned = [False]
        my_predbat.car_charging_plugged = [True]
        my_predbat.car_charging_plan_external = {0}
        logs = []
        saved_log = my_predbat.log
        my_predbat.log = lambda message, *args, **kwargs: logs.append(str(message))
        try:
            my_predbat.fetch_sensor_data_car_planning()
        finally:
            my_predbat.log = saved_log
        failed |= _check("no plan message", any("plugged in but its charger has no plan" in line for line in logs), logs)
        failed |= _check("not called unplugged", not any("not plugged in" in line for line in logs), logs)

        print("Test 10: with a plan from its charger (car_charging_planned on) the same car is planned")
        _cars(my_predbat, 1, [True])
        my_predbat.car_charging_plan_external = {0}
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("external with plan, planned", 0 in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 11: an ordinary car charging now is still planned - only the external cars wait for a plan")
        _cars(my_predbat, 1, [True])
        my_predbat.car_charging_planned = [False]
        my_predbat.car_charging_now = [True]
        my_predbat.car_charging_plan_external = set()
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("ordinary charging now, planned", 0 in my_predbat.car_planned_by_predbat, my_predbat.car_planned_by_predbat)

        print("Test 8: an Octopus Intelligent car keeps the slots Octopus gave it, whatever the setting")
        _cars(my_predbat, 1, [False])
        my_predbat.args["octopus_intelligent_slot"] = [IOG_SENSOR]
        iog_slots = [{"start": 60, "end": 120, "kwh": 7.4, "average": 7.0, "cost": 51.8, "soc": 57.4}]
        my_predbat.car_charging_slots = [list(iog_slots)]
        my_predbat.fetch_sensor_data_car_planning()
        failed |= _check("IOG slots kept", my_predbat.car_charging_slots[0] == iog_slots, my_predbat.car_charging_slots)
    finally:
        my_predbat.car_charging_plan_external = set()
        for arg, value in saved.items():
            if value is None:
                my_predbat.args.pop(arg, None)
            else:
                my_predbat.args[arg] = value

    if failed:
        print("Test: car_charging_plan_enable FAILED")
    else:
        print("Test: car_charging_plan_enable PASSED")
    return failed
