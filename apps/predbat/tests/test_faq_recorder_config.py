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

import os
import re

import yaml

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
SOURCE_DIR = os.path.join(REPO_ROOT, "apps", "predbat")
FAQ_PATH = os.path.join(REPO_ROOT, "docs", "faq.md")

PREFIX = "predbat"

# Entities reached through a local variable rather than written inline at the history call, so the
# source scan below can't see them - the ML load model builds the rates two from self.prefix before
# handing them to minute_data_import_export(), the load-gap fallback builds load_energy_h0 into a local
# (fetch.py), supplier billing reads cost_today_import through history_minute_data(".cost_today_import"),
# the carbon forecast builds carbon_now into a local (fetch.py), and the control-failure monitor reads its two
# entities through a read = self.load_previous_value_from_ha alias (predbat.py)
INDIRECT_HISTORY_ENTITIES = ["{}.{}".format(PREFIX, name) for name in ("rates", "rates_export", "load_energy_h0", "cost_today_import", "carbon_now", "control_failures", "control_failures_total")]

# First argument of a history call, i.e. the entity being asked for. All three readers count:
# get_history_with_now_attrs() wraps get_history_wrapper() but is written as its own call, so
# scanning only the inner name silently misses every chart that uses the wrapper - which is how
# predbat.soc_kw_best came to be read without being recorded. load_previous_value_from_ha() falls back
# to get_history_wrapper() when an entity has no state, which is how the running totals (savings,
# carbon, register writes...) survive a Home Assistant restart (#6288).
HISTORY_CALL_RE = re.compile(r"(?:get_history_(?:wrapper|with_now_attrs)|load_previous_value_from_ha)\(\s*(?:entity_id\s*=\s*)?([^,)]+)")
# Predbat's own entities, written as self.prefix + ".name" / "sensor." + self.prefix + "_name"
OWN_DOMAIN_RE = re.compile(r'self\.prefix\s*\+\s*"\.([a-z0-9_]+)"')
OWN_SENSOR_RE = re.compile(r'"sensor\."\s*\+\s*self\.prefix\s*\+\s*"_([a-z0-9_]+)"')
# PredHeat's entities, which the web PredHeat charts read as get_predheat_history(prefix + "name"), with
# prefix being PredHeat's own ("predheat.") - those reads are noted by the recorder check too (#6288)
PREDHEAT_PREFIX = "predheat"
PREDHEAT_HISTORY_RE = re.compile(r'get_predheat_history\(\s*prefix\s*\+\s*"([a-z0-9_]+)"')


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
    """Return the set of Predbat and PredHeat owned entities whose history the Predbat source reads."""
    entities = set(INDIRECT_HISTORY_ENTITIES)
    for name in sorted(os.listdir(SOURCE_DIR)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(SOURCE_DIR, name), "r") as handle:
            source = handle.read()
        for match in PREDHEAT_HISTORY_RE.findall(source):
            entities.add("{}.{}".format(PREDHEAT_PREFIX, match))
        for argument in HISTORY_CALL_RE.findall(source):
            for match in OWN_DOMAIN_RE.findall(argument):
                entities.add("{}.{}".format(PREFIX, match))
            for match in OWN_SENSOR_RE.findall(argument):
                entities.add("sensor.{}_{}".format(PREFIX, match))
    return entities


def _is_recorded(entity_id, recorder):
    """Return True if Home Assistant would record this entity under the given filter.

    Mirrors the "exclude domains, include entities" case of Home Assistant's own recorder entity
    filter: an entity in an excluded domain is recorded only when it is named in include.entities,
    and an entity in any other domain is recorded unless it is named in exclude.entities. Note that
    include.entities does *not* rescue an entity that exclude.entities names in a domain which
    isn't itself excluded.
    """
    exclude = recorder.get("exclude", {}) or {}
    include = recorder.get("include", {}) or {}
    exclude_domains = exclude.get("domains", []) or []
    exclude_entities = exclude.get("entities", []) or []
    include_entities = include.get("entities", []) or []

    domain = entity_id.split(".")[0]
    if domain in exclude_domains:
        return entity_id in include_entities
    return entity_id not in exclude_entities


def test_faq_recorder_config(my_predbat):
    """Check the FAQ's recorder example still records every entity Predbat reads history for."""
    failed = False
    print("**** Running FAQ recorder configuration tests ****")

    recorder = _load_recorder_example()
    if recorder is None:
        print("ERROR: docs/faq.md no longer contains a recorder filter example to check")
        return True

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
