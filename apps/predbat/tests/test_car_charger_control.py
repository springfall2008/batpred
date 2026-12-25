# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Tests for the shared Predbat-led EV charger control mixin."""

import datetime
import os
import sys

import pytz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tests.test_infra import run_async
from component_base import ComponentBase
from car_charger_control import CarChargerControl, ChargerControlDeferred, GUEST_CHARGING_MAX_HOURS, OCTOPUS_DISCOVERY_WAIT_MINUTES, parse_control_setting, parse_dispatch_time
from fetch import Fetch

LONDON = pytz.timezone("Europe/London")


class FakeStorage:
    """In-memory stand-in for the Storage component."""

    def __init__(self, saved=None, fail=False):
        """Start with an optional saved record, or fail every call."""
        self.saved = dict(saved or {})
        self.fail = fail
        self.saves = 0

    async def save(self, module, key, value):
        """Record a save."""
        self.saves += 1
        if self.fail:
            raise OSError("disk full")
        self.saved[(module, key)] = value

    async def load(self, module, key):
        """Return what was saved."""
        if self.fail:
            raise OSError("disk gone")
        return self.saved.get((module, key))


class FakeBase:
    """The parts of the base object the mixin reads."""

    # Predbat's own filter for the dispatches still used while Octopus Smart Control is off
    smart_control_off_slots = Fetch.smart_control_off_slots

    def __init__(self):
        """Not read only unless a test says so."""
        self.set_read_only = False
        self.set_read_only_axle = False
        self.num_cars = 1
        # car_n -> True while that car's Octopus Smart Control switch is off
        self.smart_control_off = {}
        # car_n -> when a charger's force hold on that car ends, as PredBat.reset() sets up
        self.car_force_hold_until = {}
        # As PredBat.reset() leaves it: no car plan published yet
        self.car_plan_published = None

    def octopus_smart_control_off(self, car_n, save=True):
        """Whether the car's Smart Control switch is off, as Fetch.octopus_smart_control_off."""
        return self.smart_control_off.get(car_n, False)


class FakeCharger:
    """A charger that can tell whether a car is connected and what state it is in."""

    def __init__(self, key, connected=True):
        """A charger that is currently off."""
        self.key = key
        self.connected = connected
        self.charging = False
        # Set by a test for a charger that reports its car unplugged
        self.unplugged = False
        # Force hold: whether the charger can, how many pauses it has had, how many it needs to
        # report stopped, whether a resume reads back as handed back, and resumes still to refuse
        self.can_force = True
        self.pauses = 0
        self.stop_after = 1
        self.handed_back = True
        self.resume_refusals = 0


class FakeComponent(CarChargerControl):
    """A minimal charger component using the mixin, recording every command."""

    def __init__(self, chargers, storage=None, drift_aware=False):
        """Wire up a component with the given chargers."""
        self.base = FakeBase()
        self.prefix = "predbat"
        self.local_tz = LONDON
        self.storage = storage
        self.chargers = chargers
        self.drift_aware = drift_aware
        self.args = {"car_charging_cancel_for_export": True}
        self.plans = {}
        # entity id -> the cancelled_for_export windows of a car charging slot sensor
        self.cancelled = {}
        # entity id -> attributes of the Intelligent dispatch sensors
        self.sensors = {}
        self.logs = []
        self.commands = []
        # Chargers whose commands are refused
        self.refusing = set()
        # charger key -> (car, when given), as the coordinator answers with discovery on; a charger left out has not been told
        self.cars = {}
        self.charger_control_setup("Fake", "charger", "fake", "control_state", "enabled")
        self.charger_control_active = True

    @property
    def num_cars(self):
        """Mirror ComponentBase.num_cars."""
        return self.base.num_cars

    def log(self, message):
        """Record a log line."""
        self.logs.append(message)

    def get_arg(self, name, default=None, **kwargs):
        """Config args, as ComponentBase.get_arg."""
        return self.args.get(name, default)

    def get_state_wrapper(self, entity_id, default=None, attribute=None):
        """The car charging slot plans, or an attribute of a dispatch sensor."""
        if attribute == "planned":
            return self.plans.get(entity_id, default)
        if attribute == "cancelled_for_export":
            return self.cancelled.get(entity_id, default)
        return self.sensors.get(entity_id, {}).get(attribute or "state", default)

    def car_dispatch_list(self, entity_id, attribute):
        """A dispatch list under either spelling, as Fetch.car_dispatch_list reads it from the cache."""
        return Fetch.car_dispatch_list(self, entity_id, attribute)

    def car_planned_slot_entity(self, car_n, slot):
        """The planned sensor rule, as Fetch.car_planned_slot_entity decides it."""
        return Fetch.car_planned_slot_entity(self, car_n, slot)

    def charger_control_chargers(self):
        """Chargers in car order."""
        return [(charger.key, charger) for charger in self.chargers]

    def charger_control_device_id(self, key, handle):
        """The fake reports each charger under its key."""
        return key

    def discovery_charger_car(self, device_id):
        """The coordinator's answer for one charger, as ComponentBase.discovery_charger_car."""
        return self.cars.get(device_id)

    def charger_control_connected(self, handle):
        """Use the fake's plug state."""
        return handle.connected

    def charger_control_unplugged(self, handle):
        """The fake's own unplug report."""
        return handle.unplugged

    def charger_control_drifted(self, handle, charge):
        """Only when the test asks for a drift-aware charger."""
        return self.drift_aware and handle.charging != charge

    async def charger_control_send(self, handle, charge, car_n):
        """Record and apply the command, unless this charger refuses it."""
        if handle.key in self.refusing:
            raise RuntimeError("charger {} refused".format(handle.key))
        self.commands.append((handle.key, "on" if charge else "off", car_n))
        handle.charging = charge

    async def charger_control_release_one(self, handle, charge):
        """Record the release, unless this charger refuses it."""
        if handle.key in self.refusing:
            raise RuntimeError("charger {} refused".format(handle.key))
        self.commands.append((handle.key, "release", charge))

    def charger_control_can_force_hold(self, handle):
        """The fake's own force hold capability."""
        return handle.can_force

    async def charger_control_force_pause(self, handle, saved):
        """Record one step towards stopping the charger, returning the pre-hold state."""
        self.commands.append((handle.key, "force_pause"))
        handle.pauses += 1
        return {"was": "on"}

    def charger_control_force_stopped(self, handle, saved):
        """Stopped once the charger has had the pauses it needs."""
        return handle.pauses >= handle.stop_after

    async def charger_control_force_resume(self, handle, saved):
        """Record one step towards handing the charger back, refusing while the test says so."""
        if handle.resume_refusals > 0:
            handle.resume_refusals -= 1
            raise RuntimeError("charger {} refused the resume".format(handle.key))
        self.commands.append((handle.key, "force_resume"))

    async def charger_control_force_handed_back(self, handle, saved):
        """Whether the hand-back reads back as done."""
        return handle.handed_back


def _now():
    """A fixed instant: 1 Jun 2026 01:30 London time."""
    return LONDON.localize(datetime.datetime(2026, 6, 1, 1, 30))


def _plan(component, car_n, windows):
    """Publish a plan for one car as output.py would."""
    postfix = "" if car_n == 0 else "_{}".format(car_n)
    component.plans["binary_sensor.predbat_car_charging_slot" + postfix] = [{"start": start, "end": end} for start, end in windows]


def _cancel(component, car_n, windows):
    """Publish one car's slots cancelled for an export, as the cancelled_for_export attribute."""
    postfix = "" if car_n == 0 else "_{}".format(car_n)
    component.cancelled["binary_sensor.predbat_car_charging_slot" + postfix] = [{"start": start, "end": end} for start, end in windows]


def _at(hour, minute):
    """1 Jun 2026 at hour:minute London time."""
    return LONDON.localize(datetime.datetime(2026, 6, 1, hour, minute))


def _force_commands(component):
    """Only the force hold commands sent so far."""
    return [command for command in component.commands if command[1] in ("force_pause", "force_resume")]


def test_no_plan_sends_nothing():
    """Before any plan is published nothing is commanded - a restart must not stop a charge."""
    component = FakeComponent([FakeCharger("a")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


def test_on_inside_window_off_outside():
    """Charges inside a planned window and stops outside one, sending only on a change."""
    component = FakeComponent([FakeCharger("a")])
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0)], component.commands
    run_async(component.charger_control_tick(_now()))
    assert len(component.commands) == 1, "An unchanged state must not be re-sent"
    run_async(component.charger_control_tick(_now() + datetime.timedelta(hours=1)))
    assert component.commands[-1] == ("a", "off", 0), component.commands


def test_empty_plan_stops():
    """A published but empty plan means hold the charger off."""
    component = FakeComponent([FakeCharger("a")])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_each_charger_follows_its_own_car():
    """Charger N follows car N's plan."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("b", "on", 1)], component.commands


def test_car_whose_plan_is_not_published_yet_is_left_alone():
    """Car 1's plan not being published yet is unknown, not empty - its charger must not be
    stopped just because car 0's plan has appeared first."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    assert "b" not in component.charger_control_state, component.charger_control_state

    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("b", "off", 1)], component.commands


def test_charger_without_a_car_is_left_alone():
    """A charger beyond num_cars has no plan of its own and must not be stopped."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_charger_whose_car_goes_is_released():
    """A held charger that falls beyond num_cars is handed back, not left with nobody in control."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("b", "on", 1)], component.commands

    component.base.num_cars = 1
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands[2:] == [("b", "release", True)], component.commands
    assert component.charger_control_state == {"a": False}, component.charger_control_state


def test_disconnected_charger_is_left_alone():
    """No car on the cable - nothing to command."""
    component = FakeComponent([FakeCharger("a", connected=False)])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


def test_drift_is_reapplied():
    """A charger changed behind Predbat's back is set again."""
    charger = FakeCharger("a")
    component = FakeComponent([charger], drift_aware=True)
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    charger.charging = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("a", "on", 0)], component.commands
    assert any("re-applying" in line for line in component.logs), component.logs


def test_read_only_releases_once_and_resumes():
    """Read only hands back only chargers Predbat moved, once, then control resumes when it clears."""
    # b has no car to follow, so Predbat never moves it and must not release it either
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    component.args["set_read_only"] = True
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], component.commands
    assert component.charger_control_state == {}, "Released chargers are forgotten"
    component.args["set_read_only"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0), component.commands
    assert any("Read only mode cleared" in line for line in component.logs), component.logs


def test_read_only_comes_from_the_setting_and_axle():
    """Read only is the setting, or Axle's VPP flag - not the base attribute, which reset() leaves True until the first update_pred()."""
    component = FakeComponent([FakeCharger("a")])
    component.base.set_read_only = True
    assert component.charger_control_read_only_now() is False, "a restart must not read as read only"
    component.args["set_read_only"] = True
    assert component.charger_control_read_only_now() is True
    component.args["set_read_only"] = False
    component.base.set_read_only_axle = True
    assert component.charger_control_read_only_now() is True


def test_switch_off_releases_and_persists():
    """Turning the switch off releases, and is saved so a restart keeps it off."""
    storage = FakeStorage()
    component = FakeComponent([FakeCharger("a")], storage=storage)
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_set_enabled(False))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("a", "release", True)], component.commands
    assert storage.saved[("fake", "control_state")] == {"enabled": False, "held": {}}

    restarted = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(restarted.charger_control_load_enabled())
    assert restarted.charger_control_enabled is False, "The off must survive a restart"


def test_storage_failures_fail_soft():
    """A broken store logs a warning and leaves the switch on."""
    component = FakeComponent([FakeCharger("a")], storage=FakeStorage(fail=True))
    run_async(component.charger_control_load_enabled())
    run_async(component.charger_control_save_enabled())
    assert component.charger_control_enabled is True
    assert sum("Warn" in line for line in component.logs) == 2, component.logs


def test_storage_save_returning_false_is_a_failed_save():
    """Storage reports serialisation and I/O failures by returning False, which must be warned about; None is a pass."""
    component = FakeComponent([FakeCharger("a")], storage=FakeStorage())

    async def refused(module, key, value):
        """A save that Storage refuses without raising."""
        return False

    component.storage.save = refused
    run_async(component.charger_control_save_enabled())
    assert sum("Warn" in line for line in component.logs) == 1, component.logs

    for ok in (None, True):
        component = FakeComponent([FakeCharger("a")], storage=FakeStorage())

        async def accepted(module, key, value, ok=ok):
            """A save that goes through, as None from a test double or True from the real Storage."""
            return ok

        component.storage.save = accepted
        run_async(component.charger_control_save_enabled())
        assert not any("Warn" in line for line in component.logs), component.logs


def test_no_switch_without_storage_settings():
    """A component that passes no storage location has no persisted switch."""
    component = FakeComponent([FakeCharger("a")], storage=FakeStorage())
    component.charger_control_setup("Fake", "charger")
    run_async(component.charger_control_save_enabled())
    run_async(component.charger_control_load_enabled())
    assert component.storage.saved == {}


def test_failed_release_is_retried():
    """A release that raises propagates to the component and is tried again next cycle.

    A charger is only forgotten once its release has gone through, so the retry still knows
    which chargers Predbat was holding - and only the one that refused is released again.
    """
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [])
    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))

    real_release = component.charger_control_release_one

    async def fail_on_b(handle, charge):
        """Release a, refuse b."""
        if handle.key == "b":
            raise OSError("refused")
        await real_release(handle, charge)

    component.charger_control_release_one = fail_on_b
    component.args["set_read_only"] = True
    try:
        run_async(component.charger_control_tick(_now()))
        raise AssertionError("The failed release should reach the component")
    except OSError:
        pass
    # The charger that refused stays held, so it is tried again next cycle; the reason is logged only once
    assert set(component.charger_control_state) == {"b"}, component.charger_control_state

    component.charger_control_release_one = real_release
    run_async(component.charger_control_tick(_now()))
    releases = [command for command in component.commands if command[1] == "release"]
    assert releases == [("a", "release", False), ("b", "release", False)], releases
    assert component.charger_control_state == {} and component.charger_control_released is not None
    assert len([line for line in component.logs if "releasing the charger because of" in line]) == 1, component.logs


def test_one_refusing_charger_does_not_block_the_others():
    """A charger that refuses is retried on its own - the others are still driven and released."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [])
    _plan(component, 1, [])
    component.refusing = {"a"}
    try:
        run_async(component.charger_control_tick(_now()))
        raise AssertionError("The refusal should still be raised for the run loop to log")
    except RuntimeError:
        pass
    assert component.commands == [("b", "off", 1)], component.commands

    component.refusing = set()
    run_async(component.charger_control_tick(_now()))
    component.refusing = {"a"}
    component.args["set_read_only"] = True
    try:
        run_async(component.charger_control_tick(_now()))
    except RuntimeError:
        pass
    assert ("b", "release", False) in component.commands, component.commands
    assert list(component.charger_control_state) == ["a"], "Only the refusing charger is still held: {}".format(component.charger_control_state)


def test_inactive_does_nothing():
    """Control that was never enabled neither commands nor releases."""
    component = FakeComponent([FakeCharger("a")])
    component.charger_control_active = False
    _plan(component, 0, [])
    component.args["set_read_only"] = True
    run_async(component.charger_control_tick(_now()))
    component.args["set_read_only"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


class FakeOctopus:
    """The parts of the Octopus component the Octopus rule reads."""

    def __init__(self, configured=True, automatic=True):
        """configured False means discovery has not wired the car slots yet."""
        self.automatic = automatic
        self.intelligent_config_devices = [] if configured else None


class FakeKraken:
    """The part of the Kraken component the Octopus rule reads."""

    def __init__(self, started):
        """started False means its first run has not succeeded yet."""
        self.api_started = started


class FakeComponents:
    """Component registry holding at most an Octopus and a Kraken component."""

    def __init__(self, octopus, kraken=None):
        """Wrap the given components, or None."""
        self.octopus = octopus
        self.kraken = kraken

    def get_component(self, name):
        """Only Octopus and Kraken are known."""
        return {"octopus": self.octopus, "kraken": self.kraken}.get(name)


DISPATCH = "binary_sensor.predbat_octopus_intelligent_dispatch"


def _octopus_component(octopus=None, is_charger=None, control=None, wired=True):
    """A component for car 0's charger with the given Octopus arrangement.

    is_charger is what car 0's dispatch sensor says, None for a sensor that does not say.
    """
    component = FakeComponent([FakeCharger("a")])
    component.charger_control_config = control
    component.base.components = FakeComponents(octopus)
    component.base.car_slot_owner = None
    if wired:
        component.args["octopus_intelligent_slot"] = [DISPATCH]
        component.sensors[DISPATCH] = {} if is_charger is None else {"is_charger": is_charger}
    _plan(component, 0, [])
    return component


def test_parse_control_setting():
    """Control settings arrive unconverted, so quoted and numeric values must still read right."""
    for value, expected in ((None, None), (True, True), (False, False), ("false", False), ("False", False), ("off", False), ("true", True), ("on", True), (0, False), (1, True)):
        assert parse_control_setting(value) is expected, (value, parse_control_setting(value))


def test_octopus_rule_without_octopus_drives():
    """No Octopus Intelligent car at all - Predbat drives the charger."""
    component = _octopus_component(wired=False)
    assert component.charger_control_octopus_drives_charger(0) is False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_octopus_rule_car_integrated_drives():
    """Octopus drives the car, not the charger - Predbat drives the charger to match the dispatches,
    but only with octopus_intelligent_charger_follows_car on."""
    component = _octopus_component(FakeOctopus(), is_charger=False)
    component.args["octopus_intelligent_charger_follows_car"] = True
    assert component.charger_control_octopus_drives_charger(0) is False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_octopus_rule_car_integrated_left_alone_by_default():
    """Octopus drives the car - with octopus_intelligent_charger_follows_car off (the default) the charger
    is left alone, and one Predbat held stopped is released as usual: nobody else drives the charger."""
    component = _octopus_component(FakeOctopus(), wired=False)
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands

    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.sensors[DISPATCH] = {"is_charger": False, "state": "on"}
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], "Released once, then left alone: {}".format(component.commands)
    assert component.charger_control_state == {}
    assert sum("drives car 0 itself" in line and "octopus_intelligent_charger_follows_car" in line for line in component.logs) == 1, component.logs

    # With Octopus Intelligent charging off in Predbat, Predbat plans the car and drives the charger to that plan
    component.args["octopus_intelligent_charging"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0) and len(component.commands) == 3, component.commands
    del component.args["octopus_intelligent_charging"]
    component.charger_control_state = {}

    # Turned on: Predbat drives the charger to the running dispatch
    component.args["octopus_intelligent_charger_follows_car"] = True
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "on", 0), component.commands
    assert any("no longer left to Octopus" in line for line in component.logs), component.logs


def test_octopus_rule_charge_point_hands_off_without_starting():
    """Octopus drives the charger itself - Predbat lets go of a charger it had stopped without
    starting it, and says so once."""
    component = _octopus_component(wired=False)
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands

    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.sensors[DISPATCH] = {"is_charger": True}
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], "A stopped charger is left for Octopus, not started: {}".format(component.commands)
    assert component.charger_control_state == {}
    assert sum("leaving it to Octopus" in line for line in component.logs) == 1, component.logs

    # Octopus Intelligent turned off in Predbat only changes Predbat's planning - Octopus still
    # drives the charger, so Predbat still leaves it alone rather than fight
    component.args["octopus_intelligent_charging"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands

    # The charger stops being the Octopus device, and the user has Predbat follow the car - Predbat takes it back
    component.args["octopus_intelligent_charger_follows_car"] = True
    component.sensors[DISPATCH] = {"is_charger": False}
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0) and len(component.commands) == 2, component.commands
    assert any("no longer left to Octopus" in line for line in component.logs), component.logs


def test_octopus_rule_charge_point_releases_a_running_charger():
    """A charger Predbat had running is released as usual when Octopus takes it over."""
    component = _octopus_component(wired=False)
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0)], component.commands

    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.sensors[DISPATCH] = {"is_charger": True}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("a", "release", True)], component.commands


def test_octopus_rule_car_integrated_follows_the_dispatch_sensor():
    """Octopus drives the car - the charger runs while a dispatch is on, even before the plan shows it."""
    component = _octopus_component(FakeOctopus(), is_charger=False)
    component.args["octopus_intelligent_charger_follows_car"] = True
    component.sensors[DISPATCH]["state"] = "on"
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0)], component.commands

    component.sensors[DISPATCH]["state"] = "off"
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0), component.commands

    # With octopus_intelligent_charging off Predbat follows only its own plan
    component.args["octopus_intelligent_charging"] = False
    component.sensors[DISPATCH]["state"] = "on"
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0) and len(component.commands) == 2, component.commands


def test_dispatch_times_judged_against_the_clock():
    """The dispatch times on the sensor decide, not its on/off state, which lags the end of a
    dispatch by up to a refresh. Octopus and Kraken write the times differently."""
    component = _octopus_component(FakeOctopus(), is_charger=False)
    now = _now()  # 01:30 London, 00:30 UTC
    component.sensors[DISPATCH]["state"] = "on"
    # Octopus format - ended at 00:30 UTC, so the stale "on" must not keep the charger running
    component.sensors[DISPATCH]["completed_dispatches"] = [{"start": "2026-06-01T00:00:00+0000", "end": "2026-06-01T00:30:00+0000"}]
    assert component.charger_control_dispatch_active(0, now) is False
    # Kraken format - running now
    component.sensors[DISPATCH]["planned_dispatches"] = [{"start": "2026-06-01T00:15:00Z", "end": "2026-06-01T01:00:00Z"}]
    assert component.charger_control_dispatch_active(0, now) is True
    # A sensor with no dispatch times falls back to its state
    component.sensors[DISPATCH] = {"is_charger": False, "state": "on"}
    assert component.charger_control_dispatch_active(0, now) is True
    assert parse_dispatch_time("not a time") is None and parse_dispatch_time(None) is None
    # No offset: read as UTC rather than raising when compared with the clock
    component.sensors[DISPATCH] = {"is_charger": False, "state": "off", "planned_dispatches": [{"start": "2026-06-01T00:15:00", "end": "2026-06-01T01:00:00"}]}
    assert component.charger_control_dispatch_active(0, now) is True


def test_smart_control_off_ignores_planned_dispatches():
    """While Octopus Smart Control is off the dispatch sensor keeps the plan Octopus made before, but
    nothing will act on it (#5339), so the charger does not follow it - a manual bump charge included."""
    component = _octopus_component(FakeOctopus(), is_charger=False)
    component.args["octopus_intelligent_charger_follows_car"] = True
    now = _now()  # 01:30 London, 00:30 UTC
    smart = {"start": "2026-06-01T00:15:00+0000", "end": "2026-06-01T01:00:00+0000", "source": "smart-charge"}
    component.sensors[DISPATCH]["state"] = "on"
    component.sensors[DISPATCH]["planned_dispatches"] = [smart]
    assert component.charger_control_dispatch_active(0, now) is True
    component.base.smart_control_off[0] = True
    assert component.charger_control_dispatch_active(0, now) is False
    run_async(component.charger_control_tick(now))
    assert component.commands == [("a", "off", 0)], component.commands
    # The sensor's state reflects the ignored plan too, so it is not fallen back on
    component.sensors[DISPATCH]["planned_dispatches"] = []
    assert component.charger_control_dispatch_active(0, now) is False
    # Octopus dispatches nothing to a suspended device, a bump charge included
    component.sensors[DISPATCH]["planned_dispatches"] = [dict(smart, source="bump-charge")]
    assert component.charger_control_dispatch_active(0, now) is False
    # Another car's switch does not count
    component.base.smart_control_off = {1: True}
    component.sensors[DISPATCH]["planned_dispatches"] = [smart]
    assert component.charger_control_dispatch_active(0, now) is True


PLANNED = "binary_sensor.car_planned_dispatches"


def test_smart_control_off_keeps_the_planned_slot_sensor_plan():
    """While Smart Control is off the dispatches from octopus_intelligent_planned_slot are the charger's own
    schedule, which still runs, so the charger follows them as the car's plan does (Fetch.smart_control_off_slots())."""
    component = _octopus_component(control=True)
    now = _now()  # 01:30 London, 00:30 UTC
    running = {"start": "2026-06-01T00:15:00+00:00", "end": "2026-06-01T01:00:00+00:00"}
    component.args["octopus_intelligent_planned_slot"] = [PLANNED]
    component.sensors[PLANNED] = {"state": "on", "planned_dispatches": [running]}
    component.base.smart_control_off[0] = True
    assert component.charger_control_dispatch_active(0, now) is True
    # Without the planned sensor the slot sensor's plan, which Octopus will not act on, is still dropped
    del component.args["octopus_intelligent_planned_slot"]
    component.sensors[DISPATCH]["planned_dispatches"] = [running]
    assert component.charger_control_dispatch_active(0, now) is False


def test_planned_slot_sensor_replaces_the_slot_sensor_plan():
    """With octopus_intelligent_planned_slot set, its dispatches are the plan the charger follows, as they are
    for the car's plan, so a dispatch it leaves out does not run the charger from the slot sensor."""
    # The charger whose Octopus arrangement cannot be told, with control set to true
    component = _octopus_component(control=True)
    running = [{"start": "2026-06-01T00:00:00+00:00", "end": "2026-06-01T01:00:00+00:00"}]
    component.sensors[DISPATCH].update({"state": "on", "planned_dispatches": running})
    component.args["octopus_intelligent_planned_slot"] = [PLANNED]
    component.sensors[PLANNED] = {"state": "on", "planned_dispatches": []}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands

    # Nothing on either sensor: the slot sensor's state does not stand in for the planned sensor's empty plan
    component.sensors[DISPATCH]["planned_dispatches"] = []
    assert component.charger_control_dispatch_active(0, _now()) is False

    # The planned sensor keeps the dispatch, and the charger runs before the plan shows it
    component.sensors[PLANNED]["planned_dispatches"] = running
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "on", 0)], component.commands

    # One the planned sensor has seen finish counts too, as it does for the car's plan
    component.sensors[PLANNED] = {"state": "off", "planned_dispatches": [], "completed_dispatches": running}
    assert component.charger_control_dispatch_active(0, _now()) is True

    # Naming the slot sensor itself, or a regex that matched nothing, leaves the slot sensor as the plan
    component.sensors[DISPATCH]["planned_dispatches"] = running
    component.sensors[PLANNED] = {"state": "off", "planned_dispatches": []}
    for planned in (DISPATCH, [DISPATCH], ["re:(binary_sensor.nothing)"], [None]):
        component.args["octopus_intelligent_planned_slot"] = planned
        assert component.charger_control_dispatch_active(0, _now()) is True, planned

    # The car plan does not read the planned sensor while an action config supplies the slots, so neither does the charger
    component.args["octopus_intelligent_planned_slot"] = [PLANNED]
    component.args["octopus_intelligent_slot_action_config"] = {"device_id": "x"}
    assert component.charger_control_dispatch_active(0, _now()) is True


def test_planned_slot_sensor_camel_case_attributes_are_read():
    """A planned sensor publishing plannedDispatches / completedDispatches is read as the fetcher reads it, so removing the
    state fallback does not leave its dispatches unseen and the charger held off while Octopus runs a dispatch."""
    component = _octopus_component(control=True)
    running = [{"start": "2026-06-01T00:00:00+00:00", "end": "2026-06-01T01:00:00+00:00"}]
    component.args["octopus_intelligent_planned_slot"] = [PLANNED]
    component.sensors[DISPATCH].update({"state": "off", "planned_dispatches": []})

    # plannedDispatches alone
    component.sensors[PLANNED] = {"state": "off", "plannedDispatches": running}
    assert component.charger_control_dispatch_active(0, _now()) is True

    # completedDispatches alone
    component.sensors[PLANNED] = {"state": "off", "completedDispatches": running}
    assert component.charger_control_dispatch_active(0, _now()) is True

    # An explicit empty snake_case list wins over the other spelling, as it does for the car's plan
    component.sensors[PLANNED] = {"state": "off", "planned_dispatches": [], "plannedDispatches": running}
    assert component.charger_control_dispatch_active(0, _now()) is False

    # Smart Control off keeps the planned sensor's camelCase dispatches as the charger's own schedule, as it does the snake_case list
    component.base.smart_control_off[0] = True
    component.sensors[PLANNED] = {"state": "off", "plannedDispatches": [dict(running[0], source="smart-charge")]}
    assert component.charger_control_dispatch_active(0, _now()) is True


def test_octopus_charger_filtered_through_a_planned_sensor():
    """Octopus drives the charger, but with control: true and octopus_intelligent_planned_slot set Predbat
    stops it outside the dispatches the planned sensor keeps."""
    running = [{"start": "2026-06-01T00:00:00+00:00", "end": "2026-06-01T01:00:00+00:00"}]
    component = _octopus_component(FakeOctopus(), is_charger=True, control=True)
    component.sensors[DISPATCH].update({"state": "on", "planned_dispatches": running})

    # No planned sensor: left to Octopus, control: true or not
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands
    assert any("leaving it to Octopus" in line for line in component.logs), component.logs

    # The planned sensor has left the running dispatch out, so Predbat stops the charger
    component.args["octopus_intelligent_planned_slot"] = PLANNED
    component.sensors[PLANNED] = {"state": "on", "planned_dispatches": []}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    assert any("no longer left to Octopus" in line for line in component.logs), component.logs
    component.sensors[PLANNED]["planned_dispatches"] = running
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "on", 0)], component.commands

    # Control back to unset: handed back to Octopus as usual
    component.charger_control_config = None
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "release", True) and component.charger_control_state == {}, component.commands

    # Car 0's slots claimed by the Ohme stay the Ohme's
    component = _octopus_component(control=True)
    component.base.car_slot_owner = "ohme"
    component.args["octopus_intelligent_planned_slot"] = PLANNED
    component.sensors[PLANNED] = {"state": "on", "planned_dispatches": []}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


def test_dispatches_the_planned_sensor_drops_get_the_day_rate(my_predbat):
    """A raw dispatch the planned sensor drops is one the filtered charger never runs in, so its minutes go back to
    the day rate, from the current half hour unless the car, or another filtered car whose dropped dispatch covers it, has drawn in it. The fixed window, a dispatch the
    planned sensor keeps and a car that is not filtered are unchanged."""
    saved = {
        name: getattr(my_predbat, name)
        for name in (
            "components",
            "minutes_now",
            "num_cars",
            "octopus_slots",
            "octopus_slots_raw_planned",
            "octopus_intelligent_charging",
            "octopus_slots_held",
            "octopus_slots_held_charged",
            "octopus_drawn_seen",
            "octopus_car_charging_reading",
            "dynamic_load_car_sensors",
            "car_charging_now_reading",
            "now_utc_real",
            "octopus_slots_planned",
            "car_charging_now",
            "octopus_intelligent_consider_full",
            "car_charging_slots",
            "dispatch_billing_window",
            "io_adjusted",
            "octopus_surplus",
            "octopus_surplus_period",
            "octopus_surplus_skipped",
            "rate_max_base",
        )
    }

    def dispatch(start_hour, end_hour):
        """A raw dispatch from start_hour to end_hour today."""
        start = my_predbat.midnight_utc + datetime.timedelta(hours=start_hour)
        end = my_predbat.midnight_utc + datetime.timedelta(hours=end_hour)
        return {"start": start.strftime("%Y-%m-%dT%H:%M:%S%z"), "end": end.strftime("%Y-%m-%dT%H:%M:%S%z"), "charge_in_kwh": 5.0, "source": "smart-charge", "location": "AT_HOME"}

    def skipped(component, raw, kept, minutes_now=10 * 60, drew=False):
        """The minutes octopus_surplus_minutes() strips with the charger under component, and the rates it leaves."""
        my_predbat.components.components = {"fake": component}
        my_predbat.minutes_now = minutes_now
        my_predbat.octopus_slots = [kept]
        my_predbat.octopus_slots_raw_planned = {0: raw}
        my_predbat.car_charging_now = [drew]
        return my_predbat.octopus_surplus_minutes()

    try:
        my_predbat.components = type("Components", (), {})()
        my_predbat.num_cars = 1
        my_predbat.octopus_slots_held = {}
        my_predbat.octopus_intelligent_consider_full = False
        my_predbat.octopus_intelligent_charging = True
        my_predbat.dispatch_billing_window = lambda: False
        component = _octopus_component(FakeOctopus(), is_charger=True, control=True)
        component.args["octopus_intelligent_planned_slot"] = PLANNED
        kept = dispatch(12, 13)
        dropped = dispatch(14, 15)
        raw = [kept, dropped]

        # In the future: the dropped dispatch is stripped, the kept one is not
        assert skipped(component, raw, [kept]) == set(range(14 * 60, 15 * 60))

        # With octopus_intelligent_consider_full on, the dropped dispatch still reaches the result, only through the skipped minutes:
        # the kept dispatch is one the car's own slot uses, so only the dropped one is in it
        my_predbat.octopus_intelligent_consider_full = True
        my_predbat.car_charging_slots = [[{"start": 12 * 60, "end": 13 * 60, "kwh": 5.0, "octopus": True}]]
        surplus = skipped(component, raw, [kept])
        assert set(range(14 * 60, 15 * 60)) <= surplus, surplus
        assert surplus.isdisjoint(range(12 * 60, 13 * 60)), surplus
        my_predbat.octopus_intelligent_consider_full = False

        # The current half hour with no draw is stripped too, and with a draw it keeps the dispatch rate
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == set(range(14 * 60, 15 * 60))
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10, drew=True) == set(range(14 * 60 + 30, 15 * 60))
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_slots_held = {0: {my_predbat.midnight_utc + datetime.timedelta(hours=14): "smart-charge"}}
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == set(range(14 * 60 + 30, 15 * 60))
        my_predbat.octopus_slots_held = {}
        my_predbat.octopus_drawn_seen = {}

        # A draw that has stopped keeps the half hour at the dispatch rate for the rest of that half hour, from any of the evidence
        # the module trusts, and no later: the half hour after it is judged again
        my_predbat.octopus_drawn_seen = {}
        stripped_now = set(range(14 * 60, 15 * 60))
        kept_now = set(range(14 * 60 + 30, 15 * 60))
        my_predbat.octopus_slots_held_charged = {}
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == stripped_now
        my_predbat.octopus_slots_held_charged = {0: {my_predbat.midnight_utc + datetime.timedelta(hours=14)}}
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == kept_now
        my_predbat.octopus_slots_held_charged = {}
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == kept_now, "the sighting stays once the evidence is gone"
        my_predbat.octopus_drawn_seen = {}
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == stripped_now
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 10) == kept_now
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 20) == kept_now, "seen charging earlier in the half hour"
        assert skipped(component, [dispatch(15, 16)], [], minutes_now=15 * 60 + 10) == set(range(15 * 60, 16 * 60)), "a sighting in the half hour before does not carry over"
        my_predbat.octopus_drawn_seen = {}

        # The cycle's held update sees a draw in a dispatch the planned sensor dropped, which no held half hour records
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        my_predbat.octopus_slots_planned = {}
        my_predbat.minutes_now = 14 * 60 + 10
        my_predbat.octopus_held_update()
        assert my_predbat.octopus_drawn_seen == {0: my_predbat.midnight_utc + datetime.timedelta(hours=14)}, my_predbat.octopus_drawn_seen
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        assert skipped(component, raw, [kept], minutes_now=14 * 60 + 25) == kept_now
        my_predbat.octopus_drawn_seen = {}

        # A car that has only just stopped at the boundary of a held dispatch still reads as charging for a few seconds: not a draw in the new half hour
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        my_predbat.octopus_slots_held = {0: {my_predbat.midnight_utc + datetime.timedelta(hours=13, minutes=30): "smart-charge"}}
        my_predbat.now_utc_real = my_predbat.midnight_utc + datetime.timedelta(hours=14, seconds=5)
        assert skipped(component, raw, [kept], minutes_now=14 * 60) == stripped_now
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        my_predbat.octopus_slots_held = {}
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        my_predbat.octopus_slots_held = {0: {my_predbat.midnight_utc + datetime.timedelta(hours=13, minutes=30): "smart-charge"}}
        my_predbat.octopus_slots_planned = {}
        my_predbat.octopus_held_save = lambda: None
        my_predbat.octopus_held_update(my_predbat.now_utc_real)
        del my_predbat.octopus_held_save
        assert my_predbat.octopus_drawn_seen == {}, my_predbat.octopus_drawn_seen
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        my_predbat.octopus_slots_held = {}
        my_predbat.octopus_drawn_seen = {}

        # Two cars: car 1 charging on its own plan in car 0's dropped dispatch is not car 0 drawing, by either path that records a draw.
        # The any-car reading still says charging, as the dispatch's car may be on the other charger
        my_predbat.octopus_car_charging_reading = saved["octopus_car_charging_reading"]
        my_predbat.dynamic_load_car_sensors = {0: "sensor.car0", 1: "sensor.car1"}
        my_predbat.car_charging_now_reading = lambda car_n: car_n == 1
        my_predbat.num_cars = 2
        my_predbat.car_charging_now = [False, True]
        my_predbat.octopus_slots = [[kept], []]
        my_predbat.octopus_slots_raw_planned = {0: raw}
        my_predbat.octopus_slots_planned = {}
        my_predbat.minutes_now = 14 * 60 + 10
        assert my_predbat.octopus_car_charging_reading(0, 14 * 60) is True
        assert my_predbat.octopus_car_charging_reading(0, 14 * 60, any_car=False) is False
        assert my_predbat.octopus_surplus_minutes() == stripped_now
        my_predbat.octopus_held_update()
        assert my_predbat.octopus_drawn_seen.get(0) is None, my_predbat.octopus_drawn_seen
        assert my_predbat.octopus_surplus_minutes() == stripped_now
        my_predbat.car_charging_now_reading = lambda car_n: True
        assert my_predbat.octopus_surplus_minutes() == kept_now, "car 0 drawing itself keeps the dispatch rate"
        my_predbat.octopus_drawn_seen = {}
        my_predbat.car_charging_now = [True, True]
        assert my_predbat.octopus_surplus_minutes() == kept_now
        my_predbat.octopus_drawn_seen = {}
        my_predbat.num_cars = 1
        my_predbat.dynamic_load_car_sensors = saved["dynamic_load_car_sensors"]
        my_predbat.car_charging_now_reading = saved["car_charging_now_reading"]
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None

        # The fixed 23:30-05:30 window stays cheap by tariff
        assert skipped(component, [dispatch(23, 24)], []) == set(range(23 * 60, 23 * 60 + 30))

        # The feed's rate is put back on the stripped minutes only
        my_predbat.octopus_surplus = skipped(component, raw, [kept])
        my_predbat.rate_max_base = 30.0
        my_predbat.io_adjusted = {minute: True for minute in range(12 * 60, 15 * 60)}
        rates = my_predbat.dynamic_load_car_strip_feed_rates({minute: 5.0 for minute in range(12 * 60, 15 * 60)})
        assert {rates[minute] for minute in range(12 * 60, 13 * 60)} == {5.0} and {rates[minute] for minute in range(14 * 60, 15 * 60)} == {30.0}, rates

        # An entry on the slot sensor's list that cannot be read is passed over, not an error that ends the update cycle
        for bad in ("junk", {"end": "2026-06-01T01:00:00+00:00"}, dict(dropped, start="not a time")):
            assert skipped(component, [bad, dropped], [kept]) == set(range(14 * 60, 15 * 60)), bad

        # The previous cycle's surplus differs only in the current half hour: not a change, as nothing there can change
        # the plan. A change from the next half hour on is one
        my_predbat.minutes_now = 14 * 60 + 10
        my_predbat.octopus_surplus = set(range(14 * 60, 15 * 60))
        assert my_predbat.octopus_surplus_changed(set(range(14 * 60 + 30, 15 * 60))) is False
        assert my_predbat.octopus_surplus_changed(set(range(14 * 60, 14 * 60 + 30))) is True
        assert my_predbat.octopus_surplus_changed(set()) is True

        # A draw seen later in the half hour puts the current half hour's dispatch rate back, which is a change to replan on
        # when the previous cycle was in the same half hour, and not when it was in the one before
        my_predbat.octopus_surplus = kept_now
        my_predbat.octopus_surplus_skipped = kept_now
        assert my_predbat.octopus_surplus_changed(stripped_now, 14 * 60, stripped_now) is True
        assert my_predbat.octopus_surplus_changed(stripped_now, 13 * 60 + 30, stripped_now) is True, "the half hour before is compared from the current half hour"
        assert my_predbat.octopus_surplus_changed(stripped_now, 13 * 60, stripped_now) is False, "two half hours back is not"
        assert my_predbat.octopus_surplus_changed(stripped_now) is False
        assert my_predbat.octopus_surplus_changed(kept_now, 14 * 60, kept_now) is False

        # Through the cycle's own refresh: a draw seen after the first cycle of the half hour is a change once, then holds
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_surplus = set()
        my_predbat.octopus_surplus_period = None
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        my_predbat.components.components = {"fake": component}
        my_predbat.octopus_slots = [[kept]]
        my_predbat.octopus_slots_raw_planned = {0: raw}
        my_predbat.car_charging_now = [False]
        my_predbat.minutes_now = 14 * 60 + 5
        my_predbat.octopus_surplus_refresh()
        assert my_predbat.octopus_surplus == stripped_now
        my_predbat.minutes_now = 14 * 60 + 10
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        assert my_predbat.octopus_surplus_refresh() is True
        assert my_predbat.octopus_surplus == kept_now
        my_predbat.minutes_now = 14 * 60 + 15
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        assert my_predbat.octopus_surplus_refresh() is False
        assert my_predbat.octopus_surplus == kept_now

        # Stripped at 13:55 from the half hour about to start, then Octopus starts the charger at 14:00 and the draw is seen: the comparison
        # from 14:30 sees no change, the skipped minutes from 14:00 do
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_surplus = set()
        my_predbat.octopus_surplus_skipped = set()
        my_predbat.octopus_surplus_period = None
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None
        my_predbat.minutes_now = 13 * 60 + 55
        my_predbat.octopus_surplus_refresh()
        assert my_predbat.octopus_surplus == stripped_now
        my_predbat.minutes_now = 14 * 60 + 1
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: True
        assert my_predbat.octopus_surplus_refresh() is True
        assert my_predbat.octopus_surplus == kept_now
        my_predbat.minutes_now = 14 * 60 + 6
        assert my_predbat.octopus_surplus_refresh() is False
        my_predbat.octopus_drawn_seen = {}
        my_predbat.octopus_car_charging_reading = lambda car_n, period_minute, load=True, any_car=True: None

        # A charger released (read only mode) is not driven, so its dispatches keep the dispatch rate
        component.charger_control_released = "Read only mode"
        assert skipped(component, raw, [kept]) == set()
        component.charger_control_released = None
        assert skipped(component, raw, [kept]) == set(range(14 * 60, 15 * 60))

        # Only the cars the component drives are filtered, not every car up to its car count: one charger, two cars
        second_dispatch = "binary_sensor.car_two_dispatch"
        second_planned = "binary_sensor.car_two_planned"
        one_charger = _octopus_component(FakeOctopus(), is_charger=True, control=True)
        one_charger.base.num_cars = 2
        one_charger.args["octopus_intelligent_slot"] = [DISPATCH, second_dispatch]
        one_charger.args["octopus_intelligent_planned_slot"] = [PLANNED, second_planned]
        one_charger.args["num_cars"] = 2
        my_predbat.num_cars = 2
        my_predbat.car_charging_now = [False, False]
        my_predbat.components.components = {"fake": one_charger}
        my_predbat.octopus_slots = [[kept], []]

        def skipped_two(raw_car_0, raw_car_1):
            """The skipped minutes with each car's own planned dispatches."""
            my_predbat.octopus_slots_raw_planned = {0: raw_car_0, 1: raw_car_1}
            return my_predbat.octopus_skipped_dispatch_minutes()

        # A: the charger is car 0's, car 1 is on a charger Predbat does not drive, so its dispatches keep the dispatch rate
        assert one_charger.charger_control_filters_dispatches(1) is True
        assert skipped_two([], raw) == set()
        assert skipped_two(raw, []) == set(range(14 * 60, 15 * 60))

        # Both cars on a charger Predbat drives, each with the dropped dispatch over 14:00-15:00: Octopus bills the half hour off-peak whole
        # once either car has drawn in it, so the other car's undrawn dispatch does not keep it at the day rate. Per car, not on the union
        both = [(0, "a", None), (1, "b", None)]
        one_charger.charger_control_assignments = lambda: both
        one_charger.charger_control_filters_dispatches = lambda car_n: True
        saved_drawn = my_predbat.octopus_period_drawn
        saved_minutes_now = my_predbat.minutes_now
        my_predbat.minutes_now = 14 * 60 + 10
        whole_hour = set(range(14 * 60, 15 * 60))
        second_half = set(range(14 * 60 + 30, 15 * 60))
        for drawn_cars, expected in (((), whole_hour), ((0,), second_half), ((1,), second_half), ((0, 1), second_half)):
            my_predbat.octopus_period_drawn = lambda car_n, drawn_cars=drawn_cars: car_n in drawn_cars
            assert skipped_two(raw, raw) == expected, drawn_cars

        # The cycle's change detection sees the second car draw later in the half hour: the plan is replanned once, then holds
        my_predbat.octopus_slots_raw_planned = {0: raw, 1: raw}
        my_predbat.octopus_surplus = set()
        my_predbat.octopus_surplus_skipped = set()
        my_predbat.octopus_surplus_period = None
        my_predbat.minutes_now = 14 * 60 + 5
        my_predbat.octopus_period_drawn = lambda car_n: False
        my_predbat.octopus_surplus_refresh()
        assert my_predbat.octopus_surplus == whole_hour
        my_predbat.minutes_now = 14 * 60 + 10
        my_predbat.octopus_period_drawn = lambda car_n: car_n == 1
        assert my_predbat.octopus_surplus_refresh() is True
        assert my_predbat.octopus_surplus == second_half
        my_predbat.minutes_now = 14 * 60 + 15
        assert my_predbat.octopus_surplus_refresh() is False
        my_predbat.octopus_period_drawn = saved_drawn
        my_predbat.minutes_now = saved_minutes_now
        del one_charger.charger_control_assignments, one_charger.charger_control_filters_dispatches
        my_predbat.octopus_surplus = set()
        my_predbat.octopus_surplus_skipped = set()
        my_predbat.octopus_surplus_period = None

        # B: the charger has been told it is car 1's, while the component counts one car
        one_charger.charger_control_discovery = True
        one_charger.charger_control_car_count = lambda: 1
        one_charger.cars = {"a": (1, 0)}
        assert skipped_two([], raw) == set(range(14 * 60, 15 * 60))
        assert skipped_two(raw, []) == set()
        my_predbat.num_cars = 1
        my_predbat.car_charging_now = [False]
        my_predbat.octopus_slots = [[kept]]
        my_predbat.components.components = {"fake": component}

        # Not filtered: control off, or no planned sensor
        component.charger_control_config = False
        assert skipped(component, raw, [kept]) == set()
        component.charger_control_config = True
        del component.args["octopus_intelligent_planned_slot"]
        assert skipped(component, raw, [kept]) == set()
        component.args["octopus_intelligent_planned_slot"] = PLANNED

        # With Predbat's Octopus Intelligent charging off its charger may run in the dropped dispatch, so it keeps the dispatch rate
        my_predbat.octopus_intelligent_charging = False
        assert skipped(component, raw, [kept]) == set()
        my_predbat.octopus_intelligent_charging = True

        # Octopus drives the car and the charger follows the car: Predbat drives the charger to the planned sensor, with no control setting
        follows = _octopus_component(FakeOctopus(), is_charger=False)
        follows.args["octopus_intelligent_planned_slot"] = PLANNED
        assert skipped(follows, raw, [kept]) == set()
        follows.args["octopus_intelligent_charger_follows_car"] = True
        assert skipped(follows, raw, [kept]) == set(range(14 * 60, 15 * 60))

        # Predbat cannot tell which device Octopus drives and control: true says the charger is not it
        untold = _octopus_component(FakeOctopus(), control=True)
        untold.args["octopus_intelligent_planned_slot"] = PLANNED
        assert skipped(untold, raw, [kept]) == set(range(14 * 60, 15 * 60))
        untold.charger_control_config = None
        assert skipped(untold, raw, [kept]) == set()
    finally:
        for name, value in saved.items():
            setattr(my_predbat, name, value)


def test_charger_filters_dispatches_wherever_predbat_drives_it():
    """Predbat stops a charger outside the planned sensor's dispatches wherever it drives the charger, not only for control: true
    on a charger Octopus drives: also with Octopus driving the car and the charger following it, and with the arrangement unknown
    and control: true. Where Octopus drives the car and the charger is left alone, or control is off, it does not."""
    running = [{"start": "2026-06-01T00:00:00+00:00", "end": "2026-06-01T01:00:00+00:00"}]

    def filters(is_charger, control, follows=None, charging=None, planned=True, slot=True):
        """What charger_control_filters_dispatches() says for the arrangement."""
        component = _octopus_component(FakeOctopus(), is_charger=is_charger, control=control, wired=slot)
        if planned:
            component.args["octopus_intelligent_planned_slot"] = PLANNED
        if follows is not None:
            component.args["octopus_intelligent_charger_follows_car"] = follows
        if charging is not None:
            component.args["octopus_intelligent_charging"] = charging
        return component.charger_control_filters_dispatches(0)

    # Octopus drives the charger: only with control: true
    assert filters(True, True) is True
    assert filters(True, None) is False
    assert filters(True, False) is False
    # Octopus drives the car: left alone by default, driven when the charger follows the car or Predbat's charging is off, whatever the control setting
    assert filters(False, None) is False
    assert filters(False, True) is False
    assert filters(False, None, follows=True) is True
    assert filters(False, True, follows=True) is True
    assert filters(False, None, charging=False) is True
    # Predbat cannot tell: only with control: true
    assert filters(None, True) is True
    assert filters(None, None) is False
    # Nothing to filter without a planned sensor or a dispatch sensor
    assert filters(True, True, planned=False) is False
    assert filters(False, None, follows=True, planned=False) is False
    assert filters(False, None, follows=True, slot=False) is False

    # The follows_car charger is stopped outside the planned sensor's dispatches and run inside them
    component = _octopus_component(FakeOctopus(), is_charger=False)
    component.args["octopus_intelligent_charger_follows_car"] = True
    component.args["octopus_intelligent_planned_slot"] = PLANNED
    component.sensors[DISPATCH].update({"state": "on", "planned_dispatches": running})
    component.sensors[PLANNED] = {"state": "on", "planned_dispatches": []}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    component.sensors[PLANNED]["planned_dispatches"] = running
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "on", 0)], component.commands

    # Car 0's slots claimed by the Ohme stay the Ohme's, follows_car or not
    component = _octopus_component(FakeOctopus(), is_charger=False)
    component.base.car_slot_owner = "ohme"
    component.args["octopus_intelligent_charger_follows_car"] = True
    component.args["octopus_intelligent_planned_slot"] = PLANNED
    assert component.charger_control_filters_dispatches(0) is False


class _RuleBase(FakeBase):
    """A base whose planned sensor rule is the fetcher's own, as PredBat's is."""

    car_planned_slot_entity = Fetch.car_planned_slot_entity

    def __init__(self, args):
        """Share the component's args."""
        super().__init__()
        self.args = args

    def get_arg(self, name, default=None, **kwargs):
        """Config args, as ComponentBase.get_arg."""
        return self.args.get(name, default)


class _SharedRuleComponent(FakeComponent):
    """A charger component reaching the planned sensor rule through ComponentBase, as the real ones do."""

    car_planned_slot_entity = ComponentBase.car_planned_slot_entity


def test_planned_sensor_rule_is_the_car_plans():
    """The charger and the car's plan pick the planned sensor through one rule, the fetcher's, so a change to it
    cannot leave the charger on a different dispatch list from the plan's."""
    component = _SharedRuleComponent([FakeCharger("a")])
    component.base = _RuleBase(component.args)
    cases = [
        ({}, None),
        ({"octopus_intelligent_planned_slot": PLANNED}, PLANNED),
        ({"octopus_intelligent_planned_slot": [PLANNED]}, PLANNED),
        ({"octopus_intelligent_planned_slot": []}, None),
        ({"octopus_intelligent_planned_slot": [None]}, None),
        ({"octopus_intelligent_planned_slot": ["re:binary_sensor.nothing_.*"]}, None),
        ({"octopus_intelligent_planned_slot": [DISPATCH]}, None),
        ({"octopus_intelligent_planned_slot": [PLANNED], "octopus_intelligent_slot_action_config": {"device_id": "x"}}, None),
    ]
    for args, expected in cases:
        component.args.clear()
        component.args.update(args)
        assert component.car_planned_slot_entity(0, DISPATCH) == expected, (args, expected)
        assert Fetch.car_planned_slot_entity(component, 0, DISPATCH) == expected, (args, expected)
        # Car 1 has no entry in any of these
        assert component.car_planned_slot_entity(1, DISPATCH) is None, args

    # The charger asks the base, so a change to the rule there is the charger's change too
    component.args.clear()
    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.args["octopus_intelligent_planned_slot"] = [PLANNED]
    component.sensors[DISPATCH] = {"state": "off", "planned_dispatches": []}
    component.sensors["sensor.from_the_base"] = {"state": "off", "planned_dispatches": [{"start": "2026-06-01T00:00:00+00:00", "end": "2026-06-01T01:00:00+00:00"}]}
    assert component.charger_control_dispatch_active(0, _now()) is False
    component.base.car_planned_slot_entity = lambda car_n, slot: "sensor.from_the_base"
    assert component.charger_control_dispatch_active(0, _now()) is True


def test_is_charger_that_has_lost_its_value_is_not_a_no():
    """A dispatch sensor reporting is_charger as unknown or unavailable is cannot tell, not 'not the charger'."""
    for lost in ("unknown", "unavailable", "none", ""):
        component = _octopus_component(FakeOctopus(), is_charger=lost)
        assert component.charger_control_octopus_drives_charger(0) is None, lost


def test_guest_switch_toggle():
    """A toggle flips guest charging rather than turning it off."""
    component = FakeComponent([FakeCharger("a")])
    component.charger_control_switch_prefix = "fake"
    run_async(component.charger_control_guest_event("switch.predbat_fake_guest_charging", "toggle"))
    assert component.charger_control_guest is True
    run_async(component.charger_control_guest_event("switch.predbat_fake_guest_charging", "toggle"))
    assert component.charger_control_guest is False


def test_octopus_rule_explicit_true_never_overrides_a_charge_point():
    """control: true does not make Predbat fight Octopus for a charger Octopus is known to drive."""
    component = _octopus_component(FakeOctopus(), is_charger=True, control=True)
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


def test_octopus_rule_unknown_hands_off_unless_told():
    """A dispatch sensor that does not say (the Octopus Energy integration) - hands off unless control: true."""
    component = _octopus_component(None)
    assert component.charger_control_octopus_drives_charger(0) is None
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands
    warnings = [line for line in component.logs if line.startswith("Warn") and "cannot tell" in line]
    assert len(warnings) == 1, component.logs
    assert not any("leaving it to Octopus" in line for line in component.logs), component.logs
    run_async(component.charger_control_tick(_now()))
    assert sum(line.startswith("Warn") for line in component.logs) == 1, "Warned once, not every cycle: {}".format(component.logs)

    named = _octopus_component(None)
    named.charger_control_setting = "ge_cloud_evc_control"
    run_async(named.charger_control_tick(_now()))
    assert any("Set ge_cloud_evc_control: true" in line for line in named.logs), named.logs

    told = _octopus_component(None, control=True)
    run_async(told.charger_control_tick(_now()))
    assert told.commands == [("a", "off", 0)], told.commands


def test_octopus_rule_waits_for_octopus_discovery():
    """The Octopus component has not wired its devices yet - nothing is commanded until it has."""
    component = _octopus_component(FakeOctopus(configured=False), wired=False)
    assert component.charger_control_octopus_drives_charger(0) is None
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands
    assert any("waiting for the Octopus or Kraken component" in line for line in component.logs), component.logs
    assert not any(line.startswith("Warn") for line in component.logs), "Waiting for discovery is not worth a warning: {}".format(component.logs)

    # Discovery found no Intelligent devices - there is nothing for Octopus to drive
    component.base.components = FakeComponents(FakeOctopus())
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_octopus_rule_waits_for_kraken():
    """Kraken wires its slots in its first successful run - until then nothing is commanded."""
    component = _octopus_component(None, wired=False)
    component.base.components = FakeComponents(None, FakeKraken(started=False))
    assert component.charger_control_octopus_drives_charger(0) is None
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands

    component.base.components = FakeComponents(None, FakeKraken(started=True))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], "Kraken started and wired nothing for this car: {}".format(component.commands)


def test_octopus_rule_discovery_wait_is_bounded():
    """A Kraken component whose first run never succeeds (a failed login, say) is not waited on for good:
    once the wait is over Predbat cannot tell, warns, and hands back a charger it holds - never driving it,
    as Kraken may be the one driving it."""
    component = _octopus_component(wired=False)
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands

    # Kraken restarts: the charger Predbat stopped is left as it is, and still held
    component.base.components = FakeComponents(None, FakeKraken(started=False))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], "Nothing sent while discovery is under way: {}".format(component.commands)
    assert component.charger_control_state == {"a": False}, component.charger_control_state
    assert any("waiting for the Octopus or Kraken component" in line for line in component.logs), component.logs
    assert not any(line.startswith("Warn") for line in component.logs), component.logs

    # It never comes back
    component.charger_control_discovery_since = {0: datetime.datetime.now() - datetime.timedelta(minutes=OCTOPUS_DISCOVERY_WAIT_MINUTES + 1)}
    assert component.charger_control_octopus_drives_charger(0) is None, "Still cannot tell, so Predbat does not take it over"
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], "The stop is undone rather than left: {}".format(component.commands)
    assert component.charger_control_state == {}
    assert sum(line.startswith("Warn") and "has not found its devices" in line for line in component.logs) == 1, component.logs
    run_async(component.charger_control_tick(_now()))
    assert len(component.commands) == 2 and sum(line.startswith("Warn") for line in component.logs) == 1, "Left alone, and warned once: {}".format(component.logs)

    # Discovery that finishes resets the wait, so a later restart of the component waits afresh
    component.base.components = FakeComponents(None, FakeKraken(started=True))
    component.charger_control_octopus_discovering()
    assert component.charger_control_discovery_since == {}
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0), "Predbat drives it again once discovery has wired nothing for it: {}".format(component.commands)

    # A wait left over from before a charger's driver became known does not cut the next wait short
    wired = _octopus_component(None, is_charger=False)
    wired.charger_control_discovery_since = {0: datetime.datetime.now() - datetime.timedelta(minutes=OCTOPUS_DISCOVERY_WAIT_MINUTES + 1)}
    run_async(wired.charger_control_tick(_now()))
    assert 0 not in wired.charger_control_discovery_since, wired.charger_control_discovery_since


def test_octopus_rule_discovery_wait_is_per_car():
    """One car whose driver is known does not restart the wait of another car still waiting on discovery,
    so the waiting car still reaches "cannot tell" once its wait is over."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    component.base.components = FakeComponents(None, FakeKraken(started=False))
    component.base.car_slot_owner = None
    # Car 0 is wired and Octopus drives the car, which Predbat is asked to follow; car 1 is not wired yet
    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.sensors[DISPATCH] = {"is_charger": False}
    component.args["octopus_intelligent_charger_follows_car"] = True
    _plan(component, 0, [])
    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    assert 1 in component.charger_control_discovery_since and 0 not in component.charger_control_discovery_since, component.charger_control_discovery_since
    assert not any(line.startswith("Warn") for line in component.logs), component.logs

    # Car 1's wait runs out, while car 0 goes on being driven every cycle
    component.charger_control_discovery_since[1] = datetime.datetime.now() - datetime.timedelta(minutes=OCTOPUS_DISCOVERY_WAIT_MINUTES + 1)
    run_async(component.charger_control_tick(_now()))
    assert sum(line.startswith("Warn") and "has not found its devices" in line and "car 1" in line for line in component.logs) == 1, component.logs


def test_octopus_rule_cannot_tell_releases_a_held_charger():
    """A charger Predbat holds stopped is released, not just let go, when nobody is known to take it over."""
    component = _octopus_component(wired=False)
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    component.args["octopus_intelligent_slot"] = [DISPATCH]
    component.sensors[DISPATCH] = {}
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], "A stopped charger is started again, not stranded: {}".format(component.commands)
    assert component.charger_control_state == {}


def test_octopus_rule_unmatched_regex_is_not_a_sensor():
    """The apps.yaml default's literal "re:" string, before its regex has matched, is not a dispatch sensor to ask."""
    component = _octopus_component(wired=False)
    component.args["octopus_intelligent_slot"] = ["re:(binary_sensor.octopus_energy_([0-9a-z_]+|)_intelligent_dispatching)"]
    assert component.charger_control_octopus_drives_charger(0) is False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    assert not any(line.startswith("Warn") for line in component.logs), component.logs


def test_octopus_rule_does_not_wait_without_octopus_automatic():
    """With octopus_automatic off the Octopus component never wires the slots, so there is nothing to wait for."""
    component = _octopus_component(FakeOctopus(configured=False, automatic=False), wired=False)
    assert component.charger_control_octopus_drives_charger(0) is False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands


def test_octopus_rule_other_slot_owner_hands_off():
    """Another component (Ohme) supplies the Intelligent slots from the charger itself."""
    component = _octopus_component(None)
    component.base.car_slot_owner = "ohme"
    assert component.charger_control_octopus_drives_charger(0) is True


def test_octopus_rule_per_car():
    """Each car is judged on its own wired dispatch sensor, whatever order the slots are listed in
    and whichever component (Octopus or Kraken) published them."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    component.base.components = FakeComponents(None)
    component.base.car_slot_owner = None
    component.args["octopus_intelligent_slot"] = ["binary_sensor.predbat_kraken_intelligent_dispatch_z", "binary_sensor.predbat_kraken_intelligent_dispatch_a"]
    component.sensors = {
        "binary_sensor.predbat_kraken_intelligent_dispatch_z": {"is_charger": True},
        "binary_sensor.predbat_kraken_intelligent_dispatch_a": {"is_charger": False},
    }
    component.args["octopus_intelligent_charger_follows_car"] = True
    _plan(component, 0, [])
    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("b", "off", 1)], component.commands


def test_octopus_rule_other_slot_owner_second_car():
    """Since #5443 Octopus's own dispatch sensors stay wired while Ohme holds car 0's slot claim, so
    a second car is judged on what its own sensor says rather than handed to Octopus with the Ohme."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    component.base.components = FakeComponents(None)
    component.base.car_slot_owner = "ohme"
    dispatch_b = "binary_sensor.predbat_octopus_intelligent_dispatch_b"
    component.args["octopus_intelligent_slot"] = [DISPATCH, dispatch_b]
    component.sensors = {DISPATCH: {"is_charger": True}, dispatch_b: {"is_charger": False}}
    assert component.charger_control_octopus_drives_charger(0) is True
    assert component.charger_control_octopus_drives_charger(1) is False
    assert component.charger_control_octopus_drives_car(0) is False
    assert component.charger_control_octopus_drives_car(1) is True

    # The claim alone settles car 0, whatever its sensor says - the Ohme's own slot sensor says
    # nothing, and the claim may be forced on with ohme_automatic_octopus_intelligent
    component.sensors = {DISPATCH: {"is_charger": False}, dispatch_b: {"is_charger": "unknown"}}
    assert component.charger_control_octopus_drives_charger(0) is True
    assert component.charger_control_octopus_drives_car(0) is False
    # A second car whose sensor has lost its value cannot be told, rather than handed to Octopus with the Ohme
    assert component.charger_control_octopus_drives_charger(1) is None
    assert component.charger_control_octopus_drives_car(1) is False

    # Following the car, Predbat drives the second car's charger to its dispatches and leaves the Ohme's alone
    component.sensors = {DISPATCH: {"is_charger": True}, dispatch_b: {"is_charger": False}}
    component.args["octopus_intelligent_charger_follows_car"] = True
    _plan(component, 0, [])
    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("b", "off", 1)], component.commands


def test_unpublished_plan_dispatch_charge_stops_when_the_dispatch_ends():
    """A dispatch starts a car whose plan is not published yet; when the dispatch ends the charger
    Predbat now holds is stopped, not left running with nobody in control."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    component.base.components = FakeComponents(None)
    component.base.car_slot_owner = None
    dispatch_b = "binary_sensor.predbat_octopus_intelligent_dispatch_b"
    component.args["octopus_intelligent_slot"] = [DISPATCH, dispatch_b]
    component.sensors = {DISPATCH: {"is_charger": False}, dispatch_b: {"is_charger": False, "state": "on"}}
    component.args["octopus_intelligent_charger_follows_car"] = True
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("b", "on", 1)], component.commands

    component.sensors[dispatch_b]["state"] = "off"
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("b", "off", 1), component.commands


def test_plan_that_goes_missing_keeps_its_last_windows():
    """A plan read once and then missing for a cycle keeps its windows, so a held charger is not
    stopped mid-window just because the slot sensor lost its planned attribute."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    _plan(component, 1, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("b", "off", 1)], component.commands

    del component.plans["binary_sensor.predbat_car_charging_slot"]
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("b", "off", 1)], component.commands
    # ...and the last windows are still judged against the clock
    run_async(component.charger_control_tick(_now() + datetime.timedelta(hours=1)))
    assert component.commands[-1] == ("a", "off", 0), component.commands


def _guest_component():
    """A component with a guest switch, holding its charger stopped outside any window."""
    component = FakeComponent([FakeCharger("a")])
    component.charger_control_switch_prefix = "fake"
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    return component


def test_guest_charging_releases_and_resumes():
    """Guest charging hands the charger back so the guest can charge, and Predbat takes it back after."""
    component = _guest_component()
    assert run_async(component.charger_control_guest_event("switch.predbat_fake_guest_charging", "turn_on")) is True
    assert run_async(component.charger_control_guest_event("switch.predbat_fake_other", "turn_on")) is False
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], component.commands

    run_async(component.charger_control_guest_event("switch.predbat_fake_guest_charging", "turn_off"))
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "off", 0), component.commands


def test_guest_charging_ends_when_the_car_is_unplugged():
    """A charger that can tell ends guest charging when a connected car is unplugged - but not
    before the guest has plugged in."""
    component = _guest_component()
    charger = component.chargers[0]
    charger.connected = False
    component.charger_control_set_guest(True)
    run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is True, "Turned on before the guest arrived, so nothing has been unplugged yet"

    charger.connected = True
    run_async(component.charger_control_tick(_now()))
    charger.connected = False
    run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is False
    assert any("the guest's car was unplugged" in line for line in component.logs), component.logs


def test_guest_charging_survives_the_owner_unplugging():
    """The owner's car, already on the charger when guest charging went on, is unplugged to make
    way for the guest - that must not end guest charging."""
    component = _guest_component()
    charger = component.chargers[0]
    component.charger_control_set_guest(True)
    run_async(component.charger_control_tick(_now()))
    charger.connected = False
    run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is True, "The owner's unplug must not end guest charging"

    # The guest plugs in, charges, and leaves
    charger.connected = True
    run_async(component.charger_control_tick(_now()))
    charger.connected = False
    run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is False


def test_guest_charging_times_out():
    """A charger that cannot tell a car was unplugged ends guest charging after the time limit."""
    component = _guest_component()
    component.charger_control_set_guest(True)
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now() + datetime.timedelta(hours=GUEST_CHARGING_MAX_HOURS - 1)))
    assert component.charger_control_guest is True
    run_async(component.charger_control_tick(_now() + datetime.timedelta(hours=GUEST_CHARGING_MAX_HOURS)))
    assert component.charger_control_guest is False
    assert component.commands[-1] == ("a", "off", 0), "Predbat drives the charger again: {}".format(component.commands)


def test_no_guest_switch_without_a_prefix():
    """A component that did not ask for a guest switch has none."""
    component = FakeComponent([FakeCharger("a")])
    assert component.charger_control_guest_entity() is None
    assert run_async(component.charger_control_guest_event("switch.predbat_fake_guest_charging", "turn_on")) is False


def test_held_chargers_survive_a_restart():
    """A charger Predbat stopped is saved, so after a restart read only still releases it."""
    storage = FakeStorage()
    component = FakeComponent([FakeCharger("a")], storage=storage)
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)]
    assert storage.saved[("fake", "control_state")]["held"] == {"a": False}

    restarted = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(restarted.charger_control_load_enabled())
    assert restarted.charger_control_state == {"a": False}
    # reset() leaves the base attribute True until the first update_pred(): not read only, so nothing is
    # released - the restored stop is only sent again, as it is not confirmed
    restarted.base.set_read_only = True
    _plan(restarted, 0, [])
    run_async(restarted.charger_control_tick(_now()))
    assert restarted.commands == [("a", "off", 0)], restarted.commands
    restarted.args["set_read_only"] = True
    run_async(restarted.charger_control_tick(_now()))
    assert restarted.commands == [("a", "off", 0), ("a", "release", False)], restarted.commands
    assert storage.saved[("fake", "control_state")]["held"] == {}


def test_restored_hold_released_when_control_is_off():
    """Control since turned off in apps.yaml: a charger an earlier session held is released, once."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"a": False}}})
    component = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(component.charger_control_load_enabled())
    component.charger_control_active = False
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "release", False)], component.commands
    assert len([line for line in component.logs if "control is not enabled" in line]) == 1, component.logs


def test_stop_recorded_before_it_is_sent():
    """A stop that fails is still held, sent again next cycle, and released by read only."""
    storage = FakeStorage()
    charger = FakeCharger("a")
    component = FakeComponent([charger], storage=storage)
    _plan(component, 0, [])
    component.refusing.add("a")
    try:
        run_async(component.charger_control_tick(_now()))
        raise AssertionError("The refused stop should reach the component")
    except RuntimeError:
        pass
    assert component.charger_control_state == {"a": False}
    assert storage.saved[("fake", "control_state")]["held"] == {"a": False}
    component.refusing.discard("a")
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], "An unconfirmed stop is sent again"
    assert not any("changed away" in line for line in component.logs), component.logs
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], "Once confirmed it is not sent again"


def test_deferred_release_is_kept_quietly():
    """A release the component defers keeps the charger held, reports nothing, and is retried each cycle."""
    component = FakeComponent([FakeCharger("a")])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    real_release = component.charger_control_release_one
    calls = []

    async def defer(handle, charge):
        """Not yet."""
        calls.append(handle.key)
        raise ChargerControlDeferred()

    component.charger_control_release_one = defer
    component.args["set_read_only"] = True
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert calls == ["a", "a"] and component.charger_control_state == {"a": False}
    component.charger_control_release_one = real_release
    run_async(component.charger_control_tick(_now()))
    assert component.commands[-1] == ("a", "release", False) and component.charger_control_state == {}
    assert len([line for line in component.logs if "releasing the charger because of" in line]) == 1, component.logs


def test_unplug_releases_a_stopped_charger():
    """A charger Predbat stopped is released when it reports its car unplugged."""
    charger = FakeCharger("a")
    component = FakeComponent([charger])
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    charger.unplugged = True
    charger.connected = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("a", "release", False)], component.commands
    assert component.charger_control_state == {}
    run_async(component.charger_control_tick(_now()))
    assert len(component.commands) == 2


def test_restored_hold_is_reapplied_once():
    """After a restart a restored hold is not trusted: the plan's command is sent once more, then not again."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"a": False}}})
    component = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(component.charger_control_load_enabled())
    _plan(component, 0, [])
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    assert not any("changed away" in line for line in component.logs), component.logs


def test_unplugged_charger_is_not_driven():
    """A charger that reports its car unplugged is not stopped - it would only be released again next cycle."""
    charger = FakeCharger("a")
    charger.unplugged = True
    component = FakeComponent([charger])
    _plan(component, 0, [])
    for _ in range(3):
        run_async(component.charger_control_tick(_now()))
    assert component.commands == [], component.commands


def test_held_charger_released_when_unplugged_either_way():
    """A charger Predbat left allowed is handed back when its car is unplugged too, not held allowed for the next car."""
    charger = FakeCharger("a")
    component = FakeComponent([charger])
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    charger.unplugged = True
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "on", 0), ("a", "release", True)], component.commands
    assert component.charger_control_state == {}


def test_restored_hold_waits_for_its_plan():
    """After a restart a restored hold is not driven until its own car's plan is published."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"b": True}}})
    component = FakeComponent([FakeCharger("a"), FakeCharger("b")], storage=storage)
    component.base.num_cars = 2
    run_async(component.charger_control_load_enabled())
    _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert ("b", "off", 1) not in component.commands, component.commands


def test_failed_save_is_retried():
    """Saves happen only when a hold changes, but one that failed is tried again at the start of the next cycle."""
    storage = FakeStorage(fail=True)
    component = FakeComponent([FakeCharger("a")], storage=storage)
    component.refusing.add("a")
    _plan(component, 0, [])
    for _ in range(2):
        try:
            run_async(component.charger_control_tick(_now()))
        except RuntimeError:
            pass
    assert storage.saves == 2, "A failed save is retried while the stop is resent"
    storage.fail = False
    component.refusing.discard("a")
    run_async(component.charger_control_tick(_now()))
    run_async(component.charger_control_tick(_now()))
    assert storage.saved[("fake", "control_state")]["held"] == {"a": False}
    saves = storage.saves
    run_async(component.charger_control_tick(_now()))
    assert storage.saves == saves, "Nothing changed, so nothing is saved"


def test_control_off_hands_an_octopus_charger_to_octopus():
    """With control off, a held charger Octopus now drives is handed to Octopus - a stop left for it to start -
    not released, which would start a charge outside its dispatches."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"a": False}}})
    component = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(component.charger_control_load_enabled())
    component.args["octopus_intelligent_slot"] = ["binary_sensor.octopus_dispatching"]
    component.sensors["binary_sensor.octopus_dispatching"] = {"is_charger": True}
    component.charger_control_active = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [], "The stop is left for Octopus, got {}".format(component.commands)
    assert component.charger_control_state == {}


def test_failed_load_is_retried_by_the_tick():
    """A start-up read that failed is tried again on the next tick, so a held charger is not forgotten."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"a": False}}}, fail=True)
    component = FakeComponent([FakeCharger("a")], storage=storage)
    assert run_async(component.charger_control_load_enabled()) is False
    assert component.charger_control_loaded is False
    storage.fail = False
    component.charger_control_active = False
    run_async(component.charger_control_tick(_now()))
    assert component.charger_control_loaded is True
    assert component.commands == [("a", "release", False)], component.commands


def _held_component(chargers=None, storage=None):
    """A component with car 0's 02:00-02:30 slot cancelled for an export."""
    component = FakeComponent(chargers or [FakeCharger("a")], storage=storage)
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    return component


def test_force_hold_waits_for_the_lead_time():
    """A hold starts FORCE_HOLD_LEAD_MINUTES before the cancelled slot, and is saved with what the pause returned."""
    storage = FakeStorage()
    component = _held_component(storage=storage)
    run_async(component.charger_control_tick(_at(1, 54)))
    assert component.commands == [], component.commands
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    run_async(component.charger_control_tick(_at(1, 55)))
    assert component.commands == [("a", "force_pause")], component.commands
    hold = component.charger_control_force_holds["a"]
    assert hold["saved"] == {"was": "on"} and hold["stopped"] is True and hold["car"] == 0, hold
    assert datetime.datetime.fromisoformat(hold["end"]) == _at(2, 30), hold
    assert storage.saved[("fake", "control_state")]["force_holds"]["a"]["saved"] == {"was": "on"}, storage.saved


def test_force_tick_holds_without_control():
    """The force tick runs a hold with Predbat-led control off - Octopus driving the charger - and never releases a held charger."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {"a": False}}})
    component = _held_component(storage=storage)
    component.charger_control_active = False
    assert component.charger_control_force_tick_wanted()
    run_async(component.charger_control_force_tick(_at(1, 55)))
    assert component.charger_control_loaded is True, "the saved state is read first"
    assert _force_commands(component) == [("a", "force_pause")], component.commands
    assert ("a", "release", False) not in component.commands, "releasing is the full tick's, not the force tick's"
    assert "a" in component.charger_control_force_holds


def test_force_tick_publishes_guest_without_control():
    """With control off, guest charging switched on - from a switch left over from when control was on - still reaches the planner."""
    component = _held_component()
    component.charger_control_active = False
    component.base.car_charging_guest = {}
    component.charger_control_guest = True
    assert component.charger_control_force_tick_wanted(), "a guest must be published even though no hold is wanted"
    run_async(component.charger_control_force_tick(_at(1, 0)))
    assert component.base.car_charging_guest == {0: component.charger_control_log_name}, component.base.car_charging_guest
    assert _force_commands(component) == [], "a guest's car is never held"


def test_force_tick_ends_guest_on_time_without_control():
    """With control off, guest charging still ends after GUEST_CHARGING_MAX_HOURS, as the full tick ends it."""
    component = _held_component()
    component.charger_control_active = False
    component.base.car_charging_guest = {}
    component.charger_control_set_guest(True)
    run_async(component.charger_control_force_tick(_at(0, 0)))
    assert component.charger_control_guest is True and component.base.car_charging_guest == {0: component.charger_control_log_name}
    run_async(component.charger_control_force_tick(_at(0, 0) + datetime.timedelta(hours=GUEST_CHARGING_MAX_HOURS)))
    assert component.charger_control_guest is False, "guest charging should have timed out"
    assert component.base.car_charging_guest == {}, component.base.car_charging_guest


def test_force_tick_wanted():
    """The force tick is wanted while the switch is on, or a hold is still under way to hand back."""
    component = _held_component()
    component.charger_control_active = False
    component.args["car_charging_cancel_for_export"] = False
    assert not component.charger_control_force_tick_wanted()
    component.charger_control_force_holds = {"a": {"car": 0, "end": _at(2, 30).isoformat(), "saved": {}, "stopped": True, "warned": False}}
    assert component.charger_control_force_tick_wanted(), "a hold under way must still be handed back"


def test_force_hold_needs_the_switch_and_no_read_only():
    """With car_charging_cancel_for_export off, or in read only mode, no hold starts."""
    component = _held_component()
    component.args["car_charging_cancel_for_export"] = False
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [], component.commands
    assert component.charger_control_force_hold_busy(_at(2, 0)) is False

    component = _held_component()
    component.args["set_read_only"] = True
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_skips_unplugged_and_incapable():
    """A charger with no car, or one that cannot force-hold, is not held."""
    charger = FakeCharger("a")
    charger.unplugged = True
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [], component.commands

    charger = FakeCharger("a")
    charger.can_force = False
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_repeats_pause_until_stopped():
    """The pause is sent again each tick until the charger reads back as stopped, then no more."""
    charger = FakeCharger("a")
    charger.stop_after = 3
    component = _held_component([charger])
    for minute in (55, 56, 57):
        run_async(component.charger_control_tick(_at(1, minute)))
    assert component.commands == [("a", "force_pause")] * 3, component.commands
    assert component.charger_control_force_holds["a"]["stopped"] is True
    run_async(component.charger_control_tick(_at(1, 58)))
    assert component.commands == [("a", "force_pause")] * 3, component.commands


def test_force_hold_pauses_again_when_no_longer_stopped():
    """A hold confirmed stopped is checked every tick, and paused again whenever the charger no longer reads as stopped."""
    storage = FakeStorage()
    charger = FakeCharger("a")
    component = _held_component([charger], storage=storage)
    run_async(component.charger_control_tick(_at(1, 55)))
    assert component.commands == [("a", "force_pause")] and component.charger_control_force_holds["a"]["stopped"] is True, component.commands
    saves = storage.saves
    run_async(component.charger_control_tick(_at(1, 56)))
    assert component.commands == [("a", "force_pause")] and storage.saves == saves, "Still stopped: nothing sent or saved"

    # Something starts a charge mid-hold - the car, a re-plug, the charger's own schedule - and takes two pauses to stop
    charger.stop_after = charger.pauses + 2
    run_async(component.charger_control_tick(_at(2, 5)))
    assert component.commands == [("a", "force_pause")] * 2, component.commands
    assert component.charger_control_force_holds["a"]["stopped"] is False
    assert storage.saved[("fake", "control_state")]["force_holds"]["a"]["stopped"] is False, storage.saved
    run_async(component.charger_control_tick(_at(2, 6)))
    assert component.commands == [("a", "force_pause")] * 3, component.commands
    assert component.charger_control_force_holds["a"]["stopped"] is True
    run_async(component.charger_control_tick(_at(2, 7)))
    assert component.commands == [("a", "force_pause")] * 3, component.commands


def test_force_hold_is_committed():
    """Once started, a hold runs to its end even if the plan stops cancelling the slot."""
    component = _held_component()
    run_async(component.charger_control_tick(_at(2, 0)))
    component.cancelled = {}
    run_async(component.charger_control_tick(_at(2, 10)))
    run_async(component.charger_control_tick(_at(2, 29)))
    assert component.commands == [("a", "force_pause")], component.commands
    run_async(component.charger_control_tick(_at(2, 30)))
    assert component.commands == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_extends_into_a_touching_window():
    """A cancelled slot that starts as the hold ends carries the hold on to its own end."""
    component = FakeComponent([FakeCharger("a")])
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert datetime.datetime.fromisoformat(component.charger_control_force_holds["a"]["end"]) == _at(2, 30)
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00"), ("06-01 02:30:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 10)))
    assert datetime.datetime.fromisoformat(component.charger_control_force_holds["a"]["end"]) == _at(3, 0)
    run_async(component.charger_control_tick(_at(2, 30)))
    assert ("a", "force_resume") not in component.commands, component.commands
    run_async(component.charger_control_tick(_at(3, 0)))
    assert component.commands[-1] == ("a", "force_resume"), component.commands

    # Two touching windows published from the start are one hold
    component = FakeComponent([FakeCharger("a")])
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00"), ("06-01 02:30:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert datetime.datetime.fromisoformat(component.charger_control_force_holds["a"]["end"]) == _at(3, 0)


def test_force_hold_resume_retried_until_handed_back():
    """The resume is sent each tick until the charger reads back as handed back, then the hold is dropped."""
    charger = FakeCharger("a")
    charger.handed_back = False
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    run_async(component.charger_control_tick(_at(2, 30)))
    run_async(component.charger_control_tick(_at(2, 31)))
    assert _force_commands(component) == [("a", "force_pause"), ("a", "force_resume"), ("a", "force_resume")], component.commands
    assert "a" in component.charger_control_force_holds
    charger.handed_back = True
    run_async(component.charger_control_tick(_at(2, 32)))
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert component.base.car_force_hold_until == {}, component.base.car_force_hold_until
    assert any(line.startswith("Info:") and "handed back" in line for line in component.logs), component.logs


def test_force_hold_refused_resume_is_retried():
    """A resume the charger refuses keeps the hold, and is tried again next tick."""
    charger = FakeCharger("a")
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    charger.resume_refusals = 1
    try:
        run_async(component.charger_control_tick(_at(2, 30)))
    except RuntimeError:
        pass
    assert "a" in component.charger_control_force_holds
    assert ("a", "force_resume") not in component.commands, component.commands
    run_async(component.charger_control_tick(_at(2, 31)))
    assert component.commands[-1] == ("a", "force_resume"), component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_refused_resume_does_not_stop_the_plan():
    """A refused hand-back is still reported, but the other chargers are driven from their plans first."""
    held = FakeCharger("a")
    component = _held_component([held, FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 1, [("06-01 02:00:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    held.resume_refusals = 1
    raised = False
    try:
        run_async(component.charger_control_tick(_at(2, 30)))
    except RuntimeError:
        raised = True
    assert raised, "The refusal is still reported to the run loop"
    assert ("b", "on", 1) in component.commands, component.commands


def test_force_hold_survives_a_restart():
    """A hold saved by an earlier session is handed back at once when its end has passed, plan or no plan."""
    end = _at(2, 30).astimezone(datetime.timezone.utc).isoformat()
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "held": {}, "force_holds": {"a": {"car": 0, "end": end, "saved": {"was": "on"}, "stopped": True, "warned": False}}}})
    component = FakeComponent([FakeCharger("a")], storage=storage)
    run_async(component.charger_control_tick(_at(2, 40)))
    assert component.commands == [("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}
    assert "force_holds" not in storage.saved[("fake", "control_state")], storage.saved


def test_force_hold_restored_before_its_end_carries_on():
    """A hold restored before its end is kept: the pause it already confirmed is not sent again while the charger still reads stopped."""
    end = _at(2, 30).astimezone(datetime.timezone.utc).isoformat()
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "force_holds": {"a": {"car": 0, "end": end, "saved": {"was": "on"}, "stopped": True, "warned": False}}}})
    charger = FakeCharger("a")
    # Still stopped, as the earlier session left it
    charger.stop_after = 0
    component = FakeComponent([charger], storage=storage)
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands == [], component.commands
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until

    # One that started charging while Predbat was down is paused again
    charger = FakeCharger("a")
    component = FakeComponent([charger], storage=FakeStorage({("fake", "control_state"): {"enabled": True, "force_holds": {"a": {"car": 0, "end": end, "saved": {"was": "on"}, "stopped": True, "warned": False}}}}))
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands == [("a", "force_pause")], component.commands


def test_force_hold_bad_saved_record_is_dropped():
    """A saved hold that cannot be read is dropped with a warning rather than crashing the load."""
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "force_holds": {"a": {"car": 0, "end": "not a time"}, "b": "junk"}}})
    component = FakeComponent([FakeCharger("a")], storage=storage)
    assert run_async(component.charger_control_load_enabled()) is True
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert any(line.startswith("Warn:") for line in component.logs), component.logs


def test_force_hold_switch_off_hands_back_at_once():
    """Turning the switch off mid-hold hands the charger back straight away."""
    component = _held_component()
    run_async(component.charger_control_tick(_at(2, 0)))
    component.args["car_charging_cancel_for_export"] = False
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_not_while_guest_charging():
    """Guest charging rules a hold out, so it never stops a guest's car, and hands back one under way, as the switch going off does."""
    component = _held_component()
    component.charger_control_guest = True
    run_async(component.charger_control_tick(_at(2, 0)))
    assert _force_commands(component) == [], component.commands
    assert component.charger_control_force_holds == {}

    component = _held_component()
    run_async(component.charger_control_tick(_at(2, 0)))
    assert "a" in component.charger_control_force_holds
    component.charger_control_guest = True
    run_async(component.charger_control_tick(_at(2, 10)))
    assert _force_commands(component) == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_handed_back_once_the_charger_cannot_be_held():
    """A hold on a charger that can no longer be force-held - say a restored hold with the mapping to its car gone - is handed back."""
    charger = FakeCharger("a")
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert "a" in component.charger_control_force_holds
    charger.can_force = False
    run_async(component.charger_control_tick(_at(2, 10)))
    assert _force_commands(component) == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_warns_once_after_the_safety_margin():
    """A hand-back still owed FORCE_HOLD_SAFETY_MINUTES after the hold's end is warned about once."""
    charger = FakeCharger("a")
    charger.handed_back = False
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    run_async(component.charger_control_tick(_at(2, 44)))
    assert not any(line.startswith("Warn:") for line in component.logs), component.logs
    run_async(component.charger_control_tick(_at(2, 45)))
    warnings = [line for line in component.logs if line.startswith("Warn:")]
    assert len(warnings) == 1 and "a" in warnings[0], warnings
    run_async(component.charger_control_tick(_at(2, 46)))
    assert len([line for line in component.logs if line.startswith("Warn:")]) == 1, component.logs
    assert component.charger_control_force_holds["a"]["warned"] is True


def test_force_held_charger_is_not_driven_by_the_plan():
    """The plan does not drive a held charger, but still drives the other one."""
    component = _held_component([FakeCharger("a"), FakeCharger("b")])
    component.base.num_cars = 2
    _plan(component, 0, [("06-01 02:00:00", "06-01 03:00:00")])
    _plan(component, 1, [("06-01 02:00:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 10)))
    assert ("a", "on", 0) not in component.commands, component.commands
    assert ("b", "on", 1) in component.commands, component.commands
    assert ("a", "force_pause") in component.commands, component.commands
    assert not any(command[0] == "b" for command in _force_commands(component)), component.commands
    # Releases leave the held charger to the hold too
    component.charger_control_state["a"] = False
    run_async(component.charger_control_release())
    run_async(component.charger_control_release_inactive())
    assert ("a", "release", False) not in component.commands, component.commands


def test_force_hold_runs_with_control_off():
    """The hold runs even when Predbat-led control is off - Octopus driving the charger, say."""
    component = _held_component()
    component.charger_control_active = False
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [("a", "force_pause")], component.commands


def test_force_hold_sets_and_clears_base_hold_until():
    """The base hears which car is held, and until when, and stops hearing it once the hold ends."""
    component = _held_component()
    run_async(component.charger_control_tick(_at(2, 0)))
    until = component.base.car_force_hold_until
    assert until == {0: _at(2, 30)}, until
    assert until[0].utcoffset() == datetime.timedelta(0) and until[0].tzinfo is not None, until
    run_async(component.charger_control_tick(_at(2, 30)))
    assert component.base.car_force_hold_until == {}, component.base.car_force_hold_until


class _StoppingBase(FakeBase):
    """FakeBase with what ComponentBase.__init__ reads."""

    def __init__(self):
        """A base with a log and the planner's guest cars."""
        super().__init__()
        self.local_tz = LONDON
        self.prefix = "predbat"
        self.args = {}
        self.logs = []
        self.car_charging_guest = {}

    def log(self, message):
        """Record a log line."""
        self.logs.append(message)


class _StoppingComponent(ComponentBase, CarChargerControl):
    """A real ComponentBase with the mixin, in the order the charger components inherit them."""

    def initialize(self, **kwargs):
        """Set up the shared control state."""
        self.charger_control_setup("Fake", "charger")


def test_stop_withdraws_guest_cars():
    """A component that stops tells the planner none of its cars is a guest's any more, leaving another component's alone."""
    base = _StoppingBase()
    component = _StoppingComponent(base)
    base.car_charging_guest = {0: "Fake", 1: "Other", 2: "Fake"}
    run_async(component.stop())
    assert base.car_charging_guest == {1: "Other"}, base.car_charging_guest
    # A base that never heard of guest cars is left with none
    base = _StoppingBase()
    del base.car_charging_guest
    component = _StoppingComponent(base)
    run_async(component.stop())
    assert getattr(base, "car_charging_guest", {}) == {}


def test_force_hold_busy():
    """Busy while a hold exists or a cancelled slot is near - never with the switch off and no hold."""
    component = _held_component()
    assert component.charger_control_force_hold_busy(_at(1, 49)) is False
    assert component.charger_control_force_hold_busy(_at(1, 50)) is True
    component.args["car_charging_cancel_for_export"] = False
    assert component.charger_control_force_hold_busy(_at(1, 50)) is False
    component.args["car_charging_cancel_for_export"] = True
    run_async(component.charger_control_tick(_at(2, 0)))
    component.cancelled = {}
    assert component.charger_control_force_hold_busy(_at(2, 10)) is True


def test_end_force_hold_drops_without_a_resume():
    """Ending a hold at the user's request sends nothing, forgets it, and saves that."""
    storage = FakeStorage()
    component = _held_component(storage=storage)
    run_async(component.charger_control_tick(_at(2, 0)))
    run_async(component.charger_control_end_force_hold("a", "the user turned it back on"))
    assert component.commands == [("a", "force_pause")], component.commands
    assert component.charger_control_force_holds == {}
    assert component.base.car_force_hold_until == {}
    assert "force_holds" not in storage.saved[("fake", "control_state")]
    assert any(line.startswith("Info:") and "the user turned it back on" in line for line in component.logs), component.logs
    # The slot is still cancelled, but a hold the user ended is not started again
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands == [("a", "force_pause")], component.commands


def test_drop_force_hold_tolerates_a_hold_already_gone():
    """Dropping a hold that has already gone - a user's end racing a hand-back - does nothing, rather than failing."""
    storage = FakeStorage()
    component = _held_component(storage=storage)
    run_async(component.charger_control_tick(_at(2, 0)))
    run_async(component.charger_control_drop_force_hold("a"))
    saves = storage.saves
    component.base.car_force_hold_until[1] = _at(3, 0)
    run_async(component.charger_control_drop_force_hold("a"))
    run_async(component.charger_control_end_force_hold("a", "the user turned it back on"))
    assert component.charger_control_force_holds == {}
    assert storage.saves == saves, "Nothing changed, so nothing is saved"
    assert component.base.car_force_hold_until == {1: _at(3, 0)}, component.base.car_force_hold_until


def test_cancelled_windows_are_merged():
    """Touching or overlapping cancelled windows read as one, in time order."""
    component = FakeComponent([FakeCharger("a")])
    _cancel(component, 0, [("06-01 03:00:00", "06-01 03:30:00"), ("06-01 02:00:00", "06-01 02:30:00"), ("06-01 02:30:00", "06-01 02:45:00"), ("06-01 04:00:00", "06-01 04:30:00")])
    windows = component.charger_control_cancelled_windows(0, _now())
    assert windows == [(_at(2, 0), _at(2, 45)), (_at(3, 0), _at(3, 30)), (_at(4, 0), _at(4, 30))], windows


def test_force_hold_pauses_again_when_wanted_mid_hand_back():
    """Switched off then on again before the hand-back confirms: the charger is paused and verified again."""
    charger = FakeCharger("a")
    charger.handed_back = False
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    component.args["car_charging_cancel_for_export"] = False
    run_async(component.charger_control_tick(_at(2, 5)))
    assert _force_commands(component) == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds["a"]["stopped"] is False, component.charger_control_force_holds
    component.args["car_charging_cancel_for_export"] = True
    charger.stop_after = 3
    run_async(component.charger_control_tick(_at(2, 6)))
    assert _force_commands(component)[-1] == ("a", "force_pause"), component.commands
    assert component.charger_control_force_holds["a"]["stopped"] is False
    run_async(component.charger_control_tick(_at(2, 7)))
    assert component.charger_control_force_holds["a"]["stopped"] is True, component.charger_control_force_holds
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until


def test_force_hold_until_kept_while_hand_back_unconfirmed():
    """The planner goes on hearing the car is held while a hand-back is still to confirm, and stops once it has."""
    charger = FakeCharger("a")
    charger.handed_back = False
    component = _held_component([charger])
    run_async(component.charger_control_tick(_at(2, 0)))
    for minute in (30, 35, 50):
        now = _at(2, minute)
        run_async(component.charger_control_tick(now))
        until = component.base.car_force_hold_until.get(0)
        assert until is not None and until > now, (minute, until)
        assert until.utcoffset() == datetime.timedelta(0), until
    charger.handed_back = True
    run_async(component.charger_control_tick(_at(2, 51)))
    assert component.base.car_force_hold_until == {}, component.base.car_force_hold_until


def test_force_hold_publishes_new_dicts():
    """The planner's dicts are replaced, never changed in place, so a plan iterating one on another thread never sees it change size."""
    component = _held_component()
    component.base.car_charging_guest = {1: "Other"}
    until_before = component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until
    assert until_before == {}, "the dict the planner had is left as it was, got {}".format(until_before)
    held = component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(2, 30)))
    assert component.base.car_force_hold_until == {} and held == {0: _at(2, 30)}, (component.base.car_force_hold_until, held)
    # Guest charging comes on: the guest map is replaced, not changed in place
    guest_before = component.base.car_charging_guest
    component.charger_control_guest = True
    run_async(component.charger_control_tick(_at(2, 31)))
    assert component.base.car_charging_guest == {0: "Fake", 1: "Other"}, component.base.car_charging_guest
    assert guest_before == {1: "Other"}, guest_before
    # Nothing to change, so nothing is replaced
    guest_now = component.base.car_charging_guest
    run_async(component.charger_control_tick(_at(2, 32)))
    assert component.base.car_charging_guest is guest_now


def test_force_hold_needs_the_base_hold_until():
    """A base without car_force_hold_until is an error, not a private dict the planner would never read."""
    component = _held_component()
    del component.base.car_force_hold_until
    raised = False
    try:
        run_async(component.charger_control_tick(_at(2, 0)))
    except AttributeError:
        raised = True
    assert raised, "a missing car_force_hold_until must fail loudly"
    assert not hasattr(component.base, "car_force_hold_until")


def test_force_hold_on_an_unlisted_charger():
    """A held charger that leaves the list is not polled for, is warned about once its hand-back is overdue, and is handed back once listed again."""
    storage = FakeStorage()
    charger = FakeCharger("a")
    component = _held_component([charger], storage=storage)
    run_async(component.charger_control_tick(_at(2, 0)))
    component.chargers = []
    component.cancelled = {}
    assert component.charger_control_force_hold_busy(_at(2, 10)) is False, "nothing can be sent to it, so there is nothing to poll for"
    run_async(component.charger_control_tick(_at(2, 44)))
    assert not any(line.startswith("Warn:") for line in component.logs), component.logs
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(2, 45)))
    warnings = [line for line in component.logs if line.startswith("Warn:")]
    assert len(warnings) == 1 and "no longer listed" in warnings[0], warnings
    assert component.base.car_force_hold_until == {}, component.base.car_force_hold_until
    assert storage.saved[("fake", "control_state")]["force_holds"]["a"]["warned"] is True, storage.saved
    run_async(component.charger_control_tick(_at(2, 46)))
    assert len([line for line in component.logs if line.startswith("Warn:")]) == 1, component.logs
    assert _force_commands(component) == [("a", "force_pause")], component.commands
    # Listed again: handed back, and forgotten
    component.chargers = [charger]
    run_async(component.charger_control_tick(_at(2, 50)))
    assert _force_commands(component) == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.charger_control_force_holds == {}


def test_force_hold_unlisted_leaves_another_chargers_hold_on_the_car():
    """An overdue unlisted hold does not clear the planner's hold on its car while a listed charger is holding that car."""
    component = _held_component([FakeCharger("a")])
    run_async(component.charger_control_tick(_at(2, 0)))
    # Charger a is gone and b now serves car 0, with a later slot cancelled
    component.chargers = [FakeCharger("b")]
    _cancel(component, 0, [("06-01 02:40:00", "06-01 03:30:00")])
    run_async(component.charger_control_tick(_at(2, 45)))
    assert set(component.charger_control_force_holds) == {"a", "b"}, component.charger_control_force_holds
    assert component.base.car_force_hold_until == {0: _at(3, 30)}, component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(2, 50)))
    assert component.base.car_force_hold_until == {0: _at(3, 30)}, component.base.car_force_hold_until


def test_ended_force_hold_survives_a_restart():
    """A hold the user ended is not started again after a restart mid-slot; an unreadable saved end is skipped."""
    storage = FakeStorage()
    component = _held_component(storage=storage)
    run_async(component.charger_control_tick(_at(2, 0)))
    run_async(component.charger_control_end_force_hold("a", "the user turned it back on"))
    assert storage.saved[("fake", "control_state")]["force_hold_ended"] == {"a": _at(2, 30).astimezone(datetime.timezone.utc).isoformat()}, storage.saved
    restarted = _held_component(storage=storage)
    run_async(restarted.charger_control_tick(_at(2, 10)))
    assert restarted.commands == [], restarted.commands
    assert restarted.charger_control_force_holds == {}
    # An unreadable saved end is skipped, so the slot can be held as before
    storage.saved[("fake", "control_state")]["force_hold_ended"] = {"a": "not a time", "b": 7}
    restarted = _held_component(storage=storage)
    run_async(restarted.charger_control_tick(_at(2, 10)))
    assert restarted.commands == [("a", "force_pause")], restarted.commands


def _discovered(cars, chargers=None, storage=None):
    """A component whose chargers are numbered by discovery: cars is {key: car}, all given at 00:30, with a plan published at 01:00."""
    component = FakeComponent(chargers or [FakeCharger(key) for key in cars], storage=storage)
    component.charger_control_discovery = True
    component.args["num_cars"] = 2
    component.base.car_plan_published = _at(1, 0)
    component.cars = {key: (car, _at(0, 30)) for key, car in cars.items()}
    return component


def test_two_components_follow_their_own_cars():
    """Two components with one charger each: the one given car 1 charges in car 1's window only."""
    first, second = _discovered({"a": 0}), _discovered({"b": 1})
    for component in (first, second):
        _plan(component, 0, [("06-01 01:00:00", "06-01 02:00:00")])
        _plan(component, 1, [("06-01 03:00:00", "06-01 04:00:00")])
        run_async(component.charger_control_tick(_at(1, 30)))
    assert first.commands == [("a", "on", 0)] and second.commands == [("b", "off", 1)], (first.commands, second.commands)
    for component in (first, second):
        run_async(component.charger_control_tick(_at(3, 30)))
    assert first.commands[1:] == [("a", "off", 0)] and second.commands[1:] == [("b", "on", 1)], (first.commands, second.commands)


def test_no_command_before_a_newer_plan():
    """A plan from before the number was given, or from the same moment, starts and stops nothing; a later one does."""
    for windows, sent in (([("06-01 01:00:00", "06-01 02:00:00")], "on"), ([], "off")):
        component = _discovered({"a": 0})
        component.cars["a"] = (0, _at(1, 25))
        _plan(component, 0, windows)
        for published in (None, _at(1, 20), _at(1, 25)):
            component.base.car_plan_published = published
            run_async(component.charger_control_tick(_now()))
            assert component.commands == [] and component.charger_control_state == {}, (published, component.commands)
        component.base.car_plan_published = _at(1, 30)
        run_async(component.charger_control_tick(_now()))
        assert component.commands == [("a", sent, 0)], component.commands


def test_plan_published_mid_tick_waits_for_its_windows():
    """A plan published once the windows have been read does not vouch for them: they are the old plan's."""
    component = _discovered({"a": 0, "b": 1})
    component.cars["b"] = (1, _at(1, 25))
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    send = component.charger_control_send

    async def publish_then_send(handle, charge, car_n):
        """The planner publishes a new plan, with no charge for car 1, while the first charger is sent its command."""
        if handle.key == "a":
            _plan(component, 1, [])
            component.base.car_plan_published = _at(1, 30)
        await send(handle, charge, car_n)

    component.charger_control_send = publish_then_send
    run_async(component.charger_control_tick(_at(1, 30)))
    assert component.commands == [("a", "off", 0)], component.commands
    run_async(component.charger_control_tick(_at(1, 31)))
    assert component.commands == [("a", "off", 0), ("b", "off", 1)], component.commands


def test_number_change_mid_tick_sends_nothing():
    """A charger given another car while the one before it is sent its command is not driven from its old car's plan, even if a newer plan is out by then."""
    for published in (_at(1, 0), _at(1, 35)):
        component = _discovered({"a": 0, "b": 1})
        _plan(component, 0, [])
        _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
        send = component.charger_control_send

        async def renumber_then_send(handle, charge, car_n, component=component, send=send, published=published):
            """The coordinator takes car 1 from the second charger while the first is sent its command."""
            component.cars["b"] = (0, _at(1, 30))
            component.base.car_plan_published = published
            await send(handle, charge, car_n)

        component.charger_control_send = renumber_then_send
        run_async(component.charger_control_tick(_at(1, 31)))
        assert component.commands == [("a", "off", 0)], (published, component.commands)


def test_number_change_mid_tick_keeps_a_held_charger():
    """A stopped charger given another car mid-tick is not let go because Octopus drives its old car: the next tick judges it by the new one."""
    component = _discovered({"a": 0, "b": 1})
    component.args["octopus_intelligent_slot"] = [None, "binary_sensor.octopus_dispatching"]
    component.sensors["binary_sensor.octopus_dispatching"] = {"is_charger": False, "is_vehicle": True}
    component.charger_control_state["b"] = False
    _plan(component, 0, [])
    send = component.charger_control_send

    async def renumber_then_send(handle, charge, car_n):
        """The coordinator takes car 1 from the second charger while the first is sent its command."""
        component.cars["b"] = (0, _at(1, 30))
        await send(handle, charge, car_n)

    component.charger_control_send = renumber_then_send
    run_async(component.charger_control_tick(_at(1, 31)))
    assert component.commands == [("a", "off", 0)] and component.charger_control_state["b"] is False, component.commands


def test_number_change_keeps_a_held_charger_recoverable():
    """A stopped charger given another car stays stopped until a newer plan, then follows it; given no car, it is released."""
    component = _discovered({"a": 0})
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_at(1, 30)))
    assert component.commands == [("a", "off", 0)], component.commands

    component.cars["a"] = (1, _at(1, 30))
    run_async(component.charger_control_tick(_at(1, 31)))
    assert component.commands == [("a", "off", 0)] and component.charger_control_state == {"a": False}, component.commands
    component.base.car_plan_published = _at(1, 35)
    run_async(component.charger_control_tick(_at(1, 36)))
    assert component.commands[1:] == [("a", "on", 1)], component.commands

    component.cars["a"] = (None, _at(1, 40))
    run_async(component.charger_control_tick(_at(1, 41)))
    assert component.commands[2:] == [("a", "release", True)] and component.charger_control_state == {}, component.commands


def test_no_car_released_with_no_plan_read():
    """A held charger known to have no car is let go even when no plan has ever been read."""
    component = _discovered({"a": None})
    component.base.car_plan_published = None
    component.charger_control_state["a"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "release", False)] and component.charger_control_state == {}, component.commands


def test_unplugged_released_without_a_plan():
    """Unplugging releases a held charger before a ready plan, and with no plan read at all."""
    for planned in (True, False):
        component = _discovered({"a": 0})
        component.cars["a"] = (0, _at(1, 30))
        if planned:
            _plan(component, 0, [])
        component.charger_control_state["a"] = False
        run_async(component.charger_control_tick(_at(1, 31)))
        assert component.commands == [], component.commands
        component.chargers[0].unplugged = True
        run_async(component.charger_control_tick(_at(1, 32)))
        assert component.commands == [("a", "release", False)] and component.charger_control_state == {}, (planned, component.commands)


def test_handed_to_octopus_without_a_ready_plan():
    """A held charger given a car whose charger Octopus drives is handed over at once, a stop left for Octopus."""
    component = _discovered({"a": 1})
    component.cars["a"] = (1, _at(1, 30))
    component.args["octopus_intelligent_slot"] = [None, "binary_sensor.octopus_dispatching"]
    component.sensors["binary_sensor.octopus_dispatching"] = {"is_charger": True}
    component.charger_control_state["a"] = False
    run_async(component.charger_control_tick(_at(1, 31)))
    assert component.commands == [] and component.charger_control_state == {}, component.commands


def test_held_charger_waits_when_a_ready_plan_cannot_be_read():
    """A held charger is not stopped because its car's slot sensor has gone missing before it was ever read."""
    component = _discovered({"a": 0})
    component.charger_control_state["a"] = True
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [] and component.charger_control_state == {"a": True}, component.commands


def test_untold_charger_is_neither_driven_nor_released():
    """A charger the coordinator has not answered for is left as it is, control on or off - but read only still releases it."""
    component = _discovered({"a": 0, "b": 1})
    del component.cars["b"]
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    component.charger_control_state["b"] = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0)], component.commands
    component.charger_control_active = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands[1:] == [("a", "release", False)] and component.charger_control_state == {"b": False}, component.commands
    component.charger_control_active = True
    component.args["set_read_only"] = True
    run_async(component.charger_control_tick(_now()))
    assert component.commands[2:] == [("b", "release", False)] and component.charger_control_state == {}, component.commands


def test_charger_without_a_device_id_is_untold():
    """A component that does not name its charger to discovery has it left alone, never taken for one with no car."""
    component = _discovered({"a": 0})
    component.charger_control_device_id = lambda key, handle: CarChargerControl.charger_control_device_id(component, key, handle)
    _plan(component, 0, [])
    component.charger_control_state["a"] = True
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [] and component.charger_control_state == {"a": True}, component.commands


def test_control_off_releases_by_the_given_car():
    """With control off a held charger is handed to Octopus or released by the car it was given, not its position."""
    component = _discovered({"a": 1, "b": 0, "c": None})
    component.args["octopus_intelligent_slot"] = [None, "binary_sensor.octopus_dispatching"]
    component.sensors["binary_sensor.octopus_dispatching"] = {"is_charger": True}
    component.charger_control_state.update({"a": False, "b": False, "c": False})
    component.charger_control_active = False
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("b", "release", False), ("c", "release", False)], component.commands
    assert component.charger_control_state == {}, component.charger_control_state


def test_car_at_or_past_num_cars_is_released():
    """A car the live num_cars setting does not reach has no plan, so its charger is released; what is not a number counts as none."""
    for num_cars, driven in ((2, True), ("2", True), (1, False), ("two", False), (None, False)):
        component = _discovered({"a": 1})
        component.args["num_cars"] = num_cars
        component.charger_control_state["a"] = False
        _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
        run_async(component.charger_control_tick(_now()))
        assert component.commands == ([("a", "on", 1)] if driven else [("a", "release", False)]), (num_cars, component.commands)


def test_octopus_verdict_forgotten_on_change():
    """A number change drops why the old and the new car were left alone and how long they had waited, and no other car's."""
    component = _discovered({"a": 0, "b": 2})
    component.args["num_cars"] = 3
    run_async(component.charger_control_tick(_now()))
    since = datetime.datetime.now()
    # Still to find its devices, so the waits are not cleared
    component.base.components = FakeComponents(FakeOctopus(configured=False))
    for cache, value in ((component.charger_control_octopus_cars, "discovering"), (component.charger_control_discovery_since, since - datetime.timedelta(hours=1))):
        cache.update({0: value, 1: value, 2: value})
    component.cars["a"] = (1, _now())
    component.charger_control_state["a"] = False
    run_async(component.charger_control_tick(_now()))
    # The new car starts a wait of its own, rather than being released as overdue on the last one's
    assert component.commands == [] and component.charger_control_state == {"a": False}, component.commands
    assert component.charger_control_octopus_cars == {1: "discovering", 2: "discovery_failed"}, component.charger_control_octopus_cars
    assert set(component.charger_control_discovery_since) == {1, 2} and component.charger_control_discovery_since[1] >= since, component.charger_control_discovery_since


def test_force_hold_waits_for_a_ready_plan():
    """A force hold does not start on cancelled slots from before the number was given, and is on the car given."""
    component = _discovered({"a": 1})
    component.cars["a"] = (1, _at(1, 50))
    _cancel(component, 1, [("06-01 02:00:00", "06-01 02:30:00")])
    component.base.car_plan_published = _at(1, 50)
    run_async(component.charger_control_tick(_at(1, 55)))
    assert component.commands == [] and component.charger_control_force_holds == {}, component.commands
    component.base.car_plan_published = _at(1, 55)
    assert component.charger_control_force_hold_busy(_at(1, 56)) is True
    run_async(component.charger_control_tick(_at(1, 56)))
    assert component.commands == [("a", "force_pause")], component.commands
    assert component.base.car_force_hold_until == {1: _at(2, 30)}, component.base.car_force_hold_until


def test_number_change_mid_tick_starts_no_force_hold():
    """A charger given another car while the one before it is paused is not force-held for its old car's cancelled slot, even with a newer plan out."""
    component = _discovered({"a": 0, "b": 1})
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    _cancel(component, 1, [("06-01 02:00:00", "06-01 02:30:00")])
    pause = component.charger_control_force_pause

    async def renumber_then_pause(handle, saved):
        """The coordinator takes car 1 from the second charger, and a newer plan is published, while the first is paused."""
        component.cars["b"] = (2, _at(1, 59))
        component.base.car_plan_published = _at(2, 0)
        return await pause(handle, saved)

    component.charger_control_force_pause = renumber_then_pause
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.commands == [("a", "force_pause")] and set(component.charger_control_force_holds) == {"a"}, component.commands
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until


def test_number_change_mid_tick_keeps_a_force_hold():
    """A hold under way goes on being kept, and is handed back, when its charger is given another car mid-tick - only not extended into the old car's next slot."""
    component = _discovered({"a": 0, "b": 1})
    for car_n in (0, 1):
        _cancel(component, car_n, [("06-01 02:00:00", "06-01 02:30:00")])
    for charger in component.chargers:
        # Never confirms it stopped, so each tick pauses it again
        charger.stop_after = 99
    run_async(component.charger_control_tick(_at(2, 0)))
    pause = component.charger_control_force_pause

    async def renumber_then_pause(handle, saved):
        """The chargers swap numbers, and a newer plan is published, while the first is paused."""
        if handle.key == "a":
            component.cars = {"a": (1, _at(2, 5)), "b": (0, _at(2, 5))}
            component.base.car_plan_published = _at(2, 10)
            _cancel(component, 1, [("06-01 02:00:00", "06-01 03:00:00")])
        return await pause(handle, saved)

    component.charger_control_force_pause = renumber_then_pause
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands[2:] == [("a", "force_pause"), ("b", "force_pause")], component.commands
    assert component.base.car_force_hold_until == {0: _at(2, 30), 1: _at(2, 30)}, component.base.car_force_hold_until
    _cancel(component, 1, [])
    run_async(component.charger_control_tick(_at(2, 30)))
    assert component.commands[4:] == [("a", "force_resume"), ("b", "force_resume")] and component.base.car_force_hold_until == {}, component.commands


def test_force_hold_moves_with_its_car():
    """A hold follows its charger to the new number, the planner hears it for that car alone, and it waits for a ready plan to extend."""
    storage = FakeStorage()
    component = _discovered({"a": 0}, storage=storage)
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    _cancel(component, 1, [("06-01 02:30:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until

    component.cars["a"] = (1, _at(2, 5))
    run_async(component.charger_control_tick(_at(2, 6)))
    assert component.base.car_force_hold_until == {1: _at(2, 30)}, component.base.car_force_hold_until
    assert storage.saved[("fake", "control_state")]["force_holds"]["a"]["car"] == 1, storage.saved
    component.base.car_plan_published = _at(2, 10)
    run_async(component.charger_control_tick(_at(2, 11)))
    assert component.base.car_force_hold_until == {1: _at(3, 0)}, component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(3, 0)))
    assert component.commands == [("a", "force_pause"), ("a", "force_resume")], component.commands
    assert component.base.car_force_hold_until == {} and component.charger_control_force_holds == {}


def test_force_holds_that_swap_cars():
    """Two held chargers that swap numbers both stay held for the planner, each until its own end."""
    component = _discovered({"a": 0, "b": 1})
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    _cancel(component, 1, [("06-01 02:00:00", "06-01 03:00:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    assert component.base.car_force_hold_until == {0: _at(2, 30), 1: _at(3, 0)}, component.base.car_force_hold_until
    component.cars = {"a": (1, _at(2, 5)), "b": (0, _at(2, 5))}
    run_async(component.charger_control_tick(_at(2, 6)))
    assert component.base.car_force_hold_until == {0: _at(3, 0), 1: _at(2, 30)}, component.base.car_force_hold_until


def test_force_tick_moves_a_hold_with_its_car():
    """With Predbat-led control off, a hold still follows its charger to the new number."""
    component = _discovered({"a": 0})
    component.charger_control_active = False
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    run_async(component.charger_control_force_tick(_at(2, 0)))
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until
    component.cars["a"] = (1, _at(2, 5))
    run_async(component.charger_control_force_tick(_at(2, 6)))
    assert component.base.car_force_hold_until == {1: _at(2, 30)}, component.base.car_force_hold_until
    assert component.commands == [("a", "force_pause")], component.commands


def _two_components():
    """Two components with one charger each on one base: "a" is car 0 and "b" car 1."""
    first, second = _discovered({"a": 0}), _discovered({"b": 1})
    second.base = first.base
    return first, second


def test_force_holds_that_swap_cars_between_components():
    """Two components whose held chargers swap cars never clear each other's hold for the planner, their ends the same or not."""
    for first_end in ((2, 30), (3, 0)):
        first, second = _two_components()
        for component in (first, second):
            _cancel(component, 0, [("06-01 02:00:00", "06-01 {:02d}:{:02d}:00".format(*first_end))])
            _cancel(component, 1, [("06-01 02:00:00", "06-01 03:00:00")])
            run_async(component.charger_control_tick(_at(2, 0)))
        assert first.base.car_force_hold_until == {0: _at(*first_end), 1: _at(3, 0)}, first.base.car_force_hold_until
        first.cars = {"a": (1, _at(2, 5))}
        second.cars = {"b": (0, _at(2, 5))}
        run_async(first.charger_control_tick(_at(2, 6)))
        run_async(second.charger_control_tick(_at(2, 6)))
        assert first.base.car_force_hold_until == {0: _at(3, 0), 1: _at(*first_end)}, (first_end, first.base.car_force_hold_until)


def test_hand_back_leaves_another_components_hold():
    """A hand-back that confirms once another component holds that car leaves the other hold; its own few minutes are cleared."""
    first, second = _two_components()
    for component in (first, second):
        for car_n in (0, 1):
            _cancel(component, car_n, [("06-01 02:00:00", "06-01 03:00:00")])
        run_async(component.charger_control_tick(_at(2, 0)))
    first.chargers[0].handed_back = False
    first.cars = {"a": (None, _at(2, 5))}
    run_async(first.charger_control_tick(_at(2, 6)))
    second.cars = {"b": (0, _at(2, 5))}
    run_async(second.charger_control_tick(_at(2, 6)))
    assert first.base.car_force_hold_until == {0: _at(3, 0)}, first.base.car_force_hold_until
    first.chargers[0].handed_back = True
    run_async(first.charger_control_tick(_at(2, 7)))
    assert first.charger_control_force_holds == {} and first.base.car_force_hold_until == {0: _at(3, 0)}, first.base.car_force_hold_until

    # The other way round: what the hand-back itself published last is cleared once it confirms
    second.chargers[0].handed_back = False
    second.cars = {"b": (None, _at(2, 8))}
    run_async(second.charger_control_tick(_at(2, 9)))
    assert 0 in first.base.car_force_hold_until and first.base.car_force_hold_until[0] < _at(3, 0), first.base.car_force_hold_until
    second.chargers[0].handed_back = True
    run_async(second.charger_control_tick(_at(2, 10)))
    assert first.base.car_force_hold_until == {}, first.base.car_force_hold_until


def test_restarted_component_clears_its_own_old_hold():
    """A component restarted within one Predbat run still clears what it published before, when its charger has another car now."""
    storage = FakeStorage()
    component = _discovered({"a": 0}, storage=storage)
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    restarted = _discovered({"a": 1}, storage=storage)
    restarted.base = component.base
    run_async(restarted.charger_control_tick(_at(2, 6)))
    assert restarted.base.car_force_hold_until == {1: _at(2, 30)}, restarted.base.car_force_hold_until


def test_force_hold_moving_leaves_another_hold_on_its_old_car():
    """A hold that moves on does not clear its old car for the planner while an unlisted charger's hold is still on that car."""
    component = _discovered({"a": 0, "b": 1})
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    component.chargers = component.chargers[1:]
    component.cars = {"b": (0, _at(1, 0))}
    component.base.car_plan_published = _at(2, 0)
    run_async(component.charger_control_tick(_at(2, 5)))
    component.cars = {"b": (1, _at(2, 5))}
    run_async(component.charger_control_tick(_at(2, 6)))
    assert component.base.car_force_hold_until == {0: _at(2, 30), 1: _at(2, 30)}, component.base.car_force_hold_until


def test_force_hold_restored_with_an_old_number():
    """A hold saved under another number by an earlier run moves to the car its charger has now."""
    end = _at(2, 30).astimezone(datetime.timezone.utc).isoformat()
    storage = FakeStorage({("fake", "control_state"): {"enabled": True, "force_holds": {"a": {"car": 0, "end": end, "saved": {"was": "on"}, "stopped": True, "warned": False}}}})
    component = _discovered({"a": 1}, storage=storage)
    component.base.car_plan_published = None
    component.chargers[0].stop_after = 0
    run_async(component.charger_control_tick(_at(2, 10)))
    assert component.commands == [] and component.base.car_force_hold_until == {1: _at(2, 30)}, component.base.car_force_hold_until
    run_async(component.charger_control_tick(_at(2, 30)))
    assert component.commands == [("a", "force_resume")] and component.base.car_force_hold_until == {}, component.commands


def test_force_hold_handed_back_when_its_car_goes():
    """A held charger given no car is handed back at once, without dropping the hold of the charger that took its number."""
    component = _discovered({"b": 1, "a": 0})
    _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
    _cancel(component, 1, [("06-01 02:00:00", "06-01 02:30:00")])
    run_async(component.charger_control_tick(_at(2, 0)))
    component.cars = {"b": (0, _at(2, 5)), "a": (None, _at(2, 5))}
    run_async(component.charger_control_tick(_at(2, 6)))
    assert _force_commands(component)[2:] == [("a", "force_resume")], component.commands
    assert set(component.charger_control_force_holds) == {"b"}, component.charger_control_force_holds
    assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until


def test_untold_force_hold_runs_to_its_end():
    """A hold on a charger the coordinator stops answering for runs on, is not extended, and is handed back at its end or when not wanted."""
    for wanted in (True, False):
        component = _discovered({"a": 0})
        _cancel(component, 0, [("06-01 02:00:00", "06-01 02:30:00")])
        run_async(component.charger_control_tick(_at(2, 0)))
        component.cars = {}
        _cancel(component, 0, [("06-01 02:00:00", "06-01 03:00:00")])
        run_async(component.charger_control_tick(_at(2, 10)))
        assert component.commands == [("a", "force_pause")], component.commands
        assert component.base.car_force_hold_until == {0: _at(2, 30)}, component.base.car_force_hold_until
        assert component.charger_control_force_hold_busy(_at(2, 10)) is True
        component.args["car_charging_cancel_for_export"] = wanted
        run_async(component.charger_control_tick(_at(2, 30) if wanted else _at(2, 11)))
        assert component.commands == [("a", "force_pause"), ("a", "force_resume")], component.commands
        assert component.charger_control_force_holds == {} and component.base.car_force_hold_until == {}


def test_guest_charging_follows_the_given_car():
    """The planner hears of a guest on the car the charger was given, and the unplug of a charger with no car does not end it."""
    component = _discovered({"a": None, "b": 1})
    component.base.car_charging_guest = {}
    component.charger_control_guest = True
    for connected in (False, True, False):
        component.chargers[0].connected = connected
        run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is True and component.base.car_charging_guest == {1: "Fake"}, component.base.car_charging_guest
    for connected in (False, True, False):
        component.chargers[1].connected = connected
        run_async(component.charger_control_tick(_now()))
    assert component.charger_control_guest is False


def test_discovery_off_is_positional():
    """With discovery off a charger's place in the list is its car, whatever the coordinator says and whenever the plan was published."""
    component = FakeComponent([FakeCharger("a"), FakeCharger("b"), FakeCharger("c")])
    assert component.charger_control_discovery is False
    component.base.num_cars = 2
    component.cars = {"a": (1, _at(1, 25)), "b": (None, _at(1, 25)), "c": (0, _at(1, 25))}
    assert [(car_n, key) for car_n, key, _handle in component.charger_control_assignments()] == [(0, "a"), (1, "b"), (None, "c")]
    _plan(component, 0, [])
    _plan(component, 1, [("06-01 01:00:00", "06-01 02:00:00")])
    run_async(component.charger_control_tick(_now()))
    assert component.commands == [("a", "off", 0), ("b", "on", 1)], component.commands


def run_car_charger_control_tests(my_predbat=None):
    """Run the shared charger control tests. Returns True on failure."""
    print("**** Running car charger control tests ****")
    test_held_chargers_survive_a_restart()
    test_restored_hold_released_when_control_is_off()
    test_stop_recorded_before_it_is_sent()
    test_deferred_release_is_kept_quietly()
    test_unplug_releases_a_stopped_charger()
    test_restored_hold_is_reapplied_once()
    test_unplugged_charger_is_not_driven()
    test_held_charger_released_when_unplugged_either_way()
    test_restored_hold_waits_for_its_plan()
    test_failed_save_is_retried()
    test_control_off_hands_an_octopus_charger_to_octopus()
    test_failed_load_is_retried_by_the_tick()
    test_no_plan_sends_nothing()
    test_on_inside_window_off_outside()
    test_empty_plan_stops()
    test_each_charger_follows_its_own_car()
    test_car_whose_plan_is_not_published_yet_is_left_alone()
    test_charger_without_a_car_is_left_alone()
    test_charger_whose_car_goes_is_released()
    test_disconnected_charger_is_left_alone()
    test_drift_is_reapplied()
    test_read_only_releases_once_and_resumes()
    test_read_only_comes_from_the_setting_and_axle()
    test_switch_off_releases_and_persists()
    test_storage_failures_fail_soft()
    test_storage_save_returning_false_is_a_failed_save()
    test_no_switch_without_storage_settings()
    test_failed_release_is_retried()
    test_one_refusing_charger_does_not_block_the_others()
    test_inactive_does_nothing()
    test_parse_control_setting()
    test_octopus_rule_without_octopus_drives()
    test_octopus_rule_car_integrated_drives()
    test_octopus_rule_car_integrated_left_alone_by_default()
    test_octopus_rule_charge_point_hands_off_without_starting()
    test_octopus_rule_charge_point_releases_a_running_charger()
    test_octopus_rule_car_integrated_follows_the_dispatch_sensor()
    test_dispatch_times_judged_against_the_clock()
    test_smart_control_off_ignores_planned_dispatches()
    test_planned_slot_sensor_replaces_the_slot_sensor_plan()
    test_smart_control_off_keeps_the_planned_slot_sensor_plan()
    test_planned_slot_sensor_camel_case_attributes_are_read()
    test_octopus_charger_filtered_through_a_planned_sensor()
    if my_predbat:
        test_dispatches_the_planned_sensor_drops_get_the_day_rate(my_predbat)
    test_charger_filters_dispatches_wherever_predbat_drives_it()
    test_planned_sensor_rule_is_the_car_plans()
    test_is_charger_that_has_lost_its_value_is_not_a_no()
    test_guest_switch_toggle()
    test_octopus_rule_explicit_true_never_overrides_a_charge_point()
    test_octopus_rule_unknown_hands_off_unless_told()
    test_octopus_rule_waits_for_octopus_discovery()
    test_octopus_rule_does_not_wait_without_octopus_automatic()
    test_octopus_rule_waits_for_kraken()
    test_octopus_rule_discovery_wait_is_bounded()
    test_octopus_rule_discovery_wait_is_per_car()
    test_octopus_rule_cannot_tell_releases_a_held_charger()
    test_octopus_rule_unmatched_regex_is_not_a_sensor()
    test_octopus_rule_other_slot_owner_hands_off()
    test_octopus_rule_per_car()
    test_octopus_rule_other_slot_owner_second_car()
    test_unpublished_plan_dispatch_charge_stops_when_the_dispatch_ends()
    test_plan_that_goes_missing_keeps_its_last_windows()
    test_guest_charging_releases_and_resumes()
    test_guest_charging_ends_when_the_car_is_unplugged()
    test_guest_charging_survives_the_owner_unplugging()
    test_guest_charging_times_out()
    test_no_guest_switch_without_a_prefix()
    test_force_hold_waits_for_the_lead_time()
    test_force_tick_holds_without_control()
    test_force_tick_wanted()
    test_force_tick_publishes_guest_without_control()
    test_force_tick_ends_guest_on_time_without_control()
    test_force_hold_needs_the_switch_and_no_read_only()
    test_force_hold_skips_unplugged_and_incapable()
    test_force_hold_repeats_pause_until_stopped()
    test_force_hold_pauses_again_when_no_longer_stopped()
    test_force_hold_is_committed()
    test_force_hold_extends_into_a_touching_window()
    test_force_hold_resume_retried_until_handed_back()
    test_force_hold_refused_resume_is_retried()
    test_force_hold_refused_resume_does_not_stop_the_plan()
    test_force_hold_survives_a_restart()
    test_force_hold_restored_before_its_end_carries_on()
    test_force_hold_bad_saved_record_is_dropped()
    test_force_hold_switch_off_hands_back_at_once()
    test_force_hold_not_while_guest_charging()
    test_force_hold_handed_back_once_the_charger_cannot_be_held()
    test_force_hold_warns_once_after_the_safety_margin()
    test_force_held_charger_is_not_driven_by_the_plan()
    test_force_hold_runs_with_control_off()
    test_force_hold_sets_and_clears_base_hold_until()
    test_stop_withdraws_guest_cars()
    test_force_hold_busy()
    test_end_force_hold_drops_without_a_resume()
    test_drop_force_hold_tolerates_a_hold_already_gone()
    test_cancelled_windows_are_merged()
    test_force_hold_pauses_again_when_wanted_mid_hand_back()
    test_force_hold_until_kept_while_hand_back_unconfirmed()
    test_force_hold_publishes_new_dicts()
    test_force_hold_needs_the_base_hold_until()
    test_force_hold_on_an_unlisted_charger()
    test_force_hold_unlisted_leaves_another_chargers_hold_on_the_car()
    test_ended_force_hold_survives_a_restart()
    test_two_components_follow_their_own_cars()
    test_no_command_before_a_newer_plan()
    test_plan_published_mid_tick_waits_for_its_windows()
    test_number_change_mid_tick_sends_nothing()
    test_number_change_mid_tick_keeps_a_held_charger()
    test_number_change_keeps_a_held_charger_recoverable()
    test_no_car_released_with_no_plan_read()
    test_unplugged_released_without_a_plan()
    test_handed_to_octopus_without_a_ready_plan()
    test_held_charger_waits_when_a_ready_plan_cannot_be_read()
    test_untold_charger_is_neither_driven_nor_released()
    test_charger_without_a_device_id_is_untold()
    test_control_off_releases_by_the_given_car()
    test_car_at_or_past_num_cars_is_released()
    test_octopus_verdict_forgotten_on_change()
    test_force_hold_waits_for_a_ready_plan()
    test_number_change_mid_tick_starts_no_force_hold()
    test_number_change_mid_tick_keeps_a_force_hold()
    test_force_hold_moves_with_its_car()
    test_force_holds_that_swap_cars()
    test_force_tick_moves_a_hold_with_its_car()
    test_force_holds_that_swap_cars_between_components()
    test_hand_back_leaves_another_components_hold()
    test_restarted_component_clears_its_own_old_hold()
    test_force_hold_moving_leaves_another_hold_on_its_old_car()
    test_force_hold_restored_with_an_old_number()
    test_force_hold_handed_back_when_its_car_goes()
    test_untold_force_hold_runs_to_its_end()
    test_guest_charging_follows_the_given_car()
    test_discovery_off_is_positional()
    return False
