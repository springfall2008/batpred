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
order), the slot merge, the battery clamp helper and that the C++ kernel is still used with a limit set.
"""

import contextlib
import io
from types import SimpleNamespace

from const import PREDICT_STEP, PV_SCENARIO_NOMINAL
from prediction import clamp_battery_to_site_import
from prediction_kernel import kernel_supported
from tests.test_infra import reset_inverter, reset_rates, simple_scenario
from utils import merge_car_slots

CAR_KW = 7.0
CHEAP_RATE = 10.0
DEAR_RATE = 20.0


def _setup_cars(my_predbat, num_cars, house_kw, site_limit_kw, car_kwh=21.0, loss=1.0, max_price=0, house_kw_first_hour=None, start_offset=0):
    """
    Two price windows from now (6 hours cheap, then 6 hours dear), a house load forecast and num_cars cars wanting car_kwh each.

    house_kw_first_hour sets a different house load for the first hour, start_offset starts the cheap window that many
    minutes after now, and max_price leaves out windows dearer than it (0 = no maximum).
    """
    reset_inverter(my_predbat)
    now = my_predbat.minutes_now
    my_predbat.low_rates = [
        {"start": now + start_offset, "end": now + 360, "average": CHEAP_RATE},
        {"start": now + 360, "end": now + 720, "average": DEAR_RATE},
    ]
    my_predbat.low_rates_tariff = my_predbat.low_rates
    my_predbat.car_planned_by_predbat = set(range(num_cars))
    ready = (now + 720) % (24 * 60)
    my_predbat.num_cars = num_cars
    my_predbat.car_charging_battery_size = [100.0] * num_cars
    my_predbat.car_charging_limit = [car_kwh] * num_cars
    my_predbat.car_charging_soc = [0.0] * num_cars
    my_predbat.car_charging_soc_next = [None] * num_cars
    my_predbat.car_charging_rate = [CAR_KW] * num_cars
    my_predbat.car_charging_loss = loss
    my_predbat.car_charging_plan_max_price = [max_price] * num_cars
    my_predbat.car_charging_plan_smart = [True] * num_cars
    my_predbat.car_charging_plan_time = ["{:02d}:{:02d}:00".format(ready // 60, ready % 60)] * num_cars
    my_predbat.car_charging_slots = [[] for _ in range(num_cars)]
    my_predbat.car_cancelled_for_export = {}
    my_predbat.car_charging_now_slots = [[] for _ in range(num_cars)]
    my_predbat.site_import_limit = site_limit_kw / 60.0
    house_step = house_kw * PREDICT_STEP / 60.0
    first_hour_step = (house_kw if house_kw_first_hour is None else house_kw_first_hour) * PREDICT_STEP / 60.0
    # The car planner reads the house load forecast through step_data_history(); give it a fixed one
    my_predbat.step_data_history = lambda *args, **kwargs: {minute: (first_hour_step if minute < 60 else house_step) for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, PREDICT_STEP)}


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


def _step_kw(my_predbat, minute, car_n=None):
    """Planned car power (kW) in the 5-minute step starting at minute, for one car or all of them, without rounding."""
    kwh = 0.0
    for other_car in range(my_predbat.num_cars) if car_n is None else [car_n]:
        cancelled = my_predbat.car_cancelled_for_export.get(other_car, [])
        for slot in my_predbat.car_charging_slots[other_car]:
            if (slot["start"], slot["end"]) in cancelled or slot["end"] <= slot["start"]:
                continue
            overlap = min(slot["end"], minute + PREDICT_STEP) - max(slot["start"], minute)
            if overlap > 0:
                kwh += slot["kwh"] / (slot["end"] - slot["start"]) * overlap
    return kwh * 60.0 / PREDICT_STEP


def _max_step_kw(my_predbat, car_n=None, start=0, end=720):
    """Highest planned car power (kW) in any 5-minute step from start to end minutes after now, for one car or all of them."""
    now = my_predbat.minutes_now
    return max(_step_kw(my_predbat, minute, car_n=car_n) for minute in range(now + start, now + end, PREDICT_STEP))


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

    # House load exactly at the limit: no room at all, so no car slots
    _setup_cars(my_predbat, 1, house_kw=10.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    failed |= _check("house_equal", my_predbat.car_charging_slots[0] == [], "expected no car slots, got {}".format(my_predbat.car_charging_slots[0]))

    # Car already at its target: nothing to plan whatever the limit
    _setup_cars(my_predbat, 1, house_kw=4.0, site_limit_kw=10.0)
    my_predbat.car_charging_soc = [21.0]
    _plan_cars(my_predbat, 1)
    failed |= _check("car_full", my_predbat.car_charging_slots[0] == [], "expected no car slots, got {}".format(my_predbat.car_charging_slots[0]))

    # Charging loss: the cap is on grid power, and the car still gets its 21 kWh (23.33 kWh from the grid)
    _setup_cars(my_predbat, 1, house_kw=4.0, site_limit_kw=10.0, loss=0.9)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    car_kwh = round(sum(slot["kwh"] * 0.9 for slot in slots), 2)
    failed |= _check("loss", car_kwh == 21.0, "car receives {} kWh, expected 21".format(car_kwh))
    failed |= _check("loss", _max_step_kw(my_predbat) <= 6.0 + 0.01, "car planned above the 6 kW left, peak {} kW".format(_max_step_kw(my_predbat)))

    # A price cap that leaves out the dear window: the cheap window holds only 18 kWh under the limit, and the plan stops there
    _setup_cars(my_predbat, 1, house_kw=7.0, site_limit_kw=10.0, max_price=CHEAP_RATE)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("max_price", _total_kwh(slots) == 18.0, "planned {} kWh, expected the 18 kWh that fit".format(_total_kwh(slots)))
    failed |= _check("max_price", all(slot["average"] == CHEAP_RATE for slot in slots), "car planned in the dear window: {}".format(slots))

    # House load that changes: 8 kW in the first hour leaves the car 2 kW, then 7 kW once the house drops to 2 kW.
    # The two rates stay separate slots, and every step stays under the limit
    _setup_cars(my_predbat, 1, house_kw=2.0, site_limit_kw=10.0, house_kw_first_hour=8.0)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    now = my_predbat.minutes_now
    first_hour_kw = _max_step_kw(my_predbat, end=60)
    failed |= _check("varying_house", _total_kwh(slots) == 21.0, "planned {} kWh, expected 21".format(_total_kwh(slots)))
    failed |= _check("varying_house", abs(first_hour_kw - 2.0) < 0.01, "car should take the 2 kW left in the first hour, got {} kW".format(first_hour_kw))
    failed |= _check("varying_house", _max_step_kw(my_predbat, start=60) <= CAR_KW + 0.01, "car planned above its own rate after the first hour")
    failed |= _check("varying_house", len(slots) >= 2 and slots[0]["end"] == now + 60 and slots[1]["start"] == now + 60, "expected the 2 kW hour as its own slot, got {}".format(slots))

    # A window that starts part way through a plan slot: the slots start at the window, end on whole minutes, and the energy is all there
    _setup_cars(my_predbat, 1, house_kw=4.0, site_limit_kw=10.0, car_kwh=20.3, start_offset=7)
    _plan_cars(my_predbat, 1)
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("unaligned", _total_kwh(slots) == 20.3, "planned {} kWh, expected 20.3".format(_total_kwh(slots)))
    failed |= _check("unaligned", slots and slots[0]["start"] == now + 7, "expected the first slot to start at the window, got {}".format(slots))
    failed |= _check("unaligned", all(isinstance(slot["start"], int) and isinstance(slot["end"], int) for slot in slots), "slot times must be whole minutes: {}".format(slots))

    # Car 0's own slots (here an Octopus dispatch Predbat did not plan) are taken off before car 1 is planned
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=10.0)
    my_predbat.car_charging_slots[0] = [{"start": now, "end": now + 120, "kwh": 14.0, "average": CHEAP_RATE, "octopus": True}]
    my_predbat.car_charging_slots[1] = my_predbat.plan_car_charging(1, my_predbat.low_rates)
    car1_first_two_hours = _max_step_kw(my_predbat, car_n=1, end=120)
    failed |= _check("octopus_car0", car1_first_two_hours <= 2.0 + 0.01, "car 1 planned above the 2 kW car 0 leaves, peak {} kW".format(car1_first_two_hours))
    failed |= _check("octopus_car0", _total_kwh(my_predbat.car_charging_slots[1]) == 21.0, "car 1 planned {} kWh, expected 21".format(_total_kwh(my_predbat.car_charging_slots[1])))

    # ...but a car 0 slot cancelled for an export takes no headroom
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=10.0)
    my_predbat.car_charging_slots[0] = [{"start": now, "end": now + 120, "kwh": 14.0, "average": CHEAP_RATE, "octopus": False}]
    my_predbat.car_cancelled_for_export = {0: [(now, now + 120)]}
    my_predbat.car_charging_slots[1] = my_predbat.plan_car_charging(1, my_predbat.low_rates)
    car1_peak = _max_step_kw(my_predbat, car_n=1)
    failed |= _check("cancelled_car0", car1_peak >= CAR_KW - 0.01, "car 1 should have its full rate while car 0's slot is cancelled, peak {} kW".format(car1_peak))
    my_predbat.car_cancelled_for_export = {}

    # A car 0 charging now outside its plan is modelled with a charging-now slot (car_charging_slots_model()), so it
    # takes headroom from car 1 too: 7 kW for the first 30 minutes, where it also replaces car 0's planned 3 kW slot
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=10.0)
    my_predbat.car_charging_now_slots[0] = [{"start": now, "end": now + 30, "kwh": 3.5, "octopus": False}]
    my_predbat.car_charging_slots[0] = [{"start": now, "end": now + 60, "kwh": 3.0, "average": CHEAP_RATE, "octopus": False}]
    headroom = my_predbat.car_site_import_headroom(1)
    to_kw = 60.0 / PREDICT_STEP
    first = headroom[now] * to_kw
    second = headroom[now + 30] * to_kw
    later = headroom[now + 60] * to_kw
    failed |= _check("now_slot_car0", abs(first - 2.0) < 1e-6, "car 1 headroom while car 0 charges now {} kW, expected 2".format(first))
    failed |= _check("now_slot_car0_after", abs(second - 6.0) < 1e-6, "car 1 headroom after car 0's charging-now slot {} kW, expected 6 (car 0's planned 3 kW)".format(second))
    failed |= _check("now_slot_car0_later", abs(later - 9.0) < 1e-6, "car 1 headroom with car 0 done {} kW, expected 9".format(later))
    my_predbat.car_charging_slots[1] = my_predbat.plan_car_charging(1, my_predbat.low_rates)
    car1_first = _max_step_kw(my_predbat, car_n=1, end=30)
    failed |= _check("now_slot_car0_plan", car1_first <= 2.0 + 0.01, "car 1 planned above the 2 kW car 0 leaves while charging now, peak {} kW".format(car1_first))

    _restore(my_predbat)
    return failed


def _flat_load_step(my_predbat, house_kw):
    """A flat house load forecast in the plan's format: kWh per PREDICT_STEP keyed by minutes from now."""
    return {minute: house_kw * PREDICT_STEP / 60.0 for minute in range(0, my_predbat.forecast_minutes + my_predbat.plan_interval_minutes, PREDICT_STEP)}


def run_site_import_limit_recap_tests(my_predbat):
    """
    recap_car_slots_for_site_import(): cars first planned against the fetch-time house forecast are re-planned
    against the plan's final one, so cars plus house stay under the limit in every slot.
    """
    failed = False
    now = my_predbat.minutes_now

    # Planned against a 2 kW house, re-capped against a final 5 kW one: the car drops from 7 kW to the 5 kW left
    # and spills into more of the cheap window to still reach 21 kWh
    _setup_cars(my_predbat, 1, house_kw=2.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    failed |= _check("recap_higher", _max_step_kw(my_predbat) > 5.0 + 0.01, "test setup: the fetch-time plan should use the car's full rate")
    my_predbat.recap_car_slots_for_site_import(_flat_load_step(my_predbat, 5.0))
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("recap_higher", _max_step_kw(my_predbat) <= 5.0 + 0.01, "car planned above the 5 kW the final forecast leaves, peak {} kW".format(_max_step_kw(my_predbat)))
    failed |= _check("recap_higher", _total_kwh(slots) == 21.0, "planned {} kWh, expected 21".format(_total_kwh(slots)))

    # The other way: planned against an 8 kW house, the final forecast is 2 kW, so the car gets its full 7 kW back
    _setup_cars(my_predbat, 1, house_kw=8.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    my_predbat.recap_car_slots_for_site_import(_flat_load_step(my_predbat, 2.0))
    slots = my_predbat.car_charging_slots[0]
    failed |= _check("recap_lower", abs(_max_step_kw(my_predbat) - CAR_KW) < 0.01, "car should get its full rate back, peak {} kW".format(_max_step_kw(my_predbat)))
    failed |= _check("recap_lower", len(slots) == 1 and slots[0]["end"] - slots[0]["start"] == 180, "expected the one 3 hour slot, got {}".format(slots))

    # Two cars, re-capped in car-number order: car 0 keeps 7 kW, car 1 takes what car 0 and the final 4 kW house leave
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=12.0)
    _plan_cars(my_predbat, 2)
    my_predbat.recap_car_slots_for_site_import(_flat_load_step(my_predbat, 4.0))
    failed |= _check("recap_two_cars", _max_step_kw(my_predbat) <= 8.0 + 0.01, "cars planned above the 8 kW left, peak {} kW".format(_max_step_kw(my_predbat)))
    failed |= _check("recap_two_cars", abs(_max_step_kw(my_predbat, car_n=0) - CAR_KW) < 0.01, "car 0 should keep its full rate, peak {} kW".format(_max_step_kw(my_predbat, car_n=0)))
    failed |= _check(
        "recap_two_cars",
        _total_kwh(my_predbat.car_charging_slots[0]) == 21.0 and _total_kwh(my_predbat.car_charging_slots[1]) == 21.0,
        "planned {} and {} kWh, expected 21 each".format(_total_kwh(my_predbat.car_charging_slots[0]), _total_kwh(my_predbat.car_charging_slots[1])),
    )

    # A car Predbat did not plan (here an Octopus dispatch on car 0) keeps its slots, and still takes its headroom first
    _setup_cars(my_predbat, 2, house_kw=1.0, site_limit_kw=10.0)
    octopus_slots = [{"start": now, "end": now + 120, "kwh": 14.0, "average": CHEAP_RATE, "octopus": True}]
    my_predbat.car_charging_slots[0] = [dict(slot) for slot in octopus_slots]
    my_predbat.car_planned_by_predbat = {1}
    my_predbat.car_charging_slots[1] = my_predbat.plan_car_charging(1, my_predbat.low_rates)
    my_predbat.recap_car_slots_for_site_import(_flat_load_step(my_predbat, 2.0))
    failed |= _check("recap_octopus", my_predbat.car_charging_slots[0] == octopus_slots, "the Octopus car's slots changed: {}".format(my_predbat.car_charging_slots[0]))
    car1_first_two_hours = _max_step_kw(my_predbat, car_n=1, end=120)
    failed |= _check("recap_octopus", car1_first_two_hours <= 1.0 + 0.01, "car 1 planned above the 1 kW car 0 and the house leave, peak {} kW".format(car1_first_two_hours))

    # No limit: nothing is re-planned, whatever the forecast
    _setup_cars(my_predbat, 1, house_kw=2.0, site_limit_kw=10.0)
    _plan_cars(my_predbat, 1)
    my_predbat.site_import_limit = 0
    before = my_predbat.car_charging_slots[0]
    my_predbat.recap_car_slots_for_site_import(_flat_load_step(my_predbat, 9.0))
    failed |= _check("recap_no_limit", my_predbat.car_charging_slots[0] is before, "slots were re-planned without a limit")

    _restore(my_predbat)
    return failed


def run_site_import_limit_plan_test():
    """
    End to end through calculate_plan(): a car slot planned at the full 11 kW (as if against a lower fetch-time
    forecast) is re-capped so that, in every step, the car plus the plan's own house forecast stays within the 12 kW limit.
    """
    # Imported here: unit_test imports this module, so a top level import would be circular
    from unit_test import create_predbat
    from tests.test_random_scenarios import RANDOM_TEMPLATE, apply_scenario_to_predbat

    failed = False
    minutes_now = 12 * 60
    night_start = 23 * 60 + 30
    scenario = {
        "id": 0,
        "seed": 0,
        "params": {
            "battery": {"soc_max_kwh": 20.0, "initial_soc_percent": 20.0, "rate_max_charge_kw": 5.0, "rate_max_discharge_kw": 5.0},
            "inverter": {"hybrid": False, "inverter_limit_kw": 5.0, "export_limit_kw": 5.0},
            "clock": {"minutes_now": minutes_now},
            "load_scaling": {"nominal": 1.0, "pv10": 1.0, "pv90": 1.0},
            "cars": {"num_cars": 1, "battery_kwh": [100.0], "slots": [[{"start": night_start, "end": night_start + 180, "kwh": 33.0, "average": 7.0, "cost": 231.0, "octopus": False}]]},
        },
        "data": {
            "rate_import_day": [7.0 if (minute >= night_start or minute < 5 * 60 + 30) else 30.0 for minute in range(1440)],
            "rate_export_day": [5.0] * 1440,
            "load_day_kwh": [4.0 / 60.0] * 1440,
            "pv_day_kw": [0.0] * 1440,
        },
    }
    plan_predbat = create_predbat()
    with contextlib.redirect_stdout(io.StringIO()):
        reset_inverter(plan_predbat)
        plan_predbat.read_debug_yaml(RANDOM_TEMPLATE)
        plan_predbat.config_root = "./"
        plan_predbat.save_restore_dir = "./"
        plan_predbat.load_user_config()
        apply_scenario_to_predbat(plan_predbat, scenario)
        plan_predbat.car_charging_now_slots = [[]]
        plan_predbat.car_charging_rate = [11.0]
        plan_predbat.car_charging_limit = [33.0]
        plan_predbat.car_charging_soc = [0.0]
        plan_predbat.car_charging_loss = 1.0
        plan_predbat.car_charging_plan_smart = [True]
        plan_predbat.car_charging_plan_time = ["07:00:00"]
        plan_predbat.car_planned_by_predbat = {0}
        plan_predbat.low_rates_tariff = [{"start": night_start, "end": night_start + 360, "average": 7.0}]
        plan_predbat.site_import_limit = 12.0 / 60.0
        plan_predbat.prediction_kernel_enable = True
        plan_predbat.args["threads"] = 0
        plan_predbat.plan_valid = False
        plan_predbat.debug_enable = False
        plan_predbat.calculate_plan(recompute=True)

    slots = plan_predbat.car_charging_slots[0]
    total = round(sum(slot["kwh"] for slot in slots), 2)
    failed |= _check("plan_recap", total == 33.0, "planned {} kWh, expected 33".format(total))
    worst = 0.0
    for minute in range(0, 24 * 60, PREDICT_STEP):
        car_kwh = 0.0
        for slot in slots:
            overlap = min(slot["end"], minutes_now + minute + PREDICT_STEP) - max(slot["start"], minutes_now + minute)
            if overlap > 0:
                car_kwh += slot["kwh"] / (slot["end"] - slot["start"]) * overlap
        house_kwh = plan_predbat.load_minutes_step.get(minute, 0)
        worst = max(worst, (car_kwh + house_kwh) * 60.0 / PREDICT_STEP)
    failed |= _check("plan_recap", worst <= 12.0 + 0.001, "car plus the plan's house forecast reach {} kW, over the 12 kW limit".format(round(worst, 3)))
    failed |= _check("plan_recap", worst > 11.0, "test setup: the car should use the room left, peak {} kW".format(round(worst, 3)))
    return failed


def run_site_import_limit_step_tests(my_predbat):
    """The planner's coarse fast-mode steps (here 30 minutes) clamp the battery to the same limit as 5-minute steps."""
    failed = False
    reset_inverter(my_predbat)
    import_rate = 10.0
    reset_rates(my_predbat, import_rate, 5.0)
    failed_scenario, prediction = simple_scenario(
        "site_import_limit_step5", my_predbat, 0.25, 0, assert_final_metric=import_rate * 18, assert_final_soc=12, with_battery=True, charge=20, battery_size=20, site_import_limit=0.75, return_prediction_handle=True, quiet=True
    )
    failed |= failed_scenario
    charge_window = [{"start": my_predbat.minutes_now, "end": my_predbat.forecast_minutes + my_predbat.minutes_now, "average": 0}]
    for step in (10, 30):
        result = prediction.run_prediction([20], charge_window, [], [], PV_SCENARIO_NOMINAL, end_record=my_predbat.end_record, step=step)
        failed |= _check("step_{}".format(step), abs(result[5] - 12) < 0.01, "final SoC {} with {} minute steps, expected 12".format(result[5], step))
    my_predbat.site_import_limit = 0
    reset_inverter(my_predbat)
    return failed


def run_site_import_limit_unit_tests():
    """Battery clamp helper, slot merge and kernel use with a limit set."""
    failed = False

    # AC charge of 1 kWh with 0.25 kWh of house load and a 0.75 kWh limit: the battery keeps 0.5 kWh
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0, 0, 0, 0.25, 0.75, 1.0, 1.0, 1.0, False, 100.0)
    failed |= _check("clamp_ac", abs(battery_draw + 0.5) < 1e-6 and pv_dc == 0 and pv_ac == 0, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Inverter losses: 0.9 efficient, so 0.5 kWh of grid headroom stores 0.45 kWh
    battery_draw, _, _ = clamp_battery_to_site_import(-1.0, 0, 0, 0, 0.25, 0.75, 0.9, 1 / 0.9, 1.0, False, 100.0)
    failed |= _check("clamp_loss", abs(battery_draw + 0.45) < 1e-6, "got {}".format(battery_draw))

    # Hybrid: 0.5 kWh of DC PV plus 0.25 kWh of grid headroom
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0.5, 0, 0.5, 0, 0.25, 1.0, 1.0, 1.0, True, 100.0)
    failed |= _check("clamp_hybrid", abs(battery_draw + 0.75) < 1e-6 and abs(pv_dc - 0.5) < 1e-6 and pv_ac == 0, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Hybrid with the house over the limit: the battery gives up PV until the house is back under it
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-1.0, 0.5, 0, 0.5, 0.75, 0.5, 1.0, 1.0, 1.0, True, 100.0)
    failed |= _check("clamp_hybrid_house_over", abs(battery_draw + 0.25) < 1e-6 and abs(pv_ac - 0.25) < 1e-6, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Hybrid at the inverter limit: 10 of PV charging the battery on the DC side, 12 of house load, a 5 limit and a 6
    # inverter. Moving PV to the AC side can only bring 6 through the inverter, so the battery keeps the other 4 and the
    # import settles at 6 - over the limit, but the best the battery can do - rather than pv_ac going past the inverter
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-10.0, 10.0, 0, 10.0, 12.0, 5.0, 1.0, 1.0, 1.0, True, 6.0)
    failed |= _check("clamp_hybrid_inverter_limit", abs(battery_draw + 4) < 1e-6 and abs(pv_dc - 4) < 1e-6 and abs(pv_ac - 6) < 1e-6, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Same, with inverter losses: the inverter passes 6 at 0.9 efficiency, so pv_ac tops out at 5.4
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-10.0, 10.0, 0, 10.0, 12.0, 5.0, 0.9, 1 / 0.9, 0.9, True, 6.0)
    failed |= _check("clamp_hybrid_inverter_limit_loss", pv_ac <= 6.0 * 0.9 + 1e-6 and abs(pv_dc + pv_ac / 0.9 - 10) < 1e-6 and abs(battery_draw + pv_dc) < 1e-6, "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Hybrid where the inverter limit already clipped PV before the clamp: 5 of charge (its rate), 20 of PV, pv_ac clipped
    # to the 6 the inverter passes. Less charge would only clip more PV without lowering the import, so nothing changes
    battery_draw, pv_dc, pv_ac = clamp_battery_to_site_import(-5.0, 5.0, 6.0, 20.0, 12.0, 5.0, 1.0, 1.0, 1.0, True, 6.0)
    failed |= _check("clamp_hybrid_already_clipped", (battery_draw, pv_dc, pv_ac) == (-5.0, 5.0, 6.0), "got {}".format((battery_draw, pv_dc, pv_ac)))

    # Already under the limit: untouched
    battery_draw, _, _ = clamp_battery_to_site_import(-0.25, 0, 0, 0, 0.25, 0.75, 1.0, 1.0, 1.0, False, 100.0)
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

    # The C++ kernel models the limit, so a run with it set stays on the kernel (test_kernel_parity checks the two engines agree)
    pred = SimpleNamespace(debug_enable=False, kernel_handle=1, site_import_limit=0)
    failed |= _check("kernel", kernel_supported(pred, None, PREDICT_STEP), "kernel refused without a limit")
    pred.site_import_limit = 10.0 / 60.0
    failed |= _check("kernel", kernel_supported(pred, None, PREDICT_STEP), "kernel refused with a site import limit set")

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
            ("not a number", "lots", 0),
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

        # An unavailable or unknown entity means no limit, quietly: no error recorded on the status and no
        # config validation error, as the source of the limit can drop out for a while
        my_predbat.args["site_import_limit"] = "input_number.test_site_import_limit"
        for state in ["unavailable", "unknown"]:
            ha.dummy_items["input_number.test_site_import_limit"] = {"state": state, "unit_of_measurement": "W"}
            my_predbat.had_errors = False
            got_w = round(my_predbat.fetch_site_import_limit() * 60000, 3)
            failed |= _check("config_{}".format(state), got_w == 0, "expected no limit, got {} W".format(got_w))
            failed |= _check("config_{}_no_status_error".format(state), not my_predbat.had_errors, "expected no error recorded on the status")
            my_predbat.validate_config()
            failed |= _check("config_{}_validates".format(state), "site_import_limit" not in my_predbat.arg_errors, "expected no validation error, got {}".format(my_predbat.arg_errors.get("site_import_limit")))

        # An entity holding something that is not a number is still reported, and planned with no limit
        ha.dummy_items["input_number.test_site_import_limit"] = {"state": "abc", "unit_of_measurement": "W"}
        my_predbat.had_errors = False
        got_w = round(my_predbat.fetch_site_import_limit() * 60000, 3)
        failed |= _check("config_entity_not_a_number", got_w == 0, "expected no limit, got {} W".format(got_w))
        failed |= _check("config_entity_not_a_number_reported", my_predbat.had_errors, "expected an error recorded on the status")
        my_predbat.had_errors = False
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
    failed |= run_site_import_limit_step_tests(my_predbat)
    failed |= run_site_import_limit_plan_test()
    try:
        failed |= run_site_import_limit_car_tests(my_predbat)
        failed |= run_site_import_limit_recap_tests(my_predbat)
    finally:
        _restore(my_predbat)
    return failed
