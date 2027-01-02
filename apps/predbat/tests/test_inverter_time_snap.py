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
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from config import INVERTER_DEF
from control_monitor import ControlMonitor, GRACE_S, MODE_CHARGING, MODE_EXPORTING
from execute import Execute
from inverter import Inverter
from utils import snap_window_time, snap_window_times, time_snap_error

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
    """The shared create_predbat() fixture, with HA history off as the inverter tests have it."""
    from unit_test import create_predbat

    my_predbat = create_predbat()
    my_predbat.ha_interface.history_enable = False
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
    # ...and is written with scheduled export off, not enabled with an equal start and end
    failed |= expect("export collapse", "switch.scheduled_discharge_enable", "off")
    # A real window after it turns export back on
    inv.adjust_force_export(True, midnight + timedelta(minutes=21 * 60), midnight + timedelta(minutes=21 * 60 + 30))
    failed |= expect("export after collapse", "switch.scheduled_discharge_enable", "on")

    # A charge window the step collapses while inside the current window turns an enabled charge off
    # (planned from 5 minutes before now to 10 after, on a 15-minute grid with now on it, so it snaps to now - now)
    ha.dummy_items["switch.scheduled_charge_enable"] = "on"
    collapse_start = midnight + timedelta(minutes=my_predbat.minutes_now - 5)
    inv.adjust_charge_window(collapse_start, collapse_start + timedelta(minutes=15), my_predbat.minutes_now)
    failed |= expect("charge collapse in window", "switch.scheduled_charge_enable", "off")

    # A charge window the opposite-signed clock skews collapse is turned off too, not left enabled with start == end:
    # planned now-5 to now+5, it is now to now on the inverter's clock
    ha.dummy_items["switch.scheduled_charge_enable"] = "on"
    my_predbat.inverter_clock_skew_start = 5
    my_predbat.inverter_clock_skew_end = -5
    try:
        skew_start = midnight + timedelta(minutes=my_predbat.minutes_now - 5)
        inv.adjust_charge_window(skew_start, skew_start + timedelta(minutes=10), my_predbat.minutes_now)
        failed |= expect("charge collapsed by skew", "switch.scheduled_charge_enable", "off")
    finally:
        my_predbat.inverter_clock_skew_start = 0
        my_predbat.inverter_clock_skew_end = 0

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


def test_snap_window_times():
    """A whole window snaps inward; one holding no whole grid step collapses to an equal start and end, never inverts."""
    failed = False
    print("Test: snap_window_times")
    day = datetime(2026, 12, 14)
    cases = [
        # (start, end, step, expected start, expected end)
        (day.replace(hour=20, minute=55), day.replace(hour=21, minute=31), 15, day.replace(hour=21), day.replace(hour=21, minute=30)),
        (day.replace(hour=2, minute=5), day.replace(hour=2, minute=50), 30, day.replace(hour=2, minute=30), day.replace(hour=2, minute=30)),
        (day.replace(hour=21, minute=5), day.replace(hour=21, minute=10), 15, day.replace(hour=21, minute=15), day.replace(hour=21, minute=15)),
        (day.replace(hour=20, minute=55), day.replace(hour=21, minute=31), 1, day.replace(hour=20, minute=55), day.replace(hour=21, minute=31)),
        (None, day.replace(hour=21, minute=31), 15, None, day.replace(hour=21, minute=30)),
    ]
    for start, end, step, expected_start, expected_end in cases:
        got = snap_window_times(start, end, step)
        if got != (expected_start, expected_end):
            print("ERROR: snap_window_times({}, {}, {}) should be {}, got {}".format(start, end, step, (expected_start, expected_end), got))
            failed = True
    return failed


def test_snap_collapse_warns_once(my_predbat):
    """A window the step collapses is warned about once, not on every cycle that rewrites it, and again for a different window."""
    failed = False
    print("Test: inverter_time_snap collapse warning")
    midnight = my_predbat.midnight_utc
    my_predbat.inverter_clock_skew_discharge_start = 0
    my_predbat.inverter_clock_skew_discharge_end = 0
    inv = make_snap_inverter(my_predbat, {"discharge_time_snap": 15})
    lines = []
    inv.log = lambda message, *args, **kwargs: lines.append(message)

    def collapse_warns():
        """The collapse warnings logged so far."""
        return [line for line in lines if line.startswith("Warn:") and "will not run" in line]

    for _ in range(3):
        inv.adjust_force_export(True, midnight + timedelta(minutes=21 * 60), midnight + timedelta(minutes=21 * 60 + 10))
    if len(collapse_warns()) != 1:
        print("ERROR: inverter_time_snap: a collapsed window rewritten 3 times should warn once, got {}".format(collapse_warns()))
        failed = True
    inv.adjust_force_export(True, midnight + timedelta(minutes=22 * 60 + 5), midnight + timedelta(minutes=22 * 60 + 10))
    if len(collapse_warns()) != 2:
        print("ERROR: inverter_time_snap: a second collapsed window should warn again, got {}".format(collapse_warns()))
        failed = True
    # A window the step only trims is not a collapse
    inv.adjust_force_export(True, midnight + timedelta(minutes=20 * 60 + 55), midnight + timedelta(minutes=21 * 60 + 31))
    if len(collapse_warns()) != 2:
        print("ERROR: inverter_time_snap: a trimmed window should not warn, got {}".format(collapse_warns()))
        failed = True

    # A collapsed charge and a collapsed export rewritten in turn, as one execute_plan() pass does when it programs
    # a charge and pre-arms an export, each warn once rather than evicting each other's state every cycle
    my_predbat.inverter_clock_skew_start = 0
    my_predbat.inverter_clock_skew_end = 0
    inv = make_snap_inverter(my_predbat, {"charge_time_snap": 15, "discharge_time_snap": 15})
    lines.clear()
    inv.log = lambda message, *args, **kwargs: lines.append(message)
    for _ in range(3):
        inv.adjust_charge_window(midnight + timedelta(minutes=21 * 60 + 20), midnight + timedelta(minutes=21 * 60 + 35), my_predbat.minutes_now)
        inv.adjust_force_export(True, midnight + timedelta(minutes=21 * 60), midnight + timedelta(minutes=21 * 60 + 10))
    kinds = sorted("charge window" in line for line in collapse_warns())
    if kinds != [False, True]:
        print("ERROR: inverter_time_snap: interleaved collapsed charge and export windows should warn once each, got {}".format(collapse_warns()))
        failed = True
    return failed


def test_snap_export_collapse_check(my_predbat):
    """
    export_window_collapses() agrees with the collapse adjust_force_export() applies, clock skew included, so execute_plan()
    can skip the immediate export for a window written as no export (GH#4947).
    """
    failed = False
    print("Test: inverter_time_snap export collapse check")
    midnight = my_predbat.midnight_utc
    saved_skews = (my_predbat.inverter_clock_skew_discharge_start, my_predbat.inverter_clock_skew_discharge_end)
    cases = [
        # (step, skew start, skew end, start minute, end minute, collapses)
        (15, 0, 0, 21 * 60, 21 * 60 + 10, True),
        (15, 0, 0, 20 * 60 + 50, 21 * 60 + 1, True),
        (15, 0, 0, 20 * 60 + 55, 21 * 60 + 31, False),
        (15, 0, 0, 20 * 60 + 58, 21 * 60 + 13, True),
        # The skew moves the window onto the grid the inverter's clock uses: 21:00-21:15 there
        (15, 2, 2, 20 * 60 + 58, 21 * 60 + 13, False),
        # An empty planned window is not a collapse the step caused
        (15, 0, 0, 21 * 60, 21 * 60, False),
        (1, 0, 0, 21 * 60, 21 * 60 + 10, False),
        # Opposite-signed skews that empty a real window are a collapse: 20:50-21:00 is 20:55-20:55 on the inverter's clock
        (15, 5, -5, 20 * 60 + 50, 21 * 60, True),
        # ...as are skews that turn it inside out (21:00-20:50 there), which the step writes start == end
        (15, 10, -10, 20 * 60 + 50, 21 * 60, True),
        # With no step the window is written as before, whatever the skews
        (1, 5, -5, 20 * 60 + 50, 21 * 60, False),
    ]
    try:
        for step, skew_start, skew_end, start_minute, end_minute, expected in cases:
            my_predbat.inverter_clock_skew_discharge_start = skew_start
            my_predbat.inverter_clock_skew_discharge_end = skew_end
            inv = make_snap_inverter(my_predbat, {"discharge_time_snap": step} if step > 1 else {})
            lines = []
            inv.log = lambda message, *args, **kwargs: lines.append(message)
            start = midnight + timedelta(minutes=start_minute)
            end = midnight + timedelta(minutes=end_minute)
            got = inv.export_window_collapses(start, end)
            if got != expected:
                print("ERROR: inverter_time_snap: export_window_collapses({}, {}) step {} skew {}/{} should be {}, got {}".format(start, end, step, skew_start, skew_end, expected, got))
                failed = True
            inv.adjust_force_export(True, start, end)
            turned_off = any("export window collapsed" in line for line in lines)
            if turned_off != expected:
                print("ERROR: inverter_time_snap: adjust_force_export({}, {}) step {} skew {}/{} turned export off {}, export_window_collapses() said {}".format(start, end, step, skew_start, skew_end, turned_off, got))
                failed = True
        if inv.export_window_collapses(None, None):
            print("ERROR: inverter_time_snap: export_window_collapses() with no times should be False")
            failed = True
    finally:
        my_predbat.inverter_clock_skew_discharge_start, my_predbat.inverter_clock_skew_discharge_end = saved_skews
    return failed


def test_snap_control_monitor():
    """
    The control-failure monitor judges the window as written, not as planned: with a 15-minute step a charge planned
    from 20:50 is written 21:00, so the idle battery before 21:00 (and after the snapped end) is not a failure.
    """
    failed = False
    print("Test: inverter_time_snap control monitor")
    midnight = datetime(2026, 12, 14, tzinfo=timezone.utc)
    planned_start = 20 * 60 + 50
    planned_end = 22 * 60 + 10

    def record(step, mode=MODE_CHARGING, start=planned_start, end=planned_end, now_minutes=planned_start, skew_start=0, skew_end=0, write_end=None, target=100):
        """Record one expectation for a stub inverter with the given step, clock skews, written end and target and return the monitor and the stub."""
        inverter = SimpleNamespace(id=0, in_calibration=False, inv_reading_interval_s=None, inv_charge_time_snap=step, inv_discharge_time_snap=step)
        execute = SimpleNamespace(
            control_monitor=ControlMonitor(),
            set_read_only=False,
            inverters=[inverter],
            midnight_utc=midnight,
            inverter_clock_skew_start=skew_start,
            inverter_clock_skew_end=skew_end,
            inverter_clock_skew_discharge_start=skew_start,
            inverter_clock_skew_discharge_end=skew_end,
        )
        now = (midnight + timedelta(minutes=now_minutes)).timestamp()
        slot = (mode, start, end, target) if write_end is None else (mode, start, end, target, write_end)
        Execute.record_control_expectations(execute, {0: mode}, {0: slot}, now=now)
        return execute.control_monitor, now

    def stamp(minutes):
        """Epoch seconds of a minute of the test day."""
        return (midnight + timedelta(minutes=minutes)).timestamp()

    monitor, now = record(15)
    track = monitor.tracking[0]
    if (track["slot_start"], track["deadline"]) != (stamp(21 * 60), stamp(22 * 60)):
        print("ERROR: inverter_time_snap monitor: slot should be the written 21:00 - 22:00, got {} - {}".format(track["slot_start"], track["deadline"]))
        failed = True
    # Idle every minute from the planned start until the written start plus the usual grace: nothing is judged
    for minute in range(planned_start, 21 * 60 + 5):
        if monitor.observe(0, 0, 50, 3000, None, stamp(minute)) is not None:
            print("ERROR: inverter_time_snap monitor: idle at {} before the written start's grace was confirmed as a failure".format(minute))
            failed = True
    if monitor.total:
        print("ERROR: inverter_time_snap monitor: no failure expected before 21:05, total {}".format(monitor.total))
        failed = True
    # Once the written window is under way an idle battery is still a failure
    for minute in range(21 * 60 + 5, 21 * 60 + 10):
        monitor.observe(0, 0, 50, 3000, None, stamp(minute))
    if monitor.total != 1:
        print("ERROR: inverter_time_snap monitor: an idle battery inside the written window should fail once, total {}".format(monitor.total))
        failed = True

    # No step: the planned window and the usual grace, as before
    monitor, now = record(1)
    track = monitor.tracking[0]
    if (track["slot_start"], track["deadline"], track["grace_s"]) != (stamp(planned_start), stamp(planned_end), GRACE_S):
        print("ERROR: inverter_time_snap monitor: with no step the planned slot and GRACE_S should be kept, got {}".format(track))
        failed = True

    # Clock skews: the write path snaps after adding them, so a charge planned 20:45 - 22:00 with start skew +2 and end
    # skew -2 is written 21:00 - 21:45 on the inverter's clock, which is 20:58 - 21:47 in Predbat's time. Judging the
    # plan without the skews would expect charge from 20:45 (on the grid, so no grace extension) and until 22:00
    for mode in (MODE_CHARGING, MODE_EXPORTING):
        monitor, now = record(15, mode=mode, start=20 * 60 + 45, end=22 * 60, now_minutes=20 * 60 + 45, skew_start=2, skew_end=-2)
        track = monitor.tracking[0]
        if (track["slot_start"], track["deadline"]) != (stamp(20 * 60 + 58), stamp(21 * 60 + 47)):
            print("ERROR: inverter_time_snap monitor: {} with skews should be judged 20:58 - 21:47, got {} - {}".format(mode, track["slot_start"], track["deadline"]))
            failed = True
        for minute in range(20 * 60 + 45, 21 * 60 + 3):
            monitor.observe(0, 0, 50, 3000, 3000, stamp(minute))
        if monitor.total:
            print("ERROR: inverter_time_snap monitor: {} idle before the skewed written start's grace should not fail, total {}".format(mode, monitor.total))
            failed = True

    # With skews but no step the monitor judges the planned window, as it always has
    monitor, now = record(1, skew_start=2, skew_end=-2)
    track = monitor.tracking[0]
    if (track["slot_start"], track["deadline"], track["grace_s"]) != (stamp(planned_start), stamp(planned_end), GRACE_S):
        print("ERROR: inverter_time_snap monitor: skews with no step should keep the planned slot and GRACE_S, got {}".format(track))
        failed = True

    # A collapsed window stays empty whatever the skews, so it is never judged
    monitor, now = record(15, mode=MODE_EXPORTING, start=21 * 60, end=21 * 60 + 10, now_minutes=21 * 60, skew_start=2, skew_end=-2)
    track = monitor.tracking.get(0)
    if track and track["deadline"] != track["slot_start"]:
        print("ERROR: inverter_time_snap monitor: a collapsed window with skews should stay empty, got {}".format(track))
        failed = True

    # An export's write path is handed the plan end plus a 1-minute margin, and it is that end the step snaps: a plan end of
    # 21:14 is written 21:15 at step 15, so the monitor judges to the plan's 21:14, not to 21:00 (a whole step early)
    monitor, now = record(15, mode=MODE_EXPORTING, start=20 * 60 + 30, end=21 * 60 + 14, now_minutes=20 * 60 + 30, write_end=21 * 60 + 15, target=20)
    track = monitor.tracking[0]
    if (track["slot_start"], track["deadline"]) != (stamp(20 * 60 + 30), stamp(21 * 60 + 14)):
        print("ERROR: inverter_time_snap monitor: an export written to 21:15 should be judged to the plan end 21:14, got {} - {}".format(track["slot_start"], track["deadline"]))
        failed = True
    # The battery stops exporting at 21:02, above its 20% target and inside the written window: that is a failure
    for minute in range(21 * 60 + 2, 21 * 60 + 14):
        monitor.observe(0, 0, 50, None, 3000, stamp(minute))
    if monitor.total != 1:
        print("ERROR: inverter_time_snap monitor: an idle battery after 21:00 inside the written export should fail once, total {}".format(monitor.total))
        failed = True
    # With no margin (the window cannot span midnight, or it runs into a charge) a 21:14 end is written 21:00, and judged so
    monitor, now = record(15, mode=MODE_EXPORTING, start=20 * 60 + 30, end=21 * 60 + 14, now_minutes=20 * 60 + 30, write_end=21 * 60 + 14)
    if monitor.tracking[0]["deadline"] != stamp(21 * 60):
        print("ERROR: inverter_time_snap monitor: an export written to 21:14 should be judged to 21:00, got {}".format(monitor.tracking[0]["deadline"]))
        failed = True
    # With no step the margin does not stretch the judged window past the plan end
    monitor, now = record(1, mode=MODE_EXPORTING, start=20 * 60 + 30, end=21 * 60 + 14, now_minutes=20 * 60 + 30, write_end=21 * 60 + 15)
    if (monitor.tracking[0]["slot_start"], monitor.tracking[0]["deadline"]) != (stamp(20 * 60 + 30), stamp(21 * 60 + 14)):
        print("ERROR: inverter_time_snap monitor: with no step the export should be judged on the plan 20:30 - 21:14, got {}".format(monitor.tracking[0]))
        failed = True

    # A collapsed export window is never judged
    monitor, now = record(15, mode=MODE_EXPORTING, start=21 * 60, end=21 * 60 + 10, now_minutes=21 * 60, write_end=21 * 60 + 11)
    for minute in range(21 * 60, 21 * 60 + 10):
        monitor.observe(0, 0, 50, None, 3000, stamp(minute))
    if monitor.total:
        print("ERROR: inverter_time_snap monitor: a collapsed export window should not be judged, total {}".format(monitor.total))
        failed = True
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
        if not hasattr(my_predbat, "validate_inverter_time_snap"):
            print("ERROR: inverter_time_snap validation {}: PredBat has no validate_inverter_time_snap()".format(case))
            failed = True
            continue
        errors = my_predbat.validate_inverter_time_snap()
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

    # The message quotes the value, so it has to be written before validate_config() redacts the messages the web pages show
    my_predbat.args["octopus_api_key"] = "sk-snap-test-1234"
    my_predbat.args["inverter"] = {"charge_time_snap": "sk-snap-test-1234"}
    my_predbat.validate_config()
    message = my_predbat.arg_errors.get("inverter", "")
    if "charge_time_snap" not in message or "sk-snap-test" in message:
        print("ERROR: inverter_time_snap validation: a credential in an invalid step should be redacted, got '{}'".format(message))
        failed = True
    return failed


def run_inverter_time_snap_tests(my_predbat_dummy):
    """Run the charge_time_snap / discharge_time_snap tests (GH#4947)."""
    print("**** Running inverter time snap tests ****")
    failed = False
    failed |= test_snap_window_time()
    failed |= test_time_snap_error()
    failed |= test_snap_window_times()
    failed |= test_snap_control_monitor()
    saved_def = copy.deepcopy(INVERTER_DEF.get(SNAP_TYPE))
    try:
        my_predbat = make_predbat()
        failed |= test_snap_writes(my_predbat)
        failed |= test_snap_collapse_warns_once(my_predbat)
        failed |= test_snap_export_collapse_check(my_predbat)
        failed |= test_snap_validation(my_predbat)
    finally:
        # The custom type is written into the module-level INVERTER_DEF, so take it out again
        if saved_def is None:
            INVERTER_DEF.pop(SNAP_TYPE, None)
        else:
            INVERTER_DEF[SNAP_TYPE] = saved_def
    return failed
