# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from aiohttp import web as aiohttp_web
from multidict import MultiDict

from web import ENTITY_CHART_MAX_POINTS, ENTITY_VALUE_MAX_LENGTH, WebInterface, entity_line_points, entity_selections_from_query, is_on_off_history

STATES = {
    "sensor.power": {"state": "3", "last_updated": "2026-07-23T12:00:00+00:00", "attributes": {"friendly_name": "Power", "unit_of_measurement": "kW", "soc": 70, "mode": "eco", "plan": {"slots": "x" * 1000}}},
    "sensor.other_power": {"state": "1", "attributes": {"friendly_name": "Power", "unit_of_measurement": "kW"}},
    "sensor.status": {"state": "Idle", "attributes": {"friendly_name": "Status"}},
    "switch.active": {"state": "on", "attributes": {"friendly_name": "Active"}},
    "input_number.keep": {"state": "4", "attributes": {"min": 0, "max": "9.5", "step": 0.1}},
    "input_number.free": {"state": "4", "attributes": {}},
    "select.mode": {"state": "one", "attributes": {"options": ["one", 2]}},
}


def ago(minutes, state, attributes=None):
    """Build one HA history record stamped the given number of minutes before now."""
    return {"last_updated": (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S%z"), "state": state, "attributes": attributes or {}}


HISTORY = {
    "sensor.power": [ago(300, "1", {"soc": 50, "mode": "eco"}), ago(200, "unavailable"), ago(100, "2.5", {"soc": 60, "mode": "boost"})],
    "sensor.other_power": [ago(300, "1")],
    "sensor.status": [ago(300, "Idle"), ago(200, "Charging"), ago(150, "Charging"), ago(100, "Idle")],
    "switch.active": [ago(300, "off"), ago(200, "unavailable"), ago(100, "on")],
}


def make_web(my_predbat, fetched):
    """Build a WebInterface reading STATES and HISTORY, which records each history fetch in fetched."""
    web = WebInterface(my_predbat, web_port=5053)

    def get_state(entity_id=None, attribute=None, default=None, raw=False):
        """Stand in for the HA state store."""
        entry = STATES.get(entity_id)
        if entry is None:
            return default
        return entry if raw else entry["attributes"].get(attribute, default) if attribute else entry["state"]

    def get_history(entity_id, days, required=False, tracked=False):
        """Stand in for the HA recorder."""
        fetched.append((entity_id, days))
        return [HISTORY[entity_id]] if entity_id in HISTORY else None

    web.get_state_wrapper = get_state
    web.get_history_wrapper = get_history
    return web


def fetch(web, *params):
    """Call the API with the given query parameters and return its status and JSON body."""
    response = asyncio.run(web.html_api_entity_history(SimpleNamespace(query=MultiDict(params))))
    return response.status, json.loads(response.text)


def run_web_entity_history_tests(my_predbat):
    """Unit tests for /api/entity_history and the helpers it shares with the classic /entity page."""
    failed = 0
    print("**** Running web entity history API tests ****")

    def check(name, actual, expected):
        """Report and count one mismatch."""
        nonlocal failed
        if actual != expected:
            print(f"  ERROR: {name}: expected {expected}, got {actual}")
            failed += 1

    print("Test: entities pair with their attributes by position, an empty name meaning the state")
    query = MultiDict([("entity_id", "sensor.a"), ("entity_id", ""), ("entity_id", "sensor.b"), ("entity_id", "sensor.c"), ("entity_attribute", ",soc, mode"), ("entity_attribute", "skipped"), ("entity_attribute", "x")])
    selections = [(selection["entity_id"], selection["attribute"]) for selection in entity_selections_from_query(query)]
    check("selections", selections, [("sensor.a", None), ("sensor.a", "soc"), ("sensor.a", "mode"), ("sensor.b", "x"), ("sensor.c", None)])
    check("no selections", entity_selections_from_query(MultiDict()), [])

    print("Test: only a history that is all on/off counts as on/off")
    check("on/off", is_on_off_history([[ago(3, "on"), ago(2, "unavailable"), ago(1, "off")]]), True)
    check("true/false attribute", is_on_off_history([[ago(3, "5", {"x": True}), {"state": "5", "attributes": None}]], attribute="x"), True)
    check("numbers", is_on_off_history([[ago(3, "on"), ago(1, "1")]]), False)
    check("nothing known", (is_on_off_history(None), is_on_off_history([[ago(1, "unknown")]])), (False, False))

    print("Test: a long line is thinned without losing a spike or the current value")
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    series = {(start + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%S%z"): 1.0 for second in range(ENTITY_CHART_MAX_POINTS * 3)}
    stamps = list(series)
    series[stamps[5001]] = 99.0
    series[stamps[7001]] = -99.0
    points = entity_line_points(series)
    if not ENTITY_CHART_MAX_POINTS / 2 < len(points) <= ENTITY_CHART_MAX_POINTS + 2:
        print(f"  ERROR: expected about {ENTITY_CHART_MAX_POINTS} points, got {len(points)}")
        failed += 1
    check("spikes", [value for _, value in points if value != 1.0], [99.0, -99.0])
    check("order", points, sorted(points))
    check("current value kept", points[-1][0], int((start + timedelta(seconds=len(stamps) - 1)).timestamp() * 1000))
    check("short line", len(entity_line_points(dict(list(series.items())[:100]))), 100)

    print("Test: one entity's state, line chart and table")
    fetched = []
    web = make_web(my_predbat, fetched)
    status, data = fetch(web, ("entity_id", "sensor.power"), ("days", "2"))
    check("status", (status, data.get("days"), fetched), (200, 2, [("sensor.power", 2)]))
    check("range", data["end"] - data["start"], 2 * 24 * 60 * 60 * 1000)
    check("timezone", data["timezone"], str(web.local_tz))
    entity = data["entities"][0]
    check("entity", (entity["entity_id"], entity["name"], entity["unit"], entity["state"], entity["last_updated"]), ("sensor.power", "Power", "kW", "3", "2026-07-23T12:00:00+00:00"))
    check("attributes", sorted(entity["attributes"]), ["mode", "plan", "soc"])
    check("a long attribute is cut", (len(entity["attributes"]["plan"]), entity["attributes"]["plan"][-1]), (ENTITY_VALUE_MAX_LENGTH, "…"))
    check("columns", data["columns"], [{"entity_id": "sensor.power", "attribute": None}])
    check("charts", [(chart["unit"], [line["name"] for line in chart["lines"]], chart["timelines"]) for chart in data["charts"]], [("kW", ["Power"], [])])
    check("line, without the unavailable sample", [value for _, value in data["charts"][0]["lines"][0]["points"]], [1.0, 2.5, 3.0])
    check("newest row", data["rows"][0]["cells"], [["3", "changed"]])
    check("newest row's slots", {detail["cells"][0][0] for detail in data["rows"][0]["details"]} <= {"2.5"}, True)
    # 5 hours is 10 or 11 half hours; those where nothing changed are counted rather than sent
    sent, hidden = len(data["rows"]), sum(row["hidden"] for row in data["rows"])
    if not (hidden > 0 and 10 <= sent + hidden <= 12):
        print(f"  ERROR: expected the 5 hours of rows to be sent or counted as hidden, got {sent} sent and {hidden} hidden")
        failed += 1
    check("rows newest first", [row["time"] for row in data["rows"]], sorted((row["time"] for row in data["rows"]), reverse=True))

    print("Test: states and on/off are timelines, and entities are grouped by unit")
    fetched.clear()
    status, data = fetch(
        web,
        ("entity_id", "sensor.power"),
        ("entity_id", "sensor.other_power"),
        ("entity_id", "sensor.status"),
        ("entity_id", "switch.active"),
        ("entity_id", "sensor.power"),
        ("entity_attribute", ""),
        ("entity_attribute", ""),
        ("entity_attribute", ""),
        ("entity_attribute", ""),
        ("entity_attribute", "soc,mode"),
    )
    check("each entity is read once, for the default days", fetched, [("sensor.power", 7), ("sensor.other_power", 7), ("sensor.status", 7), ("switch.active", 7)])
    check("units", [chart["unit"] for chart in data["charts"]], ["kW", ""])
    check("same names are told apart", [line["name"] for line in data["charts"][0]["lines"]], ["Power (sensor.power)", "Power (sensor.other_power)", "Power (soc)"])
    check("text attribute", [(timeline["name"], [state for _, _, state in timeline["ranges"]]) for timeline in data["charts"][0]["timelines"]], [("Power (mode)", ["eco", "boost", "eco"])])
    timelines = data["charts"][1]["timelines"]
    check("states", [(timeline["name"], [state for _, _, state in timeline["ranges"]]) for timeline in timelines], [("Status", ["Idle", "Charging", "Idle"]), ("Active", ["off", "on"])])
    check("ranges join up", [timelines[0]["ranges"][index][1] == timelines[0]["ranges"][index + 1][0] for index in range(2)], [True, True])
    check("colours", timelines[1]["colours"], {"off": web.get_state_color("off"), "on": web.get_state_color("on")})
    check("a cell per column", {len(row["cells"]) for row in data["rows"]}, {6})

    print("Test: an entity with no state or history gives an empty result rather than an error")
    status, data = fetch(web, ("entity_id", "sensor.missing"))
    check("missing entity", (status, data["entities"], data["charts"], data["rows"]), (200, [{"entity_id": "sensor.missing", "name": "sensor.missing", "unit": "", "state": None, "last_updated": None, "attributes": {}, "control": None}], [], []))

    print("Test: bad requests are refused, and a failure is reported")
    for params in ([], [("entity_id", "")], [("entity_id", "sensor.power"), ("days", "0")], [("entity_id", "sensor.power"), ("days", "91")], [("entity_id", "sensor.power"), ("days", "week")]):
        status, data = fetch(web, *params)
        check(f"refused {params}", (status, "error" in data), (400, True))

    def broken(*args, **kwargs):
        """Fail, as an unreachable recorder would."""
        raise OSError("recorder is down")

    web.get_history_wrapper = broken
    check("history failure", fetch(web, ("entity_id", "sensor.power")), (500, {"error": "recorder is down"}))

    print("Test: controls are offered only for entities Predbat acts on")
    web = make_web(my_predbat, [])
    config_items = my_predbat.CONFIG_ITEMS
    components = my_predbat.components
    my_predbat.CONFIG_ITEMS = [{"name": "keep", "entity": "input_number.keep"}, {"name": "status", "entity": "sensor.status"}, {"name": "no entity"}]
    my_predbat.components = SimpleNamespace(handles_entity=lambda entity_id: entity_id in ("switch.active", "select.mode", "input_number.free"))
    no_limits = {"min": None, "max": None, "step": None, "options": []}
    try:
        status, data = fetch(web, *(("entity_id", entity_id) for entity_id in ("input_number.keep", "input_number.free", "switch.active", "select.mode", "sensor.status", "switch.elsewhere")))
        check(
            "controls",
            [entity["control"] for entity in data["entities"]],
            [
                {**no_limits, "type": "number", "min": 0.0, "max": 9.5, "step": 0.1},
                {**no_limits, "type": "number"},
                {**no_limits, "type": "toggle"},
                {**no_limits, "type": "select", "options": ["one", "2"]},
                None,
                None,
            ],
        )
        my_predbat.components = None
        check("before the components load", (web.is_entity_handled("input_number.keep"), web.is_entity_handled("switch.active")), (True, False))
        my_predbat.components = SimpleNamespace(handles_entity=lambda entity_id: entity_id != "switch.elsewhere")

        print("Test: a change is checked, and only a good one is made")
        changes = []

        async def set_state_external(entity_id, state, attributes=None):
            """Record a change instead of making it."""
            changes.append((entity_id, state))

        web.set_state_external = set_state_external

        def post(body):
            """Post a body to the API and return its status and result."""

            async def read():
                """Return the posted body, or fail as aiohttp does when it is not JSON."""
                if body is None:
                    raise ValueError("not JSON")
                return body

            response = asyncio.run(web.html_api_entity_post(SimpleNamespace(json=read)))
            return response.status, json.loads(response.text)["result"]

        good = [("switch.active", "off", False), ("switch.active", True, True), ("input_number.keep", "9.5", 9.5), ("input_number.keep", 0, 0.0), ("input_number.free", "-100", -100.0), ("select.mode", "one", "one"), ("select.mode", 2, "2")]
        for entity_id, value, expected in good:
            changes.clear()
            check(f"{entity_id} set to {value}", (post({"entity_id": entity_id, "value": value}), changes), ((200, "ok"), [(entity_id, expected)]))

        changes.clear()
        bad = [
            ("switch.active", "maybe"),
            ("switch.active", ""),
            ("input_number.keep", ""),
            ("input_number.keep", "abc"),
            ("input_number.keep", "nan"),
            ("input_number.free", "inf"),
            ("input_number.keep", None),
            ("input_number.keep", "9.6"),
            ("input_number.keep", -1),
            ("select.mode", "three"),
            ("sensor.status", "Idle"),
            ("switch.elsewhere", "on"),
            ("status", "on"),
        ]
        for entity_id, value in bad:
            check(f"{entity_id} set to {value}", post({"entity_id": entity_id, "value": value}), (400, "error"))
        for body in (None, [], "text", {}, {"entity_id": "switch.active"}, {"value": "on"}):
            check(f"body {body}", post(body), (400, "error"))
        check("nothing changed", changes, [])

        for limits, value, expected in (((0.0, 9.5), 10, "at least 0 and at most 9.5"), ((None, 100.0), 101, "at most 100"), ((-5.0, None), -6, "at least -5")):
            web.get_entity_control = lambda entity_id, limits=limits: {"type": "number", "min": limits[0], "max": limits[1], "step": None, "options": []}
            try:
                asyncio.run(web.set_entity_value("input_number.keep", value))
                message = None
            except ValueError as e:
                message = str(e)
            check(f"message for limits {limits}", message, f"The value must be {expected}")
        del web.get_entity_control

        print("Test: the classic form makes the same checks, so a blank number is no longer saved as 0")
        for value, expected in (("", []), ("abc", []), ("3.5", [("input_number.keep", 3.5)])):
            changes.clear()

            async def read_form(value=value):
                """Return the classic page's form."""
                return {"entity_id": "input_number.keep", "value": value, "days": "3"}

            try:
                asyncio.run(web.html_entity_post(SimpleNamespace(post=read_form)))
            except aiohttp_web.HTTPFound as redirect:
                check("redirect", redirect.location, "./entity?entity_id=input_number.keep&days=3")
            check(f"classic form with {value}", changes, expected)

        async def fail(entity_id, state, attributes=None):
            """Fail to make a change."""
            raise OSError("no connection")

        web.set_state_external = fail
        check("a change that fails", post({"entity_id": "switch.active", "value": "on"}), (500, "error"))
    finally:
        my_predbat.CONFIG_ITEMS = config_items
        my_predbat.components = components

    return failed
