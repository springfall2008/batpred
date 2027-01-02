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
import copy
import json
import math
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_clock_change_day import CHANGE_DAYS, LONDON, PER_MINUTE, _cumulative_back, _london

from config import APPS_SCHEMA
from const import TIME_FORMAT
from web import WebInterface, build_apps_json_schema

# Where each node is drawn in the diagram's SVG, keyed by the colour of the arm that reaches it
HOUSE_CENTRE = (300, 200)
GRID_CENTRE = (450, 300)
NODE_RADIUS = 50
NODE_BY_COLOUR = {
    "#F9A825": ("PV", (150, 100)),
    "#43A047": ("Battery", (150, 300)),
    "#757575": ("Grid", GRID_CENTRE),
    "#E53935": ("Car", (450, 100)),
}

# The arrowhead is drawn beyond the end of the line, not on it. The markers use the default
# markerUnits of "strokeWidth", so markerWidth="10" on a stroke-width="2" line is 20 user units
# of arrowhead past the line's end vertex - which is where the point of the arrow actually lands.
ARROW_HEAD_LENGTH = 20


def make_web(my_predbat):
    """Create a WebInterface instance bound to the given predbat."""
    return WebInterface(my_predbat, web_port=5053)


def set_power_sensor(my_predbat, entity_id, watts):
    """Publish a power sensor into the HA mock for get_arg() to resolve."""
    my_predbat.ha_interface.dummy_items[entity_id] = {"state": watts, "unit_of_measurement": "W"}


def arrow_lines(html):
    """Return (colour, (x1, y1, x2, y2)) for every arrow drawn in the diagram."""
    found = []
    for match in re.finditer(r'<line x1="([-\d.]+)" y1="([-\d.]+)" x2="([-\d.]+)" y2="([-\d.]+)" stroke="(#[0-9A-Fa-f]{6})"', html):
        found.append((match.group(5), tuple(float(match.group(index)) for index in range(1, 5))))
    return found


def distance(point_a, point_b):
    """Distance between two (x, y) points."""
    return math.hypot(point_a[0] - point_b[0], point_a[1] - point_b[1])


def distance_from_line(point, line_start, line_end):
    """Perpendicular distance of a point from the infinite line through two points."""
    run_x = line_end[0] - line_start[0]
    run_y = line_end[1] - line_start[1]
    cross = (point[0] - line_start[0]) * run_y - (point[1] - line_start[1]) * run_x
    return abs(cross) / math.hypot(run_x, run_y)


def check_arm_geometry(html, state_description, car_anchor=("House", HOUSE_CENTRE)):
    """Every arm runs along the line joining the two circles, tail on one edge and point on the other.

    Drawn at any other angle the arrow leaves its circle off-centre and its head stops in open
    space short of the House, which is what the PV, battery and grid arms did (all three were
    drawn at 45 degrees when the true angle between the circles is 33.7).

    The point of the arrow is ARROW_HEAD_LENGTH beyond the line's end vertex, so the line has to
    stop short by exactly that much. Ending it on the circle edge instead drives the arrowhead
    inside the circle it is pointing at.

    Every arm joins its node to the House bar one: the car arm leaves the Grid instead when the
    charger sits outside the CT clamp, so where its far end belongs is passed in as car_anchor.
    """
    failed = 0
    for colour, (x1, y1, x2, y2) in arrow_lines(html):
        name, node_centre = NODE_BY_COLOUR[colour]
        anchor_name, anchor_centre = car_anchor if name == "Car" else ("House", HOUSE_CENTRE)
        start, end = (x1, y1), (x2, y2)

        # marker-end puts the arrowhead on (x2, y2), so the line is always drawn tail first and
        # an arm reversed by the flow direction swaps which circle each end belongs to
        tail, head = start, end
        tail_at_node = distance(tail, node_centre) < distance(tail, anchor_centre)
        tail_centre, head_centre = (node_centre, anchor_centre) if tail_at_node else (anchor_centre, node_centre)
        tail_name, head_name = (name, anchor_name) if tail_at_node else (anchor_name, name)

        tail_gap = distance(tail, tail_centre) - NODE_RADIUS
        if abs(tail_gap) > 1.5:
            print(f"  ERROR [{state_description}]: the {name} arm starts {tail_gap:+.1f}px off the {tail_name} circle edge, it should touch it")
            failed += 1

        # Where the point of the arrow actually lands, once the marker past the line end is counted
        length = distance(tail, head)
        if length > 0:
            direction = ((head[0] - tail[0]) / length, (head[1] - tail[1]) / length)
            tip = (head[0] + direction[0] * ARROW_HEAD_LENGTH, head[1] + direction[1] * ARROW_HEAD_LENGTH)
            tip_gap = distance(tip, head_centre) - NODE_RADIUS
            if tip_gap < -1.5:
                print(f"  ERROR [{state_description}]: the {name} arrowhead reaches {abs(tip_gap):.1f}px inside the {head_name} circle, it should stop on the edge")
                failed += 1
            elif tip_gap > 1.5:
                print(f"  ERROR [{state_description}]: the {name} arrowhead stops {tip_gap:.1f}px short of the {head_name} circle, leaving it pointing at nothing")
                failed += 1

        for point in (tail, head):
            offset = distance_from_line(point, node_centre, anchor_centre)
            if offset > 1.5:
                print(f"  ERROR [{state_description}]: the {name} arm is {offset:.1f}px off the line joining {name} to the {anchor_name}, so it points the wrong way")
                failed += 1
    return failed


def house_reading(html):
    """The power figure printed inside the House circle, as it appears in the diagram."""
    match = re.search(r'<text x="300" y="215" text-anchor="middle" dy="\.3em" fill="#fff">([^<]*)</text>', html)
    return match.group(1) if match else None


def power_labels(html):
    """Return (colour, text, x, y) for each 'NNN W' label on an arm."""
    found = []
    for match in re.finditer(r'<text x="([-\d.]+)" y="([-\d.]+)" text-anchor="middle" fill="(#[0-9A-Fa-f]{6})">([^<]*)</text>', html):
        if match.group(3) in NODE_BY_COLOUR:
            found.append((match.group(3), match.group(4), float(match.group(1)), float(match.group(2))))
    return found


def segment_hits_box(segment, box):
    """True if a line segment crosses (or ends inside) an axis-aligned box."""
    (x1, y1), (x2, y2) = segment
    left, top, right, bottom = box

    def inside(x, y):
        return left <= x <= right and top <= y <= bottom

    if inside(x1, y1) or inside(x2, y2):
        return True

    def segments_cross(p1, p2, p3, p4):
        def orientation(a, b, c):
            value = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            return (value > 0) - (value < 0)

        return orientation(p1, p2, p3) != orientation(p1, p2, p4) and orientation(p3, p4, p1) != orientation(p3, p4, p2)

    corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
    for index in range(4):
        if segments_cross((x1, y1), (x2, y2), corners[index], corners[(index + 1) % 4]):
            return True
    return False


def check_label_clearance(html, state_description):
    """A power reading must sit beside its arm, not printed across it.

    The text is rendered at the browser default of 16px with no font-size set, so it is estimated
    generously here - a label that only just clears at this width is too close to be readable.
    """
    failed = 0
    lines = [((x1, y1), (x2, y2)) for _, (x1, y1, x2, y2) in arrow_lines(html)]
    for colour, text, x, y in power_labels(html):
        name = NODE_BY_COLOUR[colour][0]
        half_width = len(text) * 9 / 2.0
        box = (x - half_width, y - 12, x + half_width, y + 4)
        for line in lines:
            if segment_hits_box(line, box):
                print(f"  ERROR [{state_description}]: the {name} label '{text}' at ({x:.0f},{y:.0f}) is printed across an arm")
                failed += 1
                break
    return failed


def run_power_flow_icon_tests(my_predbat, web):
    """Each circle is labelled by its Material Design Icon, with the name kept as a tooltip."""
    failed = 0
    print("Test: every node in the diagram is drawn as an icon, named by a tooltip")

    saved = (my_predbat.car_charging_power_configured, my_predbat.car_charging_power, my_predbat.load_power)
    my_predbat.car_charging_power_configured = True
    my_predbat.car_charging_power = 0
    my_predbat.load_power = 1372
    html = web.get_power_flow_diagram()

    # Codepoints taken from the @mdi/font stylesheet the web interface already loads. The battery
    # is the one node whose icon changes with its state, so it is covered by its own test.
    icons = {
        "PV": "&#xF0D9B;",  # solar-panel
        "Grid": "&#xF0D3E;",  # transmission-tower
        "House": "&#xF02DC;",  # home
        "Car": "&#xF010B;",  # car
    }
    for name, codepoint in icons.items():
        if codepoint not in html:
            print(f"  ERROR: the {name} circle has no {name} icon ({codepoint}) in it")
            failed += 1
    for name in list(icons) + ["Battery"]:
        if f"<title>{name}</title>" not in html:
            print(f"  ERROR: the {name} circle has no tooltip naming it, so an unrecognised icon cannot be identified")
            failed += 1

    if 'font-family="Material Design Icons"' not in html:
        print("  ERROR: the icon glyphs need the Material Design Icons font, or they render as empty boxes")
        failed += 1

    # The reading the House circle carries is the point of the diagram - an icon must not cost it
    if ">1372 W<" not in html:
        print("  ERROR: the House circle should still show its power reading alongside the icon")
        failed += 1

    my_predbat.car_charging_power_configured, my_predbat.car_charging_power, my_predbat.load_power = saved
    return failed


def run_battery_icon_tests(my_predbat, web):
    """The battery icon shows how full the battery is, and whether it is charging.

    battery_power is positive for DISCHARGE in Predbat (gateway.py negates the firmware's sign
    for exactly this reason), so the charging icon has to key off a negative reading. Getting
    that backwards would show a battery charging while it empties.
    """
    failed = 0
    print("Test: the battery icon follows the state of charge and the direction of flow")

    saved = (my_predbat.soc_percent, my_predbat.battery_power)
    cases = [
        (10, 1500, "&#xF12A1;", "10% discharging", "battery-low"),
        (50, 1500, "&#xF12A2;", "50% discharging", "battery-medium"),
        (90, 1500, "&#xF12A3;", "90% discharging", "battery-high"),
        (0, 0, "&#xF12A1;", "empty and idle", "battery-low"),
        (50, 0, "&#xF12A2;", "50% idle", "battery-medium"),
        (100, 0, "&#xF12A3;", "full and idle", "battery-high"),
        (10, -1500, "&#xF12A4;", "10% charging", "battery-charging-low"),
        (50, -1500, "&#xF12A5;", "50% charging", "battery-charging-medium"),
        (90, -1500, "&#xF12A6;", "90% charging", "battery-charging-high"),
    ]
    for soc, battery_power, codepoint, description, icon_name in cases:
        my_predbat.soc_percent = soc
        my_predbat.battery_power = battery_power
        html = web.get_power_flow_diagram()
        if codepoint not in html:
            print(f"  ERROR: at {description} the battery should be drawn as {icon_name} ({codepoint})")
            failed += 1

    my_predbat.soc_percent, my_predbat.battery_power = saved
    return failed


def run_power_flow_colour_tests(my_predbat, web):
    """Each node carries its own colour, on the circle and on the arm that reaches it."""
    failed = 0
    print("Test: each node is drawn in its own colour")

    saved = my_predbat.car_charging_power_configured
    my_predbat.car_charging_power_configured = True
    html = web.get_power_flow_diagram()

    # Each node carries the colour of the thing it is, on the circle and on its arm
    for name, fill in (("PV", "#FDD835"), ("Battery", "#43A047"), ("Grid", "#757575"), ("House", "#6D4C41"), ("Car", "#E53935")):
        if f'fill="{fill}"><title>{name}</title>' not in html:
            print(f"  ERROR: the {name} circle should be filled {fill}")
            failed += 1

    # Every icon is white, whatever it sits on
    for name, codepoint, size in (("solar panel", "&#xF0D9B;", 44), ("pylon", "&#xF0D3E;", 44), ("car", "&#xF010B;", 44), ("house", "&#xF02DC;", 34)):
        if f'font-size="{size}" fill="#fff">{codepoint}' not in html:
            print(f"  ERROR: the {name} icon should be white")
            failed += 1
    if 'font-size="44" fill="#fff">&#xF12A' not in html:
        print("  ERROR: the battery icon should be white")
        failed += 1

    # A #FDD835 line is close to invisible against the page, so the PV arm takes a deeper shade
    if "#F9A825" not in html:
        print("  ERROR: the PV arm should use a deeper yellow than its circle so it reads against the page")
        failed += 1

    my_predbat.car_charging_power_configured = saved
    return failed


def run_power_flow_geometry_tests(my_predbat, web):
    """The arms line up with the circles they join, in every flow direction."""
    failed = 0
    print("Test: every arm runs circle edge to circle edge, whichever way the power is flowing")

    saved = (my_predbat.pv_power, my_predbat.load_power, my_predbat.battery_power, my_predbat.grid_power, my_predbat.car_charging_power, my_predbat.car_charging_power_configured)
    saved_reported = my_predbat.car_energy_reported_load

    my_predbat.car_charging_power_configured = True
    my_predbat.car_energy_reported_load = True

    # Importing, battery discharging, PV generating, car charging
    my_predbat.pv_power = 2000
    my_predbat.load_power = 4000
    my_predbat.battery_power = 1500
    my_predbat.grid_power = -1000
    my_predbat.car_charging_power = 2000
    html = web.get_power_flow_diagram()
    failed += check_arm_geometry(html, "importing, battery discharging")
    failed += check_label_clearance(html, "importing, battery discharging")

    # The opposite of every branch: exporting, battery charging, PV idle, car idle
    my_predbat.pv_power = 0
    my_predbat.battery_power = -1500
    my_predbat.grid_power = 1000
    my_predbat.car_charging_power = 0
    html = web.get_power_flow_diagram()
    failed += check_arm_geometry(html, "exporting, battery charging")
    failed += check_label_clearance(html, "exporting, battery charging")

    # A charger outside the CT clamp hangs its arm off the Grid instead of the House (#4788), so
    # that arm has a second pair of circles to line up with - checked both charging and idle,
    # since the two write different label text and a wider label is the one that fouls the arm
    my_predbat.car_energy_reported_load = False
    my_predbat.pv_power = 2000
    my_predbat.battery_power = 1500
    my_predbat.grid_power = -1000
    for car_power, description in ((7000, "car outside the CT clamp, charging"), (0, "car outside the CT clamp, idle")):
        my_predbat.car_charging_power = car_power
        html = web.get_power_flow_diagram()
        failed += check_arm_geometry(html, description, car_anchor=("Grid", GRID_CENTRE))
        failed += check_label_clearance(html, description)

    my_predbat.pv_power, my_predbat.load_power, my_predbat.battery_power, my_predbat.grid_power, my_predbat.car_charging_power, my_predbat.car_charging_power_configured = saved
    my_predbat.car_energy_reported_load = saved_reported
    return failed


def run_weather_forecast_api_tests(my_predbat, web_interface):
    """The Overview weather card's forecast endpoint trims the forecast and caches it between requests."""
    failed = 0
    print("**** Running Overview weather forecast API tests ****")
    original_args = my_predbat.args.copy()
    original_call_service = my_predbat.call_service_wrapper
    # The test interface has no Home Assistant to ask for the hours that have passed
    my_predbat.ha_interface.get_history_window = lambda *args, **kwargs: None
    calls = []
    hourly_from = 0

    def fake_call_service(service, **kwargs):
        """Answer weather/get_forecasts like Home Assistant, counting the calls."""
        calls.append((service, kwargs))
        if kwargs.get("entity_id") != "weather.card_test":
            return None
        hourly = [{"datetime": f"2026-12-{16 + hour // 24}T{hour % 24:02d}:00:00+00:00", "condition": "rainy", "temperature": 8 + hour, "precipitation": 1.6, "precipitation_probability": 70, "humidity": 90} for hour in range(hourly_from, 200)]
        daily = [{"datetime": f"2026-12-{16 + day}T00:00:00+00:00", "condition": "cloudy", "temperature": 10, "templow": 4, "wind_speed": 20} for day in range(10)]
        return {kwargs["entity_id"]: {"forecast": hourly if kwargs.get("type") == "hourly" else daily}}

    try:
        my_predbat.call_service_wrapper = fake_call_service
        my_predbat.args.pop("predheat", None)
        my_predbat.args["weather"] = "weather.card_test"
        my_predbat.ha_interface.dummy_items["weather.card_test"] = {"state": "rainy", "temperature": 9, "temperature_unit": "°C", "precipitation_unit": "mm"}
        web_interface.weather_forecast_cache = None

        data = json.loads(asyncio.run(web_interface.html_api_weather_forecast(None)).text)
        if len(data.get("hourly", [])) != 168 or len(data.get("daily", [])) != 7:
            print(f"  ERROR: forecast should keep 7 days of hours and 7 days, got {len(data.get('hourly', []))} and {len(data.get('daily', []))}")
            failed += 1
        if data.get("hourly", [{}])[0] != {"datetime": "2026-12-16T00:00:00+00:00", "condition": "rainy", "temperature": 8, "templow": None, "precipitation": 1.6, "precipitation_probability": 70, "cloud_coverage": None}:
            print(f"  ERROR: hourly item not trimmed to the card's fields: {data.get('hourly', [{}])[0]!r}")
            failed += 1
        if data.get("precipitation_unit") != "mm":
            print(f"  ERROR: forecast should carry the weather entity's precipitation unit, got {data.get('precipitation_unit')!r}")
            failed += 1
        if data.get("temperature_unit") != "°C":
            print(f"  ERROR: forecast should carry the weather entity's unit, got {data.get('temperature_unit')!r}")
            failed += 1
        if [call[1].get("type") for call in calls] != ["hourly", "daily"]:
            print(f"  ERROR: expected one hourly and one daily get_forecasts call, got {calls!r}")
            failed += 1

        asyncio.run(web_interface.html_api_weather_forecast(None))
        if len(calls) != 2:
            print("  ERROR: a second request within the cache window should not call Home Assistant again")
            failed += 1

        # A provider that starts at 03:00 leaves today's earlier hours to the recorder, each with the last weather in it
        original_now = my_predbat.now_utc
        history_requests = []

        def fake_history_window(sensor, start, end, **kwargs):
            """Answer the history request like Home Assistant, whose first record is the state at the start."""
            history_requests.append((sensor, kwargs))
            records = [("00:00:00", "cloudy", 5, 90), ("01:10:00", "rainy", 6, 100), ("01:50:00.5", "sunny", 7, 10), ("02:20:00", "unavailable", None, None)]
            return [[{"state": state, "last_updated": f"2026-12-16T{time}+00:00", "attributes": {"temperature": temperature, "cloud_coverage": cloud}} for time, state, temperature, cloud in records]]

        try:
            my_predbat.now_utc = datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc)
            my_predbat.ha_interface.get_history_window = fake_history_window
            web_interface.weather_forecast_cache = None
            hourly_from = 3
            data = json.loads(asyncio.run(web_interface.html_api_weather_forecast(None)).text)
            got = [(item["datetime"][11:13], item["condition"], item["temperature"], item["cloud_coverage"]) for item in data["hourly"][:4]]
            if got != [("00", "cloudy", 5, 90), ("01", "sunny", 7, 10), ("02", "sunny", 7, 10), ("03", "rainy", 11, None)]:
                print(f"  ERROR: today's earlier hours should come from the recorder, got {got!r}")
                failed += 1
            if len(history_requests) != 1 or history_requests[0] != ("weather.card_test", {"significant_changes_only": False}):
                print(f"  ERROR: the history should be asked for once, with every attribute change, got {history_requests!r}")
                failed += 1
            my_predbat.ha_interface.get_history_window = lambda *args, **kwargs: None
            web_interface.weather_forecast_cache = None
            data = json.loads(asyncio.run(web_interface.html_api_weather_forecast(None)).text)
            if data["hourly"][0]["datetime"][11:13] != "03":
                print(f"  ERROR: without a history the forecast should stand alone, got {data['hourly'][0]!r}")
                failed += 1
            # Times without a time zone can't be placed in the day, but must not cost the forecast itself
            naive = {"datetime": "2026-12-16T03:00:00", "condition": "rainy"}
            with patch.object(my_predbat, "call_service_wrapper", new=lambda service, **kwargs: {kwargs["entity_id"]: {"forecast": [naive]}}):
                web_interface.weather_forecast_cache = None
                data = json.loads(asyncio.run(web_interface.html_api_weather_forecast(None)).text)
            if [item["datetime"] for item in data["hourly"]] != ["2026-12-16T03:00:00"]:
                print(f"  ERROR: a forecast without time zones should be returned as it is, got {data['hourly']!r}")
                failed += 1
            web_interface.weather_forecast_cache = None
        finally:
            my_predbat.now_utc = original_now
            hourly_from = 0
            calls.clear()

        # A weather entity with no forecast yet is asked again on the next request rather than cached empty
        my_predbat.args["weather"] = "weather.missing"
        empty = json.loads(asyncio.run(web_interface.html_api_weather_forecast(None)).text)
        asyncio.run(web_interface.html_api_weather_forecast(None))
        if empty.get("hourly") != [] or empty.get("daily") != [] or len(calls) != 4:
            print(f"  ERROR: an empty forecast should be returned and retried, got {empty!r} after {len(calls)} calls")
            failed += 1
    finally:
        my_predbat.call_service_wrapper = original_call_service
        del my_predbat.ha_interface.get_history_window
        my_predbat.args = original_args
        my_predbat.ha_interface.dummy_items.pop("weather.card_test", None)
        web_interface.weather_forecast_cache = None
    return failed


def run_solar_forecast_api_tests(my_predbat, web_interface):
    """The Dashboard's Solar forecast card gets each day from today onwards, with today's forecast split at the present time."""
    failed = 0
    print("**** Running solar forecast API tests ****")
    prefix = "sensor." + my_predbat.prefix
    names = [prefix + "_pv_today", prefix + "_pv_tomorrow", prefix + "_pv_d2"]
    original_args = my_predbat.args.copy()
    original_values = {name: my_predbat.dashboard_values.get(name) for name in names}
    original_clock = (my_predbat.now_utc, my_predbat.pv_today)
    midnight = web_interface.local_tz.localize(datetime(2026, 6, 10))

    def slot(day, hour, minute, power):
        """A published half-hour slot, stamped in UTC as the solar component does."""
        start = (midnight + timedelta(days=day, hours=hour, minutes=minute)).astimezone(timezone.utc).strftime(TIME_FORMAT)
        return {"period_start": start, "pv_estimate": power * 2, "pv_estimate10": power / 2, "pv_estimate90": power * 3, "pv_estimateCL": power}

    def fetch(now):
        """The endpoint's answer at the given time."""
        my_predbat.now_utc = now
        with patch.object(WebInterface, "now_utc_exact", new=now):
            return json.loads(asyncio.run(web_interface.html_api_solar_forecast(None)).text)

    def check(label, actual, expected):
        """Report a value that is not the expected one."""
        if actual != expected:
            print(f"  ERROR: solar forecast {label}: expected {expected!r}, got {actual!r}")
            return 1
        return 0

    try:
        for day, name in enumerate(names):
            slots = [slot(day, 0, 0, 0), slot(day, 0, 30, 0), slot(day, 12, 0, 2), slot(day, 12, 30, 4)]
            my_predbat.dashboard_values[name] = {"state": 3 + day, "attributes": {"total": 6 + day, "total10": 1.5, "total90": 9, "totalCL": 3 + day, "detailedForecast": slots}}
        my_predbat.args["pv_today"] = ["sensor.pv_today"]
        my_predbat.pv_today = {minute: 2.5 - minute / 30 if minute <= 45 else 1.0 for minute in range(2 * 24 * 60)}
        my_predbat.args.pop("ge_cloud_data", None)

        # A quarter of an hour into the second slot: 2 kW for half an hour, then 4 kW for a quarter
        data = fetch(midnight + timedelta(hours=12, minutes=45))
        failed += check("days", [(day["offset"], day["date"], day["totalCL"]) for day in data["days"]], [(0, "2026-06-10", 3), (1, "2026-06-11", 4), (2, "2026-06-12", 5)])
        failed += check("so far", data["days"][0]["so_far"], {"total": 4.0, "total10": 1.0, "total90": 6.0, "totalCL": 2.0})
        failed += check("now", data["days"][0]["now"], {"total": 8, "total10": 2.0, "total90": 12, "totalCL": 4})
        failed += check("split on a later day", "so_far" in data["days"][1], False)
        failed += check("measured", data["measured"], True)

        # 1 kWh by 12:00 and 2.5 kWh by 12:45, so 2 kW on average through the hour so far
        failed += check("hours", [(hour["start"][11:16], hour["forecast"], hour["generated"]) for hour in data["days"][0]["hours"]], [("12:00", 3.0, 2.0)])
        # 0.2 kWh counted between midnight and 12:00 belongs to the first hour shown
        full = my_predbat.pv_today
        my_predbat.pv_today = {minute: value - 0.2 if minute >= 765 else value for minute, value in full.items()}
        failed += check("generation before the first hour", fetch(midnight + timedelta(hours=12, minutes=45))["days"][0]["hours"][0]["generated"], 2.2)
        my_predbat.pv_today = full
        failed += check("generation in an hour just begun", fetch(midnight + timedelta(hours=12, minutes=2))["days"][0]["hours"][0]["generated"], None)
        fetch(midnight + timedelta(hours=12, minutes=45))
        my_predbat.pv_today = {}
        failed += check("generation while a run fetches", fetch(midnight + timedelta(hours=12, minutes=50))["days"][0]["hours"][0]["generated"], 2.0)

        # A forecast that starts part-way through the day can't say what was expected before then, and its first hour isn't the day's
        attributes = my_predbat.dashboard_values[names[0]]["attributes"]
        whole = attributes["detailedForecast"]
        next_day = my_predbat.dashboard_values[names[1]]["attributes"]
        later = next_day["detailedForecast"]
        next_day["detailedForecast"] = [slot(1, 9, 0, 1), slot(1, 9, 30, 1)] + later
        my_predbat.pv_today = {minute: value - 0.2 if minute >= 765 else value for minute, value in full.items()}
        for name, slots in (("missing", whole[2:]), ("zero", whole)):
            attributes["detailedForecast"] = slots
            day = fetch(midnight + timedelta(hours=12, minutes=45))["days"][0]
            failed += check(f"expected with the morning's forecast {name}", ("so_far" in day, day["now"]["totalCL"]), (False, 4))
            failed += check(f"first hour with the morning's forecast {name}", day["hours"][0]["generated"], 2.0)
        attributes["detailedForecast"] = whole[:2]
        failed += check("expected when first fetched after dark", "so_far" in fetch(midnight + timedelta(hours=22))["days"][0], False)
        attributes["detailedForecast"] = whole[2:]
        for name, others in (("sunless", {names[1]: {"attributes": {**next_day, "detailedForecast": [slot(1, 12, 0, 0)]}}}), ("missing", {})):
            published = my_predbat.dashboard_values
            my_predbat.dashboard_values = {names[0]: published[names[0]], **others}
            day = fetch(midnight + timedelta(hours=12, minutes=45))["days"][0]
            my_predbat.dashboard_values = published
            failed += check(f"expected with the next day {name}", ("so_far" in day, day["hours"][0]["generated"]), (False, 2.0))
        # One whose sun is up at the same time as the next day's misses nothing, though it lists no slots before then
        next_day["detailedForecast"] = later
        attributes["detailedForecast"] = whole[2:]
        failed += check("expected from sunrise", fetch(midnight + timedelta(hours=12, minutes=45))["days"][0]["so_far"]["totalCL"], 2.0)
        attributes["detailedForecast"] = whole
        my_predbat.pv_today = full

        # The slots are rounded, so by the end of the day they can add up to more than its total
        my_predbat.dashboard_values[names[0]]["attributes"]["total90"] = 8.99
        failed += check("expected by the end of the day", fetch(midnight + timedelta(hours=23))["days"][0]["so_far"]["total90"], 8.99)

        # Just after midnight the entities still hold the days they were published for
        data = fetch(midnight + timedelta(days=1, minutes=1))
        failed += check("days after midnight", [(day["offset"], day["totalCL"]) for day in data["days"]], [(0, 4), (1, 5)])
        failed += check("now at night", data["days"][0]["now"]["totalCL"], 0)

        my_predbat.args.pop("pv_today")
        failed += check("measured without a sensor", fetch(midnight)["measured"], False)
        for name in names:
            my_predbat.dashboard_values.pop(name)
        failed += check("days without a forecast", fetch(midnight)["days"], [])
    finally:
        my_predbat.now_utc, my_predbat.pv_today = original_clock
        my_predbat.args = original_args
        for name, value in original_values.items():
            my_predbat.dashboard_values.pop(name, None)
            if value is not None:
                my_predbat.dashboard_values[name] = value
    return failed


def run_overview_api_tests(my_predbat, web_interface):
    """Check the live API adds complete optional Overview data without changing flow values."""
    failed = 0
    print("**** Running Overview API tests ****")
    original_args = my_predbat.args.copy()
    original_predheat = my_predbat.predheat
    original_num_cars = my_predbat.num_cars
    original_manual_api = my_predbat.manual_api[:]
    original_charging_state = my_predbat.car_charging_now_state
    original_values = {
        name: getattr(my_predbat, name) for name in ("load_minutes_now", "pv_today_now", "import_today_now", "export_today_now", "cost_today_sofar", "power_flow_updated_at", "car_charging_energy", "local_tz", "now_utc", "midnight_utc", "minutes_now")
    }
    added_entities = [
        "weather.forecast_home",
        "weather.overview_test",
        "weather.predheat_test",
        "zone.home",
        "sensor.predbat_pv_today",
        "sensor.configured_pv_forecast_today",
        "sensor.car_status",
        "sensor.car_soc",
        "sensor.car_energy",
        "sensor.car_status_2",
        "sensor.car_soc_2",
        "sensor.car_now",
        "sensor.car_now_2",
        "sensor.ashp_power",
        "sensor.ashp_status",
        "sensor.ashp_energy",
        "sensor.internal_temperature",
        "sensor.cylinder",
        "sensor.cylinder_f",
        "water_heater.tank",
    ]
    original_entities = {name: my_predbat.ha_interface.dummy_items.get(name) for name in added_entities}

    try:
        my_predbat.args.pop("predheat", None)
        my_predbat.args.update(
            {
                "weather": "weather.overview_test",
                "pv_forecast_today": "sensor.configured_pv_forecast_today",
                "car_charging_planned": ["sensor.car_status"],
                "car_charging_soc": ["sensor.car_soc"],
                "car_charging_energy": "sensor.car_energy",
                "ashp_enable": True,
                "ashp_power": "sensor.ashp_power",
                "ashp_status": "sensor.ashp_status",
                "internal_temperature": "sensor.internal_temperature",
                "hot_water_temperature": "sensor.cylinder",
                "heat_energy": "sensor.ashp_energy",
            }
        )
        my_predbat.ha_interface.dummy_items.update(
            {
                "weather.forecast_home": {"state": "cloudy", "temperature": 12.0, "temperature_unit": "C"},
                "weather.overview_test": {"state": "sunny", "temperature": 17.5, "temperature_unit": "C", "cloud_coverage": 40, "wind_speed": 12.5, "wind_speed_unit": "mph", "wind_bearing": 225},
                "zone.home": {"state": "0", "latitude": 51.4778, "longitude": -0.0015},
                "sensor.predbat_pv_today": {"state": 12.12, "unit_of_measurement": "kWh"},
                "sensor.configured_pv_forecast_today": {"state": 7.95, "unit_of_measurement": "kWh"},
                "sensor.car_status": {"state": "EV Connected"},
                "sensor.car_soc": {"state": 68, "unit_of_measurement": "%"},
                "sensor.car_energy": {"state": 4.2, "unit_of_measurement": "kWh"},
                "sensor.ashp_power": {"state": 1.25, "unit_of_measurement": "kW"},
                "sensor.ashp_status": {"state": "heating"},
                "sensor.ashp_energy": {"state": 5.6, "unit_of_measurement": "kWh"},
                "sensor.internal_temperature": {"state": 20.4, "unit_of_measurement": "°C"},
                "sensor.cylinder": {"state": 48.5, "unit_of_measurement": "°C"},
                "sensor.cylinder_f": {"state": 122, "unit_of_measurement": "°F"},
            }
        )
        my_predbat.load_minutes_now = 10.1
        # The card shows kWh since midnight from the scaled history (backwards minutes, 0 = now), not the sensor's raw state
        # Earlier today reads 8.0 and before midnight 6.25, so only reading back to midnight gives 4.25
        day_start = web_interface.minutes_since_day_start()
        my_predbat.car_charging_energy = {minute: 10.5 if minute == 0 else (6.25 if minute >= day_start else 8.0) for minute in range(2 * 24 * 60)}
        my_predbat.pv_today_now = 6.2
        my_predbat.import_today_now = 3.3
        my_predbat.export_today_now = 1.4
        my_predbat.cost_today_sofar = 87.5

        my_predbat.power_flow_updated_at = None
        if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text).get("updated_at") is not None:
            print("  ERROR: power-flow data without a completed refresh should have no timestamp")
            failed += 1
        my_predbat.power_flow_updated_at = 1792663200.0

        my_predbat.currency_code = "EUR"
        response = asyncio.run(web_interface.html_api_power_flow(None))
        my_predbat.currency_code = None
        data = json.loads(response.text)
        if data.get("currency_code") != "EUR":
            print("  ERROR: power-flow data should carry the ISO currency code")
            failed += 1
        repeated_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if data.get("updated_at") != 1792663200.0 or repeated_data.get("updated_at") != data.get("updated_at"):
            print("  ERROR: API requests must retain the timestamp of the last completed power refresh")
            failed += 1
        if data.get("weather") != {"state": "sunny", "temperature": 17.5, "temperature_unit": "C", "cloud_coverage": 40.0, "wind_speed": 12.5, "wind_speed_unit": "mph", "wind_bearing": 225.0}:
            print("  ERROR: weather data was not returned from the standalone Overview weather setting: " f"{data.get('weather')!r}, configured={web_interface.get_arg('weather', default=None, indirect=False)!r}")
            failed += 1
        if data.get("location") != {"latitude": 51.5, "longitude": -0.0}:
            print(f"  ERROR: home location should be rounded to one decimal place: {data.get('location')!r}")
            failed += 1
        original_carbon = (my_predbat.carbon_enable, my_predbat.carbon_intensity, my_predbat.carbon_forecast_ready)
        try:
            my_predbat.carbon_enable, my_predbat.carbon_forecast_ready = True, False
            if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text).get("carbon_available") is not False:
                print("  ERROR: carbon enabled with no forecast should report carbon_available false")
                failed += 1
            # Mid-fetch the forecast dict is emptied, but the last completed fetch had one
            my_predbat.carbon_intensity, my_predbat.carbon_forecast_ready = {}, True
            if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text).get("carbon_available") is not True:
                print("  ERROR: carbon enabled with a forecast should report carbon_available true, even while a fetch has emptied carbon_intensity")
                failed += 1
            my_predbat.carbon_enable = False
            if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text).get("carbon_available") is not None:
                print("  ERROR: carbon disabled should report carbon_available null")
                failed += 1
        finally:
            my_predbat.carbon_enable, my_predbat.carbon_intensity, my_predbat.carbon_forecast_ready = original_carbon
        if data.get("pv_forecast_today") != 12.12:
            print("  ERROR: today's published PV forecast did not take precedence")
            failed += 1
        my_predbat.args.pop("pv_forecast_today")
        sensor_only_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if sensor_only_data.get("pv_forecast_today") != 12.12:
            print("  ERROR: today's published PV forecast was not returned without a configured sensor")
            failed += 1
        my_predbat.args["pv_forecast_today"] = "sensor.configured_pv_forecast_today"
        my_predbat.ha_interface.dummy_items["sensor.predbat_pv_today"]["state"] = "unavailable"
        fallback_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if fallback_data.get("pv_forecast_today") != 7.95:
            print("  ERROR: today's configured PV forecast was not used when the published value was unavailable")
            failed += 1
        if data.get("car", {}).get("status") != "EV Connected" or data.get("car", {}).get("soc") != 68 or data.get("car", {}).get("energy_today") != 4.25:
            print("  ERROR: EV status, state of charge or today's energy was not returned")
            failed += 1
        # On a clock-change day minutes_now is an hour off the real minutes since midnight, which the history is keyed by (GH#5760)
        saved_clock = {name: getattr(my_predbat, name) for name in ("car_charging_energy", "local_tz", "now_utc", "midnight_utc", "minutes_now")}
        for label, wall, real_minutes, minutes_now in CHANGE_DAYS:
            now = _london(wall)
            my_predbat.local_tz = LONDON
            my_predbat.now_utc = now
            my_predbat.midnight_utc = now.replace(hour=0, minute=0, second=0, microsecond=0)
            my_predbat.minutes_now = minutes_now
            my_predbat.car_charging_energy = _cumulative_back()
            change_energy = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["energy_today"]
            if change_energy is None or abs(change_energy - real_minutes * PER_MINUTE) > 0.001:
                print(f"  ERROR: {label} clock-change EV energy today should be {real_minutes * PER_MINUTE} kWh, got {change_energy!r}")
                failed += 1
        for name, value in saved_clock.items():
            setattr(my_predbat, name, value)
        # A raw reading in Wh, or a lifetime counter, no longer leaks onto the card
        my_predbat.ha_interface.dummy_items["sensor.car_energy"] = {"state": 4200, "unit_of_measurement": "Wh"}
        raw_wh_energy = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["energy_today"]
        my_predbat.ha_interface.dummy_items["sensor.car_energy"] = {"state": 4.2, "unit_of_measurement": "kWh"}
        if raw_wh_energy != 4.25:
            print(f"  ERROR: EV energy today should come from the kWh history, not the raw Wh state: {raw_wh_energy!r}")
            failed += 1
        my_predbat.num_cars = 2
        my_predbat.args.update({"car_charging_status": ["sensor.car_status", "sensor.car_status_2"], "car_charging_soc": ["sensor.car_soc", "sensor.car_soc_2"], "car_charging_now": ["sensor.car_now", "sensor.car_now_2"]})
        my_predbat.ha_interface.dummy_items.update({"sensor.car_status_2": {"state": "unplugged"}, "sensor.car_soc_2": {"state": 42, "unit_of_measurement": "%"}, "sensor.car_now": {"state": "off"}, "sensor.car_now_2": {"state": "on"}})
        # Per-car charging comes from the fetch cycle's reading, not a fresh read per poll
        my_predbat.car_charging_now_state = [False, True]
        cars_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]
        if cars_data["cars"] != [{"name": None, "status": "EV Connected", "soc": 68, "charging": False, "plugged": None}, {"name": None, "status": "unplugged", "soc": 42, "charging": True, "plugged": None}] or cars_data["energy_today"] != 4.25:
            print(f"  ERROR: per-car readings or shared energy were incorrect: {cars_data!r}")
            failed += 1
        # Only a car_charging_plugged sensor says whether a car is plugged in; without a reading it is unknown, not unplugged
        my_predbat.args["car_charging_plugged"] = ["binary_sensor.car_plugged", "binary_sensor.car_plugged_2"]
        for states, wanted in ((("on", "off"), [True, False]), (("unavailable", "on"), [None, True])):
            my_predbat.ha_interface.dummy_items.update({"binary_sensor.car_plugged": {"state": states[0]}, "binary_sensor.car_plugged_2": {"state": states[1]}})
            plugged = [car["plugged"] for car in json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]]
            if plugged != wanted:
                print(f"  ERROR: plug sensors reading {states} should give {wanted}, got {plugged}")
                failed += 1
        my_predbat.args.pop("car_charging_plugged")
        my_predbat.ha_interface.dummy_items.pop("sensor.car_soc")
        missing_first = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["soc"] for car in missing_first] != [None, 42]:
            print(f"  ERROR: missing first car SOC shifted another car's reading: {missing_first!r}")
            failed += 1
        my_predbat.ha_interface.dummy_items["sensor.car_soc"] = {"state": 68, "unit_of_measurement": "%"}
        my_predbat.ha_interface.dummy_items.pop("sensor.car_status")
        my_predbat.args["car_charging_planned"] = [False, True]
        missing_status = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["status"] for car in missing_status] != ["Not planned", "unplugged"]:
            print(f"  ERROR: missing first status shifted another car's status: {missing_status!r}")
            failed += 1
        # A status sensor reading off is shown as it reads; a planned reading uses car_charging_planned_response
        my_predbat.ha_interface.dummy_items["sensor.car_status"] = {"state": "off"}
        my_predbat.args["car_charging_status"] = ["sensor.car_status"]
        my_predbat.args["car_charging_planned"] = [True, "yes"]
        mixed_status = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["status"] for car in mixed_status] != ["off", "Planned"]:
            print(f"  ERROR: status sensor or car_charging_planned response was mislabelled: {mixed_status!r}")
            failed += 1
        my_predbat.args["car_charging_status"] = ["sensor.car_status", "sensor.car_status_2"]
        my_predbat.ha_interface.dummy_items["sensor.car_status"] = {"state": "EV Connected"}
        my_predbat.args["car_charging_planned"] = ["sensor.car_status"]
        my_predbat.car_charging_now_state = [False, None]
        if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"][1]["charging"] is not None:
            print("  ERROR: unknown per-car charging state should remain unknown")
            failed += 1
        # Losses need load, grid and battery sensors: one not set up, or disabled as its pattern matched nothing, reads 0
        power_args = {"load_power": ["sensor.load"], "grid_power": ["sensor.grid", 0], "battery_power": "sensor.battery"}
        saved_power_args = {name: my_predbat.args.get(name) for name in power_args}
        for changed, expected in (({}, True), ({"load_power": None}, False), ({"grid_power": None}, False), ({"grid_power": [None]}, False), ({"battery_power": None}, False)):
            my_predbat.args.update(power_args | changed)
            available = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text).get("losses_available")
            if available is not expected:
                print(f"  ERROR: losses_available with {changed} should be {expected}, got {available!r}")
                failed += 1
        for name, value in saved_power_args.items():
            if value is None:
                my_predbat.args.pop(name, None)
            else:
                my_predbat.args[name] = value
        my_predbat.car_charging_now_state = [False]
        if json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"][1]["charging"] is not None:
            print("  ERROR: a car the fetch cycle has not read yet should have no charging state")
            failed += 1
        my_predbat.car_charging_now_state = [False, True]
        my_predbat.ha_interface.dummy_items["sensor.car_soc_2"]["state"] = "unavailable"
        my_predbat.ha_interface.dummy_items["sensor.car_status_2"]["state"] = "unavailable"
        missing_car = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"][1]
        if missing_car != {"name": None, "status": None, "soc": None, "charging": True, "plugged": None}:
            print(f"  ERROR: unavailable readings must not be assigned to the second car: {missing_car!r}")
            failed += 1
        my_predbat.num_cars = 3
        my_predbat.args["car_names"] = ["Family car", "  ", "EV 3.5"]
        named_cars = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["name"] for car in named_cars] != ["Family car", None, "EV 3.5"]:
            print(f"  ERROR: car names or unnamed fallback were not returned correctly: {named_cars!r}")
            failed += 1
        my_predbat.args["car_names"] = ["Family car"]
        named_cars = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["name"] for car in named_cars] != ["Family car", None, None]:
            print(f"  ERROR: omitted names should retain their car positions: {named_cars!r}")
            failed += 1
        # The web server can poll before the first fetch_config_options() has set the response lists
        # A shallow copy, so no second PredBat (log file, apps.yaml) is built; reset() replaces state rather than mutating it
        fresh_predbat = copy.copy(my_predbat)
        for name in ("car_charging_planned_response", "car_charging_now_response", "car_charging_now_state"):
            fresh_predbat.__dict__.pop(name, None)
        fresh_predbat.reset()
        if fresh_predbat.car_charging_now_value("on") is not True or "yes" not in fresh_predbat.car_charging_planned_response or fresh_predbat.car_charging_now_state != []:
            print("  ERROR: car charging response lists must have defaults before the first fetch")
            failed += 1
        my_predbat.manual_api.append("car_charging_soc(2)=37")
        overridden_cars = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if overridden_cars[2]["soc"] != 37:
            print(f"  ERROR: car SOC override without a sensor was not shown: {overridden_cars!r}")
            failed += 1
        # Overrides are read once per request, without get_arg's per-read override note, for car 0 too
        my_predbat.manual_api.append("car_charging_soc=55")
        logged = []
        original_log = my_predbat.log
        my_predbat.log = lambda message, *args, **kwargs: logged.append(str(message))
        try:
            asyncio.run(web_interface.html_api_power_flow(None))
        finally:
            my_predbat.log = original_log
        if any("API Overridden" in line for line in logged):
            print(f"  ERROR: polling the power flow logged override notes: {logged!r}")
            failed += 1
        override_soc = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]
        if override_soc["soc"] != 55 or override_soc["cars"][0]["soc"] != 55:
            print(f"  ERROR: car 0 SOC override was not shown: {override_soc!r}")
            failed += 1
        my_predbat.manual_api.remove("car_charging_soc=55")
        # A car whose SOC Predbat tracks shows the tracked level the plan uses, not the sensor
        original_tracking = {name: getattr(my_predbat, name, None) for name in ("car_charging_manual_soc", "car_charging_soc", "car_charging_battery_size")}
        my_predbat.car_charging_manual_soc = [False, True, False]
        my_predbat.car_charging_soc = [0.0, 30.0, 0.0]
        my_predbat.car_charging_battery_size = [100.0, 60.0, 100.0]
        tracked_soc = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"][1]["soc"]
        for name, value in original_tracking.items():
            setattr(my_predbat, name, value)
        if tracked_soc != 50:
            print(f"  ERROR: tracked car SOC was not shown: {tracked_soc!r}")
            failed += 1
        # A {..} in a name is text, not a template, and must not shift later names
        my_predbat.args["car_names"] = ["Van {old}", "", "Tesla"]
        braced_cars = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["cars"]
        if [car["name"] for car in braced_cars] != ["Van {old}", None, "Tesla"]:
            print(f"  ERROR: car names with braces moved to other cars: {braced_cars!r}")
            failed += 1
        # A configured but missing status entity falls back to car_charging_planned for the single-car status
        my_predbat.args["car_charging_status"] = ["sensor.car_status_missing"]
        my_predbat.args["car_charging_planned"] = ["sensor.car_now_2"]
        fallback_status = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)["car"]["status"]
        if fallback_status != "Planned":
            print(f"  ERROR: missing status entity did not fall back to car_charging_planned: {fallback_status!r}")
            failed += 1
        if data.get("ashp") != {"power": 1250.0, "status": "heating", "energy_today": 5.6, "internal_temperature": 20.4, "hot_water_temperature": 48.5}:
            print("  ERROR: the complete ASHP configuration was not returned with converted power and indoor temperature")
            failed += 1
        if data.get("totals") != {"load_today": 10.1, "pv_today": 6.2, "import_today": 3.3, "export_today": 1.4, "cost_today": 87.5}:
            print("  ERROR: daily Overview totals did not match Predbat's current totals")
            failed += 1

        my_predbat.args.pop("ashp_status")
        partial_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if partial_data.get("ashp") != {"power": 1250.0, "status": None, "energy_today": 5.6, "internal_temperature": 20.4, "hot_water_temperature": 48.5}:
            print("  ERROR: enabled ASHP should retain available values when an optional entity is missing")
            failed += 1

        my_predbat.args.pop("ashp_enable")
        my_predbat.args.pop("weather")
        my_predbat.args.pop("heat_energy")
        my_predbat.args["predheat"] = {
            "mode": "pump",
            "weather": "weather.predheat_test",
            "heating_energy": "sensor.ashp_energy",
            "hot_water_temperature": "sensor.cylinder_f",
        }
        my_predbat.predheat = SimpleNamespace(heat_energy_today=3.25, internal_temperature={0: 19.7})
        my_predbat.ha_interface.dummy_items["weather.predheat_test"] = {"state": "rainy", "temperature": 9.5, "temperature_unit": "C"}

        predheat_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if predheat_data.get("weather") != {"state": "rainy", "temperature": 9.5, "temperature_unit": "C", "cloud_coverage": None, "wind_speed": None, "wind_speed_unit": None, "wind_bearing": None}:
            print("  ERROR: Overview did not reuse the PredHeat weather entity")
            failed += 1
        if predheat_data.get("ashp") != {"power": 1250.0, "status": None, "energy_today": 3.25, "internal_temperature": 19.7, "hot_water_temperature": 50.0}:
            print("  ERROR: pump-mode PredHeat should enable ASHP and provide its calculated daily energy and indoor temperature")
            failed += 1

        # With no unit of its own, such as a water heater's, it is in Home Assistant's unit, which the weather entity reports
        my_predbat.ha_interface.dummy_items["water_heater.tank"] = {"state": "eco", "current_temperature": 122}
        for system_unit, wanted in (("°F", 50.0), ("°C", 122.0)):
            my_predbat.ha_interface.dummy_items["weather.predheat_test"]["temperature_unit"] = system_unit
            if web_interface.read_temperature("water_heater.tank$current_temperature", "°C") != wanted:
                print(f"  ERROR: a temperature with no unit should be read as {system_unit}")
                failed += 1
        if web_interface.read_temperature("water_heater.gone", "°C") is not None or web_interface.read_temperature(45, "°C") is not None:
            print("  ERROR: a missing or fixed temperature should not be shown")
            failed += 1

        my_predbat.args["ashp_enable"] = False
        disabled_data = json.loads(asyncio.run(web_interface.html_api_power_flow(None)).text)
        if disabled_data.get("ashp") is not None:
            print("  ERROR: ASHP should be hidden when it is disabled")
            failed += 1
    finally:
        my_predbat.args = original_args
        my_predbat.predheat = original_predheat
        my_predbat.num_cars = original_num_cars
        my_predbat.manual_api = original_manual_api
        my_predbat.car_charging_now_state = original_charging_state
        for name, value in original_values.items():
            setattr(my_predbat, name, value)
        for entity_id, value in original_entities.items():
            if value is None:
                my_predbat.ha_interface.dummy_items.pop(entity_id, None)
            else:
                my_predbat.ha_interface.dummy_items[entity_id] = value

    for name in ("car_charging_energy", "car_charging_status", "car_charging_soc", "weather", "ashp_enable", "ashp_power", "ashp_status", "internal_temperature", "hot_water_temperature", "heat_energy", "ashp_energy_today"):
        if name not in APPS_SCHEMA:
            print(f"  ERROR: {name} is missing from APPS_SCHEMA")
            failed += 1

    schema_properties = build_apps_json_schema()["$defs"]["predbatApp"]["properties"]
    generic_description_starts = ("Predbat setting for ", "Enable or disable ", "Home Assistant entity or entities used for ")
    for name, property_schema in schema_properties.items():
        description = property_schema.get("description", "")
        if len(description) < 24 or description.startswith(generic_description_starts):
            print(f"  ERROR: {name} has an unhelpful apps.yaml schema description: {description!r}")
            failed += 1

    for name in ("car_charging_energy", "car_charging_status", "car_charging_soc", "weather", "ashp_power", "ashp_status", "internal_temperature", "hot_water_temperature", "heat_energy", "ashp_energy_today"):
        encoded = json.dumps(schema_properties[name])
        if '"x-ha-entity": true' not in encoded:
            print(f"  ERROR: {name} is not marked for Home Assistant entity autocomplete")
            failed += 1

    predheat_properties = schema_properties["predheat"].get("properties", {})
    for name in ("weather", "heating_energy"):
        if not predheat_properties.get(name, {}).get("x-ha-entity"):
            print(f"  ERROR: predheat.{name} is not marked for Home Assistant entity autocomplete")
            failed += 1

    print("**** Overview API tests completed ****")
    return failed


def run_web_power_flow_tests(my_predbat):
    """Car charging power input, published sensor and its arm of the power flow diagram."""
    failed = 0
    print("**** Running web power flow car charging tests ****")

    original_args = my_predbat.args.copy()
    original_load_power = my_predbat.load_power
    # The diagram branches on whether the charger sits inside the house CT clamp, and this PredBat
    # instance is shared with the other test modules, so pin the switch rather than inherit it
    original_car_energy_reported_load = my_predbat.car_energy_reported_load
    my_predbat.car_energy_reported_load = True
    web = make_web(my_predbat)

    # -------------------------------------------------------------------------
    print("Test: car_charging_power is a known apps.yaml key")
    if "car_charging_power" not in APPS_SCHEMA:
        print("  ERROR: car_charging_power missing from APPS_SCHEMA, apps.yaml validation would reject it")
        failed += 1
    # Declared so the apps.yaml editor's schema and the chat config tool check its shape (#6587)
    from chat_tools import validate_apps_schema_type

    # A typo of true (cspell:disable-next-line)
    for value, valid in ((True, True), ([True, False], True), ("ture", False), ({"a": 1}, False)):
        problem = validate_apps_schema_type("car_charging_power_invert", value)
        if (problem is None) != valid:
            print("  ERROR: car_charging_power_invert {!r} should be {}, got {}".format(value, "accepted" if valid else "rejected", problem))
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: no car_charging_power configured leaves the reading at zero and unconfigured")
    my_predbat.args.pop("car_charging_power", None)
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 0:
        print(f"  ERROR: expected 0 W with nothing configured, got {my_predbat.car_charging_power}")
        failed += 1
    if my_predbat.car_charging_power_configured:
        print("  ERROR: car_charging_power_configured should be False when the key is not set")
        failed += 1

    # -------------------------------------------------------------------------
    # The apps.yaml templates ship car_charging_power as a regular expression matching the
    # common chargers. auto_config(final=True) deletes it when nothing matches, but until then
    # the literal "re:" string is still sitting in args - and a household with no car charger
    # must not get a Car node drawn from it
    print("Test: an unmatched regular expression default counts as not configured")
    my_predbat.args["car_charging_power"] = "re:(sensor.myenergi_zappi_[0-9a-z]+_internal_load_ct1|sensor.wallbox_portal_charging_power)"
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power_configured:
        print("  ERROR: an unresolved 're:' expression should not count as a configured charger")
        failed += 1
    if my_predbat.car_charging_power != 0:
        print(f"  ERROR: expected 0 W from an unresolved 're:' expression, got {my_predbat.car_charging_power}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: a single car_charging_power sensor is read")
    set_power_sensor(my_predbat, "sensor.car_charger_power", 3200)
    my_predbat.args["car_charging_power"] = "sensor.car_charger_power"
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 3200:
        print(f"  ERROR: expected 3200 W from the configured sensor, got {my_predbat.car_charging_power}")
        failed += 1
    if not my_predbat.car_charging_power_configured:
        print("  ERROR: car_charging_power_configured should be True once the key is set")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: multiple chargers are summed")
    set_power_sensor(my_predbat, "sensor.car_charger_power_2", 1500)
    my_predbat.args["car_charging_power"] = ["sensor.car_charger_power", "sensor.car_charger_power_2"]
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 4700:
        print(f"  ERROR: expected 3200 + 1500 = 4700 W summed over both chargers, got {my_predbat.car_charging_power}")
        failed += 1

    # -------------------------------------------------------------------------
    # auto_config() replaces a list entry whose regular expression found nothing with None,
    # leaving holes in the middle of the list rather than shortening it
    print("Test: a hole in the sensor list does not hide the chargers after it")
    my_predbat.args["car_charging_power"] = [None, "sensor.car_charger_power_2"]
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 1500:
        print(f"  ERROR: expected the second charger's 1500 W to still be read past the hole, got {my_predbat.car_charging_power}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: kW sensors are converted to W")
    my_predbat.ha_interface.dummy_items["sensor.car_charger_power_kw"] = {"state": 7.2, "unit_of_measurement": "kW"}
    my_predbat.args["car_charging_power"] = "sensor.car_charger_power_kw"
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 7200:
        print(f"  ERROR: expected 7.2 kW to be read as 7200 W, got {my_predbat.car_charging_power}")
        failed += 1

    # -------------------------------------------------------------------------
    # #6587: a charger sensor using the battery sign convention (negative while charging) made
    # the new power flow card show the car as idle, the Overview card show its magnitude and the
    # House figure grow by it. Predbat's convention is positive while charging, so a negative
    # reading is clamped at zero, once for every consumer, and warned about once per incident.
    print("Test: a negative car charging power is clamped to zero and warned about once")
    logged = []
    original_log = my_predbat.log
    my_predbat.log = lambda message, *args, **kwargs: logged.append(message)
    try:
        my_predbat.car_charging_power_negative_warned = set()
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": -6.68, "unit_of_measurement": "kW"}
        my_predbat.args["car_charging_power"] = "sensor.car_charger_negative"
        my_predbat.update_car_charging_power()
        warnings = [message for message in logged if message.startswith("Warn: car_charging_power reads negative")]
        if my_predbat.car_charging_power != 0:
            print(f"  ERROR: expected a negative reading to be clamped to 0 W, got {my_predbat.car_charging_power}")
            failed += 1
        if not my_predbat.car_charging_power_configured:
            print("  ERROR: a wrongly-signed charger is still a configured charger")
            failed += 1
        if len(warnings) != 1 or "sensor.car_charger_negative (reads -6680 W, car_charging_power_invert is false)" not in warnings[0]:
            print(f"  ERROR: expected one warning naming the sensor and its reading, got {warnings}")
            failed += 1

        logged.clear()
        my_predbat.update_car_charging_power()
        if any(message.startswith("Warn: car_charging_power reads negative") for message in logged):
            print("  ERROR: the warning should not repeat every cycle while the sensor stays negative")
            failed += 1

        print("Test: a negative charger does not cancel out a positive one")
        my_predbat.args["car_charging_power"] = ["sensor.car_charger_power", "sensor.car_charger_negative"]
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 3200:
            print(f"  ERROR: expected the positive charger's 3200 W alone, got {my_predbat.car_charging_power}")
            failed += 1

        print("Test: a second negative charger is reported while the first is still flagged")
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative_2"] = {"state": -3000, "unit_of_measurement": "W"}
        logged.clear()
        my_predbat.args["car_charging_power"] = ["sensor.car_charger_negative", "sensor.car_charger_negative_2"]
        my_predbat.update_car_charging_power()
        warnings = [message for message in logged if message.startswith("Warn: car_charging_power reads negative")]
        if len(warnings) != 1 or "sensor.car_charger_negative_2" not in warnings[0] or "sensor.car_charger_negative (" in warnings[0]:
            print(f"  ERROR: expected one warning naming only the newly negative charger, got {warnings}")
            failed += 1

        # A wrongly-signed sensor reads 0 between charges, so an idle reading must not re-arm the
        # warning or it would come back at every charging session for the same unfixed sensor
        print("Test: an idle reading does not re-arm the warning")
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": 0, "unit_of_measurement": "kW"}
        my_predbat.args["car_charging_power"] = "sensor.car_charger_negative"
        my_predbat.update_car_charging_power()
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": -6.68, "unit_of_measurement": "kW"}
        logged.clear()
        my_predbat.update_car_charging_power()
        if any(message.startswith("Warn: car_charging_power reads negative") for message in logged):
            print("  ERROR: an idle 0 W reading should not re-arm the warning for an unfixed sensor")
            failed += 1

        print("Test: a positive charging reading re-arms the warning for that sensor")
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": 6.68, "unit_of_measurement": "kW"}
        my_predbat.update_car_charging_power()
        if "sensor.car_charger_negative" in my_predbat.car_charging_power_negative_warned:
            print("  ERROR: a positive charging reading shows the sensor is fixed, so its warning should re-arm")
            failed += 1
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": -6.68, "unit_of_measurement": "kW"}
        logged.clear()
        my_predbat.update_car_charging_power()
        if not any(message.startswith("Warn: car_charging_power reads negative") for message in logged):
            print("  ERROR: a charger that goes negative again after being fixed should be warned about again")
            failed += 1

        print("Test: a small negative reading within the noise floor is clamped without a warning")
        my_predbat.car_charging_power_negative_warned = set()
        logged.clear()
        set_power_sensor(my_predbat, "sensor.car_charger_noise", -5)
        my_predbat.args["car_charging_power"] = "sensor.car_charger_noise"
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 0:
            print(f"  ERROR: expected -5 W to be clamped to 0 W, got {my_predbat.car_charging_power}")
            failed += 1
        if any(message.startswith("Warn: car_charging_power reads negative") for message in logged):
            print("  ERROR: a reading within the noise floor should not be warned about")
            failed += 1

        # #6587: car_charging_power_invert flips a sensor that reads negative while charging, as
        # battery_power_invert and grid_power_invert do for the inverter sensors
        print("Test: car_charging_power_invert flips a negative charger to positive without a warning")
        my_predbat.car_charging_power_negative_warned = set()
        logged.clear()
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative"] = {"state": -6.68, "unit_of_measurement": "kW"}
        my_predbat.args["car_charging_power"] = "sensor.car_charger_negative"
        my_predbat.args["car_charging_power_invert"] = True
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 6680:
            print(f"  ERROR: expected the inverted reading to be 6680 W, got {my_predbat.car_charging_power}")
            failed += 1
        if any(message.startswith("Warn: car_charging_power reads negative") for message in logged):
            print("  ERROR: an inverted charger reading positive should not be warned about")
            failed += 1

        print("Test: car_charging_power_invert as a list applies to each charger by its position")
        # The None is a regular expression auto_config() found nothing for; the entry after it must
        # still be read with its own invert setting, not its neighbour's
        my_predbat.args["car_charging_power"] = ["sensor.car_charger_power", None, "sensor.car_charger_negative"]
        my_predbat.args["car_charging_power_invert"] = [False, False, True]
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 3200 + 6680:
            print(f"  ERROR: expected 3200 W plus the inverted 6680 W, got {my_predbat.car_charging_power}")
            failed += 1

        print("Test: a single invert value applies to every charger without a per-cycle warning")
        logged.clear()
        my_predbat.ha_interface.dummy_items["sensor.car_charger_negative_2"] = {"state": -3000, "unit_of_measurement": "W"}
        my_predbat.args["car_charging_power"] = ["sensor.car_charger_negative", "sensor.car_charger_negative_2"]
        my_predbat.args["car_charging_power_invert"] = True
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 6680 + 3000 or any(message.startswith("Warn") for message in logged):
            print(f"  ERROR: expected both chargers inverted (9680 W) and no warnings, got {my_predbat.car_charging_power} and {logged}")
            failed += 1

        print("Test: an invert list shorter than the sensor list leaves the rest as read, without a per-cycle warning")
        logged.clear()
        my_predbat.args["car_charging_power"] = ["sensor.car_charger_negative", "sensor.car_charger_power"]
        my_predbat.args["car_charging_power_invert"] = [True]
        my_predbat.update_car_charging_power()
        if my_predbat.car_charging_power != 6680 + 3200 or any(message.startswith("Warn") for message in logged):
            print(f"  ERROR: expected 6680 W inverted plus 3200 W as read and no warnings, got {my_predbat.car_charging_power} and {logged}")
            failed += 1

        print("Test: the negative warning shows the sensor's own reading and the invert setting")
        my_predbat.car_charging_power_negative_warned = set()
        logged.clear()
        my_predbat.args["car_charging_power"] = "sensor.car_charger_power"
        my_predbat.args["car_charging_power_invert"] = True
        my_predbat.update_car_charging_power()
        warnings = [message for message in logged if message.startswith("Warn: car_charging_power reads negative")]
        if my_predbat.car_charging_power != 0 or len(warnings) != 1 or "sensor.car_charger_power (reads 3200 W, car_charging_power_invert is true)" not in warnings[0]:
            print(f"  ERROR: expected 0 W and one warning with the raw reading and the invert setting, got {my_predbat.car_charging_power} and {warnings}")
            failed += 1
    finally:
        my_predbat.log = original_log
        my_predbat.car_charging_power_negative_warned = set()
        my_predbat.args.pop("car_charging_power", None)
        my_predbat.args.pop("car_charging_power_invert", None)
        my_predbat.ha_interface.dummy_items.pop("sensor.car_charger_negative_2", None)
        for entity_id in ("sensor.car_charger_negative", "sensor.car_charger_negative_2", "sensor.car_charger_noise"):
            my_predbat.ha_interface.dummy_items.pop(entity_id, None)

    # -------------------------------------------------------------------------
    print("Test: an unavailable sensor reads as zero rather than breaking the total")
    my_predbat.ha_interface.dummy_items["sensor.car_charger_offline"] = {"state": "unavailable", "unit_of_measurement": "W"}
    my_predbat.args["car_charging_power"] = ["sensor.car_charger_power", "sensor.car_charger_offline"]
    original_had_errors = my_predbat.had_errors
    my_predbat.had_errors = False
    my_predbat.update_car_charging_power()
    if my_predbat.car_charging_power != 3200:
        print(f"  ERROR: expected the good charger's 3200 W with the other unavailable, got {my_predbat.car_charging_power}")
        failed += 1
    if not my_predbat.car_charging_power_configured:
        print("  ERROR: an unavailable sensor should still count as configured")
        failed += 1
    # A charger reporting 'unavailable' while nothing is plugged in is normal, so it must not
    # flag the run as errored - that would leave Predbat sitting in "with Errors" all day
    if my_predbat.had_errors:
        print("  ERROR: an unavailable car charger sensor should not put the run into an error state")
        failed += 1
    my_predbat.had_errors = original_had_errors

    # -------------------------------------------------------------------------
    # update_car_charging_power() tolerates an unavailable charger, but apps.yaml validation is a
    # separate path that reads the same entity and checks its state is a float. A charger sitting
    # at 'unavailable' with nothing plugged in is normal, so it must not end the run in an error
    # state through that route either (#4715 review)
    print("Test: an unavailable charger does not fail apps.yaml validation")
    my_predbat.args.pop("car_charging_power", None)
    baseline_errors = my_predbat.validate_config()
    my_predbat.args["car_charging_power"] = "sensor.car_charger_offline"
    errors_with_unavailable = my_predbat.validate_config()
    if errors_with_unavailable != baseline_errors:
        print(f"  ERROR: an unavailable car charger added {errors_with_unavailable - baseline_errors} validation error(s): {my_predbat.arg_errors.get('car_charging_power')}")
        failed += 1

    print("Test: a genuinely wrong car charging power sensor is still rejected")
    my_predbat.ha_interface.dummy_items["sensor.car_charger_nonsense"] = {"state": "banana", "unit_of_measurement": "W"}
    my_predbat.args["car_charging_power"] = "sensor.car_charger_nonsense"
    errors_with_nonsense = my_predbat.validate_config()
    if errors_with_nonsense <= baseline_errors:
        print("  ERROR: a non-numeric, non-transient state should still be reported as a configuration error")
        failed += 1
    my_predbat.args.pop("car_charging_power", None)
    my_predbat.validate_config()

    # -------------------------------------------------------------------------
    print("Test: car charging power is published as a sensor for upstream consumers")
    my_predbat.args["car_charging_power"] = "sensor.car_charger_power"
    my_predbat.update_car_charging_power()
    my_predbat.publish_inverter_data()
    entity = my_predbat.prefix + ".car_charging_power"
    attrs = my_predbat.ha_interface.dummy_items.get(entity)
    if not attrs:
        print(f"  ERROR: {entity} was not published")
        failed += 1
    else:
        if attrs.get("state") != 3.2:
            print(f"  ERROR: expected {entity} to publish 3.2 kW, got {attrs.get('state')}")
            failed += 1
        if attrs.get("unit_of_measurement") != "kW":
            print(f"  ERROR: expected {entity} in kW like the other power sensors, got {attrs.get('unit_of_measurement')}")
            failed += 1
        if attrs.get("device_class") != "power":
            print(f"  ERROR: expected {entity} to carry device_class power, got {attrs.get('device_class')}")
            failed += 1

    # -------------------------------------------------------------------------
    # Checked from a clean slate rather than by deleting what the test above published, so this
    # cannot pass just because the entity was removed by hand a moment earlier (#4715 review)
    print("Test: the sensor is not published when no charger is configured")
    for store in (my_predbat.ha_interface.dummy_items, my_predbat.dashboard_values, my_predbat.dashboard_index_app):
        store.pop(entity, None)
    if entity in my_predbat.dashboard_index:
        my_predbat.dashboard_index.remove(entity)
    my_predbat.args.pop("car_charging_power", None)
    my_predbat.update_car_charging_power()
    my_predbat.publish_inverter_data()
    for name, store in (("the HA state", my_predbat.ha_interface.dummy_items), ("dashboard_values", my_predbat.dashboard_values), ("dashboard_index_app", my_predbat.dashboard_index_app)):
        if entity in store:
            print(f"  ERROR: {entity} should not reach {name} when no car charging power sensor is configured")
            failed += 1
    if entity in my_predbat.dashboard_index:
        print(f"  ERROR: {entity} should not reach dashboard_index when no car charging power sensor is configured")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: the flow diagram is unchanged when no car charging power is configured")
    my_predbat.load_power = 3000
    my_predbat.car_charging_power = 0
    my_predbat.car_charging_power_configured = False
    html = web.get_power_flow_diagram()
    if ">Car<" in html:
        print("  ERROR: the Car node should not be drawn when no car charging power sensor is configured")
        failed += 1
    if ">3000 W<" not in html:
        print("  ERROR: the House circle should show the full load power when there is no car to subtract")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: a charging car is drawn with its own arm and subtracted from the house load")
    my_predbat.load_power = 3000
    my_predbat.car_charging_power = 2000
    my_predbat.car_charging_power_configured = True
    html = web.get_power_flow_diagram()
    if ">Car<" not in html:
        print("  ERROR: expected a Car node in the diagram once a car charging power sensor is configured")
        failed += 1
    if ">2000 W<" not in html:
        print("  ERROR: expected the car charging power to be labelled on its arrow")
        failed += 1
    if ">1000 W<" not in html:
        print("  ERROR: expected the House circle to show the load remainder (3000 - 2000) once the car is drawn separately")
        failed += 1
    if "car-house-path" in html and "house-car-path" not in html:
        print("  ERROR: the car arm should flow from the house to the car, not the other way")
        failed += 1
    if "animateMotion" not in html:
        print("  ERROR: expected animated flow dots on the car arm while it is charging")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: a configured but idle charger keeps its node with a dashed arm")
    my_predbat.car_charging_power = 0
    my_predbat.car_charging_power_configured = True
    html = web.get_power_flow_diagram()
    if ">Car<" not in html:
        print("  ERROR: a configured charger should stay on the diagram when it is not charging")
        failed += 1
    car_arm = html[html.find("<!-- House to Car") :] if "<!-- House to Car" in html else ""
    if "stroke-dasharray" not in car_arm:
        print("  ERROR: expected the idle car arm to be dashed, as the PV arm is when not generating")
        failed += 1
    if ">3000 W<" not in html:
        print("  ERROR: the House circle should show the full load power when the car is drawing nothing")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: a car reading above the house load clamps the house remainder at zero")
    my_predbat.load_power = 1000
    my_predbat.car_charging_power = 3000
    my_predbat.car_charging_power_configured = True
    html = web.get_power_flow_diagram()
    if house_reading(html) != "0 W":
        print(f"  ERROR: expected the House remainder to clamp at 0 W rather than go negative, got '{house_reading(html)}'")
        failed += 1
    if "-2000 W" in html:
        print("  ERROR: the House circle must never show a negative load")
        failed += 1

    # -------------------------------------------------------------------------
    # switch.predbat_car_energy_reported_load off means the charger sits outside the house CT
    # clamp, so its power was never inside load_power in the first place. Subtracting it there
    # takes the car off a figure that never held it and the clamp above then swallows the entire
    # house load, showing 0 W next to a house genuinely drawing 542 W (#4788). The reporter's own
    # readings are used here: a 7363 W charger against 542 W of real household load.
    print("Test: a charger outside the CT clamp keeps the house load and is fed from the Grid")
    my_predbat.car_energy_reported_load = False
    my_predbat.load_power = 542
    my_predbat.car_charging_power = 7363
    my_predbat.car_charging_power_configured = True
    html = web.get_power_flow_diagram()
    if house_reading(html) != "542 W":
        print(f"  ERROR: expected the House circle to keep its whole 542 W with the car outside the CT clamp, got '{house_reading(html)}'")
        failed += 1
    if ">7363 W<" not in html:
        print("  ERROR: expected the car charging power to still be labelled on its own arm")
        failed += 1
    if "grid-car-path" not in html:
        print("  ERROR: a charger outside the CT clamp draws from the incoming supply, so its arm should run from the Grid")
        failed += 1
    if "house-car-path" in html:
        print("  ERROR: the car arm should not run from the House when the charger is outside the CT clamp")
        failed += 1

    # -------------------------------------------------------------------------
    # The same household with the switch back on - the case the subtraction exists for
    print("Test: a charger inside the CT clamp is still subtracted and drawn from the House")
    my_predbat.car_energy_reported_load = True
    my_predbat.load_power = 7905
    my_predbat.car_charging_power = 7363
    html = web.get_power_flow_diagram()
    if house_reading(html) != "542 W":
        print(f"  ERROR: expected 7905 - 7363 = 542 W in the House circle with the car inside the CT clamp, got '{house_reading(html)}'")
        failed += 1
    if "house-car-path" not in html:
        print("  ERROR: the car arm should run from the House when the charger is behind the CT clamp")
        failed += 1
    if "grid-car-path" in html:
        print("  ERROR: the car arm should not be hung off the Grid when the charger is behind the CT clamp")
        failed += 1

    # dashboard_item() records an entity in four separate stores, and a lingering
    # predbat.car_charging_power would show up in any later test that enumerates them
    for store in (my_predbat.ha_interface.dummy_items, my_predbat.dashboard_values, my_predbat.dashboard_index_app):
        store.pop(my_predbat.prefix + ".car_charging_power", None)
    if (my_predbat.prefix + ".car_charging_power") in my_predbat.dashboard_index:
        my_predbat.dashboard_index.remove(my_predbat.prefix + ".car_charging_power")

    failed += run_power_flow_icon_tests(my_predbat, web)
    failed += run_power_flow_colour_tests(my_predbat, web)
    failed += run_battery_icon_tests(my_predbat, web)
    failed += run_power_flow_geometry_tests(my_predbat, web)
    failed += run_overview_api_tests(my_predbat, web)
    failed += run_weather_forecast_api_tests(my_predbat, web)
    failed += run_solar_forecast_api_tests(my_predbat, web)

    my_predbat.args = original_args
    my_predbat.load_power = original_load_power
    my_predbat.car_charging_power = 0
    my_predbat.car_charging_power_configured = False
    my_predbat.car_energy_reported_load = original_car_energy_reported_load

    print("**** Web power flow car charging tests completed ****")
    return failed
