# fmt: off
# pylint: disable=line-too-long
"""Unit tests for the coordinator's automatic inverter configuration: opting in, configure() and its triggers, and GE Cloud's acceptance against its previous automatic configuration.

The coordinator is real; the base and the component registry are small stubs, so every write to args is
seen through the recorded set_arg calls.
"""

import asyncio
import copy
import os
import subprocess
import sys
import threading
import time

import coordinator as coordinator_module
from bindings import BINDING_SETTINGS, COMPACT_SETTINGS, INVERT_SETTINGS, SITE_SETTINGS, SUMMED_SETTINGS, slot_value
from config import APPS_SCHEMA
from coordinator import Coordinator
from gecloud import DEVICE_REFRESH_SECONDS, GE_CLOUD_DUMMIED_SETTINGS, GECloudData, apply_legacy_bindings
from tests.test_ge_cloud import GEC_FULL_REGISTERS, GEC_INFO, GEC_MIXED_REGISTERS, MockGECloudDirect, _gec_devices, _make_rediscovery_ge_cloud
from tests.test_infra import run_async
from userinterface import UserInterface


class _Base:
    """Stand-in for PredBat: args, the apps.yaml snapshot, a recording log and Fetch.set_arg semantics."""

    def __init__(self, args=None, apps_yaml=None):
        """Seed args (and the snapshot, a copy of args unless given)."""
        self.args = copy.deepcopy(args or {})
        self.args_from_apps_yaml = copy.deepcopy(apps_yaml if apps_yaml is not None else self.args)
        self.apps_yaml_override_warned = set()
        self.prefix = "predbat"
        # As PredBat: no registry until one is built, no HA interface until the HA component starts
        self.components = None
        self.ha_interface = None
        self.log_messages = []
        self.set_calls = []
        self.fail_set_arg = None

    def log(self, message):
        """Record a log line."""
        self.log_messages.append(message)

    def get_arg(self, name, default=None, **kwargs):
        """Read args, falling back to default."""
        return self.args.get(name, default)

    def set_arg(self, arg, value, index=None):
        """PredBat.set_arg: None deletes the key, an index pads the list with None and sets that entry, otherwise the whole value."""
        if self.fail_set_arg is not None:
            raise self.fail_set_arg
        self.set_calls.append((arg, copy.deepcopy(value), index))
        if value is None:
            self.args.pop(arg, None)
        elif index is not None:
            if arg not in self.args:
                self.args[arg] = []
            while len(self.args[arg]) <= index:
                self.args[arg].append(None)
            self.args[arg][index] = value
        else:
            self.args[arg] = value


class _TemplatingBase(_Base):
    """A _Base whose get_arg expands {name} templates against args with PredBat's own resolve_arg, as apps.yaml written from a template needs; never looks up HA state."""

    resolve_arg = UserInterface.resolve_arg

    def get_arg(self, name, default=None, index=None, **kwargs):
        """args[name] (default when absent) through the real resolve_arg, indirect off: the template expanded, the entity id itself returned."""
        return self.resolve_arg(name, self.args.get(name, default), default=default, indirect=False, index=index)


class _Components:
    """Stand-in for components.Components: the real Coordinator, a name -> component map and the status lookups assemble() reads."""

    def __init__(self, base, components=None):
        """Build the real Coordinator on base and register this registry on it."""
        self.base = base
        base.components = self
        self.coordinator = Coordinator(base)
        self.components = dict(components or {})

    def get_all(self):
        """Every registered component name."""
        return sorted(self.components)

    def is_active(self, name):
        """Whether the named component is registered and not stopped."""
        return self.components.get(name) is not None

    def is_alive(self, name):
        """Same as is_active, in this stub."""
        return self.is_active(name)

    def load_error(self, name):
        """Never a load error, in this stub."""
        return None

    def get_component(self, name):
        """The registered component, None when unknown or stopped."""
        return self.components.get(name)


class _GECloud:
    """A stub component whose check_automatic_config records its calls."""

    def __init__(self):
        """No calls yet."""
        self.checks = []

    def build_discovery(self):
        """Present so the catalogue treats this as a reporter."""
        return None

    def check_automatic_config(self, slots):
        """Record the slots the coordinator passes."""
        self.checks.append(list(slots))


def _rw(entity_id):
    """A writable entity descriptor."""
    return {"entity_id": entity_id, "access": "rw"}


def _ro(entity_id):
    """A read-only entity descriptor."""
    return {"entity_id": entity_id, "access": "r"}


def _entities(serial):
    """GE Cloud's usual bindings for one battery."""
    return {
        "soc_percent": _ro("sensor.predbat_gecloud_{}_soc".format(serial)),
        "charge_rate": _rw("number.predbat_gecloud_{}_battery_charge_rate".format(serial)),
        "reserve": _rw("number.predbat_gecloud_{}_reserve".format(serial)),
    }


def _record(serial, entities=None, inverter_type="GEC"):
    """One GE Cloud inverter record."""
    record = {"device_id": "gecloud:" + serial, "hardware_ids": {"serial": serial}, "entities": entities if entities is not None else _entities(serial)}
    if inverter_type:
        record["inverter_type"] = inverter_type
    return record


def _report(serials, automatic=True):
    """A GE-Cloud-shaped report with one driven record per serial."""
    return {"automatic": automatic, "inverters": [_record(serial) for serial in serials]}


def _setup(args=None, apps_yaml=None, components=None):
    """(base, registry, coordinator) with gecloud registered unless components says otherwise."""
    base = _Base(args=args, apps_yaml=apps_yaml)
    registry = _Components(base, components if components is not None else {"gecloud": _GECloud()})
    return base, registry, registry.coordinator


def _pairs(calls):
    """set_arg calls as (setting, index) pairs."""
    return [(arg, index) for arg, _, index in calls]


def test_configures_on_report():
    """An opted-in component's report configures its inverter at once, before any explicit configure()."""
    base, registry, coordinator = _setup()
    assert coordinator.allow_automatic("gecloud") is True
    assert base.set_calls == []  # opting in with nothing reported writes nothing
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert base.args["inverter_type"] == ["GEC"], base.args.get("inverter_type")
    assert base.args["num_inverters"] == 1, base.args.get("num_inverters")
    assert base.args["charge_rate"] == ["number.predbat_gecloud_ce1111g111_battery_charge_rate"]
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}
    assert "Coordinator: inverter slot 0 configured from gecloud (gecloud:ce1111g111)" in base.log_messages, base.log_messages
    print("PASS: configures on report")
    return 0


def test_not_opted_in_is_not_configured():
    """A component that never opted in is not configured: with nothing opted in a pass does not even run."""
    base, registry, coordinator = _setup()
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.configure()
    assert base.set_calls == [], base.set_calls
    assert coordinator.bindings is None and coordinator.slot_map == {}
    assert "inverter_type" not in base.args
    print("PASS: not opted in is not configured")
    return 0


def test_unchanged_report_writes_nothing():
    """The same report twice: the second writes nothing and logs nothing but report()'s own line."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    calls = list(base.set_calls)
    lines = len(base.log_messages)
    assert calls
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert base.set_calls == calls, base.set_calls
    assert base.log_messages[lines:] == ["Coordinator: gecloud reported 1 inverters"], base.log_messages[lines:]
    # An explicit pass with nothing new is silent too
    coordinator.configure()
    assert base.set_calls == calls and len(base.log_messages) == lines + 1
    print("PASS: unchanged report writes nothing")
    return 0


def test_second_device_leaves_first_alone():
    """A second inverter is written at index 1 only; the first slot's entries are not rewritten."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["a11111"]))
    first = len(base.set_calls)
    coordinator.report("gecloud", _report(["a11111", "b22222"]))
    second = base.set_calls[first:]
    assert second, "the second device must be written"
    assert all(index == 1 or arg == "num_inverters" for arg, _, index in second), second
    assert ("num_inverters", 2, None) in second, second
    assert coordinator.slot_map == {"gecloud:a11111": 0, "gecloud:b22222": 1}, coordinator.slot_map
    assert base.args["inverter_type"] == ["GEC", "GEC"]
    assert "Coordinator: inverter slot 1 configured from gecloud (gecloud:b22222)" in base.log_messages
    assert base.log_messages.count("Coordinator: inverter slot 0 configured from gecloud (gecloud:a11111)") == 1
    print("PASS: second device leaves the first alone")
    return 0


def test_unreported_source_left_out():
    """Opting in before any report is silent; a later report with no driven inverter warns once and keeps the slot."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    assert not [line for line in base.log_messages if "reported no inverter" in line], base.log_messages
    assert base.set_calls == [], base.set_calls
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}, coordinator.slot_map
    calls = list(base.set_calls)
    empty = {"automatic": True, "inverters": [_record("pv3333", {"pv_power": _ro("sensor.pv3333_pv_power")}, inverter_type=None)]}
    coordinator.report("gecloud", empty)
    coordinator.configure()
    warning = "Warn: Coordinator: gecloud reported no inverter to configure - keeping its existing slots"
    assert base.log_messages.count(warning) == 1, base.log_messages
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}, coordinator.slot_map
    assert base.set_calls == calls, base.set_calls[len(calls):]
    print("PASS: unreported source left out")
    return 0


def test_configure_fills_in_on_second_report():
    """A record that gains a binding later gets exactly that binding written (Review Focus 2)."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111", {"soc_percent": _ro("sensor.ce1111g111_soc")})]})
    first = len(base.set_calls)
    assert base.args["soc_percent"] == ["sensor.ce1111g111_soc"] and "charge_rate" not in base.args
    entities = {"soc_percent": _ro("sensor.ce1111g111_soc"), "charge_rate": _rw("number.ce1111g111_rate")}
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111", entities)]})
    assert _pairs(base.set_calls[first:]) == [("charge_rate", 0)], base.set_calls[first:]
    assert base.args["charge_rate"] == ["number.ce1111g111_rate"]
    print("PASS: configure fills in on a second report")
    return 0


def test_late_inverter_keeps_a_resolved_pattern():
    """A kept re: entry Predbat resolved before the first pass is the resolved entity for an inverter that joins late; an unresolved one is never written."""
    records = [_record(serial, dict(_entities(serial), export_limit=_ro("sensor.predbat_gecloud_{}_export".format(serial)))) for serial in ("ce1111g111", "ce2222g222")]
    apps_yaml = {"export_limit": ["re:(sensor.a_cap)", "re:(sensor.b_cap)"]}
    for resolved, expected in ((["sensor.a_cap", "sensor.b_cap"], ["sensor.a_cap", "sensor.b_cap"]), (["sensor.a_cap", "re:(sensor.b_cap)"], ["sensor.a_cap", None])):
        base, registry, coordinator = _setup(args={"export_limit": resolved}, apps_yaml=apps_yaml)
        coordinator.allow_automatic("gecloud", keep_user_settings=("export_limit",))
        coordinator.report("gecloud", {"automatic": True, "inverters": records[:1]})
        assert base.args["export_limit"] == ["sensor.a_cap"], base.args["export_limit"]
        coordinator.report("gecloud", {"automatic": True, "inverters": records})
        assert base.args["export_limit"] == expected, (resolved, base.args["export_limit"])
    print("PASS: a late inverter keeps a resolved pattern")
    return 0


def test_checker_called_only_on_change():
    """check_automatic_config gets the record slots after a pass that wrote, and is not called after one that did not."""
    gecloud = _GECloud()
    base, registry, coordinator = _setup(components={"gecloud": gecloud})
    coordinator.allow_automatic("gecloud")
    assert gecloud.checks == []
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert gecloud.checks == [[0]], gecloud.checks
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.configure()
    assert gecloud.checks == [[0]], gecloud.checks
    # A PV-only record has no slot and is left out; the slots follow report order
    report = _report(["a11111", "b22222"])
    report["inverters"].insert(1, _record("pv3333", {"pv_power": _ro("sensor.pv3333_pv_power")}, inverter_type=None))
    coordinator.report("gecloud", report)
    assert gecloud.checks == [[0], [0, 1]], gecloud.checks
    print("PASS: checker called only on change")
    return 0


def test_checker_failure_is_logged():
    """A checker that raises is logged; the pass's writes stand and configure() does not raise."""
    gecloud = _GECloud()

    def broken(slots):
        """Fail."""
        raise ValueError("boom")

    gecloud.check_automatic_config = broken
    base, registry, coordinator = _setup(components={"gecloud": gecloud})
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert base.args["inverter_type"] == ["GEC"]
    assert "Warn: Coordinator: gecloud automatic configuration check failed: boom" in base.log_messages, base.log_messages
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}
    print("PASS: checker failure is logged")
    return 0


def test_unconverted_component_warns():
    """A component configuring inverters itself alongside an opted-in one is warned about, once."""
    base, registry, coordinator = _setup(components={"gecloud": _GECloud(), "fox": object()})
    coordinator.report("fox", {"automatic": True, "inverters": [{"device_id": "fox:f11111", "inverter_type": "FoxCloud", "hardware_ids": {"serial": "f11111"}}]})
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    warning = "Warn: Coordinator: fox configures inverters itself and is not yet handled by discovery - running it alongside gecloud is not supported"
    assert warning in base.log_messages, base.log_messages
    coordinator.report("gecloud", _report(["ce1111g111", "ce2222g222"]))
    assert base.log_messages.count(warning) == 1, base.log_messages
    # fox's records are not configured
    assert "fox:f11111" not in coordinator.slot_map
    print("PASS: unconverted component warns")
    return 0


def test_late_unconverted_component_warns():
    """A component reporting automatic inverters after the opted-in one is configured is warned about on the next pass, once."""
    base, registry, coordinator = _setup(components={"gecloud": _GECloud(), "fox": object()})
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    calls = list(base.set_calls)
    coordinator.report("fox", {"automatic": True, "inverters": [{"device_id": "fox:f11111", "inverter_type": "FoxCloud", "hardware_ids": {"serial": "f11111"}}]})
    coordinator.configure()
    warning = "Warn: Coordinator: fox configures inverters itself and is not yet handled by discovery - running it alongside gecloud is not supported"
    assert base.log_messages.count(warning) == 1, base.log_messages
    assert base.set_calls == calls, base.set_calls[len(calls):]  # the pass that warned wrote nothing
    lines = len(base.log_messages)
    coordinator.configure()
    assert base.log_messages[lines:] == [], base.log_messages[lines:]
    print("PASS: late unconverted component warns")
    return 0


def test_modules_import_standalone():
    """bindings, coordinator and the reporters that import them each import in a fresh process, as the standalone CLIs do."""
    predbat_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    failures = 0
    for module in ("bindings", "coordinator", "components", "gecloud", "fox"):
        result = subprocess.run([sys.executable, "-c", "import " + module], cwd=predbat_dir, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            print("ERROR: import {} in a fresh process exited {}:\n{}".format(module, result.returncode, result.stderr))
            failures += 1
    assert failures == 0, "{} module(s) failed to import standalone".format(failures)
    print("PASS: modules import standalone")
    return 0


def test_unconverted_without_automatic_is_quiet():
    """A component reporting inverters with automatic false, or reporting no driven inverter, is not warned about."""
    base, registry, coordinator = _setup(components={"gecloud": _GECloud()})
    coordinator.report("givtcp", {"automatic": False, "inverters": [{"device_id": "givtcp:s11111", "inverter_type": "GE"}]})
    coordinator.report("solar", {"automatic": True, "forecasts": [{"device_id": "solar:site", "kind": "pv"}]})
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert not [line for line in base.log_messages if "configures inverters itself" in line], base.log_messages
    print("PASS: unconverted without automatic is quiet")
    return 0


def test_stop_keeps_slots():
    """A stopped component keeps its slots: nothing is written, and the checker is not looked up on None."""
    gecloud = _GECloud()
    base, registry, coordinator = _setup(components={"gecloud": gecloud})
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    slots = dict(coordinator.slot_map)
    calls = list(base.set_calls)
    registry.components["gecloud"] = None
    coordinator.configure()
    assert base.set_calls == calls, base.set_calls
    assert coordinator.slot_map == slots, coordinator.slot_map
    # Something else overwrites an entry while it is stopped: the pass repairs it, with no checker to call
    base.args["charge_rate"] = ["number.other"]
    coordinator.configure()
    assert base.args["charge_rate"] == ["number.predbat_gecloud_ce1111g111_battery_charge_rate"]
    assert coordinator.slot_map == slots
    assert gecloud.checks == [[0]], gecloud.checks
    assert not [line for line in base.log_messages if "failed" in line], base.log_messages
    print("PASS: stop keeps slots")
    return 0


def test_configure_never_raises():
    """set_arg raising: configure() returns, logs the failure and leaves args as they were."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    base.fail_set_arg = RuntimeError("no writes today")
    before = copy.deepcopy(base.args)
    bindings = copy.deepcopy(coordinator.bindings)
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.configure()
    assert base.args == before, base.args
    assert "Warn: Coordinator: automatic configuration failed: no writes today" in base.log_messages, base.log_messages
    assert coordinator.bindings == bindings and coordinator.slot_map == {}, coordinator.bindings  # the failed pass's bindings are not kept
    # Recovered: the next pass configures normally
    base.fail_set_arg = None
    coordinator.configure()
    assert base.args["inverter_type"] == ["GEC"]
    print("PASS: configure never raises")
    return 0


def test_configure_failure_rolls_back_partial_writes():
    """A set_arg that fails part way through a pass: the writes already made in that pass are undone."""
    base, registry, coordinator = _setup(args={"num_inverters": 1})
    coordinator.allow_automatic("gecloud")
    real = base.set_arg
    count = {"n": 0}

    def flaky(arg, value, index=None):
        """Fail on the third write."""
        count["n"] += 1
        if count["n"] == 3:
            raise RuntimeError("third write")
        real(arg, value, index=index)

    base.set_arg = flaky
    before = copy.deepcopy(base.args)
    coordinator.report("gecloud", _report(["ce1111g111"]))
    assert count["n"] == 3
    assert base.args == before, base.args
    assert "Warn: Coordinator: automatic configuration failed: third write" in base.log_messages, base.log_messages
    print("PASS: configure failure rolls back partial writes")
    return 0


def test_configure_is_serialised():
    """A second configure() does not start building or replaying until the first has returned (Review Focus 3)."""
    events = []

    class _Checker(_GECloud):
        """Records its check, the last step of a pass, in the shared event list."""

        def check_automatic_config(self, slots):
            """Record which thread finished a pass."""
            events.append(("check", threading.current_thread().name))

    base, registry, coordinator = _setup(components={"gecloud": _Checker()})
    coordinator.allow_automatic("gecloud")
    release = threading.Event()
    blocked = threading.Event()
    real_set_arg = base.set_arg
    real_build = coordinator_module.build_bindings

    def blocking_set_arg(arg, value, index=None):
        """Block the first writer until released."""
        events.append(("set_arg", threading.current_thread().name))
        if threading.current_thread().name == "first":
            blocked.set()
            release.wait(5)
        real_set_arg(arg, value, index=index)

    def recording_build(*args, **kwargs):
        """Record which thread entered a pass."""
        events.append(("build", threading.current_thread().name))
        return real_build(*args, **kwargs)

    def first():
        """Report, which configures and blocks in set_arg."""
        coordinator.report("gecloud", _report(["ce1111g111"]))

    def second():
        """Configure while the first pass is blocked."""
        coordinator.configure()

    base.set_arg = blocking_set_arg
    coordinator_module.build_bindings = recording_build
    try:
        thread_one = threading.Thread(target=first, name="first")
        thread_one.start()
        assert blocked.wait(5), "first pass never reached set_arg"
        thread_two = threading.Thread(target=second, name="second")
        thread_two.start()
        time.sleep(0.2)
        assert thread_two.is_alive(), "second configure() must wait for the first"
        assert ("build", "second") not in events, events
        release.set()
        thread_one.join(5)
        thread_two.join(5)
        assert not thread_one.is_alive() and not thread_two.is_alive()
    finally:
        release.set()
        coordinator_module.build_bindings = real_build
        base.set_arg = real_set_arg
    # The first pass ran start to finish (build, every write, its check) before the second built anything
    second_build = events.index(("build", "second"))
    assert events[:second_build][0] == ("build", "first") and events[second_build - 1] == ("check", "first"), events
    assert all(name == "first" for _, name in events[:second_build]), events
    assert events[second_build:] == [("build", "second")], events  # nothing left to write
    assert base.args["charge_rate"] == ["number.predbat_gecloud_ce1111g111_battery_charge_rate"]
    print("PASS: configure is serialised")
    return 0


def test_catalogue_carries_slots():
    """The catalogue gives each configured inverter its slot and carries the bindings in observations."""
    base, registry, coordinator = _setup()
    assert "bindings" not in coordinator.assemble()["observations"]
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    catalogue = coordinator.assemble()
    assert catalogue["inverters"][0]["slot"] == 0, catalogue["inverters"][0]
    assert catalogue["observations"]["bindings"]["inverters"][0]["device_id"] == "gecloud:ce1111g111"
    # The catalogue's copy is not the coordinator's own
    catalogue["observations"]["bindings"]["inverters"][0]["device_id"] = "changed"
    assert coordinator.bindings["inverters"][0]["device_id"] == "gecloud:ce1111g111"
    # An unconfigured record carries no slot
    coordinator.report("other", {"inverters": [{"device_id": "other:x1", "inverter_type": "GE"}]})
    entries = {entry["device_id"]: entry for entry in coordinator.assemble()["inverters"]}
    assert "slot" not in entries["other:x1"], entries
    print("PASS: catalogue carries slots")
    return 0


def test_takeover_and_hole_warnings_logged():
    """build_bindings warnings reach the log prefixed, each distinct text once."""
    apps = {"num_inverters": 3, "inverter_type": ["GE", "", "GE"], "charge_rate": ["number.a_charge_rate", "number.b_charge_rate", "number.givtcp_ce1111g111_charge_rate"]}
    base, registry, coordinator = _setup(args=apps)
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    takeover = "Warn: Coordinator: Inverter slot 2: gecloud inverter ce1111g111 is also configured manually in apps.yaml - discovery is taking over this slot"
    hole = "Warn: Coordinator: Inverter slot 1 is empty below a configured inverter - it has no inverter_type and Predbat will stop on it"
    assert takeover in base.log_messages, base.log_messages
    assert hole in base.log_messages, base.log_messages
    assert coordinator.slot_map == {"gecloud:ce1111g111": 2}
    coordinator.report("gecloud", _report(["ce1111g111", "ce2222g222"]))
    assert base.log_messages.count(takeover) == 1 and base.log_messages.count(hole) == 1, base.log_messages
    print("PASS: takeover and hole warnings logged")
    return 0


def test_summed_lists_keep_resolved_patterns():
    """A manual inverter's resolved re: summed entry is kept: no unresolved pattern is ever written (amendment 2)."""
    raw = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_sa1_charge_rate"], "load_today": ["re:sensor.givtcp_(.+)_load_today"]}
    live = copy.deepcopy(raw)
    live["load_today"] = ["sensor.givtcp_sa1_load_today"]
    base, registry, coordinator = _setup(args=live, apps_yaml=raw)
    coordinator.allow_automatic("gecloud")
    entities = _entities("ce1111g111")
    entities["load_today"] = _ro("sensor.predbat_gecloud_ce1111g111_load_today")
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111", entities)]})
    assert base.args["load_today"] == ["sensor.givtcp_sa1_load_today", "sensor.predbat_gecloud_ce1111g111_load_today"], base.args["load_today"]
    assert coordinator.slot_map == {"gecloud:ce1111g111": 1}
    written = [value for _, value, _ in base.set_calls]
    assert not [value for value in written if "re:" in str(value)], base.set_calls
    calls = list(base.set_calls)
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111", copy.deepcopy(entities))]})
    coordinator.configure()
    assert base.set_calls == calls, base.set_calls[len(calls):]
    print("PASS: summed lists keep resolved patterns")
    return 0


def test_baseline_drops_unresolved_patterns():
    """A re: pattern still unresolved when the baseline is taken counts as unset: a list entry becomes None, a scalar drops the key, and none is ever written."""
    raw = {
        "num_inverters": 1,
        "inverter_type": ["GE"],
        "charge_rate": ["number.givtcp_sa1_charge_rate"],
        "load_today": ["re:sensor.givtcp_(.+)_load_today", "sensor.extra_load_today"],
        "pv_today": "re:sensor.givtcp_(.+)_pv_today",
    }
    base, registry, coordinator = _setup(args=raw, apps_yaml=raw)
    coordinator.allow_automatic("gecloud")
    baseline = coordinator.args_baseline
    assert baseline["load_today"] == [None, "sensor.extra_load_today"], baseline
    assert "pv_today" not in baseline, baseline
    assert coordinator_module.capture_baseline({"battery_temperature": "re:sensor.givtcp_(.+)_temperature", "soc_percent": ("re:x", "sensor.b_soc"), "inverter_limit_charge": [1]}) == {"soc_percent": [None, "sensor.b_soc"]}
    assert baseline["charge_rate"] == ["number.givtcp_sa1_charge_rate"] and baseline["inverter_type"] == ["GE"], baseline
    assert set(baseline) <= BINDING_SETTINGS | {"inverter_type"}, sorted(baseline)
    baseline["charge_rate"].append("changed")
    assert raw["charge_rate"] == ["number.givtcp_sa1_charge_rate"] and base.args["charge_rate"] == ["number.givtcp_sa1_charge_rate"]  # a deep copy
    del baseline["charge_rate"][1]
    entities = dict(_entities("ce1111g111"), load_today=_ro("sensor.predbat_gecloud_ce1111g111_load_today"))
    coordinator.report("gecloud", {"automatic": True, "inverters": [_record("ce1111g111", entities)]})
    assert coordinator.slot_map == {"gecloud:ce1111g111": 1}, coordinator.slot_map
    assert base.args["load_today"] == ["sensor.predbat_gecloud_ce1111g111_load_today", "sensor.extra_load_today"], base.args["load_today"]
    assert not [value for _, value, _ in base.set_calls if "re:" in str(value)], base.set_calls
    print("PASS: baseline drops unresolved patterns")
    return 0


def test_baseline_expands_templates():
    """
    The baseline holds {name} templates expanded as get_arg reads them, each value keeping its shape: a list stays a list, a scalar
    a scalar, an absent key absent, an entry with no template exactly as it was. A template that names a still-unresolved re:
    pattern, or a name args do not have, stays raw - expanding it would give no entity.
    """
    raw = {
        "geserial": "ce1111g111",
        "tcp_serial": "re:sensor.givtcp_(.+)_soc_kwh",
        "num_inverters": 1,
        "inverter_type": ["GEC"],
        "charge_rate": ["number.ge_inverter_{geserial}_battery_charge_power"],
        "soc_percent": "sensor.ge_inverter_{geserial}_battery_soc",
        "load_today": ["sensor.ge_inverter_{geserial}_consumption_today", "sensor.extra_load", None],
        "pv_today": ["sensor.givtcp_{tcp_serial}_pv_today"],
        "import_today": ["sensor.ge_inverter_{missing_name}_grid_import_today"],
        "inverter_limit": [3600],
        "battery_power_invert": True,
        "reserve": ["number.my_reserve"],
    }
    base = _TemplatingBase(args=raw)
    coordinator = _Components(base, {"gecloud": _GECloud()}).coordinator
    coordinator.allow_automatic("gecloud")
    baseline = coordinator.args_baseline
    assert baseline["charge_rate"] == ["number.ge_inverter_ce1111g111_battery_charge_power"], baseline["charge_rate"]
    assert baseline["soc_percent"] == "sensor.ge_inverter_ce1111g111_battery_soc", baseline["soc_percent"]
    assert baseline["load_today"] == ["sensor.ge_inverter_ce1111g111_consumption_today", "sensor.extra_load", None], baseline["load_today"]
    assert baseline["pv_today"] == ["sensor.givtcp_{tcp_serial}_pv_today"], baseline["pv_today"]
    assert baseline["import_today"] == ["sensor.ge_inverter_{missing_name}_grid_import_today"], baseline["import_today"]
    assert baseline["inverter_limit"] == [3600] and baseline["battery_power_invert"] is True and baseline["reserve"] == ["number.my_reserve"], baseline
    assert baseline["inverter_type"] == ["GEC"] and "export_today" not in baseline and "geserial" not in baseline, baseline
    assert base.args == raw  # args themselves keep the templates
    # Without a reader, or with one that gives nothing, the templates are copied as they are
    assert coordinator_module.capture_baseline(raw)["charge_rate"] == raw["charge_rate"]
    assert coordinator_module.capture_baseline(raw, lambda setting: None)["soc_percent"] == raw["soc_percent"]
    print("PASS: baseline expands templates")
    return 0


def test_ge_cloud_serial_expanded_once():
    """ge_cloud_serial is expanded once, with the baseline: a template that cannot resolve logs once, not on every pass, and a resolved one names slot 0 on every pass."""
    apps = {"num_inverters": 1, "inverter_type": ["GEC"], "charge_rate": ["number.my_charge_rate"], "ge_cloud_serial": "{geserial}"}
    base = _TemplatingBase(args=apps)
    coordinator = _Components(base, {"gecloud": _GECloud()}).coordinator
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.configure()
    coordinator.configure()
    unresolved = [line for line in base.log_messages if "can not resolve ge_cloud_serial" in line]
    assert len(unresolved) <= 1, unresolved
    assert coordinator.slot_map == {"gecloud:ce1111g111": 1}, coordinator.slot_map  # unresolved: names no serial, the manual slot stays

    base = _TemplatingBase(args=dict(apps, geserial="ce1111g111"))
    coordinator = _Components(base, {"gecloud": _GECloud()}).coordinator
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.configure()
    coordinator.configure()
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0} and base.args["num_inverters"] == 1, (coordinator.slot_map, base.args["num_inverters"])
    print("PASS: ge_cloud_serial expanded once")
    return 0


def test_release_compacts():
    """A device released below a used slot is closed up: the one above moves down, the move is warned about once, and later passes write nothing."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["a11111", "b22222"]))
    assert coordinator.slot_map == {"gecloud:a11111": 0, "gecloud:b22222": 1}, coordinator.slot_map
    coordinator.report("gecloud", _report(["b22222"]))
    assert coordinator.slot_map == {"gecloud:b22222": 0}, coordinator.slot_map
    assert base.args["num_inverters"] == 1 and base.args["inverter_type"] == ["GEC"], (base.args["num_inverters"], base.args["inverter_type"])
    assert base.args["charge_rate"] == ["number.predbat_gecloud_b22222_battery_charge_rate"], base.args["charge_rate"]
    moved = "Warn: Coordinator: Inverter slot 1 moved to slot 0: gecloud inverter gecloud:b22222 closes the gap left by a device that is no longer reported"
    assert base.log_messages.count(moved) == 1, base.log_messages
    assert not [line for line in base.log_messages if "is empty below" in line], base.log_messages
    calls = list(base.set_calls)
    coordinator.configure()
    coordinator.configure()
    assert base.set_calls == calls, base.set_calls[len(calls):]
    print("PASS: release compacts")
    return 0


def test_assemble_slots_follow_bindings():
    """assemble() takes each record's slot from the bindings it reads, never from a slot map out of step with them."""
    base, registry, coordinator = _setup()
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _report(["ce1111g111"]))
    coordinator.slot_map = {"gecloud:ce1111g111": 3}  # stale, as a reader between two separate assignments could once see
    assert coordinator.assemble()["inverters"][0]["slot"] == 0
    print("PASS: assemble slots follow bindings")
    return 0


def test_allow_automatic_config_wrapper():
    """ComponentBase.allow_automatic_config() reaches the coordinator, and is False with no registry (a standalone harness)."""
    from component_base import ComponentBase

    class _Component(ComponentBase):
        """A concrete ComponentBase, built without __init__ as the component test mocks are."""

        def initialize(self, **kwargs):
            """Nothing to set up."""

    base, registry, coordinator = _setup()
    component = _Component.__new__(_Component)
    component.base = base
    component.component_name = "gecloud"
    assert component.allow_automatic_config(skip_settings=("load_today",), keep_user_settings=("inverter_mode",), include_pv_only=True) is True
    assert coordinator.automatic["gecloud"] == {"skip_settings": frozenset({"load_today"}), "keep_user_settings": frozenset({"inverter_mode"}), "include_pv_only": True, "reset_settings": frozenset(), "match_account_ids": False, "match_own_entities": False}
    assert component.allow_automatic_config(match_account_ids=True) is True
    assert coordinator.automatic["gecloud"]["match_account_ids"] is True, coordinator.automatic["gecloud"]
    component.base = _Base(args={"num_inverters": 1})  # no registry
    assert component.allow_automatic_config() is False
    print("PASS: allow_automatic_config wrapper")
    return 0


def test_allow_automatic_rejects_fallback_user_settings():
    """fallback_user_settings is gone: keeping the user's value is the default, so a component still passing it fails loudly rather than being silently ignored."""
    _, _, coordinator = _setup()
    try:
        coordinator.allow_automatic("gecloud", fallback_user_settings=("soc_max",))
    except TypeError:
        print("PASS: allow_automatic rejects fallback_user_settings")
        return 0
    raise AssertionError("allow_automatic accepted fallback_user_settings")


# ---------------------------------------------------------------------------------------------
# The hybrid site rule: inverter_hybrid from every automatic report's driven records
# ---------------------------------------------------------------------------------------------

HYBRID_ENTITY = "switch.predbat_inverter_hybrid"


class _HAInterface:
    """Stand-in for Predbat's HA interface: records each set_state_external call and, unless told not to, applies it to args."""

    def __init__(self, base, apply=True, fail=None):
        """Bind to base; apply says whether a write changes args["inverter_hybrid"], fail is an exception to raise instead."""
        self.base = base
        self.apply = apply
        self.fail = fail
        self.calls = []

    async def set_state_external(self, entity_id, state, attributes=None):
        """Record the write, then raise or apply it as configured."""
        self.calls.append((entity_id, state))
        if self.fail is not None:
            raise self.fail
        if self.apply:
            self.base.args["inverter_hybrid"] = state


def _hybrid_setup(current=True, apply=True, fail=None):
    """(base, coordinator, ha) with inverter_hybrid starting at current and the recording HA interface on base."""
    base, registry, coordinator = _setup(args={"inverter_hybrid": current})
    ha = _HAInterface(base, apply=apply, fail=fail)
    base.ha_interface = ha
    return base, coordinator, ha


def _hybrid_report(records, automatic=True):
    """A report of (device_id, hybrid, inverter_type) records; hybrid None leaves the field out, inverter_type None makes a PV-only record."""
    inverters = []
    for device_id, hybrid, inverter_type in records:
        record = {"device_id": device_id, "entities": _entities(device_id.split(":")[-1])}
        if inverter_type:
            record["inverter_type"] = inverter_type
        if hybrid is not None:
            record["hybrid"] = hybrid
        inverters.append(record)
    return {"automatic": automatic, "inverters": inverters}


def _hybrid_lines(base):
    """The coordinator's inverter_hybrid log lines."""
    return [line for line in base.log_messages if "inverter_hybrid" in line]


def test_hybrid_one_false_turns_off():
    """One automatic driven record saying not hybrid turns inverter_hybrid off, even beside a hybrid one; opted in, configure() does not write it twice."""
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", True, "GEC")]))
    assert ha.calls == [], ha.calls  # all known records are hybrid and the switch is already on
    coordinator.report("alphaess", _hybrid_report([("alphaess:b", False, "AlphaESS")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    assert coordinator.hybrid_decision() == (False, ["alphaess:b"]), coordinator.hybrid_decision()
    coordinator.configure()
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    print("PASS: hybrid one false turns off")
    return 0


def test_hybrid_all_true_turns_on():
    """Every known driven record hybrid, the switch off: one write turning it on."""
    base, coordinator, ha = _hybrid_setup(current=False)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", True, "GEC"), ("gecloud:b", True, "GEC")]))
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    assert base.args["inverter_hybrid"] is True
    print("PASS: hybrid all true turns on")
    return 0


def test_hybrid_nothing_known_untouched():
    """Records that do not say: the switch is left alone, either way round."""
    for current in (True, False):
        base, coordinator, ha = _hybrid_setup(current=current)
        coordinator.report("gecloud", _hybrid_report([("gecloud:a", None, "GEC"), ("gecloud:b", None, "GEC")]))
        assert ha.calls == [], ha.calls
        assert coordinator.hybrid_decision() == (None, []), coordinator.hybrid_decision()
        assert _hybrid_lines(base) == [], base.log_messages
    print("PASS: hybrid nothing known untouched")
    return 0


def test_hybrid_ignores_pv_only():
    """A PV-only record (no inverter_type) does not count: alone it decides nothing, beside a hybrid driven record it does not turn the switch off."""
    base, coordinator, ha = _hybrid_setup(current=False)
    coordinator.report("gecloud", _hybrid_report([("gecloud:pv", False, None)]))
    assert ha.calls == [], ha.calls
    coordinator.report("gecloud", _hybrid_report([("gecloud:pv", False, None), ("gecloud:a", True, "GEC")]))
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    print("PASS: hybrid ignores pv only")
    return 0


def test_hybrid_ignores_non_automatic_report():
    """A report with automatic false, or with no automatic at all, does not change Predbat's settings."""
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")], automatic=False))
    assert ha.calls == [], ha.calls
    coordinator.report("givtcp", {"inverters": [{"device_id": "givtcp:b", "inverter_type": "GE", "hybrid": False}]})
    assert ha.calls == [], ha.calls
    assert coordinator.hybrid_decision() == (None, []), coordinator.hybrid_decision()
    print("PASS: hybrid ignores non automatic report")
    return 0


def test_hybrid_no_write_when_unchanged():
    """The decision already matches the switch: nothing is written or logged."""
    for value in (True, False):
        base, coordinator, ha = _hybrid_setup(current=value)
        coordinator.report("gecloud", _hybrid_report([("gecloud:a", value, "GEC")]))
        assert ha.calls == [], ha.calls
        assert _hybrid_lines(base) == [], base.log_messages
    print("PASS: hybrid no write when unchanged")
    return 0


def _deferred_writes(base):
    """Give base a create_task that holds each coroutine instead of running it; returns the list they are held in."""
    held = []

    def create_task(coro, name="TaskCreate"):
        """Hold the coroutine, as a task not yet run."""
        held.append(coro)

    base.create_task = create_task
    return held


def _report_in_loop(coordinator, name, report):
    """File a report from inside a running event loop, as a component's run() does, so the write is handed to base.create_task."""

    async def component_run():
        """A component's run() filing its report."""
        coordinator.report(name, report)

    run_async(component_run())


def _land(coro):
    """Run one held write to completion on a loop of its own."""
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(coro)
    finally:
        loop.close()


def test_hybrid_write_not_repeated_while_pending():
    """A write still in flight is not sent again by a second changed report; once it lands it is no longer pending."""
    base, coordinator, ha = _hybrid_setup(current=True)
    held = _deferred_writes(base)
    _report_in_loop(coordinator, "gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    _report_in_loop(coordinator, "alphaess", _hybrid_report([("alphaess:b", False, "AlphaESS")]))
    assert len(held) == 1 and ha.calls == [], (held, ha.calls)
    assert coordinator.hybrid_pending is False
    _land(held.pop())
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    assert base.args["inverter_hybrid"] is False and coordinator.hybrid_pending is None
    print("PASS: hybrid write not repeated while pending")
    return 0


def test_hybrid_user_override_corrected():
    """The write lands, the user turns the switch back, and the very next changed report sets it again."""
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    assert ha.calls == [(HYBRID_ENTITY, False)] and base.args["inverter_hybrid"] is False, ha.calls
    assert coordinator.hybrid_pending is None
    base.args["inverter_hybrid"] = True
    coordinator.report("alphaess", _hybrid_report([("alphaess:b", None, "AlphaESS")]))
    assert ha.calls == [(HYBRID_ENTITY, False), (HYBRID_ENTITY, False)], ha.calls
    assert base.args["inverter_hybrid"] is False
    # A write that completes without changing the setting is not pending either: the next changed report sends it again
    base, coordinator, ha = _hybrid_setup(current=True, apply=False)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    coordinator.report("alphaess", _hybrid_report([("alphaess:b", None, "AlphaESS")]))
    assert ha.calls == [(HYBRID_ENTITY, False), (HYBRID_ENTITY, False)], ha.calls
    print("PASS: hybrid user override corrected")
    return 0


def test_hybrid_old_failure_keeps_newer_pending():
    """An older write failing after a newer one was scheduled leaves the newer value pending; the newer one landing clears it."""
    base, coordinator, ha = _hybrid_setup(current=True)
    held = _deferred_writes(base)
    _report_in_loop(coordinator, "gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    assert coordinator.hybrid_pending is False and len(held) == 1
    # The setting moves to False by other means, then the decision becomes True: a newer write, of True, is scheduled
    base.args["inverter_hybrid"] = False
    _report_in_loop(coordinator, "gecloud", _hybrid_report([("gecloud:a", True, "GEC")]))
    assert coordinator.hybrid_pending is True and len(held) == 2
    ha.fail = RuntimeError("late")
    _land(held.pop(0))  # the older write, of False, fails
    assert coordinator.hybrid_pending is True, coordinator.hybrid_pending
    assert [line for line in base.log_messages if line.startswith("Warn:")] == ["Warn: Coordinator: could not set inverter_hybrid: late"], base.log_messages
    ha.fail = None
    _land(held.pop(0))
    assert base.args["inverter_hybrid"] is True and coordinator.hybrid_pending is None
    print("PASS: hybrid old failure keeps newer pending")
    return 0


def test_hybrid_runs_without_opt_in():
    """A component that never called allow_automatic() still drives the rule, and an unchanged report does not re-run it."""
    base, coordinator, ha = _hybrid_setup(current=True)
    assert coordinator.automatic == {}
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    assert base.set_calls == [], base.set_calls  # no slot configuration ran
    base.args["inverter_hybrid"] = True
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))  # unchanged
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    print("PASS: hybrid runs without opt in")
    return 0


def test_hybrid_never_raises():
    """The HA write raising: no exception, one Warn line, and the pending value clears so a later changed report tries again."""
    base, coordinator, ha = _hybrid_setup(current=True, fail=RuntimeError("boom"))
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    warnings = [line for line in base.log_messages if line.startswith("Warn:")]
    assert warnings == ["Warn: Coordinator: could not set inverter_hybrid: boom"], base.log_messages
    assert coordinator.hybrid_pending is None
    assert not [line for line in base.log_messages if line.startswith("Error:")], base.log_messages
    # Scheduling itself failing is caught the same way
    base, coordinator, ha = _hybrid_setup(current=True)

    def broken_get_arg(name, default=None, **kwargs):
        """A get_arg that fails."""
        raise ValueError("no args")

    base.get_arg = broken_get_arg
    coordinator.report("gecloud", _hybrid_report([("gecloud:b", False, "GEC")]))
    assert ha.calls == [], ha.calls
    assert [line for line in base.log_messages if line.startswith("Warn:")] == ["Warn: Coordinator: could not set inverter_hybrid: no args"], base.log_messages
    print("PASS: hybrid never raises")
    return 0


def test_hybrid_log_line():
    """The exact line naming the deciding records, for off and for on."""
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC"), ("gecloud:b", True, "GEC")]))
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set off - gecloud:a reports it is not a hybrid inverter"], base.log_messages
    base, coordinator, ha = _hybrid_setup(current=False)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", True, "GEC"), ("gecloud:b", True, "GEC")]))
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set on - gecloud:a, gecloud:b report they are hybrid inverters"], base.log_messages
    base, coordinator, ha = _hybrid_setup(current=False)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", True, "GEC")]))
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set on - gecloud:a reports it is a hybrid inverter"], base.log_messages
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC"), ("gecloud:b", False, "GEC")]))
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set off - gecloud:a, gecloud:b report they are not hybrid inverters"], base.log_messages
    print("PASS: hybrid log line")
    return 0


def test_hybrid_waits_for_ha_interface():
    """Before the HA component starts (ha_interface None) the rule does nothing and logs nothing."""
    base, registry, coordinator = _setup(args={"inverter_hybrid": True})
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC")]))
    coordinator.apply_hybrid()
    assert _hybrid_lines(base) == [] and coordinator.hybrid_pending is None, base.log_messages
    print("PASS: hybrid waits for ha_interface")
    return 0


def test_hybrid_scheduled_from_a_running_loop():
    """Called inside a running event loop (a component's thread) the write is handed to base.create_task, or to a thread of its own without one - never awaited inline."""
    base, coordinator, ha = _hybrid_setup(current=True)
    threads = []

    def create_task(coro, name="TaskCreate"):
        """hass.Hass.create_task: run the coroutine to completion on a new thread."""
        thread = threading.Thread(target=lambda: asyncio.run(coro), name=name)
        thread.start()
        threads.append(thread)
        return thread

    base.create_task = create_task

    async def component_run(report):
        """A component's run(), filing its report from inside its loop."""
        coordinator.report("gecloud", report)
        return asyncio.get_running_loop()

    run_async(component_run(_hybrid_report([("gecloud:a", False, "GEC")])))
    for thread in threads:
        thread.join(5)
    assert len(threads) == 1, threads
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    assert base.args["inverter_hybrid"] is False
    # No create_task on the base (the command-line harness): the coordinator runs the write on its own thread
    del base.create_task
    before = set(threading.enumerate())
    run_async(component_run(_hybrid_report([("gecloud:a", True, "GEC")])))
    for thread in set(threading.enumerate()) - before:
        thread.join(5)
    assert ha.calls == [(HYBRID_ENTITY, False), (HYBRID_ENTITY, True)], ha.calls
    assert base.args["inverter_hybrid"] is True
    print("PASS: hybrid scheduled from a running loop")
    return 0


def test_hybrid_lost_value_keeps_last_known():
    """A mixed fleet whose not-hybrid record loses its value on alternate reports: one write (off) and no flapping."""
    base, coordinator, ha = _hybrid_setup(current=True)
    for rai in (False, None, False, None, False, None):
        coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", rai, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    assert base.args["inverter_hybrid"] is False
    assert coordinator.hybrid_decision() == (False, ["solis:B"]), coordinator.hybrid_decision()
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set off - solis:B reports it is not a hybrid inverter"], base.log_messages
    print("PASS: hybrid lost value keeps last known")
    return 0


def test_hybrid_removed_device_forgotten():
    """A device no longer in its source's report stops counting: with only the hybrid device left the switch goes on, and the removed one does not come back."""
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", False, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False), (HYBRID_ENTITY, True)], ha.calls
    assert coordinator.hybrid_decision() == (True, ["solis:A"]), coordinator.hybrid_decision()
    # Back without a value: it was forgotten when it left, so it is unknown and the switch stays on
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", None, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False), (HYBRID_ENTITY, True)], ha.calls
    assert coordinator.hybrid_decision() == (True, ["solis:A"]), coordinator.hybrid_decision()
    # The same device_id under another source is a different device: one source's memory is not another's
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", False, "SolisCloud")]))
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud")]))
    coordinator.report("other", _hybrid_report([("solis:B", None, "SolisCloud")]))
    assert coordinator.hybrid_decision() == (True, ["solis:A"]), coordinator.hybrid_decision()
    print("PASS: hybrid removed device forgotten")
    return 0


def test_hybrid_never_known_stays_unknown():
    """A device whose value was never known stays unknown beside one that is; a report without automatic still feeds nothing into the decision."""
    base, coordinator, ha = _hybrid_setup(current=False)
    for _ in range(3):
        coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", None, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    assert coordinator.hybrid_decision() == (True, ["solis:A"]), coordinator.hybrid_decision()
    # A report with automatic false still decides nothing, with a remembered value or without
    base, coordinator, ha = _hybrid_setup(current=True)
    coordinator.report("solis", _hybrid_report([("solis:B", False, "SolisCloud")], automatic=False))
    coordinator.report("solis", _hybrid_report([("solis:B", None, "SolisCloud")], automatic=False))
    assert ha.calls == [] and coordinator.hybrid_decision() == (None, []), (ha.calls, coordinator.hybrid_decision())
    print("PASS: hybrid never known stays unknown")
    return 0


OVERRIDE_LINE = "Coordinator: inverter_hybrid set {} - inverter_hybrid_override in apps.yaml"


def _override_setup(override, current=True, apps=None):
    """(base, coordinator, ha) as _hybrid_setup, with inverter_hybrid_override (unless override is None) and any other apps.yaml settings in args."""
    args = dict(apps or {}, inverter_hybrid=current)
    if override is not None:
        args["inverter_hybrid_override"] = override
    base, registry, coordinator = _setup(args=args)
    ha = _HAInterface(base)
    base.ha_interface = ha
    return base, coordinator, ha


def _hybrid_gecloud_report(serials_hybrid):
    """A GE-Cloud-shaped automatic report of (serial, hybrid) records, bound to slots when GE Cloud is opted in; hybrid None leaves the field out."""
    records = []
    for serial, hybrid in serials_hybrid:
        record = _record(serial)
        if hybrid is not None:
            record["hybrid"] = hybrid
        records.append(record)
    return {"automatic": True, "inverters": records}


def test_hybrid_override_single_holds():
    """A single inverter_hybrid_override holds the switch whatever the records say, and a later report does not undo it."""
    for value, record_value in ((True, False), (False, True)):
        base, coordinator, ha = _override_setup(value, current=not value)
        coordinator.report("solis", _hybrid_report([("solis:A", record_value, "SolisCloud")]))
        assert ha.calls == [(HYBRID_ENTITY, value)], ha.calls
        assert _hybrid_lines(base) == [OVERRIDE_LINE.format("on" if value else "off")], base.log_messages
        assert coordinator.hybrid_decision() == (value, ["inverter_hybrid_override in apps.yaml"]), coordinator.hybrid_decision()
        # Later reports, still saying the opposite, write nothing; a hand-set value is put back on the next changed one
        coordinator.report("solis", _hybrid_report([("solis:A", record_value, "SolisCloud"), ("solis:B", record_value, "SolisCloud")]))
        assert ha.calls == [(HYBRID_ENTITY, value)], ha.calls
        base.args["inverter_hybrid"] = not value
        coordinator.report("solis", _hybrid_report([("solis:A", record_value, "SolisCloud")]))
        assert ha.calls == [(HYBRID_ENTITY, value), (HYBRID_ENTITY, value)], ha.calls
    # A recognisable boolean string counts as the boolean
    base, coordinator, ha = _override_setup("off", current=True)
    coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    # A site with no discovery report at all: the startup pass (configure(), nothing opted in) still applies it
    base, coordinator, ha = _override_setup(False, current=True, apps={"num_inverters": 1, "inverter_type": ["GE"]})
    coordinator.configure()
    assert ha.calls == [(HYBRID_ENTITY, False)] and base.args["inverter_hybrid"] is False, ha.calls
    coordinator.configure()
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    print("PASS: hybrid override single holds")
    return 0


def test_hybrid_override_list_discovered_slot():
    """A list entry replaces the verdict of the discovered record in its slot: overriding a False to True turns the switch on."""
    base, coordinator, ha = _override_setup([True], current=False)
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _hybrid_gecloud_report([("ce1111g111", False)]))
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}, coordinator.slot_map
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    assert coordinator.hybrid_decision() == (True, ["inverter_hybrid_override[0]"]), coordinator.hybrid_decision()
    assert _hybrid_lines(base) == ["Coordinator: inverter_hybrid set on - inverter_hybrid_override[0] reports it is a hybrid inverter"], base.log_messages
    # Only that slot is overridden: a second record saying not hybrid, in slot 1, still turns the switch off
    coordinator.report("gecloud", _hybrid_gecloud_report([("ce1111g111", False), ("ce2222g222", False)]))
    assert coordinator.hybrid_decision() == (False, ["gecloud:ce2222g222"]), coordinator.hybrid_decision()
    assert ha.calls == [(HYBRID_ENTITY, True), (HYBRID_ENTITY, False)], ha.calls
    # The user's entry counts even when the slot's component reports with automatic off
    base, coordinator, ha = _override_setup([False], current=True)
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", dict(_hybrid_gecloud_report([("ce1111g111", True)]), automatic=False))
    assert coordinator.slot_map == {"gecloud:ce1111g111": 0}, coordinator.slot_map
    assert coordinator.hybrid_decision() == (False, ["inverter_hybrid_override[0]"]), coordinator.hybrid_decision()
    print("PASS: hybrid override list discovered slot")
    return 0


def test_hybrid_override_list_manual_slot():
    """A list entry for a manual slot counts as that inverter's verdict, with or without a configure pass; a free slot or one past the inverters counts for nothing."""
    manual = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.a_charge_rate"]}
    base, coordinator, ha = _override_setup([False], current=True, apps=manual)
    coordinator.allow_automatic("gecloud")
    coordinator.report("gecloud", _hybrid_gecloud_report([("ce1111g111", True)]))
    assert coordinator.slot_map == {"gecloud:ce1111g111": 1}, coordinator.slot_map
    assert coordinator.bindings["inverters"][0]["origin"] == "manual", coordinator.bindings
    assert coordinator.hybrid_decision() == (False, ["inverter_hybrid_override[0]"]), coordinator.hybrid_decision()
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    # Nothing opted in, so no bindings: the apps.yaml inverters (num_inverters) are the manual slots
    base, coordinator, ha = _override_setup([True], current=False, apps=manual)
    coordinator.configure()
    assert coordinator.bindings is None
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    assert coordinator.hybrid_decision() == (True, ["inverter_hybrid_override[0]"]), coordinator.hybrid_decision()
    # An entry past the configured inverters names no inverter and decides nothing
    base, coordinator, ha = _override_setup([None, False], current=True, apps=manual)
    coordinator.configure()
    assert ha.calls == [] and coordinator.hybrid_decision() == (None, []), (ha.calls, coordinator.hybrid_decision())
    print("PASS: hybrid override list manual slot")
    return 0


def test_hybrid_override_none_entries_leave_records():
    """None entries, a missing entry or an empty list leave each slot to its record."""
    for override in ([None], [None, None], []):
        base, coordinator, ha = _override_setup(override, current=True)
        coordinator.allow_automatic("gecloud")
        coordinator.report("gecloud", _hybrid_gecloud_report([("ce1111g111", False), ("ce2222g222", True)]))
        assert coordinator.hybrid_decision() == (False, ["gecloud:ce1111g111"]), (override, coordinator.hybrid_decision())
        assert ha.calls == [(HYBRID_ENTITY, False)], (override, ha.calls)
        assert not [line for line in base.log_messages if line.startswith("Warn:")], base.log_messages
    # The I1 fix holds with an override list in place: a record that loses its value keeps its last one
    base, coordinator, ha = _override_setup([None], current=True)
    for rai in (False, None, False, None):
        coordinator.report("solis", _hybrid_report([("solis:A", True, "SolisCloud"), ("solis:B", rai, "SolisCloud")]))
    assert ha.calls == [(HYBRID_ENTITY, False)], ha.calls
    print("PASS: hybrid override none entries leave records")
    return 0


def test_hybrid_override_not_the_switch(my_predbat):
    """The inverter_hybrid switch's own value (its CONFIG_ITEM, which wins in get_arg) is never read as the override."""
    # The stub base: args carry inverter_hybrid only
    base, coordinator, ha = _override_setup(None, current=False)
    assert coordinator.hybrid_decision() == (None, []), coordinator.hybrid_decision()
    coordinator.configure()
    assert ha.calls == [], ha.calls
    # The real PredBat get_arg: the switch's CONFIG_ITEM answers for inverter_hybrid, and nothing for the override key
    if my_predbat is None:
        print("PASS: hybrid override not the switch (stub base only, no PredBat given)")
        return 0
    saved_args = dict(my_predbat.args)
    saved_errors = copy.deepcopy(getattr(my_predbat, "arg_errors", {}))
    saved_warnings = copy.deepcopy(getattr(my_predbat, "arg_warnings", {}))
    try:
        my_predbat.args.pop("inverter_hybrid_override", None)
        assert isinstance(my_predbat.get_arg("inverter_hybrid", True), bool)
        coordinator = Coordinator(my_predbat)
        assert coordinator.hybrid_override() is None, coordinator.hybrid_override()
        my_predbat.args["inverter_hybrid_override"] = False
        assert coordinator.hybrid_override() is False, coordinator.hybrid_override()
        my_predbat.args["inverter_hybrid_override"] = [True, None]
        assert coordinator.hybrid_override() == [True, None], coordinator.hybrid_override()
        # APPS_SCHEMA takes both forms, a list with None entries included
        assert APPS_SCHEMA["inverter_hybrid_override"]["type"] == "boolean|boolean_list", APPS_SCHEMA.get("inverter_hybrid_override")
        for value in (True, [True, None]):
            my_predbat.args["inverter_hybrid_override"] = value
            my_predbat.validate_config()
            assert "inverter_hybrid_override" not in my_predbat.arg_errors, (value, my_predbat.arg_errors)
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.arg_errors = saved_errors
        my_predbat.arg_warnings = saved_warnings
    print("PASS: hybrid override not the switch")
    return 0


def test_hybrid_override_malformed_ignored():
    """A value that is not a boolean, or a list of booleans and None, is ignored with one Warn line naming the key; the records decide."""
    for override, warning in (
        ("maybe", "Warn: Coordinator: inverter_hybrid_override in apps.yaml is 'maybe', not true, false or a list of them - ignored"),
        ({"slot": 0}, "Warn: Coordinator: inverter_hybrid_override in apps.yaml is {'slot': 0}, not true, false or a list of them - ignored"),
        (1, "Warn: Coordinator: inverter_hybrid_override in apps.yaml is 1, not true, false or a list of them - ignored"),
    ):
        base, coordinator, ha = _override_setup(override, current=True)
        coordinator.report("solis", _hybrid_report([("solis:A", False, "SolisCloud")]))
        coordinator.report("solis", _hybrid_report([("solis:A", False, "SolisCloud"), ("solis:B", None, "SolisCloud")]))
        assert ha.calls == [(HYBRID_ENTITY, False)], (override, ha.calls)
        assert [line for line in base.log_messages if line.startswith("Warn:")] == [warning], base.log_messages
    # One bad entry in a list is ignored on its own; the good ones still count
    base, coordinator, ha = _override_setup(["maybe", True], current=False, apps={"num_inverters": 2, "inverter_type": ["GE", "GE"]})
    coordinator.configure()
    coordinator.configure()
    assert ha.calls == [(HYBRID_ENTITY, True)], ha.calls
    assert [line for line in base.log_messages if line.startswith("Warn:")] == ["Warn: Coordinator: inverter_hybrid_override[0] in apps.yaml is 'maybe', not true, false or None - ignored"], base.log_messages
    # YAML reads a bare None as the string "None": as a list entry or the whole value it means not set, quietly
    base, coordinator, ha = _override_setup(["None", "null", True], current=False, apps={"num_inverters": 3, "inverter_type": ["GE", "GE", "GE"]})
    assert coordinator.hybrid_override() == [None, None, True], coordinator.hybrid_override()
    base, coordinator, ha = _override_setup("None", current=True)
    assert coordinator.hybrid_override() is None
    assert not [line for line in base.log_messages if line.startswith("Warn:")], base.log_messages
    print("PASS: hybrid override malformed ignored")
    return 0


def test_inverter_records_copy():
    """Coordinator.inverter_records() is a deep copy of one source's validated records; ComponentBase.discovery_inverter_records() wraps it, [] without a coordinator."""
    from component_base import ComponentBase

    class _Component(ComponentBase):
        """A concrete ComponentBase, built without __init__ as the component test mocks are."""

        def initialize(self, **kwargs):
            """Nothing to set up."""

    base, registry, coordinator = _setup()
    assert coordinator.inverter_records("gecloud") == []
    coordinator.report("gecloud", _hybrid_report([("gecloud:a", False, "GEC"), ("gecloud:b", None, "GEC")]))
    records = coordinator.inverter_records("gecloud")
    assert [record["device_id"] for record in records] == ["gecloud:a", "gecloud:b"], records
    assert records[0]["hybrid"] is False and "hybrid" not in records[1]
    records[0]["entities"]["reserve"]["entity_id"] = "changed"
    assert coordinator.reports["gecloud"]["inverters"][0]["entities"]["reserve"]["entity_id"] != "changed"
    component = _Component.__new__(_Component)
    component.base = _Base(args={"num_inverters": 1})
    assert component.discovery_inverter_records("gecloud") == []  # no registry
    component.base = base
    assert [record["device_id"] for record in component.discovery_inverter_records("gecloud")] == ["gecloud:a", "gecloud:b"]
    print("PASS: inverter records copy")
    return 0


# ---------------------------------------------------------------------------------------------
# Acceptance: GE Cloud's previous automatic configuration against discovery's, from the same args
# ---------------------------------------------------------------------------------------------

# What the comparison covers: the whole inverter configuration
CONFIGURATION_SETTINGS = ("num_inverters", "inverter_type") + tuple(sorted(BINDING_SETTINGS | SITE_SETTINGS))

# The per-slot settings: every binding setting but the compact summed lists, whose index is not a slot
SLOT_SETTINGS = ("inverter_type",) + tuple(sorted(BINDING_SETTINGS - set(COMPACT_SETTINGS)))


def _attach(ge, base, name="gecloud"):
    """Put a MockGECloudDirect on a _Base: base.args is its args, set_arg and log go through the base, and the base gains the mock base's stand-ins."""
    for attribute, value in vars(ge.base).items():
        if not hasattr(base, attribute):
            setattr(base, attribute, value)
    ge.base = base
    ge.config_args = base.args
    ge.args = base.args
    ge.component_name = name
    ge.set_arg = base.set_arg

    def log(message):
        """Record the line on the component and in the base's log, which the coordinator writes to as well."""
        ge.log_messages.append(message)
        base.log(message)

    ge.log = log


class _AutoGECloud(MockGECloudDirect):
    """The real GECloudDirect on a _Base: only the HTTP and Home Assistant layers are MockGECloudDirect's stand-ins."""

    def __init__(self, base):
        """Build the mock and attach it to base as the "gecloud" component."""
        super().__init__()
        _attach(self, base)


def _entity(domain, device, suffix):
    """A GE Cloud entity id."""
    return "{}.predbat_gecloud_{}_{}".format(domain, device, suffix)


def _install(ge, devices, settings, info, site):
    """Give ge the discovered install: devices, settings, info and, when site is (limit_w, inverters), the site's export limit."""
    ge.devices_dict = copy.deepcopy(devices)
    ge.settings = copy.deepcopy(settings)
    ge.info = copy.deepcopy(info or {})
    if site is not None:
        ge.site_id = "site001"
        ge.site_export_limit, ge.site_inverters = site[0], list(site[1])


def _automatic_run(devices, settings, info, start, site=None, base_class=_Base):
    """
    One GE Cloud automatic configuration through a real Coordinator from args `start` (also the apps.yaml snapshot).

    Runs the real async_automatic_config(), then the real refresh_discovery(), as run() does in one cycle. Then
    two more configure() passes, as Predbat runs after phase 1 and at the startup barrier, which must write
    nothing: a pass that rebuilds from args an earlier pass rewrote must reach the same configuration. base_class builds
    the base (_TemplatingBase to expand {name} templates as PredBat does). Returns (ge, base).
    """
    base = base_class(args=start, apps_yaml=start)
    ge = _AutoGECloud(base)
    _install(ge, devices, settings, info, site)
    _Components(base, {"gecloud": ge})
    run_async(ge.async_automatic_config(ge.devices_dict))
    ge.refresh_discovery()
    settled = copy.deepcopy(base.args)
    calls = len(base.set_calls)
    base.components.coordinator.configure()
    base.components.coordinator.configure()
    assert base.set_calls[calls:] == [], "a later configure() pass wrote {}".format(base.set_calls[calls:])
    assert base.args == settled, "a later configure() pass changed args: {}".format(compare_configuration(settled, base.args))
    return ge, base


def _starting_args(config=None, apps_yaml=None):
    """The args both runs start from: the component's config settings, then the user's apps.yaml entries."""
    start = copy.deepcopy(config or {})
    start.update(copy.deepcopy(apps_yaml or {}))
    return start


def run_new(devices, settings, info=None, config=None, apps_yaml=None, base_class=_Base):
    """Run GE Cloud's automatic configuration through a real Coordinator, and return (new_args, new_run_log)."""
    ge, base = _automatic_run(devices, settings, info, _starting_args(config, apps_yaml), base_class=base_class)
    return base.args, list(base.log_messages)


def _legacy_run(devices, settings, info, start, site=None):
    """The previous automatic configuration from args `start` (also the apps.yaml snapshot): _legacy_bindings() applied to a copy of start by the rules it was written with."""
    ge = _AutoGECloud(_Base(args=start, apps_yaml=start))
    _install(ge, devices, settings, info, site)
    return apply_legacy_bindings(ge._legacy_bindings(ge.devices_dict), start, start)


def run_old_and_new(devices, settings, info=None, config=None, apps_yaml=None, site=None) -> tuple[dict, dict, list[str]]:
    """GE Cloud's configuration twice from the same starting args - the previous automatic configuration, then the real one through a Coordinator - as (old_args, new_args, new_run_log); site is (limit_w, inverters) or None."""
    start = _starting_args(config, apps_yaml)
    old_args = _legacy_run(devices, settings, info, copy.deepcopy(start), site=site)
    _, new_base = _automatic_run(devices, settings, info, copy.deepcopy(start), site=site)
    return old_args, new_base.args, list(new_base.log_messages)


def _normal(value):
    """An args value as the comparison sees it: trailing None entries dropped, and absent, None or all-None all None."""
    if isinstance(value, (list, tuple)):
        value = list(value)
        while value and value[-1] is None:
            value.pop()
        return value or None
    return value


def _all_false(value):
    """Whether a normalised invert setting value is all-False: False, or a list whose every entry is False or None."""
    if isinstance(value, list):
        return all(entry is False or entry is None for entry in value)
    return value is False


def compare_configuration(old_args, new_args, known=()) -> list[str]:
    """
    Every difference in num_inverters, inverter_type, BINDING_SETTINGS and SITE_SETTINGS, except the settings named in `known`.

    Trailing None entries and an all-None key against an absent key are equal. An unset INVERT_SETTINGS member against an
    all-False one is equal too: discovery writes False per slot where the old configuration left the key unset, and
    inverter.py reads both as False. Nothing else is normalised.
    """
    differences = []
    for setting in CONFIGURATION_SETTINGS:
        if setting in known:
            continue
        old, new = _normal(old_args.get(setting)), _normal(new_args.get(setting))
        if setting in INVERT_SETTINGS and ((old is None and _all_false(new)) or (new is None and _all_false(old))):
            continue
        if old != new:
            differences.append("{}: old {!r} new {!r}".format(setting, old, new))
    return differences


def _assert_new_run_clean(log):
    """The new run's checker ran and logged no unexpected difference, and the coordinator warned about nothing."""
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery set")], log
    assert any(line.startswith("Info: GECloud: discovery configuration matches") for line in log), log
    assert not [line for line in log if line.startswith("Warn: Coordinator")], log


def _assert_accepted(old, new, log, known=None):
    """
    The old and new configurations are equal apart from `known` ({setting: (old value, new value)}), each of
    which must differ in exactly that way, and the new run is clean.
    """
    known = known or {}
    differences = compare_configuration(old, new, known=tuple(known))
    assert differences == [], "\n".join(differences)
    for setting, (old_value, new_value) in known.items():
        assert _normal(old_value) != _normal(new_value), "{} is listed as known but the expected values do not differ".format(setting)
        assert _normal(old.get(setting)) == _normal(old_value), "{}: old run {!r}, documented {!r}".format(setting, old.get(setting), old_value)
        assert _normal(new.get(setting)) == _normal(new_value), "{}: new run {!r}, documented {!r}".format(setting, new.get(setting), new_value)
    _assert_new_run_clean(log)


def _one_battery(pv=None):
    """(devices, settings, info) for battery001 with every control register and a meter, plus PV-only devices."""
    devices = _gec_devices(battery=["battery001"], pv=pv, meters={"battery001": [1001]})
    info = {"battery001": GEC_INFO}
    info.update({device: {"info": {"model": "GIV-PV"}} for device in pv or []})
    return devices, {"battery001": dict(GEC_FULL_REGISTERS)}, info


def _two_batteries(meters, second=None, gateway=None, ems=None):
    """(devices, settings, info) for battery001 and battery002 with the given meter serial lists; second is battery002's registers."""
    devices = _gec_devices(battery=["battery001", "battery002"], meters={"battery001": meters[0], "battery002": meters[1]} if meters else None, gateway=gateway, ems=ems)
    settings = {"battery001": dict(GEC_FULL_REGISTERS), "battery002": dict(second or GEC_FULL_REGISTERS)}
    return devices, settings, {"battery001": GEC_INFO, "battery002": GEC_INFO}


def test_accept_single():
    """One battery inverter: the base case."""
    old, new, log = run_old_and_new(*_one_battery())
    _assert_accepted(old, new, log)
    assert new["num_inverters"] == 1 and new["inverter_type"] == ["GEC"], (new.get("num_inverters"), new.get("inverter_type"))
    # GE Cloud marks nothing inverted, so discovery writes an explicit False per slot where the old configuration left the keys unset
    for setting in INVERT_SETTINGS:
        assert new.get(setting) == [False] and old.get(setting) is None, (setting, old.get(setting), new.get(setting))
    # Only unset against all-False is equal: a True, or a mixed list, against unset is still a difference
    assert compare_configuration(old, dict(new, grid_power_invert=[True])) == ["grid_power_invert: old None new [True]"]
    assert compare_configuration(dict(old, load_power_invert=[False, True]), new) == ["load_power_invert: old [False, True] new [False]"]
    assert compare_configuration(old, dict(new, battery_power_invert=[None, True])) == ["battery_power_invert: old None new [None, True]"]
    print("PASS: accept single")
    return 0


def test_accept_two_inverters():
    """Two battery inverters with a meter each: the per-slot lists line up."""
    old, new, log = run_old_and_new(*_two_batteries(([1001], [1002])))
    _assert_accepted(old, new, log)
    assert new["num_inverters"] == 2
    for setting in SLOT_SETTINGS + COMPACT_SETTINGS:
        value = new.get(setting)
        if value is not None:
            assert isinstance(value, list) and len(value) == 2, (setting, value)
    print("PASS: accept two inverters")
    return 0


def test_accept_mixed_registers():
    """One battery with the power rates, pause and discharge target; one with only the percentage rates: the per-device rule and its named exceptions."""
    old, new, log = run_old_and_new(*_two_batteries(([1001], [1002]), second=GEC_MIXED_REGISTERS))
    known = {
        setting: ([_entity(domain, "battery001", suffix), _entity(domain, "battery002", suffix)], [_entity(domain, "battery001", suffix), None])
        for setting, domain, suffix in (
            ("pause_mode", "select", "pause_battery"),
            ("pause_start_time", "select", "pause_battery_start_time"),
            ("pause_end_time", "select", "pause_battery_end_time"),
            ("discharge_target_soc", "number", "dc_discharge_1_lower_soc_percent_limit"),
        )
    }
    _assert_accepted(old, new, log, known)
    assert isinstance(slot_value(new["pause_mode"], 0), str) and slot_value(new["pause_mode"], 1) is None, new["pause_mode"]
    assert all(isinstance(entry, str) for entry in old["pause_mode"]) and len(old["pause_mode"]) == 2, old["pause_mode"]
    # The percentage rates are per device in both runs, so they are compared, not known
    assert _normal(new["charge_rate"]) == [_entity("number", "battery001", "battery_charge_power")], new["charge_rate"]
    assert _normal(new["charge_rate_percent"]) == [None, _entity("number", "battery002", "inverter_charge_power_percentage")], new["charge_rate_percent"]
    assert _normal(new["discharge_rate_percent"]) == [None, _entity("number", "battery002", "inverter_discharge_power_percentage")], new["discharge_rate_percent"]
    print("PASS: accept mixed registers")
    return 0


def test_accept_pv_only_split_off():
    """A PV-only device with ge_cloud_automatic_split_pv off adds nothing."""
    old, new, log = run_old_and_new(*_one_battery(pv=["pv001"]))
    _assert_accepted(old, new, log)
    assert new["pv_power"] == [_entity("sensor", "battery001", "solar_power")], new["pv_power"]
    assert new["pv_today"] == [_entity("sensor", "battery001", "solar_total")], new["pv_today"]
    assert new["num_inverters"] == 1
    print("PASS: accept PV-only split off")
    return 0


def test_accept_pv_only_split_on():
    """ge_cloud_automatic_split_pv on: pv_power and pv_today gain the PV-only device, num_inverters stays 1."""
    old, new, log = run_old_and_new(*_one_battery(pv=["pv001"]), config={"ge_cloud_automatic_split_pv": True})
    _assert_accepted(old, new, log)
    assert new["pv_power"] == [_entity("sensor", "battery001", "solar_power"), _entity("sensor", "pv001", "solar_power")], new["pv_power"]
    assert new["pv_today"] == [_entity("sensor", "battery001", "solar_total"), _entity("sensor", "pv001", "solar_total")], new["pv_today"]
    assert new["num_inverters"] == 1
    print("PASS: accept PV-only split on")
    return 0


def _assert_shared_ct(new):
    """Grid and load from the first inverter, zeros after, and one entry in each summed energy list."""
    assert new["grid_power"] == [_entity("sensor", "battery001", "grid_power"), 0], new["grid_power"]
    assert new["load_power"] == [_entity("sensor", "battery001", "consumption_power"), 0], new["load_power"]
    assert new["import_today"] == [_entity("sensor", "battery001", "grid_import_total")], new["import_today"]
    assert new["export_today"] == [_entity("sensor", "battery001", "grid_export_total")], new["export_today"]
    assert new["load_today"] == [_entity("sensor", "battery001", "consumption_total")], new["load_today"]


def _assert_separate_ct(new):
    """Every inverter contributes grid, load and the summed energy lists."""
    assert new["grid_power"] == [_entity("sensor", "battery001", "grid_power"), _entity("sensor", "battery002", "grid_power")], new["grid_power"]
    assert new["load_power"] == [_entity("sensor", "battery001", "consumption_power"), _entity("sensor", "battery002", "consumption_power")], new["load_power"]
    assert new["import_today"] == [_entity("sensor", "battery001", "grid_import_total"), _entity("sensor", "battery002", "grid_import_total")], new["import_today"]


def test_accept_ct_shared_detected():
    """Two inverters reporting the same meter serial share one CT clamp."""
    old, new, log = run_old_and_new(*_two_batteries(([9999], [9999])))
    _assert_accepted(old, new, log)
    _assert_shared_ct(new)
    print("PASS: accept CT shared detected")
    return 0


def test_accept_ct_separate_detected():
    """Two inverters with different meter serials each contribute."""
    old, new, log = run_old_and_new(*_two_batteries(([1001], [1002])))
    _assert_accepted(old, new, log)
    _assert_separate_ct(new)
    print("PASS: accept CT separate detected")
    return 0


def test_accept_ct_shared_override():
    """ge_cloud_automatic_shared_ct forces a shared CT over different meter serials."""
    old, new, log = run_old_and_new(*_two_batteries(([1001], [1002])), config={"ge_cloud_automatic_shared_ct": True})
    _assert_accepted(old, new, log)
    _assert_shared_ct(new)
    print("PASS: accept CT shared override")
    return 0


def test_accept_ct_split_override():
    """ge_cloud_automatic_split_ct forces separate CTs over a shared meter serial, and wins when both overrides are set."""
    for config in ({"ge_cloud_automatic_split_ct": True}, {"ge_cloud_automatic_split_ct": True, "ge_cloud_automatic_shared_ct": True}):
        old, new, log = run_old_and_new(*_two_batteries(([9999], [9999])), config=config)
        _assert_accepted(old, new, log)
        _assert_separate_ct(new)
    print("PASS: accept CT split override")
    return 0


def test_accept_gateway():
    """A gateway in front of two batteries is one logical inverter, bound to the gateway's entities."""
    devices, _, info = _two_batteries(None, gateway="gw001")
    old, new, log = run_old_and_new(devices, {"gw001": dict(GEC_FULL_REGISTERS)}, info)
    _assert_accepted(old, new, log)
    assert new["num_inverters"] == 1 and new["inverter_type"] == ["GEC"], (new["num_inverters"], new["inverter_type"])
    bound = [entry for setting in CONFIGURATION_SETTINGS if setting not in ("num_inverters", "inverter_type") for entry in (new.get(setting) if isinstance(new.get(setting), list) else [new.get(setting)]) if isinstance(entry, str)]
    assert bound and all("_gw001_" in entry for entry in bound), bound
    assert new["charge_rate"] == [_entity("number", "gw001", "battery_charge_power")], new["charge_rate"]
    print("PASS: accept gateway")
    return 0


def test_accept_ems():
    """An EMS with two batteries: type GEE, the EMS's entities, power sensors on the first slot only, and GE Cloud Data declining from the records with ge_cloud_data untouched."""
    old, new, log = run_old_and_new(*_two_batteries(None, ems="ems001"))
    known = {
        setting: ([_entity(domain, "battery001", suffix), _entity(domain, "battery002", suffix)], None)
        for setting, domain, suffix in (
            ("scheduled_charge_enable", "switch", "enable_force_charge"),
            ("scheduled_discharge_enable", "switch", "enable_dc_discharge"),
            ("pause_mode", "select", "pause_battery"),
            ("inverter_mode", "switch", "enable_eco_mode"),
        )
    }
    assert sorted(known) == sorted(GE_CLOUD_DUMMIED_SETTINGS["GEE"]), sorted(known)
    _assert_accepted(old, new, log, known)
    assert new["inverter_type"] == ["GEE", "GEE"], new["inverter_type"]
    assert new["battery_power"] == [_entity("sensor", "ems001", "battery_power"), 0], new["battery_power"]
    assert new["charge_start_time"] == [_entity("select", "ems001", "charge_start_time_slot_1")] * 2, new["charge_start_time"]
    # Neither run writes ge_cloud_data or ge_cloud_serial: GE Cloud Data declines behind the EMS from GE Cloud's records itself
    for setting in ("ge_cloud_data", "ge_cloud_serial"):
        assert setting not in old and setting not in new, (setting, old.get(setting), new.get(setting))
    _, base = _automatic_run(*_two_batteries(None, ems="ems001"), _starting_args())
    cloud_data = GECloudData.__new__(GECloudData)
    cloud_data.base = base
    assert cloud_data.behind_ems() is True, cloud_data.discovery_inverter_records("gecloud")
    print("PASS: accept EMS")
    return 0


def test_accept_opt_outs():
    """ge_cloud_load_today_ignore and the user's own inverter_mode and export_limit survive in both runs."""
    apps_yaml = {"load_today": ["sensor.mine"], "inverter_mode": ["select.mine"], "export_limit": [3600]}
    old, new, log = run_old_and_new(*_one_battery(), config={"ge_cloud_load_today_ignore": True}, apps_yaml=apps_yaml)
    _assert_accepted(old, new, log)
    for setting, value in apps_yaml.items():
        assert old[setting] == value and new[setting] == value, (setting, old.get(setting), new.get(setting))
    print("PASS: accept opt-outs")
    return 0


def test_accept_single_kept_values_two_batteries():
    """
    A single apps.yaml value for a kept setting on two batteries is kept whole, for both inverters, exactly as the previous
    configuration kept it: export_limit 0 with and without a site limit, 3000 with one, and one inverter_mode switch.
    """
    site = (8000, ["battery001", "battery002"])
    for apps_yaml, site_limit in (({"export_limit": 0}, site), ({"export_limit": 0}, None), ({"export_limit": 3000}, site), ({"inverter_mode": "switch.mine"}, None)):
        old, new, log = run_old_and_new(*_two_batteries(([1001], [1002])), apps_yaml=apps_yaml, site=site_limit)
        _assert_accepted(old, new, log)
        for setting, value in apps_yaml.items():
            assert old[setting] == value and new[setting] == value, (apps_yaml, site_limit, old.get(setting), new.get(setting))
        assert not [line for line in log if line.startswith("Warn: GECloud")], (apps_yaml, site_limit, log)
        if site_limit is not None:
            assert "keeping your apps.yaml setting" in " ".join(log), (apps_yaml, log)
    print("PASS: accept single kept values on two batteries")
    return 0


def test_accept_manual_plus_discovered():
    """A manual inverter of another type keeps slot 0 unchanged; the GE Cloud inverter lands in slot 1, bound as in the single run."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["SolisCloud"], "charge_rate": ["number.solis_charge"], "soc_percent": ["sensor.solis_soc"]}
    single, _ = run_new(*_one_battery())
    new, log = run_new(*_one_battery(), apps_yaml=apps_yaml)
    assert new["num_inverters"] == 2, new["num_inverters"]
    assert new["inverter_type"] == ["SolisCloud", "GEC"], new["inverter_type"]
    for setting in SLOT_SETTINGS:
        assert slot_value(new.get(setting), 0) == slot_value(apps_yaml.get(setting), 0), (setting, new.get(setting))
        assert slot_value(new.get(setting), 1) == slot_value(single.get(setting), 0), (setting, new.get(setting), single.get(setting))
    for setting in COMPACT_SETTINGS + tuple(sorted(SITE_SETTINGS)):
        assert _normal(new.get(setting)) == _normal(single.get(setting)), (setting, new.get(setting), single.get(setting))
    assert not [line for line in log if "taking over" in line], log
    assert "Coordinator: inverter slot 1 configured from gecloud (gecloud:battery001)" in log, log
    _assert_new_run_clean(log)
    print("PASS: accept manual plus discovered")
    return 0


def _template_apps_yaml(*serials):
    """The inverter bindings of templates/givenergy_cloud.yaml with geserial (and geserial2, ...) resolved, one inverter per serial."""
    slots = [_template_slot(serial) for serial in serials]
    return {setting: (len(serials) if setting == "num_inverters" else [entry for slot in slots for entry in slot[setting]]) for setting in slots[0]}


def _template_slot(serial):
    """templates/givenergy_cloud.yaml's bindings for one inverter."""
    return {
        "num_inverters": 1,
        "inverter_type": ["GEC"],
        "load_today": ["sensor.ge_inverter_{}_consumption_today".format(serial)],
        "import_today": ["sensor.ge_inverter_{}_grid_import_today".format(serial)],
        "export_today": ["sensor.ge_inverter_{}_grid_export_today".format(serial)],
        "pv_today": ["sensor.ge_inverter_{}_solar_today".format(serial)],
        "charge_rate": ["number.ge_inverter_{}_battery_charge_power".format(serial)],
        "discharge_rate": ["number.ge_inverter_{}_battery_discharge_power".format(serial)],
        "battery_power": ["sensor.ge_inverter_{}_battery_power".format(serial)],
        "pv_power": ["sensor.ge_inverter_{}_solar_power".format(serial)],
        "load_power": ["sensor.ge_inverter_{}_consumption_power".format(serial)],
        "grid_power": ["sensor.ge_inverter_{}_grid_power".format(serial)],
        "soc_percent": ["sensor.ge_inverter_{}_battery_soc".format(serial)],
        "soc_max": ["sensor.ge_inverter_{}_battery_size".format(serial)],
        "reserve": ["number.ge_inverter_{}_battery_reserve_limit".format(serial)],
        "inverter_time": ["sensor.ge_inverter_{}_inverter_time".format(serial)],
        "charge_start_time": ["select.ge_inverter_{}_ac_charge_1_start_time".format(serial)],
        "charge_end_time": ["select.ge_inverter_{}_ac_charge_1_end_time".format(serial)],
        "charge_limit": ["number.ge_inverter_{}_ac_charge_upper_limit".format(serial)],
        "discharge_start_time": ["select.ge_inverter_{}_dc_discharge_1_start_time".format(serial)],
        "discharge_end_time": ["select.ge_inverter_{}_dc_discharge_1_end_time".format(serial)],
        "scheduled_charge_enable": ["switch.ge_inverter_{}_ac_charge_enable".format(serial)],
        "scheduled_discharge_enable": ["switch.ge_inverter_{}_enable_dc_discharge".format(serial)],
        "pause_mode": ["select.ge_inverter_{}_pause_battery".format(serial)],
        "pause_start_time": ["select.ge_inverter_{}_pause_battery_start_time".format(serial)],
        "pause_end_time": ["select.ge_inverter_{}_pause_battery_end_time".format(serial)],
        "inverter_limit": [3600],
        "inverter_battery_rate_min": [200],
        "battery_scaling": [1.0],
    }


def test_accept_template_takeover():
    """The givenergy_cloud.yaml bindings naming the same serial: discovery takes the slot over and the result is the single run's."""
    takeover = "Warn: Coordinator: Inverter slot 0: gecloud inverter battery001 is also configured manually in apps.yaml - discovery is taking over this slot"
    single, _ = run_new(*_one_battery())
    new, log = run_new(*_one_battery(), apps_yaml=_template_apps_yaml("battery001"))
    differences = compare_configuration(single, new)
    assert differences == [], "\n".join(differences)
    assert takeover in log, log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery set")], log

    # A template that sets inverter_mode keeps the user's value; everything else is still the single run's
    apps_yaml = dict(_template_apps_yaml("battery001"), inverter_mode=["switch.my_eco_mode"])
    new, log = run_new(*_one_battery(), apps_yaml=apps_yaml)
    assert new["inverter_mode"] == ["switch.my_eco_mode"], new["inverter_mode"]
    assert single["inverter_mode"] == [_entity("switch", "battery001", "enable_eco_mode")], single["inverter_mode"]
    differences = compare_configuration(single, new, known=("inverter_mode",))
    assert differences == [], "\n".join(differences)
    assert takeover in log, log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery set")], log
    assert any(line.startswith("Info: GECloud: discovery configuration matches") for line in log), log
    print("PASS: accept template takeover")
    return 0


def test_accept_gecloud_keeps_hand_set_settings_it_does_not_bind():
    """Settings GE Cloud never configures keep the user's apps.yaml values, as the previous automatic configuration left them."""
    apps_yaml = {"battery_size_power": [3.6], "battery_voltage": ["sensor.my_voltage"], "soc_kw": ["sensor.my_soc_kwh"]}
    old, new, log = run_old_and_new(*_one_battery(), apps_yaml=apps_yaml)
    _assert_accepted(old, new, log)
    assert new["battery_size_power"] == [3.6], new.get("battery_size_power")
    assert new["soc_kw"] == ["sensor.my_soc_kwh"], new.get("soc_kw")
    print("PASS: accept GE Cloud keeps hand-set settings it does not bind")
    return 0


def test_accept_gecloud_template_controls_the_device_lacks_are_cleared():
    """A GivTCP template's pause and charge-limit switch on a GE Cloud device without those registers are cleared, as the previous configuration cleared them."""
    devices, _, info = _one_battery()
    lacking = ("Pause_Battery", "Pause_Battery_Start_Time", "Enable_AC_Charge_Upper_Percent_Limit")
    settings = {"battery001": {key: value for key, value in GEC_FULL_REGISTERS.items() if value["name"] not in lacking}}
    apps_yaml = dict(_template_apps_yaml("battery001"), charge_limit_enable=["switch.ge_inverter_battery001_enable_charge_target"])
    old, new, log = run_old_and_new(devices, settings, info, apps_yaml=apps_yaml)
    assert _normal(new.get("pause_mode")) is None, new.get("pause_mode")
    assert _normal(new.get("charge_limit_enable")) is None, new.get("charge_limit_enable")
    differences = compare_configuration(old, new)
    assert differences == [], "\n".join(differences)
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery set")], log
    print("PASS: accept GE Cloud clears template controls the device lacks")
    return 0


def test_gecloud_reset_settings_are_what_the_old_configuration_wrote():
    """GE_CLOUD_RESET_SETTINGS is every per-inverter setting the previous automatic configuration wrote, less its kept and summed ones, and never one it left alone."""
    from gecloud import GE_CLOUD_KEEP_USER_SETTINGS, GE_CLOUD_RESET_SETTINGS

    ge = _AutoGECloud(_Base(args={}, apps_yaml={}))
    devices, settings, info = _one_battery()
    _install(ge, devices, settings, info, (5000, ["battery001"]))
    wrote = set(ge._legacy_bindings(ge.devices_dict))
    assert set(GE_CLOUD_RESET_SETTINGS) == (wrote & BINDING_SETTINGS) - set(GE_CLOUD_KEEP_USER_SETTINGS) - set(SUMMED_SETTINGS) - {"inverter_type"}, sorted(set(GE_CLOUD_RESET_SETTINGS) ^ ((wrote & BINDING_SETTINGS) - set(GE_CLOUD_KEEP_USER_SETTINGS) - set(SUMMED_SETTINGS) - {"inverter_type"}))
    assert list(GE_CLOUD_RESET_SETTINGS) == sorted(GE_CLOUD_RESET_SETTINGS), GE_CLOUD_RESET_SETTINGS
    for setting in ("battery_size_power", "battery_voltage", "soc_kw", "idle_start_time"):
        assert setting not in GE_CLOUD_RESET_SETTINGS, setting
    print("PASS: GE Cloud resets what its old configuration wrote")
    return 0


def _assert_gateway_template_collapse(gateway):
    """The two-serial givenergy_cloud.yaml bindings with a gateway in front of both batteries: one GEC slot, the gateway's, and it stays that way."""
    devices, _, info = _two_batteries(None, gateway=gateway)
    settings = {gateway: dict(GEC_FULL_REGISTERS)}
    single, _ = run_new(devices, settings, info)
    # run_new's harness runs two more configure() passes and fails if either writes anything
    new, log = run_new(devices, settings, info, apps_yaml=_template_apps_yaml("battery001", "battery002"))
    assert new["num_inverters"] == 1 and new["inverter_type"] == ["GEC"], (gateway, new["num_inverters"], new["inverter_type"])
    assert new["load_today"] == [_entity("sensor", gateway, "consumption_total")], (gateway, new["load_today"])
    differences = compare_configuration(single, new)
    assert differences == [], "\n".join(differences)
    assert "Warn: Coordinator: Inverter slot 0: gecloud inverter battery001 is also configured manually in apps.yaml - discovery is taking over this slot" in log, log
    assert "Warn: Coordinator: Inverter slot 1: also names battery002, already configured in slot 0 - clearing this slot" in log, log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery")], log


def test_accept_template_gateway():
    """Two template slots naming battery001 and battery002, behind gateway gw00000001: slot 0 is taken over, slot 1 cleared, on every pass."""
    _assert_gateway_template_collapse("gw00000001")
    print("PASS: accept template gateway")
    return 0


def test_accept_template_short_gateway():
    """The same with a gateway serial shorter than MIN_SERIAL_LENGTH, so slot 0 can only ever match through the template's battery serial."""
    _assert_gateway_template_collapse("gw001")
    print("PASS: accept template short gateway")
    return 0


def test_accept_template_unexpanded():
    """
    The givenergy_cloud.yaml bindings as apps.yaml really holds them: every entity keeps the literal {geserial}, with the serial in
    geserial, and Predbat expands it only when the value is read. The serial is still found, so discovery takes the slot over and
    the result is the single run's - never a second GEC slot beside the template's.
    """
    takeover = "Warn: Coordinator: Inverter slot 0: gecloud inverter battery001 is also configured manually in apps.yaml - discovery is taking over this slot"
    single, _ = run_new(*_one_battery())
    apps_yaml = dict(_template_apps_yaml("{geserial}"), geserial="battery001")
    assert apps_yaml["charge_rate"] == ["number.ge_inverter_{geserial}_battery_charge_power"], apps_yaml["charge_rate"]
    new, log = run_new(*_one_battery(), apps_yaml=apps_yaml, base_class=_TemplatingBase)
    assert new["num_inverters"] == 1 and new["inverter_type"] == ["GEC"], (new["num_inverters"], new["inverter_type"])
    differences = compare_configuration(single, new)
    assert differences == [], "\n".join(differences)
    assert takeover in log, log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery set")], log

    # Two template slots, geserial and geserial2, behind one gateway: slot 0 taken over, slot 1 cleared, as with the serials written out
    devices, _, info = _two_batteries(None, gateway="gw00000001")
    settings = {"gw00000001": dict(GEC_FULL_REGISTERS)}
    single, _ = run_new(devices, settings, info)
    apps_yaml = dict(_template_apps_yaml("{geserial}", "{geserial2}"), geserial="battery001", geserial2="battery002")
    new, log = run_new(devices, settings, info, apps_yaml=apps_yaml, base_class=_TemplatingBase)
    assert new["num_inverters"] == 1 and new["inverter_type"] == ["GEC"], (new["num_inverters"], new["inverter_type"])
    differences = compare_configuration(single, new)
    assert differences == [], "\n".join(differences)
    assert takeover in log, log
    assert "Warn: Coordinator: Inverter slot 1: also names battery002, already configured in slot 0 - clearing this slot" in log, log

    # A templated ge_cloud_serial names the inverter for slot 0 too, though no entity there carries the serial
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GEC"], "charge_rate": ["number.my_charge_rate"], "geserial": "battery001", "ge_cloud_serial": "{geserial}"}
    new, log = run_new(*_one_battery(), apps_yaml=apps_yaml, base_class=_TemplatingBase)
    assert new["num_inverters"] == 1 and new["charge_rate"] == [_entity("number", "battery001", "battery_charge_power")], (new["num_inverters"], new["charge_rate"])
    assert takeover in log, log
    print("PASS: accept template unexpanded")
    return 0


def test_accept_user_invert_replaced_warns():
    """A user's grid_power_invert True in apps.yaml is replaced on GE Cloud's slot, which never needs inverting, and the coordinator warns about it once."""
    single, _ = run_new(*_one_battery())
    new, log = run_new(*_one_battery(), apps_yaml={"grid_power_invert": True, "battery_power_invert": [False]})
    warning = "Warn: Coordinator: Inverter slot 0: grid_power_invert is True in apps.yaml but gecloud inverter gecloud:battery001 needs False - discovery sets it; remove it from apps.yaml"
    assert log.count(warning) == 1, log  # run_new runs three passes: the warning is still logged once
    assert not [line for line in log if "battery_power_invert is" in line], log  # the user's False is what discovery writes
    assert new["grid_power_invert"] == [False] and new["battery_power_invert"] == [False], (new["grid_power_invert"], new["battery_power_invert"])
    differences = compare_configuration(single, new)
    assert differences == [], "\n".join(differences)
    print("PASS: accept user invert replaced warns")
    return 0


def test_accept_givtcp_rest_manual():
    """A manual GivTCP inverter with givtcp_rest: the old run deletes the key and takes over, the new run keeps slot 0 and never writes givtcp_rest (a known difference)."""
    rest = "http://192.168.1.10:6345"
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": [rest]}
    old, new, log = run_old_and_new(*_one_battery(), apps_yaml=apps_yaml)
    assert "givtcp_rest" not in old and old["inverter_type"] == ["GEC"] and old["num_inverters"] == 1, old
    assert new.get("givtcp_rest") == [rest], new.get("givtcp_rest")
    assert new["inverter_type"] == ["GE", "GEC"] and new["num_inverters"] == 2, new
    single, _ = run_new(*_one_battery())
    for setting in SLOT_SETTINGS:
        assert slot_value(new.get(setting), 1) == slot_value(single.get(setting), 0), (setting, new.get(setting), single.get(setting))
    assert any(line.startswith("Info: GECloud: discovery differs on givtcp_rest (") for line in log), log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery") or line.startswith("Warn: Coordinator")], log
    print("PASS: accept givtcp_rest manual")
    return 0


def test_accept_battery_removed():
    """
    Two GE Cloud batteries configured, then GE Cloud reports only battery002: discovery closes the gap, and the result is
    exactly the previous automatic configuration of a battery002-only install, which always rebuilt from slot 0.
    """
    devices, settings, info = _two_batteries(([1001], [1002]))
    start = _starting_args()
    ge, base = _automatic_run(devices, settings, info, copy.deepcopy(start))
    assert base.components.coordinator.slot_map == {"gecloud:battery001": 0, "gecloud:battery002": 1}
    # The run loop's view of the account after battery001 has gone: devices change, settings stay
    remaining = _gec_devices(battery=["battery002"], meters={"battery002": [1002]})
    mark = len(base.log_messages)
    ge.devices_dict = copy.deepcopy(remaining)
    run_async(ge.async_automatic_config(ge.devices_dict))
    ge.refresh_discovery()
    assert base.components.coordinator.slot_map == {"gecloud:battery002": 0}, base.components.coordinator.slot_map
    old = _legacy_run(remaining, settings, info, copy.deepcopy(start))
    differences = compare_configuration(old, base.args)
    assert differences == [], "\n".join(differences)
    log = base.log_messages[mark:]  # this run's lines only, not the two-battery run's
    assert "Warn: Coordinator: Inverter slot 1 moved to slot 0: gecloud inverter gecloud:battery002 closes the gap left by a device that is no longer reported" in log, log
    assert not [line for line in log if line.startswith("Warn: GECloud: discovery") or "is empty below" in line], log
    assert any(line.startswith("Info: GECloud: discovery configuration matches") for line in log), log
    settled = copy.deepcopy(base.args)
    calls = len(base.set_calls)
    base.components.coordinator.configure()
    base.components.coordinator.configure()
    assert base.set_calls[calls:] == [] and base.args == settled, base.set_calls[calls:]
    print("PASS: accept battery removed")
    return 0


def test_accept_run_loop_incremental():
    """The real run() through a coordinator: a battery added to the account later takes slot 1, and slot 0 is never written again."""
    base = _Base(args={})
    ge, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["battery001"]))
    _attach(ge, base)
    # The real automatic configuration, not the helper's recording stand-in
    del ge.async_automatic_config

    async def get_settings(device, first, previous):
        """Every control register, as the API would report them."""
        return dict(GEC_FULL_REGISTERS)

    ge.async_get_inverter_settings = get_settings
    _Components(base, {"gecloud": ge})
    coordinator = base.components.coordinator

    assert run_async(ge.run(seconds=0, first=True)) is True
    assert coordinator.slot_map == {"gecloud:battery001": 0}, coordinator.slot_map
    assert base.args["charge_rate"] == [_entity("number", "battery001", "battery_charge_power")], base.args.get("charge_rate")
    assert calls["automatic"] == [], calls["automatic"]
    slot0 = {setting: slot_value(base.args.get(setting), 0) for setting in SLOT_SETTINGS + COMPACT_SETTINGS}
    mark = len(base.set_calls)

    api["devices"] = _gec_devices(battery=["battery001", "battery002"])
    assert run_async(ge.run(seconds=DEVICE_REFRESH_SECONDS, first=False)) is True
    assert coordinator.slot_map == {"gecloud:battery001": 0, "gecloud:battery002": 1}, coordinator.slot_map
    written = base.set_calls[mark:]
    assert [call for call in written if call[0] == "inverter_type"], written
    assert not [call for call in written if call[2] == 0], written
    assert {setting: slot_value(base.args.get(setting), 0) for setting in slot0} == slot0
    assert base.args["num_inverters"] == 2 and base.args["inverter_type"] == ["GEC", "GEC"], base.args
    assert base.args["charge_rate"] == [_entity("number", "battery001", "battery_charge_power"), _entity("number", "battery002", "battery_charge_power")], base.args["charge_rate"]
    assert not [line for line in base.log_messages if line.startswith("Warn: GECloud: discovery set")], base.log_messages
    assert any(line.startswith("Info: GECloud: discovery configuration matches") for line in base.log_messages), base.log_messages
    print("PASS: accept run loop incremental")
    return 0


def _shared_setup(gecloud_composition=None):
    """(base, coordinator) with gecloud (cloud) and givtcp (local) opted in and both reporting serial ab123456."""
    base, _, coordinator = _setup(components={"gecloud": _GECloud(), "givtcp": _GECloud()})
    gecloud = _record("AB123456")
    gecloud["connection"] = "cloud"
    if gecloud_composition:
        gecloud["composition"] = gecloud_composition
    givtcp = {"device_id": "givtcp:ab123456", "inverter_type": "GE", "connection": "local", "composition": "direct", "hardware_ids": {"serial": "ab123456"}, "entities": {"charge_rate": _rw("number.predbat_givtcp_0_charge_rate")}}
    coordinator.allow_automatic("gecloud")
    coordinator.allow_automatic("givtcp")
    coordinator.report("gecloud", {"automatic": True, "inverters": [gecloud]})
    coordinator.report("givtcp", {"automatic": True, "inverters": [givtcp]})
    return base, coordinator, gecloud, givtcp


def test_standby_info_logged_once():
    """GE Cloud and GivTCP report one inverter: one slot from givtcp, and the standby Info line once however often they refile."""
    base, coordinator, gecloud, givtcp = _shared_setup()
    coordinator.report("gecloud", {"automatic": True, "inverters": [dict(gecloud, info={"model": "x"})]})
    coordinator.configure()
    # The serial as the standby record gives it (GE Cloud's upper case), not casefolded
    line = "Coordinator: inverter slot 0: AB123456 is reported by givtcp (local) and gecloud (cloud) - configured from givtcp"
    assert base.log_messages.count(line) == 1, [m for m in base.log_messages if "reported by" in m]
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], base.args.get("charge_rate")
    assert not [m for m in base.log_messages if m.startswith("Warn:") and "ab123456" in m.casefold()], base.log_messages
    print("PASS: standby Info line logged once")
    return 0


def test_standby_records_exposed():
    """standby_records() gives a source's standby entries from the last pass."""
    _, coordinator, _, _ = _shared_setup()
    standby = coordinator.standby_records("gecloud")
    assert [(entry["device_id"], entry["active_source"]) for entry in standby] == [("gecloud:AB123456", "givtcp")], standby
    assert coordinator.standby_records("givtcp") == []
    print("PASS: standby records exposed")
    return 0


def test_standby_ems_line():
    """GE Cloud reports an EMS, GivTCP the inverter directly: GE Cloud configures it and the EMS line names givtcp."""
    base, coordinator, _, _ = _shared_setup(gecloud_composition="ems")
    line = "Coordinator: inverter slot 0: ab123456 is reported by givtcp as direct but by gecloud as ems - configured from gecloud, as givtcp does not report the EMS itself"
    assert base.log_messages.count(line) == 1, [m for m in base.log_messages if "reported by" in m]
    assert base.args["charge_rate"] == ["number.predbat_gecloud_AB123456_battery_charge_rate"], base.args.get("charge_rate")
    print("PASS: standby EMS line")
    return 0


def _givtcp_site(blobs, urls=None, apps_yaml=None, gecloud_records=None, automatic=True, extra_args=None, gecloud_serials=None):
    """
    A real GivTCPComponent on a MockBase with a real Coordinator (CoordinatorHarness), run once: (base, component, log lines).

    blobs is one readData blob per endpoint (None for one that does not answer); urls default to http://givtcp<n>:6345.
    apps_yaml is the snapshot (and the starting args); gecloud_records, when given, are filed as an opted-in gecloud report
    first, as GE Cloud starting before GivTCP would. gecloud_serials instead starts a real GECloudDirect for those battery
    serials, registered with the coordinator, so its own report and its check_automatic_config() run too.
    """
    from unittest.mock import AsyncMock

    from tests.test_givtcp_component import _make_component

    urls = urls or ["http://givtcp{}:6345".format(n) for n in range(len(blobs))]
    base, component = _make_component(rest_urls=urls, automatic=automatic, coordinator=True)
    harness = base.components
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.args.update(extra_args or {})
    base.apps_yaml_override_warned = set()
    if gecloud_records is not None:
        harness.coordinator.allow_automatic("gecloud", keep_user_settings=("inverter_mode", "export_limit"))
        harness.coordinator.report("gecloud", {"automatic": True, "inverters": gecloud_records})
    if gecloud_serials is not None:
        from gecloud import GECloudDirect

        ge = GECloudDirect(base, ge_cloud_direct=True, api_key="test_api_key", automatic=True)
        ge.component_name = "gecloud"
        harness.register("gecloud", ge)
        devices = {"ems": None, "gateway": None, "battery": list(gecloud_serials), "pv": [], "battery_meters": {serial: [1001 + n] for n, serial in enumerate(gecloud_serials)}}
        ge.devices_dict = devices
        ge.settings = {serial: dict(GEC_FULL_REGISTERS) for serial in gecloud_serials}
        ge.info = {serial: GEC_INFO for serial in gecloud_serials}
        run_async(ge.async_automatic_config(devices))
    for n, blob in enumerate(blobs):
        component.rest[n].read_data = AsyncMock(return_value=blob)
    run_async(component.run(seconds=0, first=True))
    return base, component, harness.log_lines


def _ge_record(serial, composition=None, serials=None):
    """A GE Cloud record for serial, cloud connection, optionally an EMS or Gateway one."""
    record = _record(serial)
    record["connection"] = "cloud"
    if composition:
        record["composition"] = composition
    if serials:
        record["serials"] = list(serials)
    return record


def _blob(serial, invertor_type=None, aios=None):
    """A fresh v3 GivTCP readData blob for serial (a Gateway with aios when given)."""
    from tests.test_givtcp_component import _aged_blob

    return _aged_blob(1, serial=serial, invertor_type=invertor_type, aios=aios)


def _checker_warnings(lines, component="GivTCP"):
    """The Warn lines a checker logged."""
    return [line for line in lines if line.startswith("Warn: {}: discovery".format(component))]


def test_accept_givtcp_template_rest_only():
    """[1] The GivTCP template on a REST-only install: slot 0 is taken over by URL, num_inverters stays 1, givtcp_rest is kept."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://givtcp0:6345"], "charge_rate": ["number.givtcp_{geserial}_battery_charge_rate"]}
    base, _, lines = _givtcp_site([_blob("AB123456")], apps_yaml=apps_yaml)
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    assert base.args["givtcp_rest"] == ["http://givtcp0:6345"], base.args["givtcp_rest"]
    assert lines.count("Warn: Coordinator: Inverter slot 0: givtcp inverter at http://givtcp0:6345 is also configured manually in apps.yaml - discovery is taking over this slot") == 1, [l for l in lines if "Inverter slot" in l]
    assert not _checker_warnings(lines), _checker_warnings(lines)
    print("PASS: accept GivTCP template REST-only")
    return 0


def _energy_blob(serial):
    """A _blob() for serial that also reports the day's energy totals, so GivTCP publishes its *_today counters."""
    blob = _blob(serial)
    blob["Energy"] = {"Today": {"Load_Energy_Today_kWh": 5.0, "Import_Energy_Today_kWh": 3.0, "Export_Energy_Today_kWh": 1.0, "PV_Energy_Today_kWh": 4.0}}
    return blob


def test_accept_givtcp_whole_house_totals():
    """
    [2b] Two endpoints, apps.yaml naming one whole-site sensor for load, import and PV (#6562): each named total is the user's
    whole list, as before discovery, so no slot adds its inverter's own counter; export_today, left out, is a grid-CT total
    and is bound from the first inverter only. With no total named, load, import and export come from the first inverter
    and pv_today from both.
    The shipped layout names no total. Beside a hand-configured inverter, or in an older template's num_inverters 1 layout, a named total is kept as written, no warning.
    """
    apps_yaml = {"num_inverters": 2, "load_today": ["sensor.house_load_today"], "import_today": ["sensor.house_import_today"], "pv_today": ["sensor.site_pv_today"]}
    base, _, lines = _givtcp_site([_energy_blob("AB123456"), _energy_blob("CD654321")], apps_yaml=apps_yaml)
    assert base.args["load_today"] == ["sensor.house_load_today"], base.args.get("load_today")
    assert base.args["import_today"] == ["sensor.house_import_today"], base.args.get("import_today")
    assert base.args["pv_today"] == ["sensor.site_pv_today"], base.args.get("pv_today")
    assert base.args["export_today"] == ["sensor.predbat_givtcp_0_export_today"], base.args.get("export_today")
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], base.args.get("charge_rate")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    # No total named: the grid-CT totals come from the first inverter only, PV from each inverter
    base, component, lines = _givtcp_site([_energy_blob("AB123456"), _energy_blob("CD654321")], apps_yaml={"num_inverters": 2})
    for key in ("load_today", "import_today", "export_today"):
        assert base.args[key] == ["sensor.predbat_givtcp_0_{}".format(key)], (key, base.args.get(key))
    assert base.args["pv_today"] == ["sensor.predbat_givtcp_0_pv_today", "sensor.predbat_givtcp_1_pv_today"], base.args.get("pv_today")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    # The checker still compares a grid-CT total, against the first inverter's counter: the wrong one is a warning
    base.args["load_today"] = ["sensor.predbat_givtcp_1_load_today"]
    warnings = component.check_automatic_config([])
    assert any("load_today" in line for line in warnings), warnings
    # The first inverter reports no energy totals: the next one that does supplies them, rather than none
    base, _, lines = _givtcp_site([_blob("AB123456"), _energy_blob("CD654321")], apps_yaml={"num_inverters": 2})
    for key in ("load_today", "import_today", "export_today"):
        assert base.args[key] == ["sensor.predbat_givtcp_1_{}".format(key)], (key, base.args.get(key))
    assert base.args["pv_today"] == ["sensor.predbat_givtcp_1_pv_today"], base.args.get("pv_today")
    # A hand-configured inverter at slot 0 and GivTCP's at slot 1: the user's total is kept and the checker says so at Info, not Warn
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.my_inverter_charge_rate"], "load_today": ["sensor.house_load_today"]}
    base, _, lines = _givtcp_site([_energy_blob("AB123456")], apps_yaml=apps_yaml)
    assert base.args["charge_rate"] == ["number.my_inverter_charge_rate", "number.predbat_givtcp_0_charge_rate"], base.args.get("charge_rate")
    assert base.args["load_today"] == ["sensor.house_load_today"], base.args.get("load_today")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    # The shipped apps.yaml and template as they come name no total and no num_inverters: with two endpoints, load, import
    # and export come from the first inverter and pv_today from both
    base, _, lines = _givtcp_site([_energy_blob("AB123456"), _energy_blob("CD654321")], apps_yaml={})
    for key in ("load_today", "import_today", "export_today"):
        assert base.args[key] == ["sensor.predbat_givtcp_0_{}".format(key)], (key, base.args.get(key))
    assert base.args["pv_today"] == ["sensor.predbat_givtcp_0_pv_today", "sensor.predbat_givtcp_1_pv_today"], base.args.get("pv_today")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    # An apps.yaml written from an older template, one entry per total and two endpoints: each list is used as written,
    # so the second inverter's PV is counted only once the user adds it
    apps_yaml = {"num_inverters": 1, "load_today": ["sensor.givtcp_a_load_today"], "pv_today": ["sensor.givtcp_a_pv_today"]}
    base, _, lines = _givtcp_site([_energy_blob("AB123456"), _energy_blob("CD654321")], apps_yaml=apps_yaml)
    assert base.args["load_today"] == ["sensor.givtcp_a_load_today"], base.args.get("load_today")
    assert base.args["pv_today"] == ["sensor.givtcp_a_pv_today"], base.args.get("pv_today")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    # Two inverters' own sensors listed under num_inverters 1, as that comment asks for pv_today: each is counted once, none twice
    apps_yaml = {"num_inverters": 1, "load_today": ["sensor.givtcp_a_load_today", "sensor.givtcp_b_load_today"]}
    base, _, lines = _givtcp_site([_energy_blob("AB123456"), _energy_blob("CD654321")], apps_yaml=apps_yaml)
    assert base.args["load_today"] == ["sensor.givtcp_a_load_today", "sensor.givtcp_b_load_today"], base.args.get("load_today")
    assert not _checker_warnings(lines), _checker_warnings(lines)
    from givtcp import givtcp_user_total_keys

    snapshot = {"load_today": "sensor.house", "import_today": [None], "export_today": [], "pv_today": [None, "sensor.pv_b"], "export_limit": [3600]}
    assert givtcp_user_total_keys(snapshot) == ("load_today", "pv_today"), givtcp_user_total_keys(snapshot)
    assert givtcp_user_total_keys(None) == (), givtcp_user_total_keys(None)
    print("PASS: accept GivTCP whole-house totals")
    return 0


def test_accept_givtcp_two_endpoints():
    """[2] Two endpoints both answering: slots 0 and 1 in endpoint order."""
    base, _, lines = _givtcp_site([_blob("AB123456"), _blob("CD654321")])
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate", "number.predbat_givtcp_1_charge_rate"], base.args.get("charge_rate")
    assert base.args["num_inverters"] == 2 and not _checker_warnings(lines), (base.args["num_inverters"], _checker_warnings(lines))
    print("PASS: accept two GivTCP endpoints")
    return 0


def test_accept_givtcp_and_gecloud_direct():
    """[3] GivTCP and GE Cloud report one inverter: one slot, bound to GivTCP's entities; the standby line once."""
    base, _, lines = _givtcp_site([_blob("AB123456")], gecloud_records=[_ge_record("AB123456")])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    standby = [l for l in lines if "is reported by givtcp (local) and gecloud (cloud) - configured from givtcp" in l]
    assert len(standby) == 1, standby
    assert not _checker_warnings(lines), _checker_warnings(lines)
    print("PASS: accept GivTCP and GE Cloud direct")
    return 0


def test_accept_givtcp_automatic_off():
    """[4] givtcp_automatic off: nothing configured from GivTCP, entities still published."""
    base, _, _ = _givtcp_site([_blob("AB123456")], automatic=False)
    assert "charge_rate" not in base.args and "num_inverters" not in base.args, sorted(base.args)
    assert "number.predbat_givtcp_0_charge_rate" in base.entities
    print("PASS: accept givtcp_automatic off")
    return 0


def test_accept_givtcp_power_ignore():
    """[5] givtcp_rest_power_ignore: the power and voltage keys keep their apps.yaml values."""
    apps_yaml = {"battery_power": ["sensor.my_battery_power"], "pv_power": ["sensor.my_pv_power"], "grid_power": ["sensor.my_grid_power"], "load_power": ["sensor.my_load_power"], "battery_voltage": ["sensor.my_voltage"]}
    base, _, _ = _givtcp_site([_blob("AB123456")], apps_yaml=apps_yaml, extra_args={"givtcp_rest_power_ignore": True})
    for key, value in apps_yaml.items():
        assert base.args.get(key) == value, (key, base.args.get(key))
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"]
    print("PASS: accept GivTCP power ignore")
    return 0


def test_accept_givtcp_user_load_today():
    """[6] A load_today sensor the user named in apps.yaml is kept."""
    base, _, _ = _givtcp_site([_blob("AB123456")], apps_yaml={"load_today": ["sensor.my_load_today"]})
    assert base.args["load_today"] == ["sensor.my_load_today"], base.args.get("load_today")
    print("PASS: accept user load_today kept")
    return 0


def test_accept_gecloud_ems_keeps_givtcp_standby():
    """[10] GE Cloud reports an EMS for the inverter GivTCP reads directly: GE Cloud configures it, GivTCP waits, one line says why."""
    base, _, lines = _givtcp_site([_blob("AB123456")], gecloud_records=[_ge_record("AB123456", composition="ems")])
    assert base.args["charge_rate"] == ["number.predbat_gecloud_AB123456_battery_charge_rate"], base.args.get("charge_rate")
    ems = [l for l in lines if "configured from gecloud, as givtcp does not report the EMS itself" in l]
    assert len(ems) == 1, ems
    print("PASS: accept GE Cloud EMS keeps GivTCP on standby")
    return 0


def test_accept_gateway_two_aios_local_wins():
    """[12] A GivTCP Gateway endpoint fronting two AIOs and GE Cloud's Gateway record: one slot, from GivTCP."""
    aios = ["AA111111", "BB222222"]
    base, _, _ = _givtcp_site([_blob("GW000001", "Gateway", aios)], gecloud_records=[_ge_record("GW000001", composition="gateway", serials=aios)])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    print("PASS: accept Gateway, local wins")
    return 0


def test_accept_gateway_beats_aio_endpoint():
    """[13] A GivTCP Gateway endpoint fronting two AIOs plus an endpoint for one of them: one slot, from the Gateway."""
    base, _, _ = _givtcp_site([_blob("GW000001", "Gateway", ["AA111111", "BB222222"]), _blob("AA111111")])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    print("PASS: accept Gateway beats its AIO endpoint")
    return 0


def test_accept_gateway_one_aio_uses_aio():
    """[14] A Gateway fronting one AIO plus the AIO's endpoint: the AIO drives, the Gateway takes no slot - with GE Cloud too."""
    blobs = [_blob("GW000001", "Gateway", ["AA111111"]), _blob("AA111111")]
    base, _, _ = _givtcp_site(blobs)
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_1_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    base, _, _ = _givtcp_site(blobs, gecloud_records=[_ge_record("AA111111")])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_1_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    print("PASS: accept one-AIO Gateway uses the AIO")
    return 0


def test_accept_gateway_one_aio_no_endpoint():
    """[15] A Gateway fronting one AIO and no AIO endpoint: no GivTCP slot, one GivTCP warning."""
    base, _, lines = _givtcp_site([_blob("GW000001", "Gateway", ["AA111111"])])
    assert "charge_rate" not in base.args, base.args.get("charge_rate")
    line = "Warn: GivTCP: the Gateway at http://givtcp0:6345 has one AIO (AA111111) behind it and cannot control it - add the AIO's own GivTCP endpoint to givtcp_rest"
    assert lines.count(line) == 1, [l for l in lines if "Gateway" in l]
    print("PASS: accept one-AIO Gateway with no AIO endpoint")
    return 0


def test_accept_givtcp_template_after_gecloud():
    """[1 with 3] The GivTCP template on a REST-only install with GE Cloud configured first: GivTCP takes the template slot, GE Cloud's slot goes, nothing is left empty."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://givtcp0:6345"], "charge_rate": ["number.givtcp_{geserial}_battery_charge_rate"]}
    base, _, lines = _givtcp_site([_blob("AB123456")], apps_yaml=apps_yaml, gecloud_records=[_ge_record("AB123456")])
    assert base.args["num_inverters"] == 1 and base.args["inverter_type"] == ["GE"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], base.args.get("charge_rate")
    assert not [l for l in lines if "stop on it" in l], [l for l in lines if "Inverter slot" in l]
    print("PASS: accept GivTCP template after GE Cloud")
    return 0


def test_accept_gateway_before_aios_have_charged():
    """A GivTCP Gateway fronting two AIOs before either has charged today (no AIO sections): still one inverter, driven through the Gateway."""
    from tests.test_givtcp_component import _aged_blob

    base, _, lines = _givtcp_site([_aged_blob(1, serial="GW000001", invertor_type="Gateway", aios=["AA111111", "BB222222"], listed=0)])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    assert not [l for l in lines if "cannot control it" in l], lines
    print("PASS: accept Gateway before its AIOs have charged")
    return 0


def test_accept_givtcp_with_real_gecloud_checkers_quiet():
    """[3] A real GE Cloud component and GivTCP for one inverter: one slot from GivTCP, and neither checker logs a warning."""
    base, _, lines = _givtcp_site([_blob("AB123456")], gecloud_serials=["AB123456"])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    assert not _checker_warnings(lines, "GivTCP") and not _checker_warnings(lines, "GECloud"), _checker_warnings(lines, "GivTCP") + _checker_warnings(lines, "GECloud")
    assert any(l.startswith("Info: GECloud: inverter 0 (AB123456) is configured from givtcp") for l in lines), [l for l in lines if "GECloud" in l]
    print("PASS: accept GivTCP with a real GE Cloud, both checkers quiet")
    return 0


def test_accept_real_gateway_capture():
    """GivTCP's own recorded Gateway output: one Predbat inverter, driven through the Gateway - alone, and beside GE Cloud's Gateway record."""
    from tests.test_givtcp_component import _gateway_capture

    base, _, _ = _givtcp_site([_gateway_capture()])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    base, _, lines = _givtcp_site([_gateway_capture()], gecloud_records=[_ge_record("GW2412G000", composition="gateway", serials=["CH2414G000", "CH2542G000"])])
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], (base.args.get("num_inverters"), base.args.get("charge_rate"))
    assert [l for l in lines if "configured from givtcp" in l], [l for l in lines if "reported by" in l]
    print("PASS: accept real Gateway capture")
    return 0


def test_accept_givtcp_keeps_user_values_the_inverter_cannot_bind():
    """A GivTCP v2 inverter publishes no pause, battery voltage or discharge target: the user's own apps.yaml values for those stay, as the previous configuration left them."""
    from tests.test_givtcp_component import _aged_blob

    blob = _aged_blob(1, serial="AB123456")
    blob["Stats"]["GivTCP_Version"] = "2.4.0"
    blob["Power"]["Power"].pop("Battery_Voltage", None)
    apps_yaml = {"pause_mode": ["select.my_pause_mode"], "battery_voltage": ["sensor.my_battery_voltage"], "discharge_target_soc": ["number.my_discharge_target"]}
    base, _, _ = _givtcp_site([blob], apps_yaml=apps_yaml)
    for key, value in apps_yaml.items():
        assert base.args.get(key) == value, (key, base.args.get(key))
    assert base.args["charge_rate"] == ["number.predbat_givtcp_0_charge_rate"], base.args.get("charge_rate")
    print("PASS: accept GivTCP keeps user values the inverter cannot bind")
    return 0


def test_accept_givtcp_keeps_hand_set_settings_it_does_not_bind():
    """Settings GivTCP never configures keep the user's apps.yaml values, as the previous configuration left them, and the checker stays quiet."""
    from tests.test_givtcp_component import _aged_blob

    apps_yaml = {"battery_min_soc": [4], "battery_size_power": [3.6]}
    base, _, lines = _givtcp_site([_aged_blob(1, serial="AB123456")], apps_yaml=apps_yaml)
    for key, value in apps_yaml.items():
        assert base.args.get(key) == value, (key, base.args.get(key))
    assert not _checker_warnings(lines), _checker_warnings(lines)
    print("PASS: accept GivTCP keeps hand-set settings it does not bind")
    return 0


def test_accept_givtcp_native_entities_beat_template_values():
    """Where the inverter does publish one of those controls, Predbat's own GivTCP entity replaces the template's, as before."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://givtcp0:6345"], "pause_mode": ["select.givtcp_{geserial}_battery_pause_mode"]}
    base, _, _ = _givtcp_site([_blob("AB123456")], apps_yaml=apps_yaml)
    assert base.args["pause_mode"] == ["select.predbat_givtcp_0_pause_mode"], base.args.get("pause_mode")
    print("PASS: accept GivTCP native entities beat template values")
    return 0


def _fox_device(serial, pv=True, battery=True, third_party=False, scheduler=True, capacity=8):
    """One Fox device as the cloud reports it: (device_list entry, device detail)."""
    detail = {"deviceSN": serial, "hasPV": pv, "hasBattery": battery, "thirdPartyGen": third_party, "capacity": capacity, "function": {"scheduler": scheduler}}
    return {"deviceSN": serial, "hasPV": pv, "hasBattery": battery}, detail


def _fox_site(devices, settings=None, apps_yaml=None, ignore_pv=False, gecloud_records=None):
    """
    A real FoxAPI on a MockBase with a real Coordinator (CoordinatorHarness), run once with first=True: (base, fox, log lines).

    devices is a list of _fox_device() pairs; settings {serial: device settings}, default an ExportLimit of 5000 W each.
    The Fox cloud is never called: every fetch is stubbed and the data is preloaded, so run() reads exactly this site.
    apps_yaml is the snapshot (and the starting args); gecloud_records, when given, are filed first as an opted-in gecloud report.
    """
    from unittest.mock import AsyncMock

    from fox import FoxAPI
    from mock_base import CoordinatorHarness, MockBase

    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    if gecloud_records is not None:
        harness.coordinator.allow_automatic("gecloud", keep_user_settings=("inverter_mode", "export_limit"))
        harness.coordinator.report("gecloud", {"automatic": True, "inverters": gecloud_records})
    fox = FoxAPI(base, key="test_key", automatic=True, automatic_ignore_pv=ignore_pv)
    fox.component_name = "fox"
    harness.register("fox", fox)
    fox.device_list = [entry for entry, _ in devices]
    fox.device_detail = {detail["deviceSN"]: detail for _, detail in devices}
    fox.device_settings = settings if settings is not None else {detail["deviceSN"]: {"ExportLimit": {"value": 5000}} for _, detail in devices}
    for name in ("load_cached_data", "get_device_detail", "get_battery_charging_time", "get_device_history", "get_device_settings", "get_scheduler", "get_schedule_settings_ha", "compute_schedule", "get_device_production_month", "get_real_time_data", "publish_data", "_save_cache"):
        setattr(fox, name, AsyncMock(return_value=None))
    fox.get_device_list = AsyncMock(return_value=fox.device_list)
    assert run_async(fox.run(0, first=True)) is True
    return base, fox, harness.log_lines


def _summed_ids(value):
    """The entity ids a summed setting's value counts, sorted: zero stand-ins add nothing."""
    values = value if isinstance(value, (list, tuple)) else ([] if value is None else [value])
    return sorted(entry for entry in values if isinstance(entry, str))


def _assert_fox_sums_match(base, fox):
    """pv_today and pv_power count exactly what the previous automatic configuration counted."""
    legacy = fox._legacy_bindings()
    for setting in ("pv_today", "pv_power"):
        assert _summed_ids(base.args.get(setting)) == _summed_ids(legacy.get(setting)), (setting, base.args.get(setting), legacy.get(setting))


def test_accept_fox_one_battery_with_pv():
    """[Fox] One battery inverter with PV: one FoxCloud slot, the same PV as before, the checker quiet."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001")])
    assert base.args["inverter_type"] == ["FoxCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox one battery with PV")
    return 0


def test_accept_fox_two_batteries():
    """[Fox] Two battery inverters take slots in device_list order."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001"), _fox_device("FOXA00002")])
    assert base.args["inverter_type"] == ["FoxCloud", "FoxCloud"], base.args.get("inverter_type")
    assert base.args["soc_percent"] == ["sensor.predbat_fox_foxa00001_soc", "sensor.predbat_fox_foxa00002_soc"], base.args.get("soc_percent")
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox two batteries")
    return 0


def test_accept_fox_battery_plus_pv_only():
    """[Fox] A battery inverter without its own PV and a PV-only device: the PV-only device is counted, as before."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001", pv=False), _fox_device("PVONLY002", battery=False, capacity=5)])
    assert "sensor.predbat_fox_pvonly002_pvenergytotal_today" in base.args["pv_today"], base.args["pv_today"]
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox battery plus PV-only")
    return 0


def test_accept_fox_battery_with_pv_and_ct2():
    """[Fox] A battery inverter with its own PV and a metered third-party generator: both are counted."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001", third_party=True)])
    for entity in ("sensor.predbat_fox_foxa00001_pvenergytotal_today", "sensor.predbat_fox_foxa00001_feedin2"):
        assert entity in base.args["pv_today"], (entity, base.args["pv_today"])
    for entity in ("sensor.predbat_fox_foxa00001_pvpower", "sensor.predbat_fox_foxa00001_meterpower2"):
        assert entity in base.args["pv_power"], (entity, base.args["pv_power"])
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox battery with PV and CT2")
    return 0


def test_accept_fox_ct2_only():
    """[Fox] A battery inverter whose only generation is a metered third-party generator: that is its own PV."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001", pv=False, third_party=True)])
    assert base.args["pv_today"] == ["sensor.predbat_fox_foxa00001_feedin2"], base.args["pv_today"]
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox CT2 only")
    return 0


def test_accept_fox_ignore_pv():
    """[Fox] fox_automatic_ignore_pv: pv_today and pv_power stay exactly as apps.yaml has them, CT2 extras included."""
    apps_yaml = {"pv_today": ["sensor.my_pv_today"], "pv_power": ["sensor.my_pv_power"]}
    base, fox, lines = _fox_site([_fox_device("FOXA00001", third_party=True)], apps_yaml=apps_yaml, ignore_pv=True)
    assert base.args["pv_today"] == ["sensor.my_pv_today"] and base.args["pv_power"] == ["sensor.my_pv_power"], (base.args["pv_today"], base.args["pv_power"])
    assert base.args["inverter_type"] == ["FoxCloud"], base.args.get("inverter_type")
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox ignore PV")
    return 0


def test_accept_fox_nothing_qualifies():
    """[Fox] No device Predbat can drive: no inverter_type written, one Warn, nothing raised."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001", scheduler=False)])
    assert not base.args.get("inverter_type"), base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: Fox API: no device is a battery inverter Predbat can drive")]) == 1, lines
    print("PASS: accept Fox nothing qualifies")
    return 0


def test_accept_fox_manual_slot_taken_over():
    """[Fox] A hand-written FoxCloud slot naming the serial is taken over: one slot, not two."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["FoxCloud"], "charge_rate": ["number.predbat_fox_foxa00001_battery_schedule_charge_power"], "soc_percent": ["sensor.predbat_fox_foxa00001_soc"]}
    base, fox, lines = _fox_site([_fox_device("FOXA00001")], apps_yaml=apps_yaml)
    assert base.args["num_inverters"] == 1 and base.args["inverter_type"] == ["FoxCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert base.args["soc_percent"] == ["sensor.predbat_fox_foxa00001_soc"], base.args["soc_percent"]
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox manual slot taken over")
    return 0


def test_accept_fox_pv_only_with_gecloud_battery():
    """[Fox] A Fox PV-only device beside a GE Cloud battery: the battery has slot 0, the Fox PV is a site extra."""
    entities = dict(_entities("ge00000001"), pv_today=_ro("sensor.predbat_gecloud_ge00000001_pv_today"))
    record = _record("ge00000001", entities=entities)
    record["connection"] = "cloud"
    base, fox, lines = _fox_site([_fox_device("PVONLY002", battery=False, capacity=5)], gecloud_records=[record])
    assert base.args["inverter_type"] == ["GEC"], base.args.get("inverter_type")
    assert base.args["pv_today"] == ["sensor.predbat_gecloud_ge00000001_pv_today", "sensor.predbat_fox_pvonly002_pvenergytotal_today"], base.args["pv_today"]
    assert "sensor.predbat_fox_pvonly002_pvpower" in base.args["pv_power"], base.args["pv_power"]
    # A supported site: neither Fox nor the coordinator warns about it
    assert not [line for line in lines if line.startswith("Warn: Fox API") or line.startswith("Warn: Coordinator: fox ")], lines
    print("PASS: accept Fox PV-only beside a GE Cloud battery")
    return 0



def test_accept_fox_ct2_with_a_fox_pv_inverter():
    """[Fox] A hybrid with its own PV whose CT2 meters a Fox PV inverter on the same account: that generation is counted once."""
    base, fox, lines = _fox_site([_fox_device("FOXA00001", third_party=True), _fox_device("PVONLY002", battery=False, capacity=5)])
    assert "sensor.predbat_fox_pvonly002_pvenergytotal_today" not in base.args["pv_today"], base.args["pv_today"]
    _assert_fox_sums_match(base, fox)
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox CT2 metering a Fox PV inverter")
    return 0


def test_accept_fox_leftover_modbus_slot_warns():
    """[Fox] A hand-written Fox Modbus slot left beside Fox Cloud is kept, and a Warn says it may be the same inverter."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["FoxESS"], "charge_rate": ["number.foxess_force_charge_power"], "soc_percent": ["sensor.foxess_bat_soc"]}
    base, fox, lines = _fox_site([_fox_device("FOXA00001")], apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["FoxESS", "FoxCloud"], base.args.get("inverter_type")
    warns = [line for line in lines if line.startswith("Warn: Fox API: inverter slot 0 is configured by hand as FoxESS")]
    assert len(warns) == 1, lines
    print("PASS: accept Fox leftover Modbus slot warns")
    return 0


def test_accept_fox_pv_only_beside_a_hand_configured_battery():
    """[Fox] Fox solar beside a battery configured by hand: the Fox PV joins the user's pv_today and pv_power, and nothing else changes."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_ab1234g567_battery_charge_rate"], "pv_today": ["sensor.givtcp_ab1234g567_pv_energy_today_kwh"]}
    base, fox, lines = _fox_site([_fox_device("PVONLY002", battery=False, capacity=5)], apps_yaml=apps_yaml)
    assert base.args["pv_today"] == ["sensor.givtcp_ab1234g567_pv_energy_today_kwh", "sensor.predbat_fox_pvonly002_pvenergytotal_today"], base.args["pv_today"]
    assert "sensor.predbat_fox_pvonly002_pvpower" in base.args["pv_power"], base.args.get("pv_power")
    assert base.args["inverter_type"] == ["GE"] and base.args["charge_rate"] == ["number.givtcp_ab1234g567_battery_charge_rate"], base.args
    assert [line for line in lines if line.startswith("Info: Fox API: Fox reports solar only")], lines
    assert not [line for line in lines if line.startswith("Warn: Fox API") or "fox reported no inverter" in line], lines
    print("PASS: accept Fox PV-only beside a hand-configured battery")
    return 0


def _givenergy_with_fox_solar(kind, fox_first):
    """
    A GivEnergy battery (a real GECloudDirect or GivTCPComponent) and Fox solar only (a real FoxAPI with one PV-only device) on
    one real Coordinator, started in either order: (base, log lines). The real case behind Fox's PV-only rule.
    """
    from unittest.mock import AsyncMock

    from fox import FoxAPI
    from gecloud import GECloudDirect
    from tests.test_givtcp_component import _make_component

    base, givtcp = _make_component(rest_urls=["http://givtcp0:6345"], automatic=(kind == "givtcp"), coordinator=True)
    harness = base.components
    base.args_from_apps_yaml = {}
    base.apps_yaml_override_warned = set()

    def start_fox():
        """Start Fox Cloud with its cloud calls stubbed."""
        fox = FoxAPI(base, key="test_key", automatic=True)
        fox.component_name = "fox"
        harness.register("fox", fox)
        entry, detail = _fox_device("PVONLY002", battery=False, capacity=5)
        fox.device_list = [entry]
        fox.device_detail = {"PVONLY002": detail}
        fox.device_settings = {}
        for name in ("load_cached_data", "get_device_detail", "get_battery_charging_time", "get_device_history", "get_device_settings", "get_scheduler", "get_schedule_settings_ha", "compute_schedule", "get_device_production_month", "get_real_time_data", "publish_data", "_save_cache"):
            setattr(fox, name, AsyncMock(return_value=None))
        fox.get_device_list = AsyncMock(return_value=fox.device_list)
        assert run_async(fox.run(0, first=True)) is True

    def start_givenergy():
        """Start the GivEnergy battery's component."""
        if kind == "givtcp":
            givtcp.rest[0].read_data = AsyncMock(return_value=_blob("AB123456"))
            run_async(givtcp.run(seconds=0, first=True))
            return
        ge = GECloudDirect(base, ge_cloud_direct=True, api_key="test_api_key", automatic=True)
        ge.component_name = "gecloud"
        harness.register("gecloud", ge)
        devices = {"ems": None, "gateway": None, "battery": ["CE1234G567"], "pv": [], "battery_meters": {"CE1234G567": [1001]}}
        ge.devices_dict = devices
        ge.settings = {"CE1234G567": dict(GEC_FULL_REGISTERS)}
        ge.info = {"CE1234G567": GEC_INFO}
        run_async(ge.async_automatic_config(devices))

    for start in (start_fox, start_givenergy) if fox_first else (start_givenergy, start_fox):
        start()
    return base, harness.log_lines


def test_accept_fox_solar_beside_gecloud_battery():
    """[Fox] A GE Cloud battery and Fox solar only, either started first: one GivEnergy inverter, both PVs counted, no warning from anyone."""
    for fox_first in (False, True):
        base, lines = _givenergy_with_fox_solar("gecloud", fox_first)
        assert base.args["inverter_type"] == ["GEC"] and base.args["num_inverters"] == 1, (fox_first, base.args.get("inverter_type"))
        assert base.args["pv_today"] == ["sensor.predbat_gecloud_CE1234G567_solar_total", "sensor.predbat_fox_pvonly002_pvenergytotal_today"], (fox_first, base.args["pv_today"])
        assert base.args["pv_power"] == ["sensor.predbat_gecloud_CE1234G567_solar_power", "sensor.predbat_fox_pvonly002_pvpower"], (fox_first, base.args["pv_power"])
        assert not [line for line in lines if line.startswith("Warn")], (fox_first, [line for line in lines if line.startswith("Warn")])
        assert "Info: GECloud: discovery configuration matches the previous automatic configuration" in lines, fox_first
    print("PASS: accept Fox solar beside a GE Cloud battery")
    return 0


def test_accept_fox_solar_beside_givtcp_battery():
    """[Fox] A GivTCP battery and Fox solar only, either started first: one GivEnergy inverter, the Fox PV counted after GivTCP's, no warning."""
    for fox_first in (False, True):
        base, lines = _givenergy_with_fox_solar("givtcp", fox_first)
        assert base.args["inverter_type"] == ["GE"] and base.args["num_inverters"] == 1, (fox_first, base.args.get("inverter_type"))
        assert base.args["pv_power"] == ["sensor.predbat_givtcp_0_pv_power", "sensor.predbat_fox_pvonly002_pvpower"], (fox_first, base.args["pv_power"])
        assert "sensor.predbat_fox_pvonly002_pvenergytotal_today" in base.args["pv_today"], (fox_first, base.args["pv_today"])
        assert not [line for line in lines if line.startswith("Warn")], (fox_first, [line for line in lines if line.startswith("Warn")])
    print("PASS: accept Fox solar beside a GivTCP battery")
    return 0


def test_accept_fox_keeps_hand_set_settings_it_does_not_bind():
    """[Fox] Settings Fox's record never binds keep the user's apps.yaml values: a list per inverter, and a single value as inverter 0's."""
    apps_yaml = {"battery_charge_today": ["sensor.my_charge_a", "sensor.my_charge_b"], "inverter_mode": "Eco"}
    base, fox, lines = _fox_site([_fox_device("FOXA00001"), _fox_device("FOXA00002")], apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["FoxCloud", "FoxCloud"], base.args.get("inverter_type")
    assert base.args.get("battery_charge_today") == ["sensor.my_charge_a", "sensor.my_charge_b"], base.args.get("battery_charge_today")
    assert base.args.get("inverter_mode") == ["Eco", None], base.args.get("inverter_mode")
    assert not _checker_warnings(lines, "Fox API"), _checker_warnings(lines, "Fox API")
    print("PASS: accept Fox keeps hand-set settings it does not bind")
    return 0


def _solis_site(details, apps_yaml=None, pv_load_ignore=False, parallel_slaves=None):
    """
    A real SolisAPI on a MockBase with a real Coordinator (CoordinatorHarness), configured as one run() cycle would: (base, api, log lines).

    details is {serial: detail}, None for an inverter whose detail has not been read. The cycle's configuration steps run
    directly - opt in, file the report, latch the fold - so the Solis cloud is never called. apps_yaml is the snapshot
    (and the starting args); solis_cloud_pv_load_ignore is set in args when pv_load_ignore.
    """
    from mock_base import CoordinatorHarness, MockBase
    from solis import SolisAPI

    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    if pv_load_ignore:
        base.args["solis_cloud_pv_load_ignore"] = True
    api = SolisAPI(base, api_key="k", api_secret="s", automatic=True, parallel_slaves=parallel_slaves)
    api.component_name = "solis"
    harness.register("solis", api)
    api.inverter_sn = list(details)
    api.inverter_details = {sn: dict(detail) for sn, detail in details.items() if detail is not None}
    for sn in api.inverter_details:
        api.note_battery_state(sn)
    api.cached_values = {}
    run_async(api.automatic_config())
    api.refresh_discovery()
    run_async(api.latch_fold_when_ready())
    return base, api, harness.log_lines


def _assert_solis_matches_legacy(base, api, apps_yaml=None):
    """Every key the previous automatic configuration bound has the same value in args, under the rules it bound them by.

    Summed settings are compared by what they count; battery_power_invert as a bool; a slot power cap only where apps.yaml
    gives that inverter none (the user's then, as with overwrite=False); everything else, num_inverters included, directly.
    """
    from solis import SOLIS_LEGACY_USER_WINS

    apps_yaml = apps_yaml or {}
    legacy = api._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    for setting, value in legacy.items():
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert _summed_ids(live) == _summed_ids(value), (setting, live, value)
        elif setting == "battery_power_invert":
            assert [str(entry).lower() == "true" for entry in value] == [bool(slot_value(live, index)) for index in range(len(value))], (setting, live, value)
        elif setting in SOLIS_LEGACY_USER_WINS:
            for index, entry in enumerate(value):
                if slot_value(apps_yaml.get(setting), index) is None:
                    assert slot_value(live, index) == entry, (setting, index, live, value)
        else:
            assert live == value, (setting, live, value)


def _solis_detail(**fields):
    """The captured Solis Cloud detail of a battery inverter, with fields changed."""
    from tests.test_solis import _DETAIL_WITH_BATTERY

    return dict(_DETAIL_WITH_BATTERY, **fields)


def _solis_detail_no_battery():
    """The captured Solis Cloud detail of an inverter with no battery."""
    from tests.test_solis import _DETAIL_NO_BATTERY

    return dict(_DETAIL_NO_BATTERY)


def test_accept_solis_one_battery():
    """[Solis] One battery inverter with the template's single soc_max: the same configuration as before, and soc_max kept as inverter 0's."""
    apps_yaml = {"soc_max": 7.5}
    base, api, lines = _solis_site({"BAT001": _solis_detail()}, apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["SolisCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert base.args["soc_max"] == [7.5], base.args.get("soc_max")
    _assert_solis_matches_legacy(base, api, apps_yaml)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis one battery")
    return 0


def test_accept_solis_two_batteries():
    """[Solis] Two battery inverters take slots in inverter_sn order."""
    base, api, lines = _solis_site({"BAT001": _solis_detail(), "BAT002": _solis_detail()})
    assert base.args["inverter_type"] == ["SolisCloud", "SolisCloud"], base.args.get("inverter_type")
    _assert_solis_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis two batteries")
    return 0


def test_accept_solis_battery_plus_pv_only():
    """[Solis] A battery inverter and a PV-only inverter: one slot, both inverters' PV counted, as before (#4922)."""
    base, api, lines = _solis_site({"BAT001": _solis_detail(), "PV001": _solis_detail_no_battery()})
    assert base.args["inverter_type"] == ["SolisCloud"], base.args.get("inverter_type")
    for setting, suffix in (("pv_today", "pv_energy_total"), ("pv_power", "pv_power")):
        assert "sensor.predbat_solis_pv001_{}".format(suffix) in base.args[setting], (setting, base.args[setting])
    _assert_solis_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis battery plus PV-only")
    return 0


def test_accept_solis_parallel_folded():
    """[Solis] A parallel master and slave: one slot for the group, both inverters' PV counted, and the fold latched."""
    base, api, lines = _solis_site({"MASTER01": _solis_detail(), "SLAVE01": _solis_detail()}, parallel_slaves={"MASTER01": "SLAVE01"})
    assert base.args["inverter_type"] == ["SolisCloud"] and base.args["soc_percent"] == ["sensor.predbat_solis_master01_battery_soc"], (base.args.get("inverter_type"), base.args.get("soc_percent"))
    for setting in ("pv_today", "pv_power"):
        assert len(_summed_ids(base.args[setting])) == 2, (setting, base.args[setting])
    assert api.parallel_folded == {"SLAVE01": "MASTER01"}, api.parallel_folded
    _assert_solis_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis parallel folded")
    return 0


def test_accept_solis_pv_load_ignore():
    """[Solis] solis_cloud_pv_load_ignore leaves load_today, pv_today, load_power and pv_power as apps.yaml has them."""
    apps_yaml = {"load_today": ["sensor.my_load"], "pv_today": ["sensor.my_pv"], "load_power": ["sensor.my_load_power"], "pv_power": ["sensor.my_pv_power"]}
    base, api, lines = _solis_site({"BAT001": _solis_detail()}, apps_yaml=apps_yaml, pv_load_ignore=True)
    for setting, value in apps_yaml.items():
        assert base.args[setting] == value, (setting, base.args[setting])
    _assert_solis_matches_legacy(base, api, apps_yaml)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis pv_load_ignore")
    return 0


def test_accept_solis_user_charge_cap():
    """[Solis] A charge cap in apps.yaml stays the user's; the discharge cap comes from the record."""
    apps_yaml = {"inverter_limit_charge": [3000]}
    base, api, lines = _solis_site({"BAT001": _solis_detail()}, apps_yaml=apps_yaml)
    assert base.args["inverter_limit_charge"] == [3000], base.args["inverter_limit_charge"]
    assert base.args["inverter_limit_discharge"] == ["sensor.predbat_solis_bat001_slot_discharge_power_max"], base.args["inverter_limit_discharge"]
    _assert_solis_matches_legacy(base, api, apps_yaml)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis user charge cap")
    return 0


def test_accept_solis_details_unread_then_read():
    """[Solis] Details unread on the first cycle: nothing configured and one Info; once read, the next report configures the inverter."""
    base, api, lines = _solis_site({"BAT001": None})
    assert not base.args.get("inverter_type"), base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Info: Solis API: inverter details not read yet")]) == 1, lines
    assert not [line for line in lines if line.startswith("Warn:")], lines
    api.inverter_details["BAT001"] = _solis_detail()
    api.refresh_discovery()
    run_async(api.latch_fold_when_ready())
    assert base.args["inverter_type"] == ["SolisCloud"], base.args.get("inverter_type")
    _assert_solis_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis details unread then read")
    return 0


def test_accept_solis_leftover_modbus_slot():
    """[Solis] A hand-written Solis Modbus slot beside Solis Cloud is kept, and one Warn names it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GS"], "charge_rate": ["number.solis_charge_rate"]}
    base, api, lines = _solis_site({"BAT001": _solis_detail()}, apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GS", "SolisCloud"], base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: Solis API: inverter slot 0 is configured by hand as GS")]) == 1, lines
    assert not _checker_warnings(lines, "Solis API"), _checker_warnings(lines, "Solis API")
    print("PASS: accept Solis leftover Modbus slot")
    return 0


def test_accept_solis_no_battery():
    """[Solis] No inverter has a battery: no inverter configured, one Warn, nothing raised."""
    base, api, lines = _solis_site({"PV001": _solis_detail_no_battery()})
    assert not base.args.get("inverter_type"), base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: Solis API: no inverter with a battery Predbat can drive")]) == 1, lines
    print("PASS: accept Solis no battery")
    return 0


def test_accept_solis_parallel_slave_read_after_master():
    """[Solis] The slave's detail arrives after the master's: once read it joins the fold, rather than taking a slot of its own and counting the shared battery twice."""
    base, api, lines = _solis_site({"MASTER01": _solis_detail(), "SLAVE01": None}, parallel_slaves={"MASTER01": "SLAVE01"})
    assert base.args["inverter_type"] == ["SolisCloud"], base.args.get("inverter_type")
    api.inverter_details["SLAVE01"] = _solis_detail()
    api.refresh_discovery()
    run_async(api.latch_fold_when_ready())
    api.refresh_discovery()
    assert api.is_folded_parallel_slave("SLAVE01") and api.parallel_folded == {"SLAVE01": "MASTER01"}, api.parallel_folded
    assert base.args["inverter_type"] == ["SolisCloud"] and base.args["soc_percent"] == ["sensor.predbat_solis_master01_battery_soc"], (base.args.get("inverter_type"), base.args.get("soc_percent"))
    print("PASS: accept Solis parallel slave read after master")
    return 0


def test_accept_solis_parallel_slave_waits_for_its_master():
    """[Solis] The slave is read before its master: it is not configured on its own while the master's detail decides whether it folds."""
    base, api, lines = _solis_site({"MASTER01": None, "SLAVE01": _solis_detail()}, parallel_slaves={"MASTER01": "SLAVE01"})
    assert not base.args.get("inverter_type"), (base.args.get("inverter_type"), base.args.get("soc_percent"))
    api.inverter_details["MASTER01"] = _solis_detail()
    api.refresh_discovery()
    run_async(api.latch_fold_when_ready())
    assert base.args["inverter_type"] == ["SolisCloud"] and base.args["soc_percent"] == ["sensor.predbat_solis_master01_battery_soc"], (base.args.get("inverter_type"), base.args.get("soc_percent"))
    assert api.parallel_folded == {"SLAVE01": "MASTER01"}, api.parallel_folded
    print("PASS: accept Solis parallel slave waits for its master")
    return 0


def test_accept_solis_soh_missing_from_one_poll_keeps_the_slots():
    """[Solis] One poll without an inverter's batteryHealthSoh does not release its slot or reorder the others; a positive "no battery" does."""
    apps_yaml = {"soc_max": [7.5, 10.0]}
    base, api, lines = _solis_site({"BAT001": _solis_detail(), "BAT002": _solis_detail()}, apps_yaml=apps_yaml)
    before = list(base.args["soc_percent"])
    api.inverter_details["BAT001"].pop("batteryHealthSoh")
    api.refresh_discovery()
    assert base.args["soc_percent"] == before and base.args["soc_max"] == [7.5, 10.0], (base.args["soc_percent"], base.args["soc_max"])
    assert not [line for line in lines if "moved to slot" in line], lines
    print("PASS: accept Solis SoH missing from one poll keeps the slots")
    return 0

def test_accept_solis_no_battery_report_releases_the_slot():
    """[Solis] An inverter Solis Cloud later reports battery-less loses its slot, and stays released through polls that carry neither reading."""
    apps_yaml = {"soc_max": [7.5, 10.0]}
    base, api, lines = _solis_site({"BAT001": _solis_detail(), "BAT002": _solis_detail()}, apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["SolisCloud", "SolisCloud"], base.args.get("inverter_type")
    # The poll that brings the news: Solis Cloud now says BAT001 has no battery
    api.inverter_details["BAT001"] = _solis_detail_no_battery()
    api.note_battery_state("BAT001")
    api.refresh_discovery()
    record = next(record for record in api.build_discovery()["inverters"] if record["device_id"] == "solis:BAT001")
    assert not record.get("inverter_type"), record
    assert base.args["inverter_type"] == ["SolisCloud"], base.args.get("inverter_type")
    # A later poll carrying neither the battery's health nor "no battery" does not bring it back
    api.inverter_details["BAT001"] = {"pac": 1.0}
    api.note_battery_state("BAT001")
    api.refresh_discovery()
    assert not api.drives_battery("BAT001")
    assert base.args["inverter_type"] == ["SolisCloud"], base.args.get("inverter_type")
    print("PASS: accept Solis no battery report releases the slot")
    return 0


def _gateway_site(status, apps_yaml=None, records=None, **attrs):
    """
    A real GatewayMQTT on a MockBase with a real Coordinator (CoordinatorHarness), configured once from status: (base, gateway, log lines).

    The gateway is built as test_gateway.py's TestAutomaticConfig builds it, but writes through the base, files its report
    with the harness's coordinator and is registered there, so the coordinator calls its check_automatic_config(). apps_yaml
    is the snapshot and the starting args. records, when given, is {source name: [inverter records]}: each source opts in
    and reports first, as another integration starting before the hub would. attrs are set on the gateway.
    """
    from mock_base import CoordinatorHarness, MockBase
    from tests.test_gateway import TestAutomaticConfig

    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    gw = TestAutomaticConfig()._make_gateway()
    del gw.set_arg  # write through the base, as in Predbat
    gw.base = base
    gw.log = base.log
    gw.component_name = "gateway"
    for name, value in attrs.items():
        setattr(gw, name, value)
    harness.register("gateway", gw)
    for name, source_records in (records or {}).items():
        harness.coordinator.allow_automatic(name)
        harness.coordinator.report(name, {"automatic": True, "inverters": source_records})
    gw._last_status = status
    gw.automatic_config()
    return base, gw, harness.log_lines


def _hub_status(device_id="pbgw_test"):
    """An empty hub status."""
    import gateway_status_pb2 as pb

    status = pb.GatewayStatus()
    status.device_id = device_id
    status.timestamp = 1741789200
    return status


def _hub_unit(status, serial, kind=None, primary=False, battery=False, pv_w=0, pv_today_wh=0, capacity_wh=9500):
    """One unit as current hub firmware reports it (test_gateway.py's TestDiscovery._unit), with a chosen battery size."""
    import gateway_status_pb2 as pb
    from tests.test_gateway import TestDiscovery

    unit = TestDiscovery._unit(status, serial, inv_type=kind if kind is not None else pb.INVERTER_TYPE_GIVENERGY, primary=primary, battery=battery, pv_w=pv_w, pv_today_wh=pv_today_wh)
    if battery:
        unit.battery.capacity_wh = capacity_wh
    return unit


def _assert_hub_matches_legacy(base, gw, lines, differences=()):
    """The coordinator's args equal the hub's _legacy_bindings() (summed settings as totals, an all-None entry as absent), and no checker warning."""
    legacy = gw._legacy_bindings()
    assert legacy, "nothing chosen"
    for setting, value in legacy.items():
        if setting in differences:
            continue
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert sorted(entry for entry in (live or []) if entry is not None) == sorted(entry for entry in value if entry is not None), (setting, live, value)
        elif value is None or (isinstance(value, list) and all(entry is None for entry in value)):
            assert live is None or (isinstance(live, list) and all(entry is None for entry in live)), (setting, live)
        else:
            assert live == value, (setting, live, value)
    assert not _checker_warnings(lines, "GatewayMQTT"), _checker_warnings(lines, "GatewayMQTT")


def test_accept_gateway_single_aio():
    """One AIO: the coordinator writes exactly what the hub used to, and the checker is quiet."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    base, gw, lines = _gateway_site(status)
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["inverter_type"] == ["GWMQTT"] and base.args["num_inverters"] == 1
    assert base.args["charge_rate"] == ["number.predbat_gateway_456789_charge_rate"], base.args["charge_rate"]
    print("PASS: accept gateway single AIO")
    return 0


def _hub_pb():
    """The hub's protobuf module."""
    import gateway_status_pb2 as pb

    return pb


def test_accept_gateway_two_aios_behind_gateway():
    """Two AIOs behind a GivEnergy Gateway: one slot, the Gateway's."""
    pb = _hub_pb()
    status = _hub_status("pbgw_gateway")
    _hub_unit(status, "GW00000001", kind=pb.INVERTER_TYPE_GIVENERGY_GATEWAY, primary=True)
    _hub_unit(status, "CE00000002", primary=True, battery=True)
    _hub_unit(status, "CE00000003", primary=True, battery=True)
    base, gw, lines = _gateway_site(status)
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["num_inverters"] == 1 and base.args["charge_rate"] == ["number.predbat_gateway_000001_charge_rate"], base.args.get("charge_rate")
    print("PASS: accept gateway two AIOs behind a Gateway")
    return 0


def test_accept_gateway_ems():
    """A Plant EMS is the one slot."""
    pb = _hub_pb()
    status = _hub_status("pbgw_ems")
    ems = _hub_unit(status, "EM00000001", kind=pb.INVERTER_TYPE_GIVENERGY_EMS, primary=True)
    ems.ems.num_inverters = 2
    _hub_unit(status, "CE00000002", battery=True)
    _hub_unit(status, "CE00000003", battery=True)
    base, gw, lines = _gateway_site(status)
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["num_inverters"] == 1 and base.args["reserve"] == ["number.predbat_gateway_000001_reserve_soc"], base.args.get("reserve")
    assert not [key for key in base.args if key.startswith("ems_total")]
    print("PASS: accept gateway EMS")
    return 0


def _battery_and_pv_status(pv_unit=True):
    """A battery inverter, and a battery-less PV inverter when pv_unit."""
    status = _hub_status("pbgw_pv")
    _hub_unit(status, "FA0000A001", primary=True, battery=True, pv_w=1400, pv_today_wh=5000)
    if pv_unit:
        _hub_unit(status, "PD0000A002", pv_w=900, pv_today_wh=2000)
    return status


def test_accept_gateway_pv_only():
    """With no serial list a PV-only inverter adds its pv_power, not its pv_today."""
    base, gw, lines = _gateway_site(_battery_and_pv_status())
    _assert_hub_matches_legacy(base, gw, lines)
    assert "sensor.predbat_gateway_00a002_pv_power" in base.args["pv_power"], base.args["pv_power"]
    assert "sensor.predbat_gateway_00a002_pv_today" not in base.args["pv_today"], base.args["pv_today"]
    assert base.args["num_inverters"] == 1
    print("PASS: accept gateway PV-only")
    return 0


def test_accept_gateway_pv_only_listed():
    """Listed in gateway_inverter_serial, a PV-only inverter adds its pv_power and its pv_today."""
    base, gw, lines = _gateway_site(_battery_and_pv_status(), gateway_inverter_serial=["FA0000A001", "PD0000A002"])
    _assert_hub_matches_legacy(base, gw, lines)
    assert "sensor.predbat_gateway_00a002_pv_power" in base.args["pv_power"], base.args["pv_power"]
    assert "sensor.predbat_gateway_00a002_pv_today" in base.args["pv_today"], base.args["pv_today"]
    print("PASS: accept gateway PV-only listed")
    return 0


def test_accept_gateway_pv_only_appears_later():
    """A PV inverter the hub starts reading later is added on the re-run (Review Focus 2)."""
    base, gw, lines = _gateway_site(_battery_and_pv_status(pv_unit=False), gateway_inverter_serial=["FA0000A001", "PD0000A002"])
    assert "sensor.predbat_gateway_00a002_pv_power" not in (base.args.get("pv_power") or [])
    gw._last_status = _battery_and_pv_status()
    gw.automatic_config()
    _assert_hub_matches_legacy(base, gw, lines)
    assert "sensor.predbat_gateway_00a002_pv_power" in base.args["pv_power"], base.args["pv_power"]
    assert "sensor.predbat_gateway_00a002_pv_today" in base.args["pv_today"], base.args["pv_today"]
    print("PASS: accept gateway PV-only appears later")
    return 0


def _two_aios():
    """Two AIOs with their own batteries."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    _hub_unit(status, "CE987654321", primary=True, battery=True)
    return status


def test_accept_gateway_shared_ct():
    """On one shared CT the second slot reads grid and load as 0 and the site totals come from the first."""
    base, gw, lines = _gateway_site(_two_aios(), gateway_shared_ct=True)
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["grid_power"] == ["sensor.predbat_gateway_456789_grid_power", 0], base.args["grid_power"]
    assert base.args["import_today"] == ["sensor.predbat_gateway_456789_import_today"], base.args["import_today"]
    print("PASS: accept gateway shared CT")
    return 0


def test_accept_gateway_integrate_power():
    """With integrated power the site totals come from the first inverter, each clamp's power from its own."""
    base, gw, lines = _gateway_site(_two_aios(), gateway_shared_ct=False, gateway_integrate_power=True)
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["load_today"] == ["sensor.predbat_gateway_456789_load_today"], base.args["load_today"]
    assert base.args["grid_power"] == ["sensor.predbat_gateway_456789_grid_power", "sensor.predbat_gateway_654321_grid_power"], base.args["grid_power"]
    print("PASS: accept gateway integrated power")
    return 0


def test_accept_gateway_listed_inverter_unread():
    """A listed inverter the hub stops reading keeps its slot and entities from its stored record (Review Focus 1)."""
    base, gw, lines = _gateway_site(_two_aios(), gateway_inverter_serial=["CE123456789", "CE987654321"])
    before = copy.deepcopy(base.args["charge_rate"])
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    gw._last_status = status
    gw.automatic_config()
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["charge_rate"] == before == ["number.predbat_gateway_456789_charge_rate", "number.predbat_gateway_654321_charge_rate"], base.args["charge_rate"]
    print("PASS: accept gateway listed inverter unread")
    return 0


def test_accept_gateway_battery_size_arrives_later():
    """No battery size: soc_max unbound; once the hub reports one, the re-run binds it (Review Focus 3)."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True, capacity_wh=0)
    base, gw, lines = _gateway_site(status)
    _assert_hub_matches_legacy(base, gw, lines)
    assert not any(base.args.get("soc_max") or []), base.args.get("soc_max")
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True, capacity_wh=9500)
    gw._last_status = status
    gw.automatic_config()
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["soc_max"] == ["sensor.predbat_gateway_456789_battery_capacity"], base.args.get("soc_max")
    print("PASS: accept gateway battery size arrives later")
    return 0


def test_accept_gateway_deferred_keeps_slots():
    """A status with no battery telemetry after a good configuration defers and clears nothing (Review Focus 5)."""
    base, gw, lines = _gateway_site(_two_aios())
    before = {key: copy.deepcopy(base.args.get(key)) for key in BINDING_SETTINGS | {"inverter_type", "num_inverters"}}
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True)
    _hub_unit(status, "CE987654321", primary=True)
    gw._last_status = status
    gw.automatic_config()
    gw.refresh_discovery()
    assert not gw._auto_configured
    after = {key: base.args.get(key) for key in before}
    assert after == before, [key for key in before if after[key] != before[key]]
    print("PASS: accept gateway deferred keeps slots")
    return 0


def test_accept_gateway_new_inverter_keeps_existing_slots():
    """A new AIO whose serial sorts first takes the next free slot; the existing one keeps slot 0, and the checker is quiet."""
    status = _hub_status()
    _hub_unit(status, "CE500000002", primary=True, battery=True)
    base, gw, lines = _gateway_site(status)
    status = _hub_status()
    _hub_unit(status, "CE500000002", primary=True, battery=True)
    _hub_unit(status, "CE100000001", primary=True, battery=True)
    gw._last_status = status
    gw.automatic_config()
    assert base.args["charge_rate"] == ["number.predbat_gateway_000002_charge_rate", "number.predbat_gateway_000001_charge_rate"], base.args["charge_rate"]
    assert gw._slot_serials() == {0: "CE500000002", 1: "CE100000001"}, gw._slot_serials()
    assert not _checker_warnings(lines, "GatewayMQTT"), _checker_warnings(lines, "GatewayMQTT")
    print("PASS: accept gateway new inverter keeps existing slots")
    return 0


def test_accept_gateway_charger_only_report_then_inverters_no_warning():
    """An EV charger reported while the first status defers, then the inverters: no "reported no inverter" warning (the report is filed before the opt-in)."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True)
    ev = status.ev_chargers.add()
    ev.connected = True
    ev.charge_point_id = "CP1"
    base, gw, lines = _gateway_site(status)
    gw.refresh_discovery()  # run() files the charger-only report after the deferred cycle
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    ev = status.ev_chargers.add()
    ev.connected = True
    ev.charge_point_id = "CP1"
    gw._last_status = status
    gw.automatic_config()
    assert not [line for line in lines if "reported no inverter" in line], [line for line in lines if "reported no inverter" in line]
    assert base.args["charge_rate"] == ["number.predbat_gateway_456789_charge_rate"], base.args.get("charge_rate")
    print("PASS: accept gateway charger-only report then inverters, no warning")
    return 0


def test_accept_gateway_ems_beats_gecloud_ems():
    """The hub and GE Cloud both report the same EMS: the hub drives it, as the local source."""
    pb = _hub_pb()
    status = _hub_status("pbgw_ems")
    ems = _hub_unit(status, "EM00000001", kind=pb.INVERTER_TYPE_GIVENERGY_EMS, primary=True)
    ems.ems.num_inverters = 2
    _hub_unit(status, "CE00000002", battery=True)
    _hub_unit(status, "CE00000003", battery=True)
    base, gw, lines = _gateway_site(status, records={"gecloud": [_ge_record("EM00000001", composition="ems", serials=["CE00000002", "CE00000003"])]})
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["num_inverters"] == 1 and base.args["inverter_type"] == ["GWMQTT"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert [entry["device_id"] for entry in base.components.coordinator.standby_records("gecloud")] == ["gecloud:EM00000001"]
    print("PASS: accept gateway EMS beats GE Cloud's EMS")
    return 0


def test_accept_gateway_gateway_beats_gecloud_gateway():
    """The hub and GE Cloud both report the same GivEnergy Gateway in front of two AIOs: the hub drives it."""
    pb = _hub_pb()
    status = _hub_status("pbgw_gateway")
    _hub_unit(status, "GW00000001", kind=pb.INVERTER_TYPE_GIVENERGY_GATEWAY, primary=True)
    _hub_unit(status, "CE00000002", primary=True, battery=True)
    _hub_unit(status, "CE00000003", primary=True, battery=True)
    base, gw, lines = _gateway_site(status, records={"gecloud": [_ge_record("GW00000001", composition="gateway", serials=["CE00000002", "CE00000003"])]})
    _assert_hub_matches_legacy(base, gw, lines)
    assert base.args["inverter_type"] == ["GWMQTT"], base.args.get("inverter_type")
    assert [entry["device_id"] for entry in base.components.coordinator.standby_records("gecloud")] == ["gecloud:GW00000001"]
    print("PASS: accept gateway Gateway beats GE Cloud's Gateway")
    return 0


def test_accept_gecloud_ems_beats_gateway_aios():
    """GE Cloud reports the EMS and the hub only the AIOs behind it: GE Cloud's EMS drives them, the hub's records wait, and its checker is quiet."""
    status = _hub_status()
    _hub_unit(status, "CE00000002", primary=True, battery=True)
    _hub_unit(status, "CE00000003", primary=True, battery=True)
    base, gw, lines = _gateway_site(status, records={"gecloud": [_ge_record("EM00000001", composition="ems", serials=["CE00000002", "CE00000003"])]})
    assert base.args["inverter_type"] == ["GEC"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert sorted(entry["device_id"] for entry in base.components.coordinator.standby_records("gateway")) == ["gateway:CE00000002", "gateway:CE00000003"]
    assert not _checker_warnings(lines, "GatewayMQTT"), _checker_warnings(lines, "GatewayMQTT")
    print("PASS: accept GE Cloud EMS beats the hub's AIOs")
    return 0


def test_accept_gateway_ems_leaves_another_brand_to_its_own_source():
    """A hub reading a GivEnergy EMS and a Solis inverter: Solis Cloud's record for the Solis inverter is not taken for one behind the EMS."""
    pb = _hub_pb()
    status = _hub_status("pbgw_ems_mixed")
    ems = _hub_unit(status, "EM00000001", kind=pb.INVERTER_TYPE_GIVENERGY_EMS, primary=True)
    ems.ems.num_inverters = 1
    _hub_unit(status, "CE00000002", battery=True)
    _hub_unit(status, "SO00000009", kind=pb.INVERTER_TYPE_SOLIS_HYBRID, battery=True)
    solis = _record("SO00000009", inverter_type="SolisCloud")
    solis["device_id"] = "solis:SO00000009"
    solis["connection"] = "cloud"
    base, gw, lines = _gateway_site(status, records={"solis": [solis]})
    coordinator = base.components.coordinator
    assert coordinator.standby_records("solis") == [], coordinator.standby_records("solis")
    assert sorted(base.args["inverter_type"]) == ["GWMQTT", "SolisCloud"], base.args.get("inverter_type")
    print("PASS: accept gateway EMS leaves another brand to its own source")
    return 0


def test_accept_gateway_after_fox_checker_quiet():
    """Fox Cloud (which sorts first) and the hub drive different inverters: battery_temperature_history comes from Fox's slot 0, and the hub's checker is quiet."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    entities = dict(_entities("FX0000001"))
    entities["battery_temperature_history"] = _ro("sensor.predbat_fox_fx0000001_battemperature")
    fox = _record("FX0000001", entities=entities, inverter_type="FoxCloud")
    fox["device_id"] = "fox:FX0000001"
    fox["connection"] = "cloud"
    base, gw, lines = _gateway_site(status, records={"fox": [fox]})
    assert base.args["battery_temperature_history"] == "sensor.predbat_fox_fx0000001_battemperature", base.args.get("battery_temperature_history")
    assert base.args["inverter_type"] == ["FoxCloud", "GWMQTT"], base.args.get("inverter_type")
    assert not _checker_warnings(lines, "GatewayMQTT"), _checker_warnings(lines, "GatewayMQTT")
    print("PASS: accept gateway after Fox, checker quiet")
    return 0


def test_accept_gateway_display_only():
    """A display-only hub configures nothing and does not opt in."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    base, gw, lines = _gateway_site(status, gateway_display_only=True)
    assert "gateway" not in base.components.coordinator.automatic
    assert "charge_rate" not in base.args and "inverter_type" not in base.args
    print("PASS: accept gateway display only")
    return 0


def test_accept_gateway_user_override_wins():
    """apps.yaml values win for a per-inverter and a site setting: kept, Info lines, no warning (spec D1, D3)."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    apps_yaml = {"inverter_limit": ["sensor.mine"], "battery_temperature_history": "sensor.mine_temp"}
    base, gw, lines = _gateway_site(status, apps_yaml=apps_yaml)
    _assert_hub_matches_legacy(base, gw, lines, differences=("inverter_limit", "battery_temperature_history"))
    assert base.args["inverter_limit"] == ["sensor.mine"], base.args["inverter_limit"]
    assert base.args["battery_temperature_history"] == "sensor.mine_temp", base.args["battery_temperature_history"]
    info = [line for line in lines if line.startswith("Info: GatewayMQTT: discovery differs")]
    assert any("inverter_limit" in line for line in info) and any("battery_temperature_history" in line for line in info), info
    print("PASS: accept gateway user override wins")
    return 0


def _local_record(source, serial):
    """Another integration's local, direct record for serial."""
    record = _record(serial)
    record["device_id"] = "{}:{}".format(source, serial)
    record["connection"] = "local"
    return record


def test_accept_gateway_beats_givtcp_same_serial():
    """The hub and GivTCP report the same AIO, both local: the hub drives it and GivTCP's record is on standby (spec D7)."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    base, gw, lines = _gateway_site(status, records={"givtcp": [_local_record("givtcp", "CE123456789")]})
    _assert_hub_matches_legacy(base, gw, lines)
    standby = base.components.coordinator.standby_records("givtcp")
    assert [entry["device_id"] for entry in standby] == ["givtcp:CE123456789"], standby
    assert base.args["num_inverters"] == 1
    print("PASS: accept gateway beats GivTCP for the same serial")
    return 0


def test_accept_gateway_beats_gecloud_same_serial():
    """The hub (local) and GE Cloud report the same AIO: the hub drives it."""
    status = _hub_status()
    _hub_unit(status, "CE123456789", primary=True, battery=True)
    base, gw, lines = _gateway_site(status, records={"gecloud": [_ge_record("CE123456789")]})
    _assert_hub_matches_legacy(base, gw, lines)
    standby = base.components.coordinator.standby_records("gecloud")
    assert [entry["device_id"] for entry in standby] == ["gecloud:CE123456789"], standby
    print("PASS: accept gateway beats GE Cloud for the same serial")
    return 0


def test_fixed_battery_routes():
    """Exercise real discovery plus mock transports, without a broker or a running service."""
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from gecloud import GECloudDirect

    status = _hub_status()
    common, local, remote = "CE00000002", "CE00000003", "CE00000004"
    for serial in (common, local):
        _hub_unit(status, serial, primary=True, battery=True)
    cloud = [_ge_record(s, composition="direct") for s in (common, remote)]
    config = {"gateway_device_id": status.device_id, "ge_cloud_direct": True, "ge_cloud_data": True, "ge_cloud_automatic": True}
    inventory = {"version": 1, "device_id": status.device_id, "local": [common, local], "cloud": [common, remote]}
    config["battery_routes"] = inventory

    def resets(gw):
        """Run the startup reset path and return the serials the broker would see."""
        gw._mqtt_connected = gw._gateway_online = True
        gw._last_telemetry_time = gw.monotonic()
        gw._inverter_reset_done = set()
        gw._publish_raw = AsyncMock(return_value=True)
        gw._next_command_id = lambda: "test"
        gw.topic_command = "test/hub/command"
        asyncio.run(gw._check_inverter_resets())
        return [json.loads(c.args[1])["serial"] for c in gw._publish_raw.await_args_list]

    ems = _ge_record("EM00000001", composition="ems", serials=[common, local])
    base, gw, _ = _gateway_site(status, config, {"gecloud": [ems]})
    assert resets(gw) == [], "standby Hub reset a child of the Cloud controller"
    assert base.args["ge_cloud_direct"] and not base.args["ge_cloud_data"]

    from battery_routes import allow_plan, allow_publish, can_write, hub_message_allowed

    # No slot fallback for an all-Cloud choice, even on the same two devices.
    route = dict(inventory, cloud=[common, local], writers={common: "gecloud", local: "gecloud"})
    both = [_ge_record(s, composition="direct") for s in (common, local)]
    base, gw, _ = _gateway_site(status, dict(config, battery_routes=route), {"gecloud": both}, gateway_device_id=status.device_id)
    assert gw._slot_serials() == {} and resets(gw) == []
    assert not hub_message_allowed(gw, "set_read_only", {"enable": False})
    assert can_write(SimpleNamespace(base=base), "gecloud", common)

    for preferred in (None, "gateway", "gecloud"):
        writers = {common: preferred or "gateway", remote: "gecloud", local: "gateway"}
        config["battery_routes"] = dict(inventory, writers=writers) if preferred else inventory
        base, gw, _ = _gateway_site(status, config, gateway_device_id=status.device_id)
        assert not can_write(gw, "gateway", local)
        ge = _AutoGECloud(base)
        base.components.register("gecloud", ge)
        devices = {"ems": None, "gateway": None, "battery": inventory["cloud"], "pv": [], "battery_meters": {}}
        _install(ge, devices, {s: {} for s in inventory["cloud"]}, {}, None)
        asyncio.run(ge.async_automatic_config(ge.devices_dict))
        ge.refresh_discovery()
        base.components.coordinator.configure()
        expected = {s for s, source in writers.items() if source == "gateway"}
        assert set(resets(gw)) == expected
        assert set(gw._slot_serials().values()) == expected
        assert not allow_plan(gw)
        assert not hub_message_allowed(gw, "set_commanded_serials", {"serials": [remote]})
        assert hub_message_allowed(gw, "set_commanded_serials", {"serials": sorted(expected)})
        for serial, source in writers.items():
            assert can_write(gw, "gateway", serial) == (source == "gateway")
            assert can_write(ge, "gecloud", serial) == (source == "gecloud")
        assert len(base.components.coordinator.bindings["inverters"]) == 3
        assert asyncio.run(GECloudDirect.async_write_inverter_setting(ge, local, 56, 1)) is None
        ge.pending_writes = {s: [] for s in inventory["cloud"]}
        ge.async_get_inverter_data = AsyncMock(return_value={"value": 1})
        for serial in (common, local, remote):
            result = asyncio.run(GECloudDirect.async_write_inverter_setting(ge, serial, 56, 1))
            assert result == (None if serial in expected else {"value": 1})
        assert [c.args[1] for c in ge.async_get_inverter_data.await_args_list] == [s for s in (common, local, remote) if s not in expected]
        gw._publish_raw.reset_mock()
        for serial in (common, remote, local):
            assert asyncio.run(gw.publish_command("set_charge_rate", serial=serial, power_w=100)) == (serial in expected)
        assert {json.loads(c.args[1])["serial"] for c in gw._publish_raw.await_args_list} == expected
        queued = json.dumps({"command": "inverter_reset", "serial": local})
        assert allow_publish(gw, gw.topic_command, queued)
        base.components.coordinator.report("gecloud", {"automatic": True, "inverters": []})
        assert not allow_publish(gw, gw.topic_command, queued)
        assert not can_write(ge, "gecloud", remote)

    # Hub reports first. An absent Cloud report cannot promote its standby.
    base, gw, _ = _gateway_site(status, config, gateway_device_id=status.device_id)
    assert resets(gw) == []
    assert not hub_message_allowed(gw, "set_read_only", {"enable": False})
    base.components.coordinator.allow_automatic("gecloud")
    base.components.coordinator.report("gecloud", {"automatic": True, "inverters": cloud})
    assert resets(gw) == [local]
    _check_mixed_startup_rejections(base, gw, local, remote)
    gw.gateway_device_id = "other"
    assert resets(gw) == []
    gw.gateway_device_id = status.device_id
    ge = SimpleNamespace(base=base)
    from battery_routes import assignments

    assert not assignments(dict(config, ge_cloud_automatic=False))
    assert not assignments(dict(config, battery_routes=dict(inventory, local=["bad"])))
    assert not assignments(dict(config, ge_cloud_inverter_control=False))
    assert not assignments(dict(config, gateway_display_only=True))
    assert not assignments(dict(config, battery_routes=dict(inventory, local=[common, "AB00000002"])))
    for bad in (None, {}, dict(inventory, device_id="other"), dict(inventory, local=[local, local]), dict(inventory, writers={common: "gateway"}), dict(inventory, writers=dict(writers, **{remote: "gateway"}))):
        base.args_from_apps_yaml["battery_routes"] = bad
        assert resets(gw) == []
        assert not can_write(ge, "gecloud", remote)
    return 0


def _check_mixed_startup_rejections(base, gw, local, remote):
    """A change in the observed fleet must not allow either side to take over."""
    from battery_routes import allow_publish, can_write, hub_message_allowed
    from unittest.mock import patch

    coordinator = base.components.coordinator
    assert can_write(gw, "gateway", local) and can_write(gw, "gecloud", remote)
    assert not hub_message_allowed(gw, "set_commanded_serials", {"serials": []})
    assert not allow_publish(gw, gw.topic_command, "{")
    gw.topic_schedule = "test/hub/plan"
    assert not allow_publish(gw, gw.topic_schedule, "{}")
    assert allow_publish(gw, "test/hub/display", "{}")
    assert hub_message_allowed(gw, "ev", {})
    with patch.object(gw, "gateway_display_only", True):
        assert not can_write(gw, "gateway", local)
        assert hub_message_allowed(gw, "set_read_only", {"enable": True})
    with patch.dict(coordinator.reports["gecloud"], automatic=False):
        assert not can_write(gw, "gateway", local)
    for source, change in (("gateway", {"info": {"vendor": "other"}}), ("gecloud", {"composition": "ems"}),
                           ("gecloud", {"device_id": "gecloud:unknown"}), ("gecloud", {"inverter_type": "other"})):
        with patch.dict(coordinator.reports[source]["inverters"][0], change):
            assert not can_write(gw, "gateway", local)
            assert not can_write(gw, "gecloud", remote)
    report = coordinator.reports["gecloud"]
    with patch.dict(report, inverters=[*report["inverters"], {"inverter_type": None}]):
        assert can_write(gw, "gateway", local), "solar sensors must not count as batteries"
    slot = next(row for row in coordinator.bindings["inverters"] if local.casefold() in row["serials"])
    for change in ({"origin": "manual"}, {"device_id": "gateway:unknown"}, {"source": "gecloud", "device_id": "gecloud:" + local}):
        with patch.dict(slot, change):
            assert not can_write(gw, "gateway", local)
            assert not can_write(gw, "gecloud", remote)
    with patch.dict(base.args_from_apps_yaml, clear=True):
        assert hub_message_allowed(gw, "set_commanded_serials", {"serials": []})


def test_discovery_automatic_all(my_predbat=None):
    """Run every automatic configuration test, returning the number of failures."""
    failures = 0
    failures += test_fixed_battery_routes()
    failures += test_configures_on_report()
    failures += test_standby_info_logged_once()
    failures += test_standby_records_exposed()
    failures += test_standby_ems_line()
    failures += test_not_opted_in_is_not_configured()
    failures += test_unchanged_report_writes_nothing()
    failures += test_second_device_leaves_first_alone()
    failures += test_unreported_source_left_out()
    failures += test_configure_fills_in_on_second_report()
    failures += test_late_inverter_keeps_a_resolved_pattern()
    failures += test_checker_called_only_on_change()
    failures += test_checker_failure_is_logged()
    failures += test_unconverted_component_warns()
    failures += test_late_unconverted_component_warns()
    failures += test_modules_import_standalone()
    failures += test_unconverted_without_automatic_is_quiet()
    failures += test_stop_keeps_slots()
    failures += test_configure_never_raises()
    failures += test_configure_failure_rolls_back_partial_writes()
    failures += test_configure_is_serialised()
    failures += test_catalogue_carries_slots()
    failures += test_takeover_and_hole_warnings_logged()
    failures += test_summed_lists_keep_resolved_patterns()
    failures += test_baseline_drops_unresolved_patterns()
    failures += test_baseline_expands_templates()
    failures += test_ge_cloud_serial_expanded_once()
    failures += test_release_compacts()
    failures += test_assemble_slots_follow_bindings()
    failures += test_allow_automatic_config_wrapper()
    failures += test_allow_automatic_rejects_fallback_user_settings()
    # The hybrid site rule
    failures += test_hybrid_one_false_turns_off()
    failures += test_hybrid_all_true_turns_on()
    failures += test_hybrid_nothing_known_untouched()
    failures += test_hybrid_ignores_pv_only()
    failures += test_hybrid_ignores_non_automatic_report()
    failures += test_hybrid_no_write_when_unchanged()
    failures += test_hybrid_write_not_repeated_while_pending()
    failures += test_hybrid_user_override_corrected()
    failures += test_hybrid_old_failure_keeps_newer_pending()
    failures += test_hybrid_runs_without_opt_in()
    failures += test_hybrid_never_raises()
    failures += test_hybrid_log_line()
    failures += test_hybrid_waits_for_ha_interface()
    failures += test_hybrid_scheduled_from_a_running_loop()
    failures += test_hybrid_lost_value_keeps_last_known()
    failures += test_hybrid_removed_device_forgotten()
    failures += test_hybrid_never_known_stays_unknown()
    failures += test_hybrid_override_single_holds()
    failures += test_hybrid_override_list_discovered_slot()
    failures += test_hybrid_override_list_manual_slot()
    failures += test_hybrid_override_none_entries_leave_records()
    failures += test_hybrid_override_not_the_switch(my_predbat)
    failures += test_hybrid_override_malformed_ignored()
    failures += test_inverter_records_copy()
    # Acceptance: discovery against the old automatic configuration
    failures += test_accept_single()
    failures += test_accept_two_inverters()
    failures += test_accept_mixed_registers()
    failures += test_accept_pv_only_split_off()
    failures += test_accept_pv_only_split_on()
    failures += test_accept_ct_shared_detected()
    failures += test_accept_ct_separate_detected()
    failures += test_accept_ct_shared_override()
    failures += test_accept_ct_split_override()
    failures += test_accept_gateway()
    failures += test_accept_ems()
    failures += test_accept_opt_outs()
    failures += test_accept_single_kept_values_two_batteries()
    failures += test_accept_manual_plus_discovered()
    failures += test_accept_template_takeover()
    failures += test_accept_gecloud_keeps_hand_set_settings_it_does_not_bind()
    failures += test_accept_gecloud_template_controls_the_device_lacks_are_cleared()
    failures += test_gecloud_reset_settings_are_what_the_old_configuration_wrote()
    failures += test_accept_template_gateway()
    failures += test_accept_template_short_gateway()
    failures += test_accept_template_unexpanded()
    failures += test_accept_user_invert_replaced_warns()
    failures += test_accept_givtcp_rest_manual()
    failures += test_accept_givtcp_template_rest_only()
    failures += test_accept_givtcp_two_endpoints()
    failures += test_accept_givtcp_whole_house_totals()
    failures += test_accept_givtcp_and_gecloud_direct()
    failures += test_accept_givtcp_automatic_off()
    failures += test_accept_givtcp_power_ignore()
    failures += test_accept_givtcp_user_load_today()
    failures += test_accept_gecloud_ems_keeps_givtcp_standby()
    failures += test_accept_gateway_two_aios_local_wins()
    failures += test_accept_gateway_beats_aio_endpoint()
    failures += test_accept_gateway_one_aio_uses_aio()
    failures += test_accept_gateway_one_aio_no_endpoint()
    failures += test_accept_givtcp_template_after_gecloud()
    failures += test_accept_gateway_before_aios_have_charged()
    failures += test_accept_givtcp_with_real_gecloud_checkers_quiet()
    failures += test_accept_real_gateway_capture()
    failures += test_accept_givtcp_keeps_user_values_the_inverter_cannot_bind()
    failures += test_accept_givtcp_keeps_hand_set_settings_it_does_not_bind()
    failures += test_accept_givtcp_native_entities_beat_template_values()
    failures += test_accept_battery_removed()
    failures += test_accept_run_loop_incremental()
    failures += test_accept_fox_one_battery_with_pv()
    failures += test_accept_fox_two_batteries()
    failures += test_accept_fox_battery_plus_pv_only()
    failures += test_accept_fox_battery_with_pv_and_ct2()
    failures += test_accept_fox_ct2_only()
    failures += test_accept_fox_ignore_pv()
    failures += test_accept_fox_nothing_qualifies()
    failures += test_accept_fox_manual_slot_taken_over()
    failures += test_accept_fox_pv_only_with_gecloud_battery()
    failures += test_accept_fox_ct2_with_a_fox_pv_inverter()
    failures += test_accept_fox_leftover_modbus_slot_warns()
    failures += test_accept_fox_pv_only_beside_a_hand_configured_battery()
    failures += test_accept_fox_solar_beside_gecloud_battery()
    failures += test_accept_fox_solar_beside_givtcp_battery()
    failures += test_accept_fox_keeps_hand_set_settings_it_does_not_bind()
    failures += test_accept_solis_one_battery()
    failures += test_accept_solis_two_batteries()
    failures += test_accept_solis_battery_plus_pv_only()
    failures += test_accept_solis_parallel_folded()
    failures += test_accept_solis_pv_load_ignore()
    failures += test_accept_solis_user_charge_cap()
    failures += test_accept_solis_details_unread_then_read()
    failures += test_accept_solis_leftover_modbus_slot()
    failures += test_accept_solis_no_battery()
    failures += test_accept_solis_parallel_slave_read_after_master()
    failures += test_accept_solis_parallel_slave_waits_for_its_master()
    failures += test_accept_solis_soh_missing_from_one_poll_keeps_the_slots()
    failures += test_accept_solis_no_battery_report_releases_the_slot()
    failures += test_accept_gateway_single_aio()
    failures += test_accept_gateway_two_aios_behind_gateway()
    failures += test_accept_gateway_ems()
    failures += test_accept_gateway_pv_only()
    failures += test_accept_gateway_pv_only_listed()
    failures += test_accept_gateway_pv_only_appears_later()
    failures += test_accept_gateway_shared_ct()
    failures += test_accept_gateway_integrate_power()
    failures += test_accept_gateway_listed_inverter_unread()
    failures += test_accept_gateway_battery_size_arrives_later()
    failures += test_accept_gateway_deferred_keeps_slots()
    failures += test_accept_gateway_new_inverter_keeps_existing_slots()
    failures += test_accept_gateway_charger_only_report_then_inverters_no_warning()
    failures += test_accept_gateway_ems_beats_gecloud_ems()
    failures += test_accept_gateway_gateway_beats_gecloud_gateway()
    failures += test_accept_gecloud_ems_beats_gateway_aios()
    failures += test_accept_gateway_ems_leaves_another_brand_to_its_own_source()
    failures += test_accept_gateway_after_fox_checker_quiet()
    failures += test_accept_gateway_display_only()
    failures += test_accept_gateway_user_override_wins()
    failures += test_accept_gateway_beats_givtcp_same_serial()
    failures += test_accept_gateway_beats_gecloud_same_serial()
    return failures
