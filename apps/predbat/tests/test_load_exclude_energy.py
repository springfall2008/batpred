# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
"""
Tests for load_exclude_energy (#6769): named sensors for loads other than EV chargers, taken out of the load history
whatever car_charging_hold is set to, and the warnings that point users still listing them in car_charging_energy at it.
"""

from datetime import timedelta
from unittest.mock import patch

from const import PREDICT_STEP
from output import HISTORY_DAY_FAKED_STATE
from tests.test_component_base import MockBase, TestComponent
from tests.test_filtered_load_minute import build_cumulative, reset as reset_filtering
from utils import load_exclude_entity_ids, load_exclude_split

ATTRS = (
    "load_exclude_energy",
    "load_exclude_subtract",
    "load_exclude_warned",
    "load_last_period",
    "load_last_period_excluded",
    "car_charging_energy_check_logged",
    "apps_yaml_overridden",
    "car_charging_hold",
    "car_charging_energy",
    "iboost_energy_subtract",
    "iboost_energy_today",
    "car_charging_threshold",
    "car_charging_rate",
    "battery_rate_max_discharge",
    "base_load",
    "num_cars",
    "max_days_previous",
)


def _cumulative_history(my_predbat, per_minute, days=3, base=0.0):
    """A cumulative kWh history of 5-minute records rising per_minute kWh a minute from base kWh, from days back to now."""
    history = []
    start = my_predbat.now_utc - timedelta(days=days)
    count = 0
    while start + timedelta(minutes=count) <= my_predbat.now_utc:
        when = start + timedelta(minutes=count)
        history.append({"state": str(round(base + count * per_minute, 4)), "last_updated": when.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
        count += 5
    return history


def _check(failed, condition, message):
    """Print an error and flag failure when condition is False."""
    if not condition:
        print("ERROR: " + message)
        return True
    return failed


def _entity_ids(failed):
    """load_exclude_entity_ids() reads a name-to-sensor mapping and names what is not a sensor."""
    entities, bad = load_exclude_entity_ids({"heat_pump": "sensor.ashp_energy_today", "kiln": "sensor.kiln_energy"})
    failed = _check(failed, entities == ["sensor.ashp_energy_today", "sensor.kiln_energy"] and bad == [], "a mapping should give its sensors in order, got {} {}".format(entities, bad))
    entities, bad = load_exclude_entity_ids({"heat_pump": "sensor.ashp_energy_today", "ashp": "sensor.ashp_energy_today"})
    failed = _check(failed, entities == ["sensor.ashp_energy_today"], "a sensor under two names should be read once, got {}".format(entities))
    entities, bad = load_exclude_entity_ids({"heat_pump": "sensor.ashp_energy_today", "kiln": 3})
    failed = _check(failed, entities == ["sensor.ashp_energy_today"] and bad == [("kiln", 3)], "a value that is not a sensor should be named, got {} {}".format(entities, bad))
    entities, bad = load_exclude_entity_ids({"heat_pump": "sensor.ashp_energy_today", "hot_water": None})
    failed = _check(failed, entities == ["sensor.ashp_energy_today"] and bad == [], "an unmatched re: (None) should be skipped, not called bad, got {} {}".format(entities, bad))
    kept, twice = load_exclude_split(["sensor.a", "sensor.b", "sensor.c"], ["sensor.zappi", "sensor.b"], "sensor.c", None)
    failed = _check(failed, kept == ["sensor.a"] and twice == ["sensor.b", "sensor.c"], "sensors in an active subtraction should be split off, got {} {}".format(kept, twice))
    for value in (["sensor.ashp_energy_today"], "sensor.ashp_energy_today", None):
        entities, bad = load_exclude_entity_ids(value)
        failed = _check(failed, entities == [] and bad == [], "{} is not a mapping and should give nothing, got {} {}".format(value, entities, bad))
    return failed


def _fetch_entities(my_predbat, failed):
    """Fetch.load_exclude_entities() warns once about a badly formed setting and ignores the bad parts."""
    logs = []
    with patch.object(my_predbat, "log", side_effect=logs.append):
        my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today", "kiln": "oops"}
        my_predbat.load_exclude_warned = set()
        entities = my_predbat.load_exclude_entities()
        failed = _check(failed, entities == ["sensor.ashp_energy_today"], "the sensor entry should be kept, got {}".format(entities))
        warns = [line for line in logs if line.startswith("Warn: load_exclude_energy") and "kiln: oops" in line]
        failed = _check(failed, len(warns) == 1, "expected one warning naming the bad entry, got {}".format(logs))
        my_predbat.load_exclude_entities()
        failed = _check(failed, len([line for line in logs if line.startswith("Warn: load_exclude_energy")]) == 1, "the warning should not repeat, got {}".format(logs))

        # A different problem after the first is still named
        my_predbat.args["load_exclude_energy"] = ["sensor.ashp_energy_today"]
        my_predbat.load_exclude_entities()
        my_predbat.args["load_exclude_energy"] = {"heat_pump": "ashp_energy_today"}
        my_predbat.load_exclude_entities()
        failed = _check(failed, any("heat_pump: ashp_energy_today" in line for line in logs), "a later, different mistake should still be named, got {}".format(logs))

        logs.clear()
        my_predbat.args["load_exclude_energy"] = ["sensor.ashp_energy_today"]
        my_predbat.load_exclude_warned = set()
        entities = my_predbat.load_exclude_entities()
        failed = _check(failed, entities == [], "a list is not a mapping and should be ignored, got {}".format(entities))
        failed = _check(failed, any("must give each load a name and a sensor" in line for line in logs), "a list should be warned about, got {}".format(logs))
        statuses = []
        with patch.object(my_predbat, "record_status", side_effect=lambda message, **kwargs: statuses.append(message)):
            my_predbat.load_exclude_entities()
            my_predbat.load_exclude_entities()
        failed = _check(failed, len(statuses) == 2, "a bad setting should stay on the status sensor every cycle, got {}".format(statuses))
        failed = _check(failed, len([line for line in logs if line.startswith("Warn: load_exclude_energy")]) == 1, "but be logged only once, got {}".format(logs))

        logs.clear()
        del my_predbat.args["load_exclude_energy"]
        my_predbat.load_exclude_warned = set()
        failed = _check(failed, my_predbat.load_exclude_entities() == [] and not logs, "unset should give nothing and say nothing, got {}".format(logs))
    return failed


def _fetch_history(my_predbat, failed):
    """load_excluded_energy() sums the named sensors' histories into one incrementing series."""
    history = {"sensor.ashp_energy_today": _cumulative_history(my_predbat, 0.01), "sensor.mixergy_energy": _cumulative_history(my_predbat, 0.02)}
    my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today", "hot_water": "sensor.mixergy_energy"}
    with patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: [history[entity_id]] if entity_id in history else None):
        data = my_predbat.load_excluded_energy(my_predbat.now_utc)
    del my_predbat.args["load_exclude_energy"]
    failed = _check(failed, bool(data), "the excluded loads' history should be read")
    if data:
        total = sum(my_predbat.get_from_incrementing(data, minute) for minute in range(60, 120))
        failed = _check(failed, abs(total - 1.8) < 0.05, "an hour of both loads should be 1.8 kWh (0.6 + 1.2), got {}".format(total))
    failed = _check(failed, my_predbat.load_excluded_energy(my_predbat.now_utc) == {}, "unset should give no history")

    # A sensor with less history than another: padded, the sum has no step where the shorter one starts
    history = {"sensor.ashp_energy_today": _cumulative_history(my_predbat, 0.01), "sensor.mixergy_energy": _cumulative_history(my_predbat, 0.02, days=1, base=5.0)}
    my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today", "hot_water": "sensor.mixergy_energy"}
    my_predbat.max_days_previous = 3
    with patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: [history[entity_id]] if entity_id in history else None):
        padded = my_predbat.load_excluded_energy(my_predbat.now_utc)
        # The same fetch unpadded, to show the check can fail: the shorter sensor's 5kWh starting total reads as one minute's load
        unpadded = my_predbat.minute_data_import_export(my_predbat.max_days_previous, my_predbat.now_utc, list(history), required_unit="kWh", pad=False)
    del my_predbat.args["load_exclude_energy"]
    failed = _check(failed, bool(padded), "both sensors' history should be read")
    minutes = range(0, my_predbat.max_days_previous * 24 * 60 - 10)
    worst_padded = max(my_predbat.get_from_incrementing(padded, minute) for minute in minutes)
    failed = _check(failed, worst_padded < 0.1, "load_excluded_energy() should pad, leaving no step in the summed series, largest minute {}kWh".format(worst_padded))
    worst_unpadded = max(my_predbat.get_from_incrementing(unpadded, minute) for minute in minutes)
    failed = _check(failed, worst_unpadded > 4.0, "unpadded should show the shorter sensor's starting total as a step, largest minute {}kWh".format(worst_unpadded))

    # A sensor in car_charging_energy as well, while that is subtracted, is left to it so it is removed once
    logs = []
    fetched = []
    my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today", "hot_water": "sensor.mixergy_energy"}
    my_predbat.args["car_charging_energy"] = ["sensor.zappi_charge_added_session", "sensor.ashp_energy_today"]
    my_predbat.load_exclude_warned = set()
    my_predbat.car_charging_hold = True
    my_predbat.car_charging_energy = build_cumulative({10: 0.1}, 40)
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: fetched.append(entity_id)):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    twice = [line for line in logs if line.startswith("Info: ['sensor.ashp_energy_today'] is in load_exclude_energy and also in car_charging_energy")]
    failed = _check(failed, len(twice) == 1, "a sensor listed in both should be logged once, got {}".format(logs))
    failed = _check(failed, "sensor.ashp_energy_today" not in fetched and "sensor.mixergy_energy" in fetched, "it should be left to car_charging_energy, got fetches {}".format(fetched))

    # Car hold on but no car history loaded: get_filtered_load_window() subtracts no car energy, so load_exclude_energy keeps it
    fetched.clear()
    my_predbat.car_charging_energy = {}
    with patch.object(my_predbat, "log"), patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: fetched.append(entity_id)):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, "sensor.ashp_energy_today" in fetched, "with no car history it should be removed through load_exclude_energy, got fetches {}".format(fetched))

    # With car_charging_hold off the car list is not subtracted, so load_exclude_energy keeps it
    fetched.clear()
    my_predbat.car_charging_energy = build_cumulative({10: 0.1}, 40)
    my_predbat.car_charging_hold = False
    with patch.object(my_predbat, "log"), patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: fetched.append(entity_id)):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, "sensor.ashp_energy_today" in fetched, "with car_charging_hold off it should be removed through load_exclude_energy, got fetches {}".format(fetched))
    my_predbat.car_charging_energy = {}
    my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today"}
    my_predbat.args["car_charging_energy"] = ["sensor.zappi_charge_added_session"]
    my_predbat.load_exclude_warned = set()
    logs.clear()
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", return_value=None):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, not any("also in car_charging_energy" in line for line in logs), "separate sensors should not be logged, got {}".format(logs))

    # No history at all for the excluded sensors: warned once and kept on the status sensor, as for car_charging_energy
    logs.clear()
    statuses = []
    my_predbat.load_exclude_warned = set()
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", return_value=None), patch.object(my_predbat, "record_status", side_effect=lambda message, **kwargs: statuses.append(message)):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, len([line for line in logs if "no history could be loaded" in line]) == 1, "missing history should be warned about once, got {}".format(logs))
    failed = _check(failed, len([status for status in statuses if "has no history" in status]) == 2, "and kept on the status sensor every cycle, got {}".format(statuses))
    history = {"sensor.ashp_energy_today": _cumulative_history(my_predbat, 0.01)}
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", side_effect=lambda entity_id, **kwargs: [history[entity_id]] if entity_id in history else None):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", return_value=None), patch.object(my_predbat, "record_status"):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, len([line for line in logs if "no history could be loaded" in line]) == 2, "missing history coming back after recovering should be logged again, got {}".format(logs))
    return failed


def _filtered_window(my_predbat, failed):
    """get_filtered_load_window() subtracts the excluded loads with car_charging_hold off, unless load_exclude_subtract is off."""
    reset_filtering(my_predbat)
    data = build_cumulative({10: 0.1, 11: 0.2, 12: 0.3}, 40)
    my_predbat.load_exclude_energy = build_cumulative({10: 0.05, 12: 0.05}, 40)
    my_predbat.load_exclude_subtract = True
    load, raw = my_predbat.get_filtered_load_window(data, [10, 11, 12], 3)
    failed = _check(failed, abs(load - 0.5) < 1e-9 and abs(raw - 0.6) < 1e-9, "the window should lose 0.1 kWh of excluded load, got {} raw {}".format(load, raw))

    my_predbat.car_charging_hold = True
    my_predbat.car_charging_energy = build_cumulative({11: 0.1}, 40)
    load, _ = my_predbat.get_filtered_load_window(data, [10, 11, 12], 3)
    failed = _check(failed, abs(load - 0.4) < 1e-9, "excluded and car energy should both come off, got {}".format(load))

    reset_filtering(my_predbat)
    my_predbat.load_exclude_subtract = False
    load, _ = my_predbat.get_filtered_load_window(data, [10, 11, 12], 3)
    failed = _check(failed, abs(load - 0.6) < 1e-9, "with load_exclude_subtract off the real load should be kept, got {}".format(load))
    failed = _check(failed, "load_exclude_subtract" in HISTORY_DAY_FAKED_STATE, "the History view should wind load_exclude_subtract back with the other subtraction switches")
    return failed


def _car_energy_check(my_predbat, failed):
    """car_charging_energy_check() compares the apps.yaml list with the list in use, whoever replaced it."""
    saved_snapshot = getattr(my_predbat, "args_from_apps_yaml", None)
    zappi = "sensor.myenergi_zappi_aaa_charge_added_session"
    logs = []

    def check(raw, live, num_cars=1, replaced=True, moved=None):
        """Run the check once against an apps.yaml list and a list in use, returning the lines logged."""
        logs.clear()
        if moved:
            my_predbat.args["load_exclude_energy"] = moved
        else:
            my_predbat.args.pop("load_exclude_energy", None)
        my_predbat.apps_yaml_overridden = {"car_charging_energy"} if replaced else set()
        my_predbat.num_cars = num_cars
        my_predbat.args_from_apps_yaml = {"car_charging_energy": raw} if raw is not None else {}
        my_predbat.args["car_charging_energy"] = live
        my_predbat.car_charging_energy_check_logged = None
        my_predbat.car_charging_energy_check()
        return list(logs)

    try:
        with patch.object(my_predbat, "log", side_effect=logs.append):
            # The user's own list, longer than num_cars and in use: information, once
            lines = check([zappi, "sensor.mixergy_energy"], [zappi, "sensor.mixergy_energy"], replaced=False)
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Info: apps.yaml lists 2 car_charging_energy entries but num_cars is 1"), "expected one Info line, got {}".format(lines))
            failed = _check(failed, bool(lines) and "['sensor.mixergy_energy'] is not used for any car" in lines[0] and "load_exclude_energy" in lines[0], "the Info should name the extra entry and the new setting, got {}".format(lines))
            my_predbat.car_charging_energy_check()
            failed = _check(failed, len(logs) == 1, "the message should not repeat, got {}".format(logs))

            # A lone heat pump replaced by one charger found: warned about, with both remedies
            lines = check("sensor.ashp_energy_today", [zappi])
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Warn: apps.yaml lists ['sensor.ashp_energy_today'] in car_charging_energy but auto-discovery has replaced the list"), "a lone dropped entry should warn, got {}".format(lines))
            failed = _check(failed, bool(lines) and "it is no longer removed" in lines[0] and "delete it from apps.yaml" in lines[0] and "move it to load_exclude_energy" in lines[0], "the warning should give both remedies, got {}".format(lines))

            # An re: pattern covering two Zappis plus a heat pump: only the heat pump is named
            lines = check(["re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)", "sensor.ashp_energy_today"], [zappi, "sensor.myenergi_zappi_bbb_charge_added_session"], num_cars=2)
            failed = _check(failed, len(lines) == 1 and "lists ['sensor.ashp_energy_today'] in" in lines[0], "only the heat pump should be named, got {}".format(lines))

            # Two dropped entries, and the list in use being replaced again later is noticed
            lines = check(["sensor.mixergy_energy", "sensor.ashp_energy_today"], [zappi])
            failed = _check(failed, len(lines) == 1 and "they are no longer removed" in lines[0] and "move those to load_exclude_energy" in lines[0], "two dropped entries should be warned about together, got {}".format(lines))
            my_predbat.args["car_charging_energy"] = ["sensor.other_charger"]
            my_predbat.car_charging_energy_check()
            failed = _check(failed, len(logs) == 2 and "['sensor.other_charger']" in logs[1], "a changed list should be warned about again, got {}".format(logs))

            # Replaced with nothing dropped: the usual note, from here as ComponentBase leaves it to this check
            lines = check(["re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)"], [zappi])
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Note: apps.yaml sets 'car_charging_energy"), "a replacement with nothing dropped should give the usual note, got {}".format(lines))

            # The templates' default pattern that matched nothing, replaced by a charger integration: it removed nothing, so no load to move
            default = "re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session|sensor.wallbox_portal_added_energy)"
            lines = check(default, ["sensor.predbat_myenergi_zappi_aaa_session_energy"])
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Note:"), "an unmatched default pattern should get the usual note, not a warning, got {}".format(lines))
            lines = check(["sensor.{prefix}_ashp_energy"], [zappi])
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Note:"), "a template is not judged dropped, got {}".format(lines))

            # A load already moved to load_exclude_energy but left in the list: neither dropped nor extra
            moved = {"heat_pump": "sensor.ashp_energy_today"}
            lines = check([zappi, "sensor.ashp_energy_today"], [zappi], moved=moved)
            failed = _check(failed, len(lines) == 1 and lines[0].startswith("Note:"), "a moved load should not be called dropped, got {}".format(lines))
            lines = check([zappi, "sensor.ashp_energy_today"], [zappi, "sensor.ashp_energy_today"], replaced=False, moved=moved)
            failed = _check(failed, not lines, "a moved load should not be called extra, got {}".format(lines))

            # num_cars 0 with the templates' default pattern (fox, sofar): no Info
            lines = check(default, [], num_cars=0, replaced=False)
            failed = _check(failed, not lines, "a default pattern with no cars should say nothing, got {}".format(lines))

            # Not replaced: an re: that matched nothing, or a template, is not in the list either but was not dropped
            for raw in (["re:sensor.no_such_charger"], ["sensor.{prefix}_energy"], ["re:sensor.(myenergi_zappi_[0-9a-z]+)_charge_added_session"]):
                lines = check(raw + [zappi], [zappi], replaced=False)
                failed = _check(failed, not any(line.startswith("Warn:") for line in lines), "{} should not be called dropped without a replacement, got {}".format(raw, lines))

            for raw, live, why in (
                ([zappi], [zappi], "a list no longer than num_cars"),
                (zappi, zappi, "a single sensor"),
                (None, [zappi], "no car_charging_energy in apps.yaml"),
                (["re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)"], [zappi], "a pattern resolved to the charger, not replaced"),
            ):
                lines = check(raw, live, replaced=False)
                failed = _check(failed, not lines, "{} should say nothing, got {}".format(why, lines))
    finally:
        if saved_snapshot is None:
            if hasattr(my_predbat, "args_from_apps_yaml"):
                del my_predbat.args_from_apps_yaml
        else:
            my_predbat.args_from_apps_yaml = saved_snapshot
    return failed


def _integration_replaces(failed):
    """A charger integration replacing car_charging_energy leaves the message to Fetch; other keys keep the usual note."""
    base = MockBase()
    base.args_from_apps_yaml = {"car_charging_energy": ["sensor.ashp_energy_today"], "car_charging_limit": "sensor.old_limit"}
    base.apps_yaml_override_warned = set()
    base.apps_yaml_overridden = set()
    set_calls = {}
    base.set_arg = lambda arg, value: set_calls.__setitem__(arg, value)
    component = TestComponent(base)
    component.set_arg_auto("car_charging_energy", ["sensor.myenergi_zappi_123abc_charge_added_session"])
    failed = _check(failed, set_calls.get("car_charging_energy") == ["sensor.myenergi_zappi_123abc_charge_added_session"], "auto-discovery should still win")
    failed = _check(failed, not base.log_messages, "car_charging_energy should get no 'remove the apps.yaml entry' note, got {}".format(base.log_messages))
    failed = _check(failed, "car_charging_energy" in base.apps_yaml_overridden, "the replacement should be recorded for Fetch's check")
    component.set_arg_auto("car_charging_soc", "sensor.found_soc", overwrite=False)
    failed = _check(failed, "car_charging_soc" not in base.apps_yaml_overridden, "a key auto-discovery did not set should not be recorded")
    component.set_arg_auto("car_charging_limit", "sensor.new_limit")
    failed = _check(failed, any(line.startswith("Note: apps.yaml sets 'car_charging_limit") for line in base.log_messages), "other keys should keep the usual note, got {}".format(base.log_messages))
    return failed


def _load_last_period(my_predbat, failed):
    """load_last_period_exclude() works out the excluded loads' share of the last period's load and leaves the measured load alone."""
    logs = []
    with patch.object(my_predbat, "log", side_effect=logs.append):
        my_predbat.load_exclude_subtract = True
        my_predbat.load_last_period_excluded = 0
        my_predbat.load_exclude_energy = build_cumulative({minute: 0.04 for minute in range(PREDICT_STEP)}, 40)  # 0.2 kWh in the last period
        excluded = 0.2 * 60 / PREDICT_STEP
        my_predbat.load_last_period = 6.0
        my_predbat.load_last_period_exclude()
        failed = _check(failed, my_predbat.load_last_period == 6.0, "the measured load should be left alone, got {}".format(my_predbat.load_last_period))
        failed = _check(failed, abs(my_predbat.load_last_period_excluded - excluded) < 1e-9, "0.2kWh over {} minutes should be excluded, got {}".format(PREDICT_STEP, my_predbat.load_last_period_excluded))
        failed = _check(failed, len(logs) == 1 and "now excludes" in logs[0], "the start of the exclusion should be logged, got {}".format(logs))

        # A second cycle with load_last_period not recalculated: worked out afresh, not taken off twice
        my_predbat.load_last_period_exclude()
        failed = _check(failed, abs(my_predbat.load_last_period_excluded - excluded) < 1e-9 and my_predbat.load_last_period == 6.0, "a repeat should give the same, got {}".format(my_predbat.load_last_period_excluded))

        my_predbat.load_last_period = 1.0
        my_predbat.load_last_period_exclude()
        failed = _check(failed, my_predbat.load_last_period_excluded == 1.0, "no more than the measured load should be excluded, got {}".format(my_predbat.load_last_period_excluded))
        failed = _check(failed, len(logs) == 1, "a running exclusion should not be logged every cycle, got {}".format(logs))

        for subtract, energy, why in ((False, my_predbat.load_exclude_energy, "with load_exclude_subtract off"), (True, {}, "with no excluded loads")):
            my_predbat.load_exclude_subtract = subtract
            my_predbat.load_exclude_energy = energy
            my_predbat.load_last_period = 6.0
            my_predbat.load_last_period_exclude()
            failed = _check(failed, my_predbat.load_last_period_excluded == 0, "nothing should be excluded {}, got {}".format(why, my_predbat.load_last_period_excluded))
        failed = _check(failed, len(logs) == 2 and "no longer excludes" in logs[1], "the end of the exclusion should be logged once, got {}".format(logs))

    # Classification: "high" leaves the excluded loads out, "low" (read by the car check) keeps the measured load
    my_predbat.battery_rate_max_discharge = 5.0 / 60  # 5kW
    my_predbat.car_charging_threshold = 2.0 / 60  # 2kW, so under 1.7kW no car can be charging
    with patch.object(my_predbat, "dynamic_load_car_live_load", return_value=(False, None)), patch.object(my_predbat, "log"):
        for measured, excluded, expected, why in (
            (6.0, 2.0, "baseline", "a load high only because of the excluded loads"),
            (6.0, 0.5, "high", "a load still high without the excluded loads"),
            (2.0, 1.0, "baseline", "a load low only without the excluded loads, as the car check must see the measured load"),
            (1.0, 0.5, "low", "a measured load under the car cut-off"),
        ):
            my_predbat.load_last_period = measured
            my_predbat.load_last_period_excluded = excluded
            status = my_predbat.dynamic_load_classify()
            failed = _check(failed, status == expected, "{} should be {}, got {}".format(why, expected, status))

    # The live reading that confirms "high" is an instant, compared as measured, not less the 5-minute excluded share
    with patch.object(my_predbat, "log"):
        my_predbat.load_last_period = 8.0
        my_predbat.load_last_period_excluded = 3.0
        for live, expected in ((6.0, "high"), (4.0, "baseline")):
            with patch.object(my_predbat, "dynamic_load_car_live_load", return_value=(True, live)):
                status = my_predbat.dynamic_load_classify()
            failed = _check(failed, status == expected, "live {}kW should give {}, got {}".format(live, expected, status))

    # Only car load confirms a car charging: the car energy alone when set, else the house load less the excluded loads
    my_predbat.car_charging_threshold = 6.0 / 60  # 6kW
    my_predbat.car_charging_energy = {}
    for measured, excluded, expected, why in ((10.0, 3.5, True, "house load less excluded loads above the threshold"), (8.0, 3.5, False, "a load above the threshold only with the heat pump")):
        my_predbat.load_last_period = measured
        my_predbat.load_last_period_excluded = excluded
        failed = _check(failed, my_predbat.dynamic_load_car_confirm_charging() == expected, "without a car sensor, {} should give {}".format(why, expected))
    my_predbat.load_last_period = 10.0
    my_predbat.load_last_period_excluded = 0
    my_predbat.car_charging_energy = build_cumulative({minute: 0.06 for minute in range(PREDICT_STEP)}, 40)  # 0.3kWh in 5 minutes: 3.6kW
    failed = _check(failed, my_predbat.dynamic_load_car_confirm_charging(), "a 3.6kW car's own energy should confirm, below the 6kW house-load threshold")
    my_predbat.car_charging_energy = build_cumulative({minute: 0.005 for minute in range(PREDICT_STEP)}, 40)  # 0.3kW
    failed = _check(failed, not my_predbat.dynamic_load_car_confirm_charging(), "a car sensor under the car_charging_now power should not confirm")
    my_predbat.car_charging_energy = build_cumulative({}, 40)
    failed = _check(failed, not my_predbat.dynamic_load_car_confirm_charging(), "a car sensor showing nothing should not confirm, however high the house load")
    my_predbat.car_charging_energy = {}

    # The published last-period load is the measured one, with the excluded share as an attribute
    published = {}
    my_predbat.load_last_period = 3.5
    my_predbat.load_last_period_excluded = 1.5
    with patch.object(my_predbat, "dashboard_item", side_effect=lambda entity, state=None, attributes=None, **kwargs: published.__setitem__(entity, (state, attributes))), patch.object(my_predbat, "log"):
        my_predbat.dynamic_load()
    state, attributes = published.get(my_predbat.prefix + ".load_energy_last_period", (None, {}))
    failed = _check(failed, state == 3.5 and attributes.get("excluded") == 1.5, "the sensor should show the measured 3.5kW and the 1.5kW excluded, got {} {}".format(state, attributes))
    my_predbat.load_last_period_excluded = 0
    return failed


def _subtract_each_cycle(my_predbat, failed):
    """
    fetch_config_options() switches load_exclude_subtract back on each cycle, as it does car_charging_hold, so an
    exception in calculate_yesterday() (which turns it off and back on) can't leave the exclusion off for good.
    Run last: it re-reads every setting.
    """
    my_predbat.load_exclude_subtract = False
    my_predbat.fetch_config_options()
    return _check(failed, my_predbat.load_exclude_subtract is True, "fetch_config_options() should switch load_exclude_subtract back on")


def test_load_exclude_energy(my_predbat):
    """
    Test load_exclude_energy: reading the setting, summing its history, removing it from the load history and the
    last period's load, and the messages about other loads listed in car_charging_energy.
    """
    print("**** Running load_exclude_energy tests ****")
    saved = {attr: getattr(my_predbat, attr, None) for attr in ATTRS}
    saved_args = dict(my_predbat.args)
    failed = False
    try:
        failed = _entity_ids(failed)
        failed = _fetch_entities(my_predbat, failed)
        failed = _fetch_history(my_predbat, failed)
        failed = _filtered_window(my_predbat, failed)
        failed = _car_energy_check(my_predbat, failed)
        failed = _integration_replaces(failed)
        failed = _load_last_period(my_predbat, failed)
        failed = _subtract_each_cycle(my_predbat, failed)
    finally:
        for attr, value in saved.items():
            setattr(my_predbat, attr, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    if not failed:
        print("load_exclude_energy tests passed")
    return failed
