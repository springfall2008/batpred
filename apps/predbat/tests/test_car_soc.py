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
Which car each car_charging_soc entry is for, with more cars than entries.

The Ohme sets an entry for car 0 only, so a second charger must not make apps.yaml invalid, log a warning every cycle, or give car 1 car 0's level.
"""

SOC_SENSOR = "sensor.car_soc_test_car_0"
SOC_SENSOR_1 = "sensor.car_soc_test_car_1"
IOG_SENSOR = "binary_sensor.car_soc_test_iog_slot"
NOT_SET = object()


def _two_cars(my_predbat, value):
    """Two cars with 100 kWh batteries, so their SoC in kWh reads as the percent, and car_charging_soc set to value; no manual tracking."""
    my_predbat.num_cars = 2
    my_predbat.args["num_cars"] = 2
    my_predbat.car_charging_battery_size = [100.0, 100.0]
    my_predbat.car_charging_limit = [100.0, 100.0]
    my_predbat.car_charging_rate = [7.4, 7.4]
    my_predbat.car_charging_manual_soc = [False, False]
    my_predbat.car_charging_manual_soc_energy = [False, False]
    my_predbat.args.pop("octopus_intelligent_slot", None)
    my_predbat.args.pop("car_charging_soc", None)
    if value is not NOT_SET:
        my_predbat.args["car_charging_soc"] = value
    my_predbat.manual_api = []
    my_predbat.ha_interface.dummy_items[SOC_SENSOR] = 55.0
    my_predbat.ha_interface.dummy_items[SOC_SENSOR_1] = 30.0


def _read(my_predbat):
    """Run the per-cycle car fetch, returning the SoCs and the log lines about car_charging_soc."""
    lines = []
    original = my_predbat.log

    def log(message, *args, **kwargs):
        """Record the line, then pass it on."""
        lines.append(str(message))
        return original(message, *args, **kwargs)

    my_predbat.log = log
    try:
        my_predbat.fetch_sensor_data_cars(save=False)
    finally:
        my_predbat.log = original
    return my_predbat.car_charging_soc, [line for line in lines if "car_charging_soc" in line]


def test_car_soc_entries(my_predbat):
    """Each car reads its own car_charging_soc entry, a single value is car 0's, and a car with no entry is quietly 0."""
    for value, expected in (
        (NOT_SET, [0.0, 0.0]),
        ([SOC_SENSOR], [55.0, 0.0]),
        (SOC_SENSOR, [55.0, 0.0]),
        ([SOC_SENSOR, None], [55.0, 0.0]),
        ([SOC_SENSOR, SOC_SENSOR_1], [55.0, 30.0]),
    ):
        _two_cars(my_predbat, value)
        socs, lines = _read(my_predbat)
        assert socs == expected, "{}: {}".format(value, socs)
        assert lines == [], "{}: {}".format(value, lines)
    return 0


def test_car_soc_octopus_battery_size(my_predbat):
    """The second read, once Octopus gives car 1's battery size, takes the same entry as the first."""
    for value, expected in ((SOC_SENSOR, [55.0, 0.0]), ([SOC_SENSOR], [55.0, 0.0]), ([SOC_SENSOR, SOC_SENSOR_1], [55.0, 15.0])):
        _two_cars(my_predbat, value)
        my_predbat.args["octopus_intelligent_slot"] = [None, IOG_SENSOR]
        my_predbat.ha_interface.dummy_items[IOG_SENSOR] = {"state": "off", "vehicle_battery_size_in_kwh": 50.0, "planned_dispatches": [], "completed_dispatches": []}
        socs, lines = _read(my_predbat)
        assert my_predbat.car_charging_battery_size == [100.0, 50.0], my_predbat.car_charging_battery_size
        assert socs == expected, "{}: {}".format(value, socs)
        assert not [line for line in lines if line.startswith("Warn")], "{}: {}".format(value, lines)
    return 0


def test_car_soc_override(my_predbat):
    """An API override is honoured for the car it names, and one naming none is car 0's, whether or not that car has an entry."""
    for value in (NOT_SET, SOC_SENSOR, [SOC_SENSOR], [SOC_SENSOR, SOC_SENSOR_1]):
        _two_cars(my_predbat, value)
        my_predbat.manual_api = ["car_charging_soc(1)=42"]
        socs, _ = _read(my_predbat)
        assert socs == [0.0 if value is NOT_SET else 55.0, 42.0], "{}: {}".format(value, socs)
    _two_cars(my_predbat, NOT_SET)
    my_predbat.manual_api = ["car_charging_soc=42"]
    assert _read(my_predbat)[0] == [42.0, 0.0]
    return 0


def test_car_soc_validation(my_predbat):
    """With two cars, one car_charging_soc entry is valid, and an entity that does not exist is still an error."""
    for value, valid in (([SOC_SENSOR], True), (SOC_SENSOR, True), ([SOC_SENSOR, SOC_SENSOR_1], True), (["sensor.car_soc_test_missing"], False)):
        _two_cars(my_predbat, value)
        my_predbat.validate_config()
        assert ("car_charging_soc" not in my_predbat.arg_errors) == valid, "{}: {}".format(value, my_predbat.arg_errors.get("car_charging_soc"))
    return 0


def run_car_soc_tests(my_predbat):
    """Run every car_charging_soc entry test, returning whether any failed."""
    failed = False
    for test in (test_car_soc_entries, test_car_soc_octopus_battery_size, test_car_soc_override, test_car_soc_validation):
        print("*** Running test: {}".format(test.__name__))
        try:
            test(my_predbat)
        except AssertionError as error:
            print("ERROR: {}: {}".format(test.__name__, error))
            failed = True
    return failed
