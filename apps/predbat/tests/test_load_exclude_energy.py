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
from utils import load_exclude_entity_ids

ATTRS = (
    "load_exclude_energy",
    "load_exclude_subtract",
    "load_exclude_warned",
    "load_exclude_twice_warned",
    "load_last_period",
    "car_charging_energy_extra_warned",
    "car_charging_hold",
    "car_charging_energy",
    "iboost_energy_subtract",
    "iboost_energy_today",
    "car_charging_threshold",
    "car_charging_rate",
    "base_load",
    "num_cars",
)


def _cumulative_history(my_predbat, per_minute):
    """A cumulative kWh history of 5-minute records rising per_minute kWh a minute, from 3 days back to now."""
    history = []
    start = my_predbat.now_utc - timedelta(days=3)
    count = 0
    while start + timedelta(minutes=count) <= my_predbat.now_utc:
        when = start + timedelta(minutes=count)
        history.append({"state": str(round(count * per_minute, 4)), "last_updated": when.isoformat(), "attributes": {"unit_of_measurement": "kWh"}})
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
    entities, bad = load_exclude_entity_ids({"heat_pump": "sensor.ashp_energy_today", "kiln": 3})
    failed = _check(failed, entities == ["sensor.ashp_energy_today"] and bad == [("kiln", 3)], "a value that is not a sensor should be named, got {} {}".format(entities, bad))
    for value in (["sensor.ashp_energy_today"], "sensor.ashp_energy_today", None):
        entities, bad = load_exclude_entity_ids(value)
        failed = _check(failed, entities == [] and bad == [], "{} is not a mapping and should give nothing, got {} {}".format(value, entities, bad))
    return failed


def _fetch_entities(my_predbat, failed):
    """Fetch.load_exclude_entities() warns once about a badly formed setting and ignores the bad parts."""
    logs = []
    with patch.object(my_predbat, "log", side_effect=logs.append):
        my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today", "kiln": "oops"}
        my_predbat.load_exclude_warned = False
        entities = my_predbat.load_exclude_entities()
        failed = _check(failed, entities == ["sensor.ashp_energy_today"], "the sensor entry should be kept, got {}".format(entities))
        warns = [line for line in logs if line.startswith("Warn: load_exclude_energy") and "kiln: oops" in line]
        failed = _check(failed, len(warns) == 1, "expected one warning naming the bad entry, got {}".format(logs))
        my_predbat.load_exclude_entities()
        failed = _check(failed, len([line for line in logs if line.startswith("Warn: load_exclude_energy")]) == 1, "the warning should not repeat, got {}".format(logs))

        logs.clear()
        my_predbat.args["load_exclude_energy"] = ["sensor.ashp_energy_today"]
        my_predbat.load_exclude_warned = False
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
        my_predbat.load_exclude_warned = False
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

    # A sensor in car_charging_energy as well would be subtracted twice
    logs = []
    my_predbat.args["load_exclude_energy"] = {"heat_pump": "sensor.ashp_energy_today"}
    my_predbat.args["car_charging_energy"] = ["sensor.zappi_charge_added_session", "sensor.ashp_energy_today"]
    my_predbat.load_exclude_twice_warned = False
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", return_value=None):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    twice = [line for line in logs if line.startswith("Warn: ['sensor.ashp_energy_today'] is in load_exclude_energy and also in car_charging_energy")]
    failed = _check(failed, len(twice) == 1, "a sensor listed in both should be warned about once, got {}".format(logs))
    my_predbat.args["car_charging_energy"] = ["sensor.zappi_charge_added_session"]
    my_predbat.load_exclude_twice_warned = False
    logs.clear()
    with patch.object(my_predbat, "log", side_effect=logs.append), patch.object(my_predbat, "get_history_wrapper", return_value=None):
        my_predbat.load_excluded_energy(my_predbat.now_utc)
    failed = _check(failed, not any("also in car_charging_energy" in line for line in logs), "separate sensors should not be warned about, got {}".format(logs))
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


def _extra_entries(my_predbat, failed):
    """car_charging_energy_extra_check() points a user's list longer than num_cars at load_exclude_energy, once."""
    saved_snapshot = getattr(my_predbat, "args_from_apps_yaml", None)
    logs = []
    try:
        with patch.object(my_predbat, "log", side_effect=logs.append):
            my_predbat.num_cars = 1
            my_predbat.args_from_apps_yaml = {"car_charging_energy": ["sensor.zappi_charge_added_session", "sensor.mixergy_energy"]}
            my_predbat.car_charging_energy_extra_warned = False
            my_predbat.car_charging_energy_extra_check()
            my_predbat.car_charging_energy_extra_check()
            infos = [line for line in logs if line.startswith("Info: apps.yaml lists 2 car_charging_energy entries but num_cars is 1")]
            failed = _check(failed, len(infos) == 1, "expected one message about the extra entry, got {}".format(logs))
            failed = _check(failed, bool(infos) and "['sensor.mixergy_energy'] is not used for any car" in infos[0] and "load_exclude_energy" in infos[0], "the message should name the extra entry and the new setting, got {}".format(infos))

            for snapshot, warned, why in (
                ({"car_charging_energy": ["sensor.zappi_charge_added_session"]}, False, "a list no longer than num_cars"),
                ({"car_charging_energy": "sensor.zappi_charge_added_session"}, False, "a single sensor"),
                ({}, False, "no car_charging_energy"),
                ({"car_charging_energy": ["sensor.zappi_charge_added_session", "sensor.mixergy_energy"]}, True, "a list a charger integration already warned about"),
            ):
                logs.clear()
                my_predbat.args_from_apps_yaml = snapshot
                my_predbat.car_charging_energy_extra_warned = warned
                my_predbat.car_charging_energy_extra_check()
                failed = _check(failed, not logs, "{} should say nothing, got {}".format(why, logs))
    finally:
        if saved_snapshot is None:
            if hasattr(my_predbat, "args_from_apps_yaml"):
                del my_predbat.args_from_apps_yaml
        else:
            my_predbat.args_from_apps_yaml = saved_snapshot
    return failed


def _integration_replaces(failed):
    """A charger integration replacing a longer car_charging_energy list warns about the dropped entries instead of the usual note."""
    base = MockBase()
    base.args_from_apps_yaml = {"car_charging_energy": ["re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)", "sensor.mixergy_energy", "sensor.ashp_energy_today"]}
    base.apps_yaml_override_warned = set()
    set_calls = {}
    base.set_arg = lambda arg, value: set_calls.__setitem__(arg, value)
    component = TestComponent(base)
    component.set_arg_auto("car_charging_energy", ["sensor.myenergi_zappi_123abc_charge_added_session"])
    failed = _check(failed, set_calls.get("car_charging_energy") == ["sensor.myenergi_zappi_123abc_charge_added_session"], "auto-discovery should still win")
    warns = [line for line in base.log_messages if line.startswith("Warn: auto-discovery has replaced car_charging_energy with ['sensor.myenergi_zappi_123abc_charge_added_session'] (1 charger)")]
    failed = _check(failed, len(warns) == 1, "expected one warning, got {}".format(base.log_messages))
    failed = _check(
        failed,
        bool(warns) and "['sensor.mixergy_energy', 'sensor.ashp_energy_today'] from your apps.yaml are no longer removed" in warns[0] and "load_exclude_energy" in warns[0],
        "the warning should name only the entries that are not the charger, got {}".format(warns),
    )
    failed = _check(failed, not any(line.startswith("Note:") for line in base.log_messages), "the usual note should not be given as well, got {}".format(base.log_messages))
    failed = _check(failed, getattr(base, "car_charging_energy_extra_warned", False), "the num_cars message should be suppressed after this warning")

    # One re: entry covering two Zappis plus a heat pump: as many entries as chargers, but the heat pump is still dropped
    base = MockBase()
    base.args_from_apps_yaml = {"car_charging_energy": ["re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)", "sensor.ashp_energy_today"]}
    base.apps_yaml_override_warned = set()
    base.set_arg = lambda arg, value: None
    TestComponent(base).set_arg_auto("car_charging_energy", ["sensor.myenergi_zappi_aaa_charge_added_session", "sensor.myenergi_zappi_bbb_charge_added_session"])
    failed = _check(failed, any("['sensor.ashp_energy_today'] from your apps.yaml is no longer removed" in line for line in base.log_messages), "a pattern covering both chargers should leave the heat pump named, got {}".format(base.log_messages))

    for raw, why in (
        (["sensor.old_zappi_energy"], "a charger under an old name, standing in for the one found"),
        (["sensor.new_zappi_energy", "re:sensor\\.new_zappi_energy"], "a longer list whose entries all match the chargers found"),
    ):
        base = MockBase()
        base.args_from_apps_yaml = {"car_charging_energy": raw}
        base.apps_yaml_override_warned = set()
        base.set_arg = lambda arg, value: None
        TestComponent(base).set_arg_auto("car_charging_energy", ["sensor.new_zappi_energy"])
        failed = _check(failed, any(line.startswith("Note: apps.yaml sets 'car_charging_energy") for line in base.log_messages), "{} should get the usual note, got {}".format(why, base.log_messages))
        failed = _check(failed, not any(line.startswith("Warn:") for line in base.log_messages), "{} should not warn, got {}".format(why, base.log_messages))
    return failed


def _load_last_period(my_predbat, failed):
    """load_last_period_exclude() takes the excluded loads out of the last period's load, which dynamic load classifies."""
    logs = []
    with patch.object(my_predbat, "log", side_effect=logs.append):
        my_predbat.load_exclude_subtract = True
        my_predbat.load_exclude_energy = build_cumulative({minute: 0.04 for minute in range(PREDICT_STEP)}, 40)  # 0.2 kWh in the last period
        my_predbat.load_last_period = 6.0
        my_predbat.load_last_period_exclude()
        failed = _check(failed, abs(my_predbat.load_last_period - (6.0 - 0.2 * 60 / PREDICT_STEP)) < 1e-9, "6kW less 0.2kWh over {} minutes, got {}".format(PREDICT_STEP, my_predbat.load_last_period))

        my_predbat.load_last_period = 1.0
        my_predbat.load_last_period_exclude()
        failed = _check(failed, my_predbat.load_last_period == 0, "the last period should not go below zero, got {}".format(my_predbat.load_last_period))

        for subtract, energy, why in ((False, my_predbat.load_exclude_energy, "with load_exclude_subtract off"), (True, {}, "with no excluded loads")):
            my_predbat.load_exclude_subtract = subtract
            my_predbat.load_exclude_energy = energy
            my_predbat.load_last_period = 6.0
            my_predbat.load_last_period_exclude()
            failed = _check(failed, my_predbat.load_last_period == 6.0, "the last period should be left alone {}, got {}".format(why, my_predbat.load_last_period))
    return failed


def test_load_exclude_energy(my_predbat):
    """
    Test load_exclude_energy: reading the setting, summing its history, removing it from the load history and the
    last period's load, and the two messages about other loads listed in car_charging_energy.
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
        failed = _extra_entries(my_predbat, failed)
        failed = _integration_replaces(failed)
        failed = _load_last_period(my_predbat, failed)
    finally:
        for attr, value in saved.items():
            setattr(my_predbat, attr, value)
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
    if not failed:
        print("load_exclude_energy tests passed")
    return failed
