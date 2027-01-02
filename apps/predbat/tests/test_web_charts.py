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
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from utils import str2time
from const import TIME_FORMAT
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


def run_power_chart_actual_tests(my_predbat):
    """The Power chart plots today's actual battery/PV/grid/load power from history ahead of the plan (#301)."""
    failed = 0
    print("Test: get_chart('Power') plots today's actual power from history, grid sign matched to the plan, colours paired")

    prefix = my_predbat.prefix
    original_dashboard_values = getattr(my_predbat, "dashboard_values", None)
    original_now_utc = my_predbat.now_utc
    try:
        web = make_web(my_predbat)
        midnight = web.midnight_utc
        my_predbat.now_utc = midnight + timedelta(hours=1, minutes=30)
        plan_stamp = (midnight + timedelta(hours=12)).isoformat()
        # get_chart() draws nothing unless soc_kw_best has results
        my_predbat.dashboard_values = {
            prefix + ".soc_kw_best": {"attributes": {"results": {plan_stamp: 5.0}}},
            prefix + ".battery_power_best": {"attributes": {"results": {plan_stamp: 1.0}}},
            prefix + ".pv_power_best": {"attributes": {"results": {plan_stamp: 2.0}}},
            prefix + ".grid_power_best": {"attributes": {"results": {plan_stamp: 0.5}}},
            prefix + ".load_power_best": {"attributes": {"results": {plan_stamp: 0.7}}},
            # Cumulative iBoost energy in kWh, not power: it must stay off the kW Power chart
            prefix + ".iboost_best": {"attributes": {"results": {plan_stamp: 3.0}}},
        }

        yesterday = (midnight - timedelta(hours=1)).isoformat()
        t1 = (midnight + timedelta(hours=1)).isoformat()
        t1_jitter = (midnight + timedelta(hours=1, minutes=2)).isoformat()
        t2 = (midnight + timedelta(hours=1, minutes=10)).isoformat()

        def history(values):
            """A recorded history: a point from yesterday, then three from today, the second within 5 minutes of the first."""
            return [[{"last_updated": stamp, "state": str(value), "attributes": {}} for stamp, value in zip((yesterday, t1, t1_jitter, t2), values)]]

        # (value recorded at 23:00 yesterday, 01:00, 01:02, 01:10, current state at now = 01:30)
        values = {
            "battery": (0.0, -1.5, 7.0, 0.8, 0.5),
            "pv": (0.0, 2.5, 7.0, 3.0, 3.5),
            # Importing 0.3 kW overnight, exporting 2 kW, then importing 0.4 kW: the sensor is positive when exporting
            "grid": (-0.3, 2.0, 7.0, -0.4, 1.0),
            "load": (0.3, 0.6, 7.0, 1.2, 0.9),
        }
        histories = {prefix + ".{}_power".format(name): history(v[:4]) for name, v in values.items()}
        states = {prefix + ".{}_power".format(name): str(v[4]) for name, v in values.items()}
        web.get_history_wrapper = lambda entity_id, *a, **kw: histories.get(entity_id)
        web.get_state_wrapper = lambda entity_id, *a, **kw: states.get(entity_id)

        captured = {}
        titles = []

        def capture(series_data, yaxis_name, chart_name, *args, **kwargs):
            """Record each series by name, and the chart title, instead of rendering it."""
            captured.update({series["name"]: series for series in series_data})
            titles.append(chart_name)
            return ""

        web.render_chart = capture
        web.get_chart("Power")

        for plan_name, (overnight, v1, _, v2, current) in values.items():
            name = plan_name + " actual"
            # Negated, so importing is positive like grid_power_best
            sign = -1.0 if plan_name == "grid" else 1.0
            # 00:00-00:55 holds yesterday's last value, 01:00-01:05 the 01:00 one (01:02 is under 5 minutes
            # after it and dropped), 01:10-01:25 the 01:10 one, and 01:30 is the current state
            want = {midnight + timedelta(minutes=minute): overnight * sign for minute in range(0, 60, 5)}
            want.update({midnight + timedelta(minutes=minute): v1 * sign for minute in (60, 65)})
            want.update({midnight + timedelta(minutes=minute): v2 * sign for minute in (70, 75, 80, 85)})
            want[midnight + timedelta(minutes=90)] = current * sign
            got = captured.get(name, {}).get("data") or {}
            got = {str2time(stamp): value for stamp, value in got.items()}
            if got != want:
                print(f"  ERROR: Power chart series '{name}' should be today's history held in 5-minute steps from midnight to now {sorted(want.items())}, got {sorted(got.items())}")
                failed += 1
            plan_name = name.replace(" actual", " forecast")
            actual_colour = captured.get(name, {}).get("color")
            plan_colour = captured.get(plan_name, {}).get("color")
            if not actual_colour or actual_colour != plan_colour:
                print(f"  ERROR: Power chart '{name}' colour {actual_colour!r} should match plan series '{plan_name}' colour {plan_colour!r}")
                failed += 1
        if captured.get("grid forecast", {}).get("data") != {plan_stamp: 0.5}:
            print(f"  ERROR: Power chart plan series 'grid forecast' should be grid_power_best unchanged, got {captured.get('grid forecast')}")
            failed += 1
        # The plan lines are named as forecasts, so they are not mistaken for actuals
        plan_names = sorted(name for name in captured if not name.endswith(" actual"))
        if plan_names != ["battery forecast", "grid forecast", "load forecast", "pv forecast"]:
            print(f"  ERROR: Power chart plan series should be named 'battery/pv/grid/load forecast', got {plan_names}")
            failed += 1
        # The modern chart has the same actual lines, but keeps the sensor's own grid sign: its API sends the forecast grid that way too
        print("Test: the modern power chart gets today's actual power, with grid import negative")
        power_data = web.get_power_chart_data()
        for name, key in (("battery", "battery"), ("pv", "solar"), ("grid", "grid"), ("load", "load")):
            sign = -1.0 if name == "grid" else 1.0
            want = {stamp: value * sign for stamp, value in captured[name + " actual"]["data"].items()}
            if not want or power_data["actual"][key] != want:
                print(f"  ERROR: modern power chart actual '{key}' should be {want}, got {power_data['actual'][key]}")
                failed += 1
        if list(power_data["actual"]["grid"].values())[-1] != 1.0 or power_data["series"]["grid"] != {plan_stamp: -0.5}:
            print(f"  ERROR: exporting 1 kW now should be positive and a 0.5 kW import forecast negative, got {power_data}")
            failed += 1
        if titles != ["Today and Best Forecast Power"]:
            print(f"  ERROR: Power chart title should be 'Today and Best Forecast Power', got {titles}")
            failed += 1
        iboost_series = [name for name in captured if "iboost" in name.lower()]
        if iboost_series:
            print(f"  ERROR: Power chart should not plot iboost_best (cumulative kWh, not kW), got series {iboost_series}")
            failed += 1

        # The clipped line only appears when it differs from the forecast (#4112), and goes in just ahead of it so
        # the forecast is drawn on top
        print("Test: get_chart('Power') adds the PV after clipping line only when the plan clips")
        for clipped_kw, expected in [(2.0, False), (1.4, True)]:
            my_predbat.dashboard_values[prefix + ".pv_power_after_clipping_best"] = {"attributes": {"results": {plan_stamp: clipped_kw}}}
            captured.clear()
            web.get_chart("Power")
            names = list(captured)
            if ("pv forecast after clipping" in names) != expected:
                print(f"  ERROR: with a 2.0kW forecast and {clipped_kw}kW after clipping, clipped line drawn should be {expected}, got series {names}")
                failed += 1
            elif expected:
                clipped = captured["pv forecast after clipping"]
                if clipped["data"] != {plan_stamp: 1.4} or clipped["color"] == captured["pv forecast"]["color"]:
                    print(f"  ERROR: clipped line should plot pv_power_after_clipping_best in its own colour, got {clipped}")
                    failed += 1
                if names.index("pv forecast after clipping") + 1 != names.index("pv forecast"):
                    print(f"  ERROR: clipped line should be just ahead of the pv forecast, got {names}")
                    failed += 1

        # No history at all (a fresh install, or the recorder excludes the sensors): the plan lines still draw
        print("Test: get_chart('Power') still draws the plan when no actual history is recorded")
        web.get_history_wrapper = lambda entity_id, *a, **kw: None
        power_data = web.get_power_chart_data()
        if not power_data["ready"] or any(power_data["actual"].values()):
            print(f"  ERROR: the modern power chart should be ready with empty actual lines, got {power_data}")
            failed += 1
        del web.render_chart
        html = web.get_chart("Power")
        if "name: 'battery forecast'," not in html or "actual" in html:
            print(f"  ERROR: with no history the Power chart should draw the plan series and no actual series, got: {html}")
            failed += 1
    finally:
        my_predbat.now_utc = original_now_utc
        if original_dashboard_values is None:
            if hasattr(my_predbat, "dashboard_values"):
                del my_predbat.dashboard_values
        else:
            my_predbat.dashboard_values = original_dashboard_values

    return failed


def run_web_charts_tests(my_predbat):
    """Unit tests for chart rendering - entities with a '%' unit must still be able to chart."""
    failed = 0
    print("**** Running web charts tests ****")

    web = make_web(my_predbat)
    print("Test: PredHeat chart respects its enable switch and custom entity prefix")
    stamp = my_predbat.now_utc.strftime(TIME_FORMAT)
    forecast = {stamp: 21.5}
    entities = {"heating_test." + name: {"attributes": {"results": forecast}} for name in ("internal_temp", "external_temp", "target_temp", "heat_to_temp")}
    with (
        patch.object(my_predbat, "predheat", SimpleNamespace(prefix="heating_test", display_unit="°F")),
        patch.object(my_predbat, "dashboard_values", {}),
        patch.object(my_predbat, "get_arg", return_value=True),
        patch.object(web, "get_state_wrapper", side_effect=lambda entity, attribute=None, default=None: entities.get(entity, {}).get("attributes", {}).get(attribute, default)),
    ):
        with patch.object(web, "get_history_wrapper", return_value=[[{"last_updated": stamp, "state": "20.5"}]]):
            data = web.get_predheat_chart_data()
            assert data["enabled"] and data["ready"]
            assert data["series"]["internal_forecast"] == forecast
            assert data["series"]["target"] == forecast and data["series"]["heat_to"] == forecast
            assert 20.5 in data["series"]["internal_actual"].values()
            assert data["unit"] == "°F", "the Modern chart must label temperatures in PredHeat's own display unit"
            response = asyncio.run(web.html_api_chart_data(SimpleNamespace(query={"chart": "predheat"})))
            assert response.status == 200 and json.loads(response.text) == data
        with patch.object(my_predbat, "get_arg", return_value=False), patch.object(web, "get_history_wrapper") as history:
            data = web.get_predheat_chart_data()
            assert not data["enabled"] and not data["ready"] and not any(data["series"].values())
            history.assert_not_called()
        with patch.object(web, "get_state_wrapper", return_value={}), patch.object(web, "get_history_wrapper", return_value=[]):
            data = web.get_predheat_chart_data()
            assert data["enabled"] and not data["ready"]
    with patch.object(my_predbat, "predheat", None), patch.object(my_predbat, "get_arg", return_value=True):
        assert not web.get_predheat_chart_data()["enabled"]
    now_str = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
    series_data = [{"name": "SoC", "data": {"2026-07-23T10:00:00+00:00": 45.0}, "chart_type": "line"}]

    # -------------------------------------------------------------------------
    print("Test: battery chart JSON and legacy rendering share the same series source")
    original_dashboard_values = my_predbat.dashboard_values
    original_history = my_predbat.soc_kwh_history
    original_soc_kw = my_predbat.soc_kw
    original_history_with_now_attrs = web.get_history_with_now_attrs
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".soc_kw_best": {"attributes": {"results": {forecast_stamp: 6.5}}},
            my_predbat.prefix + ".best_charge_limit_kw": {"attributes": {"results": {forecast_stamp: 8.0}}},
            my_predbat.prefix + ".best_export_limit_kw": {"attributes": {"results": {forecast_stamp: 2.0}}},
        }
        my_predbat.soc_kwh_history = {}
        my_predbat.soc_kw = 6.25
        web.get_history_with_now_attrs = lambda *args, **kwargs: []

        battery_data = web.get_battery_chart_data()
        legacy_html = web.get_chart("Battery")

        if not battery_data["ready"]:
            print("  ERROR: populated optimised forecast should mark battery chart data ready")
            failed += 1
        if battery_data["series"]["optimized"].get(forecast_stamp) != 6.5:
            print(f"  ERROR: optimised series missing from battery chart JSON: {battery_data}")
            failed += 1
        if battery_data["series"]["actual"].get(now_str) != 6.25:
            print(f"  ERROR: current battery value missing from Actual series: {battery_data}")
            failed += 1
        if "name: 'Best'" not in legacy_html or "y: 6.5" not in legacy_html:
            print("  ERROR: legacy chart no longer renders the shared optimised series")
            failed += 1

        print("Test: battery forecast history is pruned after shifting onto its predicted time")
        old_stamp = (my_predbat.midnight_utc - timedelta(days=2)).isoformat()
        recent_stamp = (my_predbat.midnight_utc - timedelta(minutes=30)).isoformat()
        web.get_history_with_now_attrs = lambda *args, **kwargs: [
            [
                {"last_updated": old_stamp, "attributes": {"soc_h1": 1.0, "soc_h8": 2.0}},
                {"last_updated": recent_stamp, "attributes": {"soc_h1": 3.0, "soc_h8": 4.0}},
            ]
        ]
        battery_data = web.get_battery_chart_data()
        for series, minutes, value in [("predicted_h1", 60, 3.0), ("predicted_h8", 480, 4.0)]:
            expected_stamp = (my_predbat.midnight_utc + timedelta(minutes=minutes - 30)).isoformat()
            if battery_data["series"][series] != {expected_stamp: value}:
                print(f"  ERROR: {series} should retain only forecasts landing today: {battery_data['series'][series]}")
                failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.soc_kwh_history = original_history
        my_predbat.soc_kw = original_soc_kw
        web.get_history_with_now_attrs = original_history_with_now_attrs

    # -------------------------------------------------------------------------
    print("Test: power chart JSON exposes the existing optimised power series")
    original_dashboard_values = my_predbat.dashboard_values
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".battery_power_best": {"attributes": {"results": {forecast_stamp: -2.5}}},
            my_predbat.prefix + ".pv_power_best": {"attributes": {"results": {forecast_stamp: 3.2}}},
            my_predbat.prefix + ".pv_power_after_clipping_best": {"attributes": {"results": {forecast_stamp: 2.9}}},
            # The prediction engine stores import as positive; the modern chart
            # API normalises it to Predbat's live negative-import convention.
            my_predbat.prefix + ".grid_power_best": {"attributes": {"results": {forecast_stamp: 0.4}}},
            my_predbat.prefix + ".load_power_best": {"attributes": {"results": {forecast_stamp: 1.1}}},
            my_predbat.prefix + ".iboost_best": {"attributes": {"results": {forecast_stamp: 0.25}}},
        }

        power_data = web.get_power_chart_data()

        if not power_data["ready"]:
            print("  ERROR: populated forecast should mark power chart data ready")
            failed += 1
        if power_data["series"]["battery"].get(forecast_stamp) != -2.5:
            print(f"  ERROR: battery power forecast missing from chart JSON: {power_data}")
            failed += 1
        if power_data["series"]["grid"].get(forecast_stamp) != -0.4:
            print(f"  ERROR: grid import was not normalised to negative power: {power_data}")
            failed += 1
        if power_data["series"]["solar"].get(forecast_stamp) != 3.2 or power_data["series"].get("solar_after_clipping", {}).get(forecast_stamp) != 2.9:
            print(f"  ERROR: PV forecast before and after clipping missing from chart JSON: {power_data}")
            failed += 1
        if power_data["series"]["iboost_energy"].get(forecast_stamp) != 0.25:
            print(f"  ERROR: iBoost energy forecast missing from chart JSON: {power_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values

    # -------------------------------------------------------------------------
    print("Test: cost chart JSON exposes actual and optimised costs with currency")
    original_dashboard_values = my_predbat.dashboard_values
    original_currency_symbols = my_predbat.currency_symbols
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".cost_today": {"attributes": {"results": {forecast_stamp: 125.0}}},
            my_predbat.prefix + ".metric": {"attributes": {"results": {forecast_stamp: 240.0}}},
            my_predbat.prefix + ".best_metric": {"attributes": {"results": {forecast_stamp: 180.0}}},
        }

        for currency_symbols, expected_major, expected_minor in (("£p", "£", "p"), ("$c", "$", "c"), (["€", "c"], "€", "c")):
            my_predbat.currency_symbols = currency_symbols
            cost_data = web.get_cost_chart_data()

            if not cost_data["ready"]:
                print("  ERROR: populated optimised forecast should mark cost chart data ready")
                failed += 1
            if cost_data["series"]["actual"].get(forecast_stamp) != 125.0:
                print(f"  ERROR: actual cost missing from chart JSON: {cost_data}")
                failed += 1
            if cost_data["series"]["optimized"].get(forecast_stamp) != 180.0:
                print(f"  ERROR: optimised cost missing from chart JSON: {cost_data}")
                failed += 1
            if cost_data["currency_symbol"] != expected_major or cost_data["currency_unit"] != expected_minor:
                print(f"  ERROR: cost chart currency metadata is incorrect for {currency_symbols}: {cost_data}")
                failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.currency_symbols = original_currency_symbols

    # -------------------------------------------------------------------------
    print("Test: rates chart JSON exposes tariff series and configured currency")
    original_dashboard_values = my_predbat.dashboard_values
    original_currency_symbols = my_predbat.currency_symbols
    original_history_wrapper = web.get_history_wrapper
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.currency_symbols = ["€", "c"]
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".rates": {"state": 21.5, "attributes": {"results": {forecast_stamp: 21.5}, "results_range": {forecast_stamp: [19.25, 24.75]}}},
            my_predbat.prefix + ".rates_export": {"state": 12.0, "attributes": {"results": {forecast_stamp: 12.0}}},
            my_predbat.prefix + ".rates_gas": {"attributes": {"results": {forecast_stamp: 7.25}}},
        }
        web.get_history_wrapper = lambda *args, **kwargs: [[{"state": 18.5, "last_updated": forecast_stamp}]]

        rates_data = web.get_rates_chart_data()

        if not rates_data["ready"]:
            print("  ERROR: populated tariffs should mark rates chart data ready")
            failed += 1
        if rates_data["series"]["import"].get(forecast_stamp) != 21.5:
            print(f"  ERROR: import tariff missing from rates chart JSON: {rates_data}")
            failed += 1
        if rates_data["series"]["export"].get(forecast_stamp) != 12.0:
            print(f"  ERROR: export tariff missing from rates chart JSON: {rates_data}")
            failed += 1
        if rates_data["series"]["export"].get(my_predbat.now_utc.strftime(TIME_FORMAT)) != 12.0:
            print(f"  ERROR: current export tariff missing from rates chart JSON: {rates_data}")
            failed += 1
        if rates_data["currency_symbol"] != "€" or rates_data["currency_unit"] != "c":
            print(f"  ERROR: rates chart currency metadata is incorrect: {rates_data}")
            failed += 1
        # A forecast low/high range (#6721): in the JSON, and shaded on the Rates chart only for the side that has one
        if rates_data["series"]["import_range"].get(forecast_stamp) != [19.25, 24.75] or rates_data["series"]["export_range"] != {}:
            print(f"  ERROR: forecast range missing or wrong in rates chart JSON: {rates_data['series']}")
            failed += 1
        my_predbat.dashboard_values[my_predbat.prefix + ".soc_kw_best"] = {"attributes": {"results": {forecast_stamp: 5.0}}}
        rates_html = web.get_chart("Rates")
        if "name: 'Import forecast range'" not in rates_html or "type: 'rangeArea'" not in rates_html or "y: [19.25, 24.75]" not in rates_html:
            print("  ERROR: the Rates chart should shade the import forecast range")
            failed += 1
        if "Export forecast range" in rates_html:
            print("  ERROR: the Rates chart should not draw an export range when there is none")
            failed += 1
        # The tooltip and legend formatters are shared by every series, so they must format a [low, high] point too
        if "Array.isArray(value) ? round2(value[0]) + ' - ' + round2(value[1])" not in rates_html or "last = low.at(-1) + ' - ' + last" not in rates_html:
            print("  ERROR: the Rates chart's tooltip and legend formatters should format a range point as low - high")
            failed += 1

        # The live rate at now goes in time order, not after the last future slot: a point out of order makes the
        # chart draw a line from the end of the forecast back to now, and the Export area fills against it
        before = (my_predbat.now_utc - timedelta(minutes=30)).strftime(TIME_FORMAT)
        after = (my_predbat.now_utc + timedelta(minutes=30)).strftime(TIME_FORMAT)
        later = (my_predbat.now_utc + timedelta(hours=5)).strftime(TIME_FORMAT)
        now_key = my_predbat.now_utc.strftime(TIME_FORMAT)
        for entity in (".rates", ".rates_export"):
            my_predbat.dashboard_values[my_predbat.prefix + entity] = {"state": 13.5, "attributes": {"results": {before: 12.0, after: 14.0, later: 16.0}}}
        with patch.object(web, "get_state_wrapper", return_value=13.5):
            rates_data = web.get_rates_chart_data()
        for name in ("import", "export"):
            if list(rates_data["series"][name]) != [before, now_key, after, later]:
                print(f"  ERROR: {name} rates should be in time order with now in place, got {list(rates_data['series'][name])}")
                failed += 1

        # On a clock change day the published times keep midnight's offset while now has the new one: 01:30+0000
        # is after 02:00+0100 (01:00 UTC), though it sorts before it as text
        clock_now = datetime(2026, 3, 29, 2, 0, tzinfo=timezone(timedelta(hours=1)))
        early = datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc).strftime(TIME_FORMAT)
        same_instant = datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc).strftime(TIME_FORMAT)
        late = datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc).strftime(TIME_FORMAT)
        for entity, results in ((".rates", {early: 12.0, late: 14.0}), (".rates_export", {early: 5.0, same_instant: 6.0, late: 7.0})):
            my_predbat.dashboard_values[my_predbat.prefix + entity] = {"state": 13.5, "attributes": {"results": results}}
        with patch.object(web, "get_state_wrapper", return_value=13.5), patch.object(type(web), "now_utc", new=property(lambda _self: clock_now)):
            rates_data = web.get_rates_chart_data()
        clock_key = clock_now.strftime(TIME_FORMAT)
        if list(rates_data["series"]["import"]) != [early, clock_key, late]:
            print(f"  ERROR: rates with mixed UTC offsets should be in time order, got {list(rates_data['series']['import'])}")
            failed += 1
        # ... and the live rate replaces a published point at the same instant written with the old offset
        if rates_data["series"]["export"] != {early: 5.0, clock_key: 13.5, late: 7.0}:
            print(f"  ERROR: the live rate should replace the point at the same instant, got {rates_data['series']['export']}")
            failed += 1

        # With every published point before now the live rate goes last, and with no live rate the series is a copy
        # of the published one, unchanged
        past = {early: 12.0, same_instant.replace("01:00", "00:45"): 13.0}
        my_predbat.dashboard_values[my_predbat.prefix + ".rates"] = {"state": 13.5, "attributes": {"results": past}}
        with patch.object(web, "get_state_wrapper", return_value=13.5), patch.object(type(web), "now_utc", new=property(lambda _self: clock_now)):
            rates_data = web.get_rates_chart_data()
        if list(rates_data["series"]["import"]) != list(past) + [clock_key]:
            print(f"  ERROR: the live rate should follow published points that are all in the past, got {list(rates_data['series']['import'])}")
            failed += 1
        with patch.object(web, "get_state_wrapper", return_value=None), patch.object(type(web), "now_utc", new=property(lambda _self: clock_now)):
            rates_data = web.get_rates_chart_data()
        if rates_data["series"]["import"] != past or rates_data["series"]["import"] is past:
            print(f"  ERROR: with no live rate the series should be an unchanged copy, got {rates_data['series']['import']}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.currency_symbols = original_currency_symbols
        web.get_history_wrapper = original_history_wrapper

    # -------------------------------------------------------------------------
    print("Test: in-day chart JSON exposes cumulative load forecasts and adjustment history")
    original_dashboard_values = my_predbat.dashboard_values
    original_history_wrapper = web.get_history_wrapper
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".load_energy_actual": {"attributes": {"results": {forecast_stamp: 4.2}}},
            my_predbat.prefix + ".load_energy_predicted": {"attributes": {"results": {forecast_stamp: 8.5}}},
            my_predbat.prefix + ".load_energy_adjusted": {"attributes": {"results": {forecast_stamp: 9.1}}},
        }
        web.get_history_wrapper = lambda *args, **kwargs: [[{"state": 7.5, "last_updated": forecast_stamp}]]

        inday_data = web.get_inday_chart_data()

        if not inday_data["ready"]:
            print("  ERROR: populated cumulative load data should mark in-day chart data ready")
            failed += 1
        if inday_data["series"]["actual"].get(forecast_stamp) != 4.2:
            print(f"  ERROR: actual cumulative load missing from in-day chart JSON: {inday_data}")
            failed += 1
        if inday_data["series"]["adjusted"].get(forecast_stamp) != 9.1:
            print(f"  ERROR: adjusted load forecast missing from in-day chart JSON: {inday_data}")
            failed += 1
        if 7.5 not in inday_data["series"]["adjustment_factor"].values():
            print(f"  ERROR: in-day adjustment history missing from chart JSON: {inday_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        web.get_history_wrapper = original_history_wrapper

    # -------------------------------------------------------------------------
    print("Test: solar chart JSON combines seven-day history with today and tomorrow forecasts")
    original_dashboard_values = my_predbat.dashboard_values
    original_history_wrapper = web.get_history_wrapper
    try:
        history_stamp = (my_predbat.now_utc - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S%z")
        today_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        tomorrow_stamp = (my_predbat.now_utc + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            "sensor." + my_predbat.prefix + "_pv_today": {"attributes": {"detailedForecast": [{"period_start": today_stamp, "pv_estimate": 2.1, "pv_estimate10": 1.4, "pv_estimate90": 2.8, "pv_estimateCL": 2.3}]}},
            "sensor." + my_predbat.prefix + "_pv_tomorrow": {"attributes": {"detailedForecast": [{"period_start": tomorrow_stamp, "pv_estimate": 3.0, "pv_estimate10": 2.0, "pv_estimate90": 3.8, "pv_estimateCL": 3.2}]}},
        }

        def solar_history(entity, *args, **kwargs):
            if entity == my_predbat.prefix + ".pv_power":
                return [[{"state": 1.9, "last_updated": history_stamp}]]
            if entity == my_predbat.prefix + ".pv_energy_h0":
                return [[{"state": 4.6, "last_updated": history_stamp}]]
            if entity == "sensor." + my_predbat.prefix + "_pv_today":
                return [[{"state": 8.0, "last_updated": history_stamp, "attributes": {"totalCL": 8.0, "remainingCL": 3.1}}]]
            return [[{"state": 1.8, "last_updated": history_stamp, "attributes": {"nowCL": 2.0}}]]

        web.get_history_wrapper = solar_history
        solar_data = web.get_solar_chart_data()

        if not solar_data["ready"]:
            print("  ERROR: populated measured and forecast solar data should mark the chart ready")
            failed += 1
        if 1.9 not in solar_data["series"]["actual"].values():
            print(f"  ERROR: measured solar history missing from chart JSON: {solar_data}")
            failed += 1
        if 2.3 not in solar_data["series"]["forecast_calibrated"].values():
            print(f"  ERROR: today's calibrated solar forecast missing from chart JSON: {solar_data}")
            failed += 1
        if 3.2 not in solar_data["series"]["forecast_calibrated"].values():
            print(f"  ERROR: tomorrow's calibrated solar forecast missing from chart JSON: {solar_data}")
            failed += 1
        if 2.0 not in solar_data["series"]["forecast_history_calibrated"].values():
            print(f"  ERROR: calibrated forecast history missing from chart JSON: {solar_data}")
            failed += 1
        if 4.6 not in solar_data["series"]["energy_actual"].values() or 4.9 not in solar_data["series"]["energy_forecast"].values():
            print(f"  ERROR: cumulative solar accuracy series missing from chart JSON: {solar_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        web.get_history_wrapper = original_history_wrapper

    # -------------------------------------------------------------------------
    print("Test: savings chart JSON exposes daily and cumulative values in major currency units")
    original_currency_symbols = my_predbat.currency_symbols
    original_history_wrapper = web.get_history_wrapper
    total_entities = {
        my_predbat.prefix + ".savings_total_predbat": 301,
        my_predbat.prefix + ".savings_total_pvbat": 450,
    }
    original_total_states = {entity: my_predbat.ha_interface.dummy_items.get(entity) for entity in total_entities}
    try:
        history_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.currency_symbols = ["€", "c"]
        my_predbat.currency_code = "EUR"
        web.get_history_wrapper = lambda entity, *args, **kwargs: [] if ".savings_total_" in entity else [[{"state": 125, "last_updated": history_stamp}]]
        for entity, value in total_entities.items():
            my_predbat.ha_interface.dummy_items[entity] = {"state": value, "attributes": {}}

        savings_data = web.get_savings_chart_data()

        if not savings_data["ready"]:
            print("  ERROR: populated savings history should mark the chart ready")
            failed += 1
        if 1.25 not in savings_data["series"]["daily_predbat"].values():
            print(f"  ERROR: savings chart did not convert minor units to major units: {savings_data}")
            failed += 1
        if 3.01 not in savings_data["series"]["total_predbat"].values() or 4.5 not in savings_data["series"]["total_pv_battery"].values():
            print(f"  ERROR: current cumulative savings are missing when recorder history is empty: {savings_data}")
            failed += 1
        if savings_data["totals"] != {"predbat": 3.01, "pv_battery": 4.5}:
            print(f"  ERROR: current savings totals are missing from chart JSON: {savings_data}")
            failed += 1
        if savings_data["currency_symbol"] != "€" or savings_data.get("currency_code") != "EUR":
            print(f"  ERROR: savings chart currency metadata is incorrect: {savings_data}")
            failed += 1

        # Totals are only updated after Predbat has completed a daily saving.
        # Until then, the chart should derive a useful running total from the
        # recorded daily savings rather than presenting a misleading zero.
        for entity in total_entities:
            my_predbat.ha_interface.dummy_items[entity] = {"state": 0, "attributes": {}}
        savings_data = web.get_savings_chart_data()
        if savings_data["totals"] != {"predbat": 1.25, "pv_battery": 1.25}:
            print(f"  ERROR: savings chart did not derive totals from daily savings: {savings_data}")
            failed += 1
    finally:
        my_predbat.currency_symbols = original_currency_symbols
        my_predbat.currency_code = None
        web.get_history_wrapper = original_history_wrapper
        for entity, value in original_total_states.items():
            if value is None:
                my_predbat.ha_interface.dummy_items.pop(entity, None)
            else:
                my_predbat.ha_interface.dummy_items[entity] = value

    # -------------------------------------------------------------------------
    print("Test: battery degradation chart JSON includes history and today's sensor values")
    original_dashboard_values = my_predbat.dashboard_values
    original_history_wrapper = web.get_history_wrapper
    original_battery_scaling_auto = my_predbat.battery_scaling_auto
    try:
        sensor_id = "sensor." + my_predbat.prefix + "_soc_max_calculated"
        history_stamp = (my_predbat.now_utc - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            sensor_id: {
                "state": 9.2,
                "attributes": {"nominal_capacity": 10.0, "degradation_percent": 8.0},
            }
        }
        my_predbat.battery_scaling_auto = True
        web.get_history_wrapper = lambda *args, **kwargs: [
            [
                {
                    "state": 9.3,
                    "last_updated": history_stamp,
                    "attributes": {"nominal_capacity": 10.0, "degradation_percent": 7.0},
                }
            ]
        ]

        degradation_data = web.get_battery_degradation_chart_data()
        inverter = degradation_data["inverters"][0]
        today = my_predbat.now_utc.strftime("%Y-%m-%d")

        if not degradation_data["ready"] or inverter["calculated"].get(today) != 9.2:
            print(f"  ERROR: current calculated capacity missing from degradation chart JSON: {degradation_data}")
            failed += 1
        if inverter["nominal"].get(today) != 10.0 or inverter["degradation"].get(today) != 8.0:
            print(f"  ERROR: current battery attributes missing from degradation chart JSON: {degradation_data}")
            failed += 1
        if not degradation_data["automatic_scaling"]:
            print(f"  ERROR: battery scaling state missing from degradation chart JSON: {degradation_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.battery_scaling_auto = original_battery_scaling_auto
        web.get_history_wrapper = original_history_wrapper

    # -------------------------------------------------------------------------
    print("Test: marginal costs chart JSON combines history and forecast")
    original_dashboard_values = my_predbat.dashboard_values
    original_history_with_now_attrs = web.get_history_with_now_attrs
    try:
        sensor_id = "sensor." + my_predbat.prefix + "_marginal_energy_costs"
        time_labels = [(my_predbat.now_utc + timedelta(hours=hours)).strftime("%H:%M") for hours in range(0, 13, 2)]
        my_predbat.dashboard_values = {
            sensor_id: {
                "attributes": {
                    "matrix": {kwh: {stamp: kwh * 10 + index for index, stamp in enumerate(time_labels)} for kwh in (1, 2, 4, 8)},
                    "grid_import": {stamp: 20 + index for index, stamp in enumerate(time_labels)},
                    "grid_export": {stamp: 5 + index for index, stamp in enumerate(time_labels)},
                    "rate_now_low_consumption": 10,
                    "rate_now_med_consumption": 20,
                    "rate_now_high_consumption": 40,
                    "rate_now_ev_consumption": 80,
                }
            },
            "binary_sensor.{}_marginal_rate_now_low_is_cheap".format(my_predbat.prefix): {"state": "on"},
        }
        web.get_history_with_now_attrs = lambda *args, **kwargs: []

        marginal_data = web.get_marginal_costs_chart_data()

        if not marginal_data["ready"] or marginal_data["levels"][0]["current_cost"] != 10:
            print(f"  ERROR: marginal cost summary is incomplete: {marginal_data}")
            failed += 1
        if len(marginal_data["levels"][0]["series"]) != 7 or len(marginal_data["grid_import"]) != 7:
            print(f"  ERROR: marginal forecast series is incomplete: {marginal_data}")
            failed += 1
        if not marginal_data["levels"][0]["cheap"] or marginal_data["currency_unit"] != my_predbat.currency_symbols[1]:
            print(f"  ERROR: marginal cost metadata is incomplete: {marginal_data}")
            failed += 1

        # The heatmaps: forecast windows without the history, on a scale wide enough for everything drawn on it
        my_predbat.dashboard_values[my_predbat.prefix + ".soc_kw_best"] = {"attributes": {"results": {my_predbat.now_utc.strftime(TIME_FORMAT): 1.0}}}  # The classic page draws nothing without a plan
        with patch.multiple(my_predbat, create=True, marginal_time_offsets=list(range(0, 13 * 60, 120)), rate_min=-2.0, rate_max=30.0, marginal_costs_min=10, marginal_costs_max=86):
            marginal_data = web.get_marginal_costs_chart_data()
            classic_html = web.get_chart("MarginalCosts")
        windows = marginal_data["windows"]
        if windows["times"] != time_labels or windows["grid_import"] != list(range(20, 27)) or windows["grid_export"] != list(range(5, 12)):
            print(f"  ERROR: the marginal heatmap windows are wrong: {windows}")
            failed += 1
        if [level["forecast"] for level in marginal_data["levels"]] != [[kwh * 10 + index for index in range(7)] for kwh in (1, 2, 4, 8)]:
            print(f"  ERROR: the marginal heatmap rows are wrong: {[level['forecast'] for level in marginal_data['levels']]}")
            failed += 1
        if (windows["range_min"], windows["range_max"]) != (-2.0, 86):
            print(f"  ERROR: the marginal heatmap scale should span the rates and every marginal cost, got {windows['range_min']} to {windows['range_max']}")
            failed += 1
        if "from: -2.0, to: 15.6" not in classic_html:
            print("  ERROR: the classic heatmaps should be coloured on the same scale")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        web.get_history_with_now_attrs = original_history_with_now_attrs

    # -------------------------------------------------------------------------
    print("Test: carbon chart JSON exposes actual, base, optimised and intensity series")
    original_dashboard_values = my_predbat.dashboard_values
    original_carbon_intensity = my_predbat.carbon_intensity
    try:
        forecast_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            my_predbat.prefix + ".carbon_today": {"attributes": {"results": {forecast_stamp: 8000}}},
            my_predbat.prefix + ".carbon": {"attributes": {"results": {forecast_stamp: 9200}}},
            my_predbat.prefix + ".carbon_best": {"attributes": {"results": {forecast_stamp: 8700}}},
        }
        my_predbat.carbon_intensity = {0: 180, 30: 150}

        carbon_data = web.get_carbon_chart_data()

        if not carbon_data["ready"] or carbon_data["series"]["actual"].get(forecast_stamp) != 8000:
            print(f"  ERROR: actual household carbon is missing from chart JSON: {carbon_data}")
            failed += 1
        if carbon_data["series"]["base"].get(forecast_stamp) != 9200 or carbon_data["series"]["optimized"].get(forecast_stamp) != 8700:
            print(f"  ERROR: carbon forecasts are missing from chart JSON: {carbon_data}")
            failed += 1
        if sorted(carbon_data["series"]["intensity"].values()) != [150, 180]:
            print(f"  ERROR: grid carbon intensity is missing from chart JSON: {carbon_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        my_predbat.carbon_intensity = original_carbon_intensity

    # -------------------------------------------------------------------------
    print("Test: load ML chart JSON exposes energy, converted power and car-adjusted load")
    original_dashboard_values = my_predbat.dashboard_values
    original_history_wrapper = web.get_history_wrapper
    original_history_with_now_attrs = web.get_history_with_now_attrs
    original_car_configured = my_predbat.car_charging_power_configured
    try:
        first_stamp = my_predbat.now_utc.strftime("%Y-%m-%dT%H:%M:%S%z")
        second_stamp = (my_predbat.now_utc + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S%z")
        my_predbat.dashboard_values = {
            "sensor." + my_predbat.prefix + "_load_ml_forecast": {"attributes": {"results": {first_stamp: 1.0, second_stamp: 1.5}}},
            my_predbat.prefix + ".pv_power_best": {"attributes": {"results": {second_stamp: 2.5}}},
            "sensor." + my_predbat.prefix + "_temperature": {"attributes": {"results": {second_stamp: 12.0}}},
        }
        stats = [[{"last_updated": first_stamp, "attributes": {"load_today": 3.0, "load_today_h1": 2.8, "load_today_h8": 2.6, "power_today": 0.8, "power_today_h1": 0.7, "power_today_h8": 0.6}}]]
        web.get_history_with_now_attrs = lambda *args, **kwargs: stats

        def load_ml_history(entity, *args, **kwargs):
            value = 1.2 if entity.endswith(".load_power") else 0.4 if entity.endswith(".car_charging_power") else 2.0
            return [[{"state": value, "last_updated": first_stamp}]]

        web.get_history_wrapper = load_ml_history
        my_predbat.car_charging_power_configured = True
        load_ml_data = web.get_load_ml_chart_data()

        if not load_ml_data["ready"] or 3.0 not in load_ml_data["series"]["energy_actual"].values():
            print(f"  ERROR: learned load energy is missing from chart JSON: {load_ml_data}")
            failed += 1
        if load_ml_data["series"]["power_forecast"].get(second_stamp) != 1.0:
            print(f"  ERROR: cumulative ML energy was not converted to interval power: {load_ml_data}")
            failed += 1
        if 0.8 not in load_ml_data["series"]["power_actual_less_car"].values() or not load_ml_data["car_configured"]:
            print(f"  ERROR: configured car power was not removed from measured load: {load_ml_data}")
            failed += 1
    finally:
        my_predbat.dashboard_values = original_dashboard_values
        web.get_history_wrapper = original_history_wrapper
        web.get_history_with_now_attrs = original_history_with_now_attrs
        my_predbat.car_charging_power_configured = original_car_configured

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
    # An assignment, as the script also carries escapeHtml(), whose comment mentions innerHTML
    if ".innerHTML" in html:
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
    failed += run_power_chart_actual_tests(my_predbat)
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
        print("Test: a chart name with markup is percent-encoded before it reaches the menu's JS and the entity page's href")
        payload = "';alert(1)//\"><b>"
        response = asyncio.run(web.html_charts(FakeChartsRequest({"chart": payload})))
        if payload in response.text or "';alert(1)" in response.text or "'" in web.default_page or '"' in web.default_page or "<" in web.default_page:
            print(f"  ERROR: the chart query value was reflected unencoded, default_page={web.default_page!r}")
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
        print("Test: the Modern PredHeat charts return the classic charts' series")
        with patch.object(my_predbat, "get_arg", return_value=True):
            payloads = {name: json.loads(asyncio.run(web.html_api_chart_data(SimpleNamespace(query={"chart": name}))).text) for name in ("predheat", "predheat_cost", "predheat_calibration")}
        for name, payload in payloads.items():
            if payload["chart"] != name or not payload["ready"]:
                print(f"  ERROR: the {name} chart should be ready, got {payload}")
                failed += 1
        series = payloads["predheat"]["series"]
        if series["heat_to"] != {stamp_1h: None, stamp_2h: 21.0} or series["energy_forecast"] != {stamp_1h: 2.5, stamp_2h: 3.0} or list(series["energy_actual"].values()) != [1.5]:
            print(f"  ERROR: the PredHeat chart JSON should carry heating energy, and null while the heating is off, got {series}")
            failed += 1
        cost = payloads["predheat_cost"]
        if cost["series"] != {"cost_actual": {stamp_1h: 5.0}, "cost_forecast": {stamp_1h: 10.0, stamp_2h: 20.0}} or cost["unit"] != my_predbat.currency_symbols[1]:
            print(f"  ERROR: the PredHeat cost chart JSON should plot cost_today and cost in the minor currency unit, got {cost}")
            failed += 1
        series = payloads["predheat_calibration"]["series"]
        if [datetime.fromisoformat(stamp) for stamp in series["internal_h1"]] != [my_predbat.midnight_utc + timedelta(hours=2)] or list(series["internal_h1"].values()) != [19.9]:
            print(f"  ERROR: a +1h prediction recorded at 01:00 should be drawn at 02:00 in the chart JSON, got {series['internal_h1']}")
            failed += 1
        if set(series) != {"internal_actual", "external_actual", "target_actual", "volume_actual", "energy_actual", "internal_h1", "internal_h2", "internal_h8", "energy_h1", "energy_h8"}:
            print(f"  ERROR: the calibration chart JSON has the wrong series: {sorted(series)}")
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
