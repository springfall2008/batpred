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


def run_web_component_config_tests(my_predbat):
    """Run every /component_config test."""
    failed = False
    failed |= test_component_config_withholds_secret_defaults(my_predbat)
    failed |= test_component_config_marks_registry_secrets_whatever_their_name(my_predbat)
    return failed
