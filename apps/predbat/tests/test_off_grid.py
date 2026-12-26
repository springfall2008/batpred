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

from datetime import timedelta

from config import APPS_SCHEMA
from const import EXPORT_LIMIT_IDLE, EXPORT_MODE_FREEZE, EXPORT_MODE_TARGET
from tests.test_execute import ActiveTestInverter, run_execute_test
from tests.test_infra import reset_inverter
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
    for item in ["grid_status", "grid_status_off_grid"]:
        if item not in APPS_SCHEMA:
            print("ERROR: {} is missing from APPS_SCHEMA, so apps.yaml validation would not know it".format(item))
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
        set_grid(my_predbat, "off_grid")
        bad = execute(my_predbat, name, status)
        for inverter in my_predbat.inverters:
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
    failed |= check_restore_delay(my_predbat)
    return failed
