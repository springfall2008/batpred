# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for the real-time dispatch control path (dispatch.py + the execute hooks).

The dispatch feature is arg-driven: an inverter only routes export through dispatch when its
own dispatch_power / dispatch_apply_button / dispatch_control_mode resolve in apps.yaml. These
tests script the base and bare Inverter objects (no full Predbat boot) to verify:

- the power applied is the rate THIS cycle chose, not the one left on the inverter last cycle
- the dispatch SOC floor is the planned export target, not the reserve
- an inverter with no dispatch intent for the cycle has any running block stopped
- dispatch is only enabled when every required entity resolves for that inverter
- two inverters sharing one dispatch block are refused rather than left fighting over it
- a rejected staging write never reaches Apply
- disable is idempotent, and an idle status reading does not press it
- the helper (and its active flag) survives a refresh_config()
- the stock scheduled-slot path is untouched for inverters without dispatch
"""

import sys
import os
import datetime
sys.path.insert(0, os.path.dirname(__file__) + "/..")

from inverter import Inverter
from dispatch import InverterDispatch, dispatch_power_for_rate, DISABLE_MAX_ATTEMPTS
from const import EXPORT_MODE_TARGET, RUN_STATE_CALIBRATION
from config import SOLAX_SOLIS_MODES_FB00
from utils import pack_export_limit
from tests.fleet_rig import FleetInverter, setup_fleet


class _DispatchBase:
    """A minimal Predbat stand-in: records service calls and serves scripted states."""

    def __init__(self, args, states, inverters=None):
        self.args = args
        self.states = states
        self.calls = []
        self.logs = []
        self.reject = set()
        self.fail_services = set()
        # entity_id -> watts the device holds instead of what was written, for round-back tests
        self.write_offsets = {}
        self.control_ledger = None
        self.dashboard_index_app = {}
        self.minutes_now = 720
        self.plan_interval_minutes = 5
        self.midnight_utc = datetime.datetime(2026, 9, 10, 0, 0, 0)
        self.now_utc = datetime.datetime(2026, 9, 10, 12, 0, 0)  # overwritten by tests
        self.set_inverter_notify = False
        self.inverters = inverters or []
        # read by Inverter._is_predbat_dummy() through the write-and-poll ledger path
        self.prefix = "predbat"

    def log(self, message):
        """Record the log output so a test can assert on warnings."""
        self.logs.append(message)
        return None

    def record_status(self, message, had_errors=False, **kwargs):
        """Swallow the status record."""
        return None

    def get_arg(self, name, default=None, indirect=True, index=0, required_unit=None, **kwargs):
        """Serve arg values from the scripted args dict.

        Like Predbat's own get_arg, an indirect (state-backed) arg resolves to the state of the
        entity it names - that is how scheduled_discharge_enable reads "on"/"off" - while
        indirect=False returns the entity id itself, which is how the dispatch helpers resolve
        the entities they write to.
        """
        value = self.args.get(name, default)
        if isinstance(value, list):
            value = value[index] if index < len(value) else default
        if indirect and isinstance(value, str) and "." in value:
            state = self.states.get(value)
            if state is not None:
                return state
        return value

    def set_arg(self, name, value, index=0):
        """Store an arg the way Predbat's own set_arg does."""
        self.args[name] = value

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Serve the scripted state for an entity, or the default."""
        return self.states.get(entity_id, default)

    def set_state_wrapper(self, entity_id=None, state=None, attributes=None, required_unit=None):
        """Record the write."""
        self.states[entity_id] = state
        return None

    def call_service_wrapper(self, service, **kwargs):
        """Record the service call and apply its effect to the scripted states.

        An entity in self.reject accepts the call but keeps its old state, which is how a
        rejected write looks from the write-and-poll helpers: the service returns, the read
        never catches up.
        """
        entity_id = kwargs.get("entity_id")
        # time/set_value carries its payload as `time`; number and select use value/option.
        value = kwargs.get("value", kwargs.get("option", kwargs.get("time")))
        self.calls.append(("service", service, entity_id, value))
        if service in self.fail_services:
            # HAInterface.call_service() returns None on every real failure - see ha.py. A stub
            # that returned False here let a `result is False` check look correct in tests while
            # being dead in production.
            return None
        if entity_id in self.reject:
            return True
        if service.endswith("/set_value"):
            offset = self.write_offsets.get(entity_id)
            self.states[entity_id] = value + offset if offset else value
        elif service.endswith("/select_option"):
            self.states[entity_id] = value
        elif service.endswith("/turn_on"):
            self.states[entity_id] = "on"
        elif service.endswith("/turn_off"):
            self.states[entity_id] = "off"
        return True

    def unit_conversion(self, entity_id, state, units, required_unit, going_to=False):
        """No conversion in these tests."""
        return state


def _stub_inverter(base, inv_id=0):
    """A bare Inverter wired to a scripted base, with dispatch-relevant attributes set."""
    stub = Inverter.__new__(Inverter)
    stub.base = base
    stub.log = base.log
    stub.id = inv_id
    stub.count_register_writes = 0
    stub.registers_moved = 0
    stub.created_attributes = {}
    stub.write_backoff = {}
    stub.slept = []
    stub.sleep = lambda seconds: stub.slept.append(seconds)
    stub.inv_write_and_poll_sleep = 0
    stub.inv_write_max_retry = 3
    stub.inv_write_backoff = False
    stub.reserve_percent = 20
    stub.reserve_min = 4
    # Rate ceilings in the per-minute unit the executor stores them in (6000W / MINUTE_WATT);
    # rebalance_inverter_rates() clamps the stored intent against them.
    stub.battery_rate_max_charge = 6000 / 60000
    stub.battery_rate_max_discharge = 6000 / 60000
    # Written by apply_inverter_rates() in a real execute_plan(); None means "no rate pass ran",
    # so apply_dispatch_intent() falls back to the intent.
    stub.requested_discharge_w = None
    # Set by _init_attribute_defaults() on a real Inverter; the disarm path reads them directly.
    stub.inv_time_button_press = False
    # refresh_config() reads calibration from HA; rebalance_inverter_rates() consults it directly.
    stub.in_calibration = False
    # refresh_config() reads it from the inverter type's write_and_poll_sleep; 0.0 keeps this
    # fixture free of the 30-second discharge-window service workaround sleep.
    stub.inv_discharge_window_service_write_delay = 0.0
    stub.inv_has_discharge_enable_time = True
    stub.inv_has_ge_inverter_mode = False
    stub.track_charge_start = "00:00:00"
    stub.track_charge_end = "00:00:00"
    stub.track_discharge_start = "00:00:00"
    stub.track_discharge_end = "00:00:00"
    stub.dispatch = InverterDispatch(stub)
    return stub


def _fake_execute(stubs):
    """An Execute instance with just the state apply_dispatch_intent() reads."""
    from execute import Execute

    execute = Execute.__new__(Execute)
    execute.inverters = stubs
    execute.log = stubs[0].log
    # Control mode unless a test says otherwise: apply_dispatch_intent() only stops a block it
    # does not own when Predbat is allowed to write.
    execute.set_charge_window = True
    execute.set_export_window = True
    execute.dispatch_intent = {}
    execute.dispatch_applied_rate = {}
    return execute


def _services(base, service=None, entity=None):
    """Recorded service calls, optionally filtered by service and entity."""
    return [call for call in base.calls if call[0] == "service" and (service is None or call[1] == service) and (entity is None or call[2] == entity)]


DISPATCH_ARGS = {
    "dispatch_power": "number.solax_dispatch_power",
    "dispatch_apply_button": "button.solax_apply_remote_dispatch",
    "dispatch_disable_button": "button.solax_disable_remote_dispatch",
    "dispatch_control_mode": "select.solax_dispatch_control_mode",
    "dispatch_soc_min": "number.solax_dispatch_soc_min",
    "dispatch_failsafe_interval": "number.solax_dispatch_failsafe_interval",
    "dispatch_master": "switch.solax_dispatch_master",
}

STOCK_ARGS = {
    "discharge_start_time": "time.solax_discharge_start",
    "discharge_end_time": "time.solax_discharge_end",
    "scheduled_discharge_enable": "switch.solax_timed_discharge",
}

INITIAL_STATES = {
    "number.solax_dispatch_power": "0",
    "select.solax_dispatch_control_mode": "Battery Hold",
    "number.solax_dispatch_soc_min": "0",
    "number.solax_dispatch_failsafe_interval": "5",
    "switch.solax_dispatch_master": "off",
}


def test_dispatch_applies_planned_power_and_depth(my_predbat=None):
    """
    The dispatch command carries the rate and depth this cycle planned.

    The inverter is left holding a full-power 3600W block from the previous cycle while the plan
    says 500W and a 35% floor - the first-cycle-of-a-low-power-export case. The command must use
    the plan, and the master must be enabled before the power is staged (scattered writes only
    commit with the master enabled).
    """
    failed = False
    print("**** Testing dispatch applies the planned power and depth ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.states["number.solax_dispatch_power"] = "3600"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    execute = _fake_execute([stub])

    execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 500}})

    power_writes = [call for call in _services(base, entity="number.solax_dispatch_power")]
    soc_writes = [call for call in _services(base, entity="number.solax_dispatch_soc_min")]
    apply_presses = _services(base, "button/press", "button.solax_apply_remote_dispatch")
    master_on = _services(base, "switch/turn_on", "switch.solax_dispatch_master")
    mode_writes = _services(base, "select/select_option", "select.solax_dispatch_control_mode")

    if not power_writes or power_writes[0][3] != -500:
        print("ERROR: expected dispatch power -500 (the planned rate), got {}".format(power_writes[0][3] if power_writes else None))
        failed = True
    if not soc_writes or soc_writes[0][3] != 35:
        print("ERROR: expected dispatch soc_min 35 (the planned export target), got {}".format(soc_writes[0][3] if soc_writes else None))
        failed = True
    if not mode_writes or mode_writes[0][3] != "Battery Charge":
        print("ERROR: expected dispatch mode Battery Charge, got {}".format(mode_writes[0][3] if mode_writes else None))
        failed = True
    if not apply_presses:
        print("ERROR: apply button was not pressed")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: dispatch was not marked active after a successful apply")
        failed = True
    # The Apply press is a register write like any other (#4712): it must show up in the
    # per-inverter write count, or the wear this feature exists to reduce stays invisible. The
    # other staged writes also count, so measure the press on its own.
    before = stub.count_register_writes
    if not stub.dispatch._press_button("dispatch apply", "button.solax_apply_remote_dispatch"):
        print("ERROR: a press that the service accepted was reported as failed")
        failed = True
    if stub.count_register_writes != before + 1:
        print("ERROR: a button press did not increment count_register_writes")
        failed = True
    base.fail_services = {"button/press"}
    before = stub.count_register_writes
    if stub.dispatch._press_button("dispatch apply", "button.solax_apply_remote_dispatch"):
        print("ERROR: a failed press was reported as successful")
        failed = True
    if stub.count_register_writes != before:
        print("ERROR: a failed press was still counted as a register write")
        failed = True
    if any("pressed dispatch apply" in line for line in base.logs[-1:]):
        print("ERROR: a failed press was logged as a success")
        failed = True
    base.fail_services = set()
    if master_on:
        master_idx = base.calls.index(("service", "switch/turn_on", "switch.solax_dispatch_master", None))
        power_idx = base.calls.index(power_writes[0])
        if master_idx > power_idx:
            print("ERROR: master turn_on must precede the staged power write")
            failed = True
    else:
        print("ERROR: master switch was not turned on")
        failed = True

    if not failed:
        print("PASS: dispatch applied -500W with a 35% floor, mode set, master on first, apply pressed")
    return 1 if failed else 0


def test_dispatch_stops_when_no_export_intent(my_predbat=None):
    """An inverter with no dispatch intent this cycle is not exporting: stop any running block."""
    failed = False
    print("**** Testing dispatch is stopped when nothing is exporting ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.states["switch.solax_dispatch_master"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.dispatch.active = True
    execute = _fake_execute([stub])

    execute.apply_dispatch_intent({}, {0: {"discharge_rate": None}})

    disable_presses = _services(base, "button/press", "button.solax_disable_remote_dispatch")
    master_off = _services(base, "switch/turn_off", "switch.solax_dispatch_master")
    if len(disable_presses) != 1:
        print("ERROR: expected exactly 1 disable press, got {}".format(len(disable_presses)))
        failed = True
    if len(master_off) != 1:
        print("ERROR: expected exactly 1 master turn_off, got {}".format(len(master_off)))
        failed = True
    if stub.dispatch.active:
        print("ERROR: dispatch is still marked active after being stopped")
        failed = True

    if not failed:
        print("PASS: a cycle with no export stops the dispatch block")
    return 1 if failed else 0


def test_dispatch_enabled_requires_per_inverter_entities(my_predbat=None):
    """
    A per-inverter arg list that is short must leave the uncovered inverter on the slot path.

    With a one-item list and two inverters, inverter 1 resolves no dispatch entity. Reporting
    dispatch as enabled on arg presence alone left it skipping the scheduled-slot path that it
    could actually have used, so it never exported at all.
    """
    failed = False
    print("**** Testing dispatch needs its entities on each inverter ****")

    args = {
        "dispatch_power": ["number.solax_dispatch_power"],
        "dispatch_apply_button": ["button.solax_apply_remote_dispatch"],
        "dispatch_control_mode": ["select.solax_dispatch_control_mode"],
        "dispatch_master": ["switch.solax_dispatch_master"],
    }
    base = _DispatchBase(args, dict(INITIAL_STATES))
    stub0 = _stub_inverter(base, 0)
    stub1 = _stub_inverter(base, 1)
    base.inverters = [stub0, stub1]

    if not stub0.dispatch.enabled():
        print("ERROR: inverter 0 should be dispatch-enabled (its entities resolve)")
        failed = True
    if stub1.dispatch.enabled():
        print("ERROR: inverter 1 has no dispatch entities but reports dispatch enabled")
        failed = True

    if not failed:
        print("PASS: only the inverter with resolvable dispatch entities is enabled")
    return 1 if failed else 0


def test_dispatch_needs_a_way_to_stop(my_predbat=None):
    """A dispatch with neither a disable button nor a master switch is refused.

    Nothing Predbat did at the end of a window would reach the inverter, so the block would run
    on until its own failsafe expired - worse than using the scheduled slot, which it can turn off.
    """
    failed = False
    print("**** Testing dispatch needs a way to stop the block ****")

    args = {
        "dispatch_power": "number.solax_dispatch_power",
        "dispatch_apply_button": "button.solax_apply_remote_dispatch",
        "dispatch_control_mode": "select.solax_dispatch_control_mode",
    }
    base = _DispatchBase(args, dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]

    if stub.dispatch.enabled():
        print("ERROR: dispatch reported enabled with neither a disable button nor a master switch")
        failed = True
    apply_presses = _services(base, "button/press", "button.solax_apply_remote_dispatch")
    if apply_presses:
        print("ERROR: dispatch pressed Apply without a way to stop it")
        failed = True

    if not failed:
        print("PASS: a dispatch that cannot be stopped is refused")
    return 1 if failed else 0


def test_dispatch_refuses_a_shared_block(my_predbat=None):
    """
    Two inverters cannot drive one dispatch block: each would overwrite the other's power or SOC
    depth, so a single-value apps.yaml arg is refused for both rather than half-working.
    """
    failed = False
    print("**** Testing dispatch refuses a dispatch block shared by two inverters ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub0 = _stub_inverter(base, 0)
    stub1 = _stub_inverter(base, 1)
    base.inverters = [stub0, stub1]

    if stub0.dispatch.enabled() or stub1.dispatch.enabled():
        print("ERROR: dispatch reported enabled for a block shared by two inverters")
        failed = True

    # Isolate the SOC bounds: every other entity, including the stop control, is per inverter.
    for arg, entity in (("dispatch_soc_min", "number.solax_shared_soc_min"), ("dispatch_soc_max", "number.solax_shared_soc_max")):
        args = {
            "dispatch_power": ["number.solax_dispatch_power", "number.solax_dispatch_power_2"],
            "dispatch_apply_button": ["button.solax_apply_remote_dispatch", "button.solax_apply_remote_dispatch_2"],
            "dispatch_control_mode": ["select.solax_dispatch_control_mode", "select.solax_dispatch_control_mode_2"],
            "dispatch_master": ["switch.solax_dispatch_master", "switch.solax_dispatch_master_2"],
            arg: entity,
        }
        base = _DispatchBase(args, dict(INITIAL_STATES))
        stub0 = _stub_inverter(base, 0)
        stub1 = _stub_inverter(base, 1)
        base.inverters = [stub0, stub1]
        if stub0.dispatch.enabled() or stub1.dispatch.enabled():
            print("ERROR: dispatch enabled with a shared {} - the last SOC writer would win".format(arg))
            failed = True

    if not failed:
        print("PASS: a shared dispatch block or SOC control is refused for both inverters")
    return 1 if failed else 0


def test_dispatch_failed_power_write_blocks_apply(my_predbat=None):
    """
    A staging write the inverter rejects must not reach Apply.

    The old path pressed Apply regardless, committing whatever had been staged before and
    logging the new power as applied.
    """
    failed = False
    print("**** Testing a rejected power write never reaches Apply ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.reject = {"number.solax_dispatch_power"}
    stub = _stub_inverter(base)
    base.inverters = [stub]

    applied = stub.dispatch.apply_dispatch(power_w=-500, soc_min=35, soc_max=100)

    apply_presses = _services(base, "button/press", "button.solax_apply_remote_dispatch")
    if applied:
        print("ERROR: apply_dispatch reported success after the power write was rejected")
        failed = True
    if apply_presses:
        print("ERROR: Apply was pressed after the power write failed")
        failed = True
    if stub.dispatch.active:
        print("ERROR: dispatch is marked active after a failed staging write")
        failed = True

    if not failed:
        print("PASS: a rejected power write stops the dispatch before Apply")
    return 1 if failed else 0


def test_dispatch_disable_ignores_idle_status(my_predbat=None):
    """
    An idle status on an untracked block must not press Disable every cycle. Unknown, unavailable
    or empty is not a positive idle reading for a tracked block: it must press and keep retrying.
    """
    failed = False
    print("**** Testing idle dispatch status does not press Disable ****")

    for status in ("Disabled", "Stopped", "Demand", "Idle", "0", "unavailable"):
        base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
        base.args["dispatch_status"] = "sensor.solax_dispatch_status"
        base.states["sensor.solax_dispatch_status"] = status
        stub = _stub_inverter(base)
        base.inverters = [stub]

        stub.dispatch.disable_dispatch()
        if _services(base, "button/press"):
            print("ERROR: status {!r} was treated as active and pressed Disable".format(status))
            failed = True

    for status in ("unknown", "unavailable", "", None):
        args = dict(DISPATCH_ARGS)
        args["dispatch_status"] = "sensor.solax_dispatch_status"
        args.pop("dispatch_master", None)
        base = _DispatchBase(args, dict(INITIAL_STATES))
        if status is None:
            base.states.pop("sensor.solax_dispatch_status", None)
        else:
            base.states["sensor.solax_dispatch_status"] = status
        stub = _stub_inverter(base)
        base.inverters = [stub]
        stub.dispatch.active = True

        result = stub.dispatch.disable_dispatch()
        if result:
            print("ERROR: status {!r} confirmed a tracked block stopped".format(status))
            failed = True
        if not stub.dispatch.active:
            print("ERROR: status {!r} cleared tracking without confirming the stop".format(status))
            failed = True
        presses = _services(base, "button/press", "button.solax_disable_remote_dispatch")
        if len(presses) != 1:
            print("ERROR: status {!r} produced {} disable presses, expected 1".format(status, len(presses)))
            failed = True

    if not failed:
        print("PASS: idle readings stay quiet, but unreliable readings do not confirm a tracked stop")
    return 1 if failed else 0


def test_dispatch_disable_is_idempotent(my_predbat=None):
    """Disable presses once for an active dispatch, and not again for the same still-fresh status."""
    failed = False
    print("**** Testing dispatch disable is idempotent ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.args["dispatch_status"] = "sensor.solax_dispatch_status"
    base.states["sensor.solax_dispatch_status"] = "1"
    base.states["switch.solax_dispatch_master"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.dispatch.active = True

    stub.dispatch.disable_dispatch()
    # Same cycle, second call site (slot cleanup AND the apply pass both stop the block): no
    # second press, and no second attempt burned off the retry budget.
    stub.dispatch.disable_dispatch()
    if not stub.dispatch.active:
        print("ERROR: active was cleared before the status sensor confirmed the stop")
        failed = True
    # A real inverter applies the press and the status sensor reports idle by the next cycle; the
    # fake has to do the same, or the second call is testing a device that never updates.
    base.states["sensor.solax_dispatch_status"] = "0"
    base.now_utc += datetime.timedelta(minutes=5)
    stub.dispatch.disable_dispatch()
    if stub.dispatch.active:
        print("ERROR: active was never cleared once the status reported the block stopped")
        failed = True
    # And once confirmed, later cycles stay quiet.
    base.now_utc += datetime.timedelta(minutes=5)
    stub.dispatch.disable_dispatch()
    disable_presses = _services(base, "button/press", "button.solax_disable_remote_dispatch")
    if len(disable_presses) != 1:
        print("ERROR: expected exactly 1 disable press across the stop, got {}".format(len(disable_presses)))
        failed = True
    master_off = _services(base, "switch/turn_off", "switch.solax_dispatch_master")
    if len(master_off) != 1:
        print("ERROR: expected exactly 1 master turn_off, got {}".format(len(master_off)))
        failed = True

    # A cold start with nothing reported must not press at all
    base2 = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub2 = _stub_inverter(base2)
    base2.inverters = [stub2]
    stub2.dispatch.disable_dispatch()
    if _services(base2, "button/press"):
        print("ERROR: disable pressed from cold with nothing active")
        failed = True

    if not failed:
        print("PASS: disable presses once, and not at all when nothing is active")
    return 1 if failed else 0


def test_dispatch_state_survives_refresh_config(my_predbat):
    """
    The helper - and its active flag - must survive a cycle boundary.

    refresh_config() runs every plan cycle; when it rebuilt the helper it reset `active` to
    False, so at the end of the window disable_dispatch() returned early and the battery kept
    exporting until the inverter's failsafe expired.
    """
    failed = False
    print("**** Testing dispatch state survives refresh_config ****")

    if my_predbat is None:
        print("   (no Predbat fixture, skipped)")
        return 0

    inverter = Inverter(my_predbat, id=0)
    helper = inverter.dispatch
    helper.active = True
    inverter.refresh_config()
    inverter.refresh_config(quiet=True)

    if inverter.dispatch is not helper:
        print("ERROR: refresh_config() rebuilt the dispatch helper")
        failed = True
    if not inverter.dispatch.active:
        print("ERROR: refresh_config() reset the dispatch active flag")
        failed = True

    if not failed:
        print("PASS: the dispatch helper and its active flag survive refresh_config()")
    return 1 if failed else 0


def test_dispatch_unconfigured_uses_stock_path(my_predbat=None):
    """
    Without dispatch args, adjust_force_export must behave exactly as before - the
    scheduled-slot path runs and nothing dispatch-related is touched. Regression
    guard for existing users.
    """
    failed = False
    print("**** Testing unconfigured inverter keeps the stock scheduled-slot path ****")

    start = datetime.datetime(2026, 9, 10, 1, 0, 0)
    end = datetime.datetime(2026, 9, 10, 2, 0, 0)
    base = _DispatchBase(dict(STOCK_ARGS), {"switch.solax_timed_discharge": "off"})
    base.now_utc = start + datetime.timedelta(minutes=30)
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.inv_has_discharge_enable_time = True
    stub.inv_has_ge_inverter_mode = False
    stub.inv_has_idle_time = False
    stub.inv_time_button_press = False
    stub.inv_charge_time_format = "H M"
    stub.discharge_start_time_minutes = 0
    stub.charge_start_time_minutes = 0
    stub.charge_end_time_minutes = 0
    stub.base.inverter_clock_skew_discharge_start = 0
    stub.base.inverter_clock_skew_discharge_end = 0
    stub.base.set_inverter_notify = False
    stub.base.minutes_now = 90
    stub.base.midnight_utc = datetime.datetime(2026, 9, 10, 0, 0, 0)
    # Idle-time bookkeeping is out of scope for this test; the slot writes are the point.
    stub.adjust_idle_time = lambda **kwargs: None
    stub.commit_pending = {}
    stub.last_committed = {}
    stub.inv_has_ge_eco_toggle = False
    stub.inv_output_charge_control = "enabled"
    stub.inv_has_charge_enable_time = True

    # No try/except here: swallowing an exception meant a stock path that crashed after its first
    # write still passed. The state above is what the stock path needs, so a real failure must fail.
    stub.adjust_force_export(True, start, end)
    slot_entities = (STOCK_ARGS["discharge_start_time"], STOCK_ARGS["discharge_end_time"], STOCK_ARGS["scheduled_discharge_enable"])
    written = {call[2] for call in _services(base)}
    missing = [entity for entity in slot_entities if entity not in written]
    if missing:
        print("ERROR: stock path did not write every slot entity, missing {} (wrote {})".format(missing, sorted(written)))
        failed = True
    if _services(base, "button/press"):
        print("ERROR: stock path pressed a dispatch button")
        failed = True

    if not failed:
        print("PASS: stock path still writes slot entities and never touches dispatch")
    return 1 if failed else 0


def test_dispatch_disarms_a_stale_slot(my_predbat=None):
    """
    A timed export slot armed before dispatch was configured must be turned off.

    The dispatch branch returns before the stock slot writes, so without this the slot kept
    exporting alongside the dispatch block, with neither mechanism aware of the other.
    """
    failed = False
    print("**** Testing dispatch disarms a stale scheduled export slot ****")

    args = dict(DISPATCH_ARGS)
    args.update({"scheduled_discharge_enable": "switch.solax_timed_discharge"})
    base = _DispatchBase(args, dict(INITIAL_STATES))
    base.states["switch.solax_timed_discharge"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.adjust_idle_time = lambda **kwargs: None

    stub.adjust_force_export(False)

    slot_off = _services(base, "switch/turn_off", "switch.solax_timed_discharge")
    if not slot_off:
        print("ERROR: the armed scheduled export slot was left on")
        failed = True
    if any(call[2] in (STOCK_ARGS["discharge_start_time"], STOCK_ARGS["discharge_end_time"]) for call in _services(base)):
        print("ERROR: dispatch path wrote the slot times")
        failed = True

    if not failed:
        print("PASS: a stale scheduled export slot is disarmed while dispatch is in charge")
    return 1 if failed else 0


def test_dispatch_power_for_rate_sign_convention(my_predbat=None):
    """
    The dispatch protocol wants signed power (negative = discharge). Predbat computes
    export power as a positive rate in W. dispatch_power_for_rate flips the sign.
    """
    failed = False
    print("**** Testing the dispatch power sign convention ****")
    if dispatch_power_for_rate(3600) != -3600:
        print("ERROR: dispatch_power_for_rate(3600) != -3600")
        failed = True
    if dispatch_power_for_rate(0) != 0:
        print("ERROR: dispatch_power_for_rate(0) != 0")
        failed = True
    if not failed:
        print("PASS: positive discharge rate maps to negative dispatch power")
    return 1 if failed else 0


def test_dispatch_failsafe_outlasts_a_cycle(my_predbat=None):
    """
    The failsafe floor is two EXECUTION cycles, not two plan slots.

    plan_interval_minutes is the width of a plan slot (30 by default), while Predbat re-applies
    dispatch every RUN_EVERY minutes (5). Flooring against the plan slot armed a 60-minute failsafe
    on a default install, so a dead Predbat could keep the battery exporting for an hour.
    """
    failed = False
    print("**** Testing the dispatch failsafe floor follows the execution cycle ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.plan_interval_minutes = 30
    stub = _stub_inverter(base)
    base.inverters = [stub]

    if stub.dispatch._failsafe_minutes() != 10:
        print("ERROR: expected a 10-minute failsafe floor, got {}".format(stub.dispatch._failsafe_minutes()))
        failed = True
    base.args["dispatch_failsafe_minutes"] = 25
    if stub.dispatch._failsafe_minutes() != 25:
        print("ERROR: a configured 25-minute failsafe should be used as given, got {}".format(stub.dispatch._failsafe_minutes()))
        failed = True
    base.args["dispatch_failsafe_minutes"] = 2
    if stub.dispatch._failsafe_minutes() != 10:
        print("ERROR: a 2-minute failsafe should be raised to 10, got {}".format(stub.dispatch._failsafe_minutes()))
        failed = True

    if not failed:
        print("PASS: the failsafe floor is two 5-minute execution cycles, not two plan slots")
    return 1 if failed else 0


def test_dispatch_is_quiet_when_unconfigured(my_predbat=None):
    """
    An inverter with no dispatch args must not warn about them every cycle.

    enabled() runs several times per inverter per cycle, so warning on "not set" printed a
    dispatch warning for every inverter in every install that does not use the feature.
    """
    failed = False
    print("**** Testing an unconfigured inverter logs no dispatch warning ****")

    base = _DispatchBase({}, {})
    stub = _stub_inverter(base)
    base.inverters = [stub]
    if stub.dispatch.enabled():
        print("ERROR: dispatch reported enabled with no configuration at all")
        failed = True

    # A partial configuration is a genuine mistake and must still be reported
    base2 = _DispatchBase({"dispatch_power": "number.solax_dispatch_power"}, dict(INITIAL_STATES))
    stub2 = _stub_inverter(base2)
    base2.inverters = [stub2]
    if stub2.dispatch.enabled():
        print("ERROR: dispatch reported enabled with only one of the three required args")
        failed = True
    if not any("dispatch" in message and "dispatch_apply_button" in message for message in base2.logs):
        print("ERROR: a partial dispatch configuration did not warn about the missing args")
        failed = True

    if not failed:
        print("PASS: unconfigured inverters are silent, partial configurations warn")
    return 1 if failed else 0


def test_dispatch_failed_staging_keeps_tracking(my_predbat=None):
    """
    A failed staging write must not lose track of a block applied last cycle.

    The block staged on the previous cycle is still running on the inverter. Clearing `active`
    when a later write was rejected left disable_dispatch() with nothing to act on, so without a
    status sensor the block ran on past the window until the failsafe expired.
    """
    failed = False
    print("**** Testing a failed staging write keeps the running block tracked ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]

    if not stub.dispatch.apply_dispatch(power_w=-500, soc_min=35, soc_max=100):
        print("ERROR: the first dispatch did not apply")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: a successful apply did not mark dispatch active")
        failed = True

    # The inverter now refuses the power write for this cycle's command
    base.reject = {"number.solax_dispatch_power"}
    if stub.dispatch.apply_dispatch(power_w=-600, soc_min=30, soc_max=100):
        print("ERROR: a rejected power write was reported as applied")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: losing track of the block still running from the previous cycle")
        failed = True

    base.reject = set()
    apply_presses = len(_services(base, "button/press", "button.solax_apply_remote_dispatch"))
    if apply_presses != 1:
        print("ERROR: Apply was pressed {} times, expected only the successful cycle".format(apply_presses))
        failed = True

    if not failed:
        print("PASS: the block stays tracked after a failed staging write")
    return 1 if failed else 0


def test_dispatch_retries_an_unconfirmed_disable(my_predbat=None):
    """
    A disable that could not be confirmed must be retried, not forgotten.

    Clearing `active` on a failed press meant the block was never disabled again.
    """
    failed = False
    print("**** Testing an unconfirmed disable is retried ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.states["switch.solax_dispatch_master"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.dispatch.active = True

    base.fail_services = {"button/press"}
    base.reject = {"switch.solax_dispatch_master"}
    if stub.dispatch.disable_dispatch():
        print("ERROR: disable reported success when nothing was confirmed")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: an unconfirmed disable cleared the tracking, so it would never retry")
        failed = True

    base.fail_services = set()
    base.reject = set()
    # The retry is the NEXT cycle, not a second attempt inside the same execute_plan() pass.
    base.now_utc += datetime.timedelta(minutes=5)
    if not stub.dispatch.disable_dispatch():
        print("ERROR: the retried disable did not succeed")
        failed = True
    if stub.dispatch.active:
        print("ERROR: a confirmed disable left dispatch marked active")
        failed = True

    if not failed:
        print("PASS: an unconfirmed disable keeps tracking and is retried")
    return 1 if failed else 0


def test_dispatch_freeze_keeps_the_stock_path(my_predbat=None):
    """
    A freeze export must still take the normal immediate-export path.

    The early return in adjust_export_immediate() covered the freeze call too, so on an FB00
    inverter a freeze export skipped the Energy Storage Control Switch and the caller's
    discharge_freeze_service. There is no dispatch command that means "hold", so freeze belongs
    on the stock path and the dispatch block is stopped instead.
    """
    failed = False
    print("**** Testing a freeze export keeps the stock immediate-export path ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.inv_has_target_soc = False
    stub.inv_has_solis_energy_control = False
    stub.soc_percent = 50
    stub.get_current_discharge_rate = lambda: 1000
    called = []

    def record_service(name, service_data, domain=None, extra_data=None):
        """Record a service-template call, reporting that a template was configured."""
        called.append(name)
        return True

    stub.call_service_template = record_service

    stub.adjust_export_immediate(50, freeze=True)
    if "discharge_freeze_service" not in called:
        print("ERROR: a freeze export did not reach discharge_freeze_service, calls were {}".format(called))
        failed = True

    # A real export is still owned by dispatch, so it issues no service calls at all
    called[:] = []
    stub.adjust_export_immediate(50)
    if called:
        print("ERROR: a real export on a dispatch inverter also ran the service path: {}".format(called))
        failed = True

    if not failed:
        print("PASS: freeze exports use the stock path, real exports stay on dispatch")
    return 1 if failed else 0


def test_dispatch_slot_disarm_presses_the_update_button(my_predbat=None):
    """On a button-press inverter the slot disarm has to be committed with the update button."""
    failed = False
    print("**** Testing the stale-slot disarm commits on a button-press inverter ****")

    args = dict(DISPATCH_ARGS)
    args["scheduled_discharge_enable"] = "switch.solax_timed_discharge"
    base = _DispatchBase(args, dict(INITIAL_STATES))
    base.states["switch.solax_timed_discharge"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.adjust_idle_time = lambda **kwargs: None
    stub.inv_time_button_press = True
    pressed = []
    stub.press_and_poll_button = lambda side="both", **kwargs: pressed.append(side) or True

    stub.adjust_force_export(False)

    if pressed != ["discharge"]:
        print("ERROR: expected the discharge update button to be pressed once, got {}".format(pressed))
        failed = True

    if not failed:
        print("PASS: the disarmed slot is committed with the update button")
    return 1 if failed else 0


def test_dispatch_through_execute_plan(my_predbat):
    """
    End to end: a real export window drives dispatch, and the window ending stops it.

    Everything above drives the helper directly, so none of it proves the wiring: that
    execute_plan() records a per-inverter planned depth, applies the command after the rates
    are on the inverter, and stops it on the cycle the window ends. This runs the real executor
    against a real Inverter on the mock HA interface, with only the dispatch entities scripted.
    """
    failed = False
    print("**** Testing dispatch end to end through execute_plan ****")

    if my_predbat is None:
        print("   (no Predbat fixture, skipped)")
        return 0

    ha = my_predbat.ha_interface
    saved_args = dict(my_predbat.args)
    saved_inverters = list(my_predbat.inverters)
    saved_store = ha.service_store_enable
    dispatch_args = {
        "dispatch_power": "number.solax_dispatch_power",
        "dispatch_apply_button": "button.solax_apply_remote_dispatch",
        "dispatch_disable_button": "button.solax_disable_remote_dispatch",
        "dispatch_control_mode": "select.solax_dispatch_control_mode",
        "dispatch_soc_min": "number.solax_dispatch_soc_min",
        "dispatch_failsafe_interval": "number.solax_dispatch_failsafe_interval",
        "dispatch_master": "switch.solax_dispatch_master",
    }
    saved_items = {entity: ha.dummy_items.get(entity) for entity in dispatch_args.values()}
    saved_call_service = ha.call_service
    calls = []

    def record(service, **kwargs):
        """Record every service call, then let the mock apply it."""
        calls.append((service, kwargs))
        return saved_call_service(service, **kwargs)

    ha.call_service = record

    try:
        for arg, entity in dispatch_args.items():
            my_predbat.args[arg] = entity
        ha.dummy_items["number.solax_dispatch_power"] = 0
        ha.dummy_items["select.solax_dispatch_control_mode"] = "Battery Hold"
        ha.dummy_items["number.solax_dispatch_soc_min"] = 0
        ha.dummy_items["number.solax_dispatch_failsafe_interval"] = 5
        ha.dummy_items["switch.solax_dispatch_master"] = "off"

        setup_fleet(my_predbat, [FleetInverter(9.5)], soc=60, reserve=4)
        # setup_fleet records service calls instead of applying them; dispatch needs the mock
        # to actually move the entity states for its write-and-poll reads to verify.
        ha.service_store_enable = False
        for inverter in my_predbat.inverters:
            inverter.inv_has_target_soc = True
            inverter.inv_has_charge_enable_time = True
            inverter.inv_has_timed_pause = True
            inverter.inv_charge_discharge_with_rate = True
            inverter.inv_time_button_press = False

        my_predbat.set_read_only = False
        my_predbat.set_export_window = True
        my_predbat.set_charge_window = True
        my_predbat.set_soc_enable = True
        my_predbat.set_reserve_enable = True
        my_predbat.set_export_freeze = False
        my_predbat.set_discharge_during_charge = True
        my_predbat.num_cars = 0
        my_predbat.car_charging_slots = [[]]
        my_predbat.car_charging_now = [False]
        my_predbat.car_charging_from_battery = False
        my_predbat.charge_window_best = []
        my_predbat.charge_limit_best = []
        minutes = my_predbat.minutes_now
        my_predbat.export_window_best = [{"start": minutes, "end": minutes + 30, "average": 1}]
        my_predbat.export_limits_best = [pack_export_limit(EXPORT_MODE_TARGET, 40)]
        my_predbat.fetch_inverter_data()

        status, _ = my_predbat.execute_plan()
        inverter = my_predbat.inverters[0]
        applies = [call for call in calls if call[0] == "button/press" and call[1].get("entity_id") == "button.solax_apply_remote_dispatch"]
        if status != "Exporting":
            print("ERROR: expected an export cycle, got status {}".format(status))
            failed = True
        if not applies:
            print("ERROR: no dispatch Apply was pressed during an export window")
            failed = True
        if ha.dummy_items.get("number.solax_dispatch_power") != -2600:
            print("ERROR: expected the planned discharge rate (-2600W) to be dispatched, got {}".format(ha.dummy_items.get("number.solax_dispatch_power")))
            failed = True
        if ha.dummy_items.get("number.solax_dispatch_soc_min") != 40:
            print("ERROR: expected the planned export target (40%) as the dispatch floor, got {}".format(ha.dummy_items.get("number.solax_dispatch_soc_min")))
            failed = True
        if ha.dummy_items.get("number.solax_dispatch_failsafe_interval") != 10:
            print("ERROR: expected a 10-minute failsafe, got {}".format(ha.dummy_items.get("number.solax_dispatch_failsafe_interval")))
            failed = True
        if not inverter.dispatch.active:
            print("ERROR: dispatch is not marked active after the export cycle")
            failed = True

        # The window ends: the next cycle must stop the block
        calls[:] = []
        my_predbat.export_window_best = [{"start": minutes + 60, "end": minutes + 90, "average": 1}]
        my_predbat.execute_plan()
        disables = [call for call in calls if call[0] == "button/press" and call[1].get("entity_id") == "button.solax_disable_remote_dispatch"]
        if not disables:
            print("ERROR: leaving the export window did not press Disable")
            failed = True
        if ha.dummy_items.get("switch.solax_dispatch_master") != "off":
            print("ERROR: the dispatch master was left on after the window ended")
            failed = True
        if inverter.dispatch.active:
            print("ERROR: dispatch is still marked active after the window ended")
            failed = True

        # Calibration begins while an export is being driven through dispatch. The RAM block
        # ignores the target/reserve/timed-slot writes the calibration branch makes, and the
        # per-inverter loop is skipped, so nothing else in the plan run can stop it: it would keep
        # force-discharging at the old power against the full-rate charge calibration until the
        # failsafe (10 minutes by default).
        calls[:] = []
        my_predbat.export_window_best = [{"start": minutes, "end": minutes + 30, "average": 1}]
        my_predbat.execute_plan()
        if not inverter.dispatch.active:
            print("ERROR: the re-armed export did not apply the block")
            failed = True
        calls[:] = []
        inverter.in_calibration = True
        # A real calibration cycle is a later execution cycle: disable_dispatch() will not press
        # twice in the same base.now_utc, and the window ending above already pressed once.
        my_predbat.now_utc += datetime.timedelta(minutes=5)
        status, _ = my_predbat.execute_plan()
        disables = [call for call in calls if call[0] == "button/press" and call[1].get("entity_id") == "button.solax_disable_remote_dispatch"]
        if status != RUN_STATE_CALIBRATION:
            print("ERROR: expected a calibration cycle, got status {}".format(status))
            failed = True
        if not disables:
            print("ERROR: a calibrating inverter's dispatch block was left running")
            failed = True
        if ha.dummy_items.get("switch.solax_dispatch_master") != "off":
            print("ERROR: the dispatch master was left on through calibration")
            failed = True
        if inverter.dispatch.active:
            print("ERROR: dispatch is still marked active during calibration")
            failed = True
        inverter.in_calibration = False
    finally:
        ha.call_service = saved_call_service
        ha.service_store_enable = saved_store
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.inverters = saved_inverters
        my_predbat.num_inverters = len(saved_inverters)
        for entity, value in saved_items.items():
            if value is None:
                ha.dummy_items.pop(entity, None)
            else:
                ha.dummy_items[entity] = value

    if not failed:
        print("PASS: an export window applies dispatch, and the window ending stops it")
    return 1 if failed else 0


def test_dispatch_refuses_a_shared_stop_control(my_predbat=None):
    """
    A shared disable button or master switch is a shared block, even when the writes are per inverter.

    Power/apply/mode as two-item lists but one plain-string master is a plausible multi-inverter
    set-up: both inverters pass the required-entity check, both drive the same block, and the first
    window to end force-turns the shared master off - stopping the other inverter's live dispatch.
    """
    failed = False
    print("**** Testing dispatch refuses a shared stop control ****")

    for arg, entity in (("dispatch_master", "switch.solax_dispatch_master"), ("dispatch_disable_button", "button.solax_shared_disable")):
        args = {
            "dispatch_power": ["number.solax_dispatch_power", "number.solax_dispatch_power_2"],
            "dispatch_apply_button": ["button.solax_apply_remote_dispatch", "button.solax_apply_remote_dispatch_2"],
            "dispatch_control_mode": ["select.solax_dispatch_control_mode", "select.solax_dispatch_control_mode_2"],
            arg: entity,
        }
        base = _DispatchBase(args, dict(INITIAL_STATES))
        stub0 = _stub_inverter(base, 0)
        stub1 = _stub_inverter(base, 1)
        base.inverters = [stub0, stub1]
        if stub0.dispatch.enabled() or stub1.dispatch.enabled():
            print("ERROR: dispatch enabled with a shared {} - one inverter's stop would kill the other".format(arg))
            failed = True

    if not failed:
        print("PASS: a shared master or disable button is refused for both inverters")
    return 1 if failed else 0


def test_dispatch_refuses_a_shared_status_or_failsafe(my_predbat=None):
    """
    A shared status sensor can suppress the other inverter's stop, and a shared failsafe leaves
    its block unarmed.

    disable_dispatch() treats a not-hot status reading as proof that this inverter's own block
    stopped and clears its tracking without pressing anything. With one scalar status both
    inverters read the same sensor, so one idle reading reports the other inverter's live block as
    stopped. The failsafe interval is written per inverter, so a shared entity arms only the first
    inverter's block - and that failsafe is what ends an export if Predbat dies mid-window. Both
    therefore join the shared-block guard.
    """
    failed = False
    print("**** Testing dispatch refuses a shared status sensor or failsafe ****")

    for arg, entity in (
        ("dispatch_status", "binary_sensor.solax_shared_dispatch_status"),
        ("dispatch_failsafe_interval", "number.solax_shared_failsafe"),
    ):
        args = {
            "dispatch_power": ["number.solax_dispatch_power", "number.solax_dispatch_power_2"],
            "dispatch_apply_button": ["button.solax_apply_remote_dispatch", "button.solax_apply_remote_dispatch_2"],
            "dispatch_control_mode": ["select.solax_dispatch_control_mode", "select.solax_dispatch_control_mode_2"],
            "dispatch_master": ["switch.solax_dispatch_master", "switch.solax_dispatch_master_2"],
            arg: entity,
        }
        base = _DispatchBase(args, dict(INITIAL_STATES))
        stub0 = _stub_inverter(base, 0)
        stub1 = _stub_inverter(base, 1)
        base.inverters = [stub0, stub1]
        if stub0.dispatch.enabled() or stub1.dispatch.enabled():
            print("ERROR: dispatch enabled with a shared {} - one inverter's reading or failsafe would serve both".format(arg))
            failed = True
        if not any(arg in line for line in base.logs):
            print("ERROR: the shared-{} refusal should name the arg, got: {}".format(arg, base.logs[-1:]))
            failed = True

    if not failed:
        print("PASS: a shared status sensor or failsafe interval is refused for both inverters")
    return 1 if failed else 0


def test_dispatch_power_accepts_a_rounded_readback(my_predbat=None):
    """
    The dispatch power write is checked with the same tolerance as the rate register.

    The planned rate is an unrounded water-fill share truncated to a whole watt, and the
    dispatch_power number may hold it on its own step or clamp it. An exact check turns a 3W
    rounding into a failed write: no Apply, no block, no export for that window, and a write
    warning every cycle. A genuinely rejected or wildly wrong write must still fail.
    """
    failed = False
    print("**** Testing dispatch power accepts a rounded read-back ****")

    for offset, applied in ((-3, True), (900, False)):
        base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
        base.write_offsets["number.solax_dispatch_power"] = offset
        stub = _stub_inverter(base)
        base.inverters = [stub]
        execute = _fake_execute([stub])

        execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 1733}})

        presses = _services(base, "button/press", "button.solax_apply_remote_dispatch")
        if bool(presses) != applied:
            print("ERROR: {}W read-back offset: expected applied={}, got {} apply press(es)".format(offset, applied, len(presses)))
            failed = True
        if stub.dispatch.active != applied:
            print("ERROR: {}W read-back offset: expected active={}, got {}".format(offset, applied, stub.dispatch.active))
            failed = True

    if not failed:
        print("PASS: a rounded read-back confirms, a 900W miss still fails the write")
    return 1 if failed else 0


def test_dispatch_blank_entry_is_not_a_misconfiguration(my_predbat=None):
    """
    An explicit empty list entry is the documented way to keep one inverter on the timed slot.

    The docs tell a mixed install to write `dispatch_power: [number.solis1_dispatch_power, ""]`.
    Warning "not set for this inverter" for that state reports the documented setup as a mistake
    on every restart. A list too short to reach this inverter is still a misconfiguration and
    must warn.
    """
    failed = False
    print("**** Testing an explicit empty dispatch entry is not a misconfiguration ****")

    mixed = {
        "dispatch_power": ["number.solax_dispatch_power", ""],
        "dispatch_apply_button": ["button.solax_apply_remote_dispatch", ""],
        "dispatch_control_mode": ["select.solax_dispatch_control_mode", ""],
        "dispatch_master": ["switch.solax_dispatch_master", ""],
    }
    base = _DispatchBase(dict(mixed), dict(INITIAL_STATES))
    stub0 = _stub_inverter(base, 0)
    stub1 = _stub_inverter(base, 1)
    base.inverters = [stub0, stub1]

    if not stub0.dispatch.enabled():
        print("ERROR: inverter 0 should still be dispatch-capable in a mixed install")
        failed = True
    if stub1.dispatch.enabled():
        print("ERROR: an inverter with empty entries must stay on the timed slot")
        failed = True
    if any("not set for this inverter" in line for line in base.logs):
        print("ERROR: the documented empty-entry setup was reported as a misconfiguration")
        failed = True

    short = {arg: [value] for arg, value in DISPATCH_ARGS.items()}
    base = _DispatchBase(short, dict(INITIAL_STATES))
    stub0 = _stub_inverter(base, 0)
    stub1 = _stub_inverter(base, 1)
    base.inverters = [stub0, stub1]

    stub1.dispatch.enabled()
    if not any("not set for this inverter" in line for line in base.logs):
        print("ERROR: a per-inverter list too short for inverter 1 should still warn")
        failed = True

    if not failed:
        print("PASS: a blank entry is silent, a short list still warns")
    return 1 if failed else 0


def test_dispatch_monitor_mode_writes_nothing(my_predbat=None):
    """
    In Monitor mode Predbat must not stop a dispatch it did not start.

    set_charge_window and set_export_window are both off, but the per-inverter loop still records
    an intent entry, so every dispatch-enabled inverter reaches the no-intent branch every cycle.
    With dispatch_status reading hot - a dispatch the user started, or a status vocabulary the
    idle list does not know - an unconditional disable_dispatch() presses Disable and turns the
    master off every cycle. A block Predbat applied itself is still stopped.
    """
    failed = False
    print("**** Testing monitor mode does not stop a dispatch it did not start ****")

    for active in (False, True):
        args = dict(DISPATCH_ARGS)
        args["dispatch_status"] = "sensor.solax_dispatch_status"
        base = _DispatchBase(args, dict(INITIAL_STATES))
        base.states["sensor.solax_dispatch_status"] = "running"
        stub = _stub_inverter(base)
        stub.dispatch.active = active
        base.inverters = [stub]
        execute = _fake_execute([stub])
        execute.set_charge_window = False
        execute.set_export_window = False

        execute.apply_dispatch_intent({}, {0: {"discharge_rate": 0}})

        presses = _services(base, "button/press", "button.solax_disable_remote_dispatch")
        if active and not presses:
            print("ERROR: a block Predbat applied must still be stopped in monitor mode")
            failed = True
        if not active and presses:
            print("ERROR: monitor mode pressed disable for a block Predbat did not start")
            failed = True

    if not failed:
        print("PASS: monitor mode leaves a foreign dispatch alone, still stops its own")
    return 1 if failed else 0


def test_dispatch_follows_a_rebalance_hold(my_predbat=None):
    """
    A balancing hold taken on the 60s poll must reach the dispatch block, not just the register.

    rebalance_inverter_rates() writes through apply_rate_intent() only, so a cross-charge hold
    landed on the discharge-rate register while the RAM block kept the previous cycle's power,
    master on and failsafe fed - the inverter exported for up to RUN_EVERY against the hold. The
    poll now re-applies dispatch from the same post-rate point as the plan run.
    """
    failed = False
    print("**** Testing a rebalance hold reaches the dispatch block ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    stub.dispatch.active = True  # the block this Predbat applied last plan cycle
    base.inverters = [stub]
    execute = _fake_execute([stub])
    execute.inverter_rate_intent = {0: {"discharge_rate": 1000}}
    execute.dispatch_intent = {0: 35}
    execute.balance_inverters_enable = True
    execute.set_read_only = False
    # The balancer takes a discharge hold; apply_rate_intent() leaves the register at 0 and
    # records that as the requested rate, as adjust_discharge_rate() does.
    execute.balance_inverter_rates = lambda intent: intent[0].update({"discharge_rate": 0})
    execute.apply_rate_intent = lambda intent: setattr(stub, "requested_discharge_w", 0)

    execute.rebalance_inverter_rates()

    if not _services(base, "button/press", "button.solax_disable_remote_dispatch"):
        print("ERROR: the hold did not stop the dispatch block, so it kept exporting")
        failed = True
    if stub.dispatch.active:
        print("ERROR: the block is still tracked as running after the hold stopped it")
        failed = True

    # A second poll with the same hold must not re-apply: every apply_dispatch() re-stages master
    # and the mode select and presses Apply, and a Solis Apply is a non-volatile write, so an
    # unconditional poll re-apply would take a 5-minute plan's ~12 an hour to ~72. The block is
    # stopped here, so the disable path is idempotent - the applying case is covered by
    # test_dispatch_poll_does_not_repress_apply().
    presses_after_hold = len(_services(base, "button/press", "button.solax_disable_remote_dispatch"))
    execute.rebalance_inverter_rates()
    if len(_services(base, "button/press", "button.solax_disable_remote_dispatch")) != presses_after_hold:
        print("ERROR: an unchanged poll re-applied dispatch after the hold")
        failed = True

    # Releasing the hold changes the rate back, so this poll does re-arm the block - the comment
    # in rebalance_inverter_rates() says so, and releasing must not wait for the next plan run.
    execute.balance_inverter_rates = lambda intent: intent[0].update({"discharge_rate": 1000})
    execute.apply_rate_intent = lambda intent: setattr(stub, "requested_discharge_w", 1000)
    execute.rebalance_inverter_rates()
    if not stub.dispatch.active:
        print("ERROR: releasing the hold did not re-arm the block from the poll path")
        failed = True

    if not failed:
        print("PASS: a hold reaches the block from the poll, and only a changed rate re-applies it")
    return 1 if failed else 0


def test_dispatch_poll_does_not_repress_apply(my_predbat=None):
    """
    The 60s poll must not re-apply a dispatch block whose rate has not changed.

    rebalance_inverter_rates() runs every INVERTER_QUICK_UPDATE_SECONDS for any install with
    balance_inverters_enable on, and balance_inverters() returns without touching a rate once the
    fleet is in balance. apply_dispatch() force-writes the master, re-writes the mode select
    (write_and_poll_option always writes) and presses Apply every call, and the Solis Apply is a
    non-volatile write: re-applying every poll takes a default 5-minute plan's ~12 applies an hour
    to ~72 per inverter, wearing the flash this RAM block exists to spare.
    """
    failed = False
    print("**** Testing an unchanged poll does not press Apply again ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    execute = _fake_execute([stub])
    execute.inverter_rate_intent = {0: {"discharge_rate": 1000}}
    execute.dispatch_intent = {0: 35}
    execute.balance_inverters_enable = True
    execute.set_read_only = False

    # The plan run applies the block and records the rate it was told.
    stub.requested_discharge_w = 1000
    execute.apply_dispatch_intent(execute.dispatch_intent, execute.inverter_rate_intent)
    if not stub.dispatch.active:
        print("ERROR: the plan run did not apply the block")
        return 1
    applies = len(_services(base, "button/press", "button.solax_apply_remote_dispatch"))

    # Three polls with the fleet already in balance: the balancer leaves the intent alone.
    execute.balance_inverter_rates = lambda intent: None
    execute.apply_rate_intent = lambda intent: setattr(stub, "requested_discharge_w", 1000)
    for _ in range(3):
        execute.rebalance_inverter_rates()
    if len(_services(base, "button/press", "button.solax_apply_remote_dispatch")) != applies:
        print("ERROR: an unchanged poll pressed Apply again, wearing the inverter flash")
        failed = True

    # A rate the balancer did change is applied on the poll.
    execute.apply_rate_intent = lambda intent: setattr(stub, "requested_discharge_w", 800)
    execute.rebalance_inverter_rates()
    if len(_services(base, "button/press", "button.solax_apply_remote_dispatch")) == applies:
        print("ERROR: a changed rate did not reach the block from the poll")
        failed = True

    if not failed:
        print("PASS: the poll re-applies dispatch only when the rate changed")
    return 1 if failed else 0


def test_dispatch_discards_intent_while_calibrating(my_predbat=None):
    """
    A calibration cycle must drop the stored intent and the applied-rate record, and write nothing.

    They are the only state that stops the 60s poll acting on pre-calibration rates: if either
    survives, a poll landing after calibration ends compares the new rate against a stale record
    and can skip the re-apply, leaving the window stopped until the next plan run.
    """
    failed = False
    print("**** Testing a calibrating inverter discards the poll's stored state ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    stub.in_calibration = True
    base.inverters = [stub]
    execute = _fake_execute([stub])
    execute.inverter_rate_intent = {0: {"discharge_rate": 1000}}
    execute.dispatch_intent = {0: 35}
    execute.dispatch_applied_rate = {0: 1000}
    execute.balance_inverters_enable = True
    execute.set_read_only = False
    execute.balance_inverter_rates = lambda intent: None
    execute.apply_rate_intent = lambda intent: None

    execute.rebalance_inverter_rates()

    if execute.inverter_rate_intent:
        print("ERROR: the rate intent survived a calibration cycle")
        failed = True
    if execute.dispatch_intent:
        print("ERROR: the dispatch intent survived a calibration cycle")
        failed = True
    if execute.dispatch_applied_rate:
        print("ERROR: the applied-rate record survived a calibration cycle")
        failed = True
    if _services(base):
        print("ERROR: the poll wrote to the inverter while it was calibrating")
        failed = True

    if not failed:
        print("PASS: a calibration cycle clears the poll's stored state and writes nothing")
    return 1 if failed else 0


def test_dispatch_retries_a_discarded_disable(my_predbat=None):
    """
    A press the device accepts but does not apply must be retried from the status sensor.

    `_press_button` only knows the service call did not fail. With the status sensor still reporting
    the block running, the stop is unconfirmed: keep tracking and press again next cycle, up to a
    bound, so a firmware that silently drops the write is not left exporting until the failsafe.
    A successful new Apply starts a new stop sequence with a fresh retry budget.
    """
    failed = False
    print("**** Testing a disable the device accepted but did not apply is retried ****")

    args = {
        "dispatch_power": "number.solax_dispatch_power",
        "dispatch_apply_button": "button.solax_apply_remote_dispatch",
        "dispatch_disable_button": "button.solax_disable_remote_dispatch",
        "dispatch_control_mode": "select.solax_dispatch_control_mode",
        "dispatch_status": "sensor.solax_dispatch_status",
    }
    base = _DispatchBase(args, dict(INITIAL_STATES))
    base.states["sensor.solax_dispatch_status"] = "1"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.dispatch.active = True

    if stub.dispatch.disable_dispatch():
        print("ERROR: disable reported success while the status still reports the block running")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: an unconfirmed disable cleared the tracking, so it would never retry")
        failed = True

    # Keep trying while the reading never changes, but not forever. Each attempt is a new cycle:
    # within one cycle the second call site is deliberately a no-op.
    results = []
    for _ in range(10):
        base.now_utc += datetime.timedelta(minutes=5)
        results.append(stub.dispatch.disable_dispatch())
    presses = _services(base, "button/press", "button.solax_disable_remote_dispatch")
    if len(presses) != DISABLE_MAX_ATTEMPTS:
        print("ERROR: expected {} disable presses before giving up, got {}".format(DISABLE_MAX_ATTEMPTS, len(presses)))
        failed = True
    if stub.dispatch.active:
        print("ERROR: dispatch still marked active after the retries were exhausted")
        failed = True
    if any(results):
        print("ERROR: the failsafe give-up path reported an unconfirmed stop as successful")
        failed = True
    if any("dispatch: disabled" in message for message in base.logs):
        print("ERROR: the failsafe give-up path logged the block as disabled")
        failed = True

    # Two unconfirmed stop attempts followed by a successful new Apply must not spend the next
    # export window's retry budget. The next stop gets its full allowance from attempt one.
    base = _DispatchBase(args, dict(INITIAL_STATES))
    base.states["sensor.solax_dispatch_status"] = "1"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.dispatch.active = True
    for _ in range(DISABLE_MAX_ATTEMPTS - 1):
        base.now_utc += datetime.timedelta(minutes=5)
        stub.dispatch.disable_dispatch()
    if stub.dispatch._disable_attempts != DISABLE_MAX_ATTEMPTS - 1:
        print("ERROR: the cross-window setup did not leave a partially spent retry budget")
        failed = True

    if not stub.dispatch.apply_dispatch(power_w=-500, soc_min=35, soc_max=100):
        print("ERROR: the new export window did not apply")
        failed = True
    if stub.dispatch._disable_attempts != 0:
        print("ERROR: a successful new Apply retained {} spent disable attempts".format(stub.dispatch._disable_attempts))
        failed = True

    base.now_utc += datetime.timedelta(minutes=5)
    stub.dispatch.disable_dispatch()
    if stub.dispatch._disable_attempts != 1 or not stub.dispatch.active:
        print("ERROR: the next stop did not start with a fresh retry budget")
        failed = True

    if not failed:
        print("PASS: a discarded disable is retried, and a new Apply resets the retry budget")
    return 1 if failed else 0


def test_dispatch_export_still_writes_the_fb00_switch(my_predbat=None):
    """
    A dispatch-driven export must still move the FB00 energy-control switch to Backup/Reserve.

    That switch is a separate entity from the dispatch block, so writing it is not a second writer
    against the block. Skipping it left the switch on 64 (Feed-in priority, set by a freeze cycle)
    while dispatch drove the discharge.
    """
    failed = False
    print("**** Testing a dispatch export still writes the FB00 energy-control switch ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.inv_has_target_soc = True
    stub.inv_has_solis_energy_control = True
    written = []
    stub.write_solis_energy_control = lambda value, mode, label: written.append((value, mode, label)) or True
    services = []
    stub.call_service_template = lambda *args, **kwargs: services.append(args) or True

    stub.adjust_export_immediate(50)
    if written != [(49, SOLAX_SOLIS_MODES_FB00, "export")]:
        print("ERROR: expected the FB00 switch to be written to 49 (Backup/Reserve), got {}".format(written))
        failed = True
    if services:
        print("ERROR: the stock service-template export path ran as well as dispatch: {}".format(services))
        failed = True

    if not failed:
        print("PASS: a dispatch export still writes the FB00 energy-control switch")
    return 1 if failed else 0


def test_dispatch_uses_the_applied_rate_and_never_rearms_a_stop(my_predbat=None):
    """
    The dispatch carries the rate that reached the inverter, and a stopped export is not restarted.

    apply_inverter_rates() floors the write off the rate ceiling, so the applied rate can differ
    from the intent by a step. And when the export cap cannot be confirmed it stops the export and
    writes 0 back - re-applying the intent's rate from the dispatch pass in the same cycle would
    force the master on and press Apply moments after that stop.
    """
    failed = False
    print("**** Testing dispatch uses the applied rate and never re-arms a stopped export ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    execute = _fake_execute([stub])
    stub.requested_discharge_w = 2400

    execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 2600}})

    power_writes = _services(base, entity="number.solax_dispatch_power")
    if not power_writes or power_writes[0][3] != -2400:
        print("ERROR: expected the applied rate (2400W) to be dispatched, got {}".format(power_writes[0][3] if power_writes else None))
        failed = True

    # The export was stopped this cycle: 0W applied, intent still says 2600W.
    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    execute = _fake_execute([stub])
    stub.dispatch.active = True
    stub.requested_discharge_w = 0
    base.calls.clear()

    execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 2600}})

    applies = _services(base, "button/press", "button.solax_apply_remote_dispatch")
    if applies:
        print("ERROR: dispatch was re-armed after the rate pass stopped the export")
        failed = True
    if not _services(base, "button/press", "button.solax_disable_remote_dispatch"):
        print("ERROR: a stopped export left the block running instead of disabling it")
        failed = True

    if not failed:
        print("PASS: dispatch uses the applied rate, and a stopped export stays stopped")
    return 1 if failed else 0


def test_dispatch_force_arms_a_stale_master(my_predbat=None):
    """
    A master that HA reports as already on is still written.

    The inverter clears its 44100 block on failsafe expiry while HA keeps the switch optimistically
    "on", so a matching-read early return would leave the master disarmed and every dispatch write
    silently discarded. force=True is what prevents that, and nothing else covers it.
    """
    failed = False
    print("**** Testing dispatch force-arms a stale master switch ****")

    base = _DispatchBase(dict(DISPATCH_ARGS), dict(INITIAL_STATES))
    base.states["switch.solax_dispatch_master"] = "on"
    stub = _stub_inverter(base)
    base.inverters = [stub]

    result = stub.dispatch.apply_dispatch(power_w=-500, soc_min=35, soc_max=100)

    master_on = _services(base, "switch/turn_on", "switch.solax_dispatch_master")
    if not result:
        print("ERROR: the dispatch was not applied when the master read on")
        failed = True
    if not master_on:
        print("ERROR: a stale-on master was trusted, so the block was never re-armed")
        failed = True

    if not failed:
        print("PASS: a stale-on master switch is force-written before the block")
    return 1 if failed else 0


def test_dispatch_disarms_a_time_window_slot(my_predbat=None):
    """
    A type whose export window is times, not an enable switch, has its stale window written off.

    For these types scheduled_discharge_enable is a Predbat dummy, so the dispatch branch's switch
    write changes nothing on the device and an armed slot would keep exporting alongside dispatch.
    The stock path writes a midnight-midnight window; dispatch must do the same.
    """
    failed = False
    print("**** Testing dispatch disarms a stale time-window slot ****")

    args = dict(DISPATCH_ARGS)
    args.update(STOCK_ARGS)
    base = _DispatchBase(args, dict(INITIAL_STATES))
    base.states["switch.solax_timed_discharge"] = "on"
    base.states["time.solax_discharge_start"] = "13:00"
    base.states["time.solax_discharge_end"] = "15:00"
    stub = _stub_inverter(base)
    base.inverters = [stub]
    stub.inv_has_discharge_enable_time = False
    stub.adjust_idle_time = lambda **kwargs: None

    stub.adjust_force_export(False)

    for entity in (STOCK_ARGS["discharge_start_time"], STOCK_ARGS["discharge_end_time"]):
        writes = _services(base, "time/set_value", entity)
        if not writes or str(writes[-1][3])[:5] != "00:00":
            print("ERROR: stale slot times were left armed on {} (got {})".format(entity, writes[-1][3] if writes else None))
            failed = True

    # Idempotent: already at midnight, so the next cycle must not write again (flash wear).
    base.calls.clear()
    stub.adjust_force_export(False)
    if _services(base, "time/set_value", STOCK_ARGS["discharge_start_time"]):
        print("ERROR: an already disarmed slot was written again")
        failed = True

    if not failed:
        print("PASS: a stale time-window slot is written to midnight, once")
    return 1 if failed else 0


def test_dispatch_warns_without_soc_floor(my_predbat=None):
    """
    A config with no dispatch_soc_min entity still dispatches, but warns once that the block
    has no inverter-side floor.

    The entity is optional, because some integrations expose no SOC number and requiring it
    would lose dispatch altogether. Without it the block can discharge past the depth the cycle
    was planned for until the next cycle's stop reaches it, so the operator has to be told - but
    only once, not on every cycle of every window.
    """
    failed = False
    print("**** Testing dispatch warns when no SOC floor entity is configured ****")

    args = dict(DISPATCH_ARGS)
    del args["dispatch_soc_min"]
    base = _DispatchBase(args, dict(INITIAL_STATES))
    stub = _stub_inverter(base)
    base.inverters = [stub]
    execute = _fake_execute([stub])

    execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 500}})
    execute.apply_dispatch_intent({0: 35}, {0: {"discharge_rate": 500}})

    warnings = [line for line in base.logs if "no dispatch_soc_min entity configured" in line]
    if len(warnings) != 1:
        print("ERROR: expected exactly one no-SOC-floor warning across two applies, got {}".format(len(warnings)))
        failed = True
    if "35" not in (warnings[0] if warnings else ""):
        print("ERROR: the warning should name the depth the block can pass, got: {}".format(warnings[:1]))
        failed = True
    if not _services(base, "button/press", "button.solax_apply_remote_dispatch"):
        print("ERROR: dispatch should still have been applied without a SOC floor entity")
        failed = True
    if not stub.dispatch.active:
        print("ERROR: dispatch was not marked active after an apply without a SOC floor entity")
        failed = True

    if not failed:
        print("PASS: no SOC floor entity warns once and still applies the block")
    return 1 if failed else 0


def run_dispatch_control_tests(my_predbat):
    """Run every real-time dispatch control test, returning a non-zero count on failure."""
    failed = 0
    failed += test_dispatch_applies_planned_power_and_depth(my_predbat)
    failed += test_dispatch_uses_the_applied_rate_and_never_rearms_a_stop(my_predbat)
    failed += test_dispatch_force_arms_a_stale_master(my_predbat)
    failed += test_dispatch_disarms_a_time_window_slot(my_predbat)
    failed += test_dispatch_stops_when_no_export_intent(my_predbat)
    failed += test_dispatch_enabled_requires_per_inverter_entities(my_predbat)
    failed += test_dispatch_needs_a_way_to_stop(my_predbat)
    failed += test_dispatch_refuses_a_shared_block(my_predbat)
    failed += test_dispatch_refuses_a_shared_stop_control(my_predbat)
    failed += test_dispatch_refuses_a_shared_status_or_failsafe(my_predbat)
    failed += test_dispatch_failed_power_write_blocks_apply(my_predbat)
    failed += test_dispatch_failed_staging_keeps_tracking(my_predbat)
    failed += test_dispatch_retries_an_unconfirmed_disable(my_predbat)
    failed += test_dispatch_discards_intent_while_calibrating(my_predbat)
    failed += test_dispatch_retries_a_discarded_disable(my_predbat)
    failed += test_dispatch_disable_ignores_idle_status(my_predbat)
    failed += test_dispatch_disable_is_idempotent(my_predbat)
    failed += test_dispatch_state_survives_refresh_config(my_predbat)
    failed += test_dispatch_disarms_a_stale_slot(my_predbat)
    failed += test_dispatch_slot_disarm_presses_the_update_button(my_predbat)
    failed += test_dispatch_freeze_keeps_the_stock_path(my_predbat)
    failed += test_dispatch_export_still_writes_the_fb00_switch(my_predbat)
    failed += test_dispatch_failsafe_outlasts_a_cycle(my_predbat)
    failed += test_dispatch_is_quiet_when_unconfigured(my_predbat)
    failed += test_dispatch_unconfigured_uses_stock_path(my_predbat)
    failed += test_dispatch_power_for_rate_sign_convention(my_predbat)
    failed += test_dispatch_power_accepts_a_rounded_readback(my_predbat)
    failed += test_dispatch_blank_entry_is_not_a_misconfiguration(my_predbat)
    failed += test_dispatch_monitor_mode_writes_nothing(my_predbat)
    failed += test_dispatch_follows_a_rebalance_hold(my_predbat)
    failed += test_dispatch_poll_does_not_repress_apply(my_predbat)
    failed += test_dispatch_warns_without_soc_floor(my_predbat)
    failed += test_dispatch_through_execute_plan(my_predbat)
    return failed
