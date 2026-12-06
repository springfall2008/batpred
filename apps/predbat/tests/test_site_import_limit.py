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
Site import limit tests (#5490).

The model's battery clamp is covered by the site_import_limit_* scenarios in test_model.py.
These cover the car planner (cars share the headroom left after the house load, in car-number
order), the slot merge, the battery clamp helper and the C++ kernel fallback.
"""

from types import SimpleNamespace

from const import PREDICT_STEP
from prediction import clamp_battery_to_site_import
from prediction_kernel import kernel_supported
from tests.test_infra import reset_inverter
from utils import merge_car_slots

CAR_KW = 7.0
CHEAP_RATE = 10.0
DEAR_RATE = 20.0


def _setup_cars(my_predbat, num_cars, house_kw, site_limit_kw, car_kwh=21.0):
    """Two price windows from now (6 hours cheap, then 6 hours dear), a flat house load forecast and num_cars cars wanting car_kwh each."""
    reset_inverter(my_predbat)
    now = my_predbat.minutes_now
    my_predbat.low_rates = [
        {"start": now, "end": now + 360, "average": CHEAP_RATE},
        {"start": now + 360, "end": now + 720, "average": DEAR_RATE},
    ]
    ready = (now + 720) % (24 * 60)
    my_predbat.num_cars = num_cars
    my_predbat.car_charging_battery_size = [100.0] * num_cars
    my_predbat.car_charging_limit = [car_kwh] * num_cars
    my_predbat.car_charging_soc = [0.0] * num_cars
    my_predbat.car_charging_soc_next = [None] * num_cars
    my_predbat.car_charging_rate = [CAR_KW] * num_cars
    my_predbat.car_charging_loss = 1.0
    my_predbat.car_charging_plan_max_price = [0] * num_cars
    my_predbat.car_charging_plan_smart = [True] * num_cars
    my_predbat.car_charging_plan_time = ["{:02d}:{:02d}:00".format(ready // 60, ready % 60)] * num_cars
    my_predbat.car_charging_slots = [[] for _ in range(num_cars)]
    my_predbat.car_cancelled_for_export = {}
    my_predbat.site_import_limit = site_limit_kw / 60.0
    house_step = house_kw * PREDICT_STEP / 60.0
    # The car planner reads the house load forecast through step_data_history(); give it a flat one
    my_predbat.step_data_history = lambda *args, **kwargs: {minute: house_step for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, PREDICT_STEP)}


def _restore(my_predbat):
    """Drop the step_data_history override and the limit so later tests see the real ones."""
    if "step_data_history" in my_predbat.__dict__:
        del my_predbat.step_data_history
    my_predbat.site_import_limit = 0
    reset_inverter(my_predbat)


def _plan_cars(my_predbat, num_cars):
    """Plan each car in car-number order, as fetch_sensor_data_car_planning() does."""
    for car_n in range(num_cars):
        my_predbat.car_charging_slots[car_n] = my_predbat.plan_car_charging(car_n, my_predbat.low_rates)


def _total_kwh(slots):
    """Total grid kWh planned across slots."""
    return round(sum(slot["kwh"] for slot in slots), 2)


def _max_step_kw(my_predbat, car_n=None):
    """Highest planned car power (kW) in any 5-minute step, for one car or all of them."""
    now = my_predbat.minutes_now
    return max(my_predbat.car_charge_slot_kwh(minute, minute + PREDICT_STEP, car_n=car_n) * 60.0 / PREDICT_STEP for minute in range(now, now + 720, PREDICT_STEP))


def _check(name, condition, message):
    """Print an error and return True when condition is false."""
    if not condition:
        print("ERROR: {}: {}".format(name, message))
        return True
    return False


def run_site_import_limit_car_tests(my_predbat):
    """Car planner under a site import limit."""
    failed = False

    # No limit: the car takes 3 hours at its full rate in the cheap window, as one slot
    _setup_cars(my_predbat, 1, house_kw=4.0, site_limit_kw=0)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("no_limit", _total_kwh(slots) == 21.0, "planned {} kWh, expected 21".format(_total_kwh(slots)))
    failed |= _check("no_limit", len(slots) == 1 and slots[0]["end"] - slots[0]["start"] == 180, "expected one 180 minute slot, got {}".format(slots))

    # 10 kW limit and a 4 kW house: the car is planned at 6 kW, so it needs 3.5 hours, still in the cheap window and still one slot
    _setup_cars(my_predbat, 1, house_kw=4.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("capped", _total_kwh(slots) == 21.0, "planned {} kWh, expected 21".format(_total_kwh(slots)))
    failed |= _check("capped", _max_step_kw(my_predbat) <= 6.0 + 0.01, "car planned above the 6 kW left, peak {} kW".format(_max_step_kw(my_predbat)))
    failed |= _check("capped", len(slots) == 1 and slots[0]["end"] - slots[0]["start"] == 210, "expected one merged 210 minute slot, got {}".format(slots))
    failed |= _check("capped", all(slot["average"] == CHEAP_RATE for slot in slots), "car spilled out of the cheap window: {}".format(slots))

    # A 2 kW house on a 10 kW limit leaves the car only 8 kW... but the car's own 7 kW is less, so nothing changes
    _setup_cars(my_predbat, 1, house_kw=2.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("not_binding", len(slots) == 1 and slots[0]["end"] - slots[0]["start"] == 180 and _total_kwh(slots) == 21.0, "expected the unlimited plan, got {}".format(slots))

    # Tight limit: 3 kW left, so the cheap window holds 18 kWh and the last 3 kWh go into the dear window
    _setup_cars(my_predbat, 1, house_kw=7.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("spill", _total_kwh(slots) == 21.0, "planned {} kWh, expected 21".format(_total_kwh(slots)))
    cheap = round(sum(slot["kwh"] for slot in slots if slot["average"] == CHEAP_RATE), 2)
    failed |= _check("spill", cheap == 18.0, "expected 18 kWh in the cheap window, got {}".format(cheap))

    # House load alone over the limit: no car charging at all
    _setup_cars(my_predbat, 1, house_kw=10.5, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    failed |= _check("house_over", my_predbat.car_charging_slots[0] == [], "expected no car slots, got {}".format(my_predbat.car_charging_slots[0]))

    # Two 7 kW cars, 10 kW limit, 1 kW house: car 0 keeps its full rate, car 1 fits around it and the total never passes 9 kW
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 2)
    car0 = my_predbat.car_charging_slots[0]
    car1 = my_predbat.car_charging_slots[1]
    failed |= _check("two_cars", _total_kwh(car0) == 21.0 and _total_kwh(car1) == 21.0, "planned {} and {} kWh, expected 21 each".format(_total_kwh(car0), _total_kwh(car1)))
    failed |= _check("two_cars", len(car0) == 1 and car0[0]["end"] - car0[0]["start"] == 180, "car 0 should keep its full-rate plan, got {}".format(car0))
    failed |= _check("two_cars", _max_step_kw(my_predbat) <= 9.0 + 0.01, "cars planned above the 9 kW left, peak {} kW".format(_max_step_kw(my_predbat)))
    failed |= _check("two_cars", _max_step_kw(my_predbat, car_n=1) <= CAR_KW + 0.01, "car 1 planned above its own rate, peak {} kW".format(_max_step_kw(my_predbat, car_n=1)))

    _restore(my_predbat)
    return failed


def run_site_import_limit_unit_tests():
    """Battery clamp helper, slot merge and the kernel fallback."""
    failed = False

    # AC charge of 1 kWh with 0.25 kWh of house load and a 0.75 kWh limit: the battery keeps 0.5 kWh
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0, 0, 0, 0.25, 0.75, 1.0, 1.0, 1.0, False)
    failed |= _check("clamp_ac", abs(battery_draw + 0.5) < 1e-6 and pv_dc == 0 and pv_ac == 0, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Inverter losses: 0.9 efficient, so 0.5 kWh of grid headroom stores 0.45 kWh
    battery_draw, _, _ = clamp_battery_to_site_import(-1.0, 0, 0, 0, 0.25, 0.75, 0.9, 1 / 0.9, 1.0, False)
    failed |= _check("clamp_loss", abs(battery_draw + 0.45) < 1e-6, "got {}".format(battery_draw))

    # Hybrid: 0.5 kWh of DC PV plus 0.25 kWh of grid headroom
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0.5, 0, 0.5, 0, 0.25, 1.0, 1.0, 1.0, True)
    failed |= _check("clamp_hybrid", abs(battery_draw + 0.75) < 1e-6 and abs(pv_dc - 0.5) < 1e-6 and pv_ac == 0, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Hybrid with the house over the limit: the battery gives up PV until the house is back under it
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0.5, 0, 0.5, 0.75, 0.5, 1.0, 1.0, 1.0, True)
    failed |= _check("clamp_hybrid_house_over", abs(battery_draw + 0.25) < 1e-6 and abs(pv_ac - 0.25) < 1e-6, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Already under the limit: untouched
    battery_draw, _, _ = clamp_battery_to_site_import(-0.25, 0, 0, 0, 0.25, 0.75, 1.0, 1.0, 1.0, False)
    failed |= _check("clamp_under", battery_draw == -0.25, "got {}".format(battery_draw))

    # Merge: back-to-back slots at the same rate and price join, a different rate or a gap does not
    slots = [
        {"start": 0, "end": 30, "kwh": 3.0, "cost": 30.0, "average": 10.0, "octopus": False},
        {"start": 30, "end": 60, "kwh": 3.0, "cost": 30.0, "average": 10.0, "octopus": False},
        {"start": 60, "end": 90, "kwh": 2.0, "cost": 20.0, "average": 10.0, "octopus": False},
        {"start": 120, "end": 150, "kwh": 2.0, "cost": 20.0, "average": 10.0, "octopus": False},
    ]
    merged = merge_car_slots(slots)
    failed |= _check("merge", [(slot["start"], slot["end"], slot["kwh"]) for slot in merged] == [(0, 60, 6.0), (60, 90, 2.0), (120, 150, 2.0)], "got {}".format(merged))
    failed |= _check("merge", slots[0]["end"] == 30, "merge changed its input")

    # The C++ kernel does not model the limit yet, so a run with it set falls back to Python
    pred = SimpleNamespace(debug_enable=False, kernel_handle=1, site_import_limit=0)
    failed |= _check("kernel", kernel_supported(pred, None, PREDICT_STEP), "kernel refused without a limit")
    pred.site_import_limit = 10.0 / 60.0
    failed |= _check("kernel", not kernel_supported(pred, None, PREDICT_STEP), "kernel used with a site import limit set")

    return failed


def run_site_import_limit_config_tests(my_predbat):
    """site_import_limit read from apps.yaml: a number in W, or an entity in W or kW, and no limit when unset or unavailable."""
    failed = False
    ha = my_predbat.ha_interface
    had_arg = "site_import_limit" in my_predbat.args
    original_arg = my_predbat.args.get("site_import_limit")
    sensors = ["sensor.test_site_import_limit_kw", "input_number.test_site_import_limit"]
    original_sensors = {entity_id: ha.dummy_items.get(entity_id) for entity_id in sensors}
    try:
        ha.dummy_items["sensor.test_site_import_limit_kw"] = {"state": 14.5, "unit_of_measurement": "kW"}
        ha.dummy_items["input_number.test_site_import_limit"] = {"state": 9000, "unit_of_measurement": "W"}

        cases = [
            ("unset", None, 0),
            ("number", 17250, 17250),
            ("kW sensor", "sensor.test_site_import_limit_kw", 14500),
            ("input_number in W", "input_number.test_site_import_limit", 9000),
            ("negative", -100, 0),
        ]
        for name, value, expect_w in cases:
            if value is None:
                my_predbat.args.pop("site_import_limit", None)
            else:
                my_predbat.args["site_import_limit"] = value
            got_w = round(my_predbat.fetch_site_import_limit() * 60000, 3)
            failed |= _check("config_" + name, got_w == expect_w, "expected {} W, got {} W".format(expect_w, got_w))

        # The entity is read again every cycle, so a change is picked up on the next read
        my_predbat.args["site_import_limit"] = "input_number.test_site_import_limit"
        ha.dummy_items["input_number.test_site_import_limit"] = {"state": 6000, "unit_of_measurement": "W"}
        got_w = round(my_predbat.fetch_site_import_limit() * 60000, 3)
        failed |= _check("config_entity_change", got_w == 6000, "expected the changed 6000 W, got {} W".format(got_w))

        # An unavailable entity means no limit
        ha.dummy_items["input_number.test_site_import_limit"] = {"state": "unavailable", "unit_of_measurement": "W"}
        got_w = round(my_predbat.fetch_site_import_limit() * 60000, 3)
        failed |= _check("config_unavailable", got_w == 0, "expected no limit, got {} W".format(got_w))
    finally:
        if had_arg:
            my_predbat.args["site_import_limit"] = original_arg
        else:
            my_predbat.args.pop("site_import_limit", None)
        for entity_id, item in original_sensors.items():
            if item is None:
                ha.dummy_items.pop(entity_id, None)
            else:
                ha.dummy_items[entity_id] = item
    return failed


def run_site_import_limit_tests(my_predbat):
    """Site import limit tests (#5490)."""
    print("**** Running site import limit tests ****")
    failed = run_site_import_limit_unit_tests()
    failed |= run_site_import_limit_config_tests(my_predbat)
    try:
        failed |= run_site_import_limit_car_tests(my_predbat)
    finally:
        _restore(my_predbat)
    return failed
