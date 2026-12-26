# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt on

"""Tests for Components.initialize(): the lazy component imports and the "should we warn about a skipped component" heuristic."""

import inspect
import os
import subprocess
import sys
from unittest.mock import AsyncMock, patch

import components
from components import COMPONENT_LIST, Components, load_component_class
from component_base import ComponentBase
from mock_base import MockBase
from tests.test_infra import run_async, FakeComponentTask, FakeInverterComponent


def _skip_warnings(base):
    """Return the "Warn: Skipping ..." log lines recorded on a MockBase-backed run."""
    return [message for message in base.log_messages if message.startswith("Warn: Skipping")]


class LoggingMockBase(MockBase):
    """MockBase that also records every log message, like the other component test mocks."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.log_messages = []

    def log(self, message, quiet=True):
        """Record a log message instead of printing it."""
        self.log_messages.append(message)


def test_gecloud_data_no_warning_from_global_days_previous(my_predbat):
    """days_previous is a global load-forecasting setting nearly every installation sets.

    Its presence alone must not be treated as evidence the user tried to enable GE Cloud
    Data, or everyone who has never touched GE Cloud settings gets a spurious warning.
    """
    base = LoggingMockBase(days_previous=[7])
    components = Components(base)
    components.initialize(only="gecloud_data", phase=1)

    assert _skip_warnings(base) == [], f"Unexpected warning(s) for a base that never configured GE Cloud Data: {_skip_warnings(base)}"
    return False


def test_gecloud_data_warns_when_actually_misconfigured(my_predbat):
    """When the user genuinely starts configuring GE Cloud Data but leaves it incomplete, warn."""
    base = LoggingMockBase(days_previous=[7], ge_cloud_data=True)
    components = Components(base)
    components.initialize(only="gecloud_data", phase=1)

    warnings = _skip_warnings(base)
    assert len(warnings) == 1, f"Expected exactly one warning, got: {warnings}"
    assert "GivEnergy Cloud Data" in warnings[0]
    assert "ge_cloud_key" in warnings[0]
    return False


def test_gecloud_credentials_gate(my_predbat):
    """Both GivEnergy cloud components start from a Predbat.com partner connection with only a token hash.

    ge_cloud_key used to be "required", so an OAuth instance whose embedded access token had been dropped
    (ge_cloud_auth_method: oauth plus ge_cloud_token_hash, the shape a restart after expiry leaves) never
    constructed either component. Credentials are now a separate "credentials_or" gate: a key as before,
    or OAuth with a token hash. The enable switches still gate on their own - Direct's required_or over
    ge_cloud_direct/ge_cloud_evc_direct and Data's ge_cloud_data - and a token hash outside OAuth mode is
    not credentials. Runs the real Components.initialize() and the real component classes.
    """
    from gecloud import GECloudDirect, GECloudData

    partner = {"ge_cloud_auth_method": "oauth", "ge_cloud_token_hash": "hash-only", "ge_cloud_token_expires_at": "2099-01-01T00:00:00Z"}
    cases = [
        # (description, component, apps.yaml args, expected to start)
        ("direct: partner token hash only", "gecloud", {"ge_cloud_direct": True, **partner}, True),
        ("direct: EV charger only, partner token hash only", "gecloud", {"ge_cloud_evc_direct": True, **partner}, True),
        ("direct: existing key", "gecloud", {"ge_cloud_direct": True, "ge_cloud_key": "key"}, True),
        ("direct: OAuth with an embedded access token only", "gecloud", {"ge_cloud_direct": True, "ge_cloud_auth_method": "oauth", "ge_cloud_key": "token"}, True),
        ("direct: token hash without OAuth", "gecloud", {"ge_cloud_direct": True, "ge_cloud_token_hash": "hash-only"}, False),
        ("direct: empty partner credentials", "gecloud", {"ge_cloud_direct": True, "ge_cloud_auth_method": "oauth", "ge_cloud_key": "", "ge_cloud_token_hash": ""}, False),
        ("direct: switches off", "gecloud", dict(partner), False),
        ("direct: switches off with a key", "gecloud", {"ge_cloud_direct": False, "ge_cloud_evc_direct": False, "ge_cloud_key": "key"}, False),
        ("data: partner token hash only", "gecloud_data", {"ge_cloud_data": True, **partner}, True),
        ("data: existing key", "gecloud_data", {"ge_cloud_data": True, "ge_cloud_key": "key"}, True),
        ("data: token hash without OAuth", "gecloud_data", {"ge_cloud_data": True, "ge_cloud_auth_method": "api_key", "ge_cloud_token_hash": "hash-only"}, False),
        ("data: switch off", "gecloud_data", {"ge_cloud_data": False, **partner}, False),
    ]
    for description, name, args, should_start in cases:
        base = LoggingMockBase(days_previous=[7], **args)
        comps = Components(base)
        comps.initialize(only=name, phase=1)
        component = comps.components.get(name)
        assert comps.load_error(name) is None, f"{description}: failed to construct: {comps.load_error(name)}"
        if not should_start:
            assert component is None, f"{description}: must not start"
            continue
        assert isinstance(component, GECloudDirect if name == "gecloud" else GECloudData), f"{description}: did not start: {base.log_messages}"
        if args.get("ge_cloud_auth_method") == "oauth" and "ge_cloud_key" not in args:
            assert component.auth_method == "oauth" and component.access_token is None, f"{description}: OAuth state {component.auth_method!r}/{component.access_token!r}"
            assert component.token_hash == "hash-only", f"{description}: token hash {component.token_hash!r}"
            assert component._token_needs_refresh(), f"{description}: an expiry without an access token must be ignored"

    # A token hash outside OAuth mode names the missing credentials rather than starting
    base = LoggingMockBase(ge_cloud_direct=True, ge_cloud_token_hash="hash-only")
    Components(base).initialize(only="gecloud", phase=1)
    warnings = _skip_warnings(base)
    assert len(warnings) == 1 and "needs credentials: ge_cloud_key or ge_cloud_auth_method: oauth with ge_cloud_token_hash" in warnings[0], warnings

    # Opt-in: no other registry entry uses credentials_or
    assert sorted(name for name, info in COMPONENT_LIST.items() if info.get("credentials_or")) == ["gecloud", "gecloud_data"]
    return False


def test_every_component_class_imports(my_predbat):
    """Every registry entry's module imports cleanly and names a ComponentBase subclass.

    Component modules are only imported when their component is enabled (load_component_class()),
    so starting Predbat no longer compiles all of them - a syntax error in solis.py, a broken
    import in fox.py or a mistyped "class" path would otherwise first be seen by the one user who
    enables that component. This is the quick-suite check that imports every one of them.
    """
    failed = []
    for name, info in COMPONENT_LIST.items():
        try:
            cls = load_component_class(info)
        except Exception as e:
            print(f"ERROR: component '{name}' ({info['class']}) failed to import: {type(e).__name__}: {e}")
            failed.append(name)
            continue
        module_name, _, class_name = info["class"].rpartition(".")
        if not inspect.isclass(cls) or cls.__name__ != class_name or cls.__module__ != module_name:
            print(f"ERROR: component '{name}' path {info['class']} resolved to {cls!r}")
            failed.append(name)
        elif not issubclass(cls, ComponentBase):
            print(f"ERROR: component '{name}' class {info['class']} does not inherit ComponentBase")
            failed.append(name)
    if not failed:
        print(f"  All {len(COMPONENT_LIST)} component classes import")
    return bool(failed)


def test_importing_predbat_leaves_components_unloaded(my_predbat):
    """A bare `import predbat` must not pull in the lazily-registered component modules.

    The memory saving from load_component_class() only holds while nothing else imports those
    modules at startup, so this runs the import in a fresh interpreter (this process loaded
    everything long ago) and lists which registry modules arrived with it. ha, octopus and axle
    are imported by the core (predbat.py, fetch.py) and are expected; numpy is the one that
    matters most, load_ml_component being the only route to it.
    """
    modules = sorted({info["class"].rpartition(".")[0] for info in COMPONENT_LIST.values()})
    script = "import sys, predbat; print('LOADED:' + ' '.join(sorted(m for m in sys.modules if m in {!r} or m == 'numpy')))".format(modules)
    result = subprocess.run([sys.executable, "-c", script], cwd=os.path.dirname(os.path.abspath(components.__file__)), capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        print(f"ERROR: import predbat failed in a fresh interpreter:\n{result.stderr[-2000:]}")
        return True
    loaded = set()
    for line in result.stdout.splitlines():
        if line.startswith("LOADED:"):
            loaded = set(line[len("LOADED:") :].split())
    expected = {"ha", "octopus", "axle"}
    unexpected = loaded - expected
    if unexpected:
        print(f"ERROR: importing predbat also imported {sorted(unexpected)}; something outside the registry imports them at startup (add to the expected set here only if that is intended)")
        return True
    print(f"  import predbat loaded only the expected component modules {sorted(loaded)}")
    return False


def _load_errors(base):
    """Return the "Error: Cannot initialise ..." log lines recorded on a MockBase-backed run."""
    return [message for message in base.log_messages if message.startswith("Error: Cannot initialise")]


def _with_import_module(replacement, run):
    """Run a callable with components.importlib.import_module swapped for a stand-in."""
    original = components.importlib.import_module
    components.importlib.import_module = replacement
    try:
        return run()
    finally:
        components.importlib.import_module = original


def test_import_failure_is_an_error_not_disabled(my_predbat):
    """A component whose module will not import is left inactive and reported as an error, without stopping Predbat.

    Forces importlib.import_module to raise ImportError (what gateway.py does without protobuf)
    and initialises the storage component through the registry. That used to be caught at
    import time by leaving the entry out of COMPONENT_LIST, which made a configured component
    silently vanish; now the failure is recorded so the status page can show it.
    """
    base = LoggingMockBase()
    comps = Components(base)

    def _missing(_name):
        """Stand-in for importlib.import_module on an install without the package."""
        raise ImportError("No module named 'google.protobuf'")

    _with_import_module(_missing, lambda: comps.initialize(only="storage", phase=0))

    assert comps.components.get("storage") is None, "the component must be left uninitialised"
    assert not comps.is_active("storage"), "a component that never loaded is not active"
    assert comps.is_alive("storage"), "and must not count as a dead process for is_all_alive()"
    assert "google.protobuf" in (comps.load_error("storage") or ""), comps.load_error("storage")
    assert comps.load_error("ha") is None, "only the failed component carries an error"
    errors = _load_errors(base)
    assert len(errors) == 1, f"Expected exactly one error, got: {errors}"
    assert "Storage interface" in errors[0] and "google.protobuf" in errors[0], errors[0]
    assert not _skip_warnings(base), "a load failure is an error, not a configuration skip"
    assert not any("Traceback" in message for message in base.log_messages), "a missing package needs no traceback"

    # A re-initialise that succeeds clears the error, as a restart from the status page would
    comps.initialize(only="storage", phase=0)
    assert comps.components.get("storage") is not None, "the real storage component constructs"
    assert comps.load_error("storage") is None, "the error is cleared once the component loads"
    return False


def test_broken_component_does_not_take_the_others_down(my_predbat):
    """An exception from one component's constructor is contained: it is recorded and the rest of the phase still initialises."""

    class _Stub(ComponentBase):
        """A component that constructs."""

        def initialize(self, **kwargs):
            """Nothing to set up."""

    class _Broken(ComponentBase):
        """A component whose constructor blows up."""

        def initialize(self, **kwargs):
            """Fail the way a bug in a component's own initialise() would."""
            raise RuntimeError("boom")

    class _FakeModule:
        """Answers any class name with the stub, except the one under test."""

        def __getattr__(self, name):
            return _Broken if name == "StorageComponent" else _Stub

    base = LoggingMockBase()
    comps = Components(base)
    _with_import_module(lambda _name: _FakeModule(), lambda: comps.initialize(phase=0))

    assert comps.components.get("storage") is None, "the broken component is left uninitialised"
    assert comps.load_error("storage") == "boom", comps.load_error("storage")
    for name in ("ha", "ha_history", "web"):
        assert isinstance(comps.components.get(name), _Stub), f"{name} must still initialise after storage failed"
        assert comps.load_error(name) is None
    errors = _load_errors(base)
    assert len(errors) == 1 and "Storage interface" in errors[0] and "boom" in errors[0], errors
    assert any("Traceback" in message and "boom" in message for message in base.log_messages), "a crash in a component's own code is logged with its traceback"
    return False


def test_load_error_is_reported_as_a_component_error(my_predbat):
    """record_final_run_status() reports a component that failed to load as an error, not as disabled.

    Runs the real reporting against a Components instance where one entry carries a load error,
    and checks the health sensor and the recorded run status, since that is what a user sees.
    """
    original_components = my_predbat.components
    original_had_errors = my_predbat.had_errors
    original_run_state = my_predbat.status_run_state
    base = LoggingMockBase()
    comps = Components(base)
    comps.initialize(only="storage", phase=0)
    comps.components["storage"] = None
    comps.component_errors["storage"] = "No module named 'google.protobuf'"
    my_predbat.components = comps
    my_predbat.had_errors = False
    try:
        my_predbat.record_final_run_status("Idle", "")
        healthy = my_predbat.dashboard_values.get("binary_sensor.predbat_components_healthy", {})
        assert healthy.get("state") == "off", healthy
        attributes = healthy.get("attributes", {})
        assert attributes.get("components", {}).get("storage") == "error", attributes
        assert attributes.get("error_count") == 1, attributes
        status = my_predbat.dashboard_values.get("predbat.status", {})
        assert "component errors: Storage" in status.get("state", ""), status
    finally:
        my_predbat.components = original_components
        my_predbat.had_errors = original_had_errors
        my_predbat.status_run_state = original_run_state
    return False


def test_registry_bool_default_survives_an_empty_apps_yaml_value(my_predbat):
    """A registry default must reach the component when the apps.yaml key is absent OR present but empty.

    This is the layer a default flip actually changes for users, and it was not covered: the existing
    teslemetry tests feed the registry constant straight into initialize(), which cannot see a
    resolution bug. A bare "teslemetry_tbc_control:" in apps.yaml is a YAML null, and get_arg's bool
    branch only coerces strings - unlike its int and float branches it has no None fallback - so the
    null reached the component as tbc_control=None, falsy, and the documented "on by default" silently
    did not apply with nothing logged (GH#5186). An explicit False must still be honoured, and an arg
    with no declared default must still resolve to None, which is how "not set" is signalled.
    """

    class _Recording(ComponentBase):
        """Records the kwargs the registry resolved, standing in for the real component class."""

        def initialize(self, **kwargs):
            """Keep the resolved arguments for the assertions."""
            self.resolved = kwargs

    class _FakeModule:
        """Answers any class name with the recording stub."""

        def __getattr__(self, name):
            return _Recording

    def _resolve(args):
        """Initialise the teslemetry entry with these apps.yaml args and return the resolved kwargs."""
        base = LoggingMockBase()
        base.args.update(args)
        comps = Components(base)
        _with_import_module(lambda _name: _FakeModule(), lambda: comps.initialize(only="teslemetry", phase=1))
        component = comps.components.get("teslemetry")
        assert component is not None, f"teslemetry must initialise for args {args}: {comps.load_error('teslemetry')}"
        return component.resolved

    registry_default = COMPONENT_LIST["teslemetry"]["args"]["tbc_control"]["default"]
    assert registry_default is True, "this test is pinning the on-by-default resolution (GH#5186)"

    absent = _resolve({"teslemetry_key": "token"})
    assert absent["tbc_control"] is True, f"an unset key must take the registry default: {absent['tbc_control']!r}"

    empty = _resolve({"teslemetry_key": "token", "teslemetry_tbc_control": None})
    assert empty["tbc_control"] is True, f"an empty (YAML null) key is not a setting, so the default stands: {empty['tbc_control']!r}"

    opted_out = _resolve({"teslemetry_key": "token", "teslemetry_tbc_control": False})
    assert opted_out["tbc_control"] is False, f"an explicit False must still opt out: {opted_out['tbc_control']!r}"

    # An arg the registry gives no default keeps resolving to None rather than being invented.
    assert absent.get("token_expires_at") is None, absent.get("token_expires_at")
    return False


def test_registry_align_minute_reaches_the_component(my_predbat):
    """The registry's "align_minute" is what puts a component's loop on the minute boundary.

    It is a registry property rather than something each class sets, so the registry alone says which
    components run aligned. Only the inverters whose run() times a window's edges ask for it (Teslemetry,
    SolaX, Sigenergy): aligning every component would have them all hit their APIs, and the machine, in
    the same second.
    """

    class _Stub(ComponentBase):
        """Stands in for every component class."""

        def initialize(self, **kwargs):
            """Nothing to set up."""

    class _FakeModule:
        """Answers any class name with the stub."""

        def __getattr__(self, name):
            return _Stub

    base = LoggingMockBase()
    base.args.update({"teslemetry_key": "token"})
    comps = Components(base)
    _with_import_module(lambda _name: _FakeModule(), lambda: comps.initialize(only="teslemetry", phase=1))
    _with_import_module(lambda _name: _FakeModule(), lambda: comps.initialize(only="storage", phase=0))

    assert COMPONENT_LIST["teslemetry"].get("align_minute") is True, "Teslemetry's signal-tariff edges need the minute-aligned loop"
    assert COMPONENT_LIST["solax"].get("align_minute") is True, "SolaX's remote-control windows start and end on our loop"
    assert COMPONENT_LIST["sigenergy"].get("align_minute") is True, "Sigenergy's VPP commands start on our loop"
    assert comps.components["teslemetry"].align_minute is True, "the registry flag must reach the component"
    assert comps.components["storage"].align_minute is False, "an entry without the flag keeps the free-running loop"
    aligned = sorted(name for name, info in COMPONENT_LIST.items() if info.get("align_minute"))
    assert aligned == ["sigenergy", "solax", "teslemetry"], "aligning a component spends machine headroom - add it here deliberately: {}".format(aligned)
    return False


def test_inverter_source_local_hint(my_predbat):
    """inverter_source_local_hint() gives a hint only when every active inverter source has one (#6496).

    It decides whether the "returned no data" warning says what to check on a local source, or asks
    for the cloud credentials, which a GivTCP REST install does not have.
    """
    base = LoggingMockBase()
    comps = Components(base)
    assert comps.inverter_source_local_hint() is None, "no active source must keep the usual wording"
    comps.components["givtcp"] = FakeInverterComponent(api_started=True, updated_recently=True)
    comps.component_tasks["givtcp"] = FakeComponentTask()
    assert comps.inverter_source_local_hint() == COMPONENT_LIST["givtcp"]["inverter_hint"], "GivTCP REST alone is a local source"
    # A non-inverter component alongside must not change the answer.
    comps.components["storage"] = FakeInverterComponent()
    comps.component_tasks["storage"] = FakeComponentTask()
    assert comps.inverter_source_local_hint() == COMPONENT_LIST["givtcp"]["inverter_hint"], "a non-inverter component is not a source"
    # GE Cloud used only for an EV charger is not an inverter source either
    comps.components["gecloud"] = FakeInverterComponent(api_started=True, updated_recently=True)
    comps.components["gecloud"].inverter_source = False
    comps.component_tasks["gecloud"] = FakeComponentTask()
    assert comps.inverter_source_local_hint() == COMPONENT_LIST["givtcp"]["inverter_hint"], "an EV-charger-only GE Cloud is not an inverter source"
    comps.components["gecloud"].inverter_source = True
    assert comps.inverter_source_local_hint() is None, "a cloud source alongside means not all local"
    # Before the coordinator's first automatic pass (bindings None) each inverter gets the fleet-wide answer
    assert comps.coordinator.bindings is None
    assert comps.inverter_source_local_hint(0) is None, "with no bindings inverter 0 falls back to the fleet-wide answer"
    assert sorted(comps.inverter_source_names(0)) == sorted([COMPONENT_LIST["givtcp"]["name"], COMPONENT_LIST["gecloud"]["name"]]), "with no bindings every active source is named"
    # A mixed fleet: discovery bound slot 0 to GivTCP REST and slot 1 to GE Cloud, so each inverter is judged by its own source
    comps.coordinator.bindings = {
        "inverters": [
            {"slot": 0, "origin": "discovered", "source": "givtcp", "settings": {}},
            {"slot": 1, "origin": "discovered", "source": "gecloud", "settings": {}},
            {"slot": 2, "origin": "manual", "source": None, "settings": {}},
        ]
    }
    assert comps.inverter_source_local_hint(0) == COMPONENT_LIST["givtcp"]["inverter_hint"], "inverter 0 is bound to GivTCP REST, a local source"
    assert comps.inverter_source_names(0) == [COMPONENT_LIST["givtcp"]["name"]], "inverter 0 names only its own source"
    assert comps.inverter_source_local_hint(1) is None, "inverter 1 is bound to GE Cloud, which has credentials to check"
    assert comps.inverter_source_names(1) == [COMPONENT_LIST["gecloud"]["name"]], "inverter 1 names only its own source"
    # A hand-configured slot, a slot past the bindings and the fleet-wide call keep the fleet-wide answer
    for inverter_id in (2, 3, None):
        assert comps.inverter_source_local_hint(inverter_id) is None, "slot {} has no bound source, so the fleet-wide answer stands".format(inverter_id)
        assert len(comps.inverter_source_names(inverter_id)) == 2, "slot {} has no bound source, so every active source is named".format(inverter_id)
    comps.coordinator.bindings = None
    local = sorted(name for name, info in COMPONENT_LIST.items() if info.get("inverter_hint"))
    # Only local sources may carry a hint: a hinted cloud component would take "check the credentials" from its users
    local_sources = {"dummy_inverter", "gateway", "givtcp"}
    assert set(local) <= local_sources, "only local inverter sources carry their own hint: {}".format(local)
    # A gateway-only fleet gets the gateway's hint, not the credentials sentence
    comps.components = {"gateway": FakeInverterComponent(api_started=True, updated_recently=True)}
    comps.component_tasks = {"gateway": FakeComponentTask()}
    assert comps.inverter_source_local_hint() == COMPONENT_LIST["gateway"]["inverter_hint"], "the PredBat Gateway is a local source"
    print("✓ Test passed: inverter_source_local_hint")
    return False


class _RecordingComponent:
    """Fake component that just records which events it received."""

    def __init__(self):
        self.select_events = []
        self.switch_events = []
        self.number_events = []

    async def select_event(self, entity_id, value):
        self.select_events.append((entity_id, value))

    async def switch_event(self, entity_id, service):
        self.switch_events.append((entity_id, service))

    async def number_event(self, entity_id, value):
        self.number_events.append((entity_id, value))


def test_event_dispatch_respects_configured_prefix(my_predbat):
    """
    Regression test for #4939: Components.select_event/switch_event/number_event must route an
    event to a component using the install's actual configured prefix, not the literal word
    "predbat" baked into COMPONENT_LIST's event_filter entries.

    Every event_filter is written as "predbat_<component>_" for readability, but the entities
    themselves are built from base.prefix (e.g. Fox's f"{self.prefix}_fox_..."). Matching the
    literal directly meant any install with a non-default prefix never matched anything - a
    button press or toggle on the real entity was silently dropped before it reached the
    component's own handler, with no error and no warning, on all 19 components.
    """
    print("**** test_event_dispatch_respects_configured_prefix ****")

    base = LoggingMockBase()
    comps = Components(base)
    fake = _RecordingComponent()
    comps.components["fox"] = fake

    print("Test 1: default prefix 'predbat' - the literal filter matches, as it always has")
    base.prefix = "predbat"
    run_async(comps.select_event("select.predbat_fox_ABC123_charge_start_time", "01:00:00"))
    run_async(comps.switch_event("switch.predbat_fox_ABC123_battery_schedule_charge_write", "turn_on"))
    run_async(comps.number_event("number.predbat_fox_ABC123_battery_schedule_charge_soc", 80))
    assert fake.select_events == [("select.predbat_fox_ABC123_charge_start_time", "01:00:00")]
    assert fake.switch_events == [("switch.predbat_fox_ABC123_battery_schedule_charge_write", "turn_on")]
    assert fake.number_events == [("number.predbat_fox_ABC123_battery_schedule_charge_soc", 80)]

    print("Test 2: a custom prefix - the entity is built from it and must still be routed (the #4939 bug: this dispatched nothing)")
    base.prefix = "custom"
    fake.select_events.clear()
    fake.switch_events.clear()
    fake.number_events.clear()
    run_async(comps.select_event("select.custom_fox_ABC123_charge_start_time", "01:00:00"))
    run_async(comps.switch_event("switch.custom_fox_ABC123_battery_schedule_charge_write", "turn_on"))
    run_async(comps.number_event("number.custom_fox_ABC123_battery_schedule_charge_soc", 80))
    assert fake.select_events == [("select.custom_fox_ABC123_charge_start_time", "01:00:00")], fake.select_events
    assert fake.switch_events == [("switch.custom_fox_ABC123_battery_schedule_charge_write", "turn_on")], fake.switch_events
    assert fake.number_events == [("number.custom_fox_ABC123_battery_schedule_charge_soc", 80)], fake.number_events

    print("Test 3: a custom prefix must not make it match some OTHER component's entity")
    fake.select_events.clear()
    run_async(comps.select_event("select.custom_octopus_some_setting", "on"))
    assert fake.select_events == [], "an unrelated component's entity must not be routed to fox"

    print("Test 4: a stale predbat_-prefixed entity id must not match once the install has a custom prefix")
    # e.g. left over in HA from before the user set a custom prefix - once base.prefix is
    # "custom" the effective filter is "custom_fox_", which this entity does not contain.
    fake.select_events.clear()
    run_async(comps.select_event("select.predbat_fox_ABC123_charge_start_time", "01:00:00"))
    assert fake.select_events == [], "a leftover literal-predbat entity must not match a custom-prefix install"

    print("Test 5: a short prefix must not match an unrelated entity that merely contains it partway through")
    # Copilot review on #4962: the match is anchored to the start of the object_id, not a
    # substring search of the whole entity_id - prefix "bat" turns the filter into "bat_fox_",
    # which this unrelated entity's object_id contains but does not start with. This event comes
    # through for every select/switch/number service call in the whole HA instance, not just
    # Predbat's own entities, so an unanchored match could misroute a stranger's entity entirely.
    base.prefix = "bat"
    fake.select_events.clear()
    run_async(comps.select_event("select.acrobat_fox_ABC123_charge_start_time", "01:00:00"))
    assert fake.select_events == [], "an entity that merely contains the filter partway through its object_id must not match"

    print("Test 6: handles_entity() answers as the events are routed, and an inactive component handles nothing")
    base.prefix = "custom"
    comps.components["octopus"] = None
    for entity_id, expected in (("select.custom_fox_ABC123_mode", True), ("select.predbat_fox_ABC123_mode", False), ("select.custom_octopus_mode", False), ("sensor.elsewhere", False)):
        assert comps.handles_entity(entity_id) == expected, entity_id

    print("✓ Test passed: event dispatch matches the configured prefix, in the default and custom case")
    return False


class _FakeTask:
    """Stands in for the asyncio task the registry stores; its liveness is controlled by the test."""

    def __init__(self):
        """Start out alive, like a freshly created task."""
        self.alive = True

    def is_alive(self):
        """Report the controlled liveness."""
        return self.alive


class _LifecycleComponent:
    """Registry stub exposing the lifecycle surface Components.start()/stop()/restart() touch."""

    def __init__(self, base, **kwargs):
        """Keep the base and start out API-started and healthy."""
        self.base = base
        self.api_started = True
        self.stops = 0

    async def start(self):
        """A production loop runs forever; here the coroutine completes immediately."""
        return None

    async def stop(self):
        """Count the stop so the test can prove restart() stopped the old instance."""
        self.stops += 1

    def wait_api_started(self):
        """Report the controlled startup state."""
        return self.api_started

    def is_alive(self):
        """Report the controlled health."""
        return True


class _DeadComponent:
    """A component that reports itself unhealthy while its task still runs."""

    def is_alive(self):
        """Always dead."""
        return False


class _BareComponent:
    """A component with none of the health-reporting surface at all."""


class _LifecycleModule:
    """Stands in for a component module: every class name resolves to the lifecycle stub."""

    def __getattr__(self, name):
        """Answer any class name with the stub."""
        return _LifecycleComponent


class _TaskRecordingMockBase(LoggingMockBase):
    """LoggingMockBase whose create_task closes the handed-over coroutine and records a controlled fake task."""

    def __init__(self, **kwargs):
        """Record every task the registry starts."""
        super().__init__(**kwargs)
        self.created_tasks = []

    def create_task(self, coro, name="TaskCreate"):
        """Close the coroutine - the registry only ever asks for its liveness - and hand back a fake task."""
        coro.close()
        task = _FakeTask()
        self.created_tasks.append(task)
        return task


def test_required_arg_missing_leaves_component_uninitialised(my_predbat):
    """A component whose required argument is unset stays uninitialised, silently: that is a disabled component, not an error."""
    base = LoggingMockBase()
    comps = Components(base)
    comps.initialize(only="mcp", phase=1)

    assert comps.components["mcp"] is None, "mcp_enable is required and unset, so MCP must not initialise"
    assert comps.load_error("mcp") is None, "an unconfigured component is not a load error"
    assert _skip_warnings(base) == [], f"an unconfigured component needs no skip warning: {_skip_warnings(base)}"

    # With the required argument set, the same initialise goes on to construct the component
    configured = LoggingMockBase(mcp_enable=True)
    configured_comps = Components(configured)
    configured_comps.initialize(only="mcp", phase=1)
    assert configured_comps.components["mcp"] is not None, "with mcp_enable set the component must initialise"
    return False


def test_component_start_lifecycle(my_predbat):
    """start() honours the phase filter, skips an already-running task, restarts a dead one and reports a failed API start."""
    base = _TaskRecordingMockBase()
    comps = Components(base)
    _with_import_module(lambda _name: _LifecycleModule(), lambda: comps.initialize(only="storage", phase=0))
    assert isinstance(comps.components["storage"], _LifecycleComponent)

    # The phase filter leaves a component of another phase alone
    assert comps.start(only="storage", phase=1) is True
    assert not base.created_tasks, "a phase-0 component must not be started by a phase-1 pass"

    # A first start creates the task; a second start skips the live one
    assert comps.start(only="storage", phase=0) is True
    assert len(base.created_tasks) == 1
    first_task = base.created_tasks[0]
    assert comps.start(only="storage", phase=0) is True
    assert len(base.created_tasks) == 1, "an already-started component must not get a second task"
    assert any("already started" in message for message in base.log_messages), base.log_messages

    # A dead task is restarted
    first_task.alive = False
    assert comps.start(only="storage", phase=0) is True
    assert len(base.created_tasks) == 2, "a dead task must be replaced"
    assert any("task not alive, restarting" in message for message in base.log_messages), base.log_messages

    # A component whose API never starts reports the failure and makes start() return False
    comps.components["storage"].api_started = False
    comps.component_tasks["storage"] = None
    assert comps.start(only="storage", phase=0) is False
    assert any("API failed to start" in message for message in base.log_messages), base.log_messages
    return False


def test_component_restart_lifecycle(my_predbat):
    """restart() stops, re-initialises and re-starts a restartable component, and refuses a non-restartable one."""
    base = _TaskRecordingMockBase()
    comps = Components(base)
    _with_import_module(lambda _name: _LifecycleModule(), lambda: comps.initialize(only="storage", phase=0))
    first = comps.components["storage"]
    assert first is not None

    with patch("components.asyncio.sleep", new=AsyncMock()) as mock_sleep:
        _with_import_module(lambda _name: _LifecycleModule(), lambda: run_async(comps.restart("storage")))

    assert mock_sleep.await_count == 1, "restart() must wait out the 10-second gap"
    assert first.stops == 1, "restart() must stop the old instance exactly once"
    restarted = comps.components["storage"]
    assert restarted is not None and restarted is not first, "restart() must re-initialise the component"
    assert len(base.created_tasks) == 1, "restart() must start exactly one new task"
    assert any("Restarting storage component" in message for message in base.log_messages), base.log_messages
    assert any("Starting component(s) storage again" in message for message in base.log_messages), base.log_messages

    # A component the registry marks non-restartable is refused before anything is stopped
    ha_base = LoggingMockBase()
    ha_comps = Components(ha_base)
    ha_comps.initialize(only="ha", phase=0)
    assert COMPONENT_LIST["ha"].get("can_restart") is False
    assert not ha_comps.can_restart("ha")
    run_async(ha_comps.restart("ha"))
    assert any("is not supported" in message for message in ha_base.log_messages), ha_base.log_messages
    assert not ha_comps.component_tasks.get("ha"), "a refused restart must not start anything"
    return False


def test_registry_guard_surface(my_predbat):
    """Unknown names read as inactive, a dead component reads as not alive, and a bare component reads as having no health surface."""
    base = LoggingMockBase()
    comps = Components(base)

    # Unknown names are never alive, active, errored or restartable
    assert not comps.is_active("nonexistent")
    assert not comps.is_alive("nonexistent")
    assert comps.last_updated_time("nonexistent") is None
    assert comps.get_error_count("nonexistent") is None
    assert not comps.can_restart("nonexistent")

    # A component whose task is alive but whose own health check fails reads as dead
    dead = _DeadComponent()
    comps.components["dead"] = dead
    comps.component_tasks["dead"] = _FakeTask()
    assert not comps.is_alive("dead")

    # A component with no health surface at all reports nothing rather than raising
    bare = _BareComponent()
    comps.components["bare"] = bare
    assert comps.last_updated_time("bare") is None
    assert comps.get_error_count("bare") is None
    assert not comps.is_alive("bare"), "an unstarted component has no task to be alive with"
    return False


def test_components_all(my_predbat):
    """Run all components.py tests"""
    tests = [
        ("every_component_class_imports", test_every_component_class_imports, "every COMPONENT_LIST class imports and inherits ComponentBase"),
        ("importing_predbat_leaves_components_unloaded", test_importing_predbat_leaves_components_unloaded, "import predbat does not load the lazy component modules"),
        ("import_failure_is_an_error_not_disabled", test_import_failure_is_an_error_not_disabled, "an ImportError from a component module leaves it inactive and recorded as an error"),
        ("broken_component_does_not_take_the_others_down", test_broken_component_does_not_take_the_others_down, "a constructor exception is contained and the rest of the phase initialises"),
        ("load_error_is_reported_as_a_component_error", test_load_error_is_reported_as_a_component_error, "record_final_run_status() shows a load failure as a component error"),
        ("gecloud_data_no_warning_from_global_days_previous", test_gecloud_data_no_warning_from_global_days_previous, "days_previous alone must not trigger a GE Cloud Data warning"),
        ("gecloud_data_warns_when_actually_misconfigured", test_gecloud_data_warns_when_actually_misconfigured, "GE Cloud Data still warns once genuinely (partially) configured"),
        ("gecloud_credentials_gate", test_gecloud_credentials_gate, "GE Cloud Direct and Data start from a key or a partner token hash, still behind their enable switches"),
        ("event_dispatch_respects_configured_prefix", test_event_dispatch_respects_configured_prefix, "event dispatch matches the configured prefix, not the literal word 'predbat' (#4939)"),
        ("inverter_source_local_hint", test_inverter_source_local_hint, "a local-only inverter source is not reported as a credentials problem (#6496)"),
        ("registry_bool_default_survives_an_empty_apps_yaml_value", test_registry_bool_default_survives_an_empty_apps_yaml_value, "a registry default applies to an absent or empty apps.yaml key, and an explicit False still opts out (#5186)"),
        ("registry_align_minute_reaches_the_component", test_registry_align_minute_reaches_the_component, "the registry's align_minute reaches the component, and only Teslemetry sets it"),
        ("required_arg_missing_leaves_component_uninitialised", test_required_arg_missing_leaves_component_uninitialised, "a component whose required argument is unset stays uninitialised, silently"),
        ("component_start_lifecycle", test_component_start_lifecycle, "start() honours phases, skips live tasks, restarts dead ones and reports failed API starts"),
        ("component_restart_lifecycle", test_component_restart_lifecycle, "restart() stops, re-initialises and re-starts a restartable component, and refuses a non-restartable one"),
        ("registry_guard_surface", test_registry_guard_surface, "unknown names, dead components and bare components read safely through the registry guards"),
    ]

    failed = []
    for name, test_func, description in tests:
        print(f"\n*** Running: {name} - {description} ***")
        try:
            result = test_func(my_predbat)
            if result:
                failed.append(name)
                print(f"FAILED: {name}")
        except Exception as e:
            failed.append(name)
            print(f"ERROR in {name}: {e}")

    if failed:
        print(f"\n*** {len(failed)} test(s) failed: {', '.join(failed)} ***")
        return True  # True = test failed
    else:
        print(f"\n*** All {len(tests)} components tests passed ***")
        return False  # False = test passed
