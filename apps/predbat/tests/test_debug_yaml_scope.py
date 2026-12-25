# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for what create_debug_yaml() is allowed to reach.

The debug yaml is walked with yaml.dump(), whose default Dumper serialises arbitrary
objects through __reduce_ex__(). That makes every object it emits a doorway into
whatever that object references, so the dump's contents are decided by reachability,
not by the key filter alone.
"""

import io
import os
from datetime import datetime, timedelta, timezone
import re
import tracemalloc

import numpy as np
import yaml

from coordinator import Coordinator
from const import REPEAT_FULL_LOG_SECONDS
from inverter import Inverter
import userinterface
from userinterface import dump_debug_yaml, DEBUG_YAML_LOADER
from utils import RepeatLogGate
from const import REPEAT_FULL_LOG_SECONDS


def _plant_inverter(my_predbat):
    """Give my_predbat one real Inverter, as a live GivTCP install has."""
    my_predbat.args["inverter_type"] = "GE"
    my_predbat.inverters = [Inverter(my_predbat, 0, quiet=True)]
    return my_predbat.inverters[0]


def test_inverter_dump_does_not_reach_the_base_object(my_predbat=None):
    """
    No inverter attribute may drag the PredBat object into the debug yaml.

    Inverter.givtcp (the GivTCP REST client) kept a back-reference to the base object, and
    create_debug_yaml()'s inverter walk only skipped keys literally named "base*". yaml.dump()
    then followed inverter.givtcp.base into the whole PredBat graph, which either killed the
    dump on the first unpicklable thing it met - an in-flight coroutine on a live system,
    "cannot pickle 'coroutine' object" - or, worse, succeeded and wrote ha_interface's access
    token and every other member is_debug_excluded_key() deliberately drops into the file
    users attach to public bug reports.

    Inverter has since stopped holding a REST client at all (GivTCPComponent owns it), so the
    original offender is gone. The guard and this test stay: the hazard is any helper object
    with a back-reference, not that one attribute, which is why both are expressed over every
    attribute rather than against "givtcp" by name. One is planted below so the test is
    exercising the guard rather than passing because there is nothing left to catch.

    Mutation check: removing the back-reference guard from create_debug_yaml() fails this.
    """
    failed = False
    print("**** Testing the inverter debug dump cannot reach the base object ****")

    original_inverters = my_predbat.inverters
    try:
        inverter = _plant_inverter(my_predbat)

        # Stand-in for the next component client someone attaches to an Inverter
        class _ClientWithBackReference:
            """A helper object holding the base, exactly as GivTCPRest used to."""

            def __init__(self, base):
                self.base = base

        inverter.some_component_client = _ClientWithBackReference(my_predbat)

        text = my_predbat.create_debug_yaml(write_file=False)
        debug = yaml.unsafe_load(text)
        dumped = debug["inverters"][0]

        for key, value in dumped.items():
            if getattr(value, "base", None) is not None:
                print("ERROR: inverter attribute '{}' carries a back-reference to {} into the dump".format(key, type(value).__name__))
                failed = True

        # The dump is still worth having - the plain data fields survive
        for key in ("id", "soc_max", "inverter_type"):
            if key not in dumped:
                print("ERROR: the guard dropped '{}', which is ordinary debug data".format(key))
                failed = True
    finally:
        my_predbat.inverters = original_inverters

    if not failed:
        print("PASS: no inverter attribute reaches the base object")
    return 1 if failed else 0


def test_debug_yaml_survives_an_unpicklable_member(my_predbat=None):
    """
    An unpicklable object behind an excluded member must not take the debug dump down with it.

    This was the live failure: "Warning: Failed to capture debug history snapshot: cannot pickle
    'coroutine' object" every capture interval, with switch.predbat_debug_enable and the web UI's
    debug download broken the same way. The coroutine is ordinary - an async component holding an
    in-flight call - and it sits on ha_interface, which is_debug_excluded_key() already drops. It
    was only fatal because a back-reference routed the dump around that exclusion, which is also
    how the access token planted alongside it here would have escaped.
    """
    failed = False
    print("**** Testing the debug yaml survives an unpicklable member behind an excluded one ****")

    async def _pending():
        """A stand-in for an in-flight component call."""
        return None

    coro = _pending()
    original_inverters = my_predbat.inverters
    original_key = getattr(my_predbat.ha_interface, "ha_key", None)
    try:
        _plant_inverter(my_predbat)
        my_predbat.ha_interface.debug_yaml_scope_pending_call = coro
        my_predbat.ha_interface.ha_key = "REAL-HA-TOKEN-DEBUG-SCOPE"

        try:
            text = my_predbat.create_debug_yaml(write_file=False)
        except Exception as e:
            print("ERROR: create_debug_yaml raised {}: {}".format(type(e).__name__, e))
            return 1

        if "REAL-HA-TOKEN-DEBUG-SCOPE" in text:
            print("ERROR: the debug yaml leaked the Home Assistant access token")
            failed = True
    finally:
        my_predbat.inverters = original_inverters
        my_predbat.ha_interface.ha_key = original_key
        my_predbat.ha_interface.__dict__.pop("debug_yaml_scope_pending_call", None)
        coro.close()

    if not failed:
        print("PASS: the debug yaml is produced without leaking the access token")
    return 1 if failed else 0


def _dict_with_aliases():
    """
    A debug-shaped dict where two top-level keys each alias the same object internally.

    Both keys need an anchor of their own, which is exactly the case a per-key dump gets
    wrong: each dumper numbers its anchors from one, so the second key repeats "&id001".
    """
    tariff = [0.1, 0.2, 0.3]
    # A datetime in each aliased key keeps it on the yaml.dump path: plain data is written directly by
    # write_debug_value(), which writes a shared object out each time rather than aliasing it
    stamp = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    return {
        "rate_import": {"today": tariff, "tomorrow": tariff, "windows": [tariff], "updated": stamp},
        "rate_export": {"today": tariff, "tomorrow": tariff, "updated": stamp},
        "plan_ready": True,
    }


def test_per_key_dump_loads_as_one_document(my_predbat=None):
    """
    dump_debug_yaml() must write the dict one key at a time and still produce a file that loads.

    The dump is streamed per key so the YAML node tree in memory is bounded by the largest
    member rather than the whole dict (~150MB for a live system, whose freed pages then sit
    on the heap as fragmentation for the rest of the run). Every top-level key is written by
    a fresh Dumper, and a fresh Dumper restarts its anchor numbering, so two keys that each
    contain an alias both write "&id001" and the file fails to load with "found duplicate
    anchor". The shared anchor counter is what keeps the pieces one valid document.

    Mutation check: dropping anchor_ids from DebugYamlDumper, or replacing dump_debug_yaml()'s
    partial with plain yaml.Dumper, fails this.
    """
    failed = False
    print("**** Testing the per-key debug yaml dump loads as a single document ****")

    debug = _dict_with_aliases()

    # First confirm the hazard is real, so a pass below means the guard did something
    naive = io.StringIO()
    for key in sorted(debug):
        yaml.dump({key: debug[key]}, naive, Dumper=yaml.Dumper)
    try:
        yaml.safe_load(naive.getvalue())
        print("ERROR: a per-key dump with plain yaml.Dumper loaded, so the duplicate-anchor hazard this guards is gone")
        failed = True
    except yaml.YAMLError:
        pass

    stream = io.StringIO()
    dump_debug_yaml(debug, stream)
    text = stream.getvalue()

    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as e:
        print("ERROR: the per-key debug yaml does not load: {}".format(e))
        return 1

    if loaded != debug:
        print("ERROR: the per-key debug yaml did not round-trip, got {}".format(loaded))
        failed = True
    if list(loaded) != sorted(debug):
        print("ERROR: expected the keys in sorted order, got {}".format(list(loaded)))
        failed = True

    anchors = re.findall(r"&(id\d+)", text)
    if len(anchors) < 2:
        print("ERROR: expected an anchor in each aliased key, found {}".format(anchors))
        failed = True
    if len(anchors) != len(set(anchors)):
        print("ERROR: anchor names repeat across keys: {}".format(anchors))
        failed = True

    if not failed:
        print("PASS: the per-key dump loads with {} unique anchors".format(len(anchors)))
    return 1 if failed else 0


def test_per_key_dump_bounds_the_node_tree(my_predbat=None):
    """
    The per-key dump's peak allocation must be a fraction of a whole-dict yaml.dump().

    This is the reason dump_debug_yaml() exists: yaml.dump() represents the entire dict as
    a tree of Node objects (~30x the size of the text) before emitting any of it, and that
    transient peak is what a live system pays every debug snapshot.

    Mutation check: replacing dump_debug_yaml()'s loop with yaml.dump(debug, stream) fails this.
    """
    failed = False
    print("**** Testing the per-key debug yaml dump bounds the node tree ****")

    debug = {"member_{}".format(n): [float(v) / 7 for v in range(2000)] for n in range(8)}

    def peak_of(dump):
        """Peak traced allocation while dump() writes debug to a throwaway stream."""
        tracemalloc.start()
        try:
            dump(debug, io.StringIO())
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return peak

    whole = peak_of(lambda debug, stream: yaml.dump(debug, stream, Dumper=yaml.Dumper))
    per_key = peak_of(dump_debug_yaml)

    if per_key > whole * 0.5:
        print("ERROR: per-key dump peaked at {} bytes against {} for the whole dict, expected under half".format(per_key, whole))
        failed = True

    if not failed:
        print("PASS: per-key dump peaked at {:.0f}% of the whole-dict dump".format(100.0 * per_key / whole))
    return 1 if failed else 0


def test_create_debug_yaml_file_matches_the_string(my_predbat=None):
    """
    create_debug_yaml() must produce the same loadable document whether it writes a file or returns text.

    The web UI download and the debug history capture take the string, the debug_enable switch
    writes the file; both go through dump_debug_yaml() and both are loaded back by
    read_debug_yaml() with yaml.unsafe_load(), so both have to be one valid document carrying
    the same members.
    """
    failed = False
    print("**** Testing create_debug_yaml() writes the document it returns ****")

    original_inverters = my_predbat.inverters
    filename = my_predbat.config_root + "/debug/predbat_debug_{}.yaml".format(my_predbat.now_utc.strftime("%H_%M_%S"))
    try:
        _plant_inverter(my_predbat)

        text = my_predbat.create_debug_yaml(write_file=False)
        from_text = yaml.unsafe_load(text)

        my_predbat.create_debug_yaml(write_file=True)
        with open(filename) as handle:
            from_file = yaml.unsafe_load(handle)

        for key in ("CONFIG_ITEMS", "inverters", "args"):
            if key not in from_text:
                print("ERROR: the returned debug yaml lacks '{}'".format(key))
                failed = True
        if sorted(from_text) != list(from_text):
            print("ERROR: the returned debug yaml is not in key order")
            failed = True
        if set(from_file) != set(from_text):
            print("ERROR: the written debug yaml has different members from the returned one: {}".format(set(from_file) ^ set(from_text)))
            failed = True
        if from_file["CONFIG_ITEMS"] != from_text["CONFIG_ITEMS"]:
            print("ERROR: CONFIG_ITEMS differ between the written and returned debug yaml")
            failed = True
    finally:
        my_predbat.inverters = original_inverters
        if os.path.exists(filename):
            os.remove(filename)

    if not failed:
        print("PASS: the written and returned debug yaml carry the same {} members".format(len(from_text)))
    return 1 if failed else 0


def test_debug_yaml_loads_after_an_intelligent_slot_log(my_predbat=None):
    """
    A debug yaml taken after the Intelligent slot list has been logged must load back with the replay loader.

    io_slot_log_gate (#5428) keys its logged dict by (("slots", car_n), hash) tuples. yaml.dump()
    writes tuple keys as YAML sequences, which the loader cannot hash, so every dump from an
    Intelligent user failed "found unhashable key" before replaying anything (#5569). The gate is
    runtime log bookkeeping that a replay never reads, so it stays out of the dump.

    Mutation check: removing "io_slot_log_gate" from DEBUG_EXCLUDE_LIST fails this.
    """
    failed = False
    print("**** Testing the debug yaml loads after an Intelligent slot list has been logged ****")

    original_gate = my_predbat.io_slot_log_gate
    try:
        my_predbat.io_slot_log_gate = RepeatLogGate(REPEAT_FULL_LOG_SECONDS)
        my_predbat.io_slot_log_gate.log(lambda line: None, ("slots", 0), "slot list", ["slot list"], None)

        text = my_predbat.create_debug_yaml(write_file=False)
        try:
            debug = yaml.load(text, Loader=DEBUG_YAML_LOADER)
        except yaml.YAMLError as e:
            print("ERROR: the debug yaml does not load back: {}".format(e))
            return 1

        if "io_slot_log_gate" in debug:
            print("ERROR: io_slot_log_gate was written into the debug yaml")
            failed = True
    finally:
        my_predbat.io_slot_log_gate = original_gate

    if not failed:
        print("PASS: the debug yaml loads and leaves the slot log gate out")
    return 1 if failed else 0


def test_debug_yaml_loads_after_a_long_override_is_logged(my_predbat=None):
    """
    A debug yaml taken after a long dated rate override has been logged must load back with the replay loader (#1564).

    load_session_overrides_skipped is a set of (start, end) tuples, whose members a dump writes as YAML
    sequences that the loader cannot hash. It only notes what has been logged, so it stays out of the dump.

    Mutation check: removing "load_session_overrides_skipped" from DEBUG_EXCLUDE_LIST fails this.
    """
    failed = False
    print("**** Testing the debug yaml loads after a long rate override has been logged ****")

    original_skipped = my_predbat.load_session_overrides_skipped
    try:
        my_predbat.load_session_overrides_skipped = set()
        start = datetime(2026, 1, 15, tzinfo=timezone.utc)
        my_predbat.log_override_skipped(start, start + timedelta(days=1))
        if not my_predbat.load_session_overrides_skipped:
            print("ERROR: the override was not noted, so this test is not exercising a populated set")
            return 1

        text = my_predbat.create_debug_yaml(write_file=False)
        try:
            debug = yaml.load(text, Loader=DEBUG_YAML_LOADER)
        except yaml.YAMLError as e:
            print("ERROR: the debug yaml does not load back: {}".format(e))
            return 1

        if "load_session_overrides_skipped" in debug:
            print("ERROR: load_session_overrides_skipped was written into the debug yaml")
            failed = True
        if "load_session_windows" not in debug:
            print("ERROR: the debug yaml lost load_session_windows, the record of past sessions")
            failed = True
    finally:
        my_predbat.load_session_overrides_skipped = original_skipped

    if not failed:
        print("PASS: the debug yaml loads and leaves the logged overrides out")
    return 1 if failed else 0


class _DiscoveryComponentsStub:
    """Minimal stand-in for Components: .coordinator plus the registry surface
    Coordinator._component_status() reads on every assemble() call, as create_debug_yaml() expects."""

    def __init__(self, coordinator):
        """Hold the coordinator; every reported component is treated as known, active and alive."""
        self.coordinator = coordinator

    def get_all(self):
        """Every component name the registry knows about - just whoever has reported, here."""
        return sorted(self.coordinator.reports)

    def is_active(self, name):
        """Whether the named component was constructed - always, in this stub."""
        return True

    def is_alive(self, name):
        """Whether the named component is running and fresh - always, in this stub."""
        return True

    def load_error(self, name):
        """Why the named component failed to construct - never, in this stub."""
        return None


def test_debug_yaml_includes_redacted_discovery_catalogue(my_predbat=None):
    """
    create_debug_yaml() gains a "discovery" key sourced from the coordinator's published catalogue
    (catalogue(), never catalogue_raw()): a seeded email address must not appear in it, while the seeded
    MPAN does - identifiers are not secret (maintainer decision, 2 Nov 2026), only emails, passwords and
    keys are withheld.

    catalogue() re-assembles on every call (final review: a frozen assemble()-once snapshot would
    have missed anything reported after the startup barrier - see coordinator.py's catalogue()
    docstring), so create_debug_yaml()'s own call to it exercises _component_status()'s registry
    reads for real; _DiscoveryComponentsStub supplies them rather than a bare .coordinator
    attribute. my_predbat.components is restored afterwards regardless of what the shared fixture
    was carrying beforehand - another test in this suite, test_github.py's
    _MockComponentsWithStorage, sets my_predbat.components and never restores it, so by the time
    tests run in full-suite order this can already be some unrelated registry stub.
    """
    failed = False
    print("**** Testing create_debug_yaml() includes the redacted discovery catalogue ****")

    original_components = my_predbat.components
    try:
        coordinator = Coordinator(my_predbat)
        coordinator.report("octopus", {"meters": [{"device_id": "octopus:m", "direction": "import", "account_ids": {"mpan": "1234567890123", "login": "jane@example.com"}}]})
        my_predbat.components = _DiscoveryComponentsStub(coordinator)

        text = my_predbat.create_debug_yaml(write_file=False)
        debug = yaml.unsafe_load(text)

        if "discovery" not in debug:
            print("ERROR: the debug yaml is missing the 'discovery' key")
            failed = True
        elif "jane@example.com" in str(debug["discovery"]):
            print("ERROR: the seeded email address reached the debug yaml's discovery catalogue - it must come from catalogue(), not catalogue_raw()")
            failed = True
        elif "1234567890123" not in str(debug["discovery"]):
            print("ERROR: the seeded MPAN is missing from the debug yaml's discovery catalogue - identifiers are published as reported")
            failed = True
    finally:
        my_predbat.components = original_components

    if not failed:
        print("PASS: the debug yaml carries the published discovery catalogue: the email withheld, the MPAN readable")
    return 1 if failed else 0


def test_debug_yaml_with_a_populated_log_gate_loads(my_predbat=None):
    """
    A debug yaml written after an Intelligent slot list has been logged must still load (#5569).

    io_slot_log_gate keys its history by tuples such as (("slots", car_n), hash). yaml.dump() writes
    the gate out as a python/object whose dict keys are YAML sequences, and loading that back fails
    with "found unhashable key" - so no dump from an Octopus Intelligent user could be replayed. The
    gate's history is runtime bookkeeping a replay does not need, so it is kept out of the dump.

    Loaded with PyYAML's own unsafe loader (C where available, for speed) rather than
    DEBUG_YAML_LOADER: the dump must load with ordinary YAML tooling, not only with the replay
    loader that tolerates older dumps.

    Mutation check: removing "io_slot_log_gate" from DEBUG_EXCLUDE_LIST fails this.
    """
    failed = False
    print("**** Testing a debug yaml with a populated io_slot_log_gate loads back ****")

    original_gate = my_predbat.io_slot_log_gate
    try:
        my_predbat.io_slot_log_gate = RepeatLogGate(REPEAT_FULL_LOG_SECONDS)
        my_predbat.io_slot_log_gate.log(lambda line: None, ("slots", 0), "Intelligent slot at 23:30", ["Intelligent slot at 23:30"], None)
        if not my_predbat.io_slot_log_gate.logged:
            print("ERROR: the gate recorded nothing, so this test is not exercising a populated gate")
            return 1

        text = my_predbat.create_debug_yaml(write_file=False)
        try:
            debug = yaml.load(text, Loader=getattr(yaml, "CLoader", yaml.UnsafeLoader))
        except yaml.YAMLError as e:
            print("ERROR: the debug yaml with a populated log gate does not load: {}".format(e))
            return 1

        if "io_slot_log_gate" in debug:
            print("ERROR: io_slot_log_gate was written into the debug yaml")
            failed = True
        if "python/object:utils.RepeatLogGate" in text:
            print("ERROR: a RepeatLogGate was written into the debug yaml")
            failed = True
        if "CONFIG_ITEMS" not in debug:
            print("ERROR: the debug yaml lost CONFIG_ITEMS")
            failed = True
    finally:
        my_predbat.io_slot_log_gate = original_gate

    if not failed:
        print("PASS: the debug yaml leaves out io_slot_log_gate and loads back")
    return 1 if failed else 0


# The io_slot_log_gate block exactly as Predbat wrote it into a debug yaml from v9.3.8 until #5569,
# between two ordinary keys so the test also sees that its neighbours still load.
OLD_DUMP_WITH_LOG_GATE = """io_slot_count: 1
io_slot_log_gate: !!python/object:utils.RepeatLogGate
  interval_seconds: 3600
  logged:
    ? - - slots
        - 0
      - 8f4d14202e49ec5efaf29fc659b4be5e605ee147
    : - 4310095.674016051
      - 2026-10-16 11:35:01.321928
iog_last_action_status: success
"""


def test_old_dump_with_a_log_gate_loads(my_predbat=None):
    """
    A debug yaml that already carries an io_slot_log_gate block must still replay (#5569).

    Dumps written from v9.3.8 until this fix carry the gate, and users keep attaching them to bug reports
    after the fix ships. DEBUG_YAML_LOADER builds any dumped RepeatLogGate as a new, empty gate
    without constructing its history, so the tuple keys that cannot be loaded are never built.

    Mutation check: dropping the RepeatLogGate constructor from DebugYamlLoader fails this.
    """
    failed = False
    print("**** Testing an old debug yaml carrying a log gate loads with the replay loader ****")

    # First confirm the hazard is real, so a pass below means the loader did something
    try:
        yaml.load(OLD_DUMP_WITH_LOG_GATE, Loader=getattr(yaml, "CLoader", yaml.UnsafeLoader))
        print("ERROR: the old log gate block loaded with PyYAML's own unsafe loader, so the hazard this guards is gone")
        failed = True
    except yaml.YAMLError:
        pass

    try:
        debug = yaml.load(OLD_DUMP_WITH_LOG_GATE, Loader=DEBUG_YAML_LOADER)
    except yaml.YAMLError as e:
        print("ERROR: the replay loader cannot load an old dump carrying a log gate: {}".format(e))
        return 1

    gate = debug.get("io_slot_log_gate")
    if not isinstance(gate, RepeatLogGate):
        print("ERROR: expected the log gate to load as a RepeatLogGate, got {!r}".format(gate))
        return 1
    if gate.logged != {}:
        print("ERROR: expected the loaded log gate to start with no history, got {}".format(gate.logged))
        failed = True
    if gate.interval_seconds != REPEAT_FULL_LOG_SECONDS:
        print("ERROR: expected the loaded log gate to use REPEAT_FULL_LOG_SECONDS, got {}".format(gate.interval_seconds))
        failed = True
    if not gate.log(lambda line: None, ("slots", 0), "text", ["text"], None):
        print("ERROR: the loaded log gate does not log a new text in full")
        failed = True
    if debug.get("io_slot_count") != 1 or debug.get("iog_last_action_status") != "success":
        print("ERROR: the keys around the log gate did not load, got {}".format(debug))
        failed = True

    if not failed:
        print("PASS: an old dump's log gate loads as an empty gate")
    return 1 if failed else 0


def test_numpy_values_dump_as_plain_values(my_predbat=None):
    """
    A numpy value in the debug dict must be written as the plain number or list it holds.

    PyYAML writes a numpy scalar as a pickled object, and its dtype's state is a tuple, which DebugYamlDumper
    writes as a list. A fresh dtype refuses that list, so every dump carrying one failed to load anywhere
    ("SystemError: bad argument to internal function"). The Load ML forecast published numpy scalars.

    Mutation check: dropping the numpy representer from DebugYamlDumper fails this.
    """
    failed = False
    print("**** Testing numpy values dump as plain values ****")

    debug = {
        "results": {"2026-10-31T18:05:00+0000": np.float64(10.01), "2026-10-31T18:10:00+0000": np.float32(2.5)},
        "count": np.int64(3),
        "flag": np.bool_(True),
        "array": np.array([1.5, 2.5]),
    }
    stream = io.StringIO()
    dump_debug_yaml(debug, stream)
    text = stream.getvalue()

    if "numpy" in text:
        print("ERROR: the debug yaml still names numpy:\n{}".format(text))
        failed = True
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as e:
        print("ERROR: a debug yaml with numpy values does not load with safe_load: {}".format(e))
        return 1

    expected = {"results": {"2026-10-31T18:05:00+0000": 10.01, "2026-10-31T18:10:00+0000": 2.5}, "count": 3, "flag": True, "array": [1.5, 2.5]}
    if loaded != expected:
        print("ERROR: expected {}, got {}".format(expected, loaded))
        failed = True

    if not failed:
        print("PASS: numpy values dump as plain values")
    return 1 if failed else 0


# Two Load ML forecast values exactly as Predbat wrote them into a debug yaml before numpy values were
# written as plain numbers, with the dtype anchored on the first and aliased by the second.
# cspell:disable
OLD_DUMP_WITH_NUMPY = """results:
  2026-10-31T18:05:00+0000: !!python/object/apply:numpy._core.multiarray.scalar
  - &id004 !!python/object/apply:numpy.dtype
    args:
    - f8
    - false
    - true
    state:
    - 3
    - <
    - null
    - null
    - null
    - -1
    - -1
    - 0
  - !!binary |
    L26jAbwFJEA=
  2026-10-31T18:10:00+0000: !!python/object/apply:numpy._core.multiarray.scalar
  - *id004
  - !!binary |
    bef7qfESJEA=
"""
# cspell:enable


def test_old_dump_with_numpy_values_loads(my_predbat=None):
    """
    A debug yaml that already carries numpy scalars must still replay.

    Those dumps hold each dtype's state as a list, which a fresh dtype refuses. Users keep attaching them
    to bug reports after the fix ships, so DEBUG_YAML_LOADER hands the state over as the tuple it was.

    Mutation check: dropping the numpy.dtype constructor from DebugYamlLoader fails this.
    """
    failed = False
    print("**** Testing an old debug yaml carrying numpy values loads with the replay loader ****")

    # First confirm the hazard is real, so a pass below means the loader did something
    try:
        yaml.load(OLD_DUMP_WITH_NUMPY, Loader=getattr(yaml, "CLoader", yaml.UnsafeLoader))
        print("ERROR: the old numpy block loaded with PyYAML's own unsafe loader, so the hazard this guards is gone")
        failed = True
    except SystemError:
        pass

    try:
        debug = yaml.load(OLD_DUMP_WITH_NUMPY, Loader=DEBUG_YAML_LOADER)
    except (yaml.YAMLError, SystemError) as e:
        print("ERROR: the replay loader cannot load an old dump carrying numpy values: {}".format(e))
        return 1

    values = list(debug.get("results", {}).values())
    if len(values) != 2 or abs(values[0] - 10.0112) > 0.001 or abs(values[1] - 10.0370) > 0.001:
        print("ERROR: expected the two forecast values 10.0112 and 10.0370, got {}".format(values))
        failed = True

    if not failed:
        print("PASS: an old dump's numpy values load")
    return 1 if failed else 0


def test_fast_scalar_loading_matches_pyyaml(my_predbat=None):
    """
    DEBUG_YAML_LOADER short-cuts plain decimal ints and floats and plain strings; every scalar must still load exactly as PyYAML loads it.

    YAML 1.1 has traps right next to the short-cut forms: 010 is octal, 09 is a string, 1e5 is a string while
    1.0e+5 is a float, 1_000 and 1:20 are ints, .inf and .nan are floats, and a quoted number is a string.
    Each is loaded with the debug loader and with its plain base loader and compared by value and type.

    Mutation check: widening PLAIN_YAML_INT to allow a leading zero, or PLAIN_YAML_FLOAT to allow an unsigned
    exponent, fails this.
    """
    print("**** Testing the debug yaml loader's scalar short-cuts against PyYAML ****")
    scalars = [
        "0", "-0", "+0", "7", "-12", "+12", "010", "09", "0o17", "0x1F", "0b101", "1_000", "1:20", "-1:20",
        "1.5", "-1.5", "+1.5", "1.", "0.0", "-0.0", "007.5", "1.5e+3", "1.5E-3", "1e5", "1.0e5", "1.0e+5", ".5", "1_0.5", "1:20.5",
        ".inf", "-.inf", ".nan", "true", "False", "yes", "off", "null", "~", "", "2024-01-01", "2024-01-01 10:00:00",
        "12abc", "1.2.3", "1 2", "'12'", '"1.5"', "!!str 12", "!!float 3", "!!int '7'",
    ]
    lines = ["v{}: {}".format(index, text) for index, text in enumerate(scalars)]
    lines += ["anchor: &shared 42", "alias: *shared", "listed: [1, -2.5, '3', 010, x]"]
    text = "\n".join(lines) + "\n"

    base = userinterface.DEBUG_YAML_LOADER_BASE
    expected = yaml.load(text, Loader=base)
    loaded = yaml.load(text, Loader=DEBUG_YAML_LOADER)

    failed = False
    for key in expected:
        want, got = expected[key], loaded.get(key)
        if isinstance(want, float) and want != want:
            matches = isinstance(got, float) and got != got
        else:
            matches = type(want) is type(got) and want == got
        if not matches:
            print("ERROR: {} loaded as {!r} ({}), PyYAML gives {!r} ({})".format(key, got, type(got).__name__, want, type(want).__name__))
            failed = True
    if list(loaded) != list(expected):
        print("ERROR: key order differs")
        failed = True

    if not failed:
        print("PASS: {} scalars load as PyYAML loads them".format(len(expected)))
    return 1 if failed else 0


def run_debug_yaml_scope_tests(my_predbat):
    """Run every create_debug_yaml() scope test, returning a non-zero count on failure."""
    failed = 0
    failed += test_inverter_dump_does_not_reach_the_base_object(my_predbat)
    failed += test_debug_yaml_survives_an_unpicklable_member(my_predbat)
    failed += test_per_key_dump_loads_as_one_document(my_predbat)
    failed += test_per_key_dump_bounds_the_node_tree(my_predbat)
    failed += test_create_debug_yaml_file_matches_the_string(my_predbat)
    failed += test_debug_yaml_loads_after_an_intelligent_slot_log(my_predbat)
    failed += test_debug_yaml_loads_after_a_long_override_is_logged(my_predbat)
    failed += test_debug_yaml_includes_redacted_discovery_catalogue(my_predbat)
    failed += test_debug_yaml_with_a_populated_log_gate_loads(my_predbat)
    failed += test_old_dump_with_a_log_gate_loads(my_predbat)
    failed += test_numpy_values_dump_as_plain_values(my_predbat)
    failed += test_old_dump_with_numpy_values_loads(my_predbat)
    failed += test_fast_scalar_loading_matches_pyyaml(my_predbat)
    return failed
