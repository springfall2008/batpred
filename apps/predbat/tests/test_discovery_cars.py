# fmt: off
# pylint: disable=line-too-long
"""Unit tests for the coordinator's car pass: chargers opting in, the car settings written, and what each charger is told.

The coordinator is real; the base and the component registry are the small stubs of test_discovery_automatic.py.
"""

import copy
import functools
import itertools
import os
from datetime import datetime, timedelta, timezone
from unittest import mock

import yaml

from component_base import ComponentBase
from config import CONFIG_ITEMS
from coordinator import charger_record, charger_with_stub_car, validate_report
from fetch import Fetch
from gecloud import GECloudDirect
from hypervolt import HypervoltAPI
from mock_base import CoordinatorHarness, MockBase
from myenergi import DEVICE_KIND_ZAPPI, MyEnergiAPI, normalise_direct_device
from ohme import ENERGY_TODAY_ENTITY, POWER_WATTS_ENTITY, OhmeAPI
from tests import test_alphaess_publish as alphaess_stubs
from tests import test_gateway as hub_stubs
from tests import test_ge_cloud as ge_stubs
from tests import test_hypervolt as hypervolt_stubs
from tests import test_myenergi as myenergi_stubs
from tests import test_ohme as ohme_stubs
from tests import test_sigenergy as sigenergy_stubs
from tests import test_wallbox as wallbox_stubs
from tests.test_discovery_automatic import _Base, _Components, _record
from tests.test_infra import run_async
from userinterface import UserInterface
from wallbox import WallboxAPI, normalise_charger

START = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)

HAND_WIRED = {
    "car_charging_planned": "binary_sensor.hand_connected",
    "car_charging_plugged": "binary_sensor.hand_plugged",
    "car_charging_now": "binary_sensor.hand_charging",
    "car_charging_energy": "sensor.hand_energy",
    "car_charging_power": "sensor.hand_power",
}


class _CarBase(_Base):
    """A _Base with the cycle's clock and the set of apps.yaml entries discovery has replaced, and optionally a setting whose write fails."""

    def __init__(self, args=None, apps_yaml=None):
        """Seed as _Base, at the start of a cycle."""
        super().__init__(args=args, apps_yaml=apps_yaml)
        self.now_utc = START
        self.apps_yaml_overridden = set()
        self.fail_arg = None
        self.entities = {}

    def set_arg(self, arg, value, index=None):
        """As _Base.set_arg, raising for the one setting a test wants to fail."""
        if arg == self.fail_arg:
            raise RuntimeError("cannot write " + arg)
        super().set_arg(arg, value, index=index)

    def get_state_wrapper(self):
        """Every entity, as PredBat gives with no entity id."""
        return self.entities

    def resolve_arg_re(self, arg, arg_value, state_keys):
        """PredBat's own."""
        return UserInterface.resolve_arg_re(self, arg, arg_value, state_keys)


class _Component(ComponentBase):
    """The smallest component, for the ComponentBase wrappers."""

    def initialize(self, **kwargs):
        """Nothing to set up."""

    async def run(self, seconds, first):
        """Never run."""
        return True


def _setup(args=None, apps_yaml=None, started=True):
    """(base, coordinator) with a real Coordinator on a _CarBase, by default once Predbat's start up has run its own pass."""
    base = _CarBase(args=args, apps_yaml=apps_yaml)
    registry = _Components(base, {})
    if started:
        registry.coordinator.configure()
    return base, registry.coordinator


def _entities(name):
    """The car bindings of one charger of `name`."""
    ids = {
        "car_charging_planned": "binary_sensor.{}_connected",
        "car_charging_plugged": "binary_sensor.{}_plugged",
        "car_charging_energy": "sensor.{}_energy",
        "car_charging_power": "sensor.{}_power",
    }
    return {setting: {"entity_id": entity_id.format(name), "access": "r"} for setting, entity_id in ids.items()}


def _charger_report(name, serial=None, connection=None, entities=None):
    """A report of one charger, `name`:1, with its stub car."""
    charger, car = charger_with_stub_car(name + ":1", hardware_ids={"serial": serial or name + "-serial"}, entities=_entities(name) if entities is None else entities, connection=connection)
    return {"automatic": True, "chargers": [charger], "cars": [car]}


def _energy_report(name):
    """A report of one charger that knows its energy and power but no car."""
    entities = {key: value for key, value in _entities(name).items() if key in ("car_charging_energy", "car_charging_power")}
    return {"automatic": True, "chargers": [charger_record(name + ":1", entities=entities)]}


def _join(coordinator, name, report=None, **options):
    """Opt `name` in for its chargers and report them."""
    coordinator.allow_automatic_chargers(name, **options)
    coordinator.report(name, _charger_report(name) if report is None else report)


def _car_writes(base):
    """The settings written so far."""
    return [arg for arg, _, _ in base.set_calls]


def test_two_integrations_both_added():
    """Whichever reports first, both chargers are in every list at the same number and num_cars is 2."""
    for order in (("wallbox", "hypervolt"), ("hypervolt", "wallbox")):
        base, coordinator = _setup(args={"num_cars": 1})
        for name in order:
            _join(coordinator, name, keep_user_settings=("car_charging_now",))
        assert base.args["car_charging_planned"] == ["binary_sensor.hypervolt_connected", "binary_sensor.wallbox_connected"], base.args
        assert base.args["car_charging_plugged"] == ["binary_sensor.hypervolt_plugged", "binary_sensor.wallbox_plugged"], base.args
        assert base.args["car_charging_now"] == ["sensor.hypervolt_power", "sensor.wallbox_power"], base.args
        assert base.args["car_charging_energy"] == ["sensor.hypervolt_energy", "sensor.wallbox_energy"], base.args
        assert base.args["car_charging_power"] == ["sensor.hypervolt_power", "sensor.wallbox_power"], base.args
        assert base.args["num_cars"] == 2
        assert coordinator.charger_car("hypervolt", "hypervolt:1")[0] == 0
        assert coordinator.charger_car("wallbox", "wallbox:1")[0] == 1
        assert base.log_messages.count("Coordinator: num_cars raised from 1 to 2") == 1, base.log_messages
        assert "Coordinator: car 1 is charger wallbox:1 (wallbox)" in base.log_messages, base.log_messages
    print("PASS: two integrations both added")
    return 0


def test_unchanged_report_writes_nothing():
    """A repeated report, and an explicit pass, write nothing and log nothing new."""
    base, coordinator = _setup(args={"num_cars": 1})
    _join(coordinator, "wallbox")
    calls, lines = list(base.set_calls), len(base.log_messages)
    assert calls
    coordinator.report("wallbox", _charger_report("wallbox"))
    coordinator.configure()
    assert base.set_calls == calls, base.set_calls[len(calls):]
    assert base.log_messages[lines:] == ["Coordinator: wallbox reported 1 chargers, 1 cars"], base.log_messages[lines:]
    # A single value written by something else, the same as the list of one, is left as it is
    base.args["car_charging_planned"] = "binary_sensor.wallbox_connected"
    coordinator.configure()
    assert base.set_calls == calls, base.set_calls[len(calls):]
    print("PASS: unchanged report writes nothing")
    return 0


def test_number_change_updates_its_time():
    """A charger's time is when its own answer last changed, on the cycle's clock."""
    base, coordinator = _setup()
    _join(coordinator, "wallbox")
    assert coordinator.charger_car("wallbox", "wallbox:1") == (0, START)
    base.now_utc = START + timedelta(minutes=5)
    coordinator.configure()
    assert coordinator.charger_car("wallbox", "wallbox:1") == (0, START)
    _join(coordinator, "hypervolt")
    assert coordinator.charger_car("wallbox", "wallbox:1") == (1, START + timedelta(minutes=5))
    assert coordinator.charger_car("hypervolt", "hypervolt:1") == (0, START + timedelta(minutes=5))
    base.now_utc = START + timedelta(minutes=10)
    _join(coordinator, "zappi")
    assert coordinator.charger_car("wallbox", "wallbox:1") == (1, START + timedelta(minutes=5))
    assert coordinator.charger_car("zappi", "zappi:1") == (2, START + timedelta(minutes=10))
    # A car to no car is a change of answer too
    base.now_utc = START + timedelta(minutes=15)
    coordinator.allow_automatic_chargers("zappi", device_ids=())
    assert coordinator.charger_car("zappi", "zappi:1") == (None, START + timedelta(minutes=15))
    print("PASS: a number change updates its time")
    return 0


def test_charger_car_answers():
    """None for not told (not opted in, not reported, waiting); (None, time) for no car (standby, over the limit, not offered, energy only)."""
    base, coordinator = _setup()
    coordinator.report("wallbox", _charger_report("wallbox"))
    assert coordinator.charger_car("wallbox", "wallbox:1") is None, "not opted in"
    coordinator.allow_automatic_chargers("wallbox")
    assert coordinator.charger_car("wallbox", "wallbox:2") is None, "not in the report"

    # Waiting for an entity: not told yet
    waiting = {key: value for key, value in _entities("zappi").items() if key != "car_charging_plugged"}
    _join(coordinator, "zappi", report=_charger_report("zappi", entities=waiting))
    assert coordinator.charger_car("zappi", "zappi:1") is None
    assert "Coordinator: charger zappi:1 (zappi) is waiting for its entities before it is given a car" in base.log_messages, base.log_messages

    # Standby: the same serial from a source that drives it
    _join(coordinator, "gecloud", report=_charger_report("gecloud", serial="SAME-SERIAL", connection="cloud"))
    _join(coordinator, "gateway", report=_charger_report("gateway", serial="same-serial", connection="local"))
    assert coordinator.charger_car("gecloud", "gecloud:1") == (None, START)
    assert coordinator.charger_car("gateway", "gateway:1")[0] == 0
    assert "Coordinator: charger gecloud:1 (gecloud) is also reported by gateway - configured through gateway" in base.log_messages, base.log_messages
    assert len(base.args["car_charging_planned"]) == 2, base.args

    # Reported but not one the component offers
    _join(coordinator, "ohme", device_ids=("ohme:other",))
    assert coordinator.charger_car("ohme", "ohme:1") == (None, START)

    # No car to plan
    _join(coordinator, "sigenergy", report=_energy_report("sigenergy"))
    assert coordinator.charger_car("sigenergy", "sigenergy:1") == (None, START)

    # Gone from the report
    coordinator.report("wallbox", {"automatic": True})
    assert coordinator.charger_car("wallbox", "wallbox:1") is None
    print("PASS: charger_car answers")
    return 0


def test_over_limit_warns():
    """A ninth charger gets no car, with a warning."""
    base, coordinator = _setup()
    records = [_charger_report("c{}".format(n))["chargers"][0] for n in range(9)]
    _join(coordinator, "many", report={"automatic": True, "chargers": records})
    assert base.args["num_cars"] == 8 and len(base.args["car_charging_planned"]) == 8, base.args
    assert coordinator.charger_car("many", "c8:1") == (None, START)
    assert base.log_messages.count("Warn: Coordinator: charger c8:1 (many) is over the limit of 8 cars - not configured") == 1, base.log_messages
    print("PASS: over the limit warns")
    return 0


def test_not_opted_in_writes_nothing():
    """A charger report from a component that has not opted in changes nothing."""
    base, coordinator = _setup(args={"num_cars": 1})
    coordinator.report("wallbox", _charger_report("wallbox"))
    coordinator.configure()
    assert base.set_calls == [] and base.args == {"num_cars": 1}, base.args
    assert "car" not in coordinator.assemble()["chargers"][0]
    # Nor does an inverter opt-in bring the car pass with it
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111")]})
    assert not [arg for arg in _car_writes(base) if arg.startswith("car_") or arg == "num_cars"], base.set_calls
    print("PASS: not opted in writes nothing")
    return 0


def test_octopus_raising_num_cars_keeps_no_extra_entry():
    """apps.yaml says 1 car and lists a heat pump second; Octopus raising num_cars does not make that entry a car."""
    apps_yaml = {"num_cars": 1, "car_charging_energy": ["sensor.old_charger", "sensor.heat_pump"]}
    base, coordinator = _setup(args=dict(apps_yaml, num_cars=2), apps_yaml=apps_yaml)
    _join(coordinator, "wallbox")
    assert base.args["car_charging_energy"] == ["sensor.wallbox_energy"], base.args
    assert base.args["num_cars"] == 2, "never lowered"
    assert "num_cars" not in _car_writes(base)
    print("PASS: octopus raising num_cars keeps no extra entry")
    return 0


def test_hand_wired_car_kept():
    """A car wired by hand keeps its number, and each entry kept is logged once."""
    apps_yaml = dict({setting: ["sensor.old", entity_id] for setting, entity_id in HAND_WIRED.items()}, num_cars=2)
    base, coordinator = _setup(args=apps_yaml)
    _join(coordinator, "wallbox")
    coordinator.configure()
    for setting, entity_id in HAND_WIRED.items():
        assert base.args[setting][1:] == [entity_id], base.args
        line = "Coordinator: keeping your apps.yaml {} entry for car 1: {}".format(setting, entity_id)
        assert base.log_messages.count(line) == 1, base.log_messages
    assert base.args["num_cars"] == 2 and "num_cars" not in _car_writes(base)
    print("PASS: hand-wired car kept")
    return 0


def _energy_check(base, num_cars):
    """The lines Fetch's car_charging_energy_check() logs for the list as it is now."""
    base.num_cars = num_cars
    base.car_charging_energy_check_logged = None
    lines = len(base.log_messages)
    Fetch.car_charging_energy_check(base)
    return base.log_messages[lines:]


def test_hand_wired_advice_keeps_the_list():
    """With a hand-wired car after the charger's place no message says to delete an entry, which would move that car's into the charger's place."""
    apps_yaml = {"num_cars": 2, "car_charging_planned": ["binary_sensor.old", "binary_sensor.hand"], "car_charging_energy": ["sensor.old_energy", "sensor.hand_energy"]}
    base, coordinator = _setup(args=apps_yaml)
    _join(coordinator, "wallbox")
    coordinator.configure()
    assert base.args["car_charging_planned"] == ["binary_sensor.wallbox_connected", "binary_sensor.hand"], base.args
    assert base.args["car_charging_energy"] == ["sensor.wallbox_energy", "sensor.hand_energy"], base.args
    note = "Note: discovery's own entries replace yours for car 0 in the apps.yaml car_charging_planned list, and your entries after that for the cars you wired up by hand are kept - leave the list as it is"
    assert base.log_messages.count(note) == 1, base.log_messages
    assert base.apps_yaml_overridden == {"car_charging_planned", "car_charging_energy"}, base.apps_yaml_overridden

    lines = _energy_check(base, 2)
    assert len(lines) == 1 and lines[0].startswith("Warn: apps.yaml lists ['sensor.old_energy'] in car_charging_energy but auto-discovery has replaced the list with"), lines
    assert "Do not delete it" in lines[0] and "put sensor.wallbox_energy in place of sensor.old_energy" in lines[0] and "load_exclude_energy" in lines[0], lines
    for line in base.log_messages:
        assert "remove the apps.yaml entry" not in line and "delete it from apps.yaml" not in line, line

    # Still so once the charger has gone, as the lists stay as they were
    coordinator.report("wallbox", {"automatic": True})
    assert "Do not delete it" in _energy_check(base, 2)[0]
    print("PASS: hand-wired advice keeps the list")
    return 0


def test_hand_wired_energy_check_wording():
    """The energy check with hand-wired entries: two chargers' places, a load past the last car, and nothing dropped at all."""
    base, coordinator = _setup(args={"num_cars": 3, "car_charging_energy": ["sensor.old_a", "sensor.old_b", "sensor.hand_energy", "sensor.heat_pump"]})
    _join(coordinator, "wallbox")
    _join(coordinator, "hypervolt")
    assert base.args["car_charging_energy"] == ["sensor.hypervolt_energy", "sensor.wallbox_energy", "sensor.hand_energy"], base.args
    lines = _energy_check(base, 3)
    assert "put sensor.hypervolt_energy in place of sensor.old_a and sensor.wallbox_energy in place of sensor.old_b" in lines[0], lines
    assert "['sensor.heat_pump'] can be deleted, or moved to load_exclude_energy" in lines[0], lines

    # A blank or an re: pattern at the charger's place removed nothing, so there is nothing to replace
    for entry in (None, "re:sensor.no_such_charger"):
        base, coordinator = _setup(args={"num_cars": 2, "car_charging_energy": [entry, "sensor.hand_energy"]})
        _join(coordinator, "wallbox")
        lines = _energy_check(base, 2)
        assert len(lines) == 1 and lines[0].startswith("Note: discovery's own entries replace yours for car 0 in the apps.yaml car_charging_energy list") and lines[0].endswith("leave the list as it is"), lines
    print("PASS: hand-wired energy check wording")
    return 0


def test_same_value_is_not_an_override():
    """apps.yaml already saying what discovery writes, as a list or a single value, gives no note and no record of a replacement."""
    for apps_yaml in (
        {"car_charging_planned": "binary_sensor.wallbox_connected", "car_charging_energy": "sensor.wallbox_energy"},
        {"car_charging_planned": ["binary_sensor.wallbox_connected"], "car_charging_energy": ["sensor.wallbox_energy"]},
        {"num_cars": 2, "car_charging_planned": ["binary_sensor.wallbox_connected", "binary_sensor.hand"], "car_charging_energy": ["sensor.wallbox_energy", "sensor.hand_energy"]},
    ):
        base, coordinator = _setup(args=apps_yaml)
        _join(coordinator, "wallbox")
        assert not [line for line in base.log_messages if line.startswith("Note:")], base.log_messages
        assert base.apps_yaml_overridden == set(), base.apps_yaml_overridden
        assert _energy_check(base, apps_yaml.get("num_cars", 1)) == [], base.log_messages
    # A second charger that makes the lists match what the user wrote takes the first one's record back
    base, coordinator = _setup(args={"num_cars": 2, "car_charging_planned": ["binary_sensor.hypervolt_connected", "binary_sensor.wallbox_connected"]})
    _join(coordinator, "wallbox")
    assert "car_charging_planned" in base.apps_yaml_overridden
    _join(coordinator, "hypervolt")
    assert "car_charging_planned" not in base.apps_yaml_overridden, base.apps_yaml_overridden
    # Without a hand-wired car, a different value still gets the usual note
    base, coordinator = _setup(args={"car_charging_planned": "binary_sensor.old"})
    _join(coordinator, "wallbox")
    assert len([line for line in base.log_messages if line.startswith("Note: apps.yaml sets 'car_charging_planned") and line.endswith("remove the apps.yaml entry to avoid this message")]) == 1, base.log_messages
    print("PASS: same value is not an override")
    return 0


UNCONVERTED = "Warn: Coordinator: {} sets up its car charger itself and is not yet handled by discovery - running it alongside {} is not supported: only one of them is planned, and which one can change"


def _unconverted_lines(base):
    """The warnings logged about a component that sets up its own charger."""
    return [line for line in base.log_messages if "sets up its car charger itself" in line]


def test_unconverted_charger_warns():
    """A component that sets up its charger itself beside a discovered one is warned about once, whichever reports first, and no longer once it opts in."""
    for late in (False, True):
        base, coordinator = _setup()
        if not late:
            coordinator.report("myenergi", _charger_report("myenergi"))
        _join(coordinator, "wallbox")
        if late:
            assert _unconverted_lines(base) == [], base.log_messages
            coordinator.report("myenergi", _charger_report("myenergi"))
        coordinator.configure()
        coordinator.configure()
        lines = _unconverted_lines(base)
        assert len(lines) == 1 and lines[0].startswith(UNCONVERTED.format("myenergi", "wallbox")), base.log_messages

    base, coordinator = _setup()
    _join(coordinator, "myenergi")
    _join(coordinator, "wallbox")
    assert _unconverted_lines(base) == [], base.log_messages
    print("PASS: unconverted charger warns")
    return 0


def test_unconverted_charger_quiet():
    """No warning for a component whose automatic charger setting is off, that has no charger, or with no discovered charger placed."""
    report = _charger_report("gecloud")
    for quiet in (
        dict(report, automatic=False),
        # Its inverters are automatic, its chargers are not
        dict(report, automatic_chargers=False),
        {"automatic": True, "automatic_chargers": True, "inverters": [_record("ce1111g111")]},
        _energy_report("gecloud"),
    ):
        base, coordinator = _setup()
        coordinator.report("gecloud", quiet)
        _join(coordinator, "wallbox")
        assert _unconverted_lines(base) == [], (quiet, base.log_messages)
    base, coordinator = _setup()
    coordinator.report("gecloud", report)
    _join(coordinator, "wallbox", report={"automatic": True})
    assert _unconverted_lines(base) == [], base.log_messages
    # Charger set-up on while its inverters are not automatic
    base, coordinator = _setup()
    coordinator.report("gecloud", dict(report, automatic=False, automatic_chargers=True))
    _join(coordinator, "wallbox")
    assert len(_unconverted_lines(base)) == 1, base.log_messages
    print("PASS: unconverted charger quiet")
    return 0


def test_resulting_config_default_num_cars():
    """The catalogue's resulting configuration shows the no cars a missing num_cars means, and a value that is set."""
    base, coordinator = _setup()
    assert coordinator.assemble()["observations"]["resulting_config"]["num_cars"] == 0
    base.args["num_cars"] = 1
    assert coordinator.assemble()["observations"]["resulting_config"]["num_cars"] == 1
    print("PASS: resulting config default num_cars")
    return 0


def test_car_failure_keeps_inverters():
    """A car pass that fails is undone on its own; the inverter pass's writes stand."""
    base, coordinator = _setup(args={"num_cars": 0})
    base.fail_arg = "num_cars"
    _join(coordinator, "wallbox")
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111")]})
    assert base.args["inverter_type"] == ["GEC"], base.args
    assert base.args["num_cars"] == 0 and not [key for key in base.args if key.startswith("car_")], base.args
    assert coordinator.charger_car("wallbox", "wallbox:1") is None
    assert "Warn: Coordinator: automatic car configuration failed: cannot write num_cars" in base.log_messages, base.log_messages
    print("PASS: car failure keeps inverters")
    return 0


def test_lasting_failure_logged_once():
    """A pass that keeps failing the same way is logged once, as a charger waiting to be told its car asks each cycle; a pass that works starts afresh."""
    base, coordinator = _setup(args={"num_cars": 0})
    line = "Warn: Coordinator: automatic car configuration failed: cannot write num_cars"
    base.fail_arg = "num_cars"
    _join(coordinator, "wallbox")
    coordinator.configure()
    coordinator.configure()
    assert base.log_messages.count(line) == 1, base.log_messages
    base.fail_arg = None
    coordinator.configure()
    assert coordinator.charger_car("wallbox", "wallbox:1")[0] == 0
    base.fail_arg = "num_cars"
    base.args["num_cars"] = 0
    coordinator.configure()
    assert base.log_messages.count(line) == 2, base.log_messages
    print("PASS: lasting failure logged once")
    return 0


def test_inverter_failure_keeps_cars():
    """An inverter pass that fails is undone on its own; the car pass still runs."""
    base, coordinator = _setup()
    base.fail_arg = "inverter_type"
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111")]})
    _join(coordinator, "wallbox")
    assert "Warn: Coordinator: automatic configuration failed: cannot write inverter_type" in base.log_messages, base.log_messages
    assert base.args["car_charging_planned"] == ["binary_sensor.wallbox_connected"], base.args
    assert base.args["num_cars"] == 1 and "inverter_type" not in base.args, base.args
    assert coordinator.charger_car("wallbox", "wallbox:1")[0] == 0
    print("PASS: inverter failure keeps cars")
    return 0


def test_user_now_kept():
    """A car_charging_now the user wrote stays, a blank included, when every charger would keep it."""
    for value in ("binary_sensor.mine", [None]):
        base, coordinator = _setup(args={"car_charging_now": value})
        _join(coordinator, "wallbox", keep_user_settings=("car_charging_now",))
        assert base.args["car_charging_now"] == value, base.args
        assert base.args["car_charging_planned"] == ["binary_sensor.wallbox_connected"]
        assert [line for line in base.log_messages if "keeping your apps.yaml setting" in line and "car_charging_now" in line], base.log_messages
    print("PASS: user car_charging_now kept")
    return 0


def test_kept_setting_restored_when_keepers_remain():
    """When the only charger that would not keep the user's value goes, the user's value comes back."""
    base, coordinator = _setup(args={"car_charging_now": "binary_sensor.mine"})
    _join(coordinator, "wallbox", keep_user_settings=("car_charging_now",))
    _join(coordinator, "gateway")
    assert base.args["car_charging_now"] == ["sensor.gateway_power", "sensor.wallbox_power"], base.args
    coordinator.report("gateway", {"automatic": True})
    assert base.args["car_charging_now"] == "binary_sensor.mine", base.args
    assert "car_charging_now" not in base.apps_yaml_overridden
    print("PASS: kept setting restored when only keepers remain")
    return 0


def test_replaced_energy_still_warns():
    """A heat pump listed with the old charger in car_charging_energy is still recorded as replaced, so Fetch names it."""
    base, coordinator = _setup(args={"car_charging_energy": ["sensor.old_charger", "sensor.heat_pump"]})
    _join(coordinator, "wallbox")
    assert base.args["car_charging_energy"] == ["sensor.wallbox_energy"], base.args
    assert "car_charging_energy" in base.apps_yaml_overridden
    base.num_cars = 1
    base.car_charging_energy_check_logged = None
    Fetch.car_charging_energy_check(base)
    assert "sensor.heat_pump" in base.log_messages[-1] and "load_exclude_energy" in base.log_messages[-1], base.log_messages[-1]
    print("PASS: replaced energy still warns")
    return 0


def test_last_charger_gone_leaves_values():
    """With no chargers left nothing is written, so the last values stay."""
    base, coordinator = _setup(args={"car_charging_energy": "sensor.mine"})
    _join(coordinator, "wallbox")
    calls, args = list(base.set_calls), copy.deepcopy(base.args)
    coordinator.report("wallbox", {"automatic": True})
    assert base.set_calls == calls and base.args == args, base.args
    print("PASS: last charger gone leaves values")
    return 0


def test_energy_only_gone_restores_user_value():
    """When only chargers with no car were placed, their energy and power go back to apps.yaml, or are removed, once they go."""
    base, coordinator = _setup(args={"car_charging_energy": "sensor.mine"})
    _join(coordinator, "alphaess", report=_energy_report("alphaess"))
    assert base.args["car_charging_energy"] == ["sensor.alphaess_energy"] and base.args["car_charging_power"] == ["sensor.alphaess_power"], base.args
    assert "num_cars" not in base.args, "a charger with no car raises nothing"
    assert "car_charging_energy" in base.apps_yaml_overridden
    coordinator.report("alphaess", {"automatic": True})
    assert base.args == {"car_charging_energy": "sensor.mine"}, base.args
    assert "car_charging_energy" not in base.apps_yaml_overridden
    assert base.log_messages.count("Coordinator: car_charging_energy and car_charging_power are back to what apps.yaml gives") == 1, base.log_messages
    print("PASS: energy-only chargers gone restores the user value")
    return 0


def test_alphaess_goes_sigenergy_stays():
    """Of two chargers with no car the one that binds the power goes: the power is no longer its sensor, and the other's energy stays."""
    for power in (None, "sensor.my_power"):
        base, coordinator = _setup(args={"car_charging_power": power} if power else {})
        _join(coordinator, "alphaess", report=_energy_report("alphaess"))
        sigenergy = {"automatic": True, "chargers": [charger_record("sigenergy:1", entities={"car_charging_energy": _entities("sigenergy")["car_charging_energy"]})]}
        _join(coordinator, "sigenergy", report=sigenergy, keep_resolved_user_settings=("car_charging_energy",))
        assert base.args == {"car_charging_energy": ["sensor.alphaess_energy", "sensor.sigenergy_energy"], "car_charging_power": ["sensor.alphaess_power"]}, base.args
        coordinator.report("alphaess", {"automatic": True})
        assert base.args == dict({"car_charging_energy": ["sensor.sigenergy_energy"]}, **({"car_charging_power": power} if power else {})), base.args
        assert base.log_messages.count("Coordinator: car_charging_power is back to what apps.yaml gives") == 1, base.log_messages
        calls, lines = list(base.set_calls), len(base.log_messages)
        coordinator.configure()
        assert base.set_calls == calls and base.log_messages[lines:] == [], base.log_messages[lines:]

    # A last charger with a car leaves its power, whichever chargers with no car stay
    base, coordinator = _setup()
    _join(coordinator, "sigenergy", report=sigenergy)
    _join(coordinator, "wallbox")
    coordinator.report("wallbox", {"automatic": True})
    assert base.args["car_charging_energy"] == ["sensor.sigenergy_energy"] and base.args["car_charging_power"] == ["sensor.wallbox_power"], base.args
    print("PASS: AlphaESS goes, Sigenergy stays")
    return 0


def test_restored_value_is_what_apps_yaml_gives():
    """A setting put back is apps.yaml's: a pattern as it resolves now, none when it matches nothing, and a template as written."""
    for raw, expected in (
        ("re:(sensor.late_[a-z]+)", "sensor.late_charger"),
        ("re:(sensor.no_such_charger)", None),
        (["re:(sensor.no_such_charger)", "sensor.mine"], [None, "sensor.mine"]),
        ("sensor.{charger}_energy", "sensor.{charger}_energy"),
    ):
        # Predbat drops a pattern that matches nothing once it has started
        base, coordinator = _setup(args={"car_charging_energy": raw})
        _join(coordinator, "alphaess", report=_energy_report("alphaess"))
        # The entity is only published after the first pass
        base.entities["sensor.late_charger"] = {}
        coordinator.report("alphaess", {"automatic": True})
        assert base.args == ({} if expected is None else {"car_charging_energy": expected}), (raw, base.args)

    # The same when only chargers that keep the user's value remain
    base, coordinator = _setup(args={"car_charging_energy": "re:(sensor.late_[a-z]+)"})
    _join(coordinator, "sigenergy", report=_energy_report("sigenergy"), keep_user_settings=("car_charging_energy",))
    assert base.args["car_charging_energy"] == "re:(sensor.late_[a-z]+)", base.args
    _join(coordinator, "wallbox")
    base.entities["sensor.late_charger"] = {}
    coordinator.report("wallbox", {"automatic": True})
    assert base.args["car_charging_energy"] == "sensor.late_charger", base.args
    print("PASS: restored value is what apps.yaml gives")
    return 0


def test_failed_car_pass_is_known_until_one_works():
    """A component can tell that the last car pass was undone, and opting in again runs another."""
    base, coordinator = _setup()
    component = _Component.__new__(_Component)
    component.base, component.log, component.component_name = base, base.log, "alphaess"
    _join(coordinator, "alphaess", report=_energy_report("alphaess"))
    assert component.discovery_car_pass_failed() is False
    base.fail_arg = "car_charging_power"
    coordinator.report("alphaess", {"automatic": True})
    assert component.discovery_car_pass_failed() is True
    assert base.args == {"car_charging_energy": ["sensor.alphaess_energy"], "car_charging_power": ["sensor.alphaess_power"]}, "undone"
    base.fail_arg = None
    component.allow_automatic_charger_config()
    assert component.discovery_car_pass_failed() is False and base.args == {}, base.args
    base.components = None
    assert component.discovery_car_pass_failed() is False, "no coordinator"
    print("PASS: failed car pass is known until one works")
    return 0


def test_energy_only_keeps_hand_wired_cars():
    """A charger with no car goes after the cars wired by hand, which keep their entries, and nothing says to remove them."""
    base, coordinator = _setup(args={"num_cars": 2, "car_charging_energy": ["sensor.car_0", "sensor.car_1"], "car_charging_power": ["sensor.power_0", "sensor.power_1"]})
    _join(coordinator, "alphaess", report=_energy_report("alphaess"))
    assert base.args["car_charging_energy"] == ["sensor.car_0", "sensor.car_1", "sensor.alphaess_energy"], base.args
    assert base.args["car_charging_power"] == ["sensor.power_0", "sensor.power_1", "sensor.alphaess_power"], base.args
    assert base.args["num_cars"] == 2, base.args
    note = "Note: your entries in the apps.yaml {} list for the cars you wired up by hand are kept, and discovery adds its own after them - leave the list as it is"
    assert base.log_messages.count(note.format("car_charging_power")) == 1, base.log_messages
    assert _energy_check(base, 2) == [note.format("car_charging_energy")], base.log_messages
    assert not [line for line in base.log_messages if "remove the apps.yaml entry" in line], base.log_messages
    coordinator.report("alphaess", {"automatic": True})
    assert base.args["car_charging_energy"] == ["sensor.car_0", "sensor.car_1"] and base.args["car_charging_power"] == ["sensor.power_0", "sensor.power_1"], base.args
    print("PASS: energy-only chargers keep the hand-wired cars")
    return 0


def test_energy_only_gone_leaves_later_writes():
    """A setting something else has written since is not taken back."""
    for index, value in ((None, ["sensor.other"]), (0, "sensor.other")):
        base, coordinator = _setup()
        _join(coordinator, "alphaess", report=_energy_report("alphaess"))
        # The whole list, or one entry of it in place
        base.set_arg("car_charging_energy", value, index=index)
        coordinator.report("alphaess", {"automatic": True})
        assert base.args == {"car_charging_energy": ["sensor.other"]}, (index, base.args)
    print("PASS: energy-only chargers gone leaves later writes")
    return 0


def test_catalogue_carries_cars():
    """A placed charger's catalogue entry names its car."""
    base, coordinator = _setup()
    _join(coordinator, "wallbox")
    _join(coordinator, "hypervolt")
    _join(coordinator, "sigenergy", report=_energy_report("sigenergy"))
    cars = {entry["device_id"]: entry.get("car") for entry in coordinator.assemble()["chargers"]}
    assert cars == {"hypervolt:1": 0, "wallbox:1": 1, "sigenergy:1": None}, cars
    print("PASS: catalogue carries cars")
    return 0


def test_connection_validated():
    """A charger's connection is local or cloud, checked as an inverter's is."""
    lines = []
    for connection in ("local", "cloud"):
        cleaned = validate_report(_charger_report("wallbox", connection=connection), "wallbox", lines.append)
        assert cleaned["chargers"][0]["connection"] == connection
    assert charger_record("x:1", connection="local")["connection"] == "local"
    cleaned = validate_report({"chargers": [charger_record("x:1", connection="usb")]}, "x", lines.append)
    assert "connection" not in cleaned["chargers"][0]
    assert lines == ["Warn: Coordinator: x chargers connection 'usb' is not local or cloud - dropped"], lines
    print("PASS: connection validated")
    return 0


def test_component_wrappers():
    """A component opts in and reads its car under its own name; with no coordinator it is told nothing."""
    base, coordinator = _setup()
    component = _Component.__new__(_Component)
    component.base, component.log, component.component_name = base, base.log, "wallbox"
    assert component.allow_automatic_charger_config(keep_user_settings=("car_charging_now",)) is True
    coordinator.report("wallbox", _charger_report("wallbox"))
    assert component.discovery_charger_car("wallbox:1") == (0, START)
    base.components = None
    assert component.allow_automatic_charger_config() is False
    assert component.discovery_charger_car("wallbox:1") is None
    print("PASS: component wrappers")
    return 0


def test_car_plan_published_is_cycle_start(my_predbat):
    """car_plan_published is None until a plan is published, then the start of the cycle that published it."""
    assert my_predbat.car_plan_published is None
    my_predbat.num_cars = 0
    my_predbat.publish_car_plan()
    assert my_predbat.car_plan_published == my_predbat.now_utc
    print("PASS: car_plan_published is the cycle start")
    return 0


def _charger_base(args=None):
    """A MockBase with a real Coordinator, no car plan published yet, for real charger components."""
    base = MockBase(**(args or {}))
    base.local_tz = wallbox_stubs.CONTROL_TZ
    CoordinatorHarness(base)
    return base


def _register(base, name, component):
    """Register a component with the base's Coordinator under its own name, and return it."""
    component.component_name = name
    component.local_tz = wallbox_stubs.CONTROL_TZ
    base.components.register(name, component)
    return component


def _make_wallbox(base):
    """A real WallboxAPI, controlling one paused charger over a stub transport."""
    wallbox = WallboxAPI(base, username="user@example.com", password="secret", wallbox_control=True)
    wallbox.transport = wallbox_stubs._StubTransport({101: wallbox_stubs._status(status_id=182, power=0)})
    return _register(base, "wallbox", wallbox)


def _make_hypervolt(base):
    """A real HypervoltAPI, controlling one released charger over a stub transport."""
    hypervolt = HypervoltAPI(base, username="user@example.com", password="secret", hypervolt_control=True)
    hypervolt.transport = hypervolt_stubs._StubTransport([hypervolt_stubs._charger(release_state="released", pilot_status="B")])
    hypervolt.first_wait_seconds = 0
    return _register(base, "hypervolt", hypervolt)


def _make_myenergi(base, commands):
    """A real MyEnergiAPI, controlling one Stopped Zappi; the modes it is set to are added to commands."""
    zappi = normalise_direct_device(dict(myenergi_stubs.MOCK_DIRECT_ZAPPI, zmo=4), DEVICE_KIND_ZAPPI)
    myenergi = MyEnergiAPI(base, hub_serial="99887766", api_key="secret-key", zappi_control=True)

    async def fetch_devices():
        """The one Zappi, Stopped."""
        return [zappi]

    async def set_mode(device, mode):
        """Record a mode command."""
        commands.append(("myenergi", mode))

    myenergi.transport.fetch_devices = fetch_devices
    myenergi.transport.set_mode = set_mode
    return _register(base, "myenergi", myenergi)


def _make_gecloud(base, commands):
    """A real GECloudDirect, configuring one inverter and controlling one GivEnergy charger; what the charger is sent is added to commands."""
    gecloud = GECloudDirect(base, ge_cloud_direct=True, api_key="key", automatic=True, automatic_evc=True, evc_control=True, evc_direct=True)
    ge_stubs._stub_run(gecloud, ge_stubs._gec_devices(battery=["ce1111g111"]), {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})

    async def send(uuid, command, params):
        """Record a charger command."""
        commands.append(("gecloud", command))
        return {"success": True}

    gecloud.async_send_evc_command = send
    return _register(base, "gecloud", gecloud)


def _make_ohme(base):
    """A real OhmeAPI, controlling one charger over a mock client."""
    base.load_previous_value_from_ha = lambda entity_id, attribute=None: None
    base.car_arg_configured = lambda arg, car_n, entity=False: Fetch.car_arg_configured(base, arg, car_n, entity=entity)
    ohme = OhmeAPI(base, email="test@example.com", password="test_password", ohme_automatic=True, ohme_control=True)
    ohme.client = ohme_stubs.MockOhmeApiClient()
    return _register(base, "ohme", ohme)


def _start_charger(base, name):
    """Run integration `name`'s first cycle on base; returns a function giving the starts and stops one control tick of it then sends."""
    commands = []
    if name == "gateway":
        hub, sent = hub_stubs.make_hub(base, gateway_evc_control=True)
        hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger())
        words = {"RemoteStartTransaction": "start", "RemoteStopTransaction": "stop"}
        return lambda: [words[action] for action in _hub_actions(hub, sent) if action in words]
    if name in ("myenergi", "gecloud"):
        component = {"myenergi": _make_myenergi, "gecloud": _make_gecloud}[name](base, commands)
        words = {"Fast": "start", "Stopped": "stop", "start-charge": "start", "stop-charge": "stop"}
        tick, sent = component.charger_control_tick, lambda: [words[command] for _, command in commands]
    elif name == "wallbox":
        component = _make_wallbox(base)
        tick, sent = component.control_tick, lambda: [{"resume": "start", "pause": "stop"}[call[0]] for call in component.transport.calls if call[0] in ("resume", "pause")]
    elif name == "hypervolt":
        component = _make_hypervolt(base)
        tick, sent = component.control_tick, lambda: ["stop" if call[3]["release"] else "start" for call in component.transport.calls if call[0] == "request"]
    else:
        component = _make_ohme(base)
        tick, sent = component.charger_control_tick, lambda: [{"max charge on": "start", "pause": "stop"}[command] for command in ohme_stubs._ohme_sent(component)]
    assert run_async(component.run(0, True)) is True

    def actions():
        """What one tick at the present time sends."""
        commands.clear()
        if name in ("wallbox", "hypervolt"):
            component.transport.calls = []
        run_async(tick(component.now_utc_exact))
        return sent()

    return actions


def _both_components(order):
    """A real WallboxAPI and HypervoltAPI with stub transports on one base with a real Coordinator, first run in `order`."""
    base = _charger_base()
    components = {"wallbox": _make_wallbox(base), "hypervolt": _make_hypervolt(base)}
    for name in order:
        assert run_async(components[name].run(0, True)) is True
    return base, components["wallbox"], components["hypervolt"]


def test_docs_hand_wired_example():
    """The example in docs/car-charging.md is what discovery itself arrives at with a real Wallbox, so nothing in it is replaced or complained about."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "docs", "car-charging.md")
    with open(path, encoding="utf-8") as handle:
        section = handle.read().split("### Adding a car by hand beside a discovered charger", 1)[1]
    example = yaml.safe_load(section.split("```yaml", 1)[1].split("```", 1)[0])
    base = MockBase(**copy.deepcopy(example))
    lines = []
    base.log = lines.append
    harness = CoordinatorHarness(base)
    wallbox = WallboxAPI(base, username="user@example.com", password="secret")
    wallbox.transport = wallbox_stubs._StubTransport()
    wallbox.component_name = "wallbox"
    harness.register("wallbox", wallbox)
    assert run_async(wallbox.run(0, True)) is True
    assert harness.coordinator.charger_car("wallbox", "wallbox:900001")[0] == 0, lines
    for setting, value in example.items():
        assert base.args[setting] == value, (setting, base.args[setting])
    assert len(example["car_charging_planned"]) == example["num_cars"] == 2
    harness.coordinator.configure()
    assert base.apps_yaml_overridden == set() and not [line for line in lines if line.startswith(("Note:", "Warn:"))], lines
    # Discovery leaves a car_charging_now in apps.yaml alone, so check its charger's place against what is written without one
    base.args_from_apps_yaml.pop("car_charging_now")
    harness.coordinator.car_baseline["car_charging_now"] = None
    base.args.pop("car_charging_now")
    harness.coordinator.configure()
    assert base.args["car_charging_now"][0] == example["car_charging_now"][0], base.args["car_charging_now"]
    print("PASS: docs hand-wired example")
    return 0


def _publish_plans(base, inside_car):
    """Publish both cars' plans, only inside_car's holding CONTROL_NOW."""
    for car_n, postfix in enumerate(("", "_1")):
        windows = wallbox_stubs.PLAN_INSIDE if car_n == inside_car else wallbox_stubs.PLAN_OUTSIDE
        base.set_state_wrapper("binary_sensor.predbat_car_charging_slot" + postfix, "off", {"planned": windows})


def _commands(wallbox, hypervolt):
    """What each charger is sent by one control tick: (wallbox starts and stops, hypervolt release flags)."""
    wallbox.transport.calls = []
    hypervolt.transport.calls = []
    run_async(wallbox.control_tick(wallbox_stubs.CONTROL_NOW))
    run_async(hypervolt.control_tick(wallbox_stubs.CONTROL_NOW))
    return (
        [call[0] for call in wallbox.transport.calls if call[0] in ("pause", "resume")],
        [call[3]["release"] for call in hypervolt.transport.calls if call[0] == "request"],
    )


def test_wallbox_and_hypervolt_end_to_end():
    """In either start order both chargers are in every list, and each is started only in its own car's window."""
    hyper = "predbat_hypervolt_{}".format(hypervolt_stubs.V3_ID)
    for order in (("wallbox", "hypervolt"), ("hypervolt", "wallbox")):
        base, wallbox, hypervolt = _both_components(order)
        for setting, kind, suffix in (
            ("car_charging_planned", "binary_sensor", "connected"),
            ("car_charging_plugged", "binary_sensor", "plugged"),
            ("car_charging_now", "sensor", "power"),
            ("car_charging_energy", "sensor", "session_energy"),
            ("car_charging_power", "sensor", "power"),
        ):
            assert base.args[setting] == ["{}.{}_{}".format(kind, hyper, suffix), "{}.predbat_wallbox_101_{}".format(kind, suffix)], (order, setting, base.args)
        assert base.args["num_cars"] == 2, base.args

        # A plan from before the numbers were given is not acted on
        _publish_plans(base, 0)
        assert _commands(wallbox, hypervolt) == ([], []), order

        # Car 0 is the Hypervolt: it alone is started (release False)
        base.car_plan_published = base.now_utc + timedelta(minutes=1)
        assert _commands(wallbox, hypervolt) == ([], [False]), order

        # Car 1 is the Wallbox: it alone is started, and the Hypervolt stopped
        hypervolt.transport.chargers[hypervolt_stubs.V3_ID].release_state = "default"
        _publish_plans(base, 1)
        assert _commands(wallbox, hypervolt) == (["resume"], [True]), order
    print("PASS: wallbox and hypervolt end to end")
    return 0


def _zappi_and_givenergy(order):
    """A real MyEnergiAPI and GECloudDirect on one base with a real Coordinator, first run in `order`; returns (base, myenergi, gecloud, commands)."""
    base = _charger_base()
    commands = []
    components = {"myenergi": _make_myenergi(base, commands), "gecloud": _make_gecloud(base, commands)}
    for name in order:
        assert run_async(components[name].run(0, True)) is True
    return base, components["myenergi"], components["gecloud"], commands


def test_zappi_and_givenergy_end_to_end():
    """In either start order both chargers are in every list at their own numbers, and each is started only in its own car's window."""
    zappi = "predbat_myenergi_zappi_12345678"
    evc = "predbat_gecloud_evc100_evc"
    for order in (("myenergi", "gecloud"), ("gecloud", "myenergi")):
        base, myenergi, gecloud, commands = _zappi_and_givenergy(order)
        assert base.args["car_charging_planned"] == ["binary_sensor.{}_car_connected".format(evc), "sensor.{}_plug_status".format(zappi)], (order, base.args)
        assert base.args["car_charging_plugged"] == ["binary_sensor.{}_car_plugged".format(evc), "binary_sensor.{}_plugged".format(zappi)], (order, base.args)
        assert base.args["car_charging_energy"] == ["sensor.{}_energy_active_import_register".format(evc), "sensor.{}_session_energy".format(zappi)], (order, base.args)
        power = ["sensor.{}_power_active_import".format(evc), "sensor.{}_power".format(zappi)]
        assert base.args["car_charging_power"] == power and base.args["car_charging_now"] == power, (order, base.args)
        assert base.args["num_cars"] == 2, base.args

        def starts():
            """The start commands one control tick of each sends."""
            commands.clear()
            run_async(myenergi.charger_control_tick(wallbox_stubs.CONTROL_NOW))
            run_async(gecloud.charger_control_tick(wallbox_stubs.CONTROL_NOW))
            return [command for command in commands if command[1] in ("Fast", "start-charge")]

        # A plan from before the numbers were given is not acted on
        _publish_plans(base, 0)
        assert starts() == [] and commands == [], order

        # Car 0 is the GivEnergy charger: it alone is started
        base.car_plan_published = base.now_utc + timedelta(minutes=1)
        assert starts() == [("gecloud", "start-charge")], (order, commands)

        # Car 1 is the Zappi: it alone is started
        _publish_plans(base, 1)
        assert starts() == [("myenergi", "Fast")], (order, commands)
    print("PASS: Zappi and GivEnergy end to end")
    return 0


def _hub_home(*chargers, args=None, first=(), **options):
    """A real Hub driving its first charger, beside a one-charger report from each name in first, numbered ahead of it; returns (base, coordinator, hub, sent)."""
    base = MockBase(**(args or {}))
    base.local_tz = wallbox_stubs.CONTROL_TZ
    harness = CoordinatorHarness(base)
    for name in first:
        _join(harness.coordinator, name, first=True)
    hub, sent = hub_stubs.make_hub(base, gateway_evc_control=True, **options)
    hub_stubs.hub_telemetry(hub, *(chargers or (hub_stubs.ev_charger(),)))
    return base, harness.coordinator, hub, sent


def _hub_actions(hub, sent):
    """The actions one run() of the Hub sends."""
    sent.clear()
    hub_stubs.hub_cycle(hub)
    return [command["action"] for command in sent]


HUB_START = ["SetChargingProfile", "RemoteStartTransaction"]


def test_hub_beside_ohme_is_car_1():
    """Beside an Ohme, which leads, the Hub's charger is car 1: its windows, rate setting and start all come from car 1."""
    base, coordinator, hub, sent = _hub_home(first=("ohme",))
    assert base.args["num_cars"] == 2 and base.args["car_charging_planned"] == ["binary_sensor.ohme_connected", "binary_sensor.predbat_gateway_ev_cp0001_connected"], base.args
    assert base.args["car_charging_now"] == ["sensor.ohme_power", "binary_sensor.predbat_gateway_ev_cp0001_charging"], base.args
    assert coordinator.charger_car("gateway", "gateway:evc:CP0001")[0] == 1
    # Car 0's window is the Ohme's: the Hub's charger is not started in it
    hub_stubs.publish_car_plan(base, inside=(0,), outside=(1,))
    assert _hub_actions(hub, sent) == []
    hub_stubs.publish_car_plan(base, inside=(1,), outside=(0,))
    assert _hub_actions(hub, sent) == HUB_START
    assert [call.args for call in base.expose_config.call_args_list] == [("car_charging_rate_1", 7.36)], "never the Ohme's"
    print("PASS: hub beside Ohme is car 1")
    return 0


def test_hub_registration_is_retried():
    """A Hub whose charger could not be registered, or whose car pass failed, sets it up on a later status or cycle with no restart; its inverters do not wait for it."""
    for cp_id in ("CP0001", ""):
        base = MockBase(num_cars=0)
        base.local_tz = wallbox_stubs.CONTROL_TZ
        CoordinatorHarness(base)
        hub, _ = hub_stubs.make_hub(base, gateway_evc_control=True)
        opt_in, hub.allow_automatic_charger_config = hub.allow_automatic_charger_config, mock.Mock(side_effect=RuntimeError("cannot opt in"))
        charger = hub_stubs.ev_charger(cp_id)
        hub_stubs.hub_telemetry(hub, charger)
        assert hub._auto_configured and base.args["num_inverters"] == 1 and base.args["num_cars"] == 0, base.args
        assert [line for line in base.components.log_lines if "failed to register the EV charger" in line], base.components.log_lines
        hub.allow_automatic_charger_config = opt_in
        hub_stubs.hub_telemetry(hub, charger)
        assert base.args["num_cars"] == 1 and len(base.args["car_charging_planned"]) == 1, (cp_id, base.args)
        assert not hub._needs_reconfigure(hub._last_status), "once is enough"

    base = MockBase(num_cars=0)
    base.local_tz = wallbox_stubs.CONTROL_TZ
    coordinator = CoordinatorHarness(base).coordinator
    hub, sent = hub_stubs.make_hub(base, gateway_evc_control=True)
    run_pass, coordinator._car_pass = coordinator._car_pass, mock.Mock(side_effect=ValueError("boom"))
    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger())
    assert _hub_actions(hub, sent) == [] and base.args["num_cars"] == 0 and coordinator.charger_car("gateway", "gateway:evc:CP0001") is None, base.args
    coordinator._car_pass = run_pass
    assert _hub_actions(hub, sent) == [], "no plan for its car yet"
    assert base.args["num_cars"] == 1 and coordinator.charger_car("gateway", "gateway:evc:CP0001")[0] == 0, base.args
    hub_stubs.publish_car_plan(base, inside=(0,))
    assert _hub_actions(hub, sent) == HUB_START
    print("PASS: hub registration is retried")
    return 0


def test_hub_waits_for_a_newer_plan():
    """With no plan, or one from before the Hub's number, a session is not stopped and none is started; when an Ohme takes car 0 the Hub waits again."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    base, coordinator, hub, sent = _hub_home(charging)
    assert _hub_actions(hub, sent) == [], "no plan has been published, which is not an empty one"
    hub_stubs.publish_car_plan(base, outside=(0,), newer=False)
    assert _hub_actions(hub, sent) == [], "from the cycle the number was given in"
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == ["RemoteStopTransaction"]

    # The Ohme joins: car 0's plan was the Hub's own, and car 1 has none yet
    _join(coordinator, "ohme", first=True)
    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger())
    hub_stubs.publish_car_plan(base, inside=(0, 1), newer=False)
    assert _hub_actions(hub, sent) == [], "a plan from before the Hub was car 1"
    hub_stubs.hub_telemetry(hub, charging)
    hub_stubs.publish_car_plan(base, outside=(0, 1), newer=False)
    assert _hub_actions(hub, sent) == [], "nor a stop from it"
    hub_stubs.publish_car_plan(base, inside=(0,), outside=(1,))
    assert _hub_actions(hub, sent) == ["RemoteStopTransaction"], "car 1's plan is empty"
    print("PASS: hub waits for a newer plan")
    return 0


def test_hub_plan_checked_around_the_windows_being_read():
    """Nothing is sent from windows read just before a plan became new enough, nor from ones whose car is no longer the Hub's."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    base, _, hub, sent = _hub_home(charging)
    hub_stubs.publish_car_plan(base, outside=(0,), newer=False)
    read = hub.get_state_wrapper

    def publish_while_reading(entity_id=None, *args, **kwargs):
        """The old plan, with a new one published straight after it is read."""
        value = read(entity_id, *args, **kwargs)
        if entity_id == "binary_sensor.predbat_car_charging_slot":
            hub_stubs.publish_car_plan(base, inside=(0,))
        return value

    hub.get_state_wrapper = publish_while_reading
    hub._refresh_ev_windows()
    run_async(hub._apply_ev_charging_state())
    assert sent == [], "the old plan's windows"

    base, coordinator, hub, sent = _hub_home(charging)
    hub_stubs.publish_car_plan(base, outside=(0,))
    hub._refresh_ev_windows()
    # From another thread, before the windows are acted on
    _join(coordinator, "ohme", first=True)
    run_async(hub._apply_ev_charging_state())
    assert sent == [], "car 0 is the Ohme now"
    print("PASS: hub plan checked around the windows being read")
    return 0


def test_hub_without_a_car_sends_nothing():
    """A Hub charger with no car number, or whose car has no plan sensor, is neither started nor stopped, and its rate goes nowhere."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    base, coordinator, hub, sent = _hub_home(charging, first=["other{}".format(number) for number in range(8)])
    assert coordinator.charger_car("gateway", "gateway:evc:CP0001")[0] is None, "eight cars are ahead of it"
    for charger in (charging, hub_stubs.ev_charger()):
        hub_stubs.hub_telemetry(hub, charger)
        for plans in ({"inside": range(8)}, {"outside": range(8)}):
            hub_stubs.publish_car_plan(base, **plans)
            assert _hub_actions(hub, sent) == [], (charger.status, plans)
    base.expose_config.assert_not_called()

    base, _, hub, sent = _hub_home(charging)
    hub_stubs.publish_car_plan(base)
    assert _hub_actions(hub, sent) == [], "no slot sensor for its car is not an empty plan"

    print("PASS: hub without a car sends nothing")
    return 0


def test_hub_charger_missing_from_a_status_keeps_its_car():
    """A status that leaves the Hub's charger out, or has no charger at all, changes no car number; nothing is sent to it while it is away, and it needs no new plan when it is back."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    other = hub_stubs.ev_charger("CP0002", connected=False)
    for away in ((), (other,)):
        base, coordinator, hub, sent = _hub_home(other, charging)
        assert hub._ev_control_cp_id == "CP0001"
        _join(coordinator, "wallbox")
        answers = [("gateway", "gateway:evc:CP0001"), ("wallbox", "wallbox:1")]
        before = [coordinator.charger_car(*answer) for answer in answers]
        assert [car for car, _ in before] == [0, 1], before
        hub_stubs.publish_car_plan(base, outside=(0, 1))
        report = hub.build_discovery()
        hub_stubs.hub_telemetry(hub, *away)
        assert _hub_actions(hub, sent) == [], "it cannot be seen"
        ids = [record["device_id"] for record in hub.build_discovery()["chargers"]]
        assert ids == (["gateway:evc:CP0002", "gateway:evc:CP0001"] if away else ["gateway:evc:CP0001"]), ids
        assert hub.build_discovery()["chargers"][-1] == report["chargers"][-1] and hub.build_discovery()["cars"][-1] == report["cars"][-1]
        assert [coordinator.charger_car(*answer) for answer in answers] == before, "neither the numbers nor when they were given"
        hub_stubs.hub_telemetry(hub, other, charging)
        assert _hub_actions(hub, sent) == ["RemoteStopTransaction"]
        assert hub.build_discovery() == report and [coordinator.charger_car(*answer) for answer in answers] == before

    # Its place in the order is kept too, and once registration chooses another charger it is no longer reported
    base, coordinator, hub, sent = _hub_home(charging, other)
    hub_stubs.hub_telemetry(hub, other)
    assert [record["device_id"] for record in hub.build_discovery()["chargers"]] == ["gateway:evc:CP0001", "gateway:evc:CP0002"]
    hub_stubs.hub_telemetry(hub, other, hub_stubs.ev_charger("CP0003"))
    hub.refresh_discovery()
    assert [record["device_id"] for record in hub.build_discovery()["chargers"]] == ["gateway:evc:CP0002", "gateway:evc:CP0003"]
    assert coordinator.charger_car("gateway", "gateway:evc:CP0001") is None and coordinator.charger_car("gateway", "gateway:evc:CP0003")[0] == 0
    print("PASS: hub charger missing from a status keeps its car")
    return 0


def _restart_hub(base, **options):
    """Restart the Hub's component: a new instance on the same base, coordinator and saved settings; returns (hub, sent)."""
    settings = dict(base.settings)
    hub, sent = hub_stubs.make_hub(base, **dict({"gateway_evc_control": True}, **options))
    base.settings.update(settings)
    return hub, sent


def test_hub_restart_takes_its_charger_back():
    """A restarted Hub whose first status leaves its charger out keeps the charger's car; nothing is sent until it is seen again and a plan newer than its number is out."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    other = hub_stubs.ev_charger("CP0002", connected=False)
    for away in ((), (other,), (hub_stubs.ev_charger("CP0002"),), (hub_stubs.ev_charger(""),)):
        for plan_first in (False, True):
            case = (away, plan_first)
            base, coordinator, hub, _ = _hub_home(other, charging)
            _join(coordinator, "wallbox")
            answers = [("gateway", "gateway:evc:CP0001"), ("wallbox", "wallbox:1")]
            before = [coordinator.charger_car(*answer) for answer in answers]
            assert [car for car, _ in before] == [0, 1], before
            report, args = hub.build_discovery(), copy.deepcopy(base.args)

            hub, sent = _restart_hub(base)
            # From the cycle the number was given in, or newer
            hub_stubs.publish_car_plan(base, outside=(0, 1), newer=plan_first)
            assert _hub_actions(hub, sent) == [], (case, "nothing has been heard")
            for seen in (away, (), away) if plan_first else ((), away):
                hub_stubs.hub_telemetry(hub, *seen)
                assert _hub_actions(hub, sent) == [], (case, "it cannot be seen")
                assert [coordinator.charger_car(*answer) for answer in answers] == before, case
                assert base.args == args, (case, base.args)
                held = [record for record in hub.build_discovery()["chargers"] if record["device_id"] == "gateway:evc:CP0001"]
                assert held == report["chargers"][1:], (case, "the same record, its serial included", held)
            base.expose_config.assert_not_called()

            hub_stubs.hub_telemetry(hub, *away[:1], charging)
            assert [coordinator.charger_car(*answer) for answer in answers] == before, case
            assert _hub_actions(hub, sent) == (["RemoteStopTransaction"] if plan_first else []), (case, "seen again")
            if not plan_first:
                hub_stubs.publish_car_plan(base, outside=(0, 1))
                assert _hub_actions(hub, sent) == ["RemoteStopTransaction"], case
            assert {command["charge_point_id"] for command in sent} == {"CP0001"}, (case, sent)
            assert base.settings == {"car_charging_rate": 7.36}, (case, base.settings)

    # Listed but offline, beside another that was there before and is connected: still the same car, as without a restart
    base, coordinator, _, _ = _hub_home(other, charging)
    before = coordinator.charger_car("gateway", "gateway:evc:CP0001")
    hub, sent = _restart_hub(base)
    hub_stubs.publish_car_plan(base, outside=(0,))
    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("CP0002"), hub_stubs.ev_charger("CP0001", connected=False, session_active=True))
    assert coordinator.charger_car("gateway", "gateway:evc:CP0001") == before and _hub_actions(hub, sent) == []
    assert [record["device_id"] for record in hub.build_discovery()["chargers"]] == ["gateway:evc:CP0002", "gateway:evc:CP0001"]
    print("PASS: hub restart takes its charger back")
    return 0


def test_hub_restart_chooses_as_before():
    """What a restarted Hub takes back does not stop it using a new charger, one with no charge point id is still never controlled, and with the setting off nothing is taken back."""
    base, coordinator, _, _ = _hub_home()
    hub, _ = _restart_hub(base)
    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("CP0003"))
    assert coordinator.charger_car("gateway", "gateway:evc:CP0001") is None, "replaced while the Hub was restarting"
    assert coordinator.charger_car("gateway", "gateway:evc:CP0003")[0] == 0 and hub._ev_control_cp_id == "CP0003"
    assert base.args["num_cars"] == 1 and base.args["car_charging_planned"] == ["binary_sensor.predbat_gateway_ev_cp0003_connected"], base.args

    base, coordinator, _, _ = _hub_home(hub_stubs.ev_charger(""))
    hub, sent = _restart_hub(base)
    hub_stubs.hub_telemetry(hub)
    assert coordinator.charger_car("gateway", "gateway:evc:unknown")[0] == 0 and hub._ev_control_cp_id is None
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == []
    assert "hardware_ids" not in hub.build_discovery()["chargers"][0], hub.build_discovery()["chargers"]

    for options in ({"gateway_evc_automatic": False}, {"gateway_display_only": True}):
        base, _, _, _ = _hub_home()
        hub, _ = _restart_hub(base, **options)
        hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("CP0002"))
        assert [record["device_id"] for record in hub.build_discovery()["chargers"]] == ["gateway:evc:CP0002"], options
    print("PASS: hub restart chooses as before")
    return 0


def test_hub_restart_beside_cloud():
    """GivEnergy Cloud's copy of the Hub's charger never has a car, and is sent nothing, across a restart of the Hub's component, however many statuses leave the charger out."""
    other = hub_stubs.ev_charger("CP0002")
    for first, away in (((), ()), ((hub_stubs.ev_charger("CP0002", connected=False),), (other,))):
        base = _charger_base()
        commands = []
        gecloud = _make_gecloud(base, commands)
        hub, sent = hub_stubs.make_hub(base, gateway_evc_control=True)
        hub_stubs.hub_telemetry(hub, *first, hub_stubs.ev_charger("EVC100"))
        assert run_async(gecloud.run(0, True)) is True
        coordinator = base.components.coordinator
        gecloud.evc_device["evc-1"]["status"] = "Charging"
        writes = []
        real_set_arg = base.set_arg

        def set_arg(arg, value, index=None, real=real_set_arg, writes=writes):
            """Record each car setting written, then write it."""
            if arg in HAND_WIRED or arg == "num_cars":
                writes.append((arg, copy.deepcopy(value)))
            real(arg, value, index=index)

        base.set_arg = set_arg
        hub, sent = _restart_hub(base)
        given = coordinator.charger_car("gateway", "gateway:evc:EVC100")
        assert given[0] == 0, given
        for seen in ((), away, away, (*away, hub_stubs.ev_charger("EVC100")), away):
            if seen or not away:
                hub_stubs.hub_telemetry(hub, *seen)
            for plans in ({"outside": (0, 1)}, {"inside": (0, 1)}):
                hub_stubs.publish_car_plan(base, **plans)
                assert run_async(gecloud.run(60, False)) is True
                run_async(gecloud.charger_control_tick(gecloud.now_utc_exact))
                assert commands == [], (away, seen, plans, commands)
            assert coordinator.charger_car("gecloud", "gecloud:EVC100")[0] is None, (away, seen)
            assert coordinator.charger_car("gateway", "gateway:evc:EVC100") == given, (away, seen)
        assert writes == [] and base.args["car_charging_planned"] == ["binary_sensor.predbat_gateway_ev_evc100_connected"], (away, writes)
    print("PASS: hub restart beside GivEnergy Cloud")
    return 0


def test_hub_rate_put_back_when_its_number_changes():
    """An Ohme that joins after a plan takes car 0: its rate setting gets back what the Hub replaced, before any plan is made with the Hub's, unless the user has set it since."""
    for changed in (None, 11.0):
        base, coordinator, hub, sent = _hub_home()
        base.settings.update(car_charging_rate=3.6, car_charging_rate_1=5.0)
        hub_stubs.publish_car_plan(base, outside=(0,))
        _hub_actions(hub, sent)
        assert base.settings == {"car_charging_rate": 7.36, "car_charging_rate_1": 5.0}
        if changed:
            base.settings["car_charging_rate"] = changed
        _join(coordinator, "ohme", first=True)
        _hub_actions(hub, sent)
        assert base.settings == {"car_charging_rate": changed or 3.6, "car_charging_rate_1": 5.0}, base.settings
        hub_stubs.publish_car_plan(base, outside=(0, 1))
        _hub_actions(hub, sent)
        assert base.settings == {"car_charging_rate": changed or 3.6, "car_charging_rate_1": 7.36}, base.settings

    # A new rate for the same car does not make the Hub's own first one the value to go back to
    base, coordinator, hub, sent = _hub_home()
    base.settings["car_charging_rate"] = 3.6
    hub_stubs.publish_car_plan(base, outside=(0,))
    _hub_actions(hub, sent)
    hub._ev_rate_kw = 7.68
    _hub_actions(hub, sent)
    assert base.settings["car_charging_rate"] == 7.68
    _join(coordinator, "ohme", first=True)
    # A failure is logged and tried again, with the rest of the cycle run (hub_cycle() checks)
    works = base.expose_config.side_effect
    base.expose_config.side_effect = RuntimeError("cannot write")
    _hub_actions(hub, sent)
    assert base.settings["car_charging_rate"] == 7.68
    base.expose_config.side_effect = works
    _hub_actions(hub, sent)
    assert base.settings["car_charging_rate"] == 3.6
    print("PASS: hub rate put back when its number changes")
    return 0


def test_hub_number_change_starts_the_retries_afresh():
    """A stop given up on as car 0 is tried again when the Hub becomes car 1, and not merely because a new plan is published."""
    charging = hub_stubs.ev_charger(session_active=True, status="Charging")
    base, coordinator, hub, sent = _hub_home(charging)
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == ["RemoteStopTransaction"]
    hub._ev_attempts["stop"] = 4
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == [], "given up"
    _join(coordinator, "ohme", first=True)
    assert _hub_actions(hub, sent) == []
    hub_stubs.publish_car_plan(base, outside=(0, 1))
    assert _hub_actions(hub, sent) == ["RemoteStopTransaction"]
    assert hub._ev_attempts == {"start": 0, "stop": 1}
    print("PASS: hub number change starts the retries afresh")
    return 0


def test_hub_charger_without_id():
    """A chosen charger with no charge point id yet is configured, never controlled, and becomes its own record once it has one."""
    base, coordinator, hub, sent = _hub_home(hub_stubs.ev_charger("", session_active=True, status="Charging"))
    assert base.args["num_cars"] == 1 and base.args["car_charging_planned"] == ["binary_sensor.predbat_gateway_ev_connected"], base.args
    assert coordinator.charger_car("gateway", "gateway:evc:unknown")[0] == 0
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == []
    assert [call.args for call in base.expose_config.call_args_list] == [("car_charging_rate", 7.36)]

    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("CP0001", session_active=True, status="Charging"))
    assert base.args["num_cars"] == 1 and base.args["car_charging_planned"] == ["binary_sensor.predbat_gateway_ev_cp0001_connected"], base.args
    assert coordinator.charger_car("gateway", "gateway:evc:unknown") is None
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert _hub_actions(hub, sent) == ["RemoteStopTransaction"]
    print("PASS: hub charger without id")
    return 0


def test_hub_and_cloud_same_serial_is_one_car():
    """GivEnergy Cloud holds a charger stopped, then the Hub reports the same one: it is one car, the Hub's, and GivEnergy Cloud lets go of it once."""
    base = MockBase()
    base.local_tz = wallbox_stubs.CONTROL_TZ
    harness = CoordinatorHarness(base)
    gecloud = GECloudDirect(base, ge_cloud_direct=False, api_key="key", automatic=False, automatic_evc=True, evc_control=True, evc_direct=True)
    _, commands = ge_stubs._stub_run(gecloud, {}, {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "Charging"}})
    gecloud.component_name = "gecloud"
    harness.register("gecloud", gecloud)

    def tick():
        """The commands one control tick of GivEnergy Cloud sends."""
        commands.clear()
        run_async(gecloud.charger_control_tick(gecloud.now_utc_exact))
        return list(commands)

    assert run_async(gecloud.run(0, True)) is True
    hub_stubs.publish_car_plan(base, outside=(0,))
    assert tick() == [("evc-1", "stop-charge")]
    gecloud.evc_device["evc-1"]["status"] = "SuspendedEVSE"
    assert tick() == [] and gecloud.charger_control_state == {"evc-1": False}

    hub, sent = hub_stubs.make_hub(base, gateway_evc_control=False)
    # An OCPP id need not be written in the same case
    hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("evc100"))
    assert harness.coordinator.charger_car("gateway", "gateway:evc:evc100")[0] == 0
    assert harness.coordinator.charger_car("gecloud", "gecloud:EVC100")[0] is None
    assert base.args["num_cars"] == 1 and base.args["car_charging_planned"] == ["binary_sensor.predbat_gateway_ev_evc100_connected"], base.args
    # Left stopped it would be stranded, as gateway_evc_control is off
    assert tick() == [("evc-1", "start-charge")]
    for plans in ({"outside": (0,)}, {"inside": (0,)}):
        hub_stubs.publish_car_plan(base, **plans)
        assert tick() == [] and _hub_actions(hub, sent) == [], plans

    # A status that leaves the charger out does not hand it to GivEnergy Cloud, whose stop would be undone by a start when it is back
    for _ in range(2):
        hub_stubs.hub_telemetry(hub)
        assert _hub_actions(hub, sent) == []
        gecloud.evc_device["evc-1"]["status"] = "Charging"
        hub_stubs.publish_car_plan(base, outside=(0,))
        assert tick() == [], "away"
        hub_stubs.hub_telemetry(hub, hub_stubs.ev_charger("evc100"))
        assert _hub_actions(hub, sent) == []
        assert tick() == [], "back"
    print("PASS: hub and cloud same serial is one car")
    return 0


OHME_PLANNED = "binary_sensor.predbat_ohme_connected"

# The other charger integrations, and what each writes to car_charging_planned
BESIDE_OHME = {
    "gateway": "binary_sensor.predbat_gateway_ev_cp0001_connected",
    "gecloud": "binary_sensor.predbat_gecloud_evc100_evc_car_connected",
    "hypervolt": "binary_sensor.predbat_hypervolt_{}_connected".format(hypervolt_stubs.V3_ID),
    "myenergi": "sensor.predbat_myenergi_zappi_12345678_plug_status",
    "wallbox": "binary_sensor.predbat_wallbox_101_connected",
}


def test_ohme_is_car_0_with_any_other():
    """In either start order the Ohme is car 0 and the other charger car 1 in every list, and each is started only in its own car's window."""
    for other, planned in BESIDE_OHME.items():
        for order in (("ohme", other), (other, "ohme")):
            base = _charger_base()
            actions = {name: _start_charger(base, name) for name in order}
            assert base.args["car_charging_planned"] == [OHME_PLANNED, planned], (order, base.args)
            assert base.args["car_charging_now"][0] == base.args["car_charging_power"][0] == POWER_WATTS_ENTITY and base.args["car_charging_energy"][0] == ENERGY_TODAY_ENTITY, (order, base.args)
            assert {len(base.args[setting]) for setting in HAND_WIRED} == {2} and base.args["num_cars"] == 2, (order, base.args)
            assert base.args["car_charging_soc"] == ["sensor.predbat_ohme_battery_percent"], (order, base.args)

            hub_stubs.publish_car_plan(base, inside=(0, 1), newer=False)
            assert [actions[name]() for name in order] == [[], []], (order, "a plan from before the numbers were given")
            hub_stubs.publish_car_plan(base, inside=(0,), outside=(1,))
            assert actions["ohme"]() == ["start"] and "start" not in actions[other](), order
            hub_stubs.publish_car_plan(base, inside=(1,), outside=(0,))
            assert actions["ohme"]() == ["stop"] and actions[other]() == ["start"], order
    print("PASS: Ohme is car 0 with any other")
    return 0


def test_ohme_joining_late_takes_car_0():
    """An Ohme joining a home whose Wallbox is car 0 moves it to car 1, and neither acts on a plan made before that, whether the Wallbox was held charging or stopped."""
    paused, charging = (wallbox_stubs._status(status_id=182, power=0), wallbox_stubs._status(status_id=193))
    for held, before, after in (("start", paused, charging), ("stop", charging, paused)):
        base = _charger_base()
        wallbox = _start_charger(base, "wallbox")
        component = base.components.get_component("wallbox")
        component.chargers["101"] = normalise_charger(101, before)
        hub_stubs.publish_car_plan(base, **{"inside" if held == "start" else "outside": (0,)})
        assert wallbox() == [held]
        component.chargers["101"] = normalise_charger(101, after)

        ohme = _start_charger(base, "ohme")
        coordinator = base.components.coordinator
        assert coordinator.charger_car("ohme", "ohme:TEST-SERIAL-123")[0] == 0 and coordinator.charger_car("wallbox", "wallbox:900001")[0] == 1
        # Car 0's plan is still the Wallbox's own, and car 1's is left over from an earlier run
        for plans in ({"inside": (0, 1)}, {"outside": (0, 1)}):
            hub_stubs.publish_car_plan(base, newer=False, **plans)
            assert ohme() == [] and wallbox() == [], (held, plans)

        # A new plan: each follows its own car, the Wallbox doing the opposite of what it was held to
        ohme_does, plans = ("start", {"inside": (0,), "outside": (1,)}) if held == "start" else ("stop", {"inside": (1,), "outside": (0,)})
        hub_stubs.publish_car_plan(base, **plans)
        assert ohme() == [ohme_does] and wallbox() == ["stop" if held == "start" else "start"], held
    print("PASS: Ohme joining late takes car 0")
    return 0


def test_hub_displaced_by_ohme():
    """A real Ohme taking car 0 from the Hub gets that car's charge rate back as it was, before any plan is made with the Hub's."""
    base = _charger_base()
    hub = _start_charger(base, "gateway")
    base.settings.update(car_charging_rate=3.6, car_charging_rate_1=5.0)
    hub_stubs.publish_car_plan(base, inside=(0,))
    assert hub() == ["start"] and base.settings["car_charging_rate"] == 7.36
    ohme = _start_charger(base, "ohme")
    assert hub() == [] and ohme() == []
    assert base.settings == {"car_charging_rate": 3.6, "car_charging_rate_1": 5.0}, base.settings
    hub_stubs.publish_car_plan(base, inside=(0,), outside=(1,))
    assert "start" not in hub() and ohme() == ["start"]
    assert base.settings == {"car_charging_rate": 3.6, "car_charging_rate_1": 7.36}, base.settings
    print("PASS: hub displaced by Ohme")
    return 0


def test_ohme_keeps_user_energy_and_power():
    """With only an Ohme, a car_charging_energy the user set is kept and the power goes with it: the user's, or none."""
    for power in ("sensor.user_power", None):
        args = {"car_charging_energy": "sensor.user_energy"}
        if power:
            args["car_charging_power"] = power
        base = _charger_base(args)
        _start_charger(base, "ohme")
        base.components.coordinator.configure()
        assert base.args["car_charging_energy"] == "sensor.user_energy" and base.args.get("car_charging_power") == power, base.args
        assert base.args["car_charging_planned"] == [OHME_PLANNED] and base.args["car_charging_now"] == [POWER_WATTS_ENTITY], base.args
    print("PASS: Ohme keeps user energy and power")
    return 0


def test_ohme_energy_beside_wallbox():
    """Beside a Wallbox, which replaces a car_charging_energy the user set, both chargers' energy and power are listed whichever starts first."""
    for order in (("ohme", "wallbox"), ("wallbox", "ohme")):
        base = _charger_base({"car_charging_energy": "sensor.user_energy", "car_charging_power": "sensor.user_power"})
        for name in order:
            _start_charger(base, name)
        assert base.args["car_charging_energy"] == [ENERGY_TODAY_ENTITY, "sensor.predbat_wallbox_101_session_energy"], (order, base.args)
        assert base.args["car_charging_power"] == [POWER_WATTS_ENTITY, "sensor.predbat_wallbox_101_power"], (order, base.args)
    print("PASS: Ohme energy beside a Wallbox")
    return 0


def _start_alphaess(base):
    """Run a real AlphaESSAPI, whose one system has an EV charger, through its first cycle; returns a function running another."""
    serial = alphaess_stubs.SN_A
    alphaess = alphaess_stubs.MockAlphaESS(automatic=True)
    alphaess.base = base
    alphaess._ev_present = {serial: True}
    _register(base, "alphaess", alphaess)

    def cycle(first=False):
        """One run() cycle."""
        assert alphaess_stubs._poll(alphaess, first=first, serials=(serial,), energy=alphaess_stubs._energy((serial,), (serial,))) is True

    cycle(first=True)
    return cycle


def _start_sigenergy(base):
    """Run a real SigenergyAPI, whose one system has an AC and a DC charger, through a cycle; returns a function running another."""
    api = sigenergy_stubs._sig_api({"SIG001": {"TO_LOAD": 100.0, "TO_EVAC": 50.0, "TO_EVDC": 20.0}})
    sigenergy_stubs._sig_attach(api, base, base.components)
    sigenergy_stubs._stub_run(api)

    def cycle():
        """One run() cycle."""
        assert run_async(api.run(300, False)) is True

    cycle()
    return cycle


SIGENERGY_ENERGY = ["sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime", "sensor.predbat_sigenergy_sig001_dc_ev_charge_lifetime"]


def test_sigenergy_beside_wallbox():
    """In either start order a Wallbox replaces a car_charging_energy the user set and both are listed, which is all Sigenergy says; when the Wallbox goes the user's value is back, and it says that."""
    for order in (("wallbox", "sigenergy"), ("sigenergy", "wallbox")):
        base = _charger_base({"car_charging_energy": "sensor.user_energy"})
        cycles = {}
        for name in order:
            if name == "sigenergy":
                cycles[name] = _start_sigenergy(base)
            else:
                _start_charger(base, name)
        coordinator = base.components.coordinator
        coordinator.configure()
        cycles["sigenergy"]()
        sigenergy = base.components.get_component("sigenergy")
        assert base.args["car_charging_energy"] == ["sensor.predbat_wallbox_101_session_energy"] + SIGENERGY_ENERGY, (order, base.args)
        assert base.args["num_cars"] == 1 and base.args["car_charging_planned"] == ["binary_sensor.predbat_wallbox_101_connected"], (order, base.args)
        assert sigenergy_stubs._sig_ev_lines(sigenergy) == [], (order, "nothing is said until start up is over")

        base.car_plan_published = base.now_utc
        for _ in range(2):
            cycles["sigenergy"]()
        lines = sigenergy_stubs._sig_ev_lines(sigenergy)
        assert len(lines) == 1 and "mapped to their lifetime energy" in lines[0], (order, lines)

        coordinator.report("wallbox", {"automatic": True})
        for _ in range(2):
            cycles["sigenergy"]()
        assert base.args["car_charging_energy"] == "sensor.user_energy", (order, base.args)
        lines = sigenergy_stubs._sig_ev_lines(sigenergy)
        assert len(lines) == 2 and "so it is kept" in lines[1] and ", ".join(SIGENERGY_ENERGY) in lines[1], (order, lines)
    print("PASS: Sigenergy beside a Wallbox")
    return 0


# The Hub's sensors, and the Wallbox's and Hypervolt's, in the order of HAND_WIRED
HUB_LEAVES = (("binary_sensor", "connected"), ("binary_sensor", "plugged"), ("binary_sensor", "charging"), ("sensor", "session_energy"), ("sensor", "power"))
PORTAL_LEAVES = (("binary_sensor", "connected"), ("binary_sensor", "plugged"), ("sensor", "power"), ("sensor", "session_energy"), ("sensor", "power"))


def _settings(planned, plugged, now, energy, power):
    """What one integration's charger puts in each car setting."""
    return dict(zip(HAND_WIRED, ([planned], [plugged], [now], [energy], [power])))


def _every_integration():
    """{integration: {setting: [its entries]}} for the charger each starts with in these tests, in the order they are numbered, those with no car last."""
    hypervolt = "predbat_hypervolt_{}".format(hypervolt_stubs.V3_ID)
    hub, evc, zappi, wallbox = "predbat_gateway_ev_cp0001", "predbat_gecloud_evc100_evc", "predbat_myenergi_zappi_12345678", "predbat_wallbox_101"
    alphaess = "sensor.predbat_alphaess_{}_".format(alphaess_stubs.SN_A.lower())
    return {
        "ohme": _settings(OHME_PLANNED, "binary_sensor.predbat_ohme_plugged", POWER_WATTS_ENTITY, ENERGY_TODAY_ENTITY, POWER_WATTS_ENTITY),
        "gateway": _settings(*("{}.{}_{}".format(kind, hub, leaf) for kind, leaf in HUB_LEAVES)),
        "gecloud": _settings(
            "binary_sensor.{}_car_connected".format(evc),
            "binary_sensor.{}_car_plugged".format(evc),
            "sensor.{}_power_active_import".format(evc),
            "sensor.{}_energy_active_import_register".format(evc),
            "sensor.{}_power_active_import".format(evc),
        ),
        "hypervolt": _settings(*("{}.{}_{}".format(kind, hypervolt, leaf) for kind, leaf in PORTAL_LEAVES)),
        "myenergi": _settings("sensor.{}_plug_status".format(zappi), "binary_sensor.{}_plugged".format(zappi), "sensor.{}_power".format(zappi), "sensor.{}_session_energy".format(zappi), "sensor.{}_power".format(zappi)),
        "wallbox": _settings(*("{}.{}_{}".format(kind, wallbox, leaf) for kind, leaf in PORTAL_LEAVES)),
        "alphaess": {"car_charging_energy": [alphaess + "ev_energy_today"], "car_charging_power": [alphaess + "ev_power"]},
        "sigenergy": {"car_charging_energy": SIGENERGY_ENERGY},
    }


def test_every_pair_adds_both():
    """Every pair of the eight integrations, each a real one, in either start order: both are in every list they have an entity for, at the same places, none is said to set its charger up itself, and a repeated cycle changes nothing."""
    every = _every_integration()
    starts = {name: functools.partial(_start_charger, name=name) for name in every}
    starts.update(alphaess=_start_alphaess, sigenergy=_start_sigenergy)
    for pair in itertools.combinations(every, 2):
        expected = {setting: [entry for name in pair for entry in every[name].get(setting, [])] for setting in HAND_WIRED}
        expected = {setting: entries for setting, entries in expected.items() if entries}
        cars = [name for name in pair if "car_charging_planned" in every[name]]
        for order in (pair, pair[::-1]):
            base = _charger_base()
            cycles = {name: starts[name](base) for name in order}
            assert {setting: base.args[setting] for setting in HAND_WIRED if setting in base.args} == expected, (order, base.args)
            assert base.args.get("num_cars") == (len(cars) or None), (order, base.args.get("num_cars"))
            coordinator = base.components.coordinator
            # The Hub and GivEnergy Cloud hand their inverter over first, and that runs a car pass before their charger is opted in
            assert set(coordinator.automatic) == {"gateway", "gecloud", "alphaess", "sigenergy"}.intersection(pair), (order, coordinator.automatic)
            assert not [line for line in base.components.log_lines if "not yet handled" in line], (order, base.components.log_lines)
            assert [coordinator.reports[name]["automatic_chargers"] for name in pair] == [False, False], order
            numbers = [coordinator.charger_car(name, record["device_id"])[0] for name in pair for record in coordinator.charger_records(name)]
            assert [number for number in numbers if number is not None] == list(range(len(cars))), (order, numbers)

            # A car pass that failed is run again by either one's next cycle, which files its report, though neither has changed
            for name in pair:
                run_pass, coordinator._car_pass = coordinator._car_pass, mock.Mock(side_effect=ValueError("boom"))
                coordinator.configure()
                coordinator._car_pass = run_pass
                assert coordinator.car_pass_failed(), (order, name)
                base.components.get_component(name).refresh_discovery()
                assert not coordinator.car_pass_failed(), (order, name)

            coordinator.configure()
            before = copy.deepcopy(base.args)
            lines = len(base.components.log_lines)
            coordinator.configure()
            for name in ("alphaess", "sigenergy"):
                if name in cycles:
                    cycles[name]()
            assert base.args == before, order
            assert not [line for line in base.components.log_lines[lines:] if line.startswith(("Coordinator:", "Warn: Coordinator:"))], (order, base.components.log_lines[lines:])
    print("PASS: every pair adds both")
    return 0


def test_num_cars_left_out(my_predbat):
    """num_cars left out of apps.yaml is no car until one is wired: a car setting naming a sensor counts one, whoever wrote it."""
    args, errors, num_cars = dict(my_predbat.args), dict(my_predbat.arg_errors), my_predbat.num_cars
    items = [item for item in CONFIG_ITEMS if item.get("enable") == "num_cars"]
    wiring = ("car_charging_planned", "car_charging_now", "octopus_intelligent_slot")

    def count(**settings):
        """(num_cars as planned, num_cars as set) after a cycle reads the options with only these car settings."""
        for setting in wiring + ("num_cars", "car_charging_energy"):
            my_predbat.args.pop(setting, None)
        my_predbat.args.update(settings)
        my_predbat.fetch_config_options()
        return my_predbat.num_cars, my_predbat.args.get("num_cars")

    try:
        # Nothing wired: no car is planned, no car setting is offered and no car list is checked
        assert count() == (0, None)
        assert items and not [item["name"] for item in items if my_predbat.user_config_item_enabled(item)]
        my_predbat.args["car_charging_planned"] = []
        my_predbat.validate_config()
        assert "car_charging_planned" not in my_predbat.arg_errors, my_predbat.arg_errors

        # A sensor in any of the settings a car is planned from is a car
        for setting in wiring:
            for value in ("binary_sensor.my_car", ["binary_sensor.my_car"], [None, "binary_sensor.my_car"]):
                assert count(**{setting: value}) == (1, 1), (setting, value)
        assert [item["name"] for item in items if my_predbat.user_config_item_enabled(item)]

        # A pattern that matched nothing, a fixed value, a blank and an energy sensor alone are not
        for settings in (
            {"car_charging_planned": ["re:(sensor.no_such_charger_[0-9]+)"]},
            {"octopus_intelligent_slot": "re:(binary_sensor.no_such_slot)"},
            {"car_charging_now": ["off"]},
            {"car_charging_planned": [None, ""]},
            {"car_charging_planned": []},
            {"car_charging_energy": ["sensor.heat_pump"]},
        ):
            assert count(**settings) == (0, None), settings

        # A value that is set is left alone, 0 included
        for value in (0, 1, 2):
            assert count(num_cars=value, car_charging_planned=["binary_sensor.my_car"]) == (value, value), value
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(args)
        my_predbat.arg_errors = errors
        my_predbat.fetch_config_options()
        my_predbat.num_cars = num_cars
    print("PASS: num_cars left out")
    return 0


def test_wired_car_counted_before_settings_are_registered(my_predbat):
    """At start up the car is counted before the settings are registered and checked, so a home that never set num_cars still has its car settings."""
    seen = []
    args = dict(my_predbat.args)
    real = {name: my_predbat.__dict__.get(name) for name in ("load_user_config", "auto_config", "validate_config")}
    try:
        my_predbat.args.pop("num_cars", None)
        my_predbat.args["car_charging_planned"] = ["binary_sensor.my_car"]
        my_predbat.load_user_config = lambda **kwargs: seen.append(my_predbat.args.get("num_cars"))
        my_predbat.auto_config = lambda **kwargs: None
        my_predbat.validate_config = lambda: 0
        my_predbat.finalize_config(schedule_retry=False)
        assert seen == [1], seen
    finally:
        for name, value in real.items():
            my_predbat.__dict__.pop(name, None)
            if value is not None:
                my_predbat.__dict__[name] = value
        my_predbat.args.clear()
        my_predbat.args.update(args)
    print("PASS: wired car counted before settings are registered")
    return 0


def test_start_up_order_gives_no_false_advice():
    """While integrations are still starting, no note is given about a list the next charger to join will make right."""
    right = {
        "num_cars": 3,
        "car_charging_planned": ["binary_sensor.hypervolt_connected", "binary_sensor.wallbox_connected", "binary_sensor.hand"],
        "car_charging_energy": ["sensor.hypervolt_energy", "sensor.wallbox_energy", "sensor.hand_energy"],
    }
    for order in (("wallbox", "hypervolt"), ("hypervolt", "wallbox")):
        base, coordinator = _setup(args=right, started=False)
        for name in order:
            _join(coordinator, name)
        coordinator.configure()
        assert base.args["car_charging_planned"] == right["car_charging_planned"], base.args
        assert base.apps_yaml_overridden == set(), base.apps_yaml_overridden
        assert not [line for line in base.log_messages if line.startswith("Note:")], (order, base.log_messages)
        assert _energy_check(base, 3) == [], base.log_messages

    # Two chargers' places: the second one's old entry is never called a hand-wired car's
    base, coordinator = _setup(args={"num_cars": 2, "car_charging_planned": ["binary_sensor.old_a", "binary_sensor.old_b"]}, started=False)
    for name in ("wallbox", "hypervolt"):
        _join(coordinator, name)
    coordinator.configure()
    assert not [line for line in base.log_messages if "leave the list as it is" in line or "keeping your apps.yaml" in line], base.log_messages
    assert len([line for line in base.log_messages if line.startswith("Note: apps.yaml sets 'car_charging_planned")]) == 1, base.log_messages

    # Once started, a charger that joins late is noted as it joins
    base, coordinator = _setup(args={"car_charging_planned": "binary_sensor.old"})
    _join(coordinator, "wallbox")
    assert len([line for line in base.log_messages if line.startswith("Note: apps.yaml sets 'car_charging_planned")]) == 1, base.log_messages
    print("PASS: start up order gives no false advice")
    return 0


def run_discovery_cars_tests(my_predbat=None):
    """Run every car pass test, returning the number of failures."""
    failures = 0
    failures += test_two_integrations_both_added()
    failures += test_unchanged_report_writes_nothing()
    failures += test_number_change_updates_its_time()
    failures += test_charger_car_answers()
    failures += test_over_limit_warns()
    failures += test_not_opted_in_writes_nothing()
    failures += test_octopus_raising_num_cars_keeps_no_extra_entry()
    failures += test_hand_wired_car_kept()
    failures += test_hand_wired_advice_keeps_the_list()
    failures += test_hand_wired_energy_check_wording()
    failures += test_same_value_is_not_an_override()
    failures += test_unconverted_charger_warns()
    failures += test_unconverted_charger_quiet()
    failures += test_resulting_config_default_num_cars()
    failures += test_car_failure_keeps_inverters()
    failures += test_lasting_failure_logged_once()
    failures += test_inverter_failure_keeps_cars()
    failures += test_user_now_kept()
    failures += test_kept_setting_restored_when_keepers_remain()
    failures += test_replaced_energy_still_warns()
    failures += test_last_charger_gone_leaves_values()
    failures += test_energy_only_gone_restores_user_value()
    failures += test_alphaess_goes_sigenergy_stays()
    failures += test_restored_value_is_what_apps_yaml_gives()
    failures += test_failed_car_pass_is_known_until_one_works()
    failures += test_energy_only_keeps_hand_wired_cars()
    failures += test_energy_only_gone_leaves_later_writes()
    failures += test_catalogue_carries_cars()
    failures += test_connection_validated()
    failures += test_component_wrappers()
    failures += test_car_plan_published_is_cycle_start(my_predbat)
    failures += test_docs_hand_wired_example()
    failures += test_wallbox_and_hypervolt_end_to_end()
    failures += test_zappi_and_givenergy_end_to_end()
    failures += test_hub_beside_ohme_is_car_1()
    failures += test_hub_registration_is_retried()
    failures += test_hub_waits_for_a_newer_plan()
    failures += test_hub_plan_checked_around_the_windows_being_read()
    failures += test_hub_without_a_car_sends_nothing()
    failures += test_hub_charger_missing_from_a_status_keeps_its_car()
    failures += test_hub_restart_takes_its_charger_back()
    failures += test_hub_restart_chooses_as_before()
    failures += test_hub_restart_beside_cloud()
    failures += test_hub_rate_put_back_when_its_number_changes()
    failures += test_hub_number_change_starts_the_retries_afresh()
    failures += test_hub_charger_without_id()
    failures += test_hub_and_cloud_same_serial_is_one_car()
    failures += test_ohme_is_car_0_with_any_other()
    failures += test_ohme_joining_late_takes_car_0()
    failures += test_hub_displaced_by_ohme()
    failures += test_ohme_keeps_user_energy_and_power()
    failures += test_ohme_energy_beside_wallbox()
    failures += test_sigenergy_beside_wallbox()
    failures += test_every_pair_adds_both()
    failures += test_num_cars_left_out(my_predbat)
    failures += test_wired_car_counted_before_settings_are_registered(my_predbat)
    failures += test_start_up_order_gives_no_false_advice()
    return failures
