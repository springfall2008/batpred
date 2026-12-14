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
Tests for charge_time_snap / discharge_time_snap (GH#4947).

A Solar Assistant time select only offers :00/:15/:30/:45, so a 20:55 export start Predbat plans at
5-minute precision was rejected by Home Assistant and retried on every cycle. The inverter definition
can now give the minute step window times are written on; it defaults to 1, no snapping.
"""

import copy
from datetime import datetime, timedelta

from config import INVERTER_DEF
from inverter import Inverter
from predbat import PredBat
from tests.test_infra import TestHAInterface
from utils import snap_window_time, time_snap_error

SNAP_TYPE = "TEST_TIME_SNAP"


def test_snap_window_time():
    """Start times round up and end times round down onto the step; a step of 1 leaves the time alone."""
    failed = False
    print("Test: snap_window_time")
    day = datetime(2026, 12, 14)
    cases = [
        # (time, step, direction, expected)
        (day.replace(hour=20, minute=55), 15, "start", day.replace(hour=21, minute=0)),
        (day.replace(hour=21, minute=31), 15, "end", day.replace(hour=21, minute=30)),
        (day.replace(hour=21, minute=0), 15, "start", day.replace(hour=21, minute=0)),
        (day.replace(hour=21, minute=0), 15, "end", day.replace(hour=21, minute=0)),
        (day.replace(hour=21, minute=0, second=30), 15, "start", day.replace(hour=21, minute=15)),
        (day.replace(hour=21, minute=14, second=30), 15, "end", day.replace(hour=21, minute=0)),
        (day.replace(hour=23, minute=55), 15, "start", day + timedelta(days=1)),
        (day.replace(hour=23, minute=59), 15, "end", day.replace(hour=23, minute=45)),
        (day.replace(hour=2, minute=7), 10, "start", day.replace(hour=2, minute=10)),
        (day.replace(hour=2, minute=7), 30, "end", day.replace(hour=2, minute=0)),
        (day.replace(hour=20, minute=55, second=12), 1, "start", day.replace(hour=20, minute=55, second=12)),
        (day.replace(hour=20, minute=55, second=12), 1, "end", day.replace(hour=20, minute=55, second=12)),
        (None, 15, "start", None),
    ]
    for when, step, direction, expected in cases:
        got = snap_window_time(when, step, direction)
        if got != expected:
            print("ERROR: snap_window_time({}, {}, {}) should be {}, got {}".format(when, step, direction, expected, got))
            failed = True
    return failed


def test_time_snap_error():
    """Only whole minutes dividing an hour evenly are valid steps."""
    failed = False
    print("Test: time_snap_error")
    for value in [1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60]:
        if time_snap_error(value) is not None:
            print("ERROR: time_snap_error({}) should be valid, got {}".format(value, time_snap_error(value)))
            failed = True
    for value in [0, -15, 7, 45, 90, 120, 15.5, "15", None, True]:
        if time_snap_error(value) is None:
            print("ERROR: time_snap_error({!r}) should be invalid".format(value))
            failed = True
    return failed


def make_predbat():
    """A PredBat on the mock HA interface, set up the way run_inverter_tests() does."""
    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.ha_interface.history_enable = False
    my_predbat.auto_config()
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.minutes_now = 12 * 60
    return my_predbat


def make_snap_inverter(my_predbat, snap):
    """
    Build an inverter of a Solar Assistant-like custom type whose time selects use HH:MM, with the given
    inverter definition snap keys (an empty dict for the default).
    """
    time_now = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
    dummy_items = {
        "number.charge_rate": 1100,
        "number.discharge_rate": 1500,
        "number.charge_limit": 100,
        "sensor.battery_capacity": 10.0,
        "sensor.soc_max": 10.0,
        "sensor.soc_kw": 5.0,
        "sensor.inverter_time": time_now,
        "sensor.battery_power": 0.0,
        "sensor.pv_power": 0.0,
        "sensor.load_power": 0.0,
        "number.reserve": 4.0,
        "switch.scheduled_charge_enable": "off",
        "switch.scheduled_discharge_enable": "off",
        "select.charge_start_time": "00:00",
        "select.charge_end_time": "00:00",
        "select.discharge_start_time": "00:00",
        "select.discharge_end_time": "00:00",
        "number.discharge_target_soc": 4,
    }
    my_predbat.ha_interface.dummy_items = dummy_items
    for entity_id in dummy_items:
        my_predbat.args[entity_id.split(".")[1]] = entity_id
    my_predbat.args["givtcp_rest"] = None
    my_predbat.args["inverter_type"] = [SNAP_TYPE]
    definition = copy.deepcopy(INVERTER_DEF["SA"])
    definition["name"] = SNAP_TYPE
    definition["write_and_poll_sleep"] = 0
    definition.update(snap)
    my_predbat.args["inverter"] = definition
    INVERTER_DEF.pop(SNAP_TYPE, None)
    inv = Inverter(my_predbat, 0, quiet=True)
    # Skip the GivTCP settle sleep after an export window write, which is not what is under test
    inv.sleep = lambda seconds: None
    return inv


def test_snap_writes(my_predbat):
    """With a 15-minute step the export and charge windows are written inward onto the grid; with no step they are written as planned."""
    failed = False
    print("Test: inverter_time_snap writes")
    ha = my_predbat.ha_interface
    midnight = my_predbat.midnight_utc
    my_predbat.inverter_clock_skew_discharge_start = 0
    my_predbat.inverter_clock_skew_discharge_end = 0
    my_predbat.inverter_clock_skew_start = 0
    my_predbat.inverter_clock_skew_end = 0

    def expect(case, entity_id, value):
        """Report a mismatch in an entity the inverter wrote."""
        got = ha.get_state(entity_id)
        if got != value:
            print("ERROR: inverter_time_snap {}: {} should be {}, got {}".format(case, entity_id, value, got))
            return True
        return False

    # The reporter's case: an export from the 20:55 SoC floor crossing, ending a minute past the slot
    inv = make_snap_inverter(my_predbat, {"charge_time_snap": 15, "discharge_time_snap": 15})
    steps = (getattr(inv, "inv_charge_time_snap", None), getattr(inv, "inv_discharge_time_snap", None))
    if steps != (15, 15):
        print("ERROR: inverter_time_snap: steps should read 15/15, got {}/{}".format(*steps))
        failed = True
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 55), midnight + timedelta(minutes=21 * 60 + 31))
    failed |= expect("export 15", "select.discharge_start_time", "21:00")
    failed |= expect("export 15", "select.discharge_end_time", "21:30")

    # A charge window off the grid at both ends
    inv.adjust_charge_window(midnight + timedelta(minutes=2 * 60 + 5), midnight + timedelta(minutes=2 * 60 + 50), my_predbat.minutes_now)
    failed |= expect("charge 15", "select.charge_start_time", "02:15")
    failed |= expect("charge 15", "select.charge_end_time", "02:45")

    # A window shorter than one step collapses to an empty one, never an inverted one that wraps the clock
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 50), midnight + timedelta(minutes=20 * 60 + 56))
    failed |= expect("export collapse", "select.discharge_start_time", "21:00")
    failed |= expect("export collapse", "select.discharge_end_time", "21:00")

    # The steps are independent: charge snapping alone leaves export times as planned
    inv = make_snap_inverter(my_predbat, {"charge_time_snap": 30})
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 55), midnight + timedelta(minutes=21 * 60 + 31))
    failed |= expect("charge-only export", "select.discharge_start_time", "20:55")
    failed |= expect("charge-only export", "select.discharge_end_time", "21:31")
    inv.adjust_charge_window(midnight + timedelta(minutes=2 * 60 + 5), midnight + timedelta(minutes=2 * 60 + 50), my_predbat.minutes_now)
    failed |= expect("charge-only charge", "select.charge_start_time", "02:30")
    failed |= expect("charge-only charge", "select.charge_end_time", "02:30")

    # Default: no snap keys, so existing installs write the planned times unchanged
    inv = make_snap_inverter(my_predbat, {})
    steps = (getattr(inv, "inv_charge_time_snap", None), getattr(inv, "inv_discharge_time_snap", None))
    if steps != (1, 1):
        print("ERROR: inverter_time_snap: default steps should be 1/1, got {}/{}".format(*steps))
        failed = True
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 55), midnight + timedelta(minutes=21 * 60 + 31))
    failed |= expect("default export", "select.discharge_start_time", "20:55")
    failed |= expect("default export", "select.discharge_end_time", "21:31")
    inv.adjust_charge_window(midnight + timedelta(minutes=2 * 60 + 5), midnight + timedelta(minutes=2 * 60 + 50), my_predbat.minutes_now)
    failed |= expect("default charge", "select.charge_start_time", "02:05")
    failed |= expect("default charge", "select.charge_end_time", "02:50")

    # An invalid step is ignored (times written as planned) rather than stopping the inverter
    inv = make_snap_inverter(my_predbat, {"discharge_time_snap": 7})
    if getattr(inv, "inv_discharge_time_snap", None) != 1:
        print("ERROR: inverter_time_snap: invalid step 7 should fall back to 1, got {}".format(getattr(inv, "inv_discharge_time_snap", None)))
        failed = True
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 55), midnight + timedelta(minutes=21 * 60 + 31))
    failed |= expect("invalid export", "select.discharge_start_time", "20:55")
    return failed


def test_snap_validation(my_predbat):
    """An invalid step in apps.yaml's inverter definition is a validation error; a valid one is not."""
    failed = False
    print("Test: inverter_time_snap validation")
    cases = [
        ("valid dict", {"charge_time_snap": 15, "discharge_time_snap": 15}, False),
        ("no snap keys", {"name": "MINE"}, False),
        ("invalid dict", {"charge_time_snap": 7}, True),
        ("invalid string", {"discharge_time_snap": "15"}, True),
        ("valid list", [{"charge_time_snap": 15}, {"discharge_time_snap": 30}], False),
        ("invalid list entry", [{"charge_time_snap": 15}, {"discharge_time_snap": 0}], True),
    ]
    for case, definition, expect_error in cases:
        my_predbat.args["inverter"] = definition
        my_predbat.arg_errors = {}
        if not hasattr(my_predbat, "validate_inverter_definition"):
            print("ERROR: inverter_time_snap validation {}: PredBat has no validate_inverter_definition()".format(case))
            failed = True
            continue
        errors = my_predbat.validate_inverter_definition()
        has_error = "inverter" in my_predbat.arg_errors
        if bool(errors) != expect_error or has_error != expect_error:
            print("ERROR: inverter_time_snap validation {}: expected error {}, got {} errors, arg_errors {}".format(case, expect_error, errors, my_predbat.arg_errors))
            failed = True

    # And it is counted by the full validation run
    my_predbat.args["inverter"] = {"charge_time_snap": 45}
    my_predbat.validate_config()
    if "inverter" not in my_predbat.arg_errors:
        print("ERROR: inverter_time_snap validation: validate_config() should report the invalid step, arg_errors {}".format(my_predbat.arg_errors))
        failed = True
    return failed


def run_inverter_time_snap_tests(my_predbat_dummy):
    """Run the charge_time_snap / discharge_time_snap tests (GH#4947)."""
    print("**** Running inverter time snap tests ****")
    failed = False
    failed |= test_snap_window_time()
    failed |= test_time_snap_error()
    saved_def = copy.deepcopy(INVERTER_DEF.get(SNAP_TYPE))
    try:
        my_predbat = make_predbat()
        failed |= test_snap_writes(my_predbat)
        failed |= test_snap_validation(my_predbat)
    finally:
        # The custom type is written into the module-level INVERTER_DEF, so take it out again
        if saved_def is None:
            INVERTER_DEF.pop(SNAP_TYPE, None)
        else:
            INVERTER_DEF[SNAP_TYPE] = saved_def
    return failed
