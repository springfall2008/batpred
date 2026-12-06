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
import re
from datetime import datetime, timedelta, timezone

from web import WebInterface


def make_web(my_predbat):
    """Create a WebInterface instance bound to the given predbat."""
    return WebInterface(my_predbat, web_port=5053)


def parse_timeline_ranges(html):
    """Extract the rendered timeline ranges as a list of (category, label, start_ms, end_ms)."""
    pattern = r"x: '([^']*)',\s*\n\s*y: \[(\d+), (\d+)\],\s*\n\s*fillColor: '[^']*',\s*\n\s*label: '([^']*)'"
    return [(m.group(1), m.group(4), int(m.group(2)), int(m.group(3))) for m in re.finditer(pattern, html)]


def run_web_timeline_fidelity_tests(web):
    """A flapping state must not be erased from the timeline chart, and same-named entities must not share a row."""
    failed = 0

    # -------------------------------------------------------------------------
    # A status sensor that alternates Normal/Lost every minute for six days. The chart used to
    # downsample the raw samples by array index, so whenever the step landed on one phase of the
    # flap the other state vanished entirely and the chart claimed one continuous multi-day run -
    # contradicting the history table, which samples the same data per 5/30-minute bucket.
    print("Test: render_timeline_chart() does not erase a state when downsampling a long flapping history")
    now = datetime(2026, 7, 25, 14, 0, 0, tzinfo=timezone.utc)
    samples = 8640
    flapping = {}
    stamp = now - timedelta(minutes=samples)
    for index in range(samples):
        flapping[stamp.strftime("%Y-%m-%dT%H:%M:%S%z")] = "Lost" if index % 2 else "Normal"
        stamp += timedelta(minutes=1)

    html = web.render_timeline_chart([{"name": "Status", "entity_id": "sensor.inverter_one_status", "data": flapping}], "chart_status", 7)
    ranges = parse_timeline_ranges(html)
    covered = {}
    for _, label, start, end in ranges:
        covered[label] = covered.get(label, 0) + (end - start)
    span = sum(covered.values())
    lost_share = covered.get("Lost", 0) / span if span else 0
    if lost_share < 0.25:
        print(f"  ERROR: 'Lost' holds half the history but the timeline chart gives it {lost_share:.1%} of the span - the other state was aliased over it")
        failed += 1
    longest = max(((end - start) / 60000 for _, label, start, end in ranges if label == "Normal"), default=0)
    if longest > 60:
        print(f"  ERROR: timeline chart reports a continuous {longest:.0f} minute 'Normal' run, but the state never stayed Normal for more than a minute")
        failed += 1

    # -------------------------------------------------------------------------
    # Two inverters both publish a status sensor whose friendly name is "Status", so using the
    # display name as the rangeBar category collapsed both onto a single y-axis row, making it
    # impossible to tell which bar belonged to which inverter.
    print("Test: render_timeline_chart() gives same-named entities distinct rows")
    both = [
        {"name": "Status", "entity_id": "sensor.inverter_one_status", "data": {"2026-07-23T10:00:00+00:00": "Normal"}},
        {"name": "Status", "entity_id": "sensor.inverter_two_status", "data": {"2026-07-23T10:00:00+00:00": "Lost"}},
    ]
    html = web.render_timeline_chart(both, "chart_status", 7)
    categories = {category for category, _, _, _ in parse_timeline_ranges(html)}
    if len(categories) < 2:
        print(f"  ERROR: two entities sharing the friendly name 'Status' collapsed onto one timeline row: {sorted(categories)}")
        failed += 1

    # -------------------------------------------------------------------------
    # get_history_with_now() appends the current state stamped in local time while HA/DB history
    # is UTC, so sorting the raw timestamp strings orders records by their text, not their instant.
    print("Test: render_timeline_chart() orders records by instant, not by raw timestamp string")
    mixed = {
        "2026-07-23T09:00:00+0000": "Normal",
        "2026-07-23T11:30:00+0200": "Lost",  # 09:30 UTC - sorts after "11:00" as text
        "2026-07-23T10:00:00+0000": "Normal",
    }
    html = web.render_timeline_chart([{"name": "Status", "entity_id": "sensor.inverter_one_status", "data": mixed}], "chart_status", 7)
    mixed_ranges = parse_timeline_ranges(html)
    latest_ms = int(datetime(2026, 7, 23, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    covered_to = max((end for _, _, _, end in mixed_ranges), default=0)
    if covered_to != latest_ms:
        print(f"  ERROR: timeline stops at {datetime.fromtimestamp(covered_to / 1000, timezone.utc)} instead of the newest record at 10:00 UTC - the 11:30+0200 record sorted last as text")
        failed += 1
    if [label for _, label, _, _ in mixed_ranges][:2] != ["Normal", "Lost"]:
        print(f"  ERROR: expected the 09:30 UTC 'Lost' record to sort between the 09:00 and 10:00 UTC records, got range labels {[label for _, label, _, _ in mixed_ranges]}")
        failed += 1

    return failed


def run_web_charts_tests(my_predbat):
    """Unit tests for chart rendering - entities with a '%' unit must still be able to chart."""
    failed = 0
    print("**** Running web charts tests ****")

    web = make_web(my_predbat)
    now_str = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
    series_data = [{"name": "SoC", "data": {"2026-07-23T10:00:00+00:00": 45.0}, "chart_type": "line"}]

    # -------------------------------------------------------------------------
    print("Test: render_chart() targets a percent-unit tagname via getElementById, not a CSS id selector")
    html = web.render_chart(series_data, "%", "SoC Chart", now_str, tagname="chart_%")
    if "querySelector('#" in html or 'querySelector("#' in html:
        print("  ERROR: render_chart() still targets the chart element via a '#id' CSS selector, which throws for a tagname like 'chart_%'")
        failed += 1
    if "getElementById('chart_%')" not in html:
        print(f"  ERROR: expected render_chart() to call getElementById('chart_%'), got: {html}")
        failed += 1

    # -------------------------------------------------------------------------
    # daily_chart=False (Savings, BatteryDegradation, Tariff Comparison) computed width as
    # window.innerWidth / 3 * 2 with no lower bound - on a phone-width HA Companion App webview
    # (~400px) that renders a ~270px chart, too narrow to fit a title, dual Y-axis labels and a
    # verbose legend without everything overlapping (#4561). daily_chart=True already has this
    # floor; daily_chart=False needs the same one.
    print("Test: render_chart(daily_chart=False) has the same minimum-width floor as daily_chart=True")
    html_daily_true = web.render_chart(series_data, "%", "SoC Chart", now_str, tagname="chart_a", daily_chart=True)
    html_daily_false = web.render_chart(series_data, "%", "Savings Chart", now_str, tagname="chart_b", daily_chart=False)
    if "if (width < 600)" not in html_daily_true:
        print("  ERROR: test setup assumption wrong - daily_chart=True no longer has the width floor")
        failed += 1
    if "if (width < 600)" not in html_daily_false:
        print(f"  ERROR: render_chart(daily_chart=False) is missing the width < 600 floor that daily_chart=True has - narrow viewports get an unreadably small chart, got: {html_daily_false}")
        failed += 1

    # -------------------------------------------------------------------------
    # ApexCharts registers drag-to-zoom on the whole chart SVG, and an ApexCharts title is drawn inside it,
    # so a drag or touch-scroll starting anywhere in the title band - the text or the gap beside it up to
    # the toolbar - zoomed the chart (#5979). render_chart() must not give ApexCharts a title at all, and
    # must put the chart name in an HTML heading inserted before the chart container instead.
    print("Test: render_chart() puts the chart title in an HTML heading outside the chart SVG, where a drag cannot zoom")
    for daily_chart in (True, False):
        html = web.render_chart(series_data, "%", "SoC Chart", now_str, tagname="chart_%", daily_chart=daily_chart)
        options = html.split("var options = {", 1)[1].split("\n};\n", 1)[0] if "var options = {" in html else ""
        if not options:
            print(f"  ERROR: test setup assumption wrong - render_chart(daily_chart={daily_chart}) no longer emits 'var options = {{', got: {html}")
            failed += 1
        if "\n  title: {" in options:
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) still passes ApexCharts a chart title, which is drawn inside the SVG where a drag on it zooms the chart, got: {options}")
            failed += 1
        for line in ("  var container = document.getElementById('chart_%');\n", "  var heading = document.createElement('h2');\n", '  heading.textContent = "SoC Chart";\n', "  container.parentNode.insertBefore(wrapper, container);\n"):
            if line not in html:
                print(f"  ERROR: render_chart(daily_chart={daily_chart}) does not insert the title as an h2 heading before the chart container, missing: {line!r}")
                failed += 1
        if html.find("insertBefore(wrapper, container)") > html.find("new ApexCharts("):
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) inserts the heading after the chart is created, got: {html}")
            failed += 1

    # A friendly name is free text in HA. Interpolated raw into a JS string literal, an apostrophe broke the whole
    # chart script, and as HTML a name with markup in it would be injected into the page.
    print("Test: render_chart() emits a chart title containing a quote or markup as a safe JS string")
    html = web.render_chart(series_data, "%", "Dave's </script><b>Battery</b>", now_str, tagname="chart_q")
    if 'heading.textContent = "Dave\'s \\u003c/script>\\u003cb>Battery\\u003c/b>";\n' not in html:
        print(f"  ERROR: render_chart() did not JSON-encode the chart title with '<' escaped, got: {html}")
        failed += 1
    if "</script><b>" in html:
        print("  ERROR: render_chart() emitted the raw title markup, which closes the chart's <script> element early")
        failed += 1
    if "innerHTML" in html:
        print("  ERROR: render_chart() sets the heading via innerHTML, which would parse a friendly name as markup")
        failed += 1

    # -------------------------------------------------------------------------
    # JavaScript only inserts a missing semicolon when the next line cannot continue the statement, and a line
    # starting with '(' or '[' always can. render_chart() closed the options object with a bare '}' and the title
    # script began '(function() {', so browsers ran it as a call on the options object and threw
    # 'TypeError: ... is not a function' before the chart was created - every chart page was blank (#6015).
    print("Test: render_chart() terminates each statement before a line that starts with '(' or '['")
    for daily_chart in (True, False):
        html = web.render_chart(series_data, "%", "SoC Chart", now_str, tagname="chart_s", daily_chart=daily_chart)
        if "\n};\n(function() {\n" not in html:
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) does not close the options object with '}};' before the title script, got: {html}")
            failed += 1
        previous = ""
        for line in html.split("\n"):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped[0] in "([" and previous and previous[-1] not in ";{,([":
                print(f"  ERROR: render_chart(daily_chart={daily_chart}) line {stripped!r} follows {previous!r} with no ';', so the browser glues the two into one statement")
                failed += 1
            previous = stripped

    # -------------------------------------------------------------------------
    # ApexCharts draws its toolbar at the top right of the chart, in the same band as the top legend, and reserves
    # no room for it, so once the legend's "value unit / name" entries reached the right-hand edge the toolbar was
    # painted over them (#6529). render_chart() must lift the toolbar into a row of its own above the chart and pad
    # the container by the same height, for both chart layouts, before the chart is created.
    print("Test: render_chart() gives the ApexCharts toolbar its own row above the legend")
    for daily_chart in (True, False):
        html = web.render_chart(series_data, "%", "SoC Chart", now_str, tagname="chart_t", daily_chart=daily_chart)
        chart_block = html.split("var options = {", 1)[1].split("\n  },\n", 1)[0] if "var options = {" in html else ""
        row_match = re.search(r"\nvar chart_toolbar_row_px = (\d+);\n", html)
        if not row_match or row_match.start() > html.find("var options = {"):
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) does not declare chart_toolbar_row_px before the chart options, got: {html}")
            failed += 1
        elif int(row_match.group(1)) < 28:
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) reserves a {row_match.group(1)}px toolbar row, too short for the toolbar's 24px icons and padding")
            failed += 1
        if "toolbar: {\n        offsetY: -chart_toolbar_row_px\n    }" not in chart_block:
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) leaves the ApexCharts toolbar in the legend's band - chart options have no toolbar offsetY of -chart_toolbar_row_px, got: {chart_block}")
            failed += 1
        padding = "  container.style.paddingTop = chart_toolbar_row_px + 'px';\n"
        if padding not in html:
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) lifts the toolbar but does not pad the chart container to make room for it, got: {html}")
            failed += 1
        elif html.find(padding) > html.find("new ApexCharts("):
            print(f"  ERROR: render_chart(daily_chart={daily_chart}) pads the chart container after the chart is created, got: {html}")
            failed += 1

    # -------------------------------------------------------------------------
    print("Test: render_timeline_chart() targets a percent-unit tagname via getElementById, not a CSS id selector")
    timeline_data = [{"name": "Status", "entity_id": "sensor.x", "data": {"2026-07-23T10:00:00+00:00": "on"}}]
    html = web.render_timeline_chart(timeline_data, "chart_%", 7)
    if "querySelector('#" in html or 'querySelector("#' in html:
        print("  ERROR: render_timeline_chart() still targets the chart element via a '#id' CSS selector, which throws for a tagname like 'chart_%'")
        failed += 1
    if "getElementById('chart_%')" not in html:
        print(f"  ERROR: expected render_timeline_chart() to call getElementById('chart_%'), got: {html}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: render_heatmap_chart() targets a percent-unit chart_id via getElementById, not a CSS id selector")
    html = web.render_heatmap_chart([{"name": "SoC", "data": [{"x": "Mon", "y": 45.0}]}], "SoC Heatmap", 0, 100, chart_id="chart_%")
    if "querySelector('#" in html or 'querySelector("#' in html:
        print("  ERROR: render_heatmap_chart() still targets the chart element via a '#id' CSS selector, which throws for a chart_id like 'chart_%'")
        failed += 1
    if "getElementById('chart_%')" not in html:
        print(f"  ERROR: expected render_heatmap_chart() to call getElementById('chart_%'), got: {html}")
        failed += 1

    # -------------------------------------------------------------------------
    print("Test: render_heatmap_chart() sanitises chart_id before using it as a JS variable name")
    for bad_variable_name in ("height_chart_%", "chart_chart_%"):
        if bad_variable_name in html:
            print(f"  ERROR: render_heatmap_chart() interpolated an unsanitised chart_id into a JS identifier ('{bad_variable_name}'), which is a syntax error")
            failed += 1
    if "height_chart__" not in html:
        print(f"  ERROR: expected render_heatmap_chart() to declare a sanitised 'height_chart__' variable, got: {html}")
        failed += 1
    if "chart_chart__.render()" not in html:
        print(f"  ERROR: expected render_heatmap_chart() to render via a sanitised 'chart_chart__' variable, got: {html}")
        failed += 1

    failed += run_web_timeline_fidelity_tests(web)
    failed += run_web_predheat_chart_tests(my_predbat)

    return failed


class FakeChartsRequest:
    """A minimal aiohttp-request stand-in carrying only the query string html_charts() reads."""

    def __init__(self, query):
        """Store the query string."""
        self.query = query


class FakePredHeat:
    """Stands in for a configured PredHeat: the web interface reads only its entity prefix and display unit."""

    prefix = "predheat"
    display_unit = "°C"


def run_web_predheat_chart_tests(my_predbat):
    """The PredHeat charts (#2804): listed in the Charts menu only while PredHeat is on, and drawn from PredHeat's own entities."""
    failed = 0
    original_predheat = my_predbat.predheat
    original_dashboard_values = getattr(my_predbat, "dashboard_values", {})
    dummy_items = my_predbat.ha_interface.dummy_items
    predheat_entities = ("predheat.internal_temp", "predheat.external_temp", "predheat.target_temp", "predheat.heat_to_temp", "predheat.volume_temp", "predheat.heat_energy", "predheat.cost", "predheat.cost_today")
    try:
        web = make_web(my_predbat)

        # -------------------------------------------------------------------------
        print("Test: the PredHeat charts are in the Charts menu only when PredHeat is configured and switched on")
        for configured, enabled, expected in ((False, True, False), (True, False, False), (True, True, True)):
            my_predbat.predheat = FakePredHeat() if configured else None
            my_predbat.expose_config("predheat_enable", enabled)
            response = asyncio.run(web.html_charts(FakeChartsRequest({"chart": "Battery"})))
            for chart in ("PredHeat", "PredHeatCost", "PredHeatCalibration"):
                listed = f'href="./charts?chart={chart}"' in response.text
                if listed != expected:
                    print(f"  ERROR: with PredHeat configured={configured} and predheat_enable={enabled} the {chart} chart link is {'listed' if listed else 'missing'}, expected {'listed' if expected else 'missing'}")
                    failed += 1

        # -------------------------------------------------------------------------
        print("Test: get_chart() draws the PredHeat charts from PredHeat's 'results' attributes and history, without waiting for a Predbat plan")
        my_predbat.predheat = FakePredHeat()
        # No Predbat plan yet: the battery charts would only say "Loading..."
        my_predbat.dashboard_values = {}
        stamp_1h = (my_predbat.midnight_utc + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
        stamp_2h = (my_predbat.midnight_utc + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S%z")
        # PredHeat publishes these with set_state_wrapper(), so they are in HA's state but never in dashboard_values
        dummy_items["predheat.internal_temp"] = {"state": 19.5, "results": {stamp_1h: 19.6, stamp_2h: 19.8}}
        dummy_items["predheat.heat_to_temp"] = {"state": "unknown", "results": {stamp_1h: None, stamp_2h: 21.0}}
        dummy_items["predheat.heat_energy"] = {"state": 2.0, "results": {stamp_1h: 2.5, stamp_2h: 3.0}}
        dummy_items["predheat.cost"] = {"state": 40.0, "results": {stamp_1h: 10.0, stamp_2h: 20.0}}
        dummy_items["predheat.cost_today"] = {"state": 5.0, "results": {stamp_1h: 5.0}}
        histories = {
            "predheat.internal_temp": [[{"state": "19.4", "last_updated": stamp_1h}]],
            "predheat.internal_temp_h1": [[{"state": "19.9", "last_updated": stamp_1h}]],
            "predheat.heat_energy": [[{"state": "1.5", "last_updated": stamp_1h}]],
        }
        web.get_history_wrapper = lambda entity_id, *args, **kwargs: histories.get(entity_id, [])

        captured = {}

        def capture(series_data, yaxis_name, chart_name, now_str, extra_yaxis=None, **kwargs):
            """Record each series' data by name, and the energy axis, instead of rendering them."""
            captured.clear()
            captured.update({series["name"]: series["data"] for series in series_data})
            captured["__extra_yaxis__"] = extra_yaxis
            return ""

        web.render_chart = capture
        html = web.get_chart("PredHeat")
        if "Loading" in html:
            print("  ERROR: the PredHeat chart waits for a Predbat plan (soc_kw_best) it does not use")
            failed += 1
        if captured.get("Internal Temp Predicted") != {stamp_1h: 19.6, stamp_2h: 19.8}:
            print(f"  ERROR: Internal Temp Predicted should be predheat.internal_temp's 'results' attribute, got {captured.get('Internal Temp Predicted')}")
            failed += 1
        if captured.get("Heat To Temperature") != {stamp_1h: "null", stamp_2h: 21.0}:
            print(f"  ERROR: Heat To Temperature should pass heating-off (None) points on as JS null, got {captured.get('Heat To Temperature')}")
            failed += 1
        if list(captured.get("Internal Temp Actual", {}).values()) != [19.4]:
            print(f"  ERROR: Internal Temp Actual should come from predheat.internal_temp's history, got {captured.get('Internal Temp Actual')}")
            failed += 1
        energy_axis = captured.get("__extra_yaxis__") or [{}]
        if energy_axis[0].get("series_names") != ["Energy Actual", "Energy Predicted"]:
            print(f"  ERROR: the energy series should be on their own kWh axis, got {captured.get('__extra_yaxis__')}")
            failed += 1

        web.get_chart("PredHeatCost")
        if captured.get("Predicted") != {stamp_1h: 10.0, stamp_2h: 20.0} or captured.get("Actual") != {stamp_1h: 5.0}:
            print(f"  ERROR: the PredHeat cost chart should plot predheat.cost and predheat.cost_today results, got {captured}")
            failed += 1

        web.get_chart("PredHeatCalibration")
        plus_1h = list(captured.get("Internal Temp +1h", {}).keys())
        if len(plus_1h) != 1 or datetime.fromisoformat(plus_1h[0]) != my_predbat.midnight_utc + timedelta(hours=2):
            print(f"  ERROR: a +1h prediction recorded at 01:00 should be drawn at 02:00, the time it forecast, got {plus_1h}")
            failed += 1

        # -------------------------------------------------------------------------
        print("Test: the rendered PredHeat chart writes a heating-off point as null, not Python's None")
        del web.render_chart
        html = web.get_chart("PredHeat")
        if "y: None" in html:
            print("  ERROR: the PredHeat chart writes 'y: None', an undefined name in JS that stops the chart script")
            failed += 1
        if "y: null" not in html or "PredHeat Temperature" not in html:
            print(f"  ERROR: expected the PredHeat Temperature chart with a null point, got: {html}")
            failed += 1

        # -------------------------------------------------------------------------
        print("Test: a PredHeat chart link opened without PredHeat configured says so instead of failing")
        my_predbat.predheat = None
        html = web.get_chart("PredHeat")
        if "PredHeat is not configured" not in html:
            print(f"  ERROR: expected a 'not configured' message, got: {html}")
            failed += 1
    finally:
        my_predbat.predheat = original_predheat
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.expose_config("predheat_enable", False)
        for entity_id in predheat_entities:
            dummy_items.pop(entity_id, None)

    return failed
