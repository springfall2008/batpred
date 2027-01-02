# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Regression checks for escaping Home Assistant names and units in the classic web UI (#7015)."""

import asyncio
import html as html_module
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from types import SimpleNamespace

from multidict import MultiDict

import components as components_module
import web_helper
from web import WebInterface

HOSTILE_NAME = "O'Brien </script><img src=x onerror=injected()>\"\nend"
HOSTILE_UNIT = 'kW" onmouseover="injected()" <img src=x onerror=injected()>'
HOSTILE_TAGNAME = "chart_'\"<x>\n"


class FragmentParser(HTMLParser):
    """Collect elements, attributes, text and script blocks from a page or HTML fragment."""

    def __init__(self, markup=""):
        """Parse markup, collecting its elements, text and script blocks."""
        super().__init__()
        self.elements = []
        self.text = []
        self.scripts = []
        self.in_script = False
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        """Record an element, and start collecting data for a script block."""
        self.elements.append((tag, dict(attrs)))
        if tag == "script":
            self.in_script = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        """Stop collecting data for a script block."""
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        """Add text to the current script block, or to the page's text."""
        if self.in_script:
            self.scripts[-1] += data
        else:
            self.text.append(data)

    def tags(self):
        """Return the set of tag names found."""
        return {tag for tag, _attrs in self.elements}

    def text_joined(self):
        """Return all non-script text joined together."""
        return "".join(self.text)


def run_node(script):
    """Run JavaScript through node on stdin, or return None when node is not installed."""
    node = shutil.which("node")
    if not node:
        return None
    return subprocess.run([node, "-"], input=script, capture_output=True, encoding="utf-8", timeout=60)


def run_web_classic_escaping_tests(my_predbat):
    """Check names and units from Home Assistant are escaped in the shared charts, picker and controls."""
    failed = 0
    print("**** Running classic web escaping tests ****")

    def check(name, actual, expected):
        """Report and count one mismatch."""
        nonlocal failed
        if actual != expected:
            print(f"  ERROR: {name}: expected {expected!r}, got {actual!r}")
            failed += 1

    web = WebInterface(my_predbat, web_port=5054)

    print("Test: get_chart_series() keeps a hostile name inside its JavaScript string")
    series_js = web.get_chart_series(HOSTILE_NAME, {"2026-12-26T10:00:00+00:00": 1.5}, "line", "#abc")
    node = run_node("const s = (" + series_js + "); process.stdout.write(JSON.stringify(s));")
    if node is None:
        print("  Skipping chart series script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        series = json.loads(node.stdout) if node.returncode == 0 else {}
        check("series name", series.get("name"), HOSTILE_NAME)
        check("series y", series.get("data"), [{"x": int(datetime(2026, 12, 26, 10, tzinfo=timezone.utc).timestamp() * 1000), "y": 1.5}])

    print("Test: render_chart() escapes names, units, axis titles, tagname and title")
    title = "Dave's </script><b>Battery</b>"
    series_data = [
        {"name": HOSTILE_NAME, "data": {"2026-12-26T10:00:00+00:00": 1.0}, "unit": HOSTILE_UNIT},
        {"name": "Second", "data": {"2026-12-26T10:00:00+00:00": 2.0}, "unit": HOSTILE_UNIT},
    ]
    chart_html = web.render_chart(series_data, HOSTILE_UNIT, title, "2026-12-26T11:00:00+00:00", tagname=HOSTILE_TAGNAME)
    page = FragmentParser(chart_html)
    check("chart tags", page.tags(), {"script"})
    check("chart script blocks", len(page.scripts), 1)
    preamble = """
const calls = [];
const heading = {textContent: null};
let inserted = null;
const wrapper = {appendChild(child) { heading.appended = child; }};
const container = {style: {}, parentNode: {insertBefore(w, c) { inserted = w; }}};
global.window = {innerWidth: 1000, innerHeight: 800};
global.document = {
  getElementById(id) { calls.push(id); return container; },
  createElement(tag) { return tag === 'h2' ? heading : wrapper; }
};
global.ApexCharts = function(el, options) { global.capturedOptions = options; this.render = function() {}; };
"""
    driver = """
process.stdout.write(JSON.stringify({
  heading: heading.textContent,
  inserted: inserted === wrapper && heading.appended === heading,
  names: options.series.map(s => s.name),
  tooltip: options.tooltip.y.formatter(12.34, {seriesIndex: 0}),
  legend: options.legend.formatter(options.series[0].name, {seriesIndex: 0, w: {globals: {series: [[5]], seriesRangeStart: []}}}),
  yaxis: options.yaxis.title.text,
  calls: calls
}));
"""
    node = run_node(preamble + page.scripts[0] + driver) if page.scripts else None
    if node is None:
        print("  Skipping render_chart script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        result = json.loads(node.stdout) if node.returncode == 0 else {}
        check("chart heading", result.get("heading"), title)
        check("chart heading inserted", result.get("inserted"), True)
        check("chart series names", result.get("names"), [HOSTILE_NAME, "Second"])
        check("chart tooltip unit", result.get("tooltip"), "12.34 " + html_module.escape(HOSTILE_UNIT))
        legend_html = "".join(str(part) for part in result.get("legend", []))
        check("chart legend injects no img", "<img" in legend_html, False)
        check("chart legend escapes unit", html_module.escape(HOSTILE_UNIT) in legend_html, True)
        check("chart legend escapes name", html_module.escape(HOSTILE_NAME).replace("&#x27;", "&#39;") in legend_html, True)
        check("chart y-axis title", result.get("yaxis"), HOSTILE_UNIT)
        check("chart tagname", result.get("calls"), [HOSTILE_TAGNAME, HOSTILE_TAGNAME])

    print("Test: render_chart() escapes a second axis title, its series names, and the stroke curve")
    extra_series = series_data + [
        {"name": "Third", "data": {"2026-12-26T10:00:00+00:00": 3.0}, "unit": HOSTILE_UNIT, "stroke_curve": HOSTILE_NAME},
    ]
    extra_html = web.render_chart(
        extra_series,
        HOSTILE_UNIT,
        title,
        "2026-12-26T11:00:00+00:00",
        tagname=HOSTILE_TAGNAME,
        extra_yaxis=[{"title": HOSTILE_UNIT, "series_names": [HOSTILE_NAME]}],
    )
    page = FragmentParser(extra_html)
    check("extra axis chart tags", page.tags(), {"script"})
    driver = """
process.stdout.write(JSON.stringify({
  secondTitle: options.yaxis[1].title.text,
  secondSeriesNames: options.yaxis[1].seriesName,
  curves: options.stroke.curve
}));
"""
    node = run_node(preamble + page.scripts[0] + driver) if page.scripts else None
    if node is None:
        print("  Skipping extra axis script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        result = json.loads(node.stdout) if node.returncode == 0 else {}
        check("second y-axis title", result.get("secondTitle"), HOSTILE_UNIT)
        check("second y-axis series names", result.get("secondSeriesNames"), [HOSTILE_NAME])
        check("stroke curves keep their values", result.get("curves"), ["smooth", "smooth", HOSTILE_NAME])

    print("Test: render_timeline_chart() escapes series strings, tagname and the tooltip HTML")
    timeline_data = [{"name": HOSTILE_NAME, "entity_id": "sensor.status", "data": {"2026-12-26T10:00:00+00:00": HOSTILE_NAME, "2026-12-26T11:00:00+00:00": "off"}}]
    timeline_html = web.render_timeline_chart(timeline_data, HOSTILE_TAGNAME, 7)
    page = FragmentParser(timeline_html)
    check("timeline tags", page.tags(), {"script"})
    check("timeline script blocks", len(page.scripts), 1)
    check("timeline escapeHtml once", page.scripts[0].count("function escapeHtml("), 1)
    preamble = """
const calls = [];
global.window = {innerWidth: 1000, innerHeight: 800};
global.document = {getElementById(id) { calls.push(id); return {}; }};
global.ApexCharts = function(el, options) { global.capturedOptions = options; this.render = function() {}; };
"""
    driver = """
const tooltip = options.tooltip.custom({seriesIndex: 0, dataPointIndex: 0, w: {config: {series: options.series}}});
process.stdout.write(JSON.stringify({
  name: options.series[0].name,
  x: options.series[0].data[0].x,
  label: options.series[0].data[0].label,
  id: calls,
  tooltip: tooltip
}));
"""
    node = run_node(preamble + page.scripts[0] + driver) if page.scripts else None
    if node is None:
        print("  Skipping render_timeline_chart script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        result = json.loads(node.stdout) if node.returncode == 0 else {}
        check("timeline series name", result.get("name"), HOSTILE_NAME)
        check("timeline category", result.get("x"), HOSTILE_NAME)
        check("timeline label", result.get("label"), HOSTILE_NAME)
        check("timeline tagname", result.get("id"), [HOSTILE_TAGNAME])
        tooltip = result.get("tooltip", "")
        check("timeline tooltip injects no tag", "<img" in tooltip, False)
        check("timeline tooltip keeps text", "&lt;img src=x onerror=injected()&gt;" in tooltip, True)

    print("Test: render_heatmap_chart() escapes the series names, the title and the container id")
    heatmap_data = [{"name": HOSTILE_NAME, "data": [{"x": "2026-12-26 10:00", "y": 1.0}]}]
    heatmap_html = web.render_heatmap_chart(heatmap_data, title, 0.0, 10.0, chart_id=HOSTILE_TAGNAME)
    page = FragmentParser(heatmap_html)
    check("heatmap tags", page.tags(), {"script"})
    check("heatmap script blocks", len(page.scripts), 1)
    preamble = """
const calls = [];
global.window = {innerWidth: 1000, innerHeight: 800};
global.document = {getElementById(id) { calls.push(id); return {}; }};
global.ApexCharts = function(el, options) { global.capturedOptions = options; this.render = function() {}; };
"""
    driver = """
process.stdout.write(JSON.stringify({
  name: options.series[0].name,
  x: options.series[0].data[0].x,
  title: options.title.text,
  id: calls
}));
"""
    node = run_node(preamble + page.scripts[0] + driver) if page.scripts else None
    if node is None:
        print("  Skipping render_heatmap_chart script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        result = json.loads(node.stdout) if node.returncode == 0 else {}
        check("heatmap series name", result.get("name"), HOSTILE_NAME)
        check("heatmap category", result.get("x"), "2026-12-26 10:00")
        check("heatmap title", result.get("title"), title)
        check("heatmap chart id", result.get("id"), [HOSTILE_TAGNAME])

    print("Test: the entity picker escapes names, ids and groups, and passes ids through data attributes")
    picker_js = web_helper.get_entity_js("[]", "{}")
    page = FragmentParser(picker_js)
    check("picker tags", page.tags(), {"script"})
    check("picker escapeHtml once", page.scripts[0].count("function escapeHtml("), 1)
    hostile_id = "sensor.O'Brien <img src=x onerror=injected()>\""
    preamble = """
const dropdown = {innerHTML: '', style: {}};
const selected = {innerHTML: ''};
global.localStorage = {getItem() { return null; }, setItem() {}};
global.getComputedStyle = function() { return {backgroundColor: 'rgb(255, 255, 255)', color: 'rgb(0, 0, 0)'}; };
global.document = {
  body: {classList: {contains() { return false; }}},
  addEventListener() {},
  getElementById(id) {
    if (id === 'entityDropdown') return dropdown;
    if (id === 'selectedEntitiesDisplay') return selected;
    return {checked: false, value: '', style: {}, addEventListener() {}};
  },
  querySelector() { return {contains() { return true; }}; }
};
"""
    driver = (
        "\nallEntities = [{id: %s, name: %s, group: %s}];\nfilteredEntities = allEntities;\nselectedEntities = [{entity: allEntities[0].id, attributes: ['']}];\n"
        "renderEntityDropdown();\nupdateSelectedEntitiesDisplay();\nprocess.stdout.write(JSON.stringify({dropdown: dropdown.innerHTML, selected: selected.innerHTML}));\n" % (json.dumps(hostile_id), json.dumps(HOSTILE_NAME), json.dumps("Group <b>bold</b>"))
    )
    node = run_node(preamble + page.scripts[0] + driver) if page.scripts else None
    if node is None:
        print("  Skipping picker script check: node is not installed")
    else:
        check("node exit", (node.returncode, node.stderr), (0, ""))
        result = json.loads(node.stdout) if node.returncode == 0 else {}
        for name in ("dropdown", "selected"):
            fragment = FragmentParser(result.get(name, ""))
            check(f"{name} tags", fragment.tags() & {"img", "b"}, set())
            check(f"{name} text", "&lt;img" in result.get(name, ""), True)
        dropdown = FragmentParser(result.get("dropdown", ""))
        options = [attrs for tag, attrs in dropdown.elements if tag == "div" and attrs.get("class") == "entity-option"]
        check("picker option count", len(options), 1)
        check("picker option onclick", options[0].get("onclick") if options else None, "toggleEntitySelection(this.dataset.entity)")
        check("picker option data-entity", options[0].get("data-entity") if options else None, hostile_id)
        check("picker option no onmouseover", all("onmouseover" not in attrs for _tag, attrs in dropdown.elements), True)
        selected = FragmentParser(result.get("selected", ""))
        check("picker selected unexpected tags", selected.tags() - {"table", "thead", "tbody", "tr", "th", "td", "div", "span", "label", "input", "button"}, set())

    print("Test: get_entity_control_html() escapes entity ids, controls' values, units and options")
    number_web = WebInterface.__new__(WebInterface)
    number_attrs = {"min": 0, "max": '9"><img src=x onerror=injected()>', "step": 0.1, "unit_of_measurement": HOSTILE_UNIT}
    number_value = '4"><img src=x onerror=injected()>'
    number_web.get_state_wrapper = lambda entity_id=None, attribute=None, default=None, **kwargs: number_value if attribute is None else number_attrs.get(attribute, default)
    number_web.is_entity_writable = lambda entity_id: (True, "number", None)
    number_entity = "input_number.bad'\"<img src=x onerror=injected()>"
    number_html = number_web.get_entity_control_html(number_entity, 7)
    page = FragmentParser(number_html)
    check("number tags contain no img", "img" in page.tags(), False)
    check("number no onmouseover/onerror", any(key in ("onmouseover", "onerror") for _tag, attrs in page.elements for key in attrs), False)
    inputs = {attrs.get("name"): attrs for tag, attrs in page.elements if tag == "input" and attrs.get("name")}
    check("number hidden entity id", inputs.get("entity_id", {}).get("value"), number_entity)
    check("number current value", inputs.get("value", {}).get("value"), number_value)
    check("number min/max", (inputs.get("value", {}).get("min"), inputs.get("value", {}).get("max")), ("0", '9"><img src=x onerror=injected()>'))
    check("number unit text", HOSTILE_UNIT in page.text_joined(), True)

    # A number entity without a unit has no <span> after the input, so nothing
    # else can close the tag: this fails if the input's own ">" goes away,
    # because the unterminated tag swallows the submit button as attributes.
    plain_web = WebInterface.__new__(WebInterface)
    plain_attrs = {"min": 0, "max": 10, "step": 0.1}
    plain_web.get_state_wrapper = lambda entity_id=None, attribute=None, default=None, **kwargs: 4 if attribute is None else plain_attrs.get(attribute, default)
    plain_web.is_entity_writable = lambda entity_id: (True, "number", None)
    plain_html = plain_web.get_entity_control_html("input_number.no_unit", 7)
    page = FragmentParser(plain_html)
    check("number without unit keeps its submit button", "button" in page.tags(), True)

    select_web = WebInterface.__new__(WebInterface)
    select_options = ["one", '"><img src=x onerror=injected()>', "O'Brien"]
    select_web.get_state_wrapper = lambda entity_id=None, attribute=None, default=None, **kwargs: "one" if attribute is None else default
    select_web.is_entity_writable = lambda entity_id: (True, "select", select_options)
    select_html = select_web.get_entity_control_html("select.mode", 7)
    page = FragmentParser(select_html)
    check("select tags contain no img", "img" in page.tags(), False)
    option_elements = [(attrs.get("value"), attrs) for tag, attrs in page.elements if tag == "option"]
    check("select option values", [value for value, _attrs in option_elements], [str(option) for option in select_options])
    check("select option text", all(option in page.text_joined() for option in select_options), True)

    toggle_web = WebInterface.__new__(WebInterface)
    toggle_web.get_state_wrapper = lambda entity_id=None, attribute=None, default=None, **kwargs: "on" if attribute is None else default
    toggle_web.is_entity_writable = lambda entity_id: (True, "toggle", None)
    toggle_entity = "switch.bad'</script><img src=x onerror=injected()>"
    toggle_html = toggle_web.get_entity_control_html(toggle_entity, 7)
    page = FragmentParser(toggle_html)
    buttons = [attrs for tag, attrs in page.elements if tag == "button" and "onclick" in attrs]
    check("toggle tags contain no img", "img" in page.tags(), False)
    check("toggle onclick", buttons[0].get("onclick") if buttons else None, "toggleEntitySwitch(this, 'switch.bad\\'\\u003c/script\\u003e\\u003c" + "img src=x onerror=injected()\\u003e', 7)")
    check("toggle hidden entity id", [attrs.get("value") for tag, attrs in page.elements if tag == "input" and attrs.get("name") == "entity_id"], [toggle_entity])

    print("Test: the classic entity page escapes chart headings, container ids, chart names and timeline tooltips")
    page_web = WebInterface(my_predbat, web_port=5055)
    now = datetime.now(timezone.utc)
    states = {
        "sensor.num": {"state": "3", "attributes": {"friendly_name": HOSTILE_NAME, "unit_of_measurement": HOSTILE_UNIT}},
        "sensor.status": {"state": "on", "attributes": {"friendly_name": HOSTILE_NAME, "unit_of_measurement": "state"}},
    }
    history = {
        "sensor.num": [[{"last_updated": (now - timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%S%z"), "state": "1", "attributes": {"friendly_name": HOSTILE_NAME, "unit_of_measurement": HOSTILE_UNIT}}]],
        "sensor.status": [[{"last_updated": (now - timedelta(minutes=300)).strftime("%Y-%m-%dT%H:%M:%S%z"), "state": "off", "attributes": {"friendly_name": HOSTILE_NAME, "unit_of_measurement": "state"}}]],
    }

    def get_state(entity_id=None, attribute=None, default=None, raw=False):
        """Stand in for the HA state store."""
        entry = states.get(entity_id)
        if entry is None:
            return default
        return entry if raw else entry["attributes"].get(attribute, default) if attribute else entry["state"]

    def get_history(entity_id, days, required=False, tracked=False):
        """Stand in for the HA recorder."""
        return history.get(entity_id)

    page_web.get_state_wrapper = get_state
    page_web.get_history_wrapper = get_history
    response = asyncio.run(
        page_web.html_entity(
            SimpleNamespace(
                query=MultiDict(
                    [
                        ("entity_id", "sensor.num"),
                        ("entity_id", "sensor.status"),
                        ("days", "7"),
                    ]
                )
            )
        )
    )
    rendered = response.text
    page = FragmentParser(rendered)
    check("entity page scripts inject no element", any("<img" in script or "<b>" in script for script in page.scripts), False)
    check("numeric chart heading", "History Chart - {}".format(html_module.escape(HOSTILE_UNIT)) in rendered, True)
    expected_chart_id = HOSTILE_UNIT.replace("/", "_").replace(" ", "_").replace("(", "").replace(")", "")
    check("numeric chart container id", '<div id="{}"></div>'.format(html_module.escape("chart_" + expected_chart_id)) in rendered, True)
    check("timeline chart container id", '<div id="{}"></div>'.format(html_module.escape("chart_state")) in rendered, True)

    print("Test: components event_filter onclick escapes hostile quotes and tags")
    hostile_filter = "sensor.'\"<x>"
    saved_components = my_predbat.components
    # html_components() reads the catalogue directly (COMPONENT_LIST.get()), so the filter has to
    # come from there; a stub on the components object would never be consulted.
    saved_catalogue = components_module.COMPONENT_LIST
    components_module.COMPONENT_LIST = dict(saved_catalogue, demo={"event_filter": hostile_filter})
    try:
        comp_web = WebInterface.__new__(WebInterface)
        comp_web.registered_pages = {}
        comp_web.base = my_predbat
        comp_web.log = my_predbat.log
        comp_web.prefix = my_predbat.prefix
        comp_web.get_arg = lambda *args, **kwargs: None
        comp_web.count_entities_matching_filter = lambda event_filter: 1

        class _FilterStub:
            coordinator = None

            def get_all(self):
                return ["demo"]

            def get_active(self):
                return ["demo"]

            def is_alive(self, name):
                return True

            def load_error(self, name):
                return None

            def can_restart(self, name):
                return True

            def last_updated_time(self, name):
                return None

            def get_error_count(self, name):
                return 0

            def get_component(self, name):
                return None

        my_predbat.components = _FilterStub()
        comp_html = asyncio.run(comp_web.html_components(SimpleNamespace(query={}))).text
        comp_parsed = FragmentParser(comp_html)
        spans = [attrs for tag, attrs in comp_parsed.elements if tag == "span" and "entity-count-positive" in attrs.get("class", "")]
        expected_onclick = f"showEntityModal('{web_helper.js_str(hostile_filter)}')"
        check("components onclick escaped", spans[0].get("onclick") if spans else None, expected_onclick)
    finally:
        my_predbat.components = saved_components
        components_module.COMPONENT_LIST = saved_catalogue

    return failed
