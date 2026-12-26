# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for select.predbat_car_charging_plan_date, the day the car must be ready by (#3890)."""

import copy
from datetime import timedelta
from unittest.mock import patch

from const import CAR_PLAN_DATE_DEFAULT, CAR_PLAN_DATE_FORMAT, PREDICT_STEP

ENTITY = "select.predbat_car_charging_plan_date"
NOON = 12 * 60
DAY = 24 * 60
# A dear window tomorrow and a cheap one the day after, both 01:00 - 05:00
TOMORROW = {"start": DAY + 60, "end": DAY + 300, "average": 20.0}
DAY_AFTER = {"start": 2 * DAY + 60, "end": 2 * DAY + 300, "average": 5.0}


def _check(name, got, expected):
    """Print an error and return True when got is not expected."""
    if got != expected:
        print("ERROR: {}: expected {} got {}".format(name, expected, got))
        return True
    return False


def _day(my_predbat, days):
    """The date this many days from the test instance's today."""
    return (my_predbat.midnight_utc + timedelta(days=days)).date()


def _plan(my_predbat, plan_date, plan_time="07:00:00"):
    """Plan 20kWh at 10kW (two hours) at noon for the given ready date and time, as (start, end) pairs."""
    state = {
        "num_cars": 1,
        "minutes_now": NOON,
        "car_charging_soc": [0.0],
        "car_charging_limit": [20.0],
        "car_charging_battery_size": [100.0],
        "car_charging_rate": [10.0],
        "car_charging_loss": 1.0,
        "car_charging_plan_max_price": [0],
        "car_charging_plan_smart": [True],
        "car_charging_plan_time": [plan_time],
        "car_charging_plan_date": plan_date,
    }
    with patch.multiple(my_predbat, **state):
        return [(slot["start"], slot["end"]) for slot in my_predbat.plan_car_charging(0, [TOMORROW, DAY_AFTER])]


def _test_plan(my_predbat):
    """The car plan runs up to the ready time on the chosen day, and no further."""
    print("**** Running Test: car_plan_date_plan ****")
    tomorrow_slots = [(TOMORROW["start"], TOMORROW["start"] + 120)]
    cheap_slots = [(DAY_AFTER["start"], DAY_AFTER["start"] + 120)]
    split_slots = [(TOMORROW["start"], TOMORROW["start"] + 60), (DAY_AFTER["start"], DAY_AFTER["start"] + 60)]

    failed = _check("Default is ready at the next 07:00", _plan(my_predbat, None), tomorrow_slots)
    failed |= _check("tomorrow is the same deadline as Default once 07:00 has passed", _plan(my_predbat, _day(my_predbat, 1)), tomorrow_slots)
    failed |= _check("the day after reaches the cheaper window", _plan(my_predbat, _day(my_predbat, 2)), cheap_slots)
    failed |= _check("charging stops at 02:00 on the chosen day", _plan(my_predbat, _day(my_predbat, 2), plan_time="02:00:00"), split_slots)
    failed |= _check("Default is ready today when the time has not passed", _plan(my_predbat, None, plan_time="23:00:00"), [])
    failed |= _check("tomorrow at 23:00 is not today at 23:00", _plan(my_predbat, _day(my_predbat, 1), plan_time="23:00:00"), tomorrow_slots)
    return failed


def _test_plan_site_import_limit(my_predbat):
    """With a site import limit the car still waits for the cheap window on a later day (#5490)."""
    print("**** Running Test: car_plan_date_site_import_limit ****")
    no_load = {minute: 0.0 for minute in range(0, 2 * DAY, PREDICT_STEP)}
    with patch.multiple(my_predbat, site_import_limit=5.0 / 60, forecast_minutes=2 * DAY, step_data_history=lambda *args, **kwargs: no_load):
        # Half the car's rate fits under the limit, so it takes the whole four hour window
        return _check("capped plan on the chosen day", _plan(my_predbat, _day(my_predbat, 2)), [(DAY_AFTER["start"], DAY_AFTER["end"])])


def _test_options(my_predbat, item):
    """The days offered follow forecast_hours, and a choice lasts until its day arrives."""
    print("**** Running Test: car_plan_date_options ****")
    failed = False

    def label(days):
        """The option text for this many days from today."""
        return _day(my_predbat, days).strftime(CAR_PLAN_DATE_FORMAT)

    for forecast_days in (1, 2, 4):
        item["value"] = CAR_PLAN_DATE_DEFAULT
        with patch.object(my_predbat, "forecast_days", forecast_days):
            failed |= _check("Default chosen", my_predbat.car_plan_date_update(), None)
        expected = [CAR_PLAN_DATE_DEFAULT] + [label(days) for days in range(1, forecast_days + 1)]
        failed |= _check("options for {} forecast days".format(forecast_days), item["options"], expected)
        failed |= _check("published options for {} forecast days".format(forecast_days), my_predbat.get_state_wrapper(ENTITY, attribute="options"), expected)

    with patch.object(my_predbat, "forecast_days", 2):
        item["value"] = label(2)
        failed |= _check("chosen day", my_predbat.car_plan_date_update(), _day(my_predbat, 2))
        failed |= _check("chosen day kept", item["value"], label(2))
        with patch.object(my_predbat, "expose_config") as expose:
            my_predbat.car_plan_date_update()
            failed |= _check("nothing published when nothing changed", expose.call_count, 0)

        # A day past the end of a shortened forecast is still the user's deadline
        item["value"] = label(5)
        failed |= _check("day beyond the forecast", my_predbat.car_plan_date_update(), _day(my_predbat, 5))
        failed |= _check("day beyond the forecast stays selectable", label(5) in item["options"], True)

        for value in (label(0), label(-3), "not a date", "unavailable", None):
            item["value"] = value
            failed |= _check("{} is not a future day".format(value), my_predbat.car_plan_date_update(), None)
            failed |= _check("{} goes back to Default".format(value), item["value"], CAR_PLAN_DATE_DEFAULT)
            failed |= _check("{} is published as Default".format(value), my_predbat.get_state_wrapper(ENTITY), CAR_PLAN_DATE_DEFAULT)
            failed |= _check("{} is no longer offered".format(value), value in item["options"], False)

        # Chosen today for tomorrow, the choice ends at midnight, whatever the time then
        item["value"] = label(1)
        with patch.object(my_predbat, "now_utc", my_predbat.midnight_utc + timedelta(hours=23, minutes=55)):
            failed |= _check("tomorrow, just before midnight", my_predbat.car_plan_date_update(), _day(my_predbat, 1))
        with patch.object(my_predbat, "now_utc", my_predbat.midnight_utc + timedelta(days=1)):
            failed |= _check("tomorrow, once it arrives", my_predbat.car_plan_date_update(), None)
        failed |= _check("back to Default once the day arrives", item["value"], CAR_PLAN_DATE_DEFAULT)
    return failed


def _test_no_cars(my_predbat, item):
    """Without a car the selector is disabled and no date applies."""
    print("**** Running Test: car_plan_date_no_cars ****")
    with patch.dict(my_predbat.args, {"num_cars": 0}):
        item["value"] = _day(my_predbat, 2).strftime(CAR_PLAN_DATE_FORMAT)
        failed = _check("no date without a car", my_predbat.car_plan_date_update(), None)
    return failed | _check("selector disabled without a car", item["value"], None)


def run_car_charging_plan_date_tests(my_predbat):
    """Run the car ready date tests."""
    print("**** Running Car Charging Plan Date tests ****")
    item = my_predbat.config_index["car_charging_plan_date"]
    saved_item = copy.deepcopy(item)
    saved_state = copy.deepcopy(my_predbat.ha_interface.dummy_items)
    item["entity"] = ENTITY
    try:
        with patch.dict(my_predbat.args, {"num_cars": 1}):
            failed = _test_plan(my_predbat)
            failed |= _test_plan_site_import_limit(my_predbat)
            failed |= _test_options(my_predbat, item)
            failed |= _test_no_cars(my_predbat, item)
    finally:
        item.clear()
        item.update(saved_item)
        my_predbat.ha_interface.dummy_items = saved_state
    return failed
