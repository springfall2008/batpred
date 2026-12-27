# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for adding and deleting apps.yaml list items and settings from the structured /apps
editor (issue #4714 - compare profiles could only be edited, never added or removed).
Follows the FakeRequest pattern of test_web_debug_history_routes.py.
"""

import asyncio
import copy
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import yaml as pyyaml
from ruamel.yaml import YAML

from web import WebInterface
from utils import compile_log_secret_pattern, mask_secret_args, SECRET_MASK
from web_helper import get_apps_js

APPS_YAML_FIXTURE = """pred_bat:
  # Tariffs to compare against the current one
  compare_list:
    - name: Tariff One
      id: one
    - name: Tariff Two
      id: two
    - name: Tariff Three
      id: three
  battery_charge_low:
    normal: 10
  nested_matrix:
    - - 1
      - 2
    - - 3
      - 4
  # A credential nested under a top-level key that matches no secret substring - the shape the
  # /apps page used to serve in the clear (#5053 review)
  chat:
    providers:
      openrouter:
        api_key: sk-live-nested-credential-1234
  forecast_solar:
    - api_key: fs-live-credential-5678
      declination: 30
"""


class FakeRequest:
    """A minimal aiohttp-request stand-in exposing only the POST data the handler reads."""

    def __init__(self, postdata):
        """Store the POST data this request will hand back."""
        self.postdata = postdata

    async def post(self):
        """Return the stored POST data, as aiohttp does."""
        return self.postdata


class FakeGetRequest:
    """A minimal aiohttp-request stand-in exposing only the query string the handler reads."""

    def __init__(self, query):
        """Store the query parameters this request will hand back."""
        self.query = query


def _load_yaml(path="apps.yaml"):
    """Load a YAML file from the temporary working directory."""
    yaml = YAML()
    yaml.preserve_quotes = True
    with open(path, "r") as handle:
        return yaml.load(handle)


def _reset_fixture(my_predbat):
    """Write a fresh apps.yaml fixture and return a WebInterface bound to a matching args copy."""
    with open("apps.yaml", "w") as handle:
        handle.write(APPS_YAML_FIXTURE)

    web_interface = WebInterface.__new__(WebInterface)

    web_interface.registered_pages = {}  # normally set by initialize(); get_header() lists plugin pages from it
    web_interface.base = my_predbat
    web_interface.log = my_predbat.log
    web_interface.prefix = my_predbat.prefix
    # The live args are a separate copy of the same structure, as they are in Predbat itself
    web_interface.args = _load_yaml()["pred_bat"]
    return web_interface


def _post_changes(web_interface, changes):
    """Post a set of changes to html_apps_post and return the decoded JSON response."""
    request = FakeRequest({"changes": json.dumps(changes)})
    response = asyncio.run(web_interface.html_apps_post(request))
    return json.loads(response.text)


def _delete(path):
    """Build the change entry the browser sends when a row is marked for deletion."""
    return {"rowId": 1001, "originalValue": "", "newValue": "", "type": "delete", "isNested": True, "path": path}


def _add(path, value):
    """Build the change entry the browser sends when a new entry or setting is added."""
    return {"rowId": None, "originalValue": "", "newValue": value, "type": "add", "isNested": True, "path": path}


def _names(compare_list):
    """Return the name of every entry in a compare_list."""
    return [entry.get("name", "") for entry in compare_list]


def _check_apps_display(my_predbat):
    """Check /apps_display draws an edited value exactly as the page draws a saved one (#4008), returning the failure count."""
    failed = 0
    print("Test: /apps_display draws an edited value with the page's own renderer")
    web_interface = _reset_fixture(my_predbat)
    states = {"input_number.charge_rate": "16500.0", "sensor.battery": "55"}

    def get_state(entity_id=None, attribute=None, default=None, **kwargs):
        """Answer state lookups for the entities above, with a unit and one other attribute."""
        if entity_id not in states:
            return default
        return {None: states[entity_id], "unit_of_measurement": "W", "power": "1200"}.get(attribute, default)

    web_interface.get_state_wrapper = get_state
    link = '<a href="./entity?entity_id={}">{}</a> = {}'
    for path, value, expected in (
        ("charge_rate", "input_number.charge_rate", link.format("input_number.charge_rate", "input_number.charge_rate", "16500.0W")),
        ("charge_rate[1]", "sensor.battery$power", link.format("sensor.battery", "sensor.battery$power", "1200")),
        ("charge_rate", "sensor.missing", '<span style="background-color:#FFAAAA"> sensor.missing = ? </span>'),
        ("chat.service", "sensor.battery", "sensor.battery"),
        ("gateway_mqtt_host", "mqtt.example.com", "mqtt.example.com"),
        ("charge_rate", "<b>&", "&lt;b&gt;&amp;"),
        # Text render_type() cannot resolve is marked as not found, as on a fresh page load, rather than an error
        ("charge_rate", "{0}<b>", '<span style="background-color:#FFAAAA"> {0}&lt;b&gt; </span>'),
        ("charge_rate", "sensor.battery$a$b", '<span style="background-color:#FFAAAA"> sensor.battery$a$b = ? </span>'),
    ):
        response = asyncio.run(web_interface.html_apps_display(FakeRequest({"path": path, "value": value})))
        result = json.loads(response.text)
        if not result.get("success") or result.get("html") != expected:
            print("  ERROR: expected /apps_display of {} = {} to be {!r}, got: {}".format(path, value, expected, result))
            failed += 1

    if json.loads(asyncio.run(web_interface.html_apps_display(FakeRequest({"value": "sensor.battery"}))).text).get("success"):
        print("  ERROR: expected /apps_display to refuse a request with no path")
        failed += 1
    return failed


def _check_template_secrets(my_predbat):
    """Check no Apps page shows a credential that another setting's {template} names (#6999), returning the failure count."""
    failed = 0
    print("Test: a credential named by another setting's template stays hidden on both Apps pages")
    secret = "sk-made-up-template-key"
    web_interface = _reset_fixture(my_predbat)
    web_interface.args.update({"octopus_api_key": secret, "device": "abc1", "note": "uses {octopus_api_key}", "nested": {"notes": ["{octopus_api_key}"]}, "plain": "id {device}", "brace": "{0} text"})
    originals = {name: getattr(my_predbat, name, None) for name in ("args", "unmatched_args", "arg_errors", "arg_warnings")}
    my_predbat.args = web_interface.args
    my_predbat.unmatched_args = {"other": "re:{octopus_api_key}", "spare_api_key": secret}
    my_predbat.arg_errors = {}
    my_predbat.arg_warnings = {}
    try:
        served = {
            "/api/apps": asyncio.run(web_interface.html_api_apps(FakeRequest({}))).text,
            "/apps": asyncio.run(web_interface.html_apps(FakeRequest({}))).text,
            "/apps_display": asyncio.run(web_interface.html_apps_display(FakeRequest({"path": "note", "value": "now {octopus_api_key}"}))).text,
        }
        for page, text in served.items():
            if secret in text:
                print("  ERROR: {} shows the credential".format(page))
                failed += 1
        if "now {}".format(SECRET_MASK) not in served["/apps_display"]:
            print("  ERROR: expected /apps_display to mask the credential, got: {}".format(served["/apps_display"]))
            failed += 1

        settings = {node["key"]: node for node in json.loads(served["/api/apps"])["settings"]}
        for name, expected in (("note", {"value": "uses {octopus_api_key}", "resolved": "uses " + SECRET_MASK}), ("plain", {"value": "id {device}", "resolved": "id abc1"}), ("brace", {"value": "{0} text", "missing": True})):
            shown = {key: value for key, value in settings[name].items() if key not in ("key", "path", "type")}
            if shown != expected:
                print("  ERROR: expected /api/apps to describe {} as {}, got {}".format(name, expected, shown))
                failed += 1

        # The classic editor starts from this attribute: were it the masked text, saving an edit would write the mask to apps.yaml
        for name, expected in (("note", "uses {octopus_api_key}"), ("plain", "id abc1"), ("brace", "{0} text")):
            if 'data-arg-name="{}" data-original-value="{}"'.format(name, expected) not in served["/apps"]:
                print("  ERROR: expected the classic editor to start {} from {!r}".format(name, expected))
                failed += 1
    finally:
        for name, value in originals.items():
            setattr(my_predbat, name, value)
    return failed


# A stand-in for the few browser features the /apps editor uses, then the editor driven through it
EDITED_CELL_HARNESS = r"""
const assert = require('node:assert');
const LINK = '<a href="./entity?entity_id=input_number.rate">input_number.rate</a> = 5W';
const tick = () => new Promise((resolve) => setImmediate(resolve));
let answers = [];
let posted = [];
global.confirm = () => true;
global.fetch = (url, options) => {
    posted.push([url, options.body.get('path'), options.body.get('value')]);
    return new Promise((resolve) => answers.push((html) => resolve({json: async () => ({success: true, html: html})})));
};

function leaving() {
    // Whether the page would ask before being left
    let asked = false;
    listeners.beforeunload({preventDefault: () => { asked = true; }});
    return asked;
}

async function checkRow(prefix, dataset, path, edit, cancel, save, search, cellId, rowId) {
    const row = document.getElementById(rowId);
    const cell = document.getElementById(cellId);
    Object.assign(row.dataset, dataset);
    cell.innerHTML = LINK;

    // An input_number opens the entity picker, and Cancel puts the link back without asking the server
    await edit(7);
    assert.ok(cell.innerHTML.includes('entity-dropdown-container'), prefix + ' picker should open');
    cancel(7);
    assert.strictEqual(cell.innerHTML, LINK, prefix + ' cancel should keep the link');
    assert.strictEqual(posted.length, 0);
    assert.ok(!leaving(), prefix + ' nothing to lose yet');

    // Applying the value unchanged keeps the link too
    await edit(7);
    document.getElementById(search).value = 'input_number.rate';
    save(7);
    assert.strictEqual(cell.innerHTML, LINK, prefix + ' unchanged apply should keep the link');

    // A new entity shows as text until the server has drawn it, and leaving now asks first
    await edit(7);
    document.getElementById(search).value = 'sensor.new';
    save(7);
    assert.strictEqual(cell.innerHTML, 'sensor.new');
    assert.deepStrictEqual(posted.pop(), ['./apps_display', path, 'sensor.new']);
    answers.pop()('<a>sensor.new</a> = 1');
    await tick();
    assert.strictEqual(cell.innerHTML, '<a>sensor.new</a> = 1', prefix + ' apply should link the new entity');
    assert.ok(leaving(), prefix + ' pending change should be guarded');

    // Cancelling a second edit goes back to the pending value, and a late answer leaves an open editor alone
    await edit(7);
    cancel(7);
    assert.strictEqual(cell.innerHTML, 'sensor.new');
    await edit(7);
    answers.pop()('<a>sensor.new</a> = 1');
    await tick();
    assert.ok(cell.innerHTML.includes('entity-dropdown-container'), prefix + ' late answer closed the editor');

    discardAllChanges();
    assert.strictEqual(cell.innerHTML, LINK, prefix + ' discard should bring back the link');
    assert.ok(!leaving());
    posted = [];
}

async function main() {
    await checkRow('top-level', {argName: 'charge_rate', originalValue: 'input_number.rate'}, 'charge_rate', editValue, cancelEdit, saveEntityValue, 'entity_search_7', 'value_7', 'row_7');
    await checkRow('nested', {nestedPath: 'list[0]', nestedOriginal: 'input_number.rate'}, 'list[0]', editNestedValue, cancelNestedEdit, saveNestedEntityValue, 'nested_entity_search_7', 'nested_value_7', 'nested_row_7');

    // A credential is never sent off to be drawn, and shows as escaped text
    Object.assign(document.getElementById('row_8').dataset, {argName: 'api_key', originalValue: 'real.key', revealed: '1'});
    const cell = document.getElementById('value_8');
    cell.innerHTML = 'xxx';
    await editValue(8);
    document.getElementById('input_8').value = 'new.<key>';
    saveValue(8);
    assert.strictEqual(cell.innerHTML, 'new.&lt;key&gt;');
    assert.strictEqual(posted.length, 0);
    discardAllChanges();
    assert.strictEqual(cell.innerHTML, 'xxx', 'discard should mask the credential again');
}
main().then(() => process.exit(0), (error) => { console.error(error); process.exit(1); });
"""

EDITED_CELL_DOM = r"""
class FakeElement {
    constructor() { this.dataset = {}; this.style = {}; this.value = ''; this.html = ''; this.classList = {add() {}, remove() {}}; }
    set innerHTML(html) { this.html = html; }
    get innerHTML() { return this.html; }
    set textContent(text) { this.html = String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
    get textContent() { return this.html.replace(/<[^>]*>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&'); }
    get childNodes() { return [this.html]; }
    replaceChildren(...nodes) { this.html = nodes.join(''); }
    addEventListener() {}
    appendChild() {}
    querySelectorAll() { return []; }
    focus() {}
    select() {}
}
const elements = {};
const listeners = {};
global.document = {createElement: () => new FakeElement(), getElementById: (id) => elements[id] || (elements[id] = new FakeElement())};
global.window = {addEventListener: (name, handler) => { listeners[name] = handler; }};
"""


def _check_edited_cell_js():
    """Drive the /apps editor's JavaScript in Node to check an edited entity keeps its link (#4008), returning the failure count."""
    print("Test: editing an entity on the apps page keeps its link")
    node = shutil.which("node")
    if not node:
        print("Skipping the edited cell check: node is not installed")
        return 0
    apps_js = get_apps_js(json.dumps({"input_number.rate": {"state": "5", "unit_of_measurement": "W"}, "sensor.new": {"state": "1", "unit_of_measurement": ""}}))
    apps_js = apps_js.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    with open("apps_editor_test.js", "w") as handle:
        handle.write(EDITED_CELL_DOM + apps_js + EDITED_CELL_HARNESS)
    result = subprocess.run([node, "apps_editor_test.js"], capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        print("  ERROR: the edited cell check failed: {}".format(result.stderr.strip()))
        return 1
    return 0


def run_web_apps_edit_tests(my_predbat):
    """Unit tests for the delete and add change types of the structured apps.yaml editor."""
    failed = 0
    print("**** Running apps.yaml editor add/delete tests ****")

    original_dir = os.getcwd()
    temp_dir = tempfile.mkdtemp(prefix="predbat_test_apps_edit_")
    try:
        os.chdir(temp_dir)

        # ---------------------------------------------------------------------
        print("Test: deleting one compare profile removes just that profile")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[1]": _delete("compare_list[1]")})
        if not result.get("success"):
            print("  ERROR: expected the delete to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff One", "Tariff Three"]:
            print("  ERROR: expected One and Three left in apps.yaml, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1
        if _names(web_interface.args["compare_list"]) != ["Tariff One", "Tariff Three"]:
            print("  ERROR: expected the live args to match the file, got: {}".format(_names(web_interface.args["compare_list"])))
            failed += 1
        with open("apps.yaml", "r") as handle:
            raw = handle.read()
        if "# Tariffs to compare against the current one" not in raw:
            print("  ERROR: expected the apps.yaml comment to survive the round trip, got:\n{}".format(raw))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a save that fails part-way leaves apps.yaml and the live args alone, and a good one is backed up")
        web_interface = _reset_fixture(my_predbat)
        with open("apps.yaml", "r") as handle:
            before = handle.read()
        with patch("utils.os.fsync", side_effect=OSError(28, "No space left on device")):
            result = _post_changes(web_interface, {"compare_list[1]": _delete("compare_list[1]")})
        with open("apps.yaml", "r") as handle:
            after = handle.read()
        if result.get("success") or after != before or len(web_interface.args["compare_list"]) != 3:
            print("  ERROR: expected a failed save to change nothing, got: {}".format(result))
            failed += 1
        _post_changes(web_interface, {"compare_list[1]": _delete("compare_list[1]")})
        with open("apps.yaml.backup", "r") as handle:
            if handle.read() != before:
                print("  ERROR: expected the previous apps.yaml in apps.yaml.backup")
                failed += 1

        # ---------------------------------------------------------------------
        print("Test: a successful batch apply invalidates the log redaction pattern cache (GH#5053)")
        web_interface = _reset_fixture(my_predbat)
        # A stale value built the real way (compile_log_secret_pattern()), not an arbitrary
        # sentinel: html_apps_post's own log() call in the success path runs it through
        # redact_log_line(), which expects a genuine (compiled pattern, labels) pair or None.
        stale_cache_marker = compile_log_secret_pattern({"stale-pattern-marker-5053xx": "marker"})
        my_predbat._log_secret_pattern_cache = stale_cache_marker
        result = _post_changes(web_interface, {"compare_list[1]": _delete("compare_list[1]")})
        if not result.get("success"):
            print("  ERROR: expected the delete to succeed, got: {}".format(result))
            failed += 1
        # html_apps_post's self.args here is web_interface's own copy (this fixture does not alias
        # it to my_predbat.args the way ComponentBase normally does) - the invalidation under test
        # writes to self.base._log_secret_pattern_cache regardless, so it must still have changed.
        if my_predbat._log_secret_pattern_cache is stale_cache_marker:
            print("  ERROR: a successful batch apply left the cached log redaction pattern stale - a credential added/changed through the apps.yaml editor would keep leaking under the old pattern until restart")
            failed += 1
        my_predbat._log_secret_pattern_cache = my_predbat._LOG_SECRET_PATTERN_UNSET

        # ---------------------------------------------------------------------
        print("Test: deleting two profiles at once is not confused by the shifting indices")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[0]": _delete("compare_list[0]"), "compare_list[2]": _delete("compare_list[2]")})
        if not result.get("success"):
            print("  ERROR: expected the two deletes to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff Two"]:
            print("  ERROR: expected only Tariff Two left, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: delete paths sort deepest and highest index first")
        ordered = sorted(["compare_list[2]", "compare_list[10]", "compare_list[2].name"], key=web_interface._yaml_path_sort_key, reverse=True)
        if ordered != ["compare_list[10]", "compare_list[2].name", "compare_list[2]"]:
            print("  ERROR: unexpected delete ordering: {}".format(ordered))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a directly nested list tokenizes every bracket pair in a path component")
        if web_interface._split_yaml_path("foo[0][1]") != ["foo", "[0]", "[1]"]:
            print("  ERROR: expected foo[0][1] to split into foo, [0], [1], got: {}".format(web_interface._split_yaml_path("foo[0][1]")))
            failed += 1
        if web_interface._split_yaml_path("foo[0][]") != ["foo", "[0]", "[]"]:
            print("  ERROR: expected foo[0][] to split into foo, [0], [], got: {}".format(web_interface._split_yaml_path("foo[0][]")))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a directly nested list item can be deleted")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"nested_matrix[0][1]": _delete("nested_matrix[0][1]")})
        if not result.get("success"):
            print("  ERROR: expected the nested-list delete to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if list(saved["pred_bat"]["nested_matrix"][0]) != [1]:
            print("  ERROR: expected nested_matrix[0] to be [1], got: {}".format(list(saved["pred_bat"]["nested_matrix"][0])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a directly nested list can have an item appended")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"nested_matrix[1][]#1": _add("nested_matrix[1][]", "5")})
        if not result.get("success"):
            print("  ERROR: expected the nested-list add to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if list(saved["pred_bat"]["nested_matrix"][1]) != [3, 4, 5]:
            print("  ERROR: expected nested_matrix[1] to be [3, 4, 5], got: {}".format(list(saved["pred_bat"]["nested_matrix"][1])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: two new compare profiles can be added in one save")
        web_interface = _reset_fixture(my_predbat)
        changes = {
            "compare_list[]#1": _add("compare_list[]", "name: Tariff Four\nid: four\nrates_import_octopus_url: https://example.com/four\n"),
            "compare_list[]#2": _add("compare_list[]", "name: Tariff Five\nid: five\n"),
        }
        result = _post_changes(web_interface, changes)
        if not result.get("success"):
            print("  ERROR: expected the adds to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three", "Tariff Four", "Tariff Five"]:
            print("  ERROR: unexpected profiles after adding, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1
        added = saved["pred_bat"]["compare_list"][3]
        if added.get("id") != "four" or added.get("rates_import_octopus_url") != "https://example.com/four":
            print("  ERROR: the added profile did not keep its settings, got: {}".format(dict(added)))
            failed += 1
        if _names(web_interface.args["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three", "Tariff Four", "Tariff Five"]:
            print("  ERROR: expected the live args to match the file, got: {}".format(_names(web_interface.args["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a new setting can be added to an existing profile, keeping its type")
        web_interface = _reset_fixture(my_predbat)
        changes = {
            "compare_list[0].rates_import_octopus_url#1": _add("compare_list[0].rates_import_octopus_url", "https://example.com/one"),
            "battery_charge_low.low#2": _add("battery_charge_low.low", "5"),
        }
        result = _post_changes(web_interface, changes)
        if not result.get("success"):
            print("  ERROR: expected the new settings to be added, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if saved["pred_bat"]["compare_list"][0].get("rates_import_octopus_url") != "https://example.com/one":
            print("  ERROR: the new profile setting was not saved, got: {}".format(dict(saved["pred_bat"]["compare_list"][0])))
            failed += 1
        if saved["pred_bat"]["battery_charge_low"].get("low") != 5:
            print("  ERROR: expected a numeric 5, got: {!r}".format(saved["pred_bat"]["battery_charge_low"].get("low")))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: an edit and a delete in the same save both land on the right entries")
        web_interface = _reset_fixture(my_predbat)
        changes = {
            "compare_list[2].name": {"rowId": 1002, "originalValue": "Tariff Three", "newValue": "Renamed", "type": "string", "isNested": True, "path": "compare_list[2].name"},
            "compare_list[0]": _delete("compare_list[0]"),
        }
        result = _post_changes(web_interface, changes)
        if not result.get("success"):
            print("  ERROR: expected the edit and delete to succeed, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff Two", "Renamed"]:
            print("  ERROR: expected Tariff Two and Renamed, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: editing a profile and deleting it in the same save is not an error")
        web_interface = _reset_fixture(my_predbat)
        changes = {
            "compare_list[0].name": {"rowId": 1002, "originalValue": "Tariff One", "newValue": "Renamed", "type": "string", "isNested": True, "path": "compare_list[0].name"},
            "compare_list[0]#delete": _delete("compare_list[0]"),
        }
        result = _post_changes(web_interface, changes)
        if not result.get("success"):
            print("  ERROR: expected an edit of a deleted profile to be harmless, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff Two", "Tariff Three"]:
            print("  ERROR: expected Tariff One to be gone, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: adding a setting that already exists is refused and apps.yaml is left alone")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[0].name#1": _add("compare_list[0].name", "Clash")})
        if result.get("success"):
            print("  ERROR: expected the duplicate setting to be refused, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three"]:
            print("  ERROR: expected apps.yaml to be unchanged, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: deleting an entry that is not there is refused")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[9]": _delete("compare_list[9]")})
        if result.get("success"):
            print("  ERROR: expected the out of range delete to be refused, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: appending to something that is not a list is refused")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"battery_charge_low[]#1": _add("battery_charge_low[]", "10")})
        if result.get("success"):
            print("  ERROR: expected appending to a dictionary to be refused, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a top-level argument cannot be added or deleted")
        web_interface = _reset_fixture(my_predbat)
        top_level_delete = {"rowId": 1, "originalValue": "", "newValue": "", "type": "delete", "isNested": False}
        result = _post_changes(web_interface, {"compare_list": top_level_delete})
        if result.get("success"):
            print("  ERROR: expected a top-level delete to be refused, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if "compare_list" not in saved["pred_bat"]:
            print("  ERROR: the top-level compare_list was removed from apps.yaml")
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: isNested cannot be spoofed true to delete a top-level argument")
        web_interface = _reset_fixture(my_predbat)
        spoofed_delete = {"rowId": 1, "originalValue": "", "newValue": "", "type": "delete", "isNested": True, "path": "compare_list"}
        result = _post_changes(web_interface, {"compare_list": spoofed_delete})
        if result.get("success"):
            print("  ERROR: expected the spoofed top-level delete to be refused, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if "compare_list" not in saved["pred_bat"]:
            print("  ERROR: the top-level compare_list was removed from apps.yaml by a spoofed isNested flag")
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: an empty value is refused rather than written as null")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[]#1": _add("compare_list[]", "   ")})
        if result.get("success"):
            print("  ERROR: expected an empty added value to be refused, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: adding a compare profile without an id is refused")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[]#1": _add("compare_list[]", "name: No Id\n")})
        if result.get("success"):
            print("  ERROR: expected the id-less profile to be refused, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three"]:
            print("  ERROR: expected apps.yaml to be unchanged, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1
        if _names(web_interface.args["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three"]:
            print("  ERROR: expected the live args to be unchanged too, got: {}".format(_names(web_interface.args["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: adding a compare profile with a duplicate id is refused")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[]#1": _add("compare_list[]", "name: Clash\nid: one\n")})
        if result.get("success"):
            print("  ERROR: expected the duplicate id to be refused, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a compare profile with a blank id is refused (#5472)")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[]#1": _add("compare_list[]", 'name: Blank\nid: "  "\n'), "compare_list[]#2": _add("compare_list[]", "name: Clash\nid: one\n")})
        if result.get("success") or "entry 4 requires a non-empty 'id'" not in result.get("message", "") or "entry 5 has a duplicate id 'one'" not in result.get("message", ""):
            print("  ERROR: expected the blank id and the duplicate to be refused, naming both at once, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a numeric compare profile id clashing with the same id quoted is refused, since both publish one sensor (#5472)")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[]#1": _add("compare_list[]", "name: Numeric\nid: 7\n"), "compare_list[]#2": _add("compare_list[]", 'name: Quoted\nid: "7"\n')})
        if result.get("success") or "duplicate id '7'" not in result.get("message", ""):
            print("  ERROR: expected the numeric/quoted id clash to be refused as a duplicate, got: {}".format(result))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: deleting a compare profile's id is refused, since results are indexed by it")
        web_interface = _reset_fixture(my_predbat)
        result = _post_changes(web_interface, {"compare_list[0].id": _delete("compare_list[0].id")})
        if result.get("success"):
            print("  ERROR: expected removing a profile's id to be refused, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if "id" not in saved["pred_bat"]["compare_list"][0]:
            print("  ERROR: apps.yaml was written with an id-less compare profile")
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: a batch that fails partway leaves apps.yaml and the live args untouched")
        web_interface = _reset_fixture(my_predbat)
        changes = {
            "compare_list[]#1": _add("compare_list[]", "name: Should Not Land\nid: unsaved\n"),
            "compare_list[9]": _delete("compare_list[9]"),
        }
        result = _post_changes(web_interface, changes)
        if result.get("success"):
            print("  ERROR: expected the batch to fail because of the out-of-range delete, got: {}".format(result))
            failed += 1
        saved = _load_yaml()
        if _names(saved["pred_bat"]["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three"]:
            print("  ERROR: expected apps.yaml to be unaffected by the failed batch, got: {}".format(_names(saved["pred_bat"]["compare_list"])))
            failed += 1
        if _names(web_interface.args["compare_list"]) != ["Tariff One", "Tariff Two", "Tariff Three"]:
            print("  ERROR: expected the live args to be unaffected by the failed batch too, got: {}".format(_names(web_interface.args["compare_list"])))
            failed += 1

        # ---------------------------------------------------------------------
        print("Test: the rendered compare_list offers delete and add buttons")
        web_interface = _reset_fixture(my_predbat)
        html = web_interface.render_type("compare_list", web_interface.args["compare_list"], "", [1000])
        for expected in ["data-nested-path='compare_list[0]'", "deleteNestedValue(1001)", "addListItem('compare_list', 'compare_list'", "addDictKey('compare_list[0]'"]:
            if expected not in html:
                print("  ERROR: expected {!r} in the rendered compare_list, got:\n{}".format(expected, html))
                failed += 1

        # ---------------------------------------------------------------------
        # There is no JS engine in this test suite, so the client half is checked structurally,
        # as test_debug_history_client_js.py does
        print("Test: the page JS defines the delete and add handlers the buttons call")
        apps_js = get_apps_js("{}")
        print("Test: entity JSON stays inside the script and preserves markup as data")
        states = {
            "sensor.<b>sample</b>": {
                "state": '</ScRiPt><b>sample</b><!--<script> & "quoted"',
                "unit_of_measurement": "<em>kWh</em>",
            }
        }
        states_js = get_apps_js(json.dumps(states))
        embedded_json = states_js.split("const allStates = ", 1)[1].split(";\nfunction showMessage", 1)[0]
        if "<" in embedded_json or json.loads(embedded_json) != states:
            print("  ERROR: entity JSON must escape HTML script delimiters without changing data")
            failed += 1
        if states_js.lower().count("</script>") != 1:
            print("  ERROR: entity data introduced an extra closing script tag")
            failed += 1

        print("Test: both entity dropdowns escape names, states and units before inserting markup")
        for function in ("populateEntityDropdown", "populateNestedEntityDropdown"):
            dropdown_src = apps_js[apps_js.index("function {}(".format(function)) :]
            dropdown_src = dropdown_src[: dropdown_src.index("\n}\n")]
            for value in ("entityId", "entityValue", "unit_of_measurement"):
                if "${escapeHtml(" + value + ")}" not in dropdown_src or "${" + value + "}" in dropdown_src:
                    print("  ERROR: {} must escape {} in dropdown markup".format(function, value))
                    failed += 1

        for expected in ["function deleteNestedValue(", "function undoDeleteNestedValue(", "function addListItem(", "function addDictKey(", "function registerPendingAdd(", "function cancelPendingAdd("]:
            if expected not in apps_js:
                print("  ERROR: expected {!r} in the apps page JS".format(expected))
                failed += 1

        print("Test: a delete is queued rather than applied, and the button is found by id not by class")
        delete_src = apps_js[apps_js.index("function deleteNestedValue(") : apps_js.index("function undoDeleteNestedValue(")]
        if "type: 'delete'" not in delete_src or "path: nestedPath" not in delete_src:
            print("  ERROR: expected deleteNestedValue to queue a nested delete change, got:\n{}".format(delete_src))
            failed += 1
        # Keyed apart from an edit of the same value, so undoing the delete keeps the edit
        if "pendingChanges[nestedPath + '#delete']" not in delete_src:
            print("  ERROR: expected the deletion to be keyed separately from an edit of the same value, got:\n{}".format(delete_src))
            failed += 1
        # A row containing a nested table also contains its children's delete buttons, so a
        # querySelector('.delete-button') would relabel the wrong one
        if "querySelector('.delete-button')" in apps_js:
            print("  ERROR: the delete button must be looked up by id, as a row can contain its children's buttons")
            failed += 1
        if "getElementById('delete_button_' + rowId)" not in apps_js:
            print("  ERROR: expected the delete button to be looked up by its own id")
            failed += 1

        print("Test: each addition gets a unique change key so several can target one list")
        add_src = apps_js[apps_js.index("function registerPendingAdd(") : apps_js.index("function cancelPendingAdd(")]
        if "addCounter += 1" not in add_src or "path + '#' + addCounter" not in add_src:
            print("  ERROR: expected registerPendingAdd to key each addition uniquely, got:\n{}".format(add_src))
            failed += 1
        if "type: 'add'" not in add_src:
            print("  ERROR: expected registerPendingAdd to queue an add change, got:\n{}".format(add_src))
            failed += 1

        print("Test: discarding changes undoes queued deletions and additions too")
        discard_src = apps_js[apps_js.index("function discardAllChanges(") :]
        if "change.type === 'delete'" not in discard_src or "change.type === 'add'" not in discard_src:
            print("  ERROR: expected discardAllChanges to restore deleted rows and drop added ones, got:\n{}".format(discard_src))
            failed += 1

        # ---------------------------------------------------------------------
        # #5053 review: the /apps page masks credentials through mask_secret_args(), so what the
        # browser holds for a secret row is the placeholder, not the credential. Saving such a row
        # back must be refused, or the round trip destroys the key it was careful not to show.
        print("Test: a nested credential is masked out of what the page serves")
        web_interface = _reset_fixture(my_predbat)
        served = mask_secret_args(web_interface.args)
        if served["chat"]["providers"]["openrouter"]["api_key"] != SECRET_MASK:
            print("  ERROR: a nested api_key should be masked, got {}".format(served["chat"]["providers"]["openrouter"]["api_key"]))
            failed += 1
        if served["forecast_solar"][0]["api_key"] != SECRET_MASK:
            print("  ERROR: an api_key nested in a list should be masked, got {}".format(served["forecast_solar"][0]["api_key"]))
            failed += 1
        if served["forecast_solar"][0]["declination"] != 30:
            print("  ERROR: masking must not disturb non-credential siblings, got {}".format(served["forecast_solar"][0]["declination"]))
            failed += 1
        if web_interface.args["chat"]["providers"]["openrouter"]["api_key"] != "sk-live-nested-credential-1234":
            print("  ERROR: masking must deep-copy - the live args were mutated")
            failed += 1

        print("Test: saving a masked credential row back is refused, not written")
        for path in ("chat.providers.openrouter.api_key", "forecast_solar[0].api_key"):
            web_interface = _reset_fixture(my_predbat)
            result = _post_changes(web_interface, {path: {"rowId": 1001, "originalValue": SECRET_MASK, "newValue": SECRET_MASK, "type": "string", "isNested": True, "path": path}})
            if result.get("success"):
                print("  ERROR: expected {} to be refused, got: {}".format(path, result))
                failed += 1
            elif SECRET_MASK not in result.get("message", ""):
                print("  ERROR: the refusal for {} should name the placeholder, got: {}".format(path, result))
                failed += 1
            saved = _load_yaml()["pred_bat"]
            still_set = saved["chat"]["providers"]["openrouter"]["api_key"] if path.startswith("chat") else saved["forecast_solar"][0]["api_key"]
            if still_set == SECRET_MASK:
                print("  ERROR: {} was overwritten with the placeholder on disk".format(path))
                failed += 1

        print("Test: a genuine new value for a credential is still accepted")
        web_interface = _reset_fixture(my_predbat)
        path = "chat.providers.openrouter.api_key"
        result = _post_changes(web_interface, {path: {"rowId": 1001, "originalValue": SECRET_MASK, "newValue": "sk-live-rotated-key-9999", "type": "string", "isNested": True, "path": path}})
        if not result.get("success"):
            print("  ERROR: rotating a credential to a real new value should succeed, got: {}".format(result))
            failed += 1
        elif _load_yaml()["pred_bat"]["chat"]["providers"]["openrouter"]["api_key"] != "sk-live-rotated-key-9999":
            print("  ERROR: the rotated credential was not written")
            failed += 1

        # ---------------------------------------------------------------------
        # The page serving the mask meant clicking Edit on a credential filled the input with
        # "xxx": the real key could not be seen or amended, only retyped from scratch. The page
        # stays masked; Edit fetches the one real value through /apps_value instead.
        print("Test: credential rows are flagged for reveal-on-edit and still served masked")
        text = _render_apps_page(my_predbat, {"octopus_api_key": "sk-top-level-credential-0000", "chat": {"providers": {"openrouter": {"api_key": "sk-live-nested-credential-1234", "model": "some-model"}}}})
        if "sk-top-level-credential-0000" in text or "sk-live-nested-credential-1234" in text:
            print("  ERROR: a credential reached the rendered page in the clear")
            failed += 1
        if not re.search(r'<tr id="row_\d+" data-arg-name="octopus_api_key" data-original-value="xxx" data-secret="1">', text):
            print("  ERROR: the top-level credential row should be masked and flagged data-secret")
            failed += 1
        if not re.search(r"data-nested-path='chat\.providers\.openrouter\.api_key' data-nested-original='xxx' data-secret='1'", text):
            print("  ERROR: the nested credential row should be masked and flagged data-secret")
            failed += 1
        if re.search(r"data-nested-path='chat\.providers\.openrouter\.model'[^>]*data-secret", text):
            print("  ERROR: a non-credential sibling must not be flagged data-secret")
            failed += 1

        print("Test: /apps_value hands back the real value of the credential being edited")
        web_interface = _reset_fixture(my_predbat)
        for path, expected in (("chat.providers.openrouter.api_key", "sk-live-nested-credential-1234"), ("forecast_solar[0].api_key", "fs-live-credential-5678"), ("forecast_solar[0].declination", "30")):
            result = json.loads(asyncio.run(web_interface.html_apps_value(FakeGetRequest({"path": path}))).text)
            if not result.get("success") or result.get("value") != expected:
                print("  ERROR: expected /apps_value for {} to return {}, got: {}".format(path, expected, result))
                failed += 1

        print("Test: /apps_value refuses a missing path or a whole structure")
        for query in ({}, {"path": "chat.providers.nope"}, {"path": "chat.providers"}):
            result = json.loads(asyncio.run(web_interface.html_apps_value(FakeGetRequest(query))).text)
            if result.get("success") or "value" in result:
                print("  ERROR: expected /apps_value to refuse {}, got: {}".format(query, result))
                failed += 1

        print("Test: Edit reveals a flagged credential before opening the input")
        for function, attribute in (("editValue", "originalValue"), ("editNestedValue", "nestedOriginal")):
            edit_src = apps_js[apps_js.index("function {}(".format(function)) :]
            edit_src = edit_src[: edit_src.index("\n}\n")]
            if "row.dataset.secret === '1'" not in edit_src or "revealSecretValue(row, '{}'".format(attribute) not in edit_src:
                print("  ERROR: expected {} to fetch the real value of a data-secret row, got:\n{}".format(function, edit_src))
                failed += 1
        reveal_src = apps_js[apps_js.index("async function revealSecretValue(") :]
        reveal_src = reveal_src[: reveal_src.index("\n}\n")]
        if "fetch('./apps_value?path=' + encodeURIComponent(path))" not in reveal_src or "delete row.dataset.secret" not in reveal_src:
            print("  ERROR: expected revealSecretValue to fetch /apps_value and replace the masked original, got:\n{}".format(reveal_src))
            failed += 1

        # A revealed credential is the first value that routinely holds quotes, braces or angle
        # brackets to reach the editor - the mask "xxx" never did (#5243 review)
        print("Test: a credential holding quote, brace and angle-bracket characters round-trips through reveal and save")
        awkward = 'pa"ss{word<x>&{0}'
        web_interface = _reset_fixture(my_predbat)
        web_interface.args["chat"]["providers"]["openrouter"]["api_key"] = awkward
        path = "chat.providers.openrouter.api_key"
        result = json.loads(asyncio.run(web_interface.html_apps_value(FakeGetRequest({"path": path}))).text)
        if not result.get("success") or result.get("value") != awkward:
            print("  ERROR: expected /apps_value to return the brace-bearing credential verbatim, got: {}".format(result))
            failed += 1
        else:
            result = _post_changes(web_interface, {path: {"rowId": 1001, "originalValue": awkward, "newValue": awkward + "2", "type": "string", "isNested": True, "path": path}})
            if not result.get("success") or _load_yaml()["pred_bat"]["chat"]["providers"]["openrouter"]["api_key"] != awkward + "2":
                print("  ERROR: the edited quote-bearing credential was not written intact, got: {}".format(result))
                failed += 1

        print("Test: a corrected value is saved as the kind its setting takes, and read back the same")
        for before, path, new_value, change_type, expected in (
            ({"days_previous": ["7 days", 14]}, "days_previous[0]", "7", "string", [7, 14]),
            ({"days_previous": ["7 days", 14]}, "days_previous[0]", "{my_days}", "string", ["{my_days}", 14]),
            ({"soc_max": ["sensor.gone"]}, "soc_max[0]", "9.5", "entity", [9.5]),
            ({"soc_max": "sensor.gone"}, "soc_max", "9.5", "entity", 9.5),
            ({"solcast_sites": [2211]}, "solcast_sites[0]", "0123", "numerical", ["0123"]),
            ({"web_password": "old"}, "web_password", "1234", "string", "1234"),
            ({"web_password": "old"}, "web_password", "2026-02-30", "string", "2026-02-30"),
            ({"car_charging_planned_response": ["maybe"]}, "car_charging_planned_response[0]", "yes", "string", ["yes"]),
            ({"battery_charge_power_curve": {99: "fast", 98: 0.5}}, "battery_charge_power_curve.99", None, "delete", {98: 0.5}),
            ({"battery_temperature_charge_curve": {-10: "cold", 5: 0.5}}, "battery_temperature_charge_curve.-10", "0.2", "string", {-10: 0.2, 5: 0.5}),
        ):
            web_interface = _reset_fixture(my_predbat)
            name = re.split(r"[.\[]", path)[0]
            web_interface.args = copy.deepcopy(before)
            with open("apps.yaml", "w") as f:
                pyyaml.safe_dump({"pred_bat": before}, f)
            my_predbat.arg_errors = {name: "is wrong", "other": "is wrong too"}
            result = _post_changes(web_interface, {path: {"newValue": new_value, "type": change_type, "isNested": path != name, "path": path}})
            with open("apps.yaml") as f:
                saved = pyyaml.safe_load(f)["pred_bat"][name]
            if not result.get("success") or repr(saved) != repr(expected) or web_interface.args[name] != expected:
                print("  ERROR: {} set to {} should be saved as {!r}, got {!r}: {}".format(path, new_value, expected, saved, result))
                failed += 1
            if my_predbat.arg_errors != {"other": "is wrong too"}:
                print("  ERROR: saving {} should drop its old error only, got {}".format(path, my_predbat.arg_errors))
                failed += 1
            my_predbat.arg_errors = {}

        print("Test: a digit-only credential saved as a revealed row keeps its leading zeros")
        web_interface = _reset_fixture(my_predbat)
        path = "forecast_solar[0].api_key"
        result = _post_changes(web_interface, {path: {"rowId": 1001, "originalValue": "0042", "newValue": "00430", "type": "string", "isNested": True, "path": path}})
        if not result.get("success") or str(_load_yaml()["pred_bat"]["forecast_solar"][0]["api_key"]) != "00430":
            print("  ERROR: expected the credential to be written as the string 00430, got: {} / {}".format(result, _load_yaml()["pred_bat"]["forecast_solar"][0]["api_key"]))
            failed += 1

        print("Test: /apps_value refuses a negative index into an empty list rather than raising")
        web_interface = _reset_fixture(my_predbat)
        web_interface.args["forecast_solar"] = []
        result = json.loads(asyncio.run(web_interface.html_apps_value(FakeGetRequest({"path": "forecast_solar[-1].api_key"}))).text)
        if result.get("success") or "value" in result:
            print("  ERROR: expected a refusal for an index into an empty list, got: {}".format(result))
            failed += 1

        print("Test: the editor sets a revealed value as a property and treats it as plain text")
        for function in ("editValue", "editNestedValue"):
            edit_src = apps_js[apps_js.index("function {}(".format(function)) :]
            edit_src = edit_src[: edit_src.index("\n}\n")]
            if 'value="${currentValue}"' in edit_src or "input.value = currentValue" not in edit_src:
                print("  ERROR: expected {} to assign input.value rather than interpolate the value into markup, got:\n{}".format(function, edit_src))
                failed += 1
            if "row.dataset.revealed !== '1' && currentValue" not in edit_src:
                print("  ERROR: expected {} to skip the entity dropdown for a revealed credential, got:\n{}".format(function, edit_src))
                failed += 1
        for function in ("saveValue", "saveNestedValue"):
            save_src = apps_js[apps_js.index("function {}(".format(function)) :]
            save_src = save_src[: save_src.index("\n}\n")]
            if "row.dataset.revealed === '1' ? 'string'" not in save_src:
                print("  ERROR: expected {} to save a revealed credential as a string, got:\n{}".format(function, save_src))
                failed += 1
        if "row.dataset.revealed = '1'" not in reveal_src:
            print("  ERROR: expected revealSecretValue to mark the row as revealed")
            failed += 1

        failed += _check_edited_cell_js()
        failed += _check_apps_display(my_predbat)
        failed += _check_template_secrets(my_predbat)

    finally:
        os.chdir(original_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

    if failed:
        print("**** ERROR: {} apps.yaml editor add/delete test(s) failed ****".format(failed))
    return failed


def _parent_row_path(path):
    """Return the path of the row a nested path sits under, or '' when it sits at the top level."""
    # A dict key may itself end in ']' (giving "parent.weird]", which has no '[' to split on),
    # so index rather than assume - the helper must report a parent, never raise
    if path.endswith("]"):
        bracket = path.rfind("[")
        if bracket != -1:
            return path[:bracket]
    if "." in path:
        return path.rsplit(".", 1)[0]
    return ""


def _attribute_values(text, pattern):
    """Return the set of values an attribute pattern matches, as the browser would decode them."""
    return set(html.unescape(value) for value in re.findall(pattern, text))


def _render_apps_page(my_predbat, args=None):
    """Render the /apps page against the given args, or the nested fixture's, and return its HTML."""
    # Built the way _reset_fixture() does: the full constructor would alias .args to the live
    # shared args and build AnnualPage/WebChat before the rebinding below, which rendering
    # needs none of - and which would leave this test sensitive to whatever initialize() picks up
    web_interface = WebInterface.__new__(WebInterface)
    web_interface.registered_pages = {}  # normally set by initialize(); get_header() lists plugin pages from it
    web_interface.base = my_predbat
    web_interface.log = my_predbat.log
    web_interface.prefix = my_predbat.prefix
    if args is None:
        yaml = YAML()
        yaml.preserve_quotes = True
        # Render the fixture's nested structures rather than whatever the live test args hold
        args = yaml.load(APPS_YAML_FIXTURE)["pred_bat"]
    web_interface.args = args
    return asyncio.run(web_interface.html_apps(None)).text


def run_web_apps_api_tests(my_predbat):
    """Unit tests for GET /api/apps, which gives the modern Apps page its settings."""
    failed = 0
    print("**** Running modern Apps page API tests ****")

    web_interface = WebInterface.__new__(WebInterface)
    web_interface.base = my_predbat
    web_interface.log = my_predbat.log
    web_interface.prefix = my_predbat.prefix
    web_interface.args = YAML().load(APPS_YAML_FIXTURE)["pred_bat"]
    web_interface.args.update({"soc_kw": ["sensor.api_test_soc"], "charge_rate": "sensor.api_test_gone", "device": "{api_test_missing}", "set_read_only": True})
    my_predbat.set_state_wrapper("sensor.api_test_soc", "4.5", attributes={"unit_of_measurement": "kWh"})
    saved = (my_predbat.unmatched_args, my_predbat.arg_errors, my_predbat.arg_warnings)
    my_predbat.unmatched_args = {"mystery": {"api_key": "sk-unmatched-1234"}}
    my_predbat.arg_errors = {"device": "is wrong"}
    my_predbat.arg_warnings = {"forecast_solar": "is in plain text"}
    try:
        text = asyncio.run(web_interface.html_api_apps(None)).text
    finally:
        my_predbat.unmatched_args, my_predbat.arg_errors, my_predbat.arg_warnings = saved

    for secret in ("sk-live-nested-credential-1234", "fs-live-credential-5678", "sk-unmatched-1234"):
        if secret in text:
            print("  ERROR: {} was sent to the page".format(secret))
            failed += 1

    data = json.loads(text)
    nodes = {}

    def collect(node):
        """Index a node and everything in it by path."""
        nodes[node["path"]] = node
        for child in node.get("children", []):
            collect(child)

    for node in data["settings"] + data["unmatched"]:
        collect(node)

    for path, expected in {
        "compare_list[1].id": {"key": "id", "type": "string", "value": "two"},
        "battery_charge_low.normal": {"key": "normal", "type": "number", "value": 10},
        "nested_matrix[1][0]": {"type": "number", "value": 3},
        "chat.providers.openrouter.api_key": {"secret": True, "value": SECRET_MASK},
        "forecast_solar[0].api_key": {"secret": True, "value": SECRET_MASK},
        "mystery.api_key": {"secret": True, "value": SECRET_MASK},
        "set_read_only": {"type": "boolean", "value": True},
        "soc_kw[0]": {"entity_id": "sensor.api_test_soc", "state": "4.5", "unit": "kWh"},
        "charge_rate": {"entity_id": "sensor.api_test_gone", "missing": True},
        "device": {"missing": True},
    }.items():
        found = {key: nodes.get(path, {}).get(key) for key in expected}
        if found != expected:
            print("  ERROR: expected {} at {}, got {}".format(expected, path, nodes.get(path)))
            failed += 1
    if data["errors"] != {"device": "is wrong"} or data["plain_text_secrets"] != ["forecast_solar"]:
        print("  ERROR: expected the errors and plain text secrets, got {} and {}".format(data["errors"], data["plain_text_secrets"]))
        failed += 1

    # A template that names a credential, at the top level or nested, shows the mask on both pages (#6999)
    secret_args = {
        "octopus_api_key": "sk-template-1234",
        "chat": {"api_key": "sk-template-5678"},
        "plain": "word",
        "my_note": "uses {octopus_api_key}",
        "my_list": ["{chat[api_key]} here"],
        "my_sensor": "sensor.{octopus_api_key}_soc",
        "my_number": "{octopus_api_key:>20}",
        "my_plain": "a {plain}",
        "my_key_name": "octopus_api_key",
        "my_join": "+[{my_key_name}]",
        "import_today": ["sensor.{octopus_api_key}_soc"],
    }
    secret_args["teslemetry_site_id"] = ["site-one", "site-two", "site-three", "site-four"]
    secret_args["soc_max"] = "sensor.{teslemetry_site_id[3]}_max"
    secret_args["pv_today"] = [None, "sensor.api_test_soc"]
    saved_args, saved_errors = my_predbat.args, my_predbat.arg_errors
    my_predbat.args = web_interface.args = secret_args
    my_predbat.set_state_wrapper("sensor.sk-template-1234_soc", "7.5")
    try:
        # The entity in import_today does not exist, so its message quotes the credential in its name
        secret_args["import_today"] = ["sensor.{octopus_api_key}_gone"]
        my_predbat.validate_config()
        errors = dict(my_predbat.arg_errors)
        text = asyncio.run(web_interface.html_api_apps(None)).text
        # The script above the table lists every entity Home Assistant has, by its real name
        page = _render_apps_page(my_predbat, secret_args).split('id="messageContainer"')[-1]
        config = asyncio.run(web_interface.html_api_config(None)).text
    finally:
        my_predbat.args, my_predbat.arg_errors = saved_args, saved_errors
    for name, body in {"/api/apps": text, "/apps": page, "/api/config": config, "arg_errors": str(errors)}.items():
        if "sk-template" in body or "site-four" in body:
            print("  ERROR: {} shows a credential another setting refers to".format(name))
            failed += 1
    message = "Invalid value None in element sensor.<octopus_api_key>_gone"
    if errors.get("import_today") != message or 'title="{}"'.format(html.escape(message)) not in page:
        print("  ERROR: an error should name the credential it quotes, got {}".format(errors))
        failed += 1
    settings = {node["key"]: node for node in json.loads(text)["settings"]}
    for key, resolved in {"my_note": "uses xxx", "my_sensor": "sensor.xxx_soc", "my_plain": "a word"}.items():
        if settings[key].get("resolved") != resolved or "missing" in settings[key]:
            print("  ERROR: expected {} to resolve to '{}', got {}".format(key, resolved, settings[key]))
            failed += 1
    expected = {"entity_id": "sensor.xxx_soc", "hidden": True, "state": "7.5"}
    if {key: settings["my_sensor"].get(key) for key in expected} != expected or "sensor.xxx_soc = 7.5" not in page:
        print("  ERROR: an entity named by a credential should show its state and not its name, got {}".format(settings["my_sensor"]))
        failed += 1
    if settings["soc_max"].get("resolved") != "sensor.{teslemetry_site_id[3]}_max" or not settings["soc_max"].get("entity_id"):
        print("  ERROR: a template naming an item of a credential should show as it is, got {}".format(settings["soc_max"]))
        failed += 1
    if settings["pv_today"]["children"][0] != {"path": "pv_today[0]", "type": "string", "value": ""}:
        print("  ERROR: a blank list item should be editable, got {}".format(settings["pv_today"]))
        failed += 1
    # The classic editor starts from this attribute, so it must hold the template and not the mask
    originals = _attribute_values(page, r'data-original-value="([^"]*)"') | _attribute_values(page, r"data-nested-original='([^']*)'")
    if not {"uses {octopus_api_key}", "{chat[api_key]} here", "a word"} <= originals or ">uses xxx<" not in page:
        print("  ERROR: the classic page should show the mask and edit the template, got {}".format(originals))
        failed += 1
    return failed


def run_web_apps_filter_tests(my_predbat):
    """Unit tests for the apps.yaml page filter box (issue #5210)."""
    failed = 0
    print("**** Running apps.yaml page filter tests ****")

    text = _render_apps_page(my_predbat)

    # -------------------------------------------------------------------------
    print("Test: the apps page carries a filter box wired to filterApps()")
    for expected in ('id="appsFilter"', 'class="filter-input"', 'oninput="filterApps()"'):
        if expected not in text:
            print("  ERROR: the apps page should carry {} so the long settings list can be filtered".format(expected))
            failed += 1
    if "function filterApps(" not in text:
        print("  ERROR: the apps page should define filterApps()")
        failed += 1
    if "document.getElementById('appsFilter').value=''; filterApps();" not in text:
        print("  ERROR: the filter box should have a Clear button, as the Config page does")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: the filter box is styled on the apps page, not only on the config page")
    # .filter-container / .filter-input were defined only in get_html_config_css(), which the
    # apps page does not load - an unstyled box would be the whole of the bug here
    for style in (".filter-container {", ".filter-input {"):
        if style not in text:
            print("  ERROR: the apps page is missing the {} styling for its filter box".format(style))
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: the filter survives the apps page's own auto-refresh")
    if "localStorage.setItem('appsFilterValue'" not in text or "localStorage.getItem('appsFilterValue')" not in text:
        print("  ERROR: the filter value should persist in localStorage, as the apps page refreshes every 5 minutes")
        failed += 1
    if "document.addEventListener('DOMContentLoaded', restoreAppsFilterValue)" not in text:
        print("  ERROR: the saved filter should be re-applied once the page has loaded")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: the rows the filter selects on are the rows the page renders")
    if "tr[data-arg-name], tr[data-nested-path]" not in text:
        print("  ERROR: filterApps() should select rows by the data-arg-name / data-nested-path attributes the page renders")
        failed += 1

    arg_rows = _attribute_values(text, r'data-arg-name="([^"]+)"')
    nested_rows = _attribute_values(text, r"data-nested-path='([^']+)'")
    for expected in ("compare_list", "chat", "forecast_solar", "nested_matrix"):
        if expected not in arg_rows:
            print("  ERROR: expected a top-level row for {}, got: {}".format(expected, sorted(arg_rows)))
            failed += 1
    # The deeply nested rows are exactly the ones scrolling makes hardest to find
    for expected in ("chat.providers.openrouter.api_key", "forecast_solar[0].declination", "nested_matrix[0][1]"):
        if expected not in nested_rows:
            print("  ERROR: expected a nested row for {}, got: {}".format(expected, sorted(nested_rows)))
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: every nested row sits under a row of its own prefix")
    # filterApps() leaves the subtree of a matching row alone and only walks back up to re-show
    # parents, which holds because a nested path always extends the path of the row above it
    for path in sorted(nested_rows):
        parent = _parent_row_path(path)
        if parent and parent not in nested_rows and parent not in arg_rows:
            print("  ERROR: nested row {} has no row for its parent {} - filtering on a parent name would hide it".format(path, parent))
            failed += 1
        if not path.startswith(parent):
            print("  ERROR: nested row {} does not extend its parent path {}".format(path, parent))
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: a key holding a quote cannot truncate the attributes the filter reads")
    # data-nested-path is delimited with apostrophes and data-arg-name/data-path with quotes, so
    # an unescaped key such as "it's" ends its attribute early: the browser then reports a path
    # that is not the row's, and filtering on a parent name no longer keeps the row visible
    quoted_args = {"chat": {"providers": {"it's": {"api_key": "sk-quoted-credential"}}}, 'say "hi"': 1}
    quoted_text = _render_apps_page(my_predbat, quoted_args)
    quoted_nested = _attribute_values(quoted_text, r"data-nested-path='([^']+)'")
    quoted_top = _attribute_values(quoted_text, r'data-arg-name="([^"]+)"')
    quoted_edit_paths = _attribute_values(quoted_text, r'data-path="([^"]+)"')
    for expected, found, attribute in (
        ("chat.providers.it's", quoted_nested, "data-nested-path"),
        ("chat.providers.it's.api_key", quoted_nested, "data-nested-path"),
        ('say "hi"', quoted_top, "data-arg-name"),
        ("chat.providers.it's.api_key", quoted_edit_paths, "data-path"),
    ):
        if expected not in found:
            print("  ERROR: {} should carry the whole path {}, got: {}".format(attribute, expected, sorted(found)))
            failed += 1
    # The truncated attribute the unescaped form produced, named directly so the test still fails
    # if the escaping is dropped in favour of something that only looks right after unescaping
    if "data-nested-path='chat.providers.it'" in quoted_text:
        print("  ERROR: an apostrophe in a key truncated data-nested-path to its prefix")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: the parent-path helper handles a key that ends in a bracket")
    # "parent.weird]" ends with ']' but holds no '[' - the helper must still report a parent
    for path, expected_parent in (("parent.weird]", "parent"), ("nested_matrix[0][1]", "nested_matrix[0]"), ("chat", "")):
        if _parent_row_path(path) != expected_parent:
            print("  ERROR: the parent of {} should be '{}', got '{}'".format(path, expected_parent, _parent_row_path(path)))
            failed += 1

    if failed:
        print("**** ERROR: {} apps.yaml page filter test(s) failed ****".format(failed))
    return failed
