# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""
APPS_SCHEMA in config.py is the one home for each apps.yaml setting's description and validation spec.

These tests check that the keys the apps.yaml editor once described by hand in web.py are in APPS_SCHEMA, and that
validating them does not warn on any shipped template or on the edge cases a real install meets.
"""

import glob
import os
import re

import yaml

from config import APPS_SCHEMA, CONFIG_ITEMS

# apps.yaml keys the editor schema used to hand-write in web.py because APPS_SCHEMA lacked them
ADDED_KEYS = (
    "grid_power",
    "auto_restart",
    "charge_limit_enable",
    "discharge_target_soc",
    "battery_temperature_history",
    "battery_temperature_charge_curve",
    "inverter_clock_skew_start",
    "inverter_clock_skew_end",
    "inverter_clock_skew_discharge_start",
    "inverter_clock_skew_discharge_end",
    "octopus_saving_session",
    "octopus_free_session",
    "metric_standing_charge",
    "geserial",
    "geserial2",
)


def validation_spec(name):
    """Return APPS_SCHEMA[name] without its description: the part validate_config acts on, for tests that pin it."""
    return {key: value for key, value in APPS_SCHEMA[name].items() if key != "description"}


# A Home Assistant state that is valid for each sensor_type token
STATE_FOR_SENSOR_TYPE = {"float": "1.5", "integer": "1", "boolean": "on", "string": "on"}

# Serials for the {geserial} placeholders, which get_arg substitutes into entity ids before reading them
TEMPLATE_SERIALS = {"geserial": "ce1234", "geserial2": "ce5678"}

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "..", "templates")


class _TemplateLoader(yaml.SafeLoader):
    """A YAML loader that reads a template's custom tags (such as !secret) as None."""


_TemplateLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _validate_args(my_predbat, extra_args, extra_states=None, apply=None):
    """Run validate_config with extra args and states, then restore both in place; return arg_errors and args seen."""
    saved_args = my_predbat.args.copy()
    saved_states = my_predbat.ha_interface.dummy_items.copy()
    try:
        my_predbat.args.update(extra_args)
        if extra_states:
            my_predbat.ha_interface.dummy_items.update(extra_states)
        if apply:
            apply()
        my_predbat.validate_config()
        return dict(my_predbat.arg_errors), dict(my_predbat.args)
    finally:
        # In place: a ComponentBase holds a reference to base.args, so reassigning would leave it stale
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items = saved_states


def _entity_states(value, spec):
    """Return a state for every entity id in a sensor value, valid for the spec's first sensor_type token."""
    sensor_type = (spec.get("sensor_type") or "string").split("|")[0]
    state = STATE_FOR_SENSOR_TYPE.get(sensor_type, "on")
    values = value if isinstance(value, list) else [value]
    return {_substitute_serials(item): state for item in values if isinstance(item, str) and "." in item}


def _resolve_lookups(value):
    """Stand in for auto_config: replace each 're:' lookup with an entity id in the domain the pattern names."""
    if isinstance(value, list):
        return [_resolve_lookups(item) for item in value]
    if isinstance(value, str) and value.startswith("re:"):
        domain = re.match(r"re:\(?([a-z_]+)\\?\.", value)
        return "{}.resolved_lookup".format(domain.group(1) if domain else "sensor")
    return value


def _substitute_serials(entity_id):
    """Fill an entity id's {geserial} placeholders the way get_arg does, leaving any other braces alone."""
    for placeholder, serial in TEMPLATE_SERIALS.items():
        entity_id = entity_id.replace("{" + placeholder + "}", serial)
    return entity_id


def test_added_keys_in_schema():
    """Every key the editor used to describe by hand is in APPS_SCHEMA."""
    failed = 0
    for name in ADDED_KEYS:
        if name not in APPS_SCHEMA:
            print("ERROR: {} is missing from APPS_SCHEMA".format(name))
            failed += 1
    return failed


def test_templates_validate_added_keys(my_predbat):
    """No shipped template sets an added key in a way APPS_SCHEMA validation rejects."""
    failed = 0
    template_files = sorted(glob.glob(os.path.join(TEMPLATES_DIR, "*.yaml")))
    if not template_files:
        print("ERROR: no templates found in {}".format(TEMPLATES_DIR))
        return 1
    checked = 0
    for path in template_files:
        with open(path) as handle:
            document = yaml.load(handle, Loader=_TemplateLoader) or {}
        for app in document.values():
            if not isinstance(app, dict):
                continue
            for name in ADDED_KEYS:
                if name not in app or name not in APPS_SCHEMA:
                    continue
                value = _resolve_lookups(app[name])
                extra_args = {name: value, "num_inverters": app.get("num_inverters", 1), "num_cars": app.get("num_cars", 1)}
                # A geserial key is the placeholder itself; every other key reads entity ids built from it
                if name not in TEMPLATE_SERIALS:
                    extra_args.update(TEMPLATE_SERIALS)
                errors, _ = _validate_args(my_predbat, extra_args, _entity_states(value, APPS_SCHEMA[name]))
                checked += 1
                if name in errors:
                    print("ERROR: {} in {} fails validation: {}".format(name, os.path.basename(path), errors[name]))
                    failed += 1
    if checked == 0:
        print("ERROR: no template sets any added key, so nothing was checked")
        failed += 1
    return failed


def test_added_keys_edge_cases(my_predbat):
    """The added keys stay quiet on the inputs a real install meets, and are now validated."""
    failed = 0

    # An Octopus lookup that matches nothing is removed before validation, as on an install without Octopus
    def resolve_lookups():
        """Run the final regular-expression pass, which disables unmatched lookups."""
        my_predbat.auto_config(final=True)

    errors, args = _validate_args(my_predbat, {"octopus_saving_session": "re:(event.no_such_octopus_entity_xyz)"}, apply=resolve_lookups)
    if "octopus_saving_session" in args or "octopus_saving_session" in errors:
        print("ERROR: an unmatched octopus_saving_session lookup was kept or flagged: {}".format(errors.get("octopus_saving_session")))
        failed += 1

    errors, _ = _validate_args(my_predbat, {"metric_standing_charge": 0.45})
    if "metric_standing_charge" in errors:
        print("ERROR: a fixed metric_standing_charge of 0.45 is flagged: {}".format(errors["metric_standing_charge"]))
        failed += 1

    errors, _ = _validate_args(my_predbat, {"octopus_saving_session": "event.octopus_energy_saving_session_events"}, {"event.octopus_energy_saving_session_events": "unknown"})
    if "octopus_saving_session" in errors:
        print("ERROR: an octopus_saving_session entity reporting unknown is flagged: {}".format(errors["octopus_saving_session"]))
        failed += 1

    errors, _ = _validate_args(my_predbat, {"num_inverters": 2, "charge_limit_enable": ["switch.givtcp_enable_charge_target"]}, {"switch.givtcp_enable_charge_target": "on"})
    if "charge_limit_enable" in errors:
        print("ERROR: a one-entry charge_limit_enable on two inverters is flagged: {}".format(errors["charge_limit_enable"]))
        failed += 1

    # GivTCP leaves out these controls on inverters that lack them (givtcp.py DISCHARGE_TARGET_UNSUPPORTED_MODELS) and the
    # runtime ignores a missing one, so a template line pointing at an absent or unavailable entity must stay quiet
    for name, entity in (("discharge_target_soc", "number.givtcp_ce1234_discharge_target_soc_1"), ("charge_limit_enable", "switch.givtcp_ce1234_enable_charge_target")):
        errors, _ = _validate_args(my_predbat, {name: [entity]})
        if name in errors:
            print("ERROR: {} pointing at an entity the inverter does not publish is flagged: {}".format(name, errors[name]))
            failed += 1
        errors, _ = _validate_args(my_predbat, {name: [entity]}, {entity: "unavailable"})
        if name in errors:
            print("ERROR: {} pointing at an unavailable entity is flagged: {}".format(name, errors[name]))
            failed += 1
        # The coordinator writes a blank entry for an inverter in a mixed fleet that lacks the control (bindings.desired_args)
        errors, _ = _validate_args(my_predbat, {"num_inverters": 2, name: [entity, None]}, {entity: "on" if name == "charge_limit_enable" else "50"})
        if name in errors:
            print("ERROR: {} with a blank entry for the second inverter is flagged: {}".format(name, errors[name]))
            failed += 1

    # Predbat's Octopus component points octopus_saving_session at its own entity, which is not published again until the
    # next device fetch after a restart - so the entity being absent at the first validation must stay quiet
    errors, _ = _validate_args(my_predbat, {"octopus_saving_session": "binary_sensor.predbat_octopus_a_123_saving_session"})
    if "octopus_saving_session" in errors:
        print("ERROR: octopus_saving_session pointing at a not-yet-published entity is flagged: {}".format(errors["octopus_saving_session"]))
        failed += 1

    # A list 're:' lookup that matches nothing becomes [None] rather than being removed (userinterface.py resolve_arg_re)
    for name in ("battery_temperature_history", "grid_power"):
        errors, _ = _validate_args(my_predbat, {name: [None]})
        if name in errors:
            print("ERROR: {} holding an unmatched list lookup ([None]) is flagged: {}".format(name, errors[name]))
            failed += 1

    errors, _ = _validate_args(my_predbat, {"inverter_clock_skew_start": "abc"})
    if "inverter_clock_skew_start" not in errors:
        print("ERROR: inverter_clock_skew_start 'abc' passed validation, so the key is not validated")
        failed += 1

    return failed


# The openings of the generic text web.py once made up for an APPS_SCHEMA key nobody had described
FILLER_OPENINGS = (
    "Home Assistant entity or list of entities supplying ",
    "Controls whether Predbat uses the ",
    "Structured apps.yaml configuration for ",
    "Ordered apps.yaml values for ",
    "Configuration value used by Predbat for ",
)


def test_every_key_described():
    """Every APPS_SCHEMA entry carries a description of at least 24 characters."""
    failed = 0
    for name, spec in APPS_SCHEMA.items():
        description = spec.get("description")
        if not isinstance(description, str) or len(description.strip()) < 24:
            print("ERROR: APPS_SCHEMA['{}'] has no usable description: {!r}".format(name, description))
            failed += 1
    return failed


def test_no_filler_descriptions():
    """No APPS_SCHEMA description is the generic filler web.py used to make up."""
    failed = 0
    for name, spec in APPS_SCHEMA.items():
        description = spec.get("description") or ""
        if description.startswith(FILLER_OPENINGS):
            print("ERROR: APPS_SCHEMA['{}'] has a filler description: {!r}".format(name, description))
            failed += 1
    return failed


def test_editor_schema_uses_config_descriptions():
    """The apps.yaml editor shows each APPS_SCHEMA key's description from config.py, or its CONFIG_ITEMS one where that exists."""
    from web import build_apps_json_schema

    failed = 0
    config_descriptions = {item["name"]: item["description"] for item in CONFIG_ITEMS if item.get("name") and item.get("description")}
    properties = build_apps_json_schema()["$defs"]["predbatApp"]["properties"]
    for name, spec in APPS_SCHEMA.items():
        expected = config_descriptions.get(name, spec.get("description"))
        actual = properties.get(name, {}).get("description")
        if actual != expected:
            print("ERROR: the editor describes {} as {!r}, expected {!r}".format(name, actual, expected))
            failed += 1
    return failed


def test_web_holds_no_apps_descriptions():
    """web.py keeps no apps.yaml description text of its own."""
    import web

    failed = 0
    for attribute in ("APPS_SCHEMA_DESCRIPTIONS", "INTEGRATION_SETTING_DESCRIPTIONS", "_apps_schema_description"):
        if hasattr(web, attribute):
            print("ERROR: web.{} still exists; apps.yaml descriptions belong in APPS_SCHEMA".format(attribute))
            failed += 1
    return failed


def run_apps_schema_descriptions_tests(my_predbat):
    """Run the APPS_SCHEMA description and added-key tests; return the number of failures."""
    print("**** Running APPS_SCHEMA descriptions tests ****")
    failed = 0
    failed += test_added_keys_in_schema()
    failed += test_templates_validate_added_keys(my_predbat)
    failed += test_added_keys_edge_cases(my_predbat)
    failed += test_every_key_described()
    failed += test_no_filler_descriptions()
    failed += test_editor_schema_uses_config_descriptions()
    failed += test_web_holds_no_apps_descriptions()
    return failed
