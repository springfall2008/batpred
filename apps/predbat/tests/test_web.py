# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""Tests for web.py: the pure helpers (chart maths, YAML path editing, entity filters,
introspection, value helpers) and the HTTP handlers the dashboard routes reach.

The pure helpers are called on a WebInterface created with __new__ - no __init__, no listener, no
Home Assistant connection - wiring only the attributes each helper actually touches (now_utc,
currency_symbols, get_state_wrapper, log, base). Timestamps handed to the date-bucketing helpers
sit at UTC hours 00-09, the window in which Europe/London (GMT in December) and Pacific/Kiritimati
(UTC+14, no DST) agree on the local calendar date, so the assertions hold under either TZ without
touching the wall clock.

The handler tests build a real WebInterface over the my_predbat fixture and drive it with a fake
request carrying only the query/form/JSON body each handler reads. Handlers that write apps.yaml
run chdir'd into a fixed scratch directory (cleared on entry, never deleted) so the tracked
coverage/apps.yaml is never touched; the cwd is restored in a finally block.
"""

import asyncio
import gzip
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web as aiohttp_web
from aiohttp.test_utils import TestClient, TestServer

from const import TIME_FORMAT
from marginal import MARGINAL_EXTRA_KWH_LEVEL_NAMES, MARGINAL_EXTRA_KWH_LEVELS
from utils import SECRET_MASK, is_secret_key, parse_yaml_path
import web as web_module
from web import BROWSE_PREVIEW_MAX_BYTES, WebInterface, YAML, subtract_series


def _bare_web():
    """Create a WebInterface without running __init__, for calling the pure helpers on it."""
    return WebInterface.__new__(WebInterface)


def _log_collector():
    """Return a list that collects everything a test's stubbed self.log() call receives."""
    return []


def test_subtract_series_nearest_matching(my_predbat):
    """subtract_series() pairs each base point with the nearest subtract sample, clamped at zero."""
    failed = False
    print("**** Testing subtract_series nearest-time matching ****")

    # Either side empty means there is nothing to subtract.
    if subtract_series({}, {"2026-12-01T00:00:00+00:00": 1.0}) != {}:
        print("ERROR: an empty base should subtract to nothing")
        failed = True
    if subtract_series({"2026-12-01T00:00:00+00:00": 1.0}, {}) != {}:
        print("ERROR: an empty subtract series should leave the base alone")
        failed = True

    base = {"2026-12-01T00:00:00+00:00": 10.0}
    # An exact-time match subtracts cleanly.
    got = subtract_series(base, {"2026-12-01T00:00:00+00:00": 4.0})
    if got != {"2026-12-01T00:00:00+00:00": 6.0}:
        print("ERROR: exact-time match should subtract: {}".format(got))
        failed = True
    # A sample two minutes away is within the default 300s gap and is the nearest evidence.
    got = subtract_series(base, {"2026-12-01T00:02:00+00:00": 4.0})
    if got != {"2026-12-01T00:00:00+00:00": 6.0}:
        print("ERROR: a sample inside max_gap_seconds should be subtracted: {}".format(got))
        failed = True
    # The same sample beyond the gap is not evidence of anything, so nothing is subtracted.
    got = subtract_series(base, {"2026-12-01T00:02:00+00:00": 4.0}, max_gap_seconds=60)
    if got != {"2026-12-01T00:00:00+00:00": 10.0}:
        print("ERROR: a sample beyond max_gap_seconds should be ignored: {}".format(got))
        failed = True
    # The gap boundary itself counts (the match is <=, not <).
    got = subtract_series(base, {"2026-12-01T00:05:00+00:00": 4.0}, max_gap_seconds=300)
    if got != {"2026-12-01T00:00:00+00:00": 6.0}:
        print("ERROR: a sample exactly at max_gap_seconds should be subtracted: {}".format(got))
        failed = True
    # One sensor momentarily exceeding the other reads as nothing left, never negative power.
    got = subtract_series({"2026-12-01T00:00:00+00:00": 2.0}, {"2026-12-01T00:00:00+00:00": 5.0})
    if got != {"2026-12-01T00:00:00+00:00": 0.0}:
        print("ERROR: subtraction should clamp at zero: {}".format(got))
        failed = True
    # Nearest means nearest: with samples either side of the base point the closer one wins.
    got = subtract_series(base, {"2026-11-30T23:58:20+00:00": 1.0, "2026-12-01T00:03:20+00:00": 2.0})
    if got != {"2026-12-01T00:00:00+00:00": 9.0}:
        print("ERROR: the nearer of two samples should win: {}".format(got))
        failed = True
    # Results are rounded to 4 decimal places and keyed by the base timestamp strings.
    got = subtract_series({"2026-12-01T00:00:00+00:00": 1.0}, {"2026-12-01T00:00:00+00:00": 0.3333333})
    if got != {"2026-12-01T00:00:00+00:00": 0.6667}:
        print("ERROR: results should be dp4 rounded: {}".format(got))
        failed = True

    if not failed:
        print("✓ Test passed: subtract_series matches on nearest time, clamps and rounds")
    return failed


def test_daily_chart_math_helpers(my_predbat):
    """subtract_daily, history_daily_at_hour, average_cost_window and rolling_7d_average bucket maths."""
    failed = False
    print("**** Testing the daily chart maths helpers ****")
    w = _bare_web()

    # subtract_daily() subtracts by key, keeping base-only keys at their own value.
    got = w.subtract_daily({"a": 10, "b": 5}, {"a": 4, "z": 1})
    if got != {"a": 6, "b": 5}:
        print("ERROR: subtract_daily should subtract matching keys only: {}".format(got))
        failed = True
    if w.subtract_daily({"a": 1}, {}) != {"a": 1}:
        print("ERROR: subtract_daily with an empty second series should pass the first through")
        failed = True

    # history_daily_at_hour(): every record at a UTC hour 00-09 lands on the same local date under
    # both London and Kiritimati, and the last record of a day wins.
    history = [
        {"last_updated": "2026-12-01T05:00:00+00:00", "state": "1.5"},
        {"last_updated": "2026-12-01T06:00:00+00:00", "state": "2.5"},
        {"last_updated": "2026-12-02T05:30:00+00:00", "state": "3.5"},
        {"last_updated": "2026-12-02T05:45:00+00:00", "state": None},
        {"last_updated": "2026-12-03T05:00:00+00:00", "state": "unavailable"},
        {"last_updated": "2026-12-03T06:00:00+00:00", "state": "unknown"},
        {"last_updated": "2026-12-03T07:00:00+00:00", "state": "abc"},
        {"last_updated": "2026-12-04T05:00:00+00:00"},
        {"last_updated": "not-a-date", "state": "1.0"},
    ]
    got = w.history_daily_at_hour(history, hour_limit=24)
    if got != {"2026-12-01": 2.5, "2026-12-02": 3.5}:
        print("ERROR: history_daily_at_hour should keep the last numeric state of each day: {}".format(got))
        failed = True
    # hour_limit=0 filters every record (hour >= 0 always holds).
    if w.history_daily_at_hour(history, hour_limit=0) != {}:
        print("ERROR: hour_limit=0 should filter every record")
        failed = True
    # The non-list, empty and wrapped-list shapes.
    if w.history_daily_at_hour([]) != {}:
        print("ERROR: an empty history should give no days")
        failed = True
    if w.history_daily_at_hour("not a list") != {}:
        print("ERROR: a non-list history should give no days")
        failed = True
    if w.history_daily_at_hour([history], hour_limit=24) != {"2026-12-01": 2.5, "2026-12-02": 3.5}:
        print("ERROR: a history wrapped in a list should unwrap to the same days")
        failed = True

    # average_cost_window(): today is excluded, the window counts back from yesterday. The fixed
    # now_utc sits at 05:00 UTC, a local date both test TZs agree on. now_utc and currency_symbols
    # are read-only properties delegating to the base, so the base is stood in for here.
    w.base = SimpleNamespace(now_utc=datetime(2026, 12, 6, 5, 0, tzinfo=timezone.utc))
    daily = {"2026-12-05": 10.0, "2026-12-04": 20.0, "2026-11-30": 99.0, "2026-12-06": 77.0}
    got = w.average_cost_window(daily, 2)
    if got != (15.0, 2):
        print("ERROR: average_cost_window(days=2) should average yesterday and the day before: {}".format(got))
        failed = True
    got = w.average_cost_window(daily, 10)
    if got != (43.0, 3):
        print("ERROR: average_cost_window(days=10) should include 2026-11-30 and exclude today: {}".format(got))
        failed = True
    if w.average_cost_window(daily, 0) != (None, 0):
        print("ERROR: average_cost_window(days=0) should report no data")
        failed = True
    if w.average_cost_window({}, 5) != (None, 0):
        print("ERROR: an empty window should report no data")
        failed = True

    # rolling_7d_average(): trailing seven-day mean per day, dp2 rounded, unparseable keys skipped.
    # Dec 7's window reaches back seven days, so it averages Dec 7, 3, 2 and 1: (7+30+20+10)/4 = 16.75.
    pence = {"2026-12-01": 10.0, "2026-12-02": 20.0, "2026-12-03": 30.0, "2026-12-07": 7.0, "not-a-date": 5.0}
    got = w.rolling_7d_average(pence)
    if got != {"2026-12-01": 10.0, "2026-12-02": 15.0, "2026-12-03": 20.0, "2026-12-07": 16.75}:
        print("ERROR: rolling_7d_average should average the trailing window of each day: {}".format(got))
        failed = True
    if w.rolling_7d_average({}) != {}:
        print("ERROR: rolling_7d_average of nothing should be nothing")
        failed = True
    # dp2 rounding: seven days of 10, 20, 30 and four 1s average 64/7 = 9.142857 -> 9.14.
    pence = {"2026-12-0{}".format(d): 10.0 if d == 1 else (20.0 if d == 2 else (30.0 if d == 3 else 1.0)) for d in range(1, 8)}
    got = w.rolling_7d_average(pence)
    if got.get("2026-12-07") != 9.14:
        print("ERROR: rolling_7d_average should dp2 round the trailing mean: {}".format(got.get("2026-12-07")))
        failed = True

    if not failed:
        print("✓ Test passed: the daily chart maths helpers bucket, average and round correctly")
    return failed


def test_state_color_and_pounds(my_predbat):
    """get_state_color() maps known states and hashes the rest; to_pounds() formats and pads a cost."""
    failed = False
    print("**** Testing get_state_color and to_pounds ****")
    w = _bare_web()

    if w.get_state_color("on") != "#4CAF50":
        print("ERROR: 'on' should be green")
        failed = True
    if w.get_state_color("OFF") != "#9E9E9E":
        print("ERROR: state matching should be case insensitive")
        failed = True
    if w.get_state_color("charging") != "#FFC107":
        print("ERROR: 'charging' should be amber")
        failed = True
    if w.get_state_color("discharging") != "#03A9F4":
        print("ERROR: 'discharging' should be light blue")
        failed = True
    # An unmapped state hashes: sum(ord) of "xyz" is 363, 363*137 % 360 is 51.
    if w.get_state_color("xyz") != "hsl(51, 65%, 50%)":
        print("ERROR: an unmapped state should hash to a deterministic hsl colour: {}".format(w.get_state_color("xyz")))
        failed = True
    # A numeric state goes through str() too: ord("5") is 53, 53*137 % 360 is 61.
    if w.get_state_color(5) != "hsl(61, 65%, 50%)":
        print("ERROR: a numeric state should hash like any other string: {}".format(w.get_state_color(5)))
        failed = True

    # currency_symbols is a read-only property delegating to the base, so the base is stood in for.
    w.base = SimpleNamespace(currency_symbols=["£"])
    # 100p is "£1.00", five characters, right-padded to six with a non-breaking space.
    if w.to_pounds(100) != "&nbsp;£1.00":
        print("ERROR: to_pounds should pad and non-break the space: {!r}".format(w.to_pounds(100)))
        failed = True
    # A long cost needs no padding and keeps no space to convert.
    if w.to_pounds(1234567) != "£12345.67":
        print("ERROR: to_pounds should leave a long cost unpadded: {!r}".format(w.to_pounds(1234567)))
        failed = True
    for falsy in (0, None, "", 0.0):
        if w.to_pounds(falsy) != "":
            print("ERROR: to_pounds of a falsy cost should be empty: {!r}".format(w.to_pounds(falsy)))
            failed = True

    if not failed:
        print("✓ Test passed: state colours and pound formatting behave")
    return failed


def test_yaml_path_editing_helpers(my_predbat):
    """The dot-notation YAML path helpers: split, navigate, sort, parse, update, add and delete."""
    failed = False
    print("**** Testing the YAML path editing helpers ****")
    w = _bare_web()

    # parse_yaml_path() breaks a path into keys, each list index on its own.
    cases = [
        ("battery_charge_low[0].foo", ["battery_charge_low", "[0]", "foo"]),
        ("foo[0][1]", ["foo", "[0]", "[1]"]),
        ("a.b.c", ["a", "b", "c"]),
        ("plain[]", ["plain", "[]"]),
        ("predheat.curve.14.5", ["predheat", "curve", "14.5"]),
        ("predheat.curve.-0.5", ["predheat", "curve", "-0.5"]),
        ("list[0].1.name", ["list", "[0]", "1", "name"]),
    ]
    for path, want in cases:
        got = parse_yaml_path(path)
        if got != want:
            print("ERROR: parse_yaml_path({!r}) gave {} want {}".format(path, got, want))
            failed = True

    # _yaml_path_index() reads the integer out of a '[n]' key and refuses anything else.
    if w._yaml_path_index("[2]", "p") != 2:
        print("ERROR: _yaml_path_index should parse '[2]'")
        failed = True
    try:
        w._yaml_path_index("[x]", "p")
        print("ERROR: _yaml_path_index should reject a non-numeric index")
        failed = True
    except KeyError:
        pass

    # _navigate_yaml_path() walks all but the last key and returns the containing structure.
    data = {"battery": {"charge_low": [10, 20]}, "flag": True}
    got = w._navigate_yaml_path(data, parse_yaml_path("battery.charge_low[0]"), "battery.charge_low[0]")
    if got != [10, 20]:
        print("ERROR: _navigate_yaml_path should return the list holding the final key: {}".format(got))
        failed = True
    try:
        w._navigate_yaml_path(data, ["battery", "missing", "x"], "battery.missing.x")
        print("ERROR: _navigate_yaml_path should raise KeyError for a missing key")
        failed = True
    except KeyError as e:
        if "not found" not in str(e):
            print("ERROR: missing-key KeyError should say so: {}".format(e))
            failed = True
    try:
        w._navigate_yaml_path(data, ["battery", "charge_low", "[5]", "x"], "battery.charge_low[5].x")
        print("ERROR: _navigate_yaml_path should raise KeyError for an out-of-range index")
        failed = True
    except KeyError as e:
        if "out of range" not in str(e):
            print("ERROR: index KeyError should say out of range: {}".format(e))
            failed = True

    # _yaml_path_sort_key() orders deeper paths and higher indices last.
    got = sorted(["b[1]", "a", "b[0]"], key=w._yaml_path_sort_key)
    if got != ["a", "b[0]", "b[1]"]:
        print("ERROR: _yaml_path_sort_key should order paths as a, b[0], b[1]: {}".format(got))
        failed = True
    key = w._yaml_path_sort_key("b[1]")
    if key != [(1, 0, "b"), (0, 1, "")]:
        print("ERROR: _yaml_path_sort_key should build the documented tuple key: {}".format(key))
        failed = True

    # _parse_yaml_fragment() parses a scalar or a block of key: value lines, refusing empty input.
    if w._parse_yaml_fragment("42") != 42:
        print("ERROR: a scalar fragment should parse to its value")
        failed = True
    if w._parse_yaml_fragment("a: 1\nb: two") != {"a": 1, "b": "two"}:
        print("ERROR: a block fragment should parse to a mapping")
        failed = True
    for empty in ("", "# only a comment"):
        try:
            w._parse_yaml_fragment(empty)
            print("ERROR: an empty fragment should raise ValueError")
            failed = True
        except ValueError:
            pass

    # _delete_nested_yaml_value() removes a list item or a dictionary key, and refuses bad paths.
    data = {"battery": {"charge_low": [10, 20]}, "flag": True}
    w._delete_nested_yaml_value(data, "battery.charge_low[0]")
    if data["battery"]["charge_low"] != [20]:
        print("ERROR: delete should remove the indexed list item: {}".format(data))
        failed = True
    w._delete_nested_yaml_value(data, "flag")
    if "flag" in data:
        print("ERROR: delete should remove the dictionary key")
        failed = True
    for bad_path in ("battery.charge_low[5]", "battery.missing"):
        try:
            w._delete_nested_yaml_value(data, bad_path)
            print("ERROR: delete of {!r} should raise KeyError".format(bad_path))
            failed = True
        except KeyError:
            pass

    # _add_nested_yaml_value() appends to a list with '[]' and sets a new dictionary key.
    data = {"battery": {"charge_low": [10]}, "new_key": None}
    del data["new_key"]
    w._add_nested_yaml_value(data, "battery.charge_low[]", 20)
    if data["battery"]["charge_low"] != [10, 20]:
        print("ERROR: add with '[]' should append to the list: {}".format(data))
        failed = True
    w._add_nested_yaml_value(data, "fresh", 1)
    if data.get("fresh") != 1:
        print("ERROR: add should set a new dictionary key")
        failed = True
    # A point added to a table keyed by numbers must be keyed by a number too, as YAML reads it, or it can't be sorted
    data = {"predheat": {"curve": {-20: 45.0, 20: 25.0}}, "names": {"a": 1}}
    w._add_nested_yaml_value(data, "predheat.curve.-3", 40.0)
    # Anywhere else a name made of digits, such as a serial, stays as it was typed
    w._add_nested_yaml_value(data, "names.0123", 2)
    if sorted(data["predheat"]["curve"]) != [-20, -3, 20] or list(data["names"]) != ["a", "0123"]:
        print("ERROR: add should give the key of a table as a number: {}".format(data))
        failed = True
    # The heating curve takes points between whole numbers, which can then be changed and deleted
    data = {"predheat": {"weather_compensation": {-20: 45.0, 14: 30.0}}}
    w._add_nested_yaml_value(data, "predheat.weather_compensation.14.5", 29.0)
    w._add_nested_yaml_value(data, "predheat.weather_compensation.-0.5", 38.0)
    w._update_nested_yaml_value(data, "predheat.weather_compensation.14.5", 28.0)
    w._delete_nested_yaml_value(data, "predheat.weather_compensation.-0.5")
    if data != {"predheat": {"weather_compensation": {-20: 45.0, 14: 30.0, 14.5: 28.0}}}:
        print("ERROR: a point such as 14.5 should be added, changed and deleted: {}".format(data))
        failed = True
    for bad_path in ("battery.charge_low[0]", "flag", "battery.charge_low.0", "curve.20", "predheat.heat_pump_efficiency.20.5"):
        data2 = {"battery": {"charge_low": [10]}, "flag": True, "curve": {20: 25.0}, "predheat": {"heat_pump_efficiency": {20: 4.0}}}
        try:
            w._add_nested_yaml_value(data2, bad_path, 1)
            print("ERROR: add of {!r} should raise KeyError".format(bad_path))
            failed = True
        except KeyError:
            pass

    # _update_nested_yaml_value() sets a dictionary key or a list index, and converts a bare
    # numeric final key to an int when the mapping is keyed by integers.
    data = {"battery": {"charge_low": [10, 20]}, "flag": True}
    w._update_nested_yaml_value(data, "battery.charge_low[1]", 30)
    w._update_nested_yaml_value(data, "flag", False)
    if data != {"battery": {"charge_low": [10, 30]}, "flag": False}:
        print("ERROR: update should set the addressed value: {}".format(data))
        failed = True
    int_keyed = {0: "v"}
    w._update_nested_yaml_value(int_keyed, "0", "w")
    if int_keyed != {0: "w"}:
        print("ERROR: update should convert a numeric final key to int: {}".format(int_keyed))
        failed = True
    for bad in ({"battery": {"charge_low": [10]}}, "battery.charge_low[5]", "battery.charge_low.missing"):
        if isinstance(bad, dict):
            data3 = bad
            path = "battery.charge_low[5]"
        else:
            data3 = {"battery": {"charge_low": [10]}}
            path = bad
        try:
            w._update_nested_yaml_value(data3, path, 1)
            print("ERROR: update of {!r} should raise KeyError".format(path))
            failed = True
        except KeyError:
            pass
    try:
        w._update_nested_yaml_value({1: "v"}, "0", "w")
        print("ERROR: update with an unmatched numeric key should raise KeyError")
        failed = True
    except KeyError:
        pass

    # _validate_compare_list() refuses exactly what compare.py's check_compare_list() skips.
    w._validate_compare_list([{"id": "a", "name": "A"}])
    w._validate_compare_list([])
    bad_lists = [
        ([{"id": "", "name": "A"}], "requires a non-empty 'id'"),
        ([{"id": "a", "name": "A"}, {"id": "a", "name": "B"}], "duplicate id"),
        ([{"id": "a", "name": ""}], "requires a non-empty 'name'"),
        ([{"id": "a", "name": "A", "config": [1]}], "isn't a set"),
        ("not a list", "must be a list"),
    ]
    for compare_list, phrase in bad_lists:
        try:
            w._validate_compare_list(compare_list)
            print("ERROR: _validate_compare_list should refuse {!r}".format(compare_list))
            failed = True
        except ValueError as e:
            if phrase not in str(e):
                print("ERROR: ValueError for {!r} should mention {!r}: {}".format(compare_list, phrase, e))
                failed = True

    if not failed:
        print("✓ Test passed: the YAML path editing helpers split, navigate and mutate correctly")
    return failed


def test_entity_filter_helpers(my_predbat):
    """count_entities_matching_filter and get_entities_matching_filter filter the HA entity set."""
    failed = False
    print("**** Testing the entity filter helpers ****")
    w = _bare_web()
    logs = _log_collector()
    w.log = logs.append

    states = {
        "sensor.task6_a": {"state": 5, "attributes": {"unit_of_measurement": "kWh", "friendly_name": "A"}},
        "sensor.task6_b": {"state": "on", "attributes": {}},
        "switch.task6_c": {"state": "off", "attributes": {"friendly_name": "C"}},
    }
    w.get_state_wrapper = lambda *args, **kwargs: states

    if w.count_entities_matching_filter("sensor.") != 2:
        print("ERROR: the filter should count two sensor entities")
        failed = True
    if w.count_entities_matching_filter("task6") != 3:
        print("ERROR: the filter should count all three task6 entities")
        failed = True
    if w.count_entities_matching_filter("nothing_matches") != 0:
        print("ERROR: a filter matching nothing should count zero")
        failed = True

    got = w.get_entities_matching_filter("sensor.")
    want = [
        {"entity_id": "sensor.task6_a", "state": "5", "unit_of_measurement": "kWh", "friendly_name": "A"},
        {"entity_id": "sensor.task6_b", "state": "on", "unit_of_measurement": "", "friendly_name": "sensor.task6_b"},
    ]
    if got != want:
        print("ERROR: get_entities_matching_filter should sort and shape the matches: {}".format(got))
        failed = True
    if w.get_entities_matching_filter("nothing_matches") != []:
        print("ERROR: a filter matching nothing should give an empty list")
        failed = True

    # An exception from the HA interface is logged, not raised: both helpers fall back to nothing.
    def raiser(*args, **kwargs):
        raise RuntimeError("task6 filter explosion")

    w.get_state_wrapper = raiser
    if w.count_entities_matching_filter("sensor.") != 0:
        print("ERROR: a raising get_state_wrapper should count zero")
        failed = True
    if w.get_entities_matching_filter("sensor.") != []:
        print("ERROR: a raising get_state_wrapper should give an empty list")
        failed = True
    if not any("Error counting entities" in line for line in logs):
        print("ERROR: the count exception should be logged: {}".format(logs))
        failed = True
    if not any("Error getting entities" in line for line in logs):
        print("ERROR: the list exception should be logged: {}".format(logs))
        failed = True

    if not failed:
        print("✓ Test passed: the entity filter helpers count, shape and survive errors")
    return failed


def test_editable_secret_and_raw_value_helpers(my_predbat):
    """is_editable_value, secret_row_attr and resolve_value_raw: the editor's small value rules."""
    failed = False
    print("**** Testing is_editable_value, secret_row_attr and resolve_value_raw ****")
    w = _bare_web()

    # is_editable_value(): scalars and strings are editable, an empty list is not, a list is
    # editable when any item is, and a mapping or None never is.
    for value in (True, 1, 1.5, "text"):
        if not w.is_editable_value(value):
            print("ERROR: {!r} should be editable".format(value))
            failed = True
    for value in ([], [None], {}, None):
        if w.is_editable_value(value):
            print("ERROR: {!r} should not be editable".format(value))
            failed = True
    for value in ([1], ["text"], [None, 2]):
        if not w.is_editable_value(value):
            print("ERROR: {!r} should be editable".format(value))
            failed = True

    # secret_row_attr(): only a masked value under a secret key name flags the row, and the flag
    # carries the caller's quote character around a literal 1.
    if w.secret_row_attr("task6_api_key", SECRET_MASK, '"') != ' data-secret="1"':
        print("ERROR: a masked secret should flag with double quotes: {!r}".format(w.secret_row_attr("task6_api_key", SECRET_MASK, '"')))
        failed = True
    if w.secret_row_attr("task6_password", SECRET_MASK, "'") != " data-secret='1'":
        print("ERROR: a masked secret should flag with single quotes: {!r}".format(w.secret_row_attr("task6_password", SECRET_MASK, "'")))
        failed = True
    if w.secret_row_attr("task6_plain", SECRET_MASK, '"') != "":
        print("ERROR: a non-secret key should not flag")
        failed = True
    if w.secret_row_attr("task6_api_key", "real value", '"') != "":
        print("ERROR: an unmasked value should not flag")
        failed = True
    if not is_secret_key("task6_api_key") or is_secret_key("task6_plain"):
        print("ERROR: is_secret_key should agree with the row flagging above")
        failed = True

    # resolve_value_raw(): a string holding braces is filled in from the args, lists and dicts
    # recurse, everything else passes through untouched - as does a string that can't be filled in,
    # and one that names a credential.
    w.base = SimpleNamespace(args={"name": "abc", "outer": "{name}", "task6_api_key": "sk-task6", "task6_brace": "a}b"})
    for value, expected in (
        ("x {name}", "x abc"),
        ("{outer}", "abc"),
        ("plain", "plain"),
        (["{name}", 5, None], ["abc", 5, None]),
        ({"k": "{name}"}, {"k": "abc"}),
        (5, 5),
        (None, None),
        ("{task6_missing}", "{task6_missing}"),
        ("{0}", "{0}"),
        ("abc{def", "abc{def"),
        ("{task6_api_key}", "{task6_api_key}"),
        ("{name.foo}", "{name.foo}"),
        ("{name[foo]}", "{name[foo]}"),
        ("{task6_brace}", "a}b"),
    ):
        found = w.resolve_value_raw("task6_arg", value)
        if found != expected:
            print("ERROR: resolve_value_raw({!r}) should be {!r}, got {!r}".format(value, expected, found))
            failed = True

    if not failed:
        print("✓ Test passed: the editable/secret/raw-value helpers behave")
    return failed


def test_object_introspection_helpers(my_predbat):
    """_object_to_yaml_dict, _get_object_members and _analyze_value: the internals browser's data."""
    failed = False
    print("**** Testing the object introspection helpers ****")
    w = _bare_web()
    logs = _log_collector()
    w.log = logs.append

    # Primitives pass straight through and None stays None.
    if w._object_to_yaml_dict(None) is not None or w._object_to_yaml_dict("s") != "s":
        print("ERROR: primitives should pass through _object_to_yaml_dict")
        failed = True
    if w._object_to_yaml_dict(5) != 5 or w._object_to_yaml_dict(True) is not True or w._object_to_yaml_dict(1.5) != 1.5:
        print("ERROR: numeric and boolean primitives should pass through")
        failed = True

    # A nested structure is converted recursively.
    if w._object_to_yaml_dict({"a": [1, {"b": 2}]}) != {"a": [1, {"b": 2}]}:
        print("ERROR: nested structures should convert recursively")
        failed = True

    # max_depth cuts the recursion off with a marker.
    if w._object_to_yaml_dict({"a": {"b": 1}}, max_depth=1) != {"a": "<max depth 1 reached>"}:
        print("ERROR: max_depth should stop the recursion: {}".format(w._object_to_yaml_dict({"a": {"b": 1}}, max_depth=1)))
        failed = True

    # A circular reference is detected rather than looping forever.
    circular = {}
    circular["self"] = circular
    if w._object_to_yaml_dict(circular) != {"self": "<circular reference to dict>"}:
        print("ERROR: a circular reference should be marked: {}".format(w._object_to_yaml_dict(circular)))
        failed = True

    # Lists and dicts are capped at 100 items.
    if len(w._object_to_yaml_dict(list(range(150)))) != 100:
        print("ERROR: long lists should be capped at 100 items")
        failed = True
    if len(w._object_to_yaml_dict({i: i for i in range(150)})) != 100:
        print("ERROR: long dicts should be capped at 100 keys")
        failed = True

    # An object's public attributes become the mapping; private ones are skipped.
    class Task6Thing:
        """A stand-in object with public and private attributes."""

        def __init__(self):
            """Set one public and one private attribute."""
            self.pub = 1
            self._priv = 2

    got = w._object_to_yaml_dict(Task6Thing())
    if got != {"pub": 1}:
        print("ERROR: public attributes should convert, private ones skipped: {}".format(got))
        failed = True

    class Task6Empty:
        """A stand-in object whose __dict__ is empty."""

    got = w._object_to_yaml_dict(Task6Empty())
    if got != "<Task6Empty object>":
        print("ERROR: an attribute-less object should fall back to a type marker: {!r}".format(got))
        failed = True

    # An object with no __dict__ at all falls back to str(), truncated past 200 characters.
    class Task6Slotted:
        """A slotted stand-in with no instance dictionary."""

        __slots__ = ()

    if not isinstance(w._object_to_yaml_dict(Task6Slotted()), str):
        print("ERROR: a slotted object should fall back to its string form")
        failed = True

    class Task6LongStr:
        """A slotted stand-in whose str() is longer than the fallback truncation limit."""

        __slots__ = ()

        def __str__(self):
            """Return a 300-character string."""
            return "x" * 300

    got = w._object_to_yaml_dict(Task6LongStr())
    if got != "x" * 200 + "...":
        print("ERROR: a long fallback string should be truncated with an ellipsis: {!r}".format(got[:20]))
        failed = True

    class Task6BadStr:
        """A slotted stand-in whose str() raises."""

        __slots__ = ()

        def __str__(self):
            """Raise, so the fallback's own guard takes over."""
            raise ValueError("task6 bad str")

    if w._object_to_yaml_dict(Task6BadStr()) != "<Task6BadStr>":
        print("ERROR: an unprintable object should fall back to its type name")
        failed = True

    # _get_object_members(): dicts give sorted members, lists give '[i]' keys, objects give the
    # public non-callable attributes, and a dictionary that raises on keys() is logged not raised.
    members = w._get_object_members({"b": 1, "a": {"x": 1}}, "")
    if [m["key"] for m in members] != ["a", "b"]:
        print("ERROR: dict members should be sorted by key: {}".format(members))
        failed = True
    if members[0]["type"] != "dict" or members[0]["expandable"] is not True or members[0]["size"] != 1:
        print("ERROR: the nested dict member should report type, expandable and size: {}".format(members[0]))
        failed = True
    if len(w._get_object_members({i: i for i in range(150)}, "")) != 101:
        print("ERROR: a 150-key dict should give 100 members plus the '...' info row")
        failed = True
    members = w._get_object_members([1, "s"], "p")
    if [m["key"] for m in members] != ["[0]", "[1]"]:
        print("ERROR: list members should be indexed: {}".format(members))
        failed = True
    if members[0]["path"] != "p::[0]":
        print("ERROR: member paths should join with :: when a path is given: {}".format(members[0]))
        failed = True
    members = w._get_object_members(Task6Thing(), "")
    if [m["key"] for m in members] != ["pub"]:
        print("ERROR: object members should expose only public non-callable attributes: {}".format(members))
        failed = True

    class Task6BadDict(dict):
        """A dictionary whose keys() raises, to exercise the members' outer guard."""

        def keys(self):
            """Raise instead of returning the keys."""
            raise ValueError("task6 bad dict")

    members = w._get_object_members(Task6BadDict(), "")
    if len(members) != 1 or members[0]["type"] != "error":
        print("ERROR: a raising keys() should give one error member: {}".format(members))
        failed = True
    if not any("Error getting object members" in line for line in logs):
        print("ERROR: the members exception should be logged: {}".format(logs))
        failed = True

    # _analyze_value(): the display shapes for each value kind.
    got = w._analyze_value("k", {"a": 1}, "")
    if got["type"] != "dict" or got["value"] != "{1 items}" or got["expandable"] is not True or got["size"] != 1 or got["path"] != "k":
        print("ERROR: dict analysis should report the documented shape: {}".format(got))
        failed = True
    got = w._analyze_value("k", {"a": 1}, "p")
    if got["path"] != "p::k":
        print("ERROR: analysis should join path and key with ::")
        failed = True
    got = w._analyze_value("k", {}, "")
    if got["expandable"] is not False or got["value"] != "{0 items}" or got["size"] != 0:
        print("ERROR: an empty dict should be non-expandable with size 0: {}".format(got))
        failed = True
    got = w._analyze_value("k", [1, 2], "")
    if got["value"] != "[2 items]" or got["size"] != 2:
        print("ERROR: list analysis should report the item count: {}".format(got))
        failed = True
    got = w._analyze_value("k", Task6Thing(), "")
    if got["value"] != "<Task6Thing object>" or got["expandable"] is not True:
        print("ERROR: an object should display as a type marker: {}".format(got))
        failed = True
    if w._analyze_value("k", "short", "")["value"] != "short":
        print("ERROR: a short string should display as itself")
        failed = True
    got = w._analyze_value("k", "y" * 150, "")
    if got["value"] != "y" * 100 + "...":
        print("ERROR: a long string should be truncated to 100 characters plus an ellipsis")
        failed = True
    if w._analyze_value("k", True, "")["value"] is not True:
        print("ERROR: a boolean should display as itself, not as a string")
        failed = True
    if w._analyze_value("k", None, "")["value"] is not None:
        print("ERROR: None should display as None")
        failed = True
    got = w._analyze_value("k", {1, 2}, "")
    if got["type"] != "set" or not isinstance(got["value"], str):
        print("ERROR: an exotic type should fall back to its string form: {}".format(got))
        failed = True

    # The guard rails around hostile values: an attribute access that raises, a dict key that will
    # not stringify, a property that explodes and a mapping whose __getitem__ raises are each caught
    # where they are converted and reported as an error member rather than escaping to the caller.
    class Task6ExplodingGetattr:
        """A slotted stand-in whose __getattr__ raises for anything not defined on the class."""

        __slots__ = ()

        def __getattr__(self, name):
            """Raise instead of answering, so even hasattr() propagates the exception."""
            raise ValueError("task6 exploding getattr")

    exploding = Task6ExplodingGetattr()
    got = w._object_to_yaml_dict([exploding])
    if got != ["<error at index 0: ValueError>"]:
        print("ERROR: a list item that raises on conversion should be marked in place: {}".format(got))
        failed = True
    members = w._get_object_members([exploding], "")
    if len(members) != 1 or members[0]["type"] != "error" or members[0]["key"] != "[0]":
        print("ERROR: a raising list item should give one error member: {}".format(members))
        failed = True

    class Task6UnprintableKey:
        """A slotted stand-in whose str() raises, so a dict key holding it cannot be stringified."""

        __slots__ = ()

        def __str__(self):
            """Raise instead of returning a string."""
            raise ValueError("task6 unprintable key")

    got = w._object_to_yaml_dict({Task6UnprintableKey(): 1})
    if len(got) != 1 or not all(str(key).startswith("<unprintable_key_") for key in got) or list(got.values())[0] != "<error: ValueError>":
        print("ERROR: an unprintable dict key should fall back to a hash marker: {}".format(got))
        failed = True

    class Task6EvilAttrs:
        """A stand-in object whose public attribute holds a value that raises when converted."""

        def __init__(self, evil):
            """Store the hostile value as a public attribute."""
            self.evil = evil

    got = w._object_to_yaml_dict(Task6EvilAttrs(exploding))
    if got != {"evil": "<error: ValueError>"}:
        print("ERROR: an attribute that raises on conversion should be marked in place: {}".format(got))
        failed = True

    class Task6BadGetItem(dict):
        """A dictionary whose __getitem__ raises, to exercise the members' per-key guard."""

        def __getitem__(self, key):
            """Raise instead of returning the value."""
            raise ValueError("task6 bad getitem")

    members = w._get_object_members(Task6BadGetItem(a=1), "")
    if len(members) != 1 or members[0]["type"] != "error" or members[0]["key"] != "a":
        print("ERROR: a raising __getitem__ should give one error member: {}".format(members))
        failed = True

    class Task6BadProp:
        """A stand-in whose public property raises on access."""

        __slots__ = ()

        @property
        def bad(self):
            """Raise instead of returning a value."""
            raise ValueError("task6 bad property")

    members = w._get_object_members(Task6BadProp(), "")
    if len(members) != 1 or members[0]["type"] != "error" or members[0]["key"] != "bad":
        print("ERROR: a raising property should give one error member: {}".format(members))
        failed = True

    # A 150-item list is capped at 100 members plus the '...' info row, the same as a long dict.
    if len(w._get_object_members(list(range(150)), "")) != 101:
        print("ERROR: a 150-item list should give 100 members plus the '...' info row")
        failed = True

    # _analyze_value() truncates a long unprintable-via-str object and marks one whose str() raises.
    got = w._analyze_value("k", Task6LongStr(), "")
    if got["value"] != "x" * 100 + "...":
        print("ERROR: analysis should truncate a long string form: {!r}".format(str(got["value"])[:20]))
        failed = True
    got = w._analyze_value("k", Task6BadStr(), "")
    if got["value"] != "<Task6BadStr>":
        print("ERROR: analysis should mark an unprintable value by type: {}".format(got))
        failed = True

    if not failed:
        print("✓ Test passed: the object introspection helpers convert, browse and analyse")
    return failed


SCRATCH_DIR = "/tmp/task6_web_handler_scratch_{}".format(os.getpid())
_MISSING_SENTINEL = object()


def _clear_scratch():
    """Empty the fixed per-process scratch directory the handler tests write into, keeping the directory itself."""
    os.makedirs(SCRATCH_DIR, exist_ok=True)
    for name in os.listdir(SCRATCH_DIR):
        path = os.path.join(SCRATCH_DIR, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)


class _FakeQuery:
    """A minimal stand-in for the aiohttp request query, supporting get() and getall() over plain values."""

    def __init__(self, params=None):
        """Store the query parameters as given."""
        self._params = params or {}

    def get(self, key, default=None):
        """Return the first value stored for the key, or the default."""
        values = self._params.get(key)
        if isinstance(values, list):
            return values[0] if values else default
        return values if values is not None else default

    def getall(self, key, default=None):
        """Return every value stored for the key as a list."""
        values = self._params.get(key)
        if values is None:
            return default
        return values if isinstance(values, list) else [values]

    def __contains__(self, key):
        """Report whether the query carries the key, the way the aiohttp query mapping does."""
        return key in self._params

    def __len__(self):
        """Report the number of query parameters, the way the aiohttp query mapping does."""
        return len(self._params)


class _FakeRequest:
    """A minimal aiohttp request stand-in exposing the query, form and JSON body a handler reads."""

    def __init__(self, query=None, form=None, body=None, headers=None):
        """Store the query mapping and the awaitable json()/post() payloads."""
        self.query = _FakeQuery(query)
        # html_api_plan_data reads request.rel_url.query; the fake exposes the same mapping there.
        self.rel_url = SimpleNamespace(query=self.query)
        self.headers = headers or {}
        self._form = form or {}
        self._body = body

    async def json(self):
        """Return the JSON body the handler would parse."""
        return self._body

    async def post(self):
        """Return the form data the handler would parse."""
        return self._form


class _BadJSONRequest(_FakeRequest):
    """A request stand-in whose JSON body will not parse, for the handlers' invalid-JSON guards."""

    async def json(self):
        """Raise, the way aiohttp does on a body that is not valid JSON."""
        raise ValueError("task6 malformed json body")


def _save_component_config(web_iface, body):
    """Call the component config save route and return (status, decoded JSON payload)."""
    response = asyncio.run(web_iface.html_component_config_save(_FakeRequest(body=body)))
    return response.status, json.loads(response.text)


def _response_text(response):
    """Return the text body of a handler result, whether it is an aiohttp Response or a plain string."""
    if hasattr(response, "text"):
        return response.text
    return response


def _load_scratch_apps_yaml():
    """Load the apps.yaml the save route wrote into the scratch directory and return its root mapping."""
    with open(os.path.join(SCRATCH_DIR, "apps.yaml"), "r") as f:
        data = YAML().load(f)
    return data


def test_web_chart_dispatch_handlers(my_predbat):
    """The chart page renders every legacy chart name, and the JSON chart API every modern one."""
    print("**** test_web_chart_dispatch_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5091)
    failed = False
    prefix = web_iface.prefix

    # Seed the entity-results store so the legacy chart branches have series to draw: get_chart()
    # only leaves the Loading guard once predbat.soc_kw_best has results, and the ML and
    # MarginalCosts branches read their own entity results the same way. The stamps are
    # TIME_FORMAT so the strptime_aware() in the LoadMLPower branch can parse them.
    now_utc = web_iface.now_utc
    best_stamps = {(now_utc - timedelta(minutes=30 * i)).strftime(TIME_FORMAT): 5.0 + i for i in range(4)}
    seeded_entities = {}
    plain_results = (
        "soc_kw_best",
        "battery_power_best",
        "pv_power_best",
        "grid_power_best",
        "load_power_best",
        "iboost_best",
        "metric",
        "best_metric",
        "best10_metric",
        "cost_today",
        "cost_today_export",
        "cost_today_import",
        "base10_metric",
        "rates",
        "rates_export",
        "rates_gas",
    )
    for name in plain_results:
        seeded_entities["{}.{}".format(prefix, name)] = {"state": "5", "attributes": {"results": best_stamps}}
    seeded_entities["sensor.{}_load_ml_forecast".format(prefix)] = {"state": "5", "attributes": {"results": best_stamps}}
    seeded_entities["sensor.{}_temperature".format(prefix)] = {"state": "5", "attributes": {"results": best_stamps}}
    seeded_entities["sensor.{}_soc_max_calculated".format(prefix)] = {"state": "8.5", "attributes": {"nominal_capacity": "9.0", "degradation_percent": "5.5"}}
    matrix = {level: {stamp: float(level) for stamp in best_stamps} for level in MARGINAL_EXTRA_KWH_LEVELS}
    marginal_attrs = {"matrix": matrix, "grid_import": {stamp: 10.0 for stamp in best_stamps}, "grid_export": {stamp: 5.0 for stamp in best_stamps}}
    for state_name in MARGINAL_EXTRA_KWH_LEVEL_NAMES:
        marginal_attrs["rate_now_{}_consumption".format(state_name)] = 12.5
    seeded_entities["sensor.{}_marginal_energy_costs".format(prefix)] = {"state": "ok", "attributes": marginal_attrs}
    # One cheap and one moderate status on, the rest absent, so both arms of the ternaries render.
    seeded_entities["binary_sensor.{}_marginal_rate_now_low_is_cheap".format(prefix)] = {"state": "on", "attributes": {}}
    seeded_entities["binary_sensor.{}_marginal_rate_now_med_is_moderate".format(prefix)] = {"state": "on", "attributes": {}}

    # The Battery chart's Actual line is drawn from the base's soc_kwh_history, keyed by minutes ago.
    saved_soc_kwh_history = my_predbat.soc_kwh_history
    saved_scaling_auto = my_predbat.battery_scaling_auto
    my_predbat.soc_kwh_history = {0: 5.0, 1: 5.5}

    _MISSING = object()
    prior_values = {key: my_predbat.dashboard_values.get(key, _MISSING) for key in seeded_entities}

    # The PV calibration page reads the solar component's calibration attributes, but create_predbat()
    # calls reset(), which leaves components None - so stand in a components object whose
    # get_component("solar") answers with an object carrying every attribute get_pv_calibration_chart()
    # reads. Without the stand-in the chart takes its "component is not running" early return and the
    # whole chart body never runs.
    had_components = "components" in my_predbat.__dict__
    saved_components = my_predbat.__dict__["components"] if had_components else None
    solar_stand_in = SimpleNamespace(
        pv_calibration_model={
            "days_used": [1, 2, 3],
            "down_days": [2],
            "total": 0.95,
            "raw_total": 1.06,
            "spread_day": 0.2,
            "slot_points": [{"minute": minute, "ratio": 0.9 + minute / 1000.0, "forecast_kwh": 1.5, "actual_kwh": 1.4, "weight": 0.8} for minute in (0, 30, 60, 90)],
            "raw_adj": {minute: 1.06 for minute in (0, 30, 60, 90)},
            "adj": {minute: 0.95 for minute in (0, 30, 60, 90)},
            "day_points": [{"day": day, "ratio": None if day == 2 else 0.95, "forecast_kwh": 12.0, "down": day == 2} for day in (1, 2, 3)],
        },
        pv_calibration_evidence={"2026-12-05": {"clipped_minutes": 30}},
        pv_calibration_settings_used={"half_life": 5, "shrink": 0.9, "shrink_slot": 0.95, "history_days": 30, "scan_days": 7, "overridden": {"shrink"}},
        pv_calibration_next_scan=now_utc + timedelta(hours=6),
        pv_calibration_last_success=now_utc - timedelta(hours=1),
        pv_calibration_last_scan=now_utc - timedelta(hours=2),
        pv_calibration_scan_status="ok: 3 days",
        pv_calibration_worst_scaling=0.85,
        pv_calibration_best_scaling=1.15,
        pv_clipping_ceiling_kw=lambda: 5.0,
    )
    my_predbat.components = SimpleNamespace(get_component=lambda name: solar_stand_in if name == "solar" else None)

    # The calibration switch off is the page's own state row; stub just that arg on the base.
    saved_get_arg = my_predbat.get_arg
    had_instance_get_arg = "get_arg" in my_predbat.__dict__

    def _stub_get_arg(arg, default=None, **kwargs):
        """Answer the calibration-enable arg with False and delegate everything else."""
        if arg == "metric_pv_calibration_enable":
            return False
        return saved_get_arg(arg, default=default, **kwargs)

    my_predbat.get_arg = _stub_get_arg

    legacy_charts = [
        "Battery",
        "Power",
        "Cost",
        "Rates",
        "InDay",
        "PV",
        "PV7",
        "LoadML",
        "LoadMLPower",
        "Savings",
        "BatteryDegradation",
        "MarginalCosts",
        "NoSuchChart",
        "Curves",
        "PVCalibration",
        "PVAccuracy",
        "PredHeat",
        "PredHeatCost",
        "PredHeatCalibration",
    ]
    try:
        my_predbat.dashboard_values.update(seeded_entities)
        for chart in legacy_charts:
            try:
                text = web_iface.get_chart(chart)
            except Exception as e:
                print(f"  ERROR: get_chart({chart!r}) raised {type(e).__name__}: {e}")
                failed = True
                continue
            if not isinstance(text, str) or not text:
                print(f"  ERROR: get_chart({chart!r}) returned no HTML")
                failed = True

        # Pin the PV calibration stand-in: the status table and the chart sections only render when the
        # solar component answers, so a regression that re-kills the stand-in fails here, not silently.
        text = web_iface.get_chart("PVCalibration")
        if "Solar forecast component is not running" in text:
            print("  ERROR: the PVCalibration page took the no-solar early return - the components stand-in did not take")
            failed = True
        for needle in ("Days stored", "Valid days used", "Half-hour slots", "Clipping ceiling"):
            if needle not in text:
                print(f"  ERROR: the PVCalibration page should render {needle!r}")
                failed = True

        # battery_scaling_auto renders its own note under the degradation chart, in both states.
        for scaling_auto in (True, False):
            my_predbat.battery_scaling_auto = scaling_auto
            text = web_iface.get_chart("BatteryDegradation")
            if not isinstance(text, str) or not text:
                print(f"  ERROR: get_chart('BatteryDegradation') with battery_scaling_auto={scaling_auto} returned no HTML")
                failed = True

        modern_charts = ["curves", "battery", "power", "cost", "rates", "inday", "solar", "savings", "degradation", "marginal", "carbon", "loadml", "predheat", "nonsense"]
        for chart in modern_charts:
            request = _FakeRequest(query={"chart": chart})
            try:
                response = asyncio.run(web_iface.html_api_chart_data(request))
            except Exception as e:
                print(f"  ERROR: html_api_chart_data(chart={chart!r}) raised {type(e).__name__}: {e}")
                failed = True
                continue
            payload = json.loads(response.text)
            if chart == "nonsense":
                if response.status != 400 or "error" not in payload:
                    print(f"  ERROR: an unknown chart type should 400 with an error, got {response.status} {payload}")
                    failed = True
            elif response.status != 200:
                print(f"  ERROR: chart {chart!r} should return 200, got {response.status}")
                failed = True
    finally:
        for key, value in prior_values.items():
            if value is _MISSING:
                my_predbat.dashboard_values.pop(key, None)
            else:
                my_predbat.dashboard_values[key] = value
        my_predbat.soc_kwh_history = saved_soc_kwh_history
        my_predbat.battery_scaling_auto = saved_scaling_auto
        if had_components:
            my_predbat.__dict__["components"] = saved_components
        else:
            my_predbat.__dict__.pop("components", None)
        # Mirror the capture: put back whatever instance-level get_arg the fixture had, or remove the stub.
        if had_instance_get_arg:
            my_predbat.get_arg = saved_get_arg
        else:
            my_predbat.__dict__.pop("get_arg", None)

    if not failed:
        print("PASS: every chart name the menu offers renders through both dispatchers")
    return failed


def test_web_entity_control_handlers(my_predbat):
    """The entity page, its POST route, the selector data and the write-permission helpers."""
    print("**** test_web_entity_control_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5092)
    failed = False

    # A select entity with options in dashboard_values, plus an entity owned by a second app, so the
    # selector groups and the select control branch both have something to render. The instance-level
    # state stub backs the options lookup is_entity_writable and get_entity_control_html make.
    my_predbat.dashboard_values["select.task6_choice"] = {"state": "a", "attributes": {"options": ["a", "b"], "friendly_name": "Task6 Choice", "unit_of_measurement": ""}}
    my_predbat.dashboard_index_app["sensor.task6_fake"] = "task6app"
    seeded_states = {"select.task6_choice": {"state": "a", "attributes": {"options": ["a", "b"]}}}

    def _seeded_state(entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Return the seeded state, attribute or default, standing in for the HA state store."""
        entry = seeded_states.get(entity_id)
        if entry is None:
            return default
        if attribute is None:
            return entry["state"]
        return entry["attributes"].get(attribute, default)

    web_iface.get_state_wrapper = _seeded_state
    try:
        # is_entity_writable: missing, an id with no dot, each writable domain and an unknown domain
        expectations = (("", (False, None)), ("bare", (False, None)), ("switch.task6_sw", (True, "toggle")), ("input_number.task6_n", (True, "number")), ("select.task6_choice", (True, "select")), ("sensor.task6_unknown", (False, None)))
        for entity_id, expected in expectations:
            writable, control_type, _options = web_iface.is_entity_writable(entity_id)
            if (writable, control_type) != expected:
                print(f"  ERROR: is_entity_writable({entity_id!r}) = {(writable, control_type)!r}, expected {expected!r}")
                failed = True

        # get_entity_control_html renders the control for each writable control type
        if "toggle-switch" not in web_iface.get_entity_control_html("switch.task6_sw", 7):
            print("  ERROR: a switch entity should render a toggle control")
            failed = True
        if 'type="number"' not in web_iface.get_entity_control_html("input_number.task6_n", 7):
            print("  ERROR: a number entity should render a number control")
            failed = True
        if "<select" not in web_iface.get_entity_control_html("select.task6_choice", 7):
            print("  ERROR: a select entity with options should render a select control")
            failed = True
        if web_iface.get_entity_control_html("sensor.task6_unknown", 7) != "":
            print("  ERROR: a non-writable entity should render no control")
            failed = True

        # html_get_entity_text: an entity in dashboard_values and one that is not
        if "select.task6_choice" not in web_iface.html_get_entity_text("select.task6_choice"):
            print("  ERROR: html_get_entity_text should render a dashboard entity")
            failed = True
        if "sensor.task6_unknown" not in web_iface.html_get_entity_text("sensor.task6_unknown"):
            print("  ERROR: html_get_entity_text should render an unknown entity from live state")
            failed = True

        # get_entity_list_data picks up the injected app entity under its own group
        data = web_iface.get_entity_list_data()
        entries = [item for item in data if item["id"] == "sensor.task6_fake"]
        if not entries or entries[0]["group"] != "Task6app Entities":
            print(f"  ERROR: the injected app entity should be listed under its own group, got {entries}")
            failed = True

        # get_all_entity_list_data returns a list grouped by domain
        if not isinstance(web_iface.get_all_entity_list_data(), list):
            print("  ERROR: get_all_entity_list_data should return a list")
            failed = True

        # html_api_get_entities serves both the selection and the all-entities list
        for query in ({"all": "1"}, {"all": "0"}):
            response = asyncio.run(web_iface.html_api_get_entities(_FakeRequest(query=query)))
            if response.status != 200 or not isinstance(json.loads(response.text), list):
                print(f"  ERROR: html_api_get_entities({query}) should return a 200 JSON list, got {response.status}")
                failed = True

        # html_entity renders for one entity, several entities, and no entity_id at all
        for query in ({"entity_id": ["select.task6_choice"], "days": "7"}, {"entity_id": ["select.task6_choice", "sensor.task6_unknown"], "days": "1"}, {}):
            try:
                html = asyncio.run(web_iface.html_entity(_FakeRequest(query=query)))
            except Exception as e:
                print(f"  ERROR: html_entity({query}) raised {type(e).__name__}: {e}")
                failed = True
                continue
            html_text = html.text if hasattr(html, "text") else html
            if not isinstance(html_text, str) or not html_text:
                print(f"  ERROR: html_entity({query}) returned no HTML")
                failed = True

        # html_entity_post always redirects back to the entity page, whatever the domain
        for form in (
            {"entity_id": "switch.task6_sw", "value": "on", "days": "7"},
            {"entity_id": "input_number.task6_n", "value": "abc", "days": "7"},
            {"entity_id": "input_number.task6_n", "value": "3.5"},
            {"entity_id": "select.task6_choice", "value": "b"},
            {"entity_id": "sensor.task6_unknown", "value": "5"},
            {"entity_id": "", "value": ""},
        ):
            try:
                asyncio.run(web_iface.html_entity_post(_FakeRequest(form=form)))
                print(f"  ERROR: html_entity_post({form}) should redirect back to the entity page")
                failed = True
            except aiohttp_web.HTTPFound:
                pass
            except Exception as e:
                print(f"  ERROR: html_entity_post({form}) raised {type(e).__name__}: {e}")
                failed = True
    finally:
        my_predbat.dashboard_values.pop("select.task6_choice", None)
        my_predbat.dashboard_index_app.pop("sensor.task6_fake", None)

    if not failed:
        print("PASS: the entity page, its POST route, selector data and write-permission helpers behave")
    return failed


def test_web_browse_download_handlers(my_predbat):
    """The file browser, its JSON API and the download route serve files under the cwd and deny escapes."""
    print("**** test_web_browse_download_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5093)
    failed = False
    old_cwd = os.getcwd()
    _clear_scratch()
    try:
        os.chdir(SCRATCH_DIR)
        os.mkdir(os.path.join(SCRATCH_DIR, "sub"))
        with open(os.path.join(SCRATCH_DIR, "sub", "task6_inner.txt"), "w") as f:
            f.write("inner\n")
        seeds = {"task6.yaml": "a: 1\n", "task6.py": "x = 1\n", "task6.json": "{}\n", "task6.log": "log line\n", "task6.txt": "text\n", "task6.html": "<p>x</p>\n", "task6.md": "# x\n", "task6.bin": "data\n"}
        for name, content in seeds.items():
            with open(os.path.join(SCRATCH_DIR, name), "w") as f:
                f.write(content)

        # html_browse: root listing, subdirectory breadcrumb, traversal fallback to the root
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": "."}))))
        if "File Browser" not in html:
            print("  ERROR: the browse page should render its header")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": "sub"}))))
        if "task6_inner.txt" not in html or "breadcrumb" not in html:
            print("  ERROR: browsing a subdirectory should list it and build a breadcrumb")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": "../../.."}))))
        if "File Browser" not in html:
            print("  ERROR: a traversal path should fall back to the root listing")
            failed = True

        # html_browse file viewing: syntax class per extension, missing file, traversal denial
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6.yaml"}))))
        if "Viewing: task6.yaml" not in html or "code-content yaml" not in html:
            print("  ERROR: viewing a yaml file should render it with the yaml syntax class")
            failed = True
        if 'href="./download?path=.&amp;file=task6.yaml" class="download-button"' not in html:
            print("  ERROR: the file viewer's Download button should link to the download route")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6.py"}))))
        if "code-content python" not in html:
            print("  ERROR: viewing a python file should render it with the python syntax class")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6.json"}))))
        if "code-content json" not in html:
            print("  ERROR: viewing a json file should render it with the json syntax class")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6.log"}))))
        if "code-content log" not in html:
            print("  ERROR: viewing a log file should render it with the log syntax class")
            failed = True
        # A file over the preview limit is offered as a download, not rendered; binary content gets a notice
        with open(os.path.join(SCRATCH_DIR, "task6_big.log"), "w") as f:
            f.write("<x>" * (BROWSE_PREVIEW_MAX_BYTES // 3 + 1))
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6_big.log"}))))
        if "too large to preview" not in html or "download?path=.&amp;file=task6_big.log" not in html or "&lt;x&gt;" in html:
            print("  ERROR: a file over the preview limit should offer a download instead of rendering")
            failed = True
        with open(os.path.join(SCRATCH_DIR, "task6_nul.dat"), "wb") as f:
            f.write(b"SQLite format 3\x00\x01")
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6_nul.dat"}))))
        if "Cannot display binary file" not in html or 'href="./download?path=.&amp;file=task6_nul.dat"' not in html:
            print("  ERROR: a file containing NUL bytes should be reported as binary, with a download link")
            failed = True
        # The Download button URL-encodes the file name, so "&" can't split the query
        with open(os.path.join(SCRATCH_DIR, "task6 a&b.txt"), "w") as f:
            f.write("hello")
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "task6 a&b.txt"}))))
        if 'href="./download?path=.&amp;file=task6%20a%26b.txt" class="download-button"' not in html:
            print("  ERROR: the Download button should URL-encode the file name")
            failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "no_such_task6_file"}))))
        if "File not found" not in html:
            print("  ERROR: viewing a missing file should say so")
            failed = True
        # The file and path query values are reflected, so markup in them must come back escaped (reflected XSS)
        payload = "<script>alert(1)</script>"
        for query in ({"path": ".", "file": payload}, {"path": "sub/" + payload}, {"path": ".", "file": '" onmouseover="x'}):
            html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query=query))))
            if "<script>alert" in html or '" onmouseover=' in html:
                print(f"  ERROR: html_browse reflected {query} without escaping it")
                failed = True
        html = _response_text(asyncio.run(web_iface.html_browse(_FakeRequest(query={"path": ".", "file": "../../etc/passwd"}))))
        if "Permission denied" not in html:
            print("  ERROR: viewing a file outside the cwd should be denied")
            failed = True

        # html_api_browse: listing, traversal denial, missing directory
        response = asyncio.run(web_iface.html_api_browse(_FakeRequest(query={"path": "."})))
        payload = json.loads(response.text)
        if response.status != 200 or not isinstance(payload.get("files"), list):
            print(f"  ERROR: browsing the root should list files, got {response.status} {payload}")
            failed = True
        response = asyncio.run(web_iface.html_api_browse(_FakeRequest(query={"path": "../../etc"})))
        if response.status != 403:
            print("  ERROR: a traversal path should be denied with 403")
            failed = True
        response = asyncio.run(web_iface.html_api_browse(_FakeRequest(query={"path": "no_such_task6_dir"})))
        if response.status != 404:
            print("  ERROR: a missing directory should 404")
            failed = True

        # html_download_file: missing file parameter, traversal denials, missing file, every content type
        response = asyncio.run(web_iface.html_download_file(_FakeRequest(query={})))
        if response.status != 400:
            print("  ERROR: downloading without a file should 400")
            failed = True
        response = asyncio.run(web_iface.html_download_file(_FakeRequest(query={"path": "../../..", "file": "task6.txt"})))
        if response.status != 403:
            print("  ERROR: a traversal path should be denied with 403")
            failed = True
        response = asyncio.run(web_iface.html_download_file(_FakeRequest(query={"path": ".", "file": "../../etc/passwd"})))
        if response.status != 403:
            print("  ERROR: a traversal file should be denied with 403")
            failed = True
        response = asyncio.run(web_iface.html_download_file(_FakeRequest(query={"path": ".", "file": "no_such_task6_file"})))
        if response.status != 404:
            print("  ERROR: downloading a missing file should 404")
            failed = True
        expected_types = {
            "task6.yaml": "text/yaml",
            "task6.py": "text/x-python",
            "task6.json": "application/json",
            "task6.log": "text/plain",
            "task6.txt": "text/plain",
            "task6.html": "text/html",
            "task6.md": "text/markdown",
            "task6.bin": "application/octet-stream",
        }
        for name, content_type in expected_types.items():
            response = asyncio.run(web_iface.html_download_file(_FakeRequest(query={"path": ".", "file": name})))
            if response.status != 200 or response.content_type != content_type:
                print(f"  ERROR: downloading {name} should be {content_type}, got {response.status} {response.content_type}")
                failed = True

        # html_download_file streams through a real server: the body arrives intact with the attachment
        # header, and a file aiohttp can't open becomes a 403 rather than an error page
        async def fetch_downloads():
            """Serve the download route and fetch one readable file and one that can't be opened."""
            app = aiohttp_web.Application()
            app.router.add_get("/download", web_iface.html_download_file)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                ok = await client.get("/download", params={"path": ".", "file": "task6_big.log"})
                ok_result = (ok.status, await ok.read(), ok.headers.get("Content-Disposition"))
                # aiohttp would serve a .gz sibling in place of the named file to a gzip-accepting client
                sidecar = await client.get("/download", params={"path": ".", "file": "task6.txt"}, headers={"Accept-Encoding": "gzip"})
                ok_result += (await sidecar.read(),)
                with patch("pathlib.Path.open", side_effect=PermissionError(13, "Permission denied")):
                    denied = await client.get("/download", params={"path": ".", "file": "task6.txt"})
                return ok_result, denied.status
            finally:
                await client.close()

        with open(os.path.join(SCRATCH_DIR, "task6.txt"), "rb") as f:
            txt_body = f.read()
        with gzip.open(os.path.join(SCRATCH_DIR, "task6.txt.gz"), "wb") as f:
            f.write(b"stale sibling")
        (ok_status, ok_body, ok_disposition, sidecar_body), denied_status = asyncio.run(fetch_downloads())
        os.remove(os.path.join(SCRATCH_DIR, "task6.txt.gz"))
        if sidecar_body != txt_body:
            print(f"  ERROR: downloading task6.txt should send that file, not its .gz sibling, got {sidecar_body!r}")
            failed = True
        with open(os.path.join(SCRATCH_DIR, "task6_big.log"), "rb") as f:
            big_body = f.read()
        if ok_status != 200 or ok_body != big_body or ok_disposition != 'attachment; filename="task6_big.log"':
            print(f"  ERROR: downloading a large file should stream it whole as an attachment, got {ok_status} {len(ok_body)} bytes {ok_disposition}")
            failed = True
        if denied_status != 403:
            print(f"  ERROR: downloading an unreadable file should be denied with 403, got {denied_status}")
            failed = True
    finally:
        os.chdir(old_cwd)

    if not failed:
        print("PASS: the browser, its API and the download route serve the cwd and deny escapes")
    return failed


def test_web_override_handlers(my_predbat):
    """The rate and plan override POST routes accept every action the UI offers and reject bad input."""
    print("**** test_web_override_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5094)
    # The override parser resolves a weekday name to its NEXT occurrence, so a hardcoded
    # "Mon 03:00" lands ~6 days out when the suite runs Tue-Fri and breaches the plan
    # handler's 48-hour cap, 400ing every action. Derive the fixtures from the handler's
    # own clock so the test is weekday-independent.
    valid_time = (web_iface.now_utc + timedelta(minutes=30)).strftime("%a %H:%M")
    far_time = (web_iface.now_utc + timedelta(days=3)).strftime("%a %H:%M")
    failed = False
    saved_pending = my_predbat.update_pending
    saved_valid = my_predbat.plan_valid
    # The Set actions push their rate through set_state_external(): the mock HA interface matches
    # every entity-less CONFIG_ITEMS entry against a None entity_id and crashes trigger_callback,
    # so give each manual_*_value entry its own entity for the duration of the test. The actions
    # also mutate the shared manual_* CONFIG_ITEMS entries through manual_select - snapshot them
    # so the rest of the process sees the defaults back afterwards (#5079 test-order independence).
    manual_value_names = ("manual_import_value", "manual_export_value", "manual_load_value", "manual_soc_value", "manual_soc_max_value")
    saved_index = {name: my_predbat.config_index.get(name) for name in manual_value_names}
    for name in manual_value_names:
        my_predbat.config_index[name] = {"name": name, "entity": "number.task6_" + name, "type": "input_number"}
    saved_items = {item.get("name"): dict(item) for item in my_predbat.CONFIG_ITEMS if str(item.get("name", "")).startswith("manual_")}
    try:
        rate_actions = ["Set Import", "Clear Import", "Set Export", "Clear Export", "Set Load", "Clear Load", "Set SOC", "Clear SOC", "Set SOC Max", "Clear SOC Max"]
        for action in rate_actions:
            my_predbat.update_pending = False
            my_predbat.plan_valid = True
            response = asyncio.run(web_iface.html_rate_override(_FakeRequest(form={"time": valid_time, "action": action, "rate": "12.5"})))
            if response.status != 200 or json.loads(response.text).get("success") is not True:
                print(f"  ERROR: rate override {action!r} should succeed, got {response.status}")
                failed = True
            # Every rate action, Set and Clear alike, must request a re-plan (#6597)
            if not my_predbat.update_pending or my_predbat.plan_valid:
                print(f"  ERROR: rate override {action!r} should set update_pending and clear plan_valid, got update_pending={my_predbat.update_pending} plan_valid={my_predbat.plan_valid}")
                failed = True

        # Every Set action rejects a missing, blank or non-finite value rather than storing 0, and changes nothing.
        # Clear looks up the stored value, so it needs none, and an explicit 0 or negative is a real value.
        rate_cases = [(action, rate, 400) for action in rate_actions if action.startswith("Set") for rate in ("abc", "", "nan", "inf", None)]
        rate_cases += [("Clear Import", None, 200), ("Clear Import", "nan", 200), ("Set Import", "0", 200), ("Set Import", "-5", 200)]
        for action, rate, expected in rate_cases:
            form = {"time": valid_time, "action": action}
            if rate is not None:
                form["rate"] = rate
            my_predbat.update_pending = False
            response = asyncio.run(web_iface.html_rate_override(_FakeRequest(form=form)))
            if response.status != expected or my_predbat.update_pending != (expected == 200):
                print(f"  ERROR: rate override {action!r} with rate={rate!r} should return {expected}, got {response.status} update_pending={my_predbat.update_pending}")
                failed = True

        # Unknown action, missing parameters, and an unparseable time string
        response = asyncio.run(web_iface.html_rate_override(_FakeRequest(form={"time": valid_time, "action": "Bogus", "rate": "1"})))
        if response.status != 400:
            print("  ERROR: an unknown rate override action should 400")
            failed = True
        response = asyncio.run(web_iface.html_rate_override(_FakeRequest(form={"action": "Set Import"})))
        if response.status != 400:
            print("  ERROR: a rate override without a time should 400")
            failed = True
        response = asyncio.run(web_iface.html_rate_override(_FakeRequest(form={"time": "not-a-time", "action": "Set Import", "rate": "1"})))
        if response.status != 500:
            print(f"  ERROR: an unparseable rate override time should 500, got {response.status}")
            failed = True

        plan_actions = ["Clear", "Manual Demand", "Manual Charge", "Manual Export", "Manual Freeze Charge", "Manual Freeze Export"]
        for action in plan_actions:
            my_predbat.update_pending = False
            my_predbat.plan_valid = True
            response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": valid_time, "action": action})))
            if response.status != 200 or json.loads(response.text).get("success") is not True:
                print(f"  ERROR: plan override {action!r} should succeed, got {response.status}")
                failed = True
            # The override must request a re-plan straight away, not wait for the next scheduled one (#6597)
            if not my_predbat.update_pending or my_predbat.plan_valid:
                print(f"  ERROR: plan override {action!r} should set update_pending and clear plan_valid, got update_pending={my_predbat.update_pending} plan_valid={my_predbat.plan_valid}")
                failed = True
        # A batch is stored in one manual_select() per dropdown, so a re-plan can't start with only some of its slots
        slots = [(web_iface.now_utc + timedelta(minutes=30 * step)).strftime("%a %H:%M") for step in range(1, 5)]
        selected = lambda name: sorted(my_predbat.manual_times(name, update=False))
        my_predbat.manual_select("manual_demand", "off")
        with patch.object(my_predbat, "manual_select", wraps=my_predbat.manual_select) as select:
            for action, times, expected_calls in (("Manual Charge", slots, 1), ("Manual Export", slots[1:3], 1), ("Clear", slots[2:], 2)):
                select.reset_mock()
                response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": ",".join(times), "action": action})))
                if response.status != 200 or select.call_count != expected_calls:
                    print(f"  ERROR: batch {action!r} should succeed with {expected_calls} selections, got {response.status} and {select.call_count}")
                    failed = True
                if action == "Manual Charge":
                    minutes = selected("manual_charge")
                elif action == "Manual Export" and (selected("manual_charge"), selected("manual_export")) != ([minutes[0], minutes[3]], minutes[1:3]):
                    print(f"  ERROR: a batch export should move only its own slots out of charge, got charge={selected('manual_charge')} export={selected('manual_export')}")
                    failed = True
        if len(minutes) != 4 or (selected("manual_charge"), selected("manual_export"), selected("manual_demand")) != (minutes[:1], minutes[1:2], []):
            print(f"  ERROR: a batch clear should clear only its own slots, got charge={selected('manual_charge')} export={selected('manual_export')} demand={selected('manual_demand')}")
            failed = True
        # Rejected requests store nothing, so they must not request a re-plan
        my_predbat.update_pending = False
        my_predbat.plan_valid = True
        response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": valid_time, "action": "Bogus"})))
        if response.status != 400:
            print("  ERROR: an unknown plan override action should 400")
            failed = True
        response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": "", "action": ""})))
        if response.status != 400:
            print("  ERROR: a plan override without parameters should 400")
            failed = True
        response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": "not-a-time", "action": "Clear"})))
        if response.status != 400:
            print("  ERROR: an unparseable plan override time should 400")
            failed = True
        # A time beyond the 48-hour cap is refused whatever weekday the suite runs on
        response = asyncio.run(web_iface.html_plan_override(_FakeRequest(form={"time": far_time, "action": "Clear"})))
        if response.status != 400:
            print(f"  ERROR: a plan override beyond the 48h cap should 400, got {response.status}")
            failed = True
        if my_predbat.update_pending or not my_predbat.plan_valid:
            print(f"  ERROR: rejected plan overrides should not request a re-plan, got update_pending={my_predbat.update_pending} plan_valid={my_predbat.plan_valid}")
            failed = True
    finally:
        my_predbat.update_pending = saved_pending
        my_predbat.plan_valid = saved_valid
        for name, entry in saved_index.items():
            if entry is None:
                my_predbat.config_index.pop(name, None)
            else:
                my_predbat.config_index[name] = entry
        for item in my_predbat.CONFIG_ITEMS:
            name = item.get("name")
            if name in saved_items:
                item.clear()
                item.update(saved_items[name])

    if not failed:
        print("PASS: the rate and plan override routes accept the UI actions and reject bad input")
    return failed


def test_web_config_save_handlers(my_predbat):
    """The component config save route validates, converts every value type, writes apps.yaml and honours deletions."""
    print("**** test_web_config_save_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5095)
    failed = False
    old_cwd = os.getcwd()
    _clear_scratch()
    try:
        os.chdir(SCRATCH_DIR)

        # A missing component_name is rejected before apps.yaml is read
        status, payload = _save_component_config(web_iface, {"changes": {"db_days": "9"}})
        if status != 400 or payload.get("success") is not False:
            print(f"  ERROR: a save without component_name should 400, got {status} {payload}")
            failed = True

        # An unreadable apps.yaml is a server error
        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {}})
        if status != 500 or "Error reading" not in payload.get("message", ""):
            print(f"  ERROR: a save without apps.yaml should 500, got {status} {payload}")
            failed = True

        # A well-formed apps.yaml: every conversion the route performs, then deletions
        with open(os.path.join(SCRATCH_DIR, "apps.yaml"), "w") as f:
            f.write("pred_bat:\n  task6_text_key: original\n  db_days: 7\n  db_enable: false\n  currency_scale: 1.0\n  currency_symbols: ['£', 'p']\n  chat:\n    provider: original\n")

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"task6_text_key": "changed", "db_days": "42", "db_enable": "true", "currency_scale": "2.5"}})
        if status != 200 or payload.get("success") is not True:
            print(f"  ERROR: a text/integer/boolean/float save should succeed, got {status} {payload}")
            failed = True
        saved = _load_scratch_apps_yaml()["pred_bat"]
        if saved["task6_text_key"] != "changed" or saved["db_days"] != 42 or saved["db_enable"] is not True or saved["currency_scale"] != 2.5:
            print(f"  ERROR: the saved apps.yaml does not hold the converted values: {dict(saved)}")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"db_enable": True}})
        if status != 200:
            print(f"  ERROR: a boolean passthrough save should succeed, got {status} {payload}")
            failed = True
        if _load_scratch_apps_yaml()["pred_bat"]["db_enable"] is not True:
            print("  ERROR: a boolean passthrough save should keep the value true")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"currency_symbols": "single"}})
        if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["currency_symbols"] != ["single"]:
            print("  ERROR: a scalar string_list value should be wrapped in a list")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"chat": {"provider": "direct"}}})
        if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["chat"] != {"provider": "direct"}:
            print("  ERROR: a dict passthrough save should keep the mapping")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"chat": '{"provider": "json"}'}})
        if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["chat"] != {"provider": "json"}:
            print("  ERROR: a JSON string should be parsed into a dict")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"chat": "provider: yaml\nmodel: m"}})
        if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["chat"] != {"provider": "yaml", "model": "m"}:
            print("  ERROR: a YAML string should be parsed into a dict when JSON fails")
            failed = True

        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"chat": [1, 2]}})
        if status != 200 or list(_load_scratch_apps_yaml()["pred_bat"]["chat"]) != [1, 2]:
            print("  ERROR: a list passthrough save should keep the list")
            failed = True

        # Each value is saved with its own type, not as quoted text
        typed = {"temperature_enable": False, "temperature_latitude": "51.5", "mcp_port": "8199", "web_username": "someone", "days_previous": [1, 7]}
        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": typed})
        saved = _load_scratch_apps_yaml()["pred_bat"]
        if status != 200 or [saved.get(key) for key in typed] != [False, 51.5, 8199, "someone", [1, 7]] or saved["temperature_enable"] is not False:
            print(f"  ERROR: each value should be saved with its own type, got {status} {payload} {dict(saved)}")
            failed = True
        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"days_previous": "2, 14"}})
        if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["days_previous"] != [2, 14]:
            print("  ERROR: a comma separated integer list should be saved as a list of integers")
            failed = True
        # dummy_inverter takes true for the defaults as well as a dictionary
        for value in ("true", True):
            status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"dummy_inverter": value}})
            if status != 200 or _load_scratch_apps_yaml()["pred_bat"]["dummy_inverter"] is not True:
                print(f"  ERROR: dummy_inverter {value!r} should be saved as true, got {status} {payload}")
                failed = True
        for bad in ({"days_previous": ["x"]}, {"chat": "just text"}, {"chat": "true"}, {"dummy_inverter": "just text"}):
            status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": bad})
            if status != 400 or payload.get("success") is not False:
                print(f"  ERROR: {bad} should 400, got {status} {payload}")
                failed = True

        # A new credential stays out of the log, including one whose name does not look like a credential or one inside a setting
        logged = []
        saved_log, web_iface.log = web_iface.log, logged.append
        try:
            status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"ohme_login": "someone@example.com", "forecast_solar": '[{"postcode": "SW1A 1AA", "api_key": "new-nested-key"}]', "db_days": "42"}})
        finally:
            web_iface.log = saved_log
        if status != 200 or any("someone@example.com" in line or "new-nested-key" in line for line in logged) or "Setting db_days = 42" not in logged:
            print(f"  ERROR: only the credential should be hidden in the log, got {status} {logged}")
            failed = True

        # An invalid integer is refused, and the previous file survives
        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {"db_days": "abc"}})
        if status != 400 or payload.get("success") is not False:
            print(f"  ERROR: an invalid integer should 400, got {status} {payload}")
            failed = True

        # Deletions remove the key from the saved file
        status, payload = _save_component_config(web_iface, {"component_name": "task6", "changes": {}, "deletions": ["task6_text_key"]})
        if status != 200 or "task6_text_key" in _load_scratch_apps_yaml()["pred_bat"]:
            print("  ERROR: a deletion should remove the key from apps.yaml")
            failed = True

        # The save before the deletion is kept as the backup
        with open("apps.yaml.backup", "r") as f:
            if "task6_text_key" not in f.read():
                print("  ERROR: a component save should back up apps.yaml first")
                failed = True

        def _save_editor(checksum, content):
            """Post the modern editor's save and return its status and payload."""
            response = asyncio.run(web_iface.html_api_apps_yaml_post(_FakeRequest(body={"content": content, "checksum": checksum})))
            return response.status, json.loads(response.text)

        def _apps_yaml():
            """Return the scratch apps.yaml as it is on disk."""
            with open("apps.yaml", "r") as f:
                return f.read()

        # The full editor saves with the checksum it loaded, and refuses once the file has changed on disk
        opened = json.loads(asyncio.run(web_iface.html_api_apps_yaml(_FakeRequest())).text)
        status, payload = _save_editor(opened["checksum"], "pred_bat:\r\n  db_days: 1\r\n")
        if status != 200 or _apps_yaml() != "pred_bat:\n  db_days: 1\n":
            print(f"  ERROR: an editor save should write the file, got {status} {payload}")
            failed = True
        status, _payload = _save_editor(opened["checksum"], "pred_bat:\n  db_days: 2\n")
        if status != 409 or _apps_yaml() != "pred_bat:\n  db_days: 1\n":
            print(f"  ERROR: an editor save over a changed file should 409 and leave it alone, got {status}")
            failed = True
        status, _payload = _save_editor(payload["checksum"], "pred_bat:\n  db_days: 3\n")
        if status != 200:
            print(f"  ERROR: a second save with the returned checksum should succeed, got {status}")
            failed = True

        # The classic editor saves through the same writer, so a full disk leaves its file whole too
        def _save_classic(content):
            """Post the classic editor's form and return where it redirects to."""
            try:
                asyncio.run(web_iface.html_apps_editor_post(_FakeRequest(form={"apps_content": content})))
            except web_module.web.HTTPFound as redirect:
                return redirect.location
            return ""

        location = _save_classic("pred_bat:\r\n  db_days: 5\r\n")
        with open("apps.yaml.backup", "r") as f:
            backup = f.read()
        if "success=" not in str(location) or _apps_yaml() != "pred_bat:\n  db_days: 5\n" or backup != "pred_bat:\n  db_days: 3\n":
            print(f"  ERROR: a classic editor save should write and back up apps.yaml, got {location} {_apps_yaml()!r} {backup!r}")
            failed = True
        with patch("utils.os.fsync", side_effect=OSError(28, "No space left on device")):
            location = _save_classic("pred_bat:\n  db_days: 6\n")
        if "error=" not in str(location) or _apps_yaml() != "pred_bat:\n  db_days: 5\n":
            print(f"  ERROR: a full disk should leave the classic editor's apps.yaml as it was, got {location} {_apps_yaml()!r}")
            failed = True
        web_module.write_apps_yaml("pred_bat:\n  db_days: 3\n")

        # A write that fails part-way leaves the file whole and no temporary file behind
        with patch.object(web_module.os, "fsync", side_effect=OSError(28, "No space left on device")):
            status, _payload = _save_editor(web_module.hashlib.md5(_apps_yaml().encode("utf-8")).hexdigest(), "pred_bat:\n  db_days: 4\n")
        if status != 500 or _apps_yaml() != "pred_bat:\n  db_days: 3\n" or [name for name in os.listdir(".") if name.endswith(".tmp")]:
            print(f"  ERROR: a full disk should leave apps.yaml as it was, got {status} {_apps_yaml()!r} {os.listdir('.')}")
            failed = True

        # The owner is kept, and not being allowed to set it doesn't stop the save
        for refused in (None, PermissionError(1, "Operation not permitted")):
            with patch.object(web_module.os, "chown", side_effect=refused) as chown:
                web_module.write_apps_yaml("owned")
            owner = os.stat("apps.yaml")
            # The group goes first and by itself, as only root can set the owner
            wanted = [(-1, owner.st_gid)] + ([] if refused else [(owner.st_uid, -1)])
            if _apps_yaml() != "owned" or [call.args[1:] for call in chown.call_args_list] != wanted:
                print(f"  ERROR: a save should keep the owner and group of apps.yaml, got {chown.call_args_list}")
                failed = True

        # Permissions are kept, a link still points at the same file, and a mounted file that can't be replaced is written in place
        os.rename("apps.yaml", "real.yaml")
        os.chmod("real.yaml", 0o640)
        os.symlink("real.yaml", "apps.yaml")
        web_module.write_apps_yaml("linked")
        if not os.path.islink("apps.yaml") or _apps_yaml() != "linked" or os.stat("real.yaml").st_mode & 0o777 != 0o640:
            print("  ERROR: a linked apps.yaml should keep its link and permissions")
            failed = True
        with patch.object(web_module.os, "replace", side_effect=OSError(16, "Device or resource busy")):
            web_module.write_apps_yaml("mounted")
        if _apps_yaml() != "mounted" or [name for name in os.listdir(".") if name.endswith(".tmp")]:
            print("  ERROR: a mounted apps.yaml should be written in place")
            failed = True
        for refused in (PermissionError(13, "Permission denied"), OSError(30, "Read-only file system")):
            with patch("utils.tempfile.NamedTemporaryFile", side_effect=refused):
                web_module.write_apps_yaml(str(refused))
            if _apps_yaml() != str(refused):
                print(f"  ERROR: a writable apps.yaml in a folder that can't be written to should be written in place, got {_apps_yaml()!r}")
                failed = True
    finally:
        os.chdir(old_cwd)

    if not failed:
        print("PASS: the component config save route converts, writes and deletes as the editor expects")
    return failed


def test_web_power_icons(my_predbat):
    """The three power-flow icons and the battery status icon render their bands, and deny when idle."""
    print("**** test_web_power_icons ****")
    web_iface = WebInterface(my_predbat, web_port=5097)
    failed = False

    saved_dashboard_index = my_predbat.dashboard_index
    saved_powers = (my_predbat.grid_power, my_predbat.battery_power, my_predbat.pv_power)
    try:
        # An empty dashboard index denies every icon: the pages are not live yet.
        my_predbat.dashboard_index = []
        for getter, name in ((web_iface.get_grid_power_icon, "grid"), (web_iface.get_battery_power_icon, "battery"), (web_iface.get_pv_power_icon, "pv")):
            if getter() != "":
                print(f"  ERROR: the {name} power icon should be empty without a dashboard index")
                failed = True
        if web_iface.get_battery_status_icon() != '<span class="mdi mdi-battery-sync"></span>':
            print("  ERROR: the battery status icon should fall back to the sync glyph without a dashboard index")
            failed = True

        # With a dashboard index the icons follow the power bands.
        my_predbat.dashboard_index = saved_dashboard_index if saved_dashboard_index else ["sensor.task6_fake"]
        bands = ((100, "transmission-tower-export"), (-100, "transmission-tower-import"), (0, "transmission-tower-outline"))
        for power, icon in bands:
            my_predbat.grid_power = power
            text = web_iface.get_grid_power_icon()
            if icon not in text:
                print(f"  ERROR: grid_power={power} should render {icon}: {text}")
                failed = True
        bands = ((100, "battery-arrow-down"), (-100, "battery-arrow-up"), (0, "battery-outline"))
        for power, icon in bands:
            my_predbat.battery_power = power
            text = web_iface.get_battery_power_icon()
            if icon not in text:
                print(f"  ERROR: battery_power={power} should render {icon}: {text}")
                failed = True
        my_predbat.pv_power = 50
        if "solar-power" not in web_iface.get_pv_power_icon() or "solar-power-outline" in web_iface.get_pv_power_icon():
            print(f"  ERROR: a positive pv_power should render the solar-power glyph: {web_iface.get_pv_power_icon()}")
            failed = True
        my_predbat.pv_power = 0
        if "solar-power-outline" not in web_iface.get_pv_power_icon():
            print(f"  ERROR: a zero pv_power should render the outline glyph: {web_iface.get_pv_power_icon()}")
            failed = True
    finally:
        my_predbat.dashboard_index = saved_dashboard_index
        my_predbat.grid_power, my_predbat.battery_power, my_predbat.pv_power = saved_powers

    if not failed:
        print("PASS: the power icons follow their bands and deny when the dashboard is not live")
    return failed


def test_web_api_handlers(my_predbat):
    """The JSON API routes: dashboard control, status, log, ping, power flow, plan data and login."""
    print("**** test_web_api_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5098)
    failed = False

    saved_args_compare_active = my_predbat.args.get("compare_active", _MISSING_SENTINEL)
    saved_manual = {item.get("name"): dict(item) for item in my_predbat.CONFIG_ITEMS if str(item.get("name", "")).startswith("manual_")}
    saved_comparison = my_predbat.comparison
    saved_is_running = my_predbat.__dict__.get("is_running", _MISSING_SENTINEL)
    saved_car_energy = my_predbat.car_charging_energy
    saved_gsw = web_iface.get_state_wrapper
    saved_get_arg = web_iface.__dict__.get("get_arg", _MISSING_SENTINEL)

    def _stub_get_arg(arg, default=None, **kwargs):
        """Answer the power-flow's car and predheat args with hostile shapes, delegate the rest."""
        if arg == "predheat":
            return "not-a-dict"
        if arg == "car_charging_status":
            return "charging"
        return saved_web_get_arg(arg, default=default, **kwargs)

    saved_web_get_arg = web_iface.get_arg
    my_predbat.car_charging_energy = {0: 1000, 1: 500}
    try:
        # html_api_dashboard_control: mode as a string, the switches as booleans, and every rejection
        for body, status in (
            ({"control": "mode", "value": "Control filled"}, 200),
            ({"control": "mode", "value": 5}, 400),
            ({"control": "debug_enable", "value": True}, 400),
            ({"control": "set_read_only", "value": False}, 200),
            ({"control": "set_status_notify", "value": False}, 200),
            ({"control": "active", "value": True}, 200),
            ({"control": "set_read_only", "value": "on"}, 400),
            ({"control": "bogus", "value": 1}, 400),
        ):
            response = asyncio.run(web_iface.html_api_dashboard_control(_FakeRequest(body=body)))
            if response.status != status:
                print(f"  ERROR: dashboard control {body!r} should return {status}, got {response.status}")
                failed = True

        # A raiser from set_state_external surfaces as a 500.
        async def _raiser(entity_id, state, attributes=None):
            """Raise, the way a disconnected HA interface would."""
            raise RuntimeError("task6 set_state_external explosion")

        web_iface.set_state_external = _raiser
        response = asyncio.run(web_iface.html_api_dashboard_control(_FakeRequest(body={"control": "mode", "value": "Control filled"})))
        if response.status != 500:
            print(f"  ERROR: a raising set_state_external should 500, got {response.status}")
            failed = True
        del web_iface.__dict__["set_state_external"]

        # html_api_get_status: the healthy payload, then a raising get_arg for the 500 path
        response = asyncio.run(web_iface.html_api_get_status(_FakeRequest()))
        payload = json.loads(response.text)
        if response.status != 200 or "status" not in payload or not isinstance(payload.get("status_notify"), bool):
            print(f"  ERROR: the status API should return 200 with status and status_notify fields, got {response.status} {payload}")
            failed = True
        if "debug_enable" in payload:
            print("  ERROR: the status API should no longer report debug_enable, which the modern interface does not read")
            failed = True
        # status_notify follows set_status_notify, which the test infra sets False; then stub it True
        if payload.get("status_notify") is not False:
            print(f"  ERROR: the status API's status_notify should follow set_status_notify (False), got {payload.get('status_notify')!r}")
            failed = True
        original_get_arg = web_iface.get_arg
        web_iface.get_arg = lambda arg, default=None, **kwargs: True if arg == "set_status_notify" else original_get_arg(arg, default, **kwargs)
        payload = json.loads(asyncio.run(web_iface.html_api_get_status(_FakeRequest())).text)
        del web_iface.__dict__["get_arg"]
        if payload.get("status_notify") is not True:
            print(f"  ERROR: the status API's status_notify should follow set_status_notify (True), got {payload.get('status_notify')!r}")
            failed = True

        # healthy: is_running(), except that a start which hasn't finished its first run yet is unknown (None)
        # rather than unhealthy, for a limited time. debug: the status sensor's attribute, always text.
        now = datetime.now(timezone.utc)
        for running, started_minutes, updated_minutes, expected in (
            (True, 60, 1, True),
            (False, 60, 1, False),  # A component died
            (False, 5, 60, None),  # Just started, the status is from before the restart
            (False, 5, None, None),  # Just started, no status yet
            (False, 5, 1, False),  # Just started and this start's own run failed
            (False, 20, 60, False),  # Started a while ago and never finished a run
            (RuntimeError("is_running explosion"), 60, 1, False),
        ):
            attributes = {"last_updated": None if updated_minutes is None else (now - timedelta(minutes=updated_minutes)).strftime(TIME_FORMAT), "debug": None if running is True else "traceback"}
            with patch.object(my_predbat, "is_running", side_effect=[running]), patch.object(my_predbat, "started_time", now - timedelta(minutes=started_minutes), create=True):
                web_iface.get_state_wrapper = lambda entity_id=None, default=None, attribute=None, **kwargs: attributes.get(attribute, default) if entity_id == web_iface.prefix + ".status" else default
                payload = json.loads(asyncio.run(web_iface.html_api_get_status(_FakeRequest())).text)
                web_iface.get_state_wrapper = saved_gsw
            if payload.get("healthy", "missing") is not expected:
                print(f"  ERROR: healthy should be {expected} with is_running {running!r}, started {started_minutes} and updated {updated_minutes} minutes ago, got {payload.get('healthy', 'missing')!r}")
                failed = True
            if payload.get("debug") != ("" if running is True else "traceback"):
                print(f"  ERROR: the status API should return the status sensor's debug text, got {payload.get('debug')!r}")
                failed = True

        from predbat import THIS_VERSION, THIS_VERSION_DISPLAY

        if payload.get("dev_build") is not (THIS_VERSION_DISPLAY != THIS_VERSION):
            print(f"  ERROR: dev_build should be true only when the version carries a dev commit, got {payload.get('dev_build')!r} for {THIS_VERSION_DISPLAY!r}")
            failed = True

        def _raising_get_arg(arg, default=None, **kwargs):
            """Raise for every argument, to exercise the status route's error guard."""
            raise ValueError("task6 get_arg explosion")

        web_iface.get_arg = _raising_get_arg
        response = asyncio.run(web_iface.html_api_get_status(_FakeRequest()))
        if response.status != 500:
            print(f"  ERROR: a raising get_arg should 500 the status API, got {response.status}")
            failed = True
        del web_iface.__dict__["get_arg"]

        # html_api_get_log: the shared fake log exercises filtering, search, highlighting, the
        # max-lines cap and the unparseable since parameter.
        fake_log = "\n".join(
            [
                "",
                "short task6 line",
                "2026-12-05 01:00:00.123456 Info: task6 info line",
                "2026-12-05 01:00:01.123456 Warn: task6 warn line",
                "2026-12-05 01:00:02.123456 Error: task6 error line",
                "2026-12-05 01:00:03.123456 plain log line",
            ]
        )
        saved_read_log = web_module.read_predbat_log
        web_module.read_predbat_log = lambda *args, **kwargs: fake_log
        try:
            for query, expect_lines in (({}, None), ({"filter": "all", "search": "task6"}, None), ({"max_lines": "1"}, 1), ({"filter": "errors"}, None)):
                response = asyncio.run(web_iface.html_api_get_log(_FakeRequest(query=query)))
                payload = json.loads(response.text)
                if payload.get("status") != "success":
                    print(f"  ERROR: the log API for {query} should succeed, got {payload}")
                    failed = True
                elif expect_lines is not None and payload.get("returned_lines") != expect_lines:
                    print(f"  ERROR: the log API for {query} should return {expect_lines} lines, got {payload.get('returned_lines')}")
                    failed = True
            # A poll returns only what follows the lines the client has, and doesn't classify the rest of the log
            classified = []
            saved_classify = web_module.classify_log_line
            web_module.classify_log_line = lambda line: classified.append(line) or saved_classify(line)
            try:
                payload = json.loads(asyncio.run(web_iface.html_api_get_log(_FakeRequest(query={"filter": "all", "since": "3"}))).text)
                polled = len(classified)
                search = json.loads(asyncio.run(web_iface.html_api_get_log(_FakeRequest(query={"filter": "all", "since": "3", "search": "task6"}))).text)
            finally:
                web_module.classify_log_line = saved_classify
            if [line["line_number"] for line in payload["lines"]] != [4, 5] or polled != 2:
                print(f"  ERROR: a poll since line 3 should read and return lines 4 and 5 only, got {payload} after reading {polled}")
                failed = True
            if search["search_matches"] != 4 or [line["line_number"] for line in search["lines"]] != [4]:
                print(f"  ERROR: a search poll should still count every match, got {search}")
                failed = True
            response = asyncio.run(web_iface.html_api_get_log(_FakeRequest(query={"since": "abc"})))
            if response.status != 500:
                print(f"  ERROR: an unparseable since parameter should 500, got {response.status}")
                failed = True
        finally:
            web_module.read_predbat_log = saved_read_log

        # html_api_ping: running, not running, and a raiser
        my_predbat.is_running = lambda: True
        response = asyncio.run(web_iface.html_api_ping(_FakeRequest()))
        if response.status != 200:
            print(f"  ERROR: ping while running should be 200, got {response.status}")
            failed = True
        my_predbat.is_running = lambda: False
        response = asyncio.run(web_iface.html_api_ping(_FakeRequest()))
        if response.status != 500:
            print(f"  ERROR: ping while stopped should be 500, got {response.status}")
            failed = True

        def _raising_is_running():
            """Raise, to exercise the ping route's guard."""
            raise RuntimeError("task6 is_running explosion")

        my_predbat.is_running = _raising_is_running
        response = asyncio.run(web_iface.html_api_ping(_FakeRequest()))
        if response.status != 500:
            print(f"  ERROR: a raising is_running should 500 the ping, got {response.status}")
            failed = True

        # html_api_power_flow: the car and predheat guard shapes, then a raising get_arg
        web_iface.get_arg = _stub_get_arg
        response = asyncio.run(web_iface.html_api_power_flow(_FakeRequest()))
        if response.status != 200:
            print(f"  ERROR: the power-flow API should succeed with hostile arg shapes, got {response.status}")
            failed = True
        web_iface.get_arg = _raising_get_arg
        response = asyncio.run(web_iface.html_api_power_flow(_FakeRequest()))
        if response.status != 500:
            print(f"  ERROR: a raising get_arg should 500 the power-flow API, got {response.status}")
            failed = True
        del web_iface.__dict__["get_arg"]

        # html_api_plan_data: the full response, the unchanged conditional fetch, and the no-data case
        plan_state = {"timestamp": "2026-12-05 01:00:00", "plan": "task6"}

        def _plan_state(entity_id=None, default=None, attribute=None, **kwargs):
            """Serve the plan entity's raw attribute and delegate every other lookup."""
            if entity_id and entity_id.endswith(".plan_html") and attribute == "raw":
                return plan_state
            return saved_gsw(entity_id, default=default, attribute=attribute, **kwargs)

        web_iface.get_state_wrapper = _plan_state
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={}))).text)
        if payload.get("unchanged") is not False or not payload.get("overrides_hash"):
            print(f"  ERROR: a full plan-data fetch should report changes and carry a hash, got {payload}")
            failed = True
        plan_hash = payload.get("overrides_hash")
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={"newest_timestamp": "2026-12-05 01:00:00", "overrides_hash": plan_hash}))).text)
        if payload.get("unchanged") is not True or payload.get("overrides_hash") != plan_hash:
            print(f"  ERROR: a matching timestamp and hash should report unchanged, got {payload}")
            failed = True

        # One run publishes its plan twice with the same timestamp, and the second is still news
        plan_state["plan"] = "task6 again"
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={"newest_timestamp": "2026-12-05 01:00:00", "overrides_hash": plan_hash}))).text)
        if payload.get("unchanged") is not False or payload["plan"]["plan"] != "task6 again":
            print(f"  ERROR: a changed plan with the same timestamp should be sent, got {payload}")
            failed = True
        plan_hash = payload.get("overrides_hash")

        # When the clocks go back a new plan's stamp sorts as text below the old one, but it is still news
        plan_state["timestamp"] = "2026-10-25T01:05:00+0000"
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={"newest_timestamp": "2026-10-25T01:55:00+0100", "overrides_hash": plan_hash}))).text)
        if payload.get("unchanged") is not False:
            print(f"  ERROR: a plan made after the clocks went back should be sent, got {payload}")
            failed = True
        # The classic page picks the newest stamp as text, so it sends the old one: that must not make every poll a redraw
        plan_hash = payload.get("overrides_hash")
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={"newest_timestamp": "2026-10-25T01:55:00+0100", "overrides_hash": plan_hash}))).text)
        if payload.get("unchanged") is not True:
            print(f"  ERROR: the same plan should not be sent again after the clocks went back, got {payload}")
            failed = True

        # The hash the classic page starts with matches, so its first poll doesn't redraw it either
        page = asyncio.run(web_iface.html_plan_legacy(_FakeRequest())).text
        if f'window.overridesHash = "{plan_hash}"' not in page:
            print("  ERROR: the classic plan page should start with the hash of what it shows")
            failed = True

        def _no_state(entity_id=None, default=None, attribute=None, **kwargs):
            """Answer every entity lookup with nothing, for the no-data case."""
            return None

        web_iface.get_state_wrapper = _no_state
        payload = json.loads(asyncio.run(web_iface.html_api_plan_data(_FakeRequest(query={}))).text)
        if payload.get("unchanged") is not True:
            print(f"  ERROR: a plan-data fetch with no server data should report unchanged, got {payload}")
            failed = True
        web_iface.get_state_wrapper = saved_gsw

        # html_api_login: malformed JSON, a missing token, no Host header, and the success redirect
        response = asyncio.run(web_iface.html_api_login(_BadJSONRequest()))
        if response.status != 400:
            print(f"  ERROR: a malformed JSON body should 400 the login, got {response.status}")
            failed = True
        response = asyncio.run(web_iface.html_api_login(_FakeRequest(body={"redirect": "/"})))
        if response.status != 400:
            print(f"  ERROR: a missing token should 400 the login, got {response.status}")
            failed = True
        response = asyncio.run(web_iface.html_api_login(_FakeRequest(body={"token": "abc"}, headers={})))
        if response.status != 400:
            print(f"  ERROR: a missing Host header should 400 the login, got {response.status}")
            failed = True
        response = asyncio.run(web_iface.html_api_login(_FakeRequest(body={"token": "abc", "redirect": "/dash"}, headers={"Host": "task6.example.com:8090"})))
        if not isinstance(response, aiohttp_web.HTTPFound) or response.status != 302:
            print(f"  ERROR: a valid login should redirect, got {response!r}")
            failed = True
    finally:
        if saved_args_compare_active is _MISSING_SENTINEL:
            my_predbat.args.pop("compare_active", None)
        else:
            my_predbat.args["compare_active"] = saved_args_compare_active
        for item in my_predbat.CONFIG_ITEMS:
            name = item.get("name")
            if name in saved_manual:
                item.clear()
                item.update(saved_manual[name])
        my_predbat.comparison = saved_comparison
        if saved_is_running is _MISSING_SENTINEL:
            my_predbat.__dict__.pop("is_running", None)
        else:
            my_predbat.__dict__["is_running"] = saved_is_running
        my_predbat.car_charging_energy = saved_car_energy
        web_iface.get_state_wrapper = saved_gsw
        if saved_get_arg is _MISSING_SENTINEL:
            web_iface.__dict__.pop("get_arg", None)
        else:
            web_iface.__dict__["get_arg"] = saved_get_arg
        if "set_state_external" in web_iface.__dict__:
            del web_iface.__dict__["set_state_external"]

    if not failed:
        print("PASS: the JSON API routes serve their payloads and reject bad input")
    return failed


def test_web_page_handlers(my_predbat):
    """The HTML page routes: log page filters, config POST, the config editor renderer, debug apps, dash POST and status."""
    print("**** test_web_page_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5099)
    failed = False
    old_cwd = os.getcwd()
    _clear_scratch()

    saved_default_log = web_iface.default_log
    saved_dashboard_index = my_predbat.dashboard_index
    saved_dashboard_index_app = dict(my_predbat.dashboard_index_app)
    saved_arg_errors = my_predbat.arg_errors
    saved_is_running = my_predbat.__dict__.get("is_running", _MISSING_SENTINEL)
    try:
        os.chdir(SCRATCH_DIR)

        # html_log: each filter parameter selects its tab, and an unrelated parameter falls to the default
        for query in ({"errors": ""}, {"warnings": ""}, {"info": ""}, {"all": ""}, {"page": "1"}):
            try:
                response = asyncio.run(web_iface.html_log(_FakeRequest(query=query)))
            except Exception as e:
                print(f"  ERROR: html_log({query}) raised {type(e).__name__}: {e}")
                failed = True
                continue
            if response.status != 200 or "logTable" not in response.text:
                print(f"  ERROR: html_log({query}) should render the log page, got {response.status}")
                failed = True
        web_iface.default_log = saved_default_log

        # html_config_post: every value conversion, then the redirect back to the config page
        form = {"switch.task6_sw": "on", "switch.task6_sw2": "off", "input_number.task6_n": "3.5", "task6_text": "None", "": "x"}
        try:
            asyncio.run(web_iface.html_config_post(_FakeRequest(form=form)))
            print("  ERROR: html_config_post should redirect back to the config page")
            failed = True
        except aiohttp_web.HTTPFound:
            pass
        except Exception as e:
            print(f"  ERROR: html_config_post raised {type(e).__name__}: {e}")
            failed = True

        # render_type: the nested-editing shapes with and without a row counter, the unresolved
        # placeholder, and the entity-pattern branch with a live state
        text = web_iface.render_type("task6_list", [1, 2], "", row_counter=[0])
        if "add_anchor" not in text or "nested_row_1" not in text:
            print(f"  ERROR: a counter-list should render indexed rows and an add anchor: {text[:200]}")
            failed = True
        text = web_iface.render_type("task6_list", [1, 2], "", row_counter=None)
        if "nested_row" in text or "add_anchor" in text:
            print(f"  ERROR: a counter-less list should render bare rows: {text[:200]}")
            failed = True
        text = web_iface.render_type("task6_dict", {"a": 1}, "", row_counter=None)
        if "nested_row" in text or "add_anchor" in text:
            print(f"  ERROR: a counter-less dict should render bare rows: {text[:200]}")
            failed = True
        text = web_iface.render_type("task6_braced", "{unknown_placeholder}", "")
        if "#FFAAAA" not in text:
            print(f"  ERROR: an unresolvable placeholder should render highlighted: {text[:200]}")
            failed = True

        def _entity_state(entity_id=None, default=None, attribute=None, **kwargs):
            """Answer every entity lookup with a live state, for the entity-pattern branch."""
            if entity_id:
                return "5"
            return default

        saved_gsw = web_iface.get_state_wrapper
        web_iface.get_state_wrapper = _entity_state
        text = web_iface.render_type("task6_entity", "sensor.task6_thing", "")
        if "./entity?entity_id=" not in text:
            print(f"  ERROR: an entity-pattern value with a live state should link to the entity page: {text[:200]}")
            failed = True
        text = web_iface.render_type("task6_entity", "sensor.task6_thing$attribute", "")
        if "./entity?entity_id=" not in text:
            print(f"  ERROR: a $-attribute entity value should link to the entity page: {text[:200]}")
            failed = True
        text = web_iface.render_type("task6_entity", "sensor.task6_thing$one$two", "")
        if './entity?entity_id=sensor.task6_thing"' not in text:
            print(f"  ERROR: a second $ in an entity value should not break the page: {text[:200]}")
            failed = True
        saved_args = web_iface.base.args
        for held, expected in (("sensor.task6_thing", "./entity?entity_id=sensor.task6_thing"), ([1, 2], "[1, 2]"), (7, "7")):
            web_iface.base.args = {"task6": held}
            text = web_iface.render_type("task6_braced", "{task6}", "")
            if expected not in text:
                print(f"  ERROR: a template that names a setting holding {held} should render that value: {text[:200]}")
                failed = True
        web_iface.base.args = saved_args
        web_iface.get_state_wrapper = saved_gsw

        # html_debug_apps: the masked download, the fail-closed guard on malformed YAML, and masked=0
        with open(os.path.join(SCRATCH_DIR, "apps.yaml"), "w") as f:
            f.write("pred_bat:\n  task6_api_key: !secret api_key\n  task6_plain: value\n")
        response = asyncio.run(web_iface.html_debug_apps(_FakeRequest()))
        if response.status != 200:
            print(f"  ERROR: the masked apps.yaml download should succeed, got {response.status}")
            failed = True
        with open(os.path.join(SCRATCH_DIR, "apps.yaml"), "w") as f:
            f.write("pred_bat:\n  - [unterminated\n")
        response = asyncio.run(web_iface.html_debug_apps(_FakeRequest()))
        if response.status != 200 or "could not parse" not in _response_text(response):
            print(f"  ERROR: a malformed apps.yaml should fail closed: {response.status}")
            failed = True
        with open(os.path.join(SCRATCH_DIR, "apps.yaml"), "w") as f:
            f.write("pred_bat:\n  task6_plain: value\n")
        response = asyncio.run(web_iface.html_debug_apps(_FakeRequest(query={"masked": "0"})))
        if response.status != 200:
            print(f"  ERROR: the unmasked apps.yaml download should succeed, got {response.status}")
            failed = True

        # html_dash_post: every control the legacy dashboard posts, then the raiser path
        # debug_enable is an expert-mode config item, no longer a dashboard control, so a posted value is ignored
        form = {"mode": "Control filled", "debug_enable": "on", "set_read_only": "off", "active": "on", "unknown": "x"}
        dash_writes = []

        async def _record_write(entity_id, state, attributes=None):
            """Record each entity the dashboard POST writes."""
            dash_writes.append(entity_id)

        web_iface.set_state_external = _record_write
        try:
            asyncio.run(web_iface.html_dash_post(_FakeRequest(form=form)))
            print("  ERROR: html_dash_post should redirect back to the dashboard")
            failed = True
        except aiohttp_web.HTTPFound:
            pass
        except Exception as e:
            print(f"  ERROR: html_dash_post raised {type(e).__name__}: {e}")
            failed = True
        finally:
            del web_iface.__dict__["set_state_external"]
        expected_writes = [f"select.{web_iface.prefix}_mode", f"switch.{web_iface.prefix}_set_read_only", f"switch.{web_iface.prefix}_active"]
        if dash_writes != expected_writes:
            print(f"  ERROR: html_dash_post should write only {expected_writes}, wrote {dash_writes}")
            failed = True

        async def _raiser(entity_id, state, attributes=None):
            """Raise, the way a disconnected HA interface would."""
            raise RuntimeError("task6 set_state_external explosion")

        web_iface.set_state_external = _raiser
        try:
            asyncio.run(web_iface.html_dash_post(_FakeRequest(form=form)))
            print("  ERROR: html_dash_post should swallow the raiser and still redirect")
            failed = True
        except aiohttp_web.HTTPFound:
            pass
        finally:
            del web_iface.__dict__["set_state_external"]

        # get_status_html: the is_running raiser, a Warn status, a healthy status, an unparseable
        # last_started, config errors and a second app's entities
        status_entity = web_iface.prefix + ".status"
        last_started_entity = web_iface.prefix + ".last_started"
        my_predbat.dashboard_index = saved_dashboard_index if saved_dashboard_index else ["sensor.task6_fake"]
        my_predbat.dashboard_index_app["sensor.task6_fake"] = "task6app"
        my_predbat.arg_errors = {"task6": "apps.yaml error"}
        status_calls = (("Warn: task6 status", True, "not-a-time"), ("Healthy", True, "2026-12-05 01:00:00"))
        for status_text, running, last_started in status_calls:

            def _status_state(entity_id=None, default=None, attribute=None, **kwargs):
                """Serve the status and last_started entities, delegate the rest."""
                if entity_id == status_entity:
                    if attribute == "last_updated":
                        return "not-a-time"
                    if attribute == "detail":
                        return "detail text"
                    if attribute == "debug":
                        return "debug <text>"
                    return status_text
                if entity_id == last_started_entity:
                    return last_started
                return saved_gsw(entity_id, default=default, attribute=attribute, **kwargs)

            web_iface.get_state_wrapper = _status_state
            my_predbat.is_running = lambda: running
            try:
                text = web_iface.get_status_html("v9.9.9")
            except Exception as e:
                print(f"  ERROR: get_status_html raised {type(e).__name__}: {e}")
                failed = True
                continue
            if "debug_enable" in text or "Debug Enable" in text:
                print("  ERROR: the classic status table should no longer carry the debug_enable switch")
                failed = True
            if status_text in ("Warn: task6 status",) and "Warn:" not in text:
                print("  ERROR: a Warn status should render on the status page")
                failed = True
            if status_text == "Healthy" and "unhealthy" in text:
                print("  ERROR: a healthy running status should not render the unhealthy row")
                failed = True
        if "apps.yaml has 1 errors" not in web_iface.get_status_html("v9.9.9"):
            print("  ERROR: config errors should count on the status page")
            failed = True
        web_iface.get_state_wrapper = saved_gsw
        my_predbat.arg_errors = saved_arg_errors
        my_predbat.dashboard_index_app.clear()
        my_predbat.dashboard_index_app.update(saved_dashboard_index_app)
        if saved_is_running is _MISSING_SENTINEL:
            my_predbat.__dict__.pop("is_running", None)
        else:
            my_predbat.__dict__["is_running"] = saved_is_running
    finally:
        os.chdir(old_cwd)
        web_iface.default_log = saved_default_log
        my_predbat.dashboard_index = saved_dashboard_index
        my_predbat.arg_errors = saved_arg_errors

    if not failed:
        print("PASS: the page routes render, filter and redirect as the dashboard expects")
    return failed


def test_web_compare_handlers(my_predbat):
    """The tariff comparison JSON and page render every branch of the comparison table."""
    print("**** test_web_compare_handlers ****")
    web_iface = WebInterface(my_predbat, web_port=5100)
    failed = False

    full_results = {}
    for tariff_id in ("task6_a", "task6_b"):
        full_results[tariff_id] = {
            "entity_id": "sensor.task6_compare_" + tariff_id[-1],
            "date": "2026-12-04 01:00:00",
            "metric": 12345,
            "cost": 1000,
            "cost10": 500,
            "export_kwh": 1,
            "import_kwh": 2,
            "soc": 50,
            "final_iboost": 0,
            "final_carbon_g": 10,
            "best": False,
            "existing_tariff": True,
            "raw": "plan html",
            "html": "<p>task6</p>",
        }

    class Task6Comparison:
        """A stand-in tariff comparison whose first answer per id is empty and later ones are full."""

        def __init__(self, full):
            """Store the full results and the per-id call count."""
            self._full = full
            self._seen = {}

        def get_comparison(self, tariff_id):
            """Return empty on the first call for an id the test marks stateful, full afterwards."""
            seen = self._seen.get(tariff_id, 0)
            self._seen[tariff_id] = seen + 1
            if tariff_id == "task6_a" and seen == 0:
                return {}
            return self._full.get(tariff_id, {})

    saved_args = {name: my_predbat.args.get(name, _MISSING_SENTINEL) for name in ("compare_list", "compare_active")}
    saved_num_cars = my_predbat.num_cars
    saved_iboost = my_predbat.iboost_enable
    saved_carbon = my_predbat.carbon_enable
    saved_comparison = my_predbat.comparison
    saved_acw = web_iface.__dict__.get("average_cost_window", _MISSING_SENTINEL)
    saved_r7d = web_iface.__dict__.get("rolling_7d_average", _MISSING_SENTINEL)
    saved_get_arg = web_iface.__dict__.get("get_arg", _MISSING_SENTINEL)
    try:
        # compare_active is an entity-backed config item, so get_ha_config() answers it before the
        # args fallback ever runs: shadow get_arg to flip the active flag and delegate the rest.
        real_get_arg = web_iface.get_arg

        def _compare_get_arg(arg, default=None, **kwargs):
            """Answer compare_active with the flag the test wants, delegate every other argument."""
            if arg == "compare_active":
                return _compare_get_arg.active_flag
            return real_get_arg(arg, default=default, **kwargs)

        _compare_get_arg.active_flag = False
        web_iface.get_arg = _compare_get_arg

        my_predbat.args["compare_list"] = [{"id": "task6_a", "name": "Task6 A"}, {"id": "task6_b", "name": "Task6 B"}]
        my_predbat.iboost_enable = True
        my_predbat.carbon_enable = True
        web_iface.average_cost_window = lambda data, days: (100, 3)
        web_iface.rolling_7d_average = lambda data: {"2026-12-04": 100}

        # get_compare_data(): no cars, then cars configured
        my_predbat.num_cars = 0
        my_predbat.comparison = Task6Comparison(full_results)
        payload = json.loads(asyncio.run(web_iface.html_api_compare(_FakeRequest())).text)
        if len(payload.get("tariffs", [])) != 2 or not payload.get("configured"):
            print(f"  ERROR: the compare API should list both tariffs, got {payload}")
            failed = True
        my_predbat.num_cars = 1
        my_predbat.comparison = Task6Comparison(full_results)
        payload = json.loads(asyncio.run(web_iface.html_api_compare(_FakeRequest())).text)
        if payload.get("show_iboost") is not True or payload.get("show_carbon") is not True:
            print(f"  ERROR: the compare API should flag the iboost and carbon columns, got {payload}")
            failed = True

        # html_compare(): inactive button, then active; no cars, then cars
        _compare_get_arg.active_flag = False
        my_predbat.num_cars = 0
        my_predbat.comparison = Task6Comparison(full_results)
        response = asyncio.run(web_iface.html_compare(_FakeRequest()))
        text = _response_text(response)
        if "Compare now" not in text or "Existing" not in text:
            print("  ERROR: the compare page should render the inactive button and the existing-tariff mark")
            failed = True
        _compare_get_arg.active_flag = True
        my_predbat.num_cars = 1
        my_predbat.comparison = Task6Comparison(full_results)
        response = asyncio.run(web_iface.html_compare(_FakeRequest()))
        text = _response_text(response)
        if "Running.." not in text:
            print("  ERROR: the active compare page should render the running button")
            failed = True
        # The no-car series is appended when num_cars > 0, but render_chart() skips any series whose
        # data is empty and the fixture keeps no car-cost history, so its name never reaches the page.

        # A comparison that answers nothing at all still renders the table with empty cells
        my_predbat.comparison = Task6Comparison({})
        response = asyncio.run(web_iface.html_compare(_FakeRequest()))
        text = _response_text(response)
        if "Running.." not in text or "comparison-table" not in text:
            print("  ERROR: an empty comparison should still render the active table")
            failed = True
    finally:
        for name, value in saved_args.items():
            if value is _MISSING_SENTINEL:
                my_predbat.args.pop(name, None)
            else:
                my_predbat.args[name] = value
        my_predbat.num_cars = saved_num_cars
        my_predbat.iboost_enable = saved_iboost
        my_predbat.carbon_enable = saved_carbon
        my_predbat.comparison = saved_comparison
        if saved_acw is _MISSING_SENTINEL:
            web_iface.__dict__.pop("average_cost_window", None)
        else:
            web_iface.__dict__["average_cost_window"] = saved_acw
        if saved_r7d is _MISSING_SENTINEL:
            web_iface.__dict__.pop("rolling_7d_average", None)
        else:
            web_iface.__dict__["rolling_7d_average"] = saved_r7d
        if saved_get_arg is _MISSING_SENTINEL:
            web_iface.__dict__.pop("get_arg", None)
        else:
            web_iface.__dict__["get_arg"] = saved_get_arg

    if not failed:
        print("PASS: the tariff comparison API and page render every branch")
    return failed


def run_web_tests(my_predbat):
    """Run every web.py helper and handler test, returning True if any of them failed."""
    failed = False
    failed |= test_subtract_series_nearest_matching(my_predbat)
    failed |= test_daily_chart_math_helpers(my_predbat)
    failed |= test_state_color_and_pounds(my_predbat)
    failed |= test_yaml_path_editing_helpers(my_predbat)
    failed |= test_entity_filter_helpers(my_predbat)
    failed |= test_editable_secret_and_raw_value_helpers(my_predbat)
    failed |= test_object_introspection_helpers(my_predbat)
    failed |= test_web_chart_dispatch_handlers(my_predbat)
    failed |= test_web_entity_control_handlers(my_predbat)
    failed |= test_web_browse_download_handlers(my_predbat)
    failed |= test_web_override_handlers(my_predbat)
    failed |= test_web_config_save_handlers(my_predbat)
    failed |= test_web_power_icons(my_predbat)
    failed |= test_web_api_handlers(my_predbat)
    failed |= test_web_page_handlers(my_predbat)
    failed |= test_web_compare_handlers(my_predbat)
    return failed
