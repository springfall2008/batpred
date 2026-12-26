# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Keep the recorder filter example in docs/faq.md consistent with the entities Predbat reads history
for (issue #4583).

Users copy that example into configuration.yaml verbatim, so any Predbat entity it stops Home
Assistant recording is an entity Predbat can no longer read the history of - which silently breaks
whatever feature needed it. In #4583 the reporter's Plan History and Yesterday Without Predbat
views were empty and PV calibration was disabled on every cycle, both because the recorder wasn't
storing the predbat.* entities those features read.
"""

import fnmatch
import os
import re

import yaml

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
SOURCE_DIR = os.path.join(REPO_ROOT, "apps", "predbat")
FAQ_PATH = os.path.join(REPO_ROOT, "docs", "faq.md")

PREFIX = "predbat"

# Entities reached through a local variable rather than written inline at the history call, so the
# source scan below can't see them - the ML load model builds these two from self.prefix before
# handing them to minute_data_import_export()
INDIRECT_HISTORY_ENTITIES = ["{}.rates".format(PREFIX), "{}.rates_export".format(PREFIX)]

# First argument of a history call, i.e. the entity being asked for. All three readers count:
# get_history_with_now_attrs() wraps get_history_wrapper() but is written as its own call, so
# scanning only the inner name silently misses every chart that uses the wrapper - which is how
# predbat.soc_kw_best came to be read without being recorded. load_previous_value_from_ha() falls
# back to the history when the current state is unavailable, which is how the running totals
# (savings_total_*, cost_total_car, carbon_total) survive a restart.
HISTORY_CALL_RE = re.compile(r"(?:get_history_(?:wrapper|with_now_attrs)|load_previous_value_from_ha)\(\s*(?:entity_id\s*=\s*)?([^,)]+)")
# Predbat's own entities, written as self.prefix + ".name" / "sensor." + self.prefix + "_name"
OWN_DOMAIN_RE = re.compile(r'self\.prefix\s*\+\s*"\.([a-z0-9_]+)"')
OWN_SENSOR_RE = re.compile(r'"sensor\."\s*\+\s*self\.prefix\s*\+\s*"_([a-z0-9_]+)"')
# A history reader bound to a local name first (read = self.load_previous_value_from_ha), then called
# as read(self.prefix + ".name"), which is how control_failures and control_failures_total are restored
HISTORY_ALIAS_RE = re.compile(r"\b([a-z_][a-z0-9_]*)\s*=\s*self\.(?:get_history_(?:wrapper|with_now_attrs)|load_previous_value_from_ha)\s*$", re.M)
# history_minute_data(".name", days) adds self.prefix itself, so its argument is only the suffix
HISTORY_SUFFIX_RE = re.compile(r'history_minute_data\(\s*"\.([a-z0-9_]+)"')
# An own entity assigned to a local name first (entity_id = self.prefix + ".name") and then passed to a
# history reader a few lines further on, which is how load_energy_h0 (load history fill) and carbon_now
# (carbon history, read through minute_data_import_export) are read
OWN_ASSIGN_RE = re.compile(r'\b([a-z_][a-z0-9_]*)\s*=\s*self\.prefix\s*\+\s*"\.([a-z0-9_]+)"\s*$', re.M)
HISTORY_READERS = r"(?:get_history_(?:wrapper|with_now_attrs)|load_previous_value_from_ha|minute_data_import_export)"
ASSIGN_LOOKAHEAD_LINES = 15


def _load_recorder_example():
    """Return the recorder filter example from the FAQ as a dict, or None if it isn't there."""
    with open(FAQ_PATH, "r") as handle:
        text = handle.read()
    for block in re.findall(r"```yaml\n(.*?)```", text, re.S):
        parsed = yaml.safe_load(block)
        if isinstance(parsed, dict) and "recorder" in parsed:
            return parsed["recorder"] or {}
    return None


def _entities_read_from_history():
    """Return the set of Predbat owned entities whose history the Predbat source reads."""
    entities = set(INDIRECT_HISTORY_ENTITIES)
    for name in sorted(os.listdir(SOURCE_DIR)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(SOURCE_DIR, name), "r") as handle:
            source = handle.read()
        arguments = HISTORY_CALL_RE.findall(source)
        for alias in set(HISTORY_ALIAS_RE.findall(source)):
            arguments += re.findall(r"\b{}\(\s*([^,)]+)".format(re.escape(alias)), source)
        for argument in arguments:
            for match in OWN_DOMAIN_RE.findall(argument):
                entities.add("{}.{}".format(PREFIX, match))
            for match in OWN_SENSOR_RE.findall(argument):
                entities.add("sensor.{}_{}".format(PREFIX, match))
        for match in HISTORY_SUFFIX_RE.findall(source):
            entities.add("{}.{}".format(PREFIX, match))
        for match in OWN_ASSIGN_RE.finditer(source):
            variable, suffix = match.group(1), match.group(2)
            following = "\n".join(source[match.end() :].split("\n")[1 : ASSIGN_LOOKAHEAD_LINES + 1])
            if re.search(r"{}\([^)]*\b{}\b".format(HISTORY_READERS, re.escape(variable)), following):
                entities.add("{}.{}".format(PREFIX, suffix))
    return entities


def _is_recorded(entity_id, recorder):
    """Return True if Home Assistant would record this entity under the given filter.

    Mirrors the "exclude domains and/or globs, include entities" case of Home Assistant's own recorder
    entity filter, entity_filter_4b() in homeassistant/helpers/entityfilter.py: an entity named in
    include.entities is always recorded, whether an excluded domain, an excluded glob or exclude.entities
    would otherwise drop it. An entity in an excluded domain or matched by an excluded glob is recorded
    only when include.entities names it, and any other entity is recorded unless exclude.entities names it.
    """
    exclude = recorder.get("exclude", {}) or {}
    include = recorder.get("include", {}) or {}
    exclude_domains = exclude.get("domains", []) or []
    exclude_globs = exclude.get("entity_globs", []) or []
    exclude_entities = exclude.get("entities", []) or []
    include_entities = include.get("entities", []) or []

    domain = entity_id.split(".")[0]
    if domain in exclude_domains or any(fnmatch.fnmatchcase(entity_id, glob) for glob in exclude_globs):
        return entity_id in include_entities
    return entity_id in include_entities or entity_id not in exclude_entities


def test_faq_recorder_config(my_predbat):
    """Check the FAQ's recorder example still records every entity Predbat reads history for."""
    # Pin the filter precedence the check below relies on: include.entities wins over every kind of exclusion
    precedence = {"exclude": {"domains": ["predbat"], "entity_globs": ["sensor.predbat_octopus_*"], "entities": ["sensor.predbat_pv_today"]}, "include": {"entities": ["predbat.cost_today", "sensor.predbat_octopus_x", "sensor.predbat_pv_today"]}}
    for entity_id, expected in [("predbat.cost_today", True), ("predbat.other", False), ("sensor.predbat_octopus_x", True), ("sensor.predbat_octopus_y", False), ("sensor.predbat_pv_today", True), ("sensor.other", True)]:
        if _is_recorded(entity_id, precedence) != expected:
            print("ERROR: _is_recorded({}) should be {} under Home Assistant's include/exclude precedence".format(entity_id, expected))
            return True
    failed = False
    print("**** Running FAQ recorder configuration tests ****")

    recorder = _load_recorder_example()
    if recorder is None:
        print("ERROR: docs/faq.md no longer contains a recorder filter example to check")
        return True

    # A domains or entity_globs rule under include puts Home Assistant's recorder into allowlist mode,
    # so every entity not listed (inverter, energy meter and other non-Predbat sensors) stops being
    # recorded (#5507). Only include.entities is safe in this example.
    print("Test: the FAQ recorder example has no domains or entity_globs under include")
    include = recorder.get("include", {}) or {}
    for key in ("domains", "entity_globs"):
        if include.get(key):
            print("ERROR: docs/faq.md recorder example has include.{}, which switches the recorder to allowlist mode and stops it recording every unlisted entity (#5507)".format(key))
            failed = True

    # _is_recorded() itself must treat an exclude.entity_globs match as not recorded, or a future
    # history read of a sensor.predbat_octopus_* / sensor.predbat_kraken_* entity would pass unnoticed
    print("Test: an entity matched by an exclude glob counts as not recorded unless include.entities names it")
    for glob in (recorder.get("exclude", {}) or {}).get("entity_globs", []) or []:
        probe = glob.replace("*", "probe")
        include_entities = (recorder.get("include", {}) or {}).get("entities", []) or []
        if probe not in include_entities and _is_recorded(probe, recorder):
            print("ERROR: {} matches exclude glob {} but _is_recorded() says it is recorded".format(probe, glob))
            failed = True

    needed = _entities_read_from_history()
    if not needed:
        print("ERROR: found no history reads in the Predbat source, the source scan must be broken")
        return True
    print("Test: the FAQ recorder example records all {} entities Predbat reads history for".format(len(needed)))

    for entity_id in sorted(needed):
        if not _is_recorded(entity_id, recorder):
            print("ERROR: docs/faq.md recorder example stops Home Assistant recording {}, whose history Predbat reads".format(entity_id))
            failed = True

    if failed:
        print("ERROR: test_faq_recorder_config FAILED")
    else:
        print("test_faq_recorder_config PASSED")

    return failed
