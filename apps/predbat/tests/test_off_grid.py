# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for holding the inverters in demand while grid_status reports the grid is down (#6828)."""

import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from config import APPS_SCHEMA
from const import EXPORT_LIMIT_IDLE, EXPORT_MODE_FREEZE, EXPORT_MODE_TARGET
from tests.test_execute import ActiveTestInverter, run_execute_test
from tests.test_infra import MockStorageComponents, make_test_storage, reset_inverter
from utils import pack_export_limit

GRID_ENTITY = "sensor.test_off_grid_status"
NOON = 12 * 60
WINDOW = {"start": NOON, "end": NOON + 60, "average": 1}

# Status with the grid up -> the plan that gives it, on a half full battery with a 1kWh reserve
MODES = {
    "Charging": {"charge_limit": 10},
    "Freeze charging": {"charge_limit": 1},
    "Hold charging": {"charge_limit": 5},
    "Exporting": {"export_limit": pack_export_limit(EXPORT_MODE_TARGET, 0)},
    "Freeze exporting": {"export_limit": pack_export_limit(EXPORT_MODE_FREEZE)},
    "Demand [Freeze exporting]": {"freeze_export_during_demand": True},
}

# What each inverter is left with in demand, free to charge and discharge
DEMAND = {
    "charge_rate": 1000,
    "discharge_rate": 1000,
    "soc_target": 100.0,
    "charge_time_enable": False,
    "force_export": False,
    "pause_charge": False,
    "pause_discharge": False,
    "reserve_last": 0,
    "immediate_charge_soc_target": 0,
    "immediate_discharge_soc_target": int(EXPORT_LIMIT_IDLE),
}


def set_grid(my_predbat, state, off_grid_states=None):
    """
    Configure grid_status with the given entity state, and optionally grid_status_off_grid.
    """
    my_predbat.args["grid_status"] = GRID_ENTITY
    my_predbat.ha_interface.dummy_items[GRID_ENTITY] = state
    if off_grid_states is None:
        my_predbat.args.pop("grid_status_off_grid", None)
    else:
        my_predbat.args["grid_status_off_grid"] = off_grid_states


def set_plan(my_predbat, charge_limit=None, export_limit=None, freeze_export_during_demand=False):
    """
    Plan one charge or export window from now, or neither.
    """
    my_predbat.charge_window_best = [] if charge_limit is None else [dict(WINDOW)]
    my_predbat.charge_limit_best = [] if charge_limit is None else [charge_limit]
    my_predbat.export_window_best = [] if export_limit is None else [dict(WINDOW)]
    my_predbat.export_limits_best = [] if export_limit is None else [export_limit]
    my_predbat.set_freeze_export_during_demand = freeze_export_during_demand


def grid_returned(my_predbat):
    """
    Put the grid back, long enough ago for the plan to be executed again.
    """
    set_grid(my_predbat, "on_grid")
    my_predbat.grid_down = False
    my_predbat.grid_back_since = None


def execute(my_predbat, name, expected):
    """
    Execute the plan and check the status it reports.

    Returns:
    - bool: True if the status is wrong
    """
    status, _ = my_predbat.execute_plan()
    if status != expected:
        print("ERROR: {}: status should be {!r} got {!r}".format(name, expected, status))
        return True
    return False


def not_in_demand(my_predbat):
    """
    Returns:
    - list: every inverter setting that differs from demand
    """
    return ["inverter {} {} {}".format(inverter.id, item, getattr(inverter, item)) for inverter in my_predbat.inverters for item, value in DEMAND.items() if getattr(inverter, item) != value]


def check_grid_states(my_predbat):
    """
    Which readings count as off-grid, with the default states and with grid_status_off_grid set.
    """
    failed = False
    cases = [
        ("off_grid", None, True),
        ("Off Grid", None, True),
        ("off-grid", None, True),
        ("off_grid_auto", None, True),
        ("off_grid_manual", None, True),
        ("islanded", None, True),
        ("on_grid", None, False),
        ("on", None, False),
        ("unknown", None, None),
        ("unavailable", None, None),
        ("on", ["on"], True),
        ("off", ["on"], False),
        # An unquoted on in apps.yaml is read by YAML as True, and an unquoted off as False
        ("on", [True], True),
        ("off", [True], False),
        ("off", [False], True),
        ("EPS Mode", ["eps mode"], True),
        ("EPS Mode", "eps mode", True),
        # Setting the list replaces the defaults
        ("off_grid", ["eps mode"], False),
        # An entity with no reading and a setting left blank are not a match for each other
        (None, [None], None),
        # A setting left blank keeps the defaults
        ("off_grid", [None], True),
        ("on_grid", [None], False),
    ]
    for state, off_grid_states, expected in cases:
        set_grid(my_predbat, state, off_grid_states)
        if my_predbat.read_off_grid() is not expected:
            print("ERROR: grid_status {!r} with off-grid states {} should give {}".format(state, off_grid_states, expected))
            failed = True
    del my_predbat.args["grid_status"]
    if my_predbat.read_off_grid() is not None:
        print("ERROR: no grid_status configured should have no reading")
        failed = True
    for item in ["grid_status", "grid_status_off_grid", "grid_status_on_grid"]:
        if item not in APPS_SCHEMA:
            print("ERROR: {} is missing from APPS_SCHEMA, so apps.yaml validation would not know it".format(item))
            failed = True
    return failed


def check_on_grid_states(my_predbat):
    """
    Which readings are known to mean the grid is up, so can end an outage.
    """
    failed = False
    # State, grid_status_off_grid, grid_status_on_grid, expected
    cases = [
        ("on_grid", None, None, True),
        ("On Grid", None, None, True),
        ("grid-connected", None, None, True),
        ("off_grid", None, None, False),
        ("fault", None, None, False),
        ("on", None, None, False),
        ("off", None, None, False),
        ("unknown", None, None, False),
        ("unavailable", None, None, False),
        (None, None, None, False),
        # For a binary sensor the other state is known without being listed
        ("off", ["on"], None, True),
        ("on", ["on"], None, False),
        ("on", ["off"], None, True),
        ("off", [True], None, True),
        ("on", [False], None, True),
        ("unavailable", ["on"], None, False),
        # Setting the list replaces the defaults, including the other state of a binary sensor
        ("Grid Tied", None, ["grid tied"], True),
        ("Grid Tied", None, "grid tied", True),
        ("on_grid", None, ["grid tied"], False),
        ("off", ["on"], ["grid tied"], False),
        ("on", ["eps"], [True], True),
        # A setting left blank keeps the defaults
        ("on_grid", None, [None], True),
        ("none", None, [None], False),
        ("off", ["on"], [None], True),
        # A state in both lists counts as off-grid
        ("off_grid", None, ["off_grid"], False),
    ]
    for state, off_grid_states, on_grid_states, expected in cases:
        set_grid(my_predbat, state, off_grid_states)
        my_predbat.args.pop("grid_status_on_grid", None)
        if on_grid_states is not None:
            my_predbat.args["grid_status_on_grid"] = on_grid_states
        if my_predbat.read_on_grid() is not expected:
            print("ERROR: grid_status {!r} with off-grid states {} and on-grid states {} should give on-grid {}".format(state, off_grid_states, on_grid_states, expected))
            failed = True
    my_predbat.args.pop("grid_status_on_grid", None)
    del my_predbat.args["grid_status"]
    if my_predbat.read_on_grid() is not False:
        print("ERROR: no grid_status configured should not be known to be on-grid")
        failed = True
    return failed


def check_modes_held_and_resumed(my_predbat, label):
    """
    Each planned mode is replaced by demand while the grid is down, and resumed from the same plan when it returns.
    """
    failed = False
    for mode, plan in MODES.items():
        name = "{} ({})".format(mode, label)
        grid_returned(my_predbat)
        set_plan(my_predbat, **plan)
        failed |= execute(my_predbat, name, mode)
        if not not_in_demand(my_predbat):
            print("ERROR: {}: the plan should leave something for the off-grid hold to undo".format(name))
            failed = True

        set_grid(my_predbat, "off_grid_auto")
        failed |= execute(my_predbat, name + " grid down", "Demand [Off-grid]")
        wrong = not_in_demand(my_predbat)
        if wrong or my_predbat.isCharging or my_predbat.isExporting or my_predbat.inverter_rate_intent:
            print("ERROR: {}: not left in demand: {} charging {} exporting {} rates {}".format(name, wrong, my_predbat.isCharging, my_predbat.isExporting, my_predbat.inverter_rate_intent))
            failed = True

        # The plan itself is untouched, so it picks up where it should be
        grid_returned(my_predbat)
        failed |= execute(my_predbat, name + " grid back", mode)
    return failed


def mark_settings(my_predbat):
    """
    Give every inverter settings that neither the plan nor demand would choose.

    Returns:
    - dict: the settings, by attribute
    """
    marked = {"charge_rate": 123, "discharge_rate": 123, "soc_target": 50, "pause_discharge": True, "reserve_last": 40, "immediate_charge_soc_target": 50, "immediate_discharge_soc_target": 50, "charge_time_enable": True, "force_export": True}
    for inverter in my_predbat.inverters:
        for item, value in marked.items():
            setattr(inverter, item, value)
    return marked


def check_other_modes(my_predbat):
    """
    Read-only writes nothing, calibration wins, and Monitor and Control SOC only leave the user's own settings alone.
    """
    failed = False
    set_plan(my_predbat)

    def check_writes(name, status, released):
        """
        Mark every setting, execute off-grid, and check only the ones in released were returned to demand.
        """
        marked = mark_settings(my_predbat)
        for inverter in my_predbat.inverters:
            inverter.ems_discharge_slot_resets = 0
        set_grid(my_predbat, "off_grid")
        bad = execute(my_predbat, name, status)
        for inverter in my_predbat.inverters:
            # A GivEnergy EMS cannot supply the house outside its discharge slot, so it is put back as with the grid up
            resets = 1 if released is DEMAND else 0
            if inverter.ems_discharge_slot_resets != resets:
                print("ERROR: {}: inverter {} EMS discharge slot resets should be {} got {}".format(name, inverter.id, resets, inverter.ems_discharge_slot_resets))
                bad = True
            for item, value in marked.items():
                expected = DEMAND[item] if item in released else value
                if getattr(inverter, item) != expected:
                    print("ERROR: {}: inverter {} {} should be {} got {}".format(name, inverter.id, item, expected, getattr(inverter, item)))
                    bad = True
        return bad

    failed |= check_writes("control charge & discharge", "Demand [Off-grid]", released=DEMAND)

    my_predbat.set_read_only = True
    failed |= check_writes("read-only", "Read-Only", released=[])
    my_predbat.set_read_only = False

    my_predbat.inverters[0].in_calibration = True
    failed |= execute(my_predbat, "calibration", "Calibration")
    my_predbat.inverters[0].in_calibration = False

    my_predbat.set_charge_window = False
    my_predbat.set_export_window = False
    for name, soc_enable, target in [("control SoC only", True, ["soc_target"]), ("monitor", False, [])]:
        my_predbat.set_soc_enable = soc_enable
        my_predbat.inverter_rate_intent = {}
        failed |= check_writes(name, "Demand [Off-grid]", released=target)

        # Predbat's own freeze is undone, though the mode does not control the rates. It holds only the charge, through
        # both the rate and the pause where there is one, so the user's discharge rate stays as it is
        grid_returned(my_predbat)
        set_plan(my_predbat, freeze_export_during_demand=True)
        failed |= execute(my_predbat, name + " freeze", "Demand [Freeze exporting]")
        failed |= check_writes(name + " after a freeze", "Demand [Off-grid]", released=target + ["charge_rate"] + (["pause_discharge"] if my_predbat.inverters[0].inv_has_timed_pause else []))
        set_plan(my_predbat)

        # As is a discharge rate that balancing held
        my_predbat.inverter_rate_intent = {}
        my_predbat.inverter_balance_overridden = {inverter.id: {"discharge"} for inverter in my_predbat.inverters}
        failed |= check_writes(name + " after balancing", "Demand [Off-grid]", released=target + ["discharge_rate"])

    my_predbat.set_soc_enable = True
    my_predbat.set_charge_window = True
    my_predbat.set_export_window = True
    return failed


def check_battery_target(my_predbat):
    """
    The target matches demand with the grid up where it is always live, as it can be a floor for the discharge there.
    """
    failed = False
    saved = (my_predbat.inverter_hybrid, my_predbat.inverter_soc_reset)
    set_grid(my_predbat, "off_grid")
    my_predbat.inverter_soc_reset = True
    # has_target_soc, has_charge_enable_time, hybrid, expected target
    for has_target_soc, has_charge_enable_time, hybrid, expected in [(True, True, True, 100), (True, False, True, 0), (True, False, False, 100), (False, True, True, 0)]:
        my_predbat.inverter_hybrid = hybrid
        for inverter in my_predbat.inverters:
            inverter.inv_has_target_soc = has_target_soc
            inverter.inv_has_charge_enable_time = has_charge_enable_time
        my_predbat.execute_plan()
        targets = [inverter.soc_target for inverter in my_predbat.inverters]
        if targets != [expected] * 2:
            print("ERROR: target should be {} with has_target_soc {} has_charge_enable_time {} hybrid {} got {}".format(expected, has_target_soc, has_charge_enable_time, hybrid, targets))
            failed = True
    my_predbat.inverter_hybrid, my_predbat.inverter_soc_reset = saved
    for inverter in my_predbat.inverters:
        inverter.inv_has_target_soc = True
        inverter.inv_has_charge_enable_time = True
    return failed


def check_poll_between_runs(my_predbat):
    """
    The balancing poll does not write the last plan's rates again once the grid is down, before the next run.
    """
    failed = False
    my_predbat.balance_inverters_enable = True
    for grid_down, state, written in [(False, "on_grid", True), (False, "off_grid", False), (True, "unavailable", False)]:
        grid_returned(my_predbat)
        set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
        my_predbat.execute_plan()
        mark_settings(my_predbat)
        my_predbat.grid_down = grid_down
        set_grid(my_predbat, state)
        my_predbat.rebalance_inverter_rates()
        rates = [inverter.charge_rate for inverter in my_predbat.inverters]
        if (rates != [123, 123]) != written:
            print("ERROR: poll with grid_status {} should {}write the rates, got {}".format(state, "" if written else "not ", rates))
            failed = True
    my_predbat.balance_inverters_enable = False
    return failed


def check_plan_not_passed_on(my_predbat):
    """
    The PredBat Hub runs the plan it is given by itself, so it is given no windows while the grid is down.
    """

    class HookRecorder:
        """Stand-in plugin system that keeps what each hook was called with."""

        def __init__(self):
            """Start with no calls."""
            self.calls = []

        def call_hooks(self, hook_name, **kwargs):
            """Record one hook call."""
            self.calls.append((hook_name, kwargs))

    failed = False
    saved = my_predbat.plugin_system
    my_predbat.plugin_system = HookRecorder()
    set_plan(my_predbat, charge_limit=10, export_limit=0)
    for state, count in [("on_grid", 1), ("off_grid", 0), ("on_grid", 1)]:
        grid_returned(my_predbat)
        set_grid(my_predbat, state)
        my_predbat.execute_plan()
        my_predbat.notify_plan_executed()
        hook_name, kwargs = my_predbat.plugin_system.calls[-1]
        counts = [len(kwargs[item]) for item in ["charge_windows", "charge_limits", "export_windows", "export_limits"]]
        if hook_name != "on_plan_executed" or counts != [count] * 4:
            print("ERROR: with grid_status {} {} should pass on {} of each window and limit, got {}".format(state, hook_name, count, counts))
            failed = True
    # Read-only mode still passes the plan on, while an inverter calibrating does not hold it back
    set_grid(my_predbat, "off_grid")
    my_predbat.grid_down = True
    for read_only, count in [(True, 1), (False, 0)]:
        my_predbat.set_read_only = read_only
        my_predbat.notify_plan_executed()
        kwargs = my_predbat.plugin_system.calls[-1][1]
        if len(kwargs["charge_windows"]) != count:
            print("ERROR: grid down with read only {} should pass on {} charge windows, got {}".format(read_only, count, len(kwargs["charge_windows"])))
            failed = True
    my_predbat.set_read_only = False
    my_predbat.off_grid = False  # as when an inverter is calibrating
    my_predbat.notify_plan_executed()
    if my_predbat.plugin_system.calls[-1][1]["charge_windows"]:
        print("ERROR: grid down while calibrating should pass on no charge windows")
        failed = True
    grid_returned(my_predbat)
    my_predbat.plugin_system = saved
    return failed


def check_outage_timeline(my_predbat):
    """
    Only a reading starts or ends an outage, and the plan waits until the grid has been back for 5 minutes.
    """
    failed = False
    start = my_predbat.now_utc
    set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
    grid_returned(my_predbat)
    up, down = "Freeze exporting", "Demand [Off-grid]"
    # Minutes from the start, grid_status, the status to expect and whether a warning is shown with it
    timeline = [
        (0, "unavailable", up, False),
        (5, "off_grid", down, False),
        (10, "unavailable", down, True),
        (15, None, down, True),
        (20, "on_grid", down, False),
        (24, "on_grid", down, False),
        # Down again before the 5 minutes are up, so the wait starts again
        (25, "off_grid", down, False),
        (30, "on_grid", down, False),
        (34, "on_grid", down, False),
        (35, "on_grid", up, False),
        (40, "unknown", up, False),
        # A reading missing during the wait starts it again, as the grid may have gone again unseen
        (45, "off_grid", down, False),
        (50, "on_grid", down, False),
        (55, "unavailable", down, True),
        (60, "on_grid", down, False),
        (65, "on_grid", up, False),
    ]
    for minutes, state, status, warned in timeline:
        name = "timeline {} minutes, {}".format(minutes, state)
        my_predbat.now_utc_real = start + timedelta(minutes=minutes)
        my_predbat.had_errors = False
        set_grid(my_predbat, state)
        failed |= execute(my_predbat, name, status)
        if my_predbat.had_errors != warned:
            print("ERROR: {}: warning shown should be {}".format(name, warned))
            failed = True

    # An outage is remembered through read-only, and ends if grid_status is taken out of apps.yaml
    set_grid(my_predbat, "off_grid")
    my_predbat.set_read_only = True
    failed |= execute(my_predbat, "outage starts in read-only", "Read-Only")
    my_predbat.had_errors = False
    set_grid(my_predbat, "unavailable")
    failed |= execute(my_predbat, "sensor drops out in read-only", "Read-Only")
    if my_predbat.had_errors:
        print("ERROR: read-only is not following the plan anyway, so should not warn about grid_status")
        failed = True
    my_predbat.set_read_only = False
    failed |= execute(my_predbat, "read-only turned off", down)
    del my_predbat.args["grid_status"]
    my_predbat.execute_plan()
    my_predbat.now_utc_real += timedelta(minutes=5)
    failed |= execute(my_predbat, "grid_status removed", up)
    my_predbat.had_errors = False
    return failed


def check_unlisted_state(my_predbat):
    """
    A state in neither list does not start an outage or end one, and is logged once while the grid is up.
    """
    failed = False
    up, down = "Freeze exporting", "Demand [Off-grid]"
    start = my_predbat.now_utc
    set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
    grid_returned(my_predbat)
    my_predbat.grid_status_unlisted = None
    logged = []
    saved_log = my_predbat.log
    my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
    try:
        # Minutes from the start, grid_status, the status to expect, whether a warning is shown and how many times it has been logged
        timeline = [
            (0, "fault", up, False, 1),
            (5, "fault", up, False, 1),
            (10, "off_grid", down, False, 1),
            (15, "fault", down, True, 1),
            (25, "fault", down, True, 1),
            (30, "on_grid", down, False, 1),
            # Seen part way through the wait, it starts the wait again
            (34, "checking", down, True, 2),
            (35, "on_grid", down, False, 2),
            (39, "on_grid", down, False, 2),
            (40, "on_grid", up, False, 2),
        ]
        for minutes, state, status, warned, times in timeline:
            name = "unlisted state {} minutes, {}".format(minutes, state)
            my_predbat.now_utc_real = start + timedelta(minutes=minutes)
            my_predbat.had_errors = False
            set_grid(my_predbat, state)
            failed |= execute(my_predbat, name, status)
            if my_predbat.had_errors != warned:
                print("ERROR: {}: warning shown should be {}".format(name, warned))
                failed = True
            count = len([message for message in logged if "does not start an outage" in message])
            if count != times:
                print("ERROR: {}: should have been logged {} times got {}".format(name, times, count))
                failed = True
    finally:
        my_predbat.log = saved_log
    my_predbat.had_errors = False
    grid_returned(my_predbat)
    return failed


def restart(my_predbat):
    """
    Forget what a restart forgets, then load what was saved in the step that comes before the components start.

    A component that controls a car charger looks at grid_down as soon as it starts, so loading it with the plan is too late.
    """
    my_predbat.grid_down = False
    my_predbat.grid_back_since = None
    my_predbat.grid_down_saved = False
    my_predbat.grid_down_saved_at = None
    with patch.object(my_predbat, "auto_config"), patch.object(my_predbat, "load_user_config"):
        my_predbat.initialize_config()


def check_restart(my_predbat):
    """
    A restart part way through an outage carries on holding demand, and one after it does not.
    """
    failed = False
    up, down = "Freeze exporting", "Demand [Off-grid]"
    saved_components = my_predbat.components
    set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
    # Storage compares its expiry with the real clock, so these times are real ones
    start = datetime.now(timezone.utc)

    def step(name, minutes, state, status):
        """
        Execute the plan at a time with the given grid_status.
        """
        my_predbat.now_utc_real = start + timedelta(minutes=minutes)
        set_grid(my_predbat, state)
        return execute(my_predbat, "restart: " + name, status)

    def check(name, wanted):
        """
        Check whether an outage is taken to be going on.
        """
        if my_predbat.grid_down != wanted:
            print("ERROR: restart: {}: grid_down should be {}".format(name, wanted))
            return True
        return False

    with tempfile.TemporaryDirectory() as tmpdir:
        storage = make_test_storage(my_predbat, tmpdir)
        my_predbat.components = MockStorageComponents(storage)
        try:
            grid_returned(my_predbat)
            my_predbat.grid_down_saved = False
            my_predbat.grid_down_saved_at = None
            restart(my_predbat)
            failed |= check("nothing saved", False)

            # The status is missing after the restart, and then in no list, until the grid is really back
            failed |= step("outage", 0, "off_grid", down)
            restart(my_predbat)
            failed |= check("during the outage", True)
            failed |= step("no reading", 5, "unavailable", down)
            failed |= step("unlisted state", 10, "starting", down)
            failed |= step("grid back", 15, "on_grid", down)
            # Again while waiting for the grid to have been back long enough, which starts the wait again
            restart(my_predbat)
            failed |= step("grid still back", 19, "on_grid", down)
            failed |= step("wait not over", 23, "on_grid", down)
            failed |= step("wait over", 24, "on_grid", up)
            restart(my_predbat)
            failed |= check("after the outage", False)
            failed |= step("no reading after the outage", 30, "unavailable", up)

            # Only a reading that the grid is down renews the save, and one too old is ignored and then cleared
            failed |= step("second outage", 40, "off_grid", down)
            failed |= step("still down", 60, "off_grid", down)
            for minutes in range(70, 200, 10):
                failed |= step("dropped out", minutes, "unavailable", down)
            my_predbat.now_utc_real = start + timedelta(hours=24, minutes=59)
            restart(my_predbat)
            failed |= check("just under a day after the last reading", True)
            my_predbat.now_utc_real = start + timedelta(hours=25, minutes=1)
            restart(my_predbat)
            failed |= check("over a day after the last reading", False)
            failed |= step("over a day later", 25 * 60 + 2, "unavailable", up)
            my_predbat.now_utc_real = start + timedelta(hours=2)
            restart(my_predbat)
            failed |= check("cleared by the run that ignored it", False)

            # Taking grid_status out of apps.yaml ends it
            failed |= step("third outage", 120, "off_grid", down)
            del my_predbat.args["grid_status"]
            restart(my_predbat)
            failed |= check("grid_status removed", False)
            failed |= execute(my_predbat, "restart: grid_status removed", up)

            # Anything malformed is ignored rather than stopping Predbat from starting
            set_grid(my_predbat, "unavailable")
            for state in [{"grid_down": True}, {"grid_down": True, "saved_at": "soon"}, {"grid_down": True, "saved_at": "2026-01-01T00:00:00"}, {"grid_down": "yes"}, ["grid_down"], None]:

                async def load(module, filename, state=state):
                    """Return the malformed save."""
                    return state if filename == "grid_down" else None

                storage.load = load
                restart(my_predbat)
                failed |= check("saved as {}".format(state), False)

            # A failed save or load does not stop the outage being handled, and a failed save is tried again
            async def broken(*args, **kwargs):
                """Stand-in for storage that fails."""
                raise OSError("disk full")

            storage.load = broken
            restart(my_predbat)
            failed |= check("load failed", False)
            tried = []

            async def rejected(*args, **kwargs):
                """Stand-in for storage that reports it did not save."""
                tried.append(args)
                return False

            for save in [broken, rejected]:
                storage.save = save
                failed |= step("save failed", 130, "off_grid", down)
                failed |= step("save failed again", 135, "off_grid", down)
                if my_predbat.grid_down_saved:
                    print("ERROR: restart: a failed save should not be marked as saved")
                    failed = True
            if len(tried) != 2:
                print("ERROR: restart: a save that was rejected should be tried each run, got {} tries".format(len(tried)))
                failed = True
        finally:
            my_predbat.components = saved_components
    my_predbat.had_errors = False
    grid_returned(my_predbat)
    my_predbat.grid_down_saved = False
    my_predbat.grid_down_saved_at = None
    return failed


def check_axle_event(my_predbat):
    """
    An outage during an Axle event leaves the inverters to Axle, and is held in demand once the event ends.
    """
    failed = False
    up, down, axle = "Freeze exporting", "Demand [Off-grid]", "Read-Only (Axle)"
    start = my_predbat.now_utc
    set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
    # Each case is a list of: minutes from the start, whether the event is on, grid_status, the status to expect
    cases = {
        "event ends first": [(0, True, "on_grid", axle), (5, True, "off_grid", axle), (10, True, "unavailable", axle), (15, False, "off_grid", down), (20, False, "on_grid", down), (25, False, "on_grid", up)],
        "status missing when the event ends": [(0, True, "off_grid", axle), (5, False, "unavailable", down), (10, False, "on_grid", down), (15, False, "on_grid", up)],
        "event starts in an outage": [(0, False, "off_grid", down), (5, True, "off_grid", axle), (10, False, "off_grid", down)],
        "outage ends first": [(0, True, "off_grid", axle), (5, True, "on_grid", axle), (10, True, "on_grid", axle), (15, False, "on_grid", up)],
    }
    for case, timeline in cases.items():
        grid_returned(my_predbat)
        for minutes, active, state, status in timeline:
            name = "Axle, {}, {} minutes".format(case, minutes)
            my_predbat.now_utc_real = start + timedelta(minutes=minutes)
            my_predbat.set_read_only = active
            my_predbat.set_read_only_axle = active
            my_predbat.had_errors = False
            set_grid(my_predbat, state)
            marked = mark_settings(my_predbat)
            failed |= execute(my_predbat, name, status)
            if active:
                changed = [item for inverter in my_predbat.inverters for item, value in marked.items() if getattr(inverter, item) != value]
                if changed or my_predbat.had_errors:
                    print("ERROR: {}: should leave the inverters to Axle without a warning, changed {} warning {}".format(name, changed, my_predbat.had_errors))
                    failed = True
            elif status == down and not_in_demand(my_predbat):
                print("ERROR: {}: not left in demand: {}".format(name, not_in_demand(my_predbat)))
                failed = True
    my_predbat.set_read_only = False
    my_predbat.set_read_only_axle = False
    my_predbat.had_errors = False
    grid_returned(my_predbat)
    return failed


def check_restore_delay(my_predbat):
    """
    grid_restore_delay sets how long the grid must have been back, and a bad value falls back to 5 minutes.
    """
    failed = False
    up, down = "Freeze exporting", "Demand [Off-grid]"
    # grid_restore_delay, then minutes since the grid came back and the status to expect at each
    cases = [
        (15, [(0, down), (5, down), (14, down), (15, up)]),
        (0, [(0, up)]),
        (2.5, [(0, down), (2, down), (3, up)]),
        ("15", [(0, down), (14, down), (15, up)]),
        ("soon", [(0, down), (4, down), (5, up)]),
        (-1, [(0, down), (4, down), (5, up)]),
    ]
    set_plan(my_predbat, export_limit=pack_export_limit(EXPORT_MODE_FREEZE))
    for delay, timeline in cases:
        grid_returned(my_predbat)
        my_predbat.args["grid_restore_delay"] = delay
        start = my_predbat.now_utc
        my_predbat.now_utc_real = start
        set_grid(my_predbat, "off_grid")
        failed |= execute(my_predbat, "delay {!r} outage".format(delay), down)
        set_grid(my_predbat, "on_grid")
        for minutes, status in timeline:
            my_predbat.now_utc_real = start + timedelta(minutes=1 + minutes)
            failed |= execute(my_predbat, "delay {!r}, back {} minutes".format(delay, minutes), status)
    del my_predbat.args["grid_restore_delay"]
    grid_returned(my_predbat)
    return failed


def test_off_grid(my_predbat):
    """
    Run the off-grid tests on a two-inverter fleet, with and without a pause feature.
    """
    print("**** Running off-grid tests ****")
    failed = check_grid_states(my_predbat)
    failed |= check_on_grid_states(my_predbat)
    for has_timed_pause in [True, False]:
        label = "timed pause" if has_timed_pause else "no timed pause"
        reset_inverter(my_predbat)
        my_predbat.inverters = [ActiveTestInverter(id, 0, 10.0, my_predbat.now_utc) for id in range(2)]
        my_predbat.args["num_inverters"] = 2
        my_predbat.inverter_needs_reset = False
        for inverter in my_predbat.inverters:
            # These inverters stop charging or discharging through the rate, so a freeze leaves a rate at 0 to undo
            inverter.inv_charge_discharge_with_rate = True
        grid_returned(my_predbat)
        # Sets up the fleet and Predbat's own totals
        failed |= run_execute_test(my_predbat, "off_grid_setup", soc_kw=5, reserve=1, has_timed_pause=has_timed_pause, set_charge_window=True, set_export_window=True, assert_status="Demand", assert_reserve=0)
        failed |= check_modes_held_and_resumed(my_predbat, label)
        failed |= check_other_modes(my_predbat)
    failed |= check_battery_target(my_predbat)
    failed |= check_poll_between_runs(my_predbat)
    failed |= check_plan_not_passed_on(my_predbat)
    failed |= check_outage_timeline(my_predbat)
    failed |= check_unlisted_state(my_predbat)
    failed |= check_restore_delay(my_predbat)
    failed |= check_axle_event(my_predbat)
    failed |= check_restart(my_predbat)
    return failed
