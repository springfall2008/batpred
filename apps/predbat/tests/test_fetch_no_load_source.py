# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Regression test for #5092: with no load source, the real fetch_sensor_data() raises LoadSourceMissing,
which plan_once() turns into a skipped cycle, rather than a plain ValueError that reached the main
loop's generic handler and logged a traceback every cycle.

The status message must also name the right cause: nothing configured, or a configured load
forecast that has returned no data yet.

test_fetch_extra_load_forecast() covers the load-forecast fetch itself: the load_forecast arg as a
string, a dict state and an "$attribute" reference, the empty-entity and raising-sensor guards, the
additive merge of two sources sharing minutes, and the pass-through of an ml_forecast.
"""

from datetime import timedelta

from fetch import LoadSourceMissing
from predbat import PredBat


class _PastLoadSection(Exception):
    """Raised by the test's hook to stop fetch_sensor_data() once it is past the load-source check."""

LOAD_ARGS = ("load_today", "load_forecast", "ge_cloud_data", "iboost_energy_today", "load_ml_enable", "load_ml_source")


def _run_fetch(my_predbat, extra_args, forecast=None):
    """
    Run the real fetch_sensor_data() with no load_today and the given extra args, and return
    (raised exception, recorded status message, remaining planned dispatches). forecast is what the load forecast fetch returns
    ({} by default, an unavailable sensor). The fetch is stopped with _PastLoadSection at the first
    read after the load section. Restores the instance and its args afterwards.
    """
    saved_state = dict(my_predbat.__dict__)
    saved_args = dict(my_predbat.args)
    statuses = []
    raised = None
    try:
        for key in LOAD_ARGS:
            my_predbat.args.pop(key, None)
        my_predbat.octopus_slots_planned = {0: [{"source": "smart-charge"}]}
        my_predbat.args.update(extra_args)
        my_predbat.args["import_today"] = "sensor.import_today"
        forecast = forecast or {}
        my_predbat.fetch_extra_load_forecast = lambda *args, **kwargs: (dict(forecast), [forecast] if forecast else [])

        def past_load_section(*args, **kwargs):
            """The import_today read straight after the load section: stop the fetch here."""
            raise _PastLoadSection()

        my_predbat.minute_data_import_export = past_load_section
        my_predbat.record_status = lambda message, **kwargs: statuses.append(message)
        try:
            my_predbat.fetch_sensor_data(save=False)
        except Exception as e:
            raised = e
        planned = my_predbat.octopus_slots_planned
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)
    return raised, statuses[-1] if statuses else None, planned


def test_fetch_no_load_source(my_predbat):
    """
    Check the real fetch_sensor_data() raises LoadSourceMissing (a ValueError subclass, so older
    callers still catch it) with a status message that matches why there is no load data.
    """
    failed = 0
    print("Test fetch_no_load_source: no load source raises LoadSourceMissing with the right status (#5092)")

    cases = [
        ("nothing configured", {}, "load_today not set (in apps.yaml, or by a component's automatic configuration)"),
        # Load ML trains on load_today, so it cannot be the missing source's stand-in
        ("Load ML with no load_today", {"load_ml_enable": True, "load_ml_source": True}, "load_today not set (in apps.yaml, or by a component's automatic configuration)"),
        ("load_forecast with no value", {"load_forecast": []}, "load_today not set (in apps.yaml, or by a component's automatic configuration)"),
        ("load_forecast returned no data",{"load_forecast": "sensor.load_forecast_unavailable"}, "the load forecast returned no data"),
    ]
    for name, extra_args, expect_status in cases:
        raised, status, planned = _run_fetch(my_predbat, extra_args)
        if planned:
            print("ERROR: {}: stale dispatches still available to the poll after a failed fetch".format(name))
            failed = 1
        if not isinstance(raised, LoadSourceMissing):
            print("ERROR: {}: expected LoadSourceMissing, got {!r}".format(name, raised))
            failed = 1
        if not status or expect_status not in status:
            print("ERROR: {}: status {!r} does not contain {!r}".format(name, status, expect_status))
            failed = 1

    # A load_forecast that does return data is a load source: the fetch carries on past the check
    raised, _, _ = _run_fetch(my_predbat, {"load_forecast": "sensor.load_forecast"}, forecast={0: 0.0, 30: 0.5})
    if not isinstance(raised, _PastLoadSection):
        print("ERROR: load_forecast with data: expected the fetch to pass the load section, got {!r}".format(raised))
        failed = 1

    return failed


def _check(failed, condition, message):
    """Print ERROR for a failed assertion and accumulate the failure count."""
    if condition:
        return failed
    print("ERROR: {}".format(message))
    return failed + 1


def test_fetch_extra_load_forecast(my_predbat):
    """
    The real fetch_extra_load_forecast(): a string load_forecast arg, a dict state and an "$attribute"
    reference are all fetched and converted to the same minute-indexed forecast; an empty entity warns and
    is skipped; a raising get_state_wrapper is logged and the source skipped; two sources sharing minutes
    merge additively; and an ml_forecast with no load_forecast arg passes through untouched.
    """
    print("Test fetch_extra_load_forecast: the load forecast sources are fetched, converted and merged")
    failed = 0
    saved_state = dict(my_predbat.__dict__)
    saved_args = dict(my_predbat.args)
    saved_items = dict(my_predbat.ha_interface.dummy_items)
    logs = []
    try:
        my_predbat.log = lambda message, *a, **k: logs.append(str(message))
        midnight = my_predbat.midnight_utc
        my_predbat.ha_interface.dummy_items["sensor.load_forecast_test"] = [
            {"energy": 0.5, "last_updated": (midnight + timedelta(minutes=60)).isoformat()},
            {"energy": 0.75, "last_updated": (midnight + timedelta(minutes=120)).isoformat()},
        ]

        # A string load_forecast arg becomes a one-entity list; the list state is fetched as-is
        my_predbat.args["load_forecast"] = "sensor.load_forecast_test"
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, len(array) == 1, "str arg: the forecast array should hold one source, got {}".format(len(array)))
        failed = _check(failed, len(final) == (my_predbat.forecast_days + 1) * 24 * 60, "str arg: the final forecast should span forecast_days+1 days, got {} minutes".format(len(final)))
        failed = _check(failed, final.get(0) == 0.5, "str arg: minute 0 should hold the first record's 0.5 kWh, got {!r}".format(final.get(0)))
        failed = _check(failed, final.get(60) == 0.5, "str arg: minute 60 should hold the first record's 0.5 kWh, got {!r}".format(final.get(60)))
        failed = _check(failed, abs(final.get(119, 0.0) - 0.7458) < 1e-4, "str arg: minute 119 should be on the ramp to the second record, got {!r}".format(final.get(119)))
        failed = _check(failed, final.get(4319) == 0.5, "str arg: the last minute should hold 0.5 kWh, got {!r}".format(final.get(4319)))
        failed = _check(failed, "Loaded the load forecast from sensor.load_forecast_test load sensor; from midnight 0.5kWh to now 0.5kWh to midnight 0.5kwh" in logs, "str arg: the loaded-forecast log is missing: {!r}".format(logs))
        str_final = final

        # A dict state is converted to the array form and fetches the same forecast
        my_predbat.args["load_forecast"] = "sensor.load_forecast_dict"
        my_predbat.ha_interface.dummy_items["sensor.load_forecast_dict"] = {
            "state": {
                (midnight + timedelta(minutes=60)).isoformat(): 0.5,
                (midnight + timedelta(minutes=120)).isoformat(): 0.75,
            }
        }
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, len(array) == 1, "dict state: the forecast array should hold one source, got {}".format(len(array)))
        failed = _check(failed, final == str_final, "dict state: the dict state should fetch the same forecast as the list state, got {!r}".format(final))

        # An "$attribute" reference splits into entity and attribute, and fetches the attribute
        my_predbat.args["load_forecast"] = "sensor.load_forecast_attr$results"
        my_predbat.ha_interface.dummy_items["sensor.load_forecast_attr"] = {
            "state": "ignored",
            "results": [{"energy": 1.0, "last_updated": (midnight + timedelta(minutes=60)).isoformat()}],
        }
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, len(array) == 1, "$attribute: the forecast array should hold one source, got {}".format(len(array)))
        failed = _check(failed, final.get(60) == 1.0, "$attribute: minute 60 should hold the attribute record's 1.0 kWh, got {!r}".format(final.get(60)))
        failed = _check(failed, final.get(4319) == 1.0, "$attribute: the last minute should hold 1.0 kWh, got {!r}".format(final.get(4319)))

        # An empty entity warns and is skipped; the next entity in the list still loads
        my_predbat.args["load_forecast"] = ["", "sensor.load_forecast_test"]
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, "Warn: Unable to fetch load forecast data, check your load_forecast setting in apps.yaml" in logs, "empty entity: the warning should be logged: {!r}".format(logs))
        failed = _check(failed, len(array) == 1, "empty entity: only the named entity should load, got {} sources".format(len(array)))
        failed = _check(failed, final.get(60) == 0.5, "empty entity: minute 60 should hold the named entity's 0.5 kWh, got {!r}".format(final.get(60)))

        # A raising get_state_wrapper is logged and the source skipped
        def boom(entity_id=None, **kwargs):
            """Raise the way a missing entity does."""
            raise ValueError("no such entity")

        my_predbat.get_state_wrapper = boom
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, final == {}, "exception: the skipped source should leave no forecast, got {!r}".format(final))
        failed = _check(failed, array == [], "exception: the skipped source should leave an empty array, got {!r}".format(array))
        failed = _check(failed, "Error: Unable to fetch load forecast data from sensor sensor.load_forecast_test, exception no such entity" in logs, "exception: the error should be logged: {!r}".format(logs))
        failed = _check(failed, "Warn: Unable to load the load forecast from sensor.load_forecast_test. Skipping forecast source." in logs, "exception: the skip warning should be logged: {!r}".format(logs))

        # Two sources sharing minutes merge additively
        my_predbat.get_state_wrapper = PredBat.get_state_wrapper.__get__(my_predbat, PredBat)
        my_predbat.args["load_forecast"] = ["sensor.load_forecast_test", "sensor.load_forecast_test2"]
        my_predbat.ha_interface.dummy_items["sensor.load_forecast_test2"] = [
            {"energy": 0.25, "last_updated": (midnight + timedelta(minutes=60)).isoformat()},
            {"energy": 0.25, "last_updated": (midnight + timedelta(minutes=120)).isoformat()},
        ]
        del logs[:]
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc)
        failed = _check(failed, len(array) == 2, "merge: the forecast array should hold both sources, got {}".format(len(array)))
        failed = _check(failed, final.get(60) == 0.75, "merge: minute 60 should hold both sources' 0.5 + 0.25 kWh, got {!r}".format(final.get(60)))
        failed = _check(failed, abs(final.get(119, 0.0) - 0.9958) < 1e-4, "merge: minute 119 should hold both sources' ramp, got {!r}".format(final.get(119)))
        failed = _check(failed, final.get(4319) == 0.75, "merge: the last minute should hold both sources' 0.5 + 0.25 kWh, got {!r}".format(final.get(4319)))

        # An ml_forecast with no load_forecast arg passes through untouched
        my_predbat.args["load_forecast"] = []
        final, array = my_predbat.fetch_extra_load_forecast(my_predbat.now_utc, ml_forecast={60: 0.1})
        failed = _check(failed, final == {60: 0.1}, "ml only: the final forecast should be the ml forecast alone, got {!r}".format(final))
        failed = _check(failed, array == [{60: 0.1}], "ml only: the array should hold the ml forecast alone, got {!r}".format(array))
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)
        for name in [name for name in my_predbat.__dict__ if name not in saved_state]:
            delattr(my_predbat, name)
        my_predbat.__dict__.update(saved_state)

    return failed
