# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for /component_config (WebInterface.html_component_config, web.py), which both component editors read.

A registry default can itself be a credential: ha_key defaults to the add-on's SUPERVISOR_TOKEN and
mcp_secret to the built-in MCP secret. The editor prints each default beside its setting, so the
endpoint must withhold a secret setting's default, and say which settings are secret so the editor
masks them from the registry's own flag rather than guessing from the key name.
"""

import asyncio
import json

from web import WebInterface


class FakeRequest:
    """A minimal aiohttp-request stand-in exposing only the query string the handler reads."""

    def __init__(self, query=None):
        """Store the query string a handler will read."""
        self.query = query or {}


def _component_config(my_predbat, name, args=None):
    """Call /component_config for `name` with the given apps.yaml args and return (status, decoded JSON)."""
    w = WebInterface.__new__(WebInterface)
    w.base = my_predbat
    w.log = my_predbat.log
    w.args = args or {}
    response = asyncio.run(w.html_component_config(FakeRequest({"component_name": name})))
    return response.status, json.loads(response.text)


def test_component_config_withholds_secret_defaults(my_predbat):
    """A secret setting's registry default is not sent, and the setting is marked secret."""
    print("**** test_component_config_withholds_secret_defaults ****")
    from components import COMPONENT_LIST

    failed = False
    ha_key = COMPONENT_LIST["ha"]["args"]["ha_key"]
    saved = ha_key.get("default")
    try:
        # Stand-in for the add-on's SUPERVISOR_TOKEN, which the registry reads at import time
        ha_key["default"] = "supervisor-token-value"
        status, data = _component_config(my_predbat, "ha")
        if status != 200:
            print(f"  ERROR: expected status 200, got {status}")
            return True
        if "supervisor-token-value" in json.dumps(data):
            print("  ERROR: /component_config sent ha_key's default, the supervisor token")
            failed = True
        by_key = {arg["config_key"]: arg for arg in data["args"]}
        if by_key.get("ha_key", {}).get("secret") is not True:
            print(f"  ERROR: expected ha_key marked secret, got {by_key.get('ha_key')!r}")
            failed = True
        if by_key.get("ha_url", {}).get("secret") is not False or by_key["ha_url"].get("default") != "http://supervisor/core":
            print(f"  ERROR: a setting that is not secret keeps its default and is marked not secret, got {by_key.get('ha_url')!r}")
            failed = True
    finally:
        ha_key["default"] = saved

    _, data = _component_config(my_predbat, "mcp")
    mcp_secret = {arg["config_key"]: arg for arg in data.get("args", [])}.get("mcp_secret", {})
    if mcp_secret.get("default") is not None or mcp_secret.get("secret") is not True:
        print(f"  ERROR: expected mcp_secret's built-in default withheld and the setting marked secret, got {mcp_secret!r}")
        failed = True

    if not failed:
        print("PASS: secret defaults are withheld and secret settings are marked")
    return failed


def test_component_config_marks_registry_secrets_whatever_their_name(my_predbat):
    """wallbox_username has no secret-sounding name, but the registry marks it secret, so the endpoint does too."""
    print("**** test_component_config_marks_registry_secrets_whatever_their_name ****")
    _, data = _component_config(my_predbat, "wallbox", {"wallbox_username": "someone@example.com"})
    by_key = {arg["config_key"]: arg for arg in data.get("args", [])}
    failed = False
    if by_key.get("wallbox_username", {}).get("secret") is not True:
        print(f"  ERROR: expected wallbox_username marked secret, got {by_key.get('wallbox_username')!r}")
        failed = True
    if by_key.get("wallbox_poll_seconds", {}).get("secret") is not False:
        print(f"  ERROR: expected wallbox_poll_seconds marked not secret, got {by_key.get('wallbox_poll_seconds')!r}")
        failed = True
    if not failed:
        print("PASS: settings are marked secret from the registry's flag")
    return failed


def test_component_config_types(my_predbat):
    """Every registry setting declares a type, and the endpoint gives the editor the input that type needs."""
    print("**** test_component_config_types ****")
    from components import COMPONENT_LIST
    from config import APPS_SCHEMA, CONFIG_ITEMS

    failed = False
    declared = set(APPS_SCHEMA) | {item["name"] for item in CONFIG_ITEMS}
    for name, info in COMPONENT_LIST.items():
        for arg_info in info["args"].values():
            if arg_info["config"] not in declared:
                print(f"  ERROR: {name} setting {arg_info['config']} has no type: add it to APPS_SCHEMA in config.py")
                failed = True

    expected = {
        "temperature": {"temperature_enable": "boolean", "temperature_latitude": "float", "temperature_longitude": "float", "temperature_url": "text"},
        "web": {"web_username": "text", "web_password": "text", "web_port": "integer"},
        "mcp": {"mcp_enable": "boolean", "mcp_secret": "text", "mcp_port": "integer"},
        "gecloud_data": {"days_previous": "integer_list"},
        "solar": {"pv_scaling": "float", "solcast_sites": "string_list", "forecast_solar": "dict", "pv_forecast_today": "text"},
        "ohme": {"ohme_automatic_octopus_intelligent": "boolean"},
        "fox": {"fox_inverter_sn": "string_list"},
        "gateway": {"gateway_inverter_serial": "string_list", "gateway_live_display_binding": "dict"},
        "dummy_inverter": {"dummy_inverter": "dict"},
    }
    for name, types in expected.items():
        _, data = _component_config(my_predbat, name)
        found = {arg["config_key"]: arg["type"] for arg in data["args"]}
        for key, field_type in types.items():
            if found.get(key) != field_type:
                print(f"  ERROR: expected {key} to be edited as {field_type}, got {found.get(key)}")
                failed = True
    # The choices a dropdown offers, checked against the tables the components read them from
    from deye_const import DEYE_BASE_URLS
    from kraken import KRAKEN_BASE_URLS
    from solax import SOLAX_REGIONS
    from sunsynk_const import SUNSYNK_REGIONS

    for name, key, choices in (("deye", "deye_data_center", DEYE_BASE_URLS), ("kraken", "kraken_provider", KRAKEN_BASE_URLS), ("solax", "solax_region", SOLAX_REGIONS), ("sunsynk", "sunsynk_region", SUNSYNK_REGIONS), ("solax", "solax_plant_id", None)):
        _, data = _component_config(my_predbat, name)
        options = {arg["config_key"]: arg["options"] for arg in data["args"]}[key]
        if options != (list(choices) if choices else None):
            print(f"  ERROR: expected {key} to offer {choices and list(choices)}, got {options}")
            failed = True

    _, data = _component_config(my_predbat, "alert_feed")
    if data["args"][0]["default"] is not None:
        print(f"  ERROR: a dictionary default should not be sent, got {data['args'][0]['default']}")
        failed = True

    # Every registry default of a dropdown is one of its choices
    for info in COMPONENT_LIST.values():
        for arg_info in info["args"].values():
            allowed = APPS_SCHEMA.get(arg_info["config"], {}).get("allowed")
            if allowed and arg_info.get("default") is not None and arg_info["default"] not in allowed:
                print(f"  ERROR: {arg_info['config']} defaults to {arg_info['default']}, which is not in {allowed}")
                failed = True

    if not failed:
        print("PASS: every component setting has the right type")
    return failed


def test_component_config_quoted_numbers_validate(my_predbat):
    """Numbers the Components page used to save as text are not reported as apps.yaml errors."""
    print("**** test_component_config_quoted_numbers_validate ****")
    failed = False
    saved = my_predbat.args.copy()
    quoted = {"mcp_port": "8199", "temperature_latitude": "51.5", "temperature_longitude": "-0.1", "load_ml_max_days_history": "28", "load_ml_database_days": "90", "mcp_enable": "True"}
    plain = {"mcp_port": 8199, "temperature_latitude": 51.5, "temperature_longitude": -0.1, "load_ml_max_days_history": 28, "load_ml_database_days": 90, "mcp_enable": True}
    try:
        for values in (quoted, plain):
            my_predbat.args.update(values)
            my_predbat.validate_config()
            errors = {key: error for key, error in my_predbat.arg_errors.items() if key in values}
            if errors:
                print(f"  ERROR: expected {values} to validate, got {errors}")
                failed = True
    finally:
        # In place: a ComponentBase holds a reference to base.args
        my_predbat.args.clear()
        my_predbat.args.update(saved)
    if not failed:
        print("PASS: quoted and plain numbers both validate")
    return failed


def run_web_component_config_tests(my_predbat):
    """Run every /component_config test."""
    failed = False
    failed |= test_component_config_withholds_secret_defaults(my_predbat)
    failed |= test_component_config_marks_registry_secrets_whatever_their_name(my_predbat)
    failed |= test_component_config_types(my_predbat)
    failed |= test_component_config_quoted_numbers_validate(my_predbat)
    return failed
