# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Discovery catalogue: what each component found, assembled into one document.

Components report inverters, chargers, cars, meters, forecast providers and flexibility
programmes as plain dicts during their first successful run. The coordinator validates,
assembles and redacts them into a catalogue published in the debug YAML dump, so real user
topologies can be read - see docs/superpowers/specs/2026-09-10-discovery-catalogue-design.md.

The coordinator also configures the inverters of components that opt in (allow_automatic()): configure()
builds per-slot bindings from their reports and replays them into args. bindings.py makes every decision
about slots and values; this module holds the state, the triggers and the orchestration. Until a component
opts in nothing here writes to args - see docs/superpowers/specs/2026-11-14-discovery-automatic-inverter-config-design.md.
The one site-wide setting it sets for every component whose report is automatic, opted in or not, is the
inverter_hybrid switch (apply_hybrid()) - see docs/superpowers/specs/2026-11-14-discovery-site-settings-design.md.

Chargers are a separate opt-in (allow_automatic_chargers()): a second pass writes the per-car settings and num_cars from every
opted-in component's chargers, with car_bindings.py making the decisions - see
docs/superpowers/specs/2026-12-22-discovery-car-chargers-design.md.

Safety comes from typed containers rather than from enumerating every field: a record is a
few structural fields plus containers that each declare what they accept and what happens
to them when shared. A container taking only numbers cannot leak a name or a credential
however the catalogue grows, so components add facts freely by choosing a container.
"""

import asyncio
import copy
import re
import string
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from bindings import BINDING_SETTINGS, COMPACT_SETTINGS, LIMITED_SETTINGS, SUMMED_SETTINGS, build_bindings, limit_messages, replay_bindings, slot_map, slot_value
from car_bindings import CAR_SETTINGS, ENERGY_SETTINGS, car_map, desired_car_settings, desired_num_cars, hand_wired_entries, hand_wired_note, kept_settings, place_chargers, same_setting
from component_base import note_apps_yaml_override
from const import PREDBAT_MAX_CARS
from utils import is_secret_key

SCHEMA_VERSION = 2

# Settings indexed by slot (every per-slot binding setting, inverter_type and the limited settings), so a whole-value write to one can be traced to the slots whose entry changed
SLOT_INDEXED_SETTINGS = (BINDING_SETTINGS - set(COMPACT_SETTINGS)) | {"inverter_type"} | set(LIMITED_SETTINGS)

# The settings bindings.py is handed from the baseline rather than the apps.yaml snapshot (see Coordinator._configure())
BASELINE_OVER_SNAPSHOT = SUMMED_SETTINGS + tuple(LIMITED_SETTINGS)

# The args the first pass keeps a copy of: every binding and limited setting, and inverter_type (see Coordinator._configure())
BASELINE_SETTINGS = BINDING_SETTINGS | set(LIMITED_SETTINGS) | {"inverter_type"}

# The car pass's name in pass_failures and in the log
CAR_PASS = "automatic car configuration"

# Marks a setting that was absent from args before a pass wrote it, so a failed pass can delete it again
_ABSENT = object()


def _unresolved(value):
    """Whether an args value is a re: pattern that was not resolved to an entity."""
    return isinstance(value, str) and value.startswith("re:")


def _template_fields(value):
    """The arg names a {name} template string refers to, or None when value is not a template format() can parse."""
    if not isinstance(value, str) or "{" not in value:
        return None
    try:
        fields = [field for _, field, _, _ in string.Formatter().parse(value) if field is not None]
    except ValueError:
        return None
    return [re.split(r"[.\[]", field, maxsplit=1)[0] for field in fields]


def expand_template(raw, resolved, args):
    """
    One args entry with its {name} template expanded: `resolved` (the entry as get_arg reads it) when raw is a template, otherwise raw.

    Only a template is replaced, so an entry with no template is copied exactly as args hold it. A template stays as raw when
    it did not expand to a string (get_arg gives the default for an unknown name), or when it names an arg that is still an
    unresolved re: pattern: expanding then gives a string with the pattern inside, which names no entity and, written back,
    would stay wrong after the pattern resolves. Kept raw, Predbat still expands it each time it reads the entry.
    """
    fields = _template_fields(raw)
    if fields is None or not isinstance(resolved, str):
        return raw
    if any(_unresolved(args.get(field)) for field in fields):
        return raw
    return resolved


def _expanded(raw, resolved, args):
    """An args value with expand_template() applied entry by entry; a list resolved to a different length (a +[...] join) is left raw."""
    if isinstance(raw, (list, tuple)):
        if not isinstance(resolved, (list, tuple)) or len(resolved) != len(raw):
            return raw
        return [expand_template(entry, got, args) for entry, got in zip(raw, resolved)]
    return expand_template(raw, resolved, args)


def _limit_entry(value, slot, default):
    """A LIMITED_SETTINGS args value as Predbat reads it for one inverter: a single value counts for every inverter, and default where there is none."""
    entry = slot_value(value, slot) if isinstance(value, (list, tuple)) else value
    return default if entry is None else entry


def capture_baseline(args, read=None, settings=BASELINE_SETTINGS):
    """A deep copy of args' settings (BASELINE_SETTINGS unless given) with {name} templates expanded, an unresolved re: pattern counting as unset.

    read(setting) gives the setting as get_arg reads it, with templates such as the GE templates' {geserial} expanded:
    args keep the raw template and Predbat expands it only on a read, so a raw copy names no serial and a templated
    manual slot could never be taken over. expand_template() decides, entry by entry, where the expanded value is used;
    an entry with no template is copied as it is, read is called only for a setting that holds one, and with read None
    (or a read that gives None) nothing is expanded.

    In a list the pattern becomes None, so every other entry keeps its position; a scalar pattern drops the
    key. A pattern can still be unresolved when the first pass runs, before finalize_config(), and copied as it
    is it would later be written back as though it were an entity - nor can it name a serial.
    """
    baseline = {}
    for setting in sorted(settings):
        if setting not in args:
            continue
        value = args[setting]
        if read is not None and (_template_fields(value) is not None or (isinstance(value, (list, tuple)) and any(_template_fields(entry) is not None for entry in value))):
            value = _expanded(value, read(setting), args)
        if isinstance(value, (list, tuple)):
            baseline[setting] = [None if _unresolved(entry) else copy.deepcopy(entry) for entry in value]
        elif not _unresolved(value):
            baseline[setting] = copy.deepcopy(value)
    return baseline


MAX_STRING = 64
VOCAB_RE = re.compile(r"^[a-z0-9_]{1,32}$")

# Containers whose value is a list of vocabulary tokens
VOCAB_CONTAINERS = ("functions", "flags", "effects")

# The seven INVERTER_DEF fields that describe behaviour rather than whether an entity exists.
# A record's capabilities dict may hold only these.
CAPABILITY_KEYS = (
    "support_charge_freeze",
    "support_discharge_freeze",
    "support_feedin_first",
    "can_span_midnight",
    "charge_discharge_with_rate",
    "charge_control_immediate",
    "target_soc_used_for_discharge",
)

# Behaviour fields added to INVERTER_DEF after the record vocabulary was written, each with the value
# inverter.py uses when a row leaves it out. A record may state one, but leaving it out is not a gap:
# the field takes base's value, or this default - the rate_step_percent_of_capacity pattern. Only the
# rows that need one (EnphaseCloud and TESLA set reserve_above_soc_charges_from_grid, TESLA alone sets
# reserve_full_only_above_80, SIG alone sets reserve_via_discharge_rate, SolisCloud alone sets
# hold_in_charge_window, hold_blocks_solar and explicit_inverter_mode) have to state it.
OPTIONAL_CAPABILITY_DEFAULTS = {
    "reserve_above_soc_charges_from_grid": False,
    "reserve_full_only_above_80": False,
    "reserve_via_discharge_rate": False,
    "hold_in_charge_window": False,
    "hold_blocks_solar": False,
    "explicit_inverter_mode": False,
    "min_export_minutes": 5,
}

# Capabilities stated as a whole number of minutes rather than True/False - TESLA alone sets min_export_minutes (GH#6434)
CAPABILITY_MINUTE_KEYS = frozenset({"min_export_minutes"})

# INVERTER_DEF presence flags -> the settings that must be bound to a real rw entity for the flag to be
# True. inverter.py creates a dummy entity for exactly these settings when the flag is False
# (inverter.py:612-655), and turns has_timed_pause off at runtime when no pause_mode entity exists.
PRESENCE_FLAGS = {
    "has_charge_enable_time": ("scheduled_charge_enable",),
    "has_discharge_enable_time": ("scheduled_discharge_enable",),
    "has_reserve_soc": ("reserve",),
    "has_target_soc": ("charge_limit",),
    "has_idle_time": ("idle_start_time", "idle_end_time"),
    "has_timed_pause": ("pause_mode",),
}

# The value a protocol field takes when the setting it is read from is not bound at all, so the field
# does not apply to this device. current_dp matches inverter.py's own .get() default.
NOT_APPLICABLE_DEFAULTS = {
    "charge_time_entity_is_option": True,
    "charge_time_format": "HH:MM:SS",
    "clock_time_format": "%Y-%m-%dT%H:%M:%S",
    "current_dp": 1,
}

ACCESS_VALUES = ("rw", "r")

# Structural fields that must be a bool: anything else is dropped and logged rather than kept as a number or string
BOOL_STRUCTURAL = {"inverters": ("hybrid", "online")}

# How a component reaches an inverter: its own connection on the local network, or a vendor's cloud. When two components
# report the same inverter the coordinator configures it from one of them, local before cloud (bindings.build_bindings())
CONNECTION_VALUES = ("local", "cloud")

# How old a component's data for a device may be and still count as online
ONLINE_MAX_AGE = timedelta(minutes=10)

SECTION_SPEC = {
    "inverters": {"structural": ("device_id", "inverter_type", "control", "composition", "measures_meter", "serials", "hybrid", "connection", "online"), "sub_records": ()},
    "chargers": {"structural": ("device_id", "serves_cars", "connection"), "sub_records": ()},
    "cars": {"structural": ("device_id", "charged_by"), "sub_records": ()},
    "meters": {"structural": ("device_id", "direction"), "sub_records": ("tariff",)},
    "forecasts": {"structural": ("device_id", "kind"), "sub_records": ()},
    "programmes": {"structural": ("device_id", "kind", "meter"), "sub_records": ()},
}


def _clean_string(value):
    """A vendor descriptor string, or None if it is not one.

    Length-capped and free of "@" so an address, an email or a pasted blob cannot ride in on
    a descriptive field. Vendor model and firmware strings are comfortably inside the cap.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_STRING or "@" in value:
        return None
    return value


def _clean_number(value):
    """A numeric or boolean fact, or None. Strings are refused however numeric they look."""
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    return None


def _clean_percent(value):
    """A percentage above 0 and up to 100, or None. Bools are refused, unlike _clean_number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 < value <= 100 else None


def _clean_token(value):
    """A vocabulary token (lower case, no spaces), or None."""
    return value if isinstance(value, str) and VOCAB_RE.match(value) else None


def _clean_scalar(value):
    """Any scalar, for account_ids - an identifier may be a string or a number - with strings held to MAX_STRING.

    The cap is the container's value-side backstop: identifiers are published as reported, and the
    credential check is by key name only, so a blob pasted under an innocent key (a token, say) is
    dropped here like an over-long info string. Every real identifier fits - an MPAN, an account
    number, a 36-character UUID.
    """
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else None
    return value if isinstance(value, (int, float, bool)) else None


def _clean_bool(value):
    """A True/False fact, or None. Numbers are refused: 1 is not a capability statement."""
    return value if isinstance(value, bool) else None


def _clean_minutes(value):
    """A positive whole number of minutes, or None. Bools are refused: True is not a duration."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _clean_descriptor_value(value):
    """A descriptor's fixed stand-in value: a number, a bool, or a string passing the info-string guard.

    entities is published unredacted in dumps users post to public issues, so a stand-in string is held
    to the same length cap and "@" ban as an info string - free text cannot ride in as a "value".
    """
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    return _clean_string(value)


MAX_OPTIONS = 256


def _clean_option_list(value):
    """A select's legal option list: bounded strings, capped at MAX_OPTIONS entries, or None.

    Not vocabulary tokens - real select options look like "00:30" or "PauseCharge", which the
    lowercase-token pattern would reject outright.
    """
    if not isinstance(value, list):
        return None
    return [option for option in (_clean_string(entry) for entry in value[:MAX_OPTIONS]) if option is not None]


def _clean_measure_or_tokens(value):
    """A coverage fact: a number, a boolean, or a list of vocabulary tokens (e.g. forecast variants), or None."""
    cleaned = _clean_number(value)
    if cleaned is not None:
        return cleaned
    if isinstance(value, list):
        return [token for token in (_clean_token(entry) for entry in value) if token is not None]
    return None


# Descriptor field name -> cleaner. access, entity_id and value are required/alternative fields and are
# handled in _clean_descriptor; every field here is optional and dropped rather than disqualifying.
DESCRIPTOR_FIELD_CLEANERS = {
    "domain": _clean_token,
    "unit": _clean_string,
    "device_class": _clean_string,
    "min": _clean_number,
    "max": _clean_number,
    "step": _clean_number,
    "step_percent_of_capacity": _clean_percent,
    "precision": _clean_number,
    "options": _clean_option_list,
    "format": _clean_string,
    "invert": _clean_bool,
}


def _clean_descriptor(value):
    """One entity descriptor: access required, exactly one of entity_id and value, every other field cleaned by its own declared type.

    entities is a "clear" container, republished unredacted into debug dumps users post to public
    GitHub issues, so a field is kept only if it fits its type - free text cannot ride in on unit,
    device_class or options just because the container's name sounds safe.

    access says whether Predbat writes the setting ("rw") or only reads it ("r"); the coordinator will
    configure from it, so a descriptor without one is dropped rather than guessed. entity_id binds the
    setting to an HA entity; value is a fixed stand-in where no entity exists (a PV-less inverter's
    pv_power of 0). Both, or neither, is ambiguous and dropped.
    """
    if not isinstance(value, dict) or value.get("access") not in ACCESS_VALUES:
        return None
    has_entity = isinstance(value.get("entity_id"), str)
    has_value = value.get("value") is not None
    if has_entity == has_value:
        return None
    if has_entity:
        kept = {"entity_id": value["entity_id"], "access": value["access"]}
    else:
        stand_in = _clean_descriptor_value(value["value"])
        if stand_in is None:
            return None
        kept = {"value": stand_in, "access": value["access"]}
    for field, cleaner in DESCRIPTOR_FIELD_CLEANERS.items():
        if field in value and value[field] is not None:
            cleaned = cleaner(value[field])
            if cleaned is not None:
                kept[field] = cleaned
    return kept


def _clean_extra_descriptors(value):
    """An extra_entities value: a non-empty list of entity descriptors (_clean_descriptor, entity_id only), or None.

    Each entry names one more entity to count in a summed setting (a meter this inverter reads beside its own), so a
    value stand-in adds nothing and is refused. Any entry that fails refuses the whole list rather than keeping part of
    it: a half-valid list would count part of a meter.
    """
    if not isinstance(value, list) or not value:
        return None
    cleaned = []
    for entry in value:
        descriptor = _clean_descriptor(entry)
        if descriptor is None or "entity_id" not in descriptor:
            return None
        cleaned.append(descriptor)
    return cleaned


# container name -> value cleaner applied per key. Every container is published as reported: identifiers
# are not secret (maintainer decision, 2 Nov 2026), so there is no pseudonymised class any more - see Redactor.
CONTAINER_SPEC = {
    "hardware_ids": _clean_string,
    "account_ids": _clean_scalar,
    "info": _clean_string,
    "ratings": _clean_number,
    "coverage": _clean_measure_or_tokens,
    "entities": _clean_descriptor,
    "extra_entities": _clean_extra_descriptors,
    "capabilities": _clean_bool,
}

# Containers whose keys are a closed set - anything else is dropped and logged
CONTAINER_KEYS = {"capabilities": CAPABILITY_KEYS + tuple(OPTIONAL_CAPABILITY_DEFAULTS), "extra_entities": SUMMED_SETTINGS}

# An email address anywhere in a string: the one kind of personal data the published catalogue withholds
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+")
EMAIL_PLACEHOLDER = "<email>"


class Redactor:
    """Removes email addresses from an assembled catalogue - the only thing the published document withholds.

    Identifiers are not secret (maintainer decision, 2 Nov 2026): hardware serials, account, site,
    plant and system ids, charger ids and location are all published exactly as the components
    reported them. Replacing them with tokens broke the records for the very reader they exist for - a
    tokenised entity id is a dead end for anything that re-binds configuration from a record - and
    an identifier shape guard kept mistaking ordinary values (a Sigenergy system-id slug, a firmware
    build hash) for misfiled ones.

    Credentials never get this far: validation refuses any field whose name reads as one
    (is_secret_key), in every container. What is left to withhold is an email address a component
    put into a value or a dict key - a login identifier in a device_id, say - which this replaces
    with EMAIL_PLACEHOLDER wherever it appears.
    """

    def redact(self, catalogue):
        """Return a copy of an assembled catalogue with every email address replaced."""
        return self._walk(catalogue)

    def _walk(self, node):
        """Recursively copy a node, scrubbing every string - dict keys included."""
        if isinstance(node, dict):
            return {self._scrub(key) if isinstance(key, str) else key: self._walk(value) for key, value in node.items()}
        if isinstance(node, list):
            return [self._walk(entry) for entry in node]
        if isinstance(node, str):
            return self._scrub(node)
        return node

    @staticmethod
    def _scrub(text):
        """`text` with each email address in it replaced by EMAIL_PLACEHOLDER."""
        return EMAIL_RE.sub(EMAIL_PLACEHOLDER, text)


# The apps.yaml setting that overrides the inverter_hybrid rule (see Coordinator.hybrid_override()). Not inverter_hybrid
# itself: that is the Predbat switch's own CONFIG_ITEM, whose value get_arg() returns ahead of apps.yaml
HYBRID_OVERRIDE_KEY = "inverter_hybrid_override"
HYBRID_OVERRIDE_TRUE = ("true", "on", "yes", "enable", "enabled")
HYBRID_OVERRIDE_FALSE = ("false", "off", "no", "disable", "disabled")
# Strings that mean "not set" - YAML reads a bare None as the string "None"
HYBRID_OVERRIDE_UNSET = ("", "none", "null")


def hybrid_override_unset(value):
    """Whether an inverter_hybrid_override value or list entry means "not set": None, or an empty, "None" or "null" string."""
    return value is None or (isinstance(value, str) and value.strip().lower() in HYBRID_OVERRIDE_UNSET)


def hybrid_override_bool(value):
    """True or False for a boolean, or a string that spells one (true/false, on/off, yes/no, enable(d)/disable(d)); None for anything else."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        word = value.strip().lower()
        if word in HYBRID_OVERRIDE_TRUE:
            return True
        if word in HYBRID_OVERRIDE_FALSE:
            return False
    return None


def remembered_hybrid(report, previous):
    """The hybrid memory for one source after it files report: device_id -> last bool, from previous (that source's memory before).

    A record carrying a bool hybrid gives that value; a record without one keeps its device's previous value, if any;
    a device that is not in this report is dropped, so a removed inverter no longer counts.
    """
    known = {}
    for record in report.get("inverters", []):
        device_id = record.get("device_id")
        if not isinstance(device_id, str):
            continue
        if isinstance(record.get("hybrid"), bool):
            known[device_id] = record["hybrid"]
        elif isinstance(previous.get(device_id), bool):
            known[device_id] = previous[device_id]
    return known


def standby_line(entry, bindings):
    """The Info line for one bindings["standby"] entry: which source configures the device instead, and why."""
    active = next((slot for slot in bindings.get("inverters", []) if slot.get("slot") == entry.get("shadows")), {})
    shared = sorted(set(entry.get("serials") or []) & set(active.get("serials") or []))
    serial = shared[0] if shared else (entry.get("serials") or [entry.get("device_id")])[0]
    # Serials are compared casefolded; the line gives the one the standby record reported, in its own case
    serial = (entry.get("serial_names") or {}).get(serial, serial)
    slot = "-" if entry.get("shadows") is None else entry["shadows"]
    if entry.get("source") == entry.get("active_source"):
        # One component reporting a device both on its own and behind its EMS or Gateway: the EMS or Gateway drives it
        return "Coordinator: inverter slot {}: {} is reported by {} on its own and behind its {} - configured through the {}".format(slot, serial, entry["source"], entry.get("active_composition") or "gateway", entry.get("active_composition") or "gateway")
    # A record that gives no composition is a direct one (inverter_record() leaves an unset field out)
    if (entry.get("composition") or "direct") == (entry.get("active_composition") or "direct"):
        return "Coordinator: inverter slot {}: {} is reported by {} ({}) and {} ({}) - configured from {}".format(
            slot, serial, entry["active_source"], active.get("connection") or "-", entry["source"], entry.get("connection") or "-", entry["active_source"]
        )
    if entry["active_composition"] == "ems":
        # The source may well drive an EMS, once it is given the EMS as well as the inverters behind it (GivTCP: its endpoint in givtcp_rest)
        reason = "as {} does not report the EMS itself".format(entry["source"])
    else:
        reason = "{} cannot drive it as {} yet".format(entry["source"], entry["active_composition"])
    return "Coordinator: inverter slot {}: {} is reported by {} as {} but by {} as {} - configured from {}, {}".format(
        slot, serial, entry["source"], entry.get("composition") or "direct", entry["active_source"], entry["active_composition"], entry["active_source"], reason
    )


class Coordinator:
    """Collects component discovery reports and assembles them into one catalogue.

    Thread-safe: components report from their own threads while assembly runs on the main
    thread at startup.

    Two locks, always taken in this order and never the other way round: configure_lock (an RLock,
    held for a whole configure() pass - build, replay and check) and then lock (held only briefly, to
    read or replace the stored reports and opt-ins). report(), allow_automatic() and allow_automatic_chargers()
    release lock before they call configure(), so a component thread reporting while another thread is part way through a
    pass waits for that pass to finish and then runs its own.
    """

    def __init__(self, base):
        """Create an empty coordinator."""
        self.base = base
        self.log = base.log
        self.lock = threading.Lock()
        self.configure_lock = threading.RLock()
        # Automatic configuration: component name -> its allow_automatic() options, the last bindings
        # built (None before the first pass) and their device_id -> slot map
        self.automatic = {}
        self.bindings = None
        self.slot_map = {}
        # capture_baseline() of the live args on the first pass, before anything was replayed: the serials are
        # scanned in it, and its BASELINE_OVER_SNAPSHOT settings stand in for the snapshot's raw entries (see configure())
        self.args_baseline = None
        # The snapshot's ge_cloud_serial as the first pass expanded it (slot 0's serial, see _configure_pass())
        self.ge_cloud_serial_baseline = None
        # The car pass: component name -> its allow_automatic_chargers() options, the last placement (None before the
        # first pass), capture_baseline() of CAR_SETTINGS before the first, the value last written to each car setting,
        # the number of chargers ahead of the hand-wired entries in each setting that has any, and (component name, device_id)
        # -> (car or None, when that answer was given) for charger_car()
        self.chargers = {}
        self.car_placement = None
        self.car_baseline = None
        self.car_written = {}
        self.car_hand_wired_after = {}
        # Set by the first configure() from outside, when the integrations have started: until then the next charger to join
        # can change what a car list says, so nothing is said about the entries in apps.yaml
        self.car_notes_ready = False
        self.car_answers = {}
        self.warned = set()
        # The error each configuration pass last failed with, by pass name, until it next works: an integration that has
        # not been told its charger's car opts in again every cycle, and each one runs a pass
        self.pass_failures = {}
        # Info lines already logged by _note_once(), so a pass repeating the same situation stays quiet
        self.noted = set()
        # The inverter_hybrid value apply_hybrid() last scheduled a write of, until the setting holds it (None: nothing pending)
        self.hybrid_pending = None
        # The last bool each reported inverter record gave for hybrid, by component name then device_id: a record whose
        # hybrid goes missing keeps its last value while its source still reports it (see hybrid_decision())
        self.hybrid_known = {}
        self.reports = {}
        # UTC ISO-8601 timestamp of the last report(), by component name - surfaced as
        # "reported_at" for a status "ok" component in _component_status(). Kept apart from
        # self.reports rather than folded into the cleaned report dict, since it describes when
        # the coordinator heard from the component, not anything the component itself reported.
        self.reported_at = {}
        # The most recently assembled document, kept for in-process introspection only - neither
        # catalogue() nor catalogue_raw() read this any more, since both re-assemble on every call
        # (see catalogue()'s docstring for why a frozen snapshot missed every report filed after
        # the original startup-barrier assemble() call).
        self.assembled = None

    def report(self, component_name, report):
        """Validate and store one component's discovery report, replacing any previous one; a changed report re-runs configure() (opted in, for inverters or chargers) and apply_hybrid() (always)."""
        cleaned = validate_report(report, component_name, self.log)
        with self.lock:
            changed = self.reports.get(component_name) != cleaned
            self.reports[component_name] = cleaned
            self.hybrid_known[component_name] = remembered_hybrid(cleaned, self.hybrid_known.get(component_name, {}))
            self.reported_at[component_name] = datetime.now(timezone.utc).isoformat()
            opted_in = component_name in self.automatic or component_name in self.chargers
        counts = ", ".join("{} {}".format(len(cleaned.get(section, [])), section) for section in SECTION_SPEC if cleaned.get(section))
        self.log("Coordinator: {} reported {}".format(component_name, counts or "nothing"))
        # Outside lock: configure() takes configure_lock first and lock only briefly inside it
        if opted_in and changed:
            self._configure()
        # Every changed report, opted in or not: the hybrid rule is site-wide and does not depend on slot configuration
        if changed:
            self.apply_hybrid()

    def allow_automatic(self, component_name, skip_settings=(), keep_user_settings=(), include_pv_only=False, reset_settings=(), match_account_ids=False, match_own_entities=False):
        """Opt a component in to automatic configuration by the coordinator; returns True, as the coordinator will configure it.

        The options are stored under the component's name and a pass runs at once. skip_settings are left exactly
        as args hold them; keep_user_settings yield to an apps.yaml value at the slot; include_pv_only lets records
        with no inverter_type contribute pv_power and pv_today. A per-inverter setting a slot's record does not bind keeps
        the user's own value there (bindings._fill_user_fallbacks()), except reset_settings, which are cleared whatever
        apps.yaml gives. match_account_ids is for a component whose entities are named by an account id (a SolaX plant,
        an Enphase site) rather than a serial: an inverter slot configured by hand that names one of its records' account
        ids is taken over, as one naming the serial is. Off by default, so a component's account_ids never take a slot over
        unless it says they name its entities. match_own_entities is for a component whose entities carry no serial or account
        id at all (Teslemetry's predbat_teslemetry_*): an inverter slot configured by hand that binds one of the entity ids its
        record binds is taken over, as only that component publishes them. Off by default.
        """
        options = {
            "skip_settings": frozenset(skip_settings or ()),
            "keep_user_settings": frozenset(keep_user_settings or ()),
            "include_pv_only": bool(include_pv_only),
            "reset_settings": frozenset(reset_settings or ()),
            "match_account_ids": bool(match_account_ids),
            "match_own_entities": bool(match_own_entities),
        }
        with self.lock:
            self.automatic[component_name] = options
        self._configure()
        return True

    def allow_automatic_chargers(self, component_name, keep_user_settings=(), keep_resolved_user_settings=(), first=False, device_ids=None):
        """Opt a component's chargers in to the car settings; returns True, as the coordinator will write them. A pass runs at once.

        Separate from allow_automatic(), as a component with both puts them behind different switches. keep_user_settings yield
        to what apps.yaml writes and keep_resolved_user_settings to a value that resolved (car_bindings.kept_settings()); first
        puts its chargers ahead of the others'; device_ids are the only records it offers, None for all of them.
        """
        options = {
            "keep_user_settings": frozenset(keep_user_settings or ()),
            "keep_resolved_user_settings": frozenset(keep_resolved_user_settings or ()),
            "first": bool(first),
            "device_ids": None if device_ids is None else frozenset(device_ids),
        }
        with self.lock:
            self.chargers[component_name] = options
        self._configure()
        return True

    def charger_car(self, component_name, device_id):
        """(car, when given) for one charger, car None when it has no car; None when it has not been told either way.

        Not told: the component has not opted in, the device is not in its report, or it waits for an entity. The time is the
        start of the cycle (now_utc) in which this charger's answer last changed, to compare with car_plan_published.
        """
        with self.lock:
            if component_name not in self.chargers:
                return None
            records = (self.reports.get(component_name) or {}).get("chargers", [])
            if not any(record["device_id"] == device_id for record in records):
                return None
            return self.car_answers.get((component_name, device_id))

    def car_pass_failed(self):
        """Whether the last car pass failed and was undone, so the car settings may still name a charger that has gone (see retry_car_pass())."""
        return CAR_PASS in self.pass_failures

    def retry_car_pass(self, component_name):
        """Run another pass if the last car pass failed and this component has opted its chargers in.

        ComponentBase.refresh_discovery() calls this each cycle its report has not changed, as nothing else would then run one.
        """
        with self.lock:
            opted_in = component_name in self.chargers
        if opted_in and self.car_pass_failed():
            self._configure()

    def automatic_skip_settings(self, component_name):
        """The skip_settings held for a component that has opted in, or None when it has not (see allow_automatic())."""
        with self.lock:
            options = self.automatic.get(component_name)
            return None if options is None else options["skip_settings"]

    def configure(self):
        """An automatic configuration pass for a host, once the integrations have started (predbat.py's start up). Never raises.

        See _configure(), which a component's own report or opt-in runs. From here on the car pass also says which
        apps.yaml entries it replaced or kept.
        """
        self.car_notes_ready = True
        self._configure()

    def _configure(self):
        """One automatic configuration pass: build the bindings, replay what differs into args, then check. Never raises.

        The inverter pass runs once a component has opted in (allow_automatic()), then the car pass (_car_pass()) once one
        has opted in its chargers (allow_automatic_chargers()). Runs on whichever thread triggered it, under configure_lock for the whole pass. A pass
        with nothing new writes nothing and logs nothing.

        The first pass keeps a baseline: a copy of the live binding and limited settings and inverter_type, before anything
        is replayed, with {name} templates expanded as get_arg reads them (capture_baseline()). Every pass scans it for a manual slot's serials - replay rewrites the live entries at
        every slot it takes over or clears, so a scan of live args would let such a slot come back on the next pass -
        and hands bindings.py the snapshot with the baseline's SUMMED_SETTINGS and LIMITED_SETTINGS in place of its own,
        since args_from_apps_yaml is taken before Predbat resolves re: patterns, and it holds {name} templates unexpanded,
        which the baseline has expanded. For the same reason a re: entry of any other per-inverter list is given as the
        baseline resolved it, where it did.

        A failure is logged as a warning and the writes the pass had already made are undone, so args are as they
        were before it; the bindings stay as the last good pass left them. Every call ends with apply_hybrid(), even
        with nothing opted in, so the startup passes apply an inverter_hybrid_override on a site with no report.
        """
        with self.lock:
            inverters, chargers = bool(self.automatic), bool(self.chargers)
        if inverters or chargers:
            with self.configure_lock:
                # Each pass is undone on its own, so a failure in one leaves the other's writes
                if inverters:
                    self._run_pass(self._configure_pass, "automatic configuration")
                if chargers:
                    self._run_pass(self._car_pass, CAR_PASS)
        self.apply_hybrid()

    def _run_pass(self, configure_pass, name):
        """Run one configuration pass, undoing its writes if it raises. Never raises. The same failure over and over is logged once."""
        before = {}
        try:
            configure_pass(before)
            self.pass_failures.pop(name, None)
        except Exception as e:
            if self.pass_failures.get(name) != str(e):
                self.pass_failures[name] = str(e)
                self.log("Warn: Coordinator: {} failed: {}".format(name, e))
            self._undo(before)

    def inverter_records(self, source):
        """A deep copy of one source's validated inverter records, in report order; [] when it has not reported."""
        with self.lock:
            report = self.reports.get(source) or {}
            return copy.deepcopy(report.get("inverters", []))

    def charger_records(self, source):
        """A deep copy of one source's validated charger records, in report order; [] when it has not reported."""
        with self.lock:
            report = self.reports.get(source) or {}
            return copy.deepcopy(report.get("chargers", []))

    def hybrid_override(self):
        """inverter_hybrid_override from apps.yaml: None when unset, True or False, or a list by inverter slot of True, False or None.

        Read through get_arg() under its own name - never inverter_hybrid, whose CONFIG_ITEM (the switch) get_arg()
        answers first. A boolean string (on, off, yes, no and the like) counts as the boolean, and None, "None", "null"
        or an empty string as not set. A value that is neither
        a boolean nor a list is ignored, and so is a list entry that is not a boolean or None (it becomes None), each
        with one Warn line naming the key.
        """
        raw = self.base.get_arg(HYBRID_OVERRIDE_KEY, None)
        if hybrid_override_unset(raw):
            return None
        if isinstance(raw, (list, tuple)):
            entries = []
            for index, entry in enumerate(raw):
                value = hybrid_override_bool(entry)
                if value is None and not hybrid_override_unset(entry):
                    self._warn_once("{}[{}] in apps.yaml is {!r}, not true, false or None - ignored".format(HYBRID_OVERRIDE_KEY, index, entry))
                entries.append(value)
            return entries
        value = hybrid_override_bool(raw)
        if value is None:
            self._warn_once("{} in apps.yaml is {!r}, not true, false or a list of them - ignored".format(HYBRID_OVERRIDE_KEY, raw))
        return value

    def hybrid_decision(self):
        """The site's inverter_hybrid value and what decides it: _hybrid_decide() without its single-override flag."""
        value, deciders, _single = self._hybrid_decide()
        return value, deciders

    def _hybrid_decide(self):
        """(value, deciders, single): the site's inverter_hybrid value from inverter_hybrid_override and the stored reports.

        A single inverter_hybrid_override (True or False) decides alone: (value, ["inverter_hybrid_override in
        apps.yaml"], True), and the records are not read. Otherwise single is False and the value comes from the records,
        with a list override's True/False entry i standing in for slot i: it replaces the verdict of the discovered
        record bound there, or for a manual slot counts as that inverter's verdict, named "inverter_hybrid_override[i]",
        whether or not any component is automatic. A free slot, or one past the slots, takes nothing. With no bindings
        (no component opted in) the manual slots are the apps.yaml inverters, 0 to num_inverters - 1.

        Of the records, only reports whose automatic is true count (a component the user has not asked to configure automatically
        does not change Predbat's settings), and only their driven records (with an inverter_type; PV-only records do
        not count). A record's value is its hybrid, or when that is missing the last bool the same device gave in an
        earlier report from the same source (hybrid_known): a component that loses the value on one reply does not
        flip the switch, while a device that has left its source's report is forgotten. Any verdict False -> False,
        decided by those device_ids (and override entries); otherwise any True -> True; otherwise (None, []), which
        leaves the switch alone. Reports are read in component-name order, records in report order, then the list
        override's entries in slot order.
        """
        override = self.hybrid_override()
        if isinstance(override, bool):
            return override, ["{} in apps.yaml".format(HYBRID_OVERRIDE_KEY)], True
        slot_overrides = {index: value for index, value in enumerate(override or []) if isinstance(value, bool)}
        with self.lock:
            reports = [(self.reports[name], dict(self.hybrid_known.get(name, {}))) for name in sorted(self.reports)]
            bindings = self.bindings
        slots = slot_map(bindings)
        found = {False: [], True: []}
        for report, known in reports:
            if not report.get("automatic"):
                continue
            for record in report.get("inverters", []):
                if not (isinstance(record.get("inverter_type"), str) and record["inverter_type"].strip()):
                    continue
                if slots.get(record.get("device_id")) in slot_overrides:
                    continue
                value = record.get("hybrid") if isinstance(record.get("hybrid"), bool) else known.get(record.get("device_id"))
                if isinstance(value, bool):
                    found[value].append(record["device_id"])
        if slot_overrides:
            if bindings is not None:
                occupied = {index for index, entry in enumerate(bindings.get("inverters", [])) if entry.get("origin") in ("manual", "discovered")}
            else:
                try:
                    occupied = set(range(int(self.base.get_arg("num_inverters", 1))))
                except (TypeError, ValueError):
                    occupied = {0}
            for index in sorted(slot_overrides):
                if index in occupied:
                    found[slot_overrides[index]].append("{}[{}]".format(HYBRID_OVERRIDE_KEY, index))
        for value in (False, True):
            if found[value]:
                return value, found[value], False
        return None, [], False

    def apply_hybrid(self):
        """Set Predbat's inverter_hybrid switch from hybrid_decision() when it differs from the setting and from a write still pending. Never raises.

        Does nothing until the base has an HA interface (ha_interface is None until the HA component starts). The
        write goes through ha_interface.set_state_external() - the path a component uses, which changes the setting the
        planner reads - and is scheduled, never awaited here (see _schedule_hybrid_write()). The value is held as pending
        while the write is in flight - until it completes, or the setting is seen to equal it - so a second changed report
        before the write lands does not send it again, while a user's later change is corrected on the next one.
        """
        base = self.base
        if base.ha_interface is None:
            return
        scheduled = None
        try:
            value, device_ids, single = self._hybrid_decide()
            current = base.get_arg("inverter_hybrid", True)
            with self.lock:
                if self.hybrid_pending is not None and current == self.hybrid_pending:
                    self.hybrid_pending = None
                if value is None or value == current or value == self.hybrid_pending:
                    return
                self.hybrid_pending = value
                scheduled = value
            if single:
                reason = "{}"
            elif value:
                reason = "{} reports it is a hybrid inverter" if len(device_ids) == 1 else "{} report they are hybrid inverters"
            else:
                reason = "{} reports it is not a hybrid inverter" if len(device_ids) == 1 else "{} report they are not hybrid inverters"
            self.log("Coordinator: inverter_hybrid set {} - {}".format("on" if value else "off", reason.format(", ".join(device_ids))))
            self._schedule_hybrid_write("switch.{}_inverter_hybrid".format(base.prefix), value)
        except Exception as e:
            self._hybrid_write_failed(e, scheduled)

    def _hybrid_write_done(self, value):
        """A write of value has completed: it is no longer pending, unless a newer write has replaced it."""
        with self.lock:
            if self.hybrid_pending is not None and self.hybrid_pending == value:
                self.hybrid_pending = None

    def _hybrid_write_failed(self, error, value):
        """Log a failed inverter_hybrid write of value and drop it from pending (only if still the pending one), so a later changed report tries again."""
        self._hybrid_write_done(value)
        self.log("Warn: Coordinator: could not set inverter_hybrid: {}".format(error))

    def _schedule_hybrid_write(self, entity_id, value):
        """Run set_state_external(entity_id, value) without awaiting it here.

        The coordinator runs on whichever thread reported: a component's, inside that component's running event loop,
        or the main thread, inside Predbat's loop - which sleeps between timer ticks and so cannot be relied on to run
        a task handed to it. With a loop running in this thread the write therefore goes to a thread of its own:
        base.create_task() (hass.py: a new thread running the coroutine to completion with its own loop, as every
        component is started), or a plain thread on a base without one (the command-line harness). With no loop running
        in this thread (the harness, the unit tests) it runs to completion here on a private loop, which leaves the
        thread's own event loop setting alone.
        """

        async def write():
            """The write, its failure logged rather than raised; either way it is no longer pending once it completes."""
            try:
                await self.base.ha_interface.set_state_external(entity_id, value)
            except Exception as e:
                self._hybrid_write_failed(e, value)
                return
            self._hybrid_write_done(value)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(write())
            finally:
                loop.close()
            return
        coro = write()
        try:
            create_task = getattr(self.base, "create_task", None)
            if callable(create_task):
                create_task(coro, name="coordinator_inverter_hybrid")
            else:
                threading.Thread(target=asyncio.run, args=(coro,), name="coordinator_inverter_hybrid").start()
        except Exception:
            coro.close()
            raise

    def _configure_pass(self, before):
        """The body of configure(): build, replay, then log and check what changed. `before` collects each written setting's prior value."""
        snapshot = self.base.args_from_apps_yaml
        args = self.base.args
        if self.args_baseline is None:
            self.args_baseline = capture_baseline(args, self._read_arg)
            # ge_cloud_serial names slot 0's inverter, and the templates write it as {geserial} too. Expanded once, with the
            # baseline, so a template that cannot resolve is logged once rather than on every pass; nothing writes it back to args
            serial = snapshot.get("ge_cloud_serial")
            self.ge_cloud_serial_baseline = expand_template(serial, self._read_arg("ge_cloud_serial"), args) if _template_fields(serial) is not None else serial
        baseline = copy.deepcopy(self.args_baseline)
        apps_yaml = {key: value for key, value in snapshot.items() if key not in BASELINE_OVER_SNAPSHOT}
        apps_yaml.update({setting: baseline[setting] for setting in BASELINE_OVER_SNAPSHOT if setting in baseline})
        # A per-inverter list's re: entry Predbat had resolved by the first pass is that entity: an inverter that joins
        # later takes the snapshot's entry for its slot (bindings._discovered_value()). One that did not resolve stays a
        # re: pattern in the snapshot, and that slot is left unset (bindings._unresolved_at_slot())
        for setting in BINDING_SETTINGS - set(BASELINE_OVER_SNAPSHOT):
            if isinstance(apps_yaml.get(setting), list) and isinstance(baseline.get(setting), list):
                resolved = [slot_value(baseline[setting], index) for index in range(len(apps_yaml[setting]))]
                apps_yaml[setting] = [found if _unresolved(entry) and found is not None else entry for entry, found in zip(apps_yaml[setting], resolved)]
        if "ge_cloud_serial" in apps_yaml:
            apps_yaml["ge_cloud_serial"] = self.ge_cloud_serial_baseline

        with self.lock:
            automatic = dict(self.automatic)
            reports = dict(self.reports)
        # A component that opted in but has filed no report yet is left out: build_bindings keeps an absent source's
        # slots, and would otherwise warn that it reported no inverter before it had reported anything
        sources = [dict(automatic[name], name=name, records=list(reports[name].get("inverters", []))) for name in sorted(automatic) if name in reports]

        bindings, warnings = build_bindings(apps_yaml, args, sources, self.bindings, scan_args=baseline)
        limit_warnings, limit_infos = limit_messages(bindings, apps_yaml)
        for warning in warnings + limit_warnings:
            self._warn_once(warning)
        for info in limit_infos:
            self._note_once(info)
        written = replay_bindings(bindings, apps_yaml, args, self._recording_set_arg(before))
        changed_slots = self._changed_slots(written, before, bindings)
        self.bindings = bindings
        self.slot_map = slot_map(bindings)
        # Committed: from here on a failure leaves this pass's writes in place, matching the bindings just stored
        before.clear()
        # Every pass, not only one that wrote: a record can go on standby without changing what is bound
        for entry in bindings.get("standby", []):
            self._note_once(standby_line(entry, bindings))
        # Every pass, not only one that wrote: a component not opted in never triggers a pass, so one that reports
        # after the opted-in components are configured is only seen here; _warn_once keeps a repeat silent
        self._warn_unconverted(reports, automatic)
        if not written:
            return

        for index in sorted(changed_slots):
            entry = bindings["inverters"][index]
            self.log("Coordinator: inverter slot {} configured from {} ({})".format(index, entry["source"], entry["device_id"]))
        self._check(written, bindings, sources)

    def _car_pass(self, before):
        """Write the car settings and num_cars from the opted-in chargers. `before` collects each written setting's prior value.

        Only what differs is written, so a pass with nothing new writes and logs nothing. A last charger with a car leaves its
        values when it goes. With only chargers with no car, a setting none of them binds any more is put back as apps.yaml has it.
        """
        base = self.base
        args = base.args
        if self.car_baseline is None:
            self.car_baseline = capture_baseline(args, self._read_arg, CAR_SETTINGS)
        with self.lock:
            options = dict(self.chargers)
            reports = dict(self.reports)
        sources = [dict(options[name], name=name, records=reports[name].get("chargers", [])) for name in sorted(options) if name in reports]
        placement = place_chargers(sources)
        raw = base.args_from_apps_yaml
        baseline = copy.deepcopy(self.car_baseline)
        # What apps.yaml gives, not the live num_cars, which Octopus or Kraken may have raised for their own cars
        desired = desired_car_settings(placement, baseline, raw.get("num_cars"))
        kept = kept_settings(placement, sources, raw, baseline, desired)

        set_arg = self._recording_set_arg(before)
        written = dict(self.car_written)
        restored = []
        previous = self.car_placement or {}
        if not placement["cars"] and not previous.get("cars"):
            bound = {setting for entry in previous.get("energy_only", []) for setting in entry["entities"]}
            restored = [setting for setting in ENERGY_SETTINGS if setting in bound and setting not in desired]
        # A setting now left to the user goes back too, if a charger that has since gone had it written
        restored += [setting for setting in kept if setting not in restored]
        restored = [setting for setting in restored if setting in written and same_setting(args.get(setting), written[setting])]
        for setting in restored:
            set_arg(setting, self._apps_yaml_setting(setting))
            del written[setting]
        for setting, value in desired.items():
            if setting not in kept and not same_setting(args.get(setting), value):
                set_arg(setting, value)
                written[setting] = copy.deepcopy(value)

        live = self._read_arg("num_cars")
        num_cars = desired_num_cars(placement, live)
        if num_cars is not None:
            set_arg("num_cars", num_cars)

        # Every write has succeeded: commit, then say what was decided
        before.clear()
        self.car_written = written
        if restored:
            self.log("Coordinator: {} {} back to what apps.yaml gives".format(" and ".join(restored), "is" if len(restored) == 1 else "are"))
        hand_wired = [entry for entry in hand_wired_entries(placement, desired) if entry[0] not in kept] if self.car_notes_ready else []
        if self.car_notes_ready:
            self._note_car_overrides(raw, desired, kept, restored, {setting for setting, _, _ in hand_wired}, len(placement["cars"]))
        if num_cars is not None and raw.get("num_cars") is not None:
            self._note_once("Coordinator: num_cars raised from {} to {}".format(live, num_cars))
        for setting, car, entry in hand_wired:
            self._note_once("Coordinator: keeping your apps.yaml {} entry for car {}: {}".format(setting, car, entry))
        # Every pass, as for the inverters: a component not opted in never triggers one itself
        self._warn_unconverted_chargers(reports, options, placement)
        self._commit_car_answers(sources, placement)

    def _apps_yaml_setting(self, setting):
        """The value apps.yaml gives a setting, to put back: re: patterns resolved as auto_config() would now, templates as written, None when it gives none.

        Not the baseline's, which has lost a pattern whose entity was not there yet at the first pass.
        """
        base = self.base
        # The entity ids are listed first, as other threads publish new ones meanwhile
        matched, value = base.resolve_arg_re(setting, copy.deepcopy(base.args_from_apps_yaml.get(setting)), list(base.get_state_wrapper()))
        return value if matched else None

    def _note_car_overrides(self, raw, desired, kept, restored, hand_wired, chargers):
        """Record and log which apps.yaml car settings discovery replaced, once each.

        hand_wired are the settings that carried entries over after those of the first `chargers` cars: removing one of
        those lists, or an entry from it, would move a hand-wired car to a charger's number, so the usual advice is not given.
        """
        base = self.base
        overridden = getattr(base, "apps_yaml_overridden", None)
        if overridden is None:
            overridden = set()
        for setting in restored:
            overridden.discard(setting)
            self.car_hand_wired_after.pop(setting, None)
        for setting, value in desired.items():
            if setting in hand_wired:
                self.car_hand_wired_after[setting] = chargers
            else:
                self.car_hand_wired_after.pop(setting, None)
            if same_setting(raw.get(setting), value):
                overridden.discard(setting)
            elif setting in hand_wired and raw.get(setting) is not None:
                overridden.add(setting)
                # Fetch's car_charging_energy_check() words the one for car_charging_energy, as it does for every component
                if setting != "car_charging_energy":
                    self._note_once(hand_wired_note(setting, chargers))
            else:
                note_apps_yaml_override(base, self.log, setting, value, setting not in kept)

    def hand_wired_after(self, setting):
        """How many discovered chargers' entries come before the hand-wired ones kept in a car setting, None when it has none."""
        return self.car_hand_wired_after.get(setting)

    def _commit_car_answers(self, sources, placement):
        """Store the placement and each charger's answer for charger_car(), timing and logging only the answers that changed."""
        cars = car_map(placement)
        given = {(entry["source"], entry["device_id"]) for entry in placement["cars"]}
        waiting = {(entry["source"], entry["device_id"]) for entry in placement["waiting"]}
        answers = {}
        changed = []
        for source in sources:
            for record in source["records"]:
                key = (source["name"], record["device_id"])
                if key in waiting:
                    continue
                car = cars[record["device_id"]] if key in given else None
                old = self.car_answers.get(key)
                if old is not None and old[0] == car:
                    answers[key] = old
                    continue
                answers[key] = (car, self.base.now_utc)
                if car is not None:
                    changed.append((car, record["device_id"], source["name"]))
        with self.lock:
            self.car_placement = placement
            self.car_answers = answers

        for car, device_id, source in sorted(changed):
            self.log("Coordinator: car {} is charger {} ({})".format(car, device_id, source))
        for entry in placement["standby"]:
            self._note_once("Coordinator: charger {} ({}) is also reported by {} - configured through {}".format(entry["device_id"], entry["source"], entry["active_source"], entry["active_source"]))
        for entry in placement["waiting"]:
            self._note_once("Coordinator: charger {} ({}) is waiting for its entities before it is given a car".format(entry["device_id"], entry["source"]))
        for entry in placement["over_limit"]:
            self._warn_once("charger {} ({}) is over the limit of {} cars - not configured".format(entry["device_id"], entry["source"], PREDBAT_MAX_CARS))

    def _read_arg(self, setting):
        """setting as the base's get_arg reads it with {name} templates expanded: no HA lookup (indirect off), no API override; None when that read fails."""
        try:
            return self.base.get_arg(setting, indirect=False, can_override=False)
        except Exception:
            return None

    def _note_once(self, text):
        """Log an Info line the first time its text is seen in this coordinator's life."""
        if text not in self.noted:
            self.noted.add(text)
            self.log(text)

    def standby_records(self, source):
        """A deep copy of one source's standby entries from the last automatic configuration pass ([] before any pass)."""
        with self.lock:
            entries = (self.bindings or {}).get("standby", [])
            return copy.deepcopy([entry for entry in entries if entry.get("source") == source])

    def _warn_once(self, text):
        """Log a warning the first time its text is seen in this coordinator's life; passes repeat them while the situation lasts."""
        if text not in self.warned:
            self.warned.add(text)
            self.log("Warn: Coordinator: " + text)

    def _recording_set_arg(self, before):
        """base.set_arg, recording each setting's value before this pass first writes it into `before`."""
        args = self.base.args
        set_arg = self.base.set_arg

        def record(arg, value, index=None):
            """Note arg's prior value once, then write through to base.set_arg."""
            if arg not in before:
                before[arg] = copy.deepcopy(args[arg]) if arg in args else _ABSENT
            if index is None:
                set_arg(arg, value)
            else:
                set_arg(arg, value, index=index)

        return record

    def _undo(self, before):
        """Put back the args a failed pass wrote, directly rather than through set_arg, which may be what failed."""
        try:
            for arg, value in before.items():
                if value is _ABSENT:
                    self.base.args.pop(arg, None)
                else:
                    self.base.args[arg] = value
            # What set_arg itself would have done after changing args (userinterface.py)
            invalidate = getattr(self.base, "_invalidate_log_secret_pattern", None)
            if before and callable(invalidate):
                invalidate()
        except Exception as e:
            self.log("Warn: Coordinator: could not undo a failed automatic configuration pass: {}".format(e))

    def _changed_slots(self, written, before, bindings):
        """The discovered slots this pass wrote: an indexed write's slot, and for a whole-value write to a slot-indexed setting each slot whose entry changed.

        A write to a LIMITED_SETTINGS member, indexed or whole, names a slot only where the limit Predbat reads for it changed.

        A compact summed list (load_today and the like) leaves unbound slots out, so its index is not a slot
        and its writes name no slot here.
        """
        entries = bindings.get("inverters", [])
        slots = set()
        for setting, index in written:
            if setting in COMPACT_SETTINGS:
                continue
            if index is not None and setting not in LIMITED_SETTINGS:
                candidates = [index]
            elif setting in SLOT_INDEXED_SETTINGS:
                old = before.get(setting)
                old = None if old is _ABSENT else old
                new = self.base.args.get(setting)
                candidates = range(len(entries)) if index is None else [index]
                if setting in LIMITED_SETTINGS:
                    # Even an indexed write: filling a missing entry with Predbat's default changes nothing it reads
                    candidates = [slot for slot in candidates if self._limit_changed(setting, old, new, slot)]
                else:
                    candidates = [slot for slot in candidates if slot_value(old, slot) != slot_value(new, slot)]
            else:
                candidates = []
            slots.update(slot for slot in candidates if slot < len(entries) and entries[slot].get("origin") == "discovered")
        return slots

    def _limit_changed(self, setting, old, new, slot):
        """Whether a write to a LIMITED_SETTINGS member changed what Predbat reads for one inverter.

        An old entry still written as a {name} template is compared by what it stood for, which the baseline holds.
        """
        default = LIMITED_SETTINGS[setting]
        was = _limit_entry(old, slot, default)
        if _template_fields(was) is not None:
            was = _limit_entry(self.args_baseline.get(setting), slot, default)
        return was != _limit_entry(new, slot, default)

    def _warn_unconverted(self, reports, automatic):
        """Warn about a component that configures inverters itself (automatic, with a driven inverter) alongside the opted-in ones."""
        if not automatic:
            return
        opted_in = ", ".join(sorted(automatic))
        for name in sorted(reports):
            report = reports[name]
            if name in automatic or not report.get("automatic"):
                continue
            if any(isinstance(record.get("inverter_type"), str) and record["inverter_type"].strip() for record in report.get("inverters", [])):
                self._warn_once("{} configures inverters itself and is not yet handled by discovery - running it alongside {} is not supported".format(name, opted_in))

    def _warn_unconverted_chargers(self, reports, opted_in, placement):
        """Warn about a component that sets up its own car charger alongside the opted-in ones that have a car, as both write the same settings.

        A report's automatic_chargers says whether its component writes them itself, and automatic where it does not say. One that
        hands its chargers over always says False: its report can be here before its opt-in (allow_automatic_chargers()).
        """
        placed = ", ".join(sorted({entry["source"] for entry in placement["cars"]}))
        if not placed:
            return
        for name in sorted(reports):
            report = reports[name]
            if name in opted_in or not report.get("automatic_chargers", report.get("automatic")):
                continue
            if any(record.get("serves_cars") for record in report.get("chargers", [])):
                self._warn_once(
                    "{} sets up its car charger itself and is not yet handled by discovery - running it alongside {} is not supported: only one of them is planned, and which one can change. "
                    "To plan both, turn off the automatic car charger setting of {} and add its charger to apps.yaml by hand, after the discovered ones".format(name, placed, name)
                )

    def _check(self, written, bindings, sources):
        """Call check_automatic_config(slots) on each opted-in component a write was attributed to, if it is running and defines one.

        A write at index i is attributed to the source of slot i. A whole-value write, or one to a compact summed
        list (whose index is not a slot), is attributed to every opted-in source. slots is the slot of each of the
        component's records with an inverter_type, in report order, None for one that got no slot. A checker that
        raises is logged and the pass stands.
        """
        entries = bindings.get("inverters", [])
        names = set()
        for setting, index in written:
            if index is None or setting in COMPACT_SETTINGS:
                names.update(source["name"] for source in sources)
            elif index < len(entries) and entries[index].get("source"):
                names.add(entries[index]["source"])
        components = self.base.components
        if not components:
            return
        for source in sources:
            if source["name"] not in names:
                continue
            component = components.get_component(source["name"])
            checker = getattr(component, "check_automatic_config", None) if component is not None else None
            if not callable(checker):
                continue
            slots = [self.slot_map.get(record["device_id"]) for record in source["records"] if isinstance(record.get("inverter_type"), str) and record["inverter_type"].strip()]
            try:
                checker(slots)
            except Exception as e:
                self.log("Warn: Coordinator: {} automatic configuration check failed: {}".format(source["name"], e))

    def assemble(self):
        """Merge every report into one catalogue, with a status per component and the observation layer.

        Unredacted: catalogue() is what consumers get. Cheap - a merge over a handful of dicts
        under a lock briefly held just to copy self.reports/self.reported_at - so it is safe to
        call on every catalogue()/catalogue_raw() request, not only once at the startup barrier
        (predbat.py, straight after every component has started or timed out): a component keeps
        reporting for the rest of the process's life (a retry, a rediscovered device, a changed
        tariff), and only re-assembling on every read lets that later work ever reach a dump.
        """
        with self.lock:
            reports = {name: report for name, report in self.reports.items()}
            reported_at = dict(self.reported_at)
        # Read once, and the slots derived from it, so they always belong to the same pass's bindings
        bindings = self.bindings
        slots = slot_map(bindings)
        placement = self.car_placement
        cars = car_map(placement) if placement else {}
        catalogue = {"schema_version": SCHEMA_VERSION, "generated": datetime.now(timezone.utc).isoformat(), "components": self._component_status(reports, reported_at)}
        for section in SECTION_SPEC:
            merged = []
            for name in sorted(reports):
                for record in reports[name].get(section, []):
                    entry = {"source": name}
                    entry.update(record)
                    if section == "inverters" and entry.get("device_id") in slots:
                        entry["slot"] = slots[entry["device_id"]]
                    if section == "chargers" and entry.get("device_id") in cars:
                        entry["car"] = cars[entry["device_id"]]
                    merged.append(entry)
            catalogue[section] = merged
        catalogue["observations"] = {"conflicts": self._conflicts(catalogue), "resulting_config": self._resulting_config()}
        if bindings is not None:
            catalogue["observations"]["bindings"] = copy.deepcopy(bindings)
        self.assembled = catalogue
        return catalogue

    def _component_status(self, reports, reported_at):
        """A status for every component that reported, plus every one that was expected to and did not.

        Deliberately NOT a status for every component in the registry. COMPONENT_LIST holds 30
        components and five of them can report at all, so listing the registry made the map ~30
        entries of which a handful said anything - the rest were a static list already readable in
        components.py, restated on every dump and in sensor.predbat_discovery's attributes. Two
        kinds of entry are dropped, and they are dropped for the same reason: silence that carries
        no information.

        - A component the user never configured. Its absence from the map IS its status.
        - An active component with no build_discovery() at all - storage, web, db, ha and most of
          the rest. It is working exactly as intended and is never going to report, so "no_report"
          against it says nothing. This is what separates it from the entry below.

        What survives is the set worth reading: everything that reported, and everything that was
        capable of reporting and did not. That second group is the whole point - a component
        carrying a build_discovery() that never filed is either broken or starved, and it reads as
        an anomaly here precisely because its silent, reporter-less neighbours are gone.

        A "load_error" component is kept whatever it can do: construction failed, so there is no
        instance to ask about a reporter, and a component that would not build is an anomaly on any
        reading. Its status deliberately carries no message. components.load_error() is the raw
        str() of whatever exception construction raised, which is free text this document has no
        way to bound: every other value here reaches the catalogue through a typed container that
        cannot hold a name or a credential however the schema grows, and one unbounded string
        outside that boundary would be the single field a future component could leak a URL or an
        account value through into a dump attached to a public issue. The message is not lost -
        components.initialize() logs it (with a traceback for anything but an ImportError) - so a
        maintainer reading a bug report still has it, just not from this document.

        reported_at is a component-name -> ISO-8601 UTC timestamp snapshot, taken under the same
        lock as reports so the two agree with each other; it is only ever populated for a status
        "ok" component - one the coordinator has actually heard from. "automatic" is included only
        when the component's own report actually carried one (see validate_report()) - a component
        with no such concept (Solcast: solar-forecast sourcing is a plain apps.yaml choice, never
        something this catalogue auto-wires) must not have the catalogue claim `automatic: true`
        for it just because every OTHER field here defaults to something.
        """
        components = getattr(self.base, "components", None)
        names = components.get_all() if components else sorted(reports)
        out = {}
        for name in names:
            if name in reports:
                entry = {"status": "ok", "reported_at": reported_at.get(name)}
                if "automatic" in reports[name]:
                    entry["automatic"] = reports[name]["automatic"]
                entry["counts"] = {section: len(reports[name][section]) for section in SECTION_SPEC if reports[name].get(section)}
            elif components and components.load_error(name):
                entry = {"status": "load_error", "reported_at": None}
            elif components and components.is_active(name) and _can_report(components.get_component(name)):
                entry = {"status": "no_report" if components.is_alive(name) else "not_started", "reported_at": None}
            else:
                continue
            out[name] = entry
        return out

    def _conflicts(self, catalogue):
        """Collisions that today resolve silently by component ordering - recorded, never resolved.

        A duplicate_serial claim covers every serial a record speaks for, not only its own
        hardware_ids.serial: a gateway record names the gateway in hardware_ids and the batteries
        it fronts in the structural `serials` list (see gecloud.py's build_discovery). GE Cloud in
        gateway composition and GivTCP therefore claim the SAME physical battery under different
        record identities, which is exactly the collision this observation exists to count - and
        grouping on hardware_ids alone missed it, since the two never share a top-level serial.
        """
        conflicts = []
        serials = {}
        for record in catalogue["inverters"]:
            claimed = [record.get("hardware_ids", {}).get("serial")] + list(record.get("serials") or [])
            for serial in claimed:
                if serial:
                    serials.setdefault(str(serial).casefold(), set()).add(record["source"])
        for serial, sources in sorted(serials.items()):
            if len(sources) > 1:
                conflicts.append({"kind": "duplicate_serial", "serial": serial, "claimed_by": sorted(sources)})
        inverter_sources = sorted({record["source"] for record in catalogue["inverters"]})
        if len(inverter_sources) > 1:
            conflicts.append({"kind": "multiple_inverter_sources", "claimed_by": inverter_sources})
        import_sources = sorted({record["source"] for record in catalogue["meters"] if record.get("direction") == "import"})
        if len(import_sources) > 1:
            conflicts.append({"kind": "multiple_import_meters", "claimed_by": import_sources})
        charger_sources = {record["source"] for record in catalogue["chargers"]}
        car_sources = {record["source"] for record in catalogue["cars"]}
        if charger_sources and (car_sources - charger_sources):
            conflicts.append({"kind": "contested_car_slots", "claimed_by": sorted(car_sources | charger_sources)})
        return conflicts

    def _resulting_config(self):
        """What apps.yaml actually ended up as, so every dump compares discovered against configured."""
        return {key: self.base.get_arg(key, default) for key, default in (("num_inverters", None), ("num_cars", 0), ("inverter_type", None))}

    def catalogue(self):
        """The assembled catalogue with email addresses scrubbed (see Redactor). This is what every consumer gets.

        Re-assembles on every call rather than reusing whatever self.assembled last held. A report
        arrives from a component's own thread at any point in the process's life - a retry after a
        transient failure, a rediscovered inverter, a changed tariff or vehicle, a newly-discovered
        forecast site - and assemble() was previously called exactly once, at the startup barrier
        (see predbat.py), so none of that later work could ever reach a dump: catalogue() returned
        the same frozen document for the rest of the run. assemble() is a merge over a handful of
        dicts under a lock briefly held to copy self.reports, so redoing it on every debug dump or
        publish() call - its only two callers - costs milliseconds, not a measurable resource.
        """
        return Redactor().redact(self.assemble())

    def catalogue_raw(self):
        """The assembled catalogue as reported, email addresses included. In-process diagnostics only - never write this anywhere.

        Re-assembles on every call, consistent with catalogue() - see its docstring.
        """
        return self.assemble()

    def publish(self):
        """Publish a SUMMARY of the redacted catalogue as an entity, for HA users to glance at.

        Deliberately not the full catalogue: folding every section straight into the entity's
        attributes (as an earlier version of this method did via attributes.update(catalogue))
        puts every inverter's full entity-descriptor map into a Home Assistant entity's
        attributes, which the recorder stores to disk - tens of kilobytes of JSON per snapshot
        for an install with only a few inverters, bloating the user's database for data nothing
        reads back out of the entity. The full document already reaches its intended consumer
        through the debug dump (create_debug_yaml() -> coordinator.catalogue()); the web viewer
        that will eventually want the whole thing is out of scope for this release and, when
        built, should ask the coordinator directly rather than parse it back out of an HA
        entity's attributes - the better coupling anyway. Do not "helpfully" restore the section
        record lists here.

        The state is still the total record count, and the attributes still carry enough to be
        useful at a glance: schema_version, generated, a per-section count map, the components
        status map (small, and the first thing worth checking), and observations.conflicts
        (small, and the thing a maintainer most wants to spot) - never a section's record list.
        """
        catalogue = self.catalogue()
        counts = {section: len(catalogue.get(section, [])) for section in SECTION_SPEC}
        attributes = {
            "friendly_name": "Predbat discovery",
            "icon": "mdi:sitemap",
            "schema_version": catalogue.get("schema_version"),
            "generated": catalogue.get("generated"),
            "counts": counts,
            "components": catalogue.get("components", {}),
            "observations": {"conflicts": catalogue.get("observations", {}).get("conflicts", [])},
        }
        self.base.dashboard_item("sensor.{}_discovery".format(self.base.prefix), state=sum(counts.values()), attributes=attributes)


def _validate_container(container_name, value, component_name, section, log):
    """Clean one container's contents against its declared type, dropping and logging what does not fit.

    The credential guard applies to every container, not only the dict-shaped ones in
    CONTAINER_SPEC: an entities descriptor is keyed by Predbat's standard name, so that key is
    checked exactly like a hardware_ids or ratings key, and a vocabulary token stands in as its
    own key since a token list has no separate key/value split. No container can accept a key
    whose name trips is_secret_key(), however it is nested.
    """
    if container_name in VOCAB_CONTAINERS:
        if not isinstance(value, list):
            return None
        out = []
        for entry in value:
            token = _clean_token(entry)
            if token is None:
                continue
            if is_secret_key(token):
                log("Warn: Coordinator: {} {} {} token '{}' looks like a credential - refused".format(component_name, section, container_name, token))
                continue
            out.append(token)
        return out
    if not isinstance(value, dict):
        return None
    cleaner = CONTAINER_SPEC[container_name]
    allowed = CONTAINER_KEYS.get(container_name)
    out = {}
    for key, entry in value.items():
        if not isinstance(key, str):
            continue
        if is_secret_key(key):
            log("Warn: Coordinator: {} {} field '{}' looks like a credential - refused".format(component_name, section, key))
            continue
        if allowed is not None and key not in allowed:
            log("Warn: Coordinator: {} {}.{} is not a recognised key - dropped".format(component_name, container_name, key))
            continue
        cleaned = _clean_minutes(entry) if container_name == "capabilities" and key in CAPABILITY_MINUTE_KEYS else cleaner(entry)
        if cleaned is None:
            log("Warn: Coordinator: {} {}.{} value does not fit the container's type - dropped".format(component_name, container_name, key))
            continue
        out[key] = cleaned
    return out


def _validate_record(record, section, component_name, log):
    """Clean one record: its structural fields, its containers and any nested sub-records."""
    if not isinstance(record, dict) or not isinstance(record.get("device_id"), str):
        log("Warn: Coordinator: {} {} record without a device_id - dropped".format(component_name, section))
        return None
    spec = SECTION_SPEC[section]
    out = {}
    for field in spec["structural"]:
        if field not in record or record[field] is None:
            continue
        value = record[field]
        if field in BOOL_STRUCTURAL.get(section, ()):
            if isinstance(value, bool):
                out[field] = value
            else:
                log("Warn: Coordinator: {} {} {} is not a bool - dropped".format(component_name, section, field))
            continue
        if field == "connection":
            if value in CONNECTION_VALUES:
                out[field] = value
            else:
                log("Warn: Coordinator: {} {} connection {!r} is not local or cloud - dropped".format(component_name, section, value))
            continue
        if isinstance(value, list):
            out[field] = [entry for entry in value if isinstance(entry, str) and len(entry) <= MAX_STRING]
        elif isinstance(value, bool) or isinstance(value, (int, float)):
            out[field] = value
        elif isinstance(value, str) and len(value) <= MAX_STRING:
            out[field] = value
    for container_name in list(CONTAINER_SPEC) + list(VOCAB_CONTAINERS):
        if container_name in record:
            cleaned = _validate_container(container_name, record[container_name], component_name, section, log)
            if cleaned:
                out[container_name] = cleaned
    for sub_name in spec["sub_records"]:
        sub = record.get(sub_name)
        if isinstance(sub, dict):
            sub_out = {}
            for container_name in list(CONTAINER_SPEC) + list(VOCAB_CONTAINERS):
                if container_name in sub:
                    cleaned = _validate_container(container_name, sub[container_name], component_name, section, log)
                    if cleaned:
                        sub_out[container_name] = cleaned
            if sub_out:
                out[sub_name] = sub_out
    return out


def _can_report(component):
    """Whether this component instance is one the catalogue should ever expect a report from.

    A component opts in to discovery by defining build_discovery() - the same test
    ComponentBase.refresh_discovery() makes before doing anything. Anything else is working as
    intended by staying silent, so _component_status() leaves it out rather than filing a
    "no_report" against it.

    An instance that cannot be resolved at all (None) counts as reportable. is_active() is true
    exactly when get_component() returns a real object, so this should not arise in practice; if
    it ever does, a redundant line in the map costs a reader a moment, whereas wrongly hiding a
    component that failed to report costs them the bug.
    """
    return component is None or hasattr(component, "build_discovery")


def inverter_record(
    device_id,
    *,
    inverter_type=None,
    control=None,
    composition=None,
    measures_meter=None,
    serials=None,
    hybrid=None,
    connection=None,
    online=None,
    functions=None,
    capabilities=None,
    flags=None,
    effects=None,
    hardware_ids=None,
    account_ids=None,
    info=None,
    ratings=None,
    coverage=None,
    entities=None,
    extra_entities=None,
):
    """Assemble one inverters-section record, omitting every field that is unset or empty.

    The parameter list IS the inverters section's schema, spelled out rather than taken as
    **kwargs: a mistyped field name is then a TypeError a test catches at the call site, instead
    of a key that reaches validate_report() and is silently dropped from a user's dump. Every
    field after device_id is keyword-only for the same reason - fifteen optional parameters in a
    row are easy to slip by one, and inverter_record("x:1", "direct", True) would otherwise build
    inverter_type="direct", control=True without complaint.

    Unset fields are omitted rather than written as None, {}, [] or "". Every reporter previously
    carried its own `if info: record["info"] = info` ladder, which is how a record ends up
    carrying `"ratings": {}` in one component and omitting it in another. A falsy value that is
    real data is kept: a rating of 0 inside a container, and control=False, which is the fact
    "monitor-only" rather than an absence. Only None, an empty string and an empty container are
    dropped.

    Every container is copied, never stored as the caller's own object. refresh_discovery()
    compares each new build against the report it last filed, so a record holding a reporter's
    live list (serials=self.serials) would change whenever that list did, the rebuilt report
    would always compare equal to it, and the report would freeze at its first state. The copy is
    shallow - the top level only - which is enough because reporters build nested descriptor
    dicts fresh on every call rather than handing over long-lived ones.

    Tuples become lists because validate_report() keeps only a list for a structural or
    vocabulary field: a tuple `serials` or `functions` - a module-level constant, say - would be
    silently dropped from the catalogue. A set or frozenset becomes a sorted list for the same
    reason, sorted by string form so that a set mixing types cannot raise and withhold the whole
    report, and sorted because string hashing is randomised per process, so list(some_set) comes
    out in a different order after a restart and two dumps of the same hardware would diff for nothing.

    hybrid is True when the inverter is a hybrid (PV on its own DC inputs), False when it is not (AC coupled, or a
    battery-only unit) and None, left out, when the component cannot tell. False is a fact and is kept.

    connection is "local" or "cloud" (CONNECTION_VALUES): how this component reaches the device, a constant per component.
    online is whether this component currently holds fresh data for the device (no older than ONLINE_MAX_AGE); None, left
    out, means the component does not say.

    extra_entities is {summed setting: [entity descriptor, ...]}: more entities to count in that setting wherever this
    inverter is configured, beside the one entities binds - a third-party generator the inverter meters, say.
    """
    return _record(
        device_id,
        {
            "inverter_type": inverter_type,
            "control": control,
            "composition": composition,
            "measures_meter": measures_meter,
            "serials": serials,
            "hybrid": hybrid,
            "connection": connection,
            "online": online,
            "functions": functions,
            "capabilities": capabilities,
            "flags": flags,
            "effects": effects,
            "hardware_ids": hardware_ids,
            "account_ids": account_ids,
            "info": info,
            "ratings": ratings,
            "coverage": coverage,
            "entities": entities,
            "extra_entities": extra_entities,
        },
    )


def _record(device_id, fields):
    """One record from `device_id` and a field-name -> value dict, by the rules inverter_record() documents.

    Shared by every section's builder so the omit/copy/sort rules live in one place: None, an empty
    string and an empty container are left out; a bool is always kept; each container is copied;
    a set or tuple becomes a list, a set sorted by string form.
    """
    record = {"device_id": device_id}
    for name, value in fields.items():
        if isinstance(value, (set, frozenset)):
            value = sorted(value, key=str)
        elif isinstance(value, (list, tuple)):
            value = list(value)
        elif isinstance(value, dict):
            value = dict(value)
        # A bool is never dropped: it is not a str/list/dict, so control=False survives
        if value is None or (isinstance(value, (str, list, dict)) and not value):
            continue
        record[name] = value
    return record


def charger_record(device_id, *, serves_cars=None, hardware_ids=None, account_ids=None, info=None, ratings=None, entities=None, connection=None):
    """Assemble one chargers-section record, omitting every field that is unset or empty.

    The chargers counterpart of inverter_record(), with the same keyword-only schema-as-parameters
    design and the same omit/copy rules (see _record()). serves_cars names the car records this
    charger charges - a cross-link that may dangle. connection is as inverter_record()'s.
    """
    return _record(device_id, {"serves_cars": serves_cars, "hardware_ids": hardware_ids, "account_ids": account_ids, "info": info, "ratings": ratings, "entities": entities, "connection": connection})


def car_record(device_id, *, charged_by=None, flags=None, hardware_ids=None, info=None, ratings=None, entities=None):
    """Assemble one cars-section record, omitting every field that is unset or empty.

    The cars counterpart of inverter_record(). charged_by names the charger record that charges
    this car. A car the reporter knows nothing about carries flags ["stub"] - see
    charger_with_stub_car().
    """
    return _record(device_id, {"charged_by": charged_by, "flags": flags, "hardware_ids": hardware_ids, "info": info, "ratings": ratings, "entities": entities})


def charger_with_stub_car(device_id, *, hardware_ids=None, account_ids=None, info=None, entities=None, connection=None):
    """A (charger, car) record pair for a charger that knows nothing about the vehicle it charges.

    Predbat indexes cars, not chargers, so every charger is reported with a car even when the
    integration has no vehicle data at all. That car is a stub - device_id "{charger}:car", flags
    ["stub"] - cross-linked both ways. The marker is a flag rather than info.stub because info only
    holds strings, and validation dropped a boolean there (GH#5849).
    """
    car_device_id = "{}:car".format(device_id)
    charger = charger_record(device_id, serves_cars=[car_device_id], hardware_ids=hardware_ids, account_ids=account_ids, info=info, entities=entities, connection=connection)
    car = car_record(car_device_id, charged_by=device_id, flags=["stub"])
    return charger, car


def _bound_entity(entities, name, access=None):
    """The descriptor binding `name` to a real HA entity (not a value stand-in), optionally of one access, or None."""
    descriptor = entities.get(name)
    if not isinstance(descriptor, dict) or not isinstance(descriptor.get("entity_id"), str):
        return None
    if access is not None and descriptor.get("access") != access:
        return None
    return descriptor


def _decimal_places(step):
    """How many decimal places a numeric step has: 0.1 -> 1, 1 -> 0, 0.05 -> 2. None if it is not a number."""
    try:
        exponent = Decimal(str(step)).normalize().as_tuple().exponent
    except (InvalidOperation, ValueError):
        return None
    return max(0, -exponent) if isinstance(exponent, int) else None


def inverter_definition(record, write_and_poll_sleep, base=None, write_max_retry=None, write_backoff=False):
    """Rebuild an INVERTER_DEF-shaped definition for one inverter from its discovery record.

    Returns (definition, gaps, not_applicable). definition is always a new dict: base, when given, is
    copied and never written to - inverter.py:381-389 applies apps.yaml's `inverter:` override by
    writing into the shared INVERTER_DEF[type] row, so two inverters of one type end up sharing the last
    one's override, and this must not repeat that.

    Sources, per the vocabulary spec (docs/superpowers/specs/2026-09-24-discovery-inverter-record-vocabulary-design.md):
    the seven CAPABILITY_KEYS from record["capabilities"]; the PRESENCE_FLAGS and the two GE mode flags
    from which settings record["entities"] binds to a real rw entity; the protocol fields from those
    entities' descriptors; write_and_poll_sleep, write_max_retry and write_backoff from the component
    (the last two only when the component sets them, as only GWMQTT's row does). The optional
    capabilities in OPTIONAL_CAPABILITY_DEFAULTS are never gaps: absent, they keep base's value or
    take the default. A field it cannot work out - a
    missing capability, or a bound entity lacking the format/unit/domain it needs - is listed in gaps
    and keeps base's value (or is left out without a base). A protocol field whose source setting is not
    bound at all does not apply to this device: it takes NOT_APPLICABLE_DEFAULTS' value (or base's) and
    is listed in not_applicable, not in gaps.
    """
    definition = dict(base) if base else {}
    gaps = []
    not_applicable = []
    capabilities = record.get("capabilities") if isinstance(record.get("capabilities"), dict) else {}
    entities = record.get("entities") if isinstance(record.get("entities"), dict) else {}

    if not definition.get("name"):
        definition["name"] = record.get("inverter_type")

    for key in CAPABILITY_KEYS:
        if isinstance(capabilities.get(key), bool):
            definition[key] = capabilities[key]
        else:
            gaps.append(key)
    for key, default in OPTIONAL_CAPABILITY_DEFAULTS.items():
        if key in CAPABILITY_MINUTE_KEYS:
            if _clean_minutes(capabilities.get(key)) is not None:
                definition[key] = capabilities[key]
            else:
                definition.setdefault(key, default)
        elif isinstance(capabilities.get(key), bool):
            definition[key] = capabilities[key]
        else:
            definition.setdefault(key, default)

    for flag, settings in PRESENCE_FLAGS.items():
        definition[flag] = all(_bound_entity(entities, setting, access="rw") is not None for setting in settings)

    mode = _bound_entity(entities, "inverter_mode", access="rw")
    # An inverter_mode select that takes Predbat's own modes is not GivEnergy's Eco/Timed Export one
    definition["has_ge_inverter_mode"] = mode is not None and mode.get("domain") == "select" and not definition["explicit_inverter_mode"]
    definition["has_ge_eco_toggle"] = mode is not None and mode.get("domain") == "switch"
    definition.setdefault("has_mqtt_api", False)

    def not_applicable_field(field):
        """Mark a protocol field as not applying to this device and give it its default."""
        not_applicable.append(field)
        definition.setdefault(field, NOT_APPLICABLE_DEFAULTS[field])

    start = _bound_entity(entities, "charge_start_time")
    if start is None:
        not_applicable_field("charge_time_entity_is_option")
        not_applicable_field("charge_time_format")
    else:
        if start.get("domain"):
            definition["charge_time_entity_is_option"] = start["domain"] == "select"
        else:
            gaps.append("charge_time_entity_is_option")
        if start.get("format"):
            definition["charge_time_format"] = start["format"]
        else:
            gaps.append("charge_time_format")

    clock = _bound_entity(entities, "inverter_time")
    if clock is None:
        not_applicable_field("clock_time_format")
    elif clock.get("format"):
        definition["clock_time_format"] = clock["format"]
    else:
        gaps.append("clock_time_format")

    if _bound_entity(entities, "soc_kw") is not None:
        definition["soc_units"] = "kWh"
    elif _bound_entity(entities, "soc_percent") is not None:
        definition["soc_units"] = "%"
    else:
        gaps.append("soc_units")

    rate = _bound_entity(entities, "charge_rate")
    if rate is None and _bound_entity(entities, "charge_rate_percent") is not None:
        # GE Cloud's percentage-rate models: charge_rate is left unbound and charge_rate_percent is
        # written instead, which inverter.py still treats as power control
        definition["output_charge_control"] = "power"
        not_applicable_field("current_dp")
    elif rate is None:
        definition["output_charge_control"] = "none"
        not_applicable_field("current_dp")
    elif rate.get("unit") == "W":
        definition["output_charge_control"] = "power"
        not_applicable_field("current_dp")
    elif rate.get("unit") == "A":
        definition["output_charge_control"] = "current"
        places = _decimal_places(rate.get("step")) if rate.get("step") is not None else None
        if places is None:
            gaps.append("current_dp")
        else:
            definition["current_dp"] = places
    else:
        gaps.append("output_charge_control")
        not_applicable_field("current_dp")
    # charge_rate's step stands for both rates - an inverter holding them coarsely holds both alike. Most
    # inverters have no such step, so its absence is not a gap: base's value stands, else none
    if rate is not None and rate.get("step_percent_of_capacity"):
        definition["rate_step_percent_of_capacity"] = rate["step_percent_of_capacity"]
    else:
        definition.setdefault("rate_step_percent_of_capacity", 0)

    definition["time_button_press"] = _bound_entity(entities, "schedule_write_button", access="rw") is not None

    count = 1
    while _bound_entity(entities, "load_power_{}".format(count)) is not None:
        count += 1
    definition["num_load_entities"] = count

    definition["write_and_poll_sleep"] = write_and_poll_sleep
    if write_max_retry is not None:
        definition["write_max_retry"] = write_max_retry
    if write_backoff:
        definition["write_backoff"] = True
    return definition, gaps, not_applicable


def validate_report(report, component_name, log):
    """Return a cleaned copy of one component's report - never raises, drops what does not fit.

    "automatic" is carried through only when the raw report actually provided one - a component
    with no such concept (Solcast) omits the key entirely rather than have it default to True, so
    the catalogue never claims an auto-config relationship for a component that has none. See
    _component_status(). "automatic_chargers" is carried through in the same way: whether the
    component writes the car settings for its chargers itself - see _warn_unconverted_chargers().

    A section whose value is not a list is dropped whole rather than iterated. "Never raises" has
    to hold for a malformed section exactly as it already does for a malformed report: a scalar
    ({"inverters": 1}) is not iterable at all, and a bare string would iterate as its characters,
    turning one component's mistake into a TypeError out of report() or a log line per character.
    """
    if not isinstance(report, dict):
        log("Warn: Coordinator: {} report is a {}, not a dict - treated as empty".format(component_name, type(report).__name__))
        report = {}
    cleaned = {"schema_version": SCHEMA_VERSION}
    for flag in ("automatic", "automatic_chargers"):
        if flag in report:
            cleaned[flag] = bool(report[flag])
    for section in SECTION_SPEC:
        raw = report.get(section) or []
        if not isinstance(raw, list):
            log("Warn: Coordinator: {} {} is a {}, not a list of records - dropped".format(component_name, section, type(raw).__name__))
            continue
        records = []
        for record in raw:
            validated = _validate_record(record, section, component_name, log)
            if validated:
                records.append(validated)
        if records:
            cleaned[section] = records
    return cleaned
