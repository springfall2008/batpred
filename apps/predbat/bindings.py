# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Discovery bindings: which inverter slot each discovered record drives, and what it binds there.

Pure functions and constants only - nothing here reads Home Assistant, writes args, logs or holds
state. The coordinator calls them with the apps.yaml snapshot (args exactly as the user wrote them),
the live args and the args it scans for serials (its first-pass baseline), all plain dicts. See
docs/superpowers/specs/2026-11-14-discovery-automatic-inverter-config-design.md.
"""

import copy
import math
import re
from functools import lru_cache

from battery_routes import assignments, choose_source
from utils import is_entity_id

# Slots the coordinator will allocate; a record with no slot left below this is not configured
MAX_INVERTERS = 4

# A serial shorter than this matches too many unrelated strings to identify a manual slot
MIN_SERIAL_LENGTH = 6

# Bound once for the whole site, from the lowest-numbered discovered slot that carries it
SITE_SETTINGS = frozenset({"battery_temperature_history"})

# Summed whatever their length, written compact: each slot's entry in slot order, then the user's extras
COMPACT_SETTINGS = ("load_today", "import_today", "export_today", "pv_today")

# Lists whose length is not tied to num_inverters; pv_power stays indexed by slot, its extras counting as extra PV
SUMMED_SETTINGS = COMPACT_SETTINGS + ("pv_power",)

# Each *_invert setting -> the setting whose entity it describes: True at a discovered slot whose record marks that entity invert
INVERT_SETTINGS = {"battery_power_invert": "battery_power", "grid_power_invert": "grid_power", "load_power_invert": "load_power"}

# How completely a record describes the hardware it drives: a record for an EMS or a Gateway drives the inverters behind it,
# so a plain (direct) record for one of those inverters can never stand in for it. Anything not listed ranks 0
COMPOSITION_RANK = {"ems": 2, "gateway": 1}

# Which source drives a device two sources report, among those whose records rank highest: local before cloud, then
# any record that does not say (validation drops a connection that is neither)
CONNECTION_ORDER = {"local": 0, "cloud": 1}

# The service API's control keys: not indexed by inverter, so read when detecting a manual slot and never written
CONTROL_SERVICE_SETTINGS = ("charge_start_service", "charge_stop_service", "discharge_start_service", "discharge_stop_service", "charge_freeze_service", "discharge_freeze_service")

# The settings the coordinator owns. Membership rule: a per-inverter setting that a reporter's record binds,
# that is one the component's automatic configuration sets today. Not givtcp_rest: it is configuration, not a binding -
# component startup and components.restart() read it from the live args to start GivTCP and number its endpoints, so
# clearing it at a discovered slot would stop or renumber GivTCP on the next restart. A givtcp_rest entry still gives a
# manual slot a control method (_has_control_method()). APPS_SCHEMA membership
# is not the test - several settings inverter.py reads by name (schedule_write_button, battery_min_soc) have
# no schema entry. Nor is it "every APPS_SCHEMA key with entries: num_inverters": user tuning such as
# inverter_limit_charge or soc_max_fallback is never cleared here (tests/discovery_contract.py REPORTED_TUNING).
# battery_charge_today and battery_discharge_today are per-inverter settings, not summed lists like load_today:
# nothing in Predbat reads them, and Sunsynk, the first converted component to bind them, binds them per inverter,
# all-or-none across its inverters as before (batch B, 8 Dec 2026).
BINDING_SETTINGS = frozenset(
    {
        # GE Cloud's _device_entities()
        "battery_power",
        "battery_rate_max",
        "battery_scaling",
        "battery_temperature",
        "charge_end_time",
        "charge_limit",
        "charge_limit_enable",
        "charge_rate",
        "charge_rate_percent",
        "charge_start_time",
        "discharge_end_time",
        "discharge_rate",
        "discharge_rate_percent",
        "discharge_start_time",
        "discharge_target_soc",
        "export_limit",
        "export_today",
        "grid_power",
        "idle_end_time",
        "idle_start_time",
        "import_today",
        "inverter_limit",
        "inverter_mode",
        "inverter_time",
        "load_power",
        "load_today",
        "pause_end_time",
        "pause_mode",
        "pause_start_time",
        "pv_power",
        "pv_today",
        "reserve",
        "scheduled_charge_enable",
        "scheduled_discharge_enable",
        "soc_max",
        "soc_percent",
        # The other reporters' records
        "battery_calibration",
        "battery_charge_today",
        "battery_discharge_today",
        "battery_min_soc",
        "battery_size_power",
        "battery_voltage",
        "schedule_write_button",
        "soc_kw",
    }
    # The sign of each power sensor, from its descriptor's invert: slot-indexed bools no record binds by name
    | set(INVERT_SETTINGS)
)


# User tuning a record may name (Solis's slot power caps, say). These stay out of BINDING_SETTINGS, so they are never
# cleared and never mark a slot manual; desired_args() writes one only where some discovered record binds it, and only
# at a slot apps.yaml gives no value (a single value is inverter 0's). A manual slot keeps its live entry.
WRITTEN_TUNING = frozenset({"battery_export_permitted", "inverter_limit_charge", "inverter_limit_discharge", "soc_max_fallback"})

# Settings that are a device's own limit, each with the value Predbat uses when it has none. An inverter whose record
# gives one gets the lower of it and the user's value (_limited_values()). Like WRITTEN_TUNING they are never cleared and
# never mark a slot manual.
LIMITED_SETTINGS = {"inverter_reserve_max": 100}

# The per-inverter settings a discovered slot keeps the user's own apps.yaml value of when its record does not bind
# them (_fill_user_fallbacks()): every binding setting but the invert flags, which follow the setting they describe, the
# site and summed settings, which are not per slot, and inverter_type. A source's reset_settings are left out at its
# slots instead: cleared where the record does not bind them, as GE Cloud's old configuration cleared a control a device
# lacks, so a GivTCP template's entity for it does not stay bound.
USER_VALUE_SETTINGS = frozenset(BINDING_SETTINGS - set(INVERT_SETTINGS) - SITE_SETTINGS - set(SUMMED_SETTINGS) - {"inverter_type"})

# The INVERT_SETTINGS member that describes each power sensor: a kept sensor keeps the user's flag with it
INVERTED_BY = {described: invert for invert, described in INVERT_SETTINGS.items()}


@lru_cache(maxsize=None)
def modify_settings() -> tuple[str, ...]:
    """The APPS_SCHEMA settings Predbat writes to, sorted: a bound entity on one of these gives a slot a control method.

    config is imported here, not at module level: config imports predbat, which imports config, so a module-level
    import meant this module - and coordinator and every reporter importing it - could not be imported first in a
    fresh process, which is how the standalone component CLIs start. By the time a pass calls this, Predbat is loaded.
    """
    from config import APPS_SCHEMA

    return tuple(sorted(name for name, schema in APPS_SCHEMA.items() if schema.get("modify")))


def slot_value(value, index):
    """The entry of an args value for one inverter: a list's entry at index (None past its end), a scalar for index 0 only."""
    if isinstance(value, (list, tuple)):
        return value[index] if index < len(value) else None
    return value if index == 0 else None


def user_named_totals(apps_yaml, settings) -> tuple:
    """The members of settings apps_yaml gives a value with any entry: totals a component leaves to the user as a whole (skip_settings). Pure.

    Such a list is the user's whole total, as set_arg_auto(overwrite=False) kept it before discovery: the coordinator's
    kept-setting rule is per slot, so keeping it would pad a list shorter than the inverter count with the other
    inverters' own counters - one whole-house load_today on a two-inverter plant gained the second inverter's load (#6562).
    """
    snapshot = apps_yaml or {}
    found = []
    for setting in settings:
        value = snapshot.get(setting)
        entries = value if isinstance(value, (list, tuple)) else [value]
        if any(entry is not None for entry in entries):
            found.append(setting)
    return tuple(found)


def _num_inverters(apps_yaml):
    """The num_inverters the snapshot gives, as an int; 1 when it is missing or not a number."""
    try:
        return int(apps_yaml.get("num_inverters", 1))
    except (TypeError, ValueError):
        return 1


def _has_control_method(apps_yaml, index):
    """Whether the snapshot gives inverter `index` a way to be controlled: a writable entity, a givtcp_rest URL or a control service."""
    for setting in modify_settings():
        value = slot_value(apps_yaml.get(setting), index)
        if isinstance(value, str) and (is_entity_id(value) or value.startswith("re:")):
            return True
    rest = slot_value(apps_yaml.get("givtcp_rest"), index)
    if isinstance(rest, str) and rest.strip():
        return True
    return any(apps_yaml.get(setting) for setting in CONTROL_SERVICE_SETTINGS)


def manual_slots(apps_yaml: dict) -> list[dict]:
    """One entry per index below apps_yaml's num_inverters (default 1): {"slot", "origin": "manual"|"free", "inverter_type"}.

    A slot is manual when the snapshot gives it both an inverter_type and a control method. A slot with
    controls but no inverter_type is a dead slot: free, with inverter_type None, for a discovered
    inverter to take.
    """
    slots = []
    for index in range(_num_inverters(apps_yaml)):
        inverter_type = slot_value(apps_yaml.get("inverter_type"), index)
        if not isinstance(inverter_type, str) or not inverter_type.strip():
            inverter_type = None
        origin = "manual" if inverter_type is not None and _has_control_method(apps_yaml, index) else "free"
        slots.append({"slot": index, "origin": origin, "inverter_type": inverter_type})
    return slots


def slot_serials(slot: int, apps_yaml: dict, args: dict, serials: list[str]) -> list[str]:
    """Which of `serials` (already casefolded) appear in the strings bound at this slot.

    The strings are every per-inverter setting's entry at this slot in `args` - build_bindings passes
    the args it scans, which the coordinator gives as its first-pass baseline (re: patterns resolved,
    nothing yet replayed) - plus ge_cloud_serial for slot 0, and only its apps.yaml snapshot value is
    scanned. Serials shorter than MIN_SERIAL_LENGTH are ignored.

    SUMMED_SETTINGS are not scanned: those lists are not indexed by slot (the compact ones leave unbound
    slots out, and all of them can carry the user's extras), so their entry at this index may belong to
    another slot or to no inverter at all. Every control and per-inverter sensor is still scanned, so no
    identifying string is lost.
    """
    bound = _slot_strings(slot, apps_yaml, args)
    return [serial for serial in serials if isinstance(serial, str) and len(serial) >= MIN_SERIAL_LENGTH and any(serial.casefold() in text for text in bound)]


def _slot_strings(slot, apps_yaml, args):
    """The casefolded strings slot_serials() scans at a slot: every non-summed per-inverter entry, plus ge_cloud_serial for slot 0."""
    bound = []
    for setting in sorted(BINDING_SETTINGS - set(SUMMED_SETTINGS)):
        value = slot_value(args.get(setting), slot)
        if isinstance(value, str):
            bound.append(value.casefold())
    if slot == 0 and isinstance(apps_yaml.get("ge_cloud_serial"), str):
        bound.append(apps_yaml["ge_cloud_serial"].casefold())
    return bound


def slot_account_ids(slot: int, apps_yaml: dict, args: dict, accounts: list[str]) -> list[str]:
    """Which of `accounts` (already casefolded) appear as a whole word in the strings bound at this slot.

    Scanned in the same strings as slot_serials(), but an account id must not touch a letter or digit on either side: ids
    are often short numbers (an Enphase site is 6-7 digits) that would otherwise be found inside another device's longer
    serial. Predbat's own cloud entities delimit the id (predbat_enphase_<site>_..., predbat_solax_<plant>_...).
    """
    bound = _slot_strings(slot, apps_yaml, args)
    found = []
    for account in accounts:
        if isinstance(account, str) and len(account) >= MIN_SERIAL_LENGTH:
            pattern = re.compile(r"(?<![0-9a-z]){}(?![0-9a-z])".format(re.escape(account)))
            if any(pattern.search(text) for text in bound):
                found.append(account)
    return found


def slot_own_entities(slot: int, apps_yaml: dict, args: dict, entities: list[str]) -> list[str]:
    """Which of `entities` (entity ids, already casefolded) are bound at this slot, each as a whole entry.

    Scanned in the same strings as slot_serials(), but an entity id must be the whole entry, not part of one: it names the
    device only because the component that publishes it is the only one that does (predbat_teslemetry_..., whose names
    carry no serial or account id).
    """
    bound = set(_slot_strings(slot, apps_yaml, args))
    return [entity for entity in entities if isinstance(entity, str) and entity in bound]


def slot_map(bindings: dict) -> dict[str, int]:
    """device_id -> slot for every discovered slot in a bindings dict (empty for None or {})."""
    if not bindings:
        return {}
    return {entry["device_id"]: entry["slot"] for entry in bindings.get("inverters", []) if entry.get("origin") == "discovered" and entry.get("device_id")}


def _manual_descriptor(value):
    """A manual slot's binding for one args value: entity_id for an entity, value for a literal, never access (args do not say)."""
    return {"entity_id": value} if is_entity_id(value) else {"value": value}


def _free_entry(slot, inverter_type=None):
    """A free slot's bindings entry: nothing bound, no source."""
    return {"slot": slot, "origin": "free", "source": None, "device_id": None, "inverter_type": inverter_type, "serials": [], "settings": {}}


def _is_driven(record):
    """Whether a record is an inverter Predbat drives (it has an inverter_type), as opposed to a PV-only device."""
    return isinstance(record.get("inverter_type"), str) and bool(record["inverter_type"].strip())


def _record_entities(record):
    """A record's entities map, {} when it has none."""
    return record.get("entities") if isinstance(record.get("entities"), dict) else {}


def _record_account_ids(record):
    """A record's account ids (account_ids values), sorted and casefolded, leaving out any shorter than MIN_SERIAL_LENGTH."""
    accounts = record.get("account_ids") if isinstance(record.get("account_ids"), dict) else {}
    return sorted({str(value).casefold() for value in accounts.values() if isinstance(value, (str, int)) and len(str(value)) >= MIN_SERIAL_LENGTH})


def _record_own_entities(record):
    """The entity ids a record binds to its own slot (non-summed per-inverter settings), sorted and casefolded.

    Summed settings are left out because slot_own_entities() never scans them (their lists are not indexed by slot), and
    site settings because they belong to no slot.
    """
    entities = set()
    for setting, descriptor in _record_entities(record).items():
        if setting in BINDING_SETTINGS and setting not in SUMMED_SETTINGS and setting not in SITE_SETTINGS and isinstance(descriptor, dict) and isinstance(descriptor.get("entity_id"), str):
            entities.add(descriptor["entity_id"].casefold())
    return sorted(entities)


def _candidate_ids(fresh, retained, record_ids, entry_key, option):
    """The ids (account ids or own entities) a manual slot may be matched on, sorted: each names exactly one device and is offered.

    An id names one device only when one record (or retained entry) carries it: an id shared by several devices names none
    of them. Every record counts towards that, but only a source that opted in to option offers its ids, so another
    component's ids cannot cause a false takeover. A retained entry offers its ids (entry_key) unconditionally: it was
    placed by a source that offered them.
    """
    owners = {}
    for device_id, ids in [(record["device_id"], record_ids(record)) for _, record in fresh] + [(entry["device_id"], entry.get(entry_key) or []) for entry in retained]:
        for value in ids:
            owners.setdefault(value, set()).add(device_id)
    offered = {value for source, record in fresh if source.get(option) for value in record_ids(record)}
    offered |= {value for entry in retained for value in entry.get(entry_key) or []}
    return sorted(value for value, device_ids in owners.items() if len(device_ids) == 1 and value in offered)


def _record_serials(record):
    """A record's serials, sorted and casefolded: hardware_ids.serial plus its structural serials."""
    hardware = record.get("hardware_ids") if isinstance(record.get("hardware_ids"), dict) else {}
    found = [hardware.get("serial")] + list(record.get("serials") or [])
    return sorted({serial.casefold() for serial in found if isinstance(serial, str) and serial})


def _normalise_url(value):
    """A givtcp_rest URL as compared for a manual-slot match: whitespace and one trailing slash removed; None for a non-string or empty value."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.endswith("/"):
        value = value[:-1]
    return value or None


def _record_rest_url(record):
    """The normalised REST endpoint a record reports in hardware_ids.rest_url (GivTCP's givtcp_rest URL), None when it gives none."""
    hardware = record.get("hardware_ids") if isinstance(record.get("hardware_ids"), dict) else {}
    return _normalise_url(hardware.get("rest_url"))


def _strong_match(slot, entry):
    """Whether a manual slot names the device of a discovered entry by a shared serial or the same givtcp_rest URL."""
    return bool(set(slot["serials"]) & set(entry["serials"])) or (slot.get("rest_url") is not None and slot.get("rest_url") == entry.get("rest_url"))


def _shared_own_entities(slot, entry):
    """The record's own entity ids a manual slot binds, sorted (see slot_own_entities())."""
    return sorted(set(slot.get("own_entities") or ()) & set(entry.get("own_entities") or ()))


def _matches(slot, entry):
    """Whether a manual slot names the device of a discovered entry: a shared serial, the same givtcp_rest URL, the entry's account id or one of its own entities.

    An account id (an Enphase site, a SolaX plant, a Sigenergy system) is in a manual slot's account_ids only when exactly one
    record carries it (build_bindings()), so it names one device: the cloud entities Predbat publishes are named by it, not by a
    serial. An own entity (one of Teslemetry's predbat_teslemetry_* entities) likewise names the one device whose record binds it.
    """
    return _strong_match(slot, entry) or bool(set(slot.get("account_ids") or ()) & set(entry.get("account_ids") or ())) or bool(_shared_own_entities(slot, entry))


def _match_text(slot, entry):
    """How a manual slot names an entry's device, for a log line: "inverter <serial>", "account id <id>", "inverter with entity <id>", else "inverter at <url>"."""
    shared = sorted(set(slot["serials"]) & set(entry["serials"]))
    if shared:
        return "inverter {}".format(shared[0])
    same_url = slot.get("rest_url") is not None and slot.get("rest_url") == entry.get("rest_url")
    accounts = sorted(set(slot.get("account_ids") or ()) & set(entry.get("account_ids") or ()))
    if accounts and not same_url:
        return "account id {}".format(accounts[0])
    entities = _shared_own_entities(slot, entry)
    if entities and not same_url:
        return "inverter with entity {}".format(entities[0])
    return "inverter at {}".format(entry.get("rest_url"))


def _discovered_entry(source, record):
    """A discovered slot's entry for a fresh record (slot filled in on placement); site settings are left out of its settings.

    The record's extra_entities, when it has any, ride on the entry as {setting: [entity_id, ...]}, so a retained entry keeps them.
    """
    settings = {name: copy.deepcopy(descriptor) for name, descriptor in _record_entities(record).items() if name not in SITE_SETTINGS}
    entry = {
        "slot": None,
        "origin": "discovered",
        "source": source["name"],
        "device_id": record["device_id"],
        "inverter_type": record["inverter_type"],
        "serials": _record_serials(record),
        "connection": record.get("connection"),
        "composition": record.get("composition"),
        "settings": settings,
        "skip_settings": sorted(source.get("skip_settings") or ()),
        "keep_user_settings": sorted(source.get("keep_user_settings") or ()),
    }
    if source.get("reset_settings"):
        entry["reset_settings"] = sorted(source["reset_settings"])
    rest_url = _record_rest_url(record)
    if rest_url is not None:
        entry["rest_url"] = rest_url
    # Only a source whose entities are named by its account ids (match_account_ids) carries them into slot matching
    accounts = _record_account_ids(record) if source.get("match_account_ids") else []
    if accounts:
        entry["account_ids"] = accounts
    # Only a source whose entities name no serial or account id at all (match_own_entities) matches slots by its own entity ids
    own = _record_own_entities(record) if source.get("match_own_entities") else []
    if own:
        entry["own_entities"] = own
    extras = _record_extra_entities(record)
    if extras:
        entry["extra_entities"] = extras
    return entry


def _record_extra_entities(record):
    """A record's extra_entities as {summed setting: [entity_id, ...]}: other keys, and descriptors without an entity_id, left out."""
    raw = record.get("extra_entities") if isinstance(record.get("extra_entities"), dict) else {}
    extras = {}
    for setting in SUMMED_SETTINGS:
        ids = [descriptor["entity_id"] for descriptor in raw.get(setting) or [] if isinstance(descriptor, dict) and isinstance(descriptor.get("entity_id"), str)]
        if ids:
            extras[setting] = ids
    return extras


def _item_fields(item):
    """(source name, device_id, serials, connection, composition) of a grouping item: a fresh (source, record) pair or a retained entry."""
    if isinstance(item, tuple):
        source, record = item
        return source["name"], record["device_id"], _record_serials(record), record.get("connection"), record.get("composition")
    return item.get("source"), item.get("device_id"), list(item.get("serials") or []), item.get("connection"), item.get("composition")


def _group(items):
    """Split grouping items into groups: items sharing a casefolded serial are linked, transitively; an item with no serial is a group of its own."""
    parent = list(range(len(items)))

    def find(index):
        """The representative of index's group."""
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    owner = {}
    for index, item in enumerate(items):
        for serial in _item_fields(item)[2]:
            if serial in owner:
                parent[find(index)] = find(owner[serial])
            else:
                owner[serial] = index
    groups = {}
    for index in range(len(items)):
        groups.setdefault(find(index), []).append(items[index])
    return [groups[key] for key in sorted(groups)]


def _choose(group, writers=None):
    """(active, standby) items of one group: the highest-ranked composition, then local before cloud, then source name, decides the active source."""
    ranked = [(COMPOSITION_RANK.get(_item_fields(item)[4], 0), item) for item in group]
    top = max(rank for rank, _ in ranked)
    candidates = sorted({(CONNECTION_ORDER.get(_item_fields(item)[3], 2), _item_fields(item)[0]) for rank, item in ranked if rank == top}, key=lambda key: (key[0], str(key[1])))
    preferred = choose_source(candidates, {serial for _, item in ranked for serial in _item_fields(item)[2]}, writers)
    # Preserve discovery for diagnostics if the pinned transport is missing.
    # Neither transport can write until every slot matches the fixed route.
    active_source = (preferred or candidates)[0][1]
    active = [item for rank, item in ranked if rank == top and _item_fields(item)[0] == active_source]
    standby = [item for rank, item in ranked if not (rank == top and _item_fields(item)[0] == active_source)]
    return active, standby


def _serial_names(item):
    """{casefolded serial: the serial as the record gave it} for a fresh grouping item; {} for a retained entry, which keeps only casefolded serials."""
    if not isinstance(item, tuple):
        return {}
    record = item[1]
    hardware = record.get("hardware_ids") if isinstance(record.get("hardware_ids"), dict) else {}
    found = [hardware.get("serial")] + list(record.get("serials") or [])
    return {serial.casefold(): serial for serial in found if isinstance(serial, str) and serial}


def _standby_entries(standby, slots):
    """The bindings' standby list: each standby item with the source that drives it instead and the slot it shadows, sorted by (source, device_id)."""
    entries = []
    placed = [entry for entry in slots if entry["origin"] == "discovered"]
    for item, active_source in standby:
        source, device_id, serials, connection, composition = _item_fields(item)
        sharing = sorted((entry for entry in placed if entry["source"] == active_source and set(entry["serials"]) & set(serials)), key=lambda entry: entry["slot"])
        active = sharing[0] if sharing else None
        entries.append(
            {
                "source": source,
                "device_id": device_id,
                "serials": serials,
                "connection": connection,
                "composition": composition,
                "active_source": active_source,
                "active_composition": active.get("composition") if active else None,
                "shadows": active["slot"] if active else None,
                "serial_names": _serial_names(item),
            }
        )
    return sorted(entries, key=lambda entry: (str(entry["source"]), str(entry["device_id"])))


def _manual_entries(apps_yaml, args, scan_args, candidate_serials, candidate_accounts=(), candidate_entities=()):
    """Step 1 and 2: one entry per index below the manual num_inverters, each manual slot carrying its settings and scanned serials.

    Summed settings come from the apps.yaml snapshot, since replay rewrites those lists in live args and a
    live index stops meaning a slot after the first pass; every other binding setting comes from live args
    at the slot index, where re: patterns are resolved. Serials are scanned in scan_args, never live args:
    replay rewrites the entries at every slot it takes over or clears, so a scan of live args stops finding
    the serial that matched on the first pass and the slot comes back as manual on the next.
    """
    entries = []
    for slot in manual_slots(apps_yaml):
        index = slot["slot"]
        if slot["origin"] != "manual":
            entries.append(_free_entry(index, slot["inverter_type"]))
            continue
        settings = {}
        for setting in sorted(BINDING_SETTINGS - set(SUMMED_SETTINGS)):
            value = slot_value(args.get(setting), index)
            if value is not None:
                settings[setting] = _manual_descriptor(value)
        for setting in SUMMED_SETTINGS:
            value = slot_value(apps_yaml.get(setting), index)
            if value is not None:
                settings[setting] = _manual_descriptor(value)
        serials = sorted(slot_serials(index, apps_yaml, scan_args, candidate_serials))
        entry = {"slot": index, "origin": "manual", "source": None, "device_id": None, "inverter_type": slot["inverter_type"], "serials": serials, "settings": settings}
        # Predbat's cloud entities name the account (site, plant) rather than a serial: scanned the same way, for ids one record owns
        accounts = sorted(slot_account_ids(index, apps_yaml, scan_args, candidate_accounts))
        if accounts:
            entry["account_ids"] = accounts
        # Some cloud entities name neither (predbat_teslemetry_*): the entity ids one record owns, bound whole at the slot
        own = sorted(slot_own_entities(index, apps_yaml, scan_args, candidate_entities))
        if own:
            entry["own_entities"] = own
        # A GivTCP template slot names no serial on a REST-only install (geserial never resolves): its URL names the endpoint
        rest_url = _normalise_url(slot_value(apps_yaml.get("givtcp_rest"), index))
        if rest_url is not None:
            entry["rest_url"] = rest_url
        entries.append(entry)
    return entries


def _place(slots, target, entry, matched, warnings):
    """Put entry in slot target, warning on a manual slot taken over and clearing every other manual slot that names the record.

    target is only ever a manual slot that matches the entry (_matches(): a shared serial, the same givtcp_rest URL, an account id
    or an own entity one record owns), so the takeover warning always has a serial, a URL, an account id or an entity to name.
    """
    entry["slot"] = target
    current = slots[target]
    if current["origin"] == "manual":
        warnings.append("Inverter slot {}: {} {} is also configured manually in apps.yaml - discovery is taking over this slot".format(target, entry["source"], _match_text(current, entry)))
    slots[target] = entry
    for other in matched:
        if other["slot"] != target and slots[other["slot"]] is other:
            shared = sorted(set(other["serials"]) & set(entry["serials"]))
            accounts = sorted(set(other.get("account_ids") or ()) & set(entry.get("account_ids") or ()))
            entities = _shared_own_entities(other, entry)
            if shared:
                named = shared[0]
            elif accounts and not _strong_match(other, entry):
                named = "account id {}".format(accounts[0])
            elif entities and not _strong_match(other, entry):
                named = "entity {}".format(entities[0])
            else:
                named = "the inverter at {}".format(entry.get("rest_url"))
            warnings.append("Inverter slot {}: also names {}, already configured in slot {} - clearing this slot".format(other["slot"], named, target))
            slots[other["slot"]] = _free_entry(other["slot"])


def _matched_slots(slots, entry):
    """The manual slots that name entry's device (_matches()), lowest first: the lowest is taken over and any other is cleared.

    However a slot names the device (serial, URL, account id or own entity), the lowest one is kept: taking over a higher one would
    leave the cleared lower slot as a hole below a pinned slot.
    """
    return [slot for slot in slots if slot["origin"] == "manual" and _matches(slot, entry)]


def _allocate(slots, placements, warnings):
    """Step 3: place each (entry, sticky slot) in order - a sticky slot first, then the lowest matching manual slot, then the lowest free slot.

    A sticky slot is honoured only when it is free, or manual and matching the entry by serial, URL, account id or own entity (_matches()): a manual
    inverter that names a discovered one by none of these is never changed. Otherwise the entry - fresh or retained - takes
    the normal path, and with no slot left it is dropped with the no-room warning.

    Two passes: every sticky entry that can keep its slot is placed first, so a displaced one cannot take a free
    slot a later sticky entry still owns. The displaced entries then take the normal path, ahead of new records.
    """
    deferred = []
    for entry, sticky in placements:
        matched = _matched_slots(slots, entry)
        if sticky is not None and sticky < len(slots) and (slots[sticky]["origin"] == "free" or any(slot is slots[sticky] for slot in matched)):
            _place(slots, sticky, entry, matched, warnings)
        else:
            deferred.append(entry)
    for entry in deferred:
        matched = _matched_slots(slots, entry)
        if matched:
            target = matched[0]["slot"]
        else:
            target = next((slot["slot"] for slot in slots[:MAX_INVERTERS] if slot["origin"] == "free"), None)
            if target is None:
                warnings.append("{} inverter {} cannot be configured - all {} inverter slots are in use".format(entry["source"], entry["device_id"], MAX_INVERTERS))
                continue
        _place(slots, target, entry, matched, warnings)


def _compact(slots, apps_yaml, warnings):
    """
    Step 4: close the gaps a released device left, so no free slot sits below a discovered slot at a movable index.

    A pinned index is one manual_slots() marks manual: its slot never moves, whether it is still the user's or a
    discovered device took it over by serial. Every other index is movable. The discovered slots at movable indexes
    are moved down, keeping their order, into the lowest movable indexes, and the pinned slots keep theirs, so the
    movable ones fill in around them. A moved entry keeps everything but its slot, and each move is one warning.
    A free slot only comes to sit below a discovered one when a device is released (allocation always takes the
    lowest free slot), so a stable fleet is never moved. The one hole compaction cannot close is a movable index with
    no movable slot above it: the user's own apps.yaml slot with no inverter_type below a manual one.
    """
    layout = manual_slots(apps_yaml)
    pinned = {slot["slot"] for slot in layout if slot["origin"] == "manual"}
    free = {slot["slot"]: slot["inverter_type"] for slot in layout}
    movable_indexes = [index for index in range(len(slots)) if index not in pinned]
    movable = [slots[index] for index in movable_indexes if slots[index]["origin"] == "discovered"]
    for index, entry in zip(movable_indexes, movable):
        old = entry["slot"]
        if old == index:
            continue
        warnings.append("Inverter slot {} moved to slot {}: {} inverter {} closes the gap left by a device that is no longer reported".format(old, index, entry["source"], entry["device_id"]))
        slots[index] = entry
        entry["slot"] = index
        slots[old] = _free_entry(old, free.get(old))


def _fill_user_fallbacks(slots, scan_args):
    """Give each discovered slot the user's own value of every USER_VALUE_SETTINGS member its record does not bind, from scan_args at its final slot.

    scan_args is the args before discovery wrote anything (the coordinator's baseline), so the value kept is the one
    the user configured, never one an earlier replay wrote. A slot the user gave no value keeps the setting unbound, and
    so does a member of the entry's reset_settings, whatever the user gave. A kept power sensor carries the user's own
    invert flag for it (user_invert), so its sign stays as the user configured it rather than following no record.
    """
    for entry in slots:
        if entry["origin"] != "discovered":
            continue
        # Refilled every pass from the slot's current index: a retained entry carries last pass's fill, possibly from
        # another index if compaction has moved it since
        for setting in [name for name, descriptor in entry["settings"].items() if isinstance(descriptor, dict) and descriptor.get("user_fallback")]:
            del entry["settings"][setting]
        for setting in sorted(USER_VALUE_SETTINGS - set(entry.get("reset_settings", ()))):
            if setting in entry["settings"]:
                continue
            value = slot_value(scan_args.get(setting), entry["slot"])
            if value is not None:
                descriptor = dict(_manual_descriptor(value), user_fallback=True)
                invert = _live_invert(scan_args, INVERTED_BY.get(setting), entry["slot"]) if setting in INVERTED_BY else None
                if invert is not None:
                    descriptor["user_invert"] = invert
                entry["settings"][setting] = descriptor


def _counts_pv_only(source):
    """Whether a source counts at least one PV-only device's pv_power or pv_today (it opted in with include_pv_only)."""
    if not source.get("include_pv_only"):
        return False
    for record in source.get("records") or []:
        entities = _record_entities(record)
        if not _is_driven(record) and any(isinstance(entities.get(setting), dict) and entities[setting].get("entity_id") for setting in ("pv_power", "pv_today")):
            return True
    return False


def _site_extras(apps_yaml, sources):
    """The summed-setting entries that belong to no slot: the user's apps.yaml extras in order, then PV-only devices' entity ids where included, each not already listed."""
    num_inverters = max(_num_inverters(apps_yaml), 0)
    extras = {}
    for setting in SUMMED_SETTINGS:
        value = apps_yaml.get(setting)
        values = list(value) if isinstance(value, (list, tuple)) else ([] if value is None else [value])
        entries = [entry for entry in values[num_inverters:] if entry is not None]
        if setting in ("pv_power", "pv_today"):
            for source in sources:
                if not source.get("include_pv_only") or setting in (source.get("skip_settings") or ()):
                    continue
                for record in source.get("records") or []:
                    descriptor = _record_entities(record).get(setting)
                    # One the user already lists as an extra is counted once
                    if not _is_driven(record) and isinstance(descriptor, dict) and descriptor.get("entity_id") and descriptor["entity_id"] not in entries:
                        entries.append(descriptor["entity_id"])
        if entries:
            extras[setting] = entries
    return extras


def _site_settings(slots, fresh_records, previous):
    """SITE_SETTINGS from the lowest-numbered discovered slot whose fresh record carries each; a retained slot's come from previous."""
    settings = {}
    for entry in slots:
        record = fresh_records.get(entry["device_id"]) if entry["origin"] == "discovered" else None
        for name in sorted(SITE_SETTINGS):
            if record is not None and name not in settings and name in _record_entities(record):
                settings[name] = copy.deepcopy(_record_entities(record)[name])
    if any(entry["origin"] == "discovered" and entry["device_id"] not in fresh_records for entry in slots):
        for name, descriptor in ((previous or {}).get("site") or {}).get("settings", {}).items():
            settings.setdefault(name, copy.deepcopy(descriptor))
    return settings


def build_bindings(apps_yaml: dict, args: dict, sources: list[dict], previous: dict | None, scan_args: dict | None = None) -> tuple[dict, list[str]]:
    """Return (bindings, warnings) for the apps.yaml snapshot, live args, the opted-in sources and the previous bindings. Writes nothing.

    sources: one dict per opted-in component, {"name", "records", "skip_settings", "keep_user_settings",
    "include_pv_only", "reset_settings", "match_account_ids", "match_own_entities"}; with match_account_ids a manual slot naming one of the
    source's account ids (unique to one record) is taken over as if it named the serial, and with match_own_entities so is a manual slot
    binding one of the entity ids a record binds itself (unique to one record). A per-inverter setting the record does not bind keeps the user's own value at
    that slot (from scan_args), unless it is one of the source's reset_settings, which is cleared (_fill_user_fallbacks()).
    previous: the bindings the last call returned, or None. A record previous placed
    keeps its slot. A source that reports no driven record, or is absent from sources, keeps every slot
    previous gave it, copied verbatim; only a source reporting at least one driven record can lose a slot.
    A lost (released) slot below a discovered one is closed up: see _compact() for the pinned and movable
    indexes, and the one move warning each discovered slot that moves down gives.
    scan_args: the args a manual slot's serials are scanned in, args when None. The coordinator passes the
    args as they were before its first replay, so a slot taken over or cleared on one pass matches again on
    the next, however replay has rewritten its live entries. The warnings include one per apps.yaml invert value
    discovery replaces at a discovered slot (_invert_warnings()).

    One device, one slot: the driven records and retained entries that share a serial (casefolded, transitively; see
    _group()) are one device. Of each group, the records ranking highest by COMPOSITION_RANK are the candidates (a direct
    record never stands in for an EMS or Gateway one), the candidate source first by CONNECTION_ORDER then by name drives
    it, and every other record waits on standby: not placed, and listed in bindings["standby"] with the source driving it
    and the slot it shadows. A record with no serial is a group of its own. A fresh record whose device_id previous did not
    place keeps the slot previous gave any of its serials, so a device keeps its slot when another source takes it over.
    """
    warnings = []
    previous_entries = [entry for entry in (previous or {}).get("inverters", []) if entry.get("origin") == "discovered"]
    previous_slots = slot_map(previous)

    fresh = []
    seen_device_ids = set()
    driven_sources = set()
    for source in sorted(sources, key=lambda item: item["name"]):
        driven = [record for record in source.get("records") or [] if _is_driven(record)]
        if not driven:
            # Not worth a warning from a source that never had a slot and either only counts PV-only devices (Fox solar
            # beside another make's battery) or has reported devices it has not read yet (no record carries entities, as
            # on a first cycle whose detail read failed): there are no slots to keep, and the component says why itself
            records = source.get("records") or []
            unread = bool(records) and not any(_record_entities(record) for record in records)
            if source["name"] in {entry.get("source") for entry in previous_entries} or not (_counts_pv_only(source) or unread):
                warnings.append("{} reported no inverter to configure - keeping its existing slots".format(source["name"]))
            continue
        driven_sources.add(source["name"])
        for record in driven:
            # Nothing upstream stops a report repeating a device_id: the first record is placed, any later one ignored
            if record["device_id"] not in seen_device_ids:
                seen_device_ids.add(record["device_id"])
                fresh.append((source, record))
    retained = [copy.deepcopy(entry) for entry in previous_entries if entry.get("source") not in driven_sources]

    # One device, one slot: of the records (and retained entries) that share a serial, one source drives the device and the
    # rest stand by. A group with a single source loses only what ranks below its top composition
    standby = []
    kept = []
    writers = assignments(apps_yaml)
    for group in _group([item for item in fresh] + retained):
        active, waiting = _choose(group, writers)
        active_source = _item_fields(active[0])[0]
        standby.extend((item, active_source) for item in waiting)
        kept.extend(active)
    kept_ids = {id(item) for item in kept}
    fresh = [item for item in fresh if id(item) in kept_ids]
    retained = [entry for entry in retained if id(entry) in kept_ids]
    previous_serial_slots = {}
    for entry in previous_entries:
        for serial in entry.get("serials") or []:
            previous_serial_slots.setdefault(serial, entry["slot"])

    candidate_serials = sorted({serial for _, record in fresh for serial in _record_serials(record)} | {serial for entry in retained for serial in entry.get("serials", [])})
    # match_account_ids: a source whose entities are named by the account, not a serial. match_own_entities: one whose
    # entities carry neither, so a hand-written slot naming one of its entity ids is the same device
    candidate_accounts = _candidate_ids(fresh, retained, _record_account_ids, "account_ids", "match_account_ids")
    candidate_entities = _candidate_ids(fresh, retained, _record_own_entities, "own_entities", "match_own_entities")
    slots = _manual_entries(apps_yaml, args, args if scan_args is None else scan_args, candidate_serials, candidate_accounts, candidate_entities)
    slots.extend(_free_entry(index) for index in range(len(slots), MAX_INVERTERS))

    sticky = [(entry, entry["slot"]) for entry in retained]
    placements = []
    for source, record in fresh:
        entry = _discovered_entry(source, record)
        serial_slots = [previous_serial_slots[serial] for serial in entry["serials"] if serial in previous_serial_slots]
        if record["device_id"] in previous_slots:
            sticky.append((entry, previous_slots[record["device_id"]]))
        elif serial_slots and not any(slot["origin"] == "manual" and _matches(slot, entry) for slot in slots):
            # The same device under another source's (or its own earlier) device_id: it keeps that slot. Not when a manual
            # slot names it (its givtcp_rest URL, say): that slot is pinned, so the device takes it over and the old slot
            # is released and compacted, rather than the manual slot being cleared into a hole below it
            sticky.append((entry, min(serial_slots)))
        else:
            placements.append((entry, None))
    _allocate(slots, sorted(sticky, key=lambda item: item[1]) + placements, warnings)
    _compact(slots, apps_yaml, warnings)
    _fill_user_fallbacks(slots, args if scan_args is None else scan_args)

    while slots and slots[-1]["origin"] == "free":
        slots.pop()
    for entry in slots:
        if entry["origin"] == "free" and entry["inverter_type"] is None:
            warnings.append("Inverter slot {} is empty below a configured inverter - it has no inverter_type and Predbat will stop on it".format(entry["slot"]))

    warnings.extend(_invert_warnings(slots, apps_yaml, args))

    fresh_records = {record["device_id"]: record for _, record in fresh}
    site = {"settings": _site_settings(slots, fresh_records, previous), "extras": _site_extras(apps_yaml, sources)}
    return {"inverters": slots, "site": site, "standby": _standby_entries(standby, slots)}, warnings


def _invert_warnings(slots, apps_yaml, args):
    """
    One warning for each INVERT_SETTINGS member discovery sets at a discovered slot where the snapshot gives a different value.

    The user's value is read as Predbat reads a flag: a scalar is every slot's, a list entry its own slot's. Discovery owns the
    invert settings on its slots - the record says whether each sensor needs inverting - so the value is replaced; the warning says
    so, and to remove it. None where the snapshot gives none, nor where the invert is the user's (it, or the setting it describes,
    is skipped or kept at the slot: _discovered_value() then keeps the live entry; or the setting it describes is the user's
    value kept because the record does not bind it, whose flag is the user's too). A single value with a manual slot beside it is
    that inverter's too, and removing it would flip its sign, so the advice is then to give it as a list, one entry per inverter.
    """
    warnings = []
    has_manual = any(entry["origin"] == "manual" for entry in slots)
    for entry in slots:
        if entry["origin"] != "discovered":
            continue
        for setting in sorted(INVERT_SETTINGS):
            user = _live_invert(apps_yaml, setting, entry["slot"])
            described = entry["settings"].get(INVERT_SETTINGS[setting])
            if user is None or _user_owns_slot(entry, setting, apps_yaml) or _user_owns_slot(entry, INVERT_SETTINGS[setting], apps_yaml) or (isinstance(described, dict) and described.get("user_fallback")):
                continue
            value = _discovered_value(entry, setting, apps_yaml, args)
            if user != value:
                single = has_manual and not isinstance(apps_yaml.get(setting), (list, tuple))
                advice = "give {} as a list with one entry per inverter to keep it for your other inverters".format(setting) if single else "remove it from apps.yaml"
                warnings.append("Inverter slot {}: {} is {} in apps.yaml but {} inverter {} needs {} - discovery sets it; {}".format(entry["slot"], setting, user, entry["source"], entry["device_id"], value, advice))
    return warnings


def _descriptor_value(descriptor):
    """What a binding writes: its entity_id, else its value; None when there is no binding."""
    if not isinstance(descriptor, dict):
        return None
    return descriptor["entity_id"] if "entity_id" in descriptor else descriptor.get("value")


def _live_invert(args, setting, slot):
    """The live args entry of an INVERT_SETTINGS member at slot: a scalar (not None) is every inverter's, as get_arg reads a boolean flag; a list is per slot."""
    value = args.get(setting)
    if value is not None and not isinstance(value, (list, tuple)):
        return value
    return slot_value(value, slot)


def _user_owns_slot(entry, setting, apps_yaml):
    """Whether a discovered slot leaves setting to the user: skipped, or kept and the snapshot gives the slot a value."""
    return setting in entry.get("skip_settings", ()) or (setting in entry.get("keep_user_settings", ()) and slot_value(apps_yaml.get(setting), entry["slot"]) is not None)


def _unresolved_at_slot(entry, setting, apps_yaml, args):
    """Whether a slot's setting is the user's and unset because it never resolved: no live entry, and the snapshot's is a re: pattern."""
    if not _user_owns_slot(entry, setting, apps_yaml) or slot_value(args.get(setting), entry["slot"]) is not None:
        return False
    user = slot_value(apps_yaml.get(setting), entry["slot"])
    return isinstance(user, str) and user.startswith("re:")


def _discovered_value(entry, setting, apps_yaml, args):
    """A discovered slot's entry for one binding setting.

    A skipped setting, or a kept one the snapshot gives a value at this slot (a re: pattern counts), is the user's (a
    kept one the snapshot gives as a single value, and a skipped summed one, are not decided at all - see desired_args()).
    A slot-indexed one keeps the live args entry, which may be a resolved pattern or another writer's value, or takes the
    snapshot's entry where the live list has none: a pass with fewer slots shortened it, and an inverter that joins later
    must still get the user's entry for its slot. An unresolved re: pattern is never written: the slot is left unset
    (None). A kept summed one takes the snapshot's entry, since replay rewrites those lists and a live index stops meaning
    a slot. Otherwise it is the bound entity id or value, None when unbound - except pv_power, which is a fixed 0, and an
    INVERT_SETTINGS member, which is whether the descriptor of the setting it describes is marked invert (False when that
    setting is unbound or carries no invert). An invert follows the setting it describes: where that one is skipped or
    kept at this slot the entity is the user's, so the invert keeps its live entry (_live_invert) too, or the snapshot's
    where the live list has none, unless the setting is left unset by an unresolved pattern. Where it is the user's value
    kept because the record does not bind it, the invert is the user's own flag from the baseline (user_invert).
    """
    if setting in INVERT_SETTINGS:
        described = INVERT_SETTINGS[setting]
        if _user_owns_slot(entry, setting, apps_yaml) or _user_owns_slot(entry, described, apps_yaml):
            live = _live_invert(args, setting, entry["slot"])
            if live is not None or _unresolved_at_slot(entry, described, apps_yaml, args):
                return live
            return _live_invert(apps_yaml, setting, entry["slot"])
    elif _user_owns_slot(entry, setting, apps_yaml):
        if setting in SUMMED_SETTINGS:
            return slot_value(apps_yaml.get(setting), entry["slot"])
        live = slot_value(args.get(setting), entry["slot"])
        if live is not None or _unresolved_at_slot(entry, setting, apps_yaml, args):
            return live
        return slot_value(apps_yaml.get(setting), entry["slot"])
    if setting in INVERT_SETTINGS:
        descriptor = entry["settings"].get(INVERT_SETTINGS[setting])
        if isinstance(descriptor, dict) and "user_invert" in descriptor:
            return descriptor["user_invert"]
        return bool(descriptor.get("invert", False)) if isinstance(descriptor, dict) else False
    value = _descriptor_value(entry["settings"].get(setting))
    return 0 if value is None and setting == "pv_power" else value


def _slot_entry(entry, setting, apps_yaml, args):
    """One slot's entry for inverter_type or a binding setting, before compacting and extras.

    A manual slot keeps the live args entry, except for the summed settings, which come from its own
    settings (taken from the snapshot by build_bindings), and an INVERT_SETTINGS member given as a scalar, which
    is every inverter's flag and so is the entry at every manual slot. A free slot has its inverter_type and nothing else.
    """
    if entry["origin"] == "discovered":
        return entry["inverter_type"] if setting == "inverter_type" else _discovered_value(entry, setting, apps_yaml, args)
    if entry["origin"] == "manual":
        if setting in INVERT_SETTINGS:
            return _live_invert(args, setting, entry["slot"])
        return _descriptor_value(entry["settings"].get(setting)) if setting in SUMMED_SETTINGS else slot_value(args.get(setting), entry["slot"])
    return entry["inverter_type"] if setting == "inverter_type" else None


def _slot_extras(entries, setting):
    """The discovered slots' extra entity ids for one summed setting, in slot order, each once."""
    found = []
    for entry in entries:
        if entry.get("origin") != "discovered":
            continue
        for entity_id in (entry.get("extra_entities") or {}).get(setting, ()):
            if entity_id not in found:
                found.append(entity_id)
    return found


def _setting_values(entries, setting, apps_yaml, args, extras):
    """One decided setting's list: each slot's entry (None left out of a compact one), then for a summed one the slots' extra_entities and the site extras."""
    values = [_slot_entry(entry, setting, apps_yaml, args) for entry in entries]
    if setting in COMPACT_SETTINGS:
        values = [value for value in values if value is not None]
    if setting in SUMMED_SETTINGS:
        site_extras = list(extras.get(setting) or [])
        values += [entity_id for entity_id in _slot_extras(entries, setting) if entity_id not in values and entity_id not in site_extras]
        values += site_extras
    return values


def _pv_only_beside_manual(entries, apps_yaml, args, extras):
    """With no discovered slot, only pv_today and pv_power are decided, and only where a source adds PV-only devices to them.

    Every inverter is then configured by hand (or there is none): the hand-written list keeps every entry, and the PV-only
    devices follow it - Fox solar beside another make's battery written into apps.yaml. Nothing else is decided.
    """
    desired = {}
    num_inverters = max(_num_inverters(apps_yaml), 0)
    for setting in ("pv_today", "pv_power"):
        value = apps_yaml.get(setting)
        user_extras = [entry for entry in (list(value) if isinstance(value, (list, tuple)) else ([] if value is None else [value]))[num_inverters:] if entry is not None]
        if len(extras.get(setting) or []) > len(user_extras):
            values = _setting_values(entries, setting, apps_yaml, args, extras)
            if any(value is not None for value in values):
                desired[setting] = values
    return desired


def _bound_tuning(entries):
    """The WRITTEN_TUNING members some discovered slot's record binds (a descriptor that is not a user fallback)."""
    found = set()
    for entry in entries:
        if entry.get("origin") != "discovered":
            continue
        for setting in WRITTEN_TUNING:
            descriptor = entry["settings"].get(setting)
            if isinstance(descriptor, dict) and not descriptor.get("user_fallback"):
                found.add(setting)
    return found


def _tuning_entry(entry, setting, apps_yaml, args):
    """One slot's entry for a written tuning setting: a discovered slot keeps the user's value where apps.yaml gives one, else takes its record's; a manual slot keeps its live entry.

    The user's value is the live entry (a resolved pattern stays resolved), or apps.yaml's own entry at that slot when
    the live list no longer reaches it: a pass with fewer slots shortened the list, and an inverter that joins a cycle
    late must still get the cap the user wrote for its slot.
    """
    if entry.get("origin") == "discovered":
        user = slot_value(apps_yaml.get(setting), entry["slot"])
        if user is not None:
            live = slot_value(args.get(setting), entry["slot"])
            return live if live is not None else user
        return _discovered_value(entry, setting, apps_yaml, args)
    if entry.get("origin") == "manual":
        return slot_value(args.get(setting), entry["slot"])
    return None


def _is_number(value):
    """Whether value is an int or a float; a bool is neither here."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_number(value):
    """value as a float when it is a number, or text that is one; else None. nan compares with nothing, so it is not one."""
    if not (_is_number(value) or isinstance(value, str)):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return None if math.isnan(number) else number


def _device_limit(entry, setting):
    """The limit a discovered slot's record gives for setting, or None."""
    descriptor = entry["settings"].get(setting) if entry.get("origin") == "discovered" else None
    value = descriptor.get("value") if isinstance(descriptor, dict) else None
    return value if _is_number(value) else None


def _limited_values(entries, setting, apps_yaml):
    """One LIMITED_SETTINGS member as (each slot's entry, warnings, infos); three empty lists when no slot's record gives a limit.

    The user's value is the snapshot's (the coordinator's holds a {name} template expanded, or as written where it cannot
    resolve), never the live args', so an earlier pass's result is not taken for theirs. A single value counts for every inverter, as Predbat reads it, and
    is kept as the snapshot gives it where it applies.
    """
    limits = [_device_limit(entry, setting) for entry in entries]
    values, warnings, infos = [], [], []
    if all(limit is None for limit in limits):
        return values, warnings, infos
    given = apps_yaml.get(setting)
    for entry, limit in zip(entries, limits):
        user = slot_value(given, entry["slot"]) if isinstance(given, (list, tuple)) else given
        if limit is None:
            values.append(LIMITED_SETTINGS[setting] if user is None else user)
            continue
        number = _as_number(user)
        if number is not None and number < limit:
            values.append(user)
            continue
        values.append(limit)
        if user is not None and number is None:
            warnings.append("Inverter slot {}: {} in apps.yaml is {!r}, which is not a number - using the inverter's own limit {}".format(entry["slot"], setting, user, limit))
        elif number is not None and number > limit:
            infos.append("Coordinator: inverter slot {}: {} is {}, the inverter's own limit, not the {} in apps.yaml".format(entry["slot"], setting, limit, user))
    return values, warnings, infos


def limit_messages(bindings: dict, apps_yaml: dict) -> tuple[list[str], list[str]]:
    """(warnings, infos) about the user values the LIMITED_SETTINGS rule does not use as written. Pure."""
    warnings, infos = [], []
    for setting in LIMITED_SETTINGS:
        _, setting_warnings, setting_infos = _limited_values((bindings or {}).get("inverters", []), setting, apps_yaml)
        warnings += setting_warnings
        infos += setting_infos
    return warnings, infos


def desired_args(bindings: dict, apps_yaml: dict, args: dict) -> dict:
    """The full value of every arg the bindings decide: {setting: list-or-scalar}, None for a key that should be absent. Pure.

    Decided: num_inverters (the slot count), inverter_type and every BINDING_SETTINGS member, and the site
    settings the bindings carry. Slot-indexed settings are lists as long as the slot count; COMPACT_SETTINGS
    are the slots' entries in slot order with None left out, then each discovered slot's extra_entities in slot
    order, then site extras; pv_power is slot-indexed, then the same extras. A slot's extra entity already in the
    list (the user named it in apps.yaml, say) is not added again, so it is counted once. A list whose every entry is None is None.

    A kept site setting (SITE_SETTINGS in a discovered slot's keep_user_settings) that the snapshot gives a value is not
    decided either: args keep the user's value instead of the record's.

    A kept setting (a discovered slot's keep_user_settings) that the snapshot gives as a single value - not a
    list, and not None or absent; 0 and False count - is the user's for the whole key: nothing is decided for
    it, so args keep it exactly as they hold it, for every slot, manual or discovered. That is what
    set_arg_auto(..., overwrite=False) did: it kept the user's whole value, never only its first entry. A list
    value is per slot, as _discovered_value() describes.

    A SUMMED_SETTINGS member that any discovered slot skips is the user's for the whole key too, whatever apps.yaml
    gives: nothing is decided for it, for any slot, extra or PV-only device. Its list is a site total, not indexed
    by slot, so rebuilding it from per-slot entries plus the entries past num_inverters would count the user's own
    entries twice whenever num_inverters is below the discovered slot count. Left undecided, args keep it exactly
    as apps.yaml (resolved) had it, as when GE Cloud never wrote a skipped load_today.

    A WRITTEN_TUNING member is decided only when some discovered slot's record binds it. Each slot's entry follows
    the kept-setting rule whatever the source's options: the user's own value wherever apps.yaml gives the slot one (a
    single value is inverter 0's), else the record's; a manual slot keeps its live entry. It is never cleared: when no
    entry has a value, or no record binds it, args keep whatever they hold.

    A LIMITED_SETTINGS member is decided only when some discovered slot's record gives it a number, the device's own
    limit; then every slot has an entry. A slot with a limit takes the lower of it and the user's value, any other slot
    the user's value, or Predbat's default. A user value that is not a number gives way to a limit. The user's value is
    the snapshot's entry at the slot, a single value counting for every slot. It is never cleared.

    With no discovered slot, only pv_today and pv_power can be decided, where a source counts PV-only devices beside
    inverters configured by hand (_pv_only_beside_manual()); otherwise nothing is: {}.
    """
    entries = (bindings or {}).get("inverters", [])
    site = (bindings or {}).get("site") or {}
    extras = site.get("extras") or {}
    if not any(entry.get("origin") == "discovered" for entry in entries):
        return _pv_only_beside_manual(entries, apps_yaml, args, extras)
    kept = {setting for entry in entries if entry.get("origin") == "discovered" for setting in entry.get("keep_user_settings", ())}
    user_owned = {setting for setting in kept if apps_yaml.get(setting) is not None and not isinstance(apps_yaml.get(setting), (list, tuple))}
    user_owned |= {setting for entry in entries if entry.get("origin") == "discovered" for setting in entry.get("skip_settings", ()) if setting in SUMMED_SETTINGS}
    desired = {"num_inverters": len(entries)}
    for setting in sorted((BINDING_SETTINGS | {"inverter_type"}) - user_owned):
        values = _setting_values(entries, setting, apps_yaml, args, extras)
        desired[setting] = values if any(value is not None for value in values) else None
    for setting in sorted(_bound_tuning(entries)):
        values = [_tuning_entry(entry, setting, apps_yaml, args) for entry in entries]
        if any(value is not None for value in values):
            desired[setting] = values
    for setting in LIMITED_SETTINGS:
        values = _limited_values(entries, setting, apps_yaml)[0]
        if values:
            desired[setting] = values
    for name, descriptor in (site.get("settings") or {}).items():
        # A kept site setting apps.yaml gives a value is the user's, as a kept per-slot one is
        if name in kept and apps_yaml.get(name) is not None:
            continue
        desired[name] = _descriptor_value(descriptor)
    return desired


def _entry_writes(desired, live):
    """The indices to write one at a time to turn a live list into desired, or None when it takes one whole-value write.

    A whole-value write is needed when live is not a list, is longer than desired, or an entry must become
    None: set_arg(setting, None, index) would delete the whole key. It is also needed when live is shorter and desired
    ends in None: an index write pads only up to the index it sets, so the list would stay short of the slot count and
    the last inverter would read past its end ("Out of range index", every cycle).
    """
    if not isinstance(live, list) or len(live) > len(desired):
        return None
    if len(live) < len(desired) and desired and desired[-1] is None:
        return None
    changed = [index for index, value in enumerate(desired) if slot_value(live, index) != value]
    return None if any(desired[index] is None for index in changed) else changed


def replay_bindings(bindings: dict, apps_yaml: dict, args: dict, set_arg) -> list[tuple[str, int | None]]:
    """Write only what differs from args, through set_arg(arg, value, index=None). Return the (setting, index) pairs written; index is None for a whole-value write.

    set_arg has PredBat.set_arg's semantics: a None value deletes the key, a value with an index pads the
    list with None and sets that entry, a value without one replaces the whole value.
    """
    written = []
    for setting, value in sorted(desired_args(bindings, apps_yaml, args).items()):
        present = setting in args
        live = args[setting] if present else None
        if value is None:
            if present:
                set_arg(setting, None)
                written.append((setting, None))
            continue
        if not isinstance(value, list):
            if not present or live != value:
                set_arg(setting, value)
                written.append((setting, None))
            continue
        indices = _entry_writes(value, live if present else [])
        if indices is None:
            set_arg(setting, list(value))
            written.append((setting, None))
            continue
        for index in indices:
            set_arg(setting, value[index], index=index)
            written.append((setting, index))
    return written
