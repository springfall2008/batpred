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
Tests for validate_config() — the APPS_SCHEMA validator in predbat.py.

Each sub-test isolates a single arg, calls validate_config(), and checks
whether that arg appears (or not) in arg_errors.  The total error count is
not asserted because unrelated args in the test fixture may already have
issues; only the field under test is inspected.

Types covered (see APPS_SCHEMA in config.py):
  string, string_list, string with empty/allowed constraints
  integer, integer_list, integer with zero:False constraint
  float, float_list
  boolean
  dict, dict_list
  int_float_dict (with and without or_auto)
  sensor (single entity, various sensor_type values)
  sensor_list (with entries, modify, none|string sensor_type)
"""

import glob
import os
import tempfile

import yaml

from config import APPS_SCHEMA, BUILTIN_INVERTER_TYPES, CONFIG_ITEMS, INVERTER_DEF, INVERTER_DEF_KEYS
from utils import SecretReference, secret_reference_yaml_loader


class _TemplateLoader(yaml.SafeLoader):
    """A safe YAML loader that reads a template's custom tags (such as !secret) as plain values, so any template can be scanned."""


_TemplateLoader.add_multi_constructor("!", lambda loader, suffix, node: loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None)


def _run(my_predbat, extra_args, extra_states=None, expect_errors=(), expect_clean=()):
    """Inject args/states, run validate_config, assert per-field expectations.

    Args:
        my_predbat: the PredBat fixture instance.
        extra_args: dict of args to add/override for this test run.
        extra_states: dict of entity_id -> state to add to ha_interface.dummy_items.
        expect_errors: iterable of arg names that MUST appear in arg_errors.
        expect_clean: iterable of arg names that must NOT appear in arg_errors.
    """
    saved_args = my_predbat.args.copy()
    saved_states = my_predbat.ha_interface.dummy_items.copy()
    try:
        my_predbat.args.update(extra_args)
        if extra_states:
            my_predbat.ha_interface.dummy_items.update(extra_states)
        my_predbat.validate_config()
        for name in expect_errors:
            assert name in my_predbat.arg_errors, f"Expected validation error for '{name}' but none raised. arg_errors={my_predbat.arg_errors}"
        for name in expect_clean:
            assert name not in my_predbat.arg_errors, f"Unexpected validation error for '{name}': {my_predbat.arg_errors.get(name)}"
    finally:
        # In place, not my_predbat.args = saved_args - a ComponentBase aliases self.args = base.args
        # at construction time (component_base.py), so reassigning here would leave any component
        # already holding that reference still pointing at the old, now-extra_args-mutated dict
        # even though my_predbat.args itself looks restored (#5053 review).
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items = saved_states


def test_validate_config(my_predbat):
    """Comprehensive validator tests covering every validation type in APPS_SCHEMA."""
    print("**** test_validate_config ****")

    # ==========================================================================
    # STRING type  (gateway_mqtt_host: {"type": "string", "empty": False})
    # ==========================================================================
    print("  [string] plain hostname passes")
    _run(my_predbat, {"gateway_mqtt_host": "mqtt.predbat.com"}, expect_clean=["gateway_mqtt_host"])

    print("  [blank] a setting with no value counts as not set")
    blanks = {"kraken_mpan": None, "temperature_latitude": None, "gateway_inverter_serial": None, "gateway_live_display_binding": None, "solax_region": "", "fox_auth_method": ""}
    _run(my_predbat, blanks, expect_clean=list(blanks))

    print("  [blank] a required setting with no value still fails")
    _run(my_predbat, {"load_today": None}, expect_errors=["load_today"])

    print("  [string_list|integer_list] serial numbers pass quoted or not, alone or in a list")
    for serials in ("SA123", 12345, ["SA123", 12345]):
        _run(my_predbat, {"gateway_inverter_serial": serials}, expect_clean=["gateway_inverter_serial"])
    _run(my_predbat, {"gateway_inverter_serial": [{"serial": 12345}]}, expect_errors=["gateway_inverter_serial"])

    print("  [dict|boolean] dummy_inverter takes its settings or just true")
    for block in ({"battery_size": 10}, True):
        _run(my_predbat, {"dummy_inverter": block}, expect_clean=["dummy_inverter"])

    print("  [allowed] a value that is not one of the choices fails, and case only matters where the setting reads it")
    _run(my_predbat, {"solax_region": "uk", "fox_auth_method": "OAuth", "myenergi_auth_method": "cloud"}, expect_errors=["solax_region", "fox_auth_method", "myenergi_auth_method"])
    _run(my_predbat, {"solax_region": "us", "myenergi_auth_method": "OAuth"}, expect_clean=["solax_region", "myenergi_auth_method"])

    print("  [string] bare hostname without dots passes")
    _run(my_predbat, {"gateway_mqtt_host": "localhost"}, expect_clean=["gateway_mqtt_host"])

    print("  [string] integer value fails")
    _run(my_predbat, {"gateway_mqtt_host": 1234}, expect_errors=["gateway_mqtt_host"])

    print("  [string] dict value fails")
    _run(my_predbat, {"gateway_mqtt_host": {"host": "mqtt.predbat.com"}}, expect_errors=["gateway_mqtt_host"])

    # empty flag behaviour: "empty: True" in spec means the validator WILL check
    # for emptiness and error; "empty: False" means no empty check is performed.
    # predbat_repository: {"type": "string", "empty": True}
    print("  [string empty:True] non-empty value passes")
    _run(my_predbat, {"predbat_repository": "https://github.com/myrepo"}, expect_clean=["predbat_repository"])

    print("  [string empty:True] empty string fails")
    _run(my_predbat, {"predbat_repository": ""}, expect_errors=["predbat_repository"])

    # predbat_branch is a string or a list of strings, and blank is allowed as it just means no extra branch entry
    print("  [string|string_list] predbat_branch single branch name passes")
    _run(my_predbat, {"predbat_branch": "fix/my-feature"}, expect_clean=["predbat_branch"])

    print("  [string|string_list] predbat_branch list of branch names passes")
    _run(my_predbat, {"predbat_branch": ["fix/one", "feat/two"]}, expect_clean=["predbat_branch"])

    print("  [string|string_list] predbat_branch blank passes")
    _run(my_predbat, {"predbat_branch": ""}, expect_clean=["predbat_branch"])

    # ==========================================================================
    # STRING_LIST type  (notify_devices: {"type": "string_list"})
    # ==========================================================================
    print("  [string_list] list of strings passes")
    _run(my_predbat, {"notify_devices": ["mobile_app_phone", "mobile_app_tablet"]}, expect_clean=["notify_devices"])

    print("  [string_list] list with integer element fails")
    _run(my_predbat, {"notify_devices": [123]}, expect_errors=["notify_devices"])

    print("  [string_list] integer value fails (get_arg wraps it but item is not a string)")
    _run(my_predbat, {"notify_devices": 42}, expect_errors=["notify_devices"])

    # ==========================================================================
    # STRING with allowed list  (threads: {"type": "string|integer", "allowed": [...]})
    # ==========================================================================
    print("  [string|integer allowed] 'auto' string passes")
    _run(my_predbat, {"threads": "auto"}, expect_clean=["threads"])

    print("  [string|integer allowed] integer 4 passes")
    _run(my_predbat, {"threads": 4}, expect_clean=["threads"])

    print("  [string|integer allowed] string not in allowed list fails")
    _run(my_predbat, {"threads": "one_hundred"}, expect_errors=["threads"])

    # ==========================================================================
    # INTEGER type  (db_days: {"type": "integer"})
    # ==========================================================================
    print("  [integer] integer value passes")
    _run(my_predbat, {"db_days": 30}, expect_clean=["db_days"])

    print("  [integer] non-numeric string fails")
    _run(my_predbat, {"db_days": "thirty"}, expect_errors=["db_days"])

    print("  [integer] float fails (validator requires isinstance int)")
    _run(my_predbat, {"db_days": 7.5}, expect_errors=["db_days"])

    # zero:False constraint  (gateway_mqtt_port: {"type": "integer", "zero": False})
    print("  [integer zero:False] non-zero integer passes")
    _run(my_predbat, {"gateway_mqtt_port": 1883}, expect_clean=["gateway_mqtt_port"])

    print("  [integer zero:False] zero fails")
    _run(my_predbat, {"gateway_mqtt_port": 0}, expect_errors=["gateway_mqtt_port"])

    # min/max constraint (log_count: {"type": "integer", "min": 2, "max": 100}) - declared in the
    # schema but not actually enforced by validate_config()'s integer branch, so an out-of-range
    # value silently passed validation despite the schema promising a range check
    # (Copilot review on #5076).
    print("  [integer min/max] in-range value passes")
    _run(my_predbat, {"log_count": 25}, expect_clean=["log_count"])

    print("  [integer min/max] below minimum fails")
    _run(my_predbat, {"log_count": 1}, expect_errors=["log_count"])

    print("  [integer min/max] above maximum fails")
    _run(my_predbat, {"log_count": 101}, expect_errors=["log_count"])

    print("  [integer min/max] exactly at the boundary passes")
    _run(my_predbat, {"log_count": 2}, expect_clean=["log_count"])
    _run(my_predbat, {"log_count": 100}, expect_clean=["log_count"])

    print("  [ML retrain interval] whole hours within 1-48 pass; invalid values fail")
    for hours in (1, 2, 24, 48):
        _run(my_predbat, {"load_ml_retrain_interval_hours": hours}, expect_clean=["load_ml_retrain_interval_hours"])
    for hours in (-1, 0, 49, 2.5, "daily"):
        _run(my_predbat, {"load_ml_retrain_interval_hours": hours}, expect_errors=["load_ml_retrain_interval_hours"])

    # ==========================================================================
    # INTEGER_LIST type  (days_previous: {"type": "integer_list"})
    # ==========================================================================
    print("  [integer_list] list of integers passes")
    _run(my_predbat, {"days_previous": [7, 14, 28]}, expect_clean=["days_previous"])

    print("  [integer_list] list with non-integer string element fails")
    _run(my_predbat, {"days_previous": ["seven"]}, expect_errors=["days_previous"])

    # ==========================================================================
    # FLOAT type  (import_export_scaling: {"type": "float"})
    # ==========================================================================
    print("  [float] float value passes")
    _run(my_predbat, {"import_export_scaling": 1.05}, expect_clean=["import_export_scaling"])

    print("  [float] integer value also passes (int is a valid float)")
    _run(my_predbat, {"import_export_scaling": 1}, expect_clean=["import_export_scaling"])

    print("  [float] non-numeric string fails")
    _run(my_predbat, {"import_export_scaling": "lots"}, expect_errors=["import_export_scaling"])

    # ==========================================================================
    # FLOAT_LIST type  (days_previous_weight: {"type": "float_list"})
    # ==========================================================================
    print("  [float_list] list of floats passes")
    _run(my_predbat, {"days_previous_weight": [1.0, 0.5, 0.25]}, expect_clean=["days_previous_weight"])

    print("  [float_list] list with non-numeric element fails")
    _run(my_predbat, {"days_previous_weight": ["heavy"]}, expect_errors=["days_previous_weight"])

    # ==========================================================================
    # BOOLEAN type  (db_enable: {"type": "boolean"})
    # ==========================================================================
    print("  [boolean] True passes")
    _run(my_predbat, {"db_enable": True}, expect_clean=["db_enable"])

    print("  [boolean] False passes")
    _run(my_predbat, {"db_enable": False}, expect_clean=["db_enable"])

    print("  [boolean] 'on' string passes")
    _run(my_predbat, {"db_enable": "on"}, expect_clean=["db_enable"])

    print("  [boolean] 'off' string passes")
    _run(my_predbat, {"db_enable": "off"}, expect_clean=["db_enable"])

    # ==========================================================================
    # DICT type  (alerts: {"type": "dict"})
    # ==========================================================================
    print("  [dict] dict value passes")
    _run(my_predbat, {"alerts": {"low_soc": 10}}, expect_clean=["alerts"])

    print("  [dict] string value fails")
    _run(my_predbat, {"alerts": "not_a_dict"}, expect_errors=["alerts"])

    print("  [dict] list of non-dict items fails")
    _run(my_predbat, {"alerts": ["not_a_dict"]}, expect_errors=["alerts"])

    # ==========================================================================
    # redact_strings / redact_strings_labelled  (GH#4770 log/debug redaction denylist)
    # ==========================================================================
    print("  [string_list] redact_strings list of strings passes")
    _run(my_predbat, {"redact_strings": ["some-mpan-1234567890"]}, expect_clean=["redact_strings"])

    print("  [dict] redact_strings_labelled name->value mapping passes")
    _run(my_predbat, {"redact_strings_labelled": {"my_landlords_mpan": "1234567890123"}}, expect_clean=["redact_strings_labelled"])

    print("  [dict] redact_strings_labelled rejects a non-dict value")
    _run(my_predbat, {"redact_strings_labelled": "not_a_dict"}, expect_errors=["redact_strings_labelled"])

    print("  [dict, scalar_value_dict] redact_strings_labelled warns (not errors) on a numeric value")
    # An unquoted numeric MPAN (my_mpan: 1234567890123) loads from YAML as an int. It passed this
    # branch silently before - the dict-type check only looks at the mapping itself, never its
    # values - even though the collector that actually redacts log lines only matched strings, so
    # the value would go unredacted with no warning at all (#5053 review). Warn, not error: the
    # value is still usable once collect_log_secret_values() coerces it to a string.
    saved_args = my_predbat.args.copy()
    saved_log = my_predbat.log
    captured = []
    try:
        my_predbat.log = lambda msg, quiet=True: captured.append(msg)
        my_predbat.args.update({"redact_strings_labelled": {"my_mpan": 1234567890123}})
        my_predbat.validate_config()
        assert "redact_strings_labelled" not in my_predbat.arg_errors, "a numeric redact_strings_labelled value should warn, not error: {}".format(my_predbat.arg_errors.get("redact_strings_labelled"))
        assert any("my_mpan" in msg and "not a string" in msg for msg in captured), "expected a 'not a string' warning naming my_mpan, got {}".format(captured)
    finally:
        # In place, not reassignment - see _run()'s equivalent comment above (#5053 review).
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.log = saved_log

    # ==========================================================================
    # DICT_LIST type  (rates_import: {"type": "dict_list"})
    # ==========================================================================
    print("  [dict_list] list of dicts passes")
    _run(my_predbat, {"rates_import": [{"start": "00:00", "end": "05:00", "rate": 0.07}]}, expect_clean=["rates_import"])

    print("  [dict_list] list with string element fails")
    _run(my_predbat, {"rates_import": ["not_a_dict"]}, expect_errors=["rates_import"])

    # ==========================================================================
    # INT_FLOAT_DICT type  (battery_charge_power_curve: {"type": "int_float_dict", "or_auto": True})
    # ==========================================================================
    print("  [int_float_dict] valid {int: float} dict passes")
    _run(my_predbat, {"battery_charge_power_curve": {0: 0.5, 50: 0.85, 100: 1.0}}, expect_clean=["battery_charge_power_curve"])

    print("  [int_float_dict or_auto] 'auto' string passes")
    _run(my_predbat, {"battery_charge_power_curve": "auto"}, expect_clean=["battery_charge_power_curve"])

    print("  [int_float_dict] non-integer key fails")
    _run(my_predbat, {"battery_charge_power_curve": {"high": 1.0}}, expect_errors=["battery_charge_power_curve"])

    print("  [int_float_dict] non-float value fails")
    _run(my_predbat, {"battery_charge_power_curve": {50: "high"}}, expect_errors=["battery_charge_power_curve"])

    # without or_auto  (battery_charge_power_curve_default: {"type": "int_float_dict"})
    print("  [int_float_dict no or_auto] 'auto' string fails")
    _run(my_predbat, {"battery_charge_power_curve_default": "auto"}, expect_errors=["battery_charge_power_curve_default"])

    # ==========================================================================
    # STRING_LIST with entries constraint  (givtcp_rest: {"type": "string_list", "entries": "num_inverters"})
    # ==========================================================================
    print("  [string_list entries] list length matches num_inverters passes")
    _run(my_predbat, {"givtcp_rest": ["http://192.168.1.100"], "num_inverters": 1}, expect_clean=["givtcp_rest"])

    print("  [string_list entries] list shorter than num_inverters fails")
    _run(my_predbat, {"givtcp_rest": ["http://192.168.1.100"], "num_inverters": 2}, expect_errors=["givtcp_rest"])

    print("  [string_list entries] list longer than num_inverters is auto-trimmed (passes)")
    _run(
        my_predbat,
        {"givtcp_rest": ["http://192.168.1.100", "http://192.168.1.101"], "num_inverters": 1},
        expect_clean=["givtcp_rest"],
    )

    # ==========================================================================
    # SENSOR type — single entity  (pv_forecast_today: {"type": "sensor", "sensor_type": "float"})
    # ==========================================================================
    print("  [sensor float] entity with float state passes")
    _run(
        my_predbat,
        {"pv_forecast_today": "sensor.test_solar_today"},
        extra_states={"sensor.test_solar_today": 3.5},
        expect_clean=["pv_forecast_today"],
    )

    print("  [sensor float] entity with integer state passes (int is float-compatible)")
    _run(
        my_predbat,
        {"pv_forecast_today": "sensor.test_solar_today"},
        extra_states={"sensor.test_solar_today": 4},
        expect_clean=["pv_forecast_today"],
    )

    print("  [sensor float] entity with string state fails")
    _run(
        my_predbat,
        {"pv_forecast_today": "sensor.test_solar_today"},
        extra_states={"sensor.test_solar_today": "unknown"},
        expect_errors=["pv_forecast_today"],
    )

    print("  [sensor float] entity returning None fails (no 'none' in sensor_type)")
    _run(my_predbat, {"pv_forecast_today": "sensor.test_entity_missing_xyz"}, expect_errors=["pv_forecast_today"])

    print("  [sensor] entity_id without a dot fails")
    _run(my_predbat, {"pv_forecast_today": "no_dot_entity"}, expect_errors=["pv_forecast_today"])

    # ==========================================================================
    # SENSOR_LIST with sensor_type "none|string"
    # (pause_start_time: {"type": "sensor_list", "sensor_type": "none|string",
    #                      "modify": True, "entries": "num_inverters"})
    # ==========================================================================
    print("  [sensor_list none|string] entity returning None passes (none in sensor_type)")
    _run(
        my_predbat,
        {"pause_start_time": ["input_number.test_pause_start"], "num_inverters": 1},
        extra_states={"input_number.test_pause_start": None},
        expect_clean=["pause_start_time"],
    )

    print("  [sensor_list none|string] entity returning string passes")
    _run(
        my_predbat,
        {"pause_start_time": ["input_number.test_pause_start"], "num_inverters": 1},
        extra_states={"input_number.test_pause_start": "09:00"},
        expect_clean=["pause_start_time"],
    )

    # ==========================================================================
    # SENSOR_LIST with modify constraint
    # (charge_rate: {"type": "sensor_list", "sensor_type": "float",
    #                "modify": True, "entries": "num_inverters"})
    # ==========================================================================
    print("  [sensor_list modify] number. prefix is allowed for modification")
    _run(
        my_predbat,
        {"charge_rate": ["number.test_charge_rate"], "num_inverters": 1},
        extra_states={"number.test_charge_rate": 2.5},
        expect_clean=["charge_rate"],
    )

    print("  [sensor_list modify] sensor. prefix (non-predbat) fails modification check")
    _run(
        my_predbat,
        {"charge_rate": ["sensor.test_charge_rate"], "num_inverters": 1},
        extra_states={"sensor.test_charge_rate": 2.5},
        expect_errors=["charge_rate"],
    )

    print("  [sensor_list blank_entries] inverter_mode None entry passes (GE Cloud full power eco inverter has no inverter_mode)")
    _run(
        my_predbat,
        {"inverter_mode": [None, "switch.predbat_gecloud_test_enable_eco_mode"], "num_inverters": 2},
        extra_states={"switch.predbat_gecloud_test_enable_eco_mode": "on"},
        expect_clean=["inverter_mode"],
    )

    print("  [sensor_list modify] sensor.predbat_ prefix is exempt from modify restriction")
    _run(
        my_predbat,
        {"charge_rate": ["sensor.predbat_charge_rate"], "num_inverters": 1},
        extra_states={"sensor.predbat_charge_rate": 2.5},
        expect_clean=["charge_rate"],
    )

    print("  [sensor_list modify] a placeholder named with a custom prefix is exempt too (#5242)")
    saved_prefix = my_predbat.prefix
    try:
        my_predbat.prefix = "predbatsolcast"
        _run(
            my_predbat,
            {"inverter_mode": ["sensor.predbatsolcast_solax_cloud_0_inverter_mode"], "num_inverters": 1},
            extra_states={"sensor.predbatsolcast_solax_cloud_0_inverter_mode": "Eco"},
            expect_clean=["inverter_mode"],
        )
        # The prefix only matches as a whole name part, and an ordinary sensor still fails
        _run(
            my_predbat,
            {"charge_rate": ["sensor.predbatsolcast2_charge_rate"], "num_inverters": 1},
            extra_states={"sensor.predbatsolcast2_charge_rate": 2.5},
            expect_errors=["charge_rate"],
        )
    finally:
        my_predbat.prefix = saved_prefix

    print("  [sensor_list modify] select. prefix is allowed for modification")
    _run(
        my_predbat,
        {"charge_rate": ["select.test_charge_rate"], "num_inverters": 1},
        extra_states={"select.test_charge_rate": 2.5},
        expect_clean=["charge_rate"],
    )

    print("  [sensor_list modify] input_select. prefix is allowed for modification (#5885)")
    _run(
        my_predbat,
        {"inverter_mode": ["input_select.test_inverter_mode"], "num_inverters": 1},
        extra_states={"input_select.test_inverter_mode": "Eco"},
        expect_clean=["inverter_mode"],
    )

    print("  [sensor_list modify] input_boolean. prefix is allowed for modification (#5885)")
    _run(
        my_predbat,
        {"scheduled_charge_enable": ["input_boolean.test_charge_enable"], "num_inverters": 1},
        extra_states={"input_boolean.test_charge_enable": "on"},
        expect_clean=["scheduled_charge_enable"],
    )

    # ==========================================================================
    # SENSOR_LIST boolean sensor_type — gateway EVC fields
    # (car_charging_planned: {"type": "sensor|sensor_list",
    #                          "sensor_type": "string|boolean", "entries": "num_cars"})
    # ==========================================================================
    print("  [sensor boolean] entity returning bool True passes")
    _run(
        my_predbat,
        {"car_charging_planned": ["binary_sensor.test_ev_connected"], "num_cars": 1},
        extra_states={"binary_sensor.test_ev_connected": True},
        expect_clean=["car_charging_planned"],
    )

    print("  [sensor boolean] entity returning bool False passes")
    _run(
        my_predbat,
        {"car_charging_planned": ["binary_sensor.test_ev_connected"], "num_cars": 1},
        extra_states={"binary_sensor.test_ev_connected": False},
        expect_clean=["car_charging_planned"],
    )

    print("  [sensor boolean] entity returning string 'on' still passes (string|boolean)")
    _run(
        my_predbat,
        {"car_charging_planned": ["binary_sensor.test_ev_connected"], "num_cars": 1},
        extra_states={"binary_sensor.test_ev_connected": "on"},
        expect_clean=["car_charging_planned"],
    )

    print("  [sensor boolean] car_charging_now with bool False passes")
    _run(
        my_predbat,
        {"car_charging_now": ["binary_sensor.test_ev_session"], "num_cars": 1},
        extra_states={"binary_sensor.test_ev_session": False},
        expect_clean=["car_charging_now"],
    )

    print("  [sensor boolean] car_charging_now with string 'off' passes")
    _run(
        my_predbat,
        {"car_charging_now": ["binary_sensor.test_ev_session"], "num_cars": 1},
        extra_states={"binary_sensor.test_ev_session": "off"},
        expect_clean=["car_charging_now"],
    )

    # ==========================================================================
    # transient_ok  (car_charging_energy, car_charging_power)
    #
    # An EV charger routinely reports 'unavailable' or 'unknown' with nothing
    # plugged into it. minute_data() already skips those samples (utils.py), and
    # update_car_charging_power() reads them as zero, so the reading being absent
    # right now is normal rather than a misconfiguration - but validate_config
    # reads the same entity by its own path and required the state to parse as a
    # float, leaving the whole run reporting errors for a car sitting on the
    # driveway. transient_ok on those two schema entries allows the placeholder
    # states without loosening anything else.
    # ==========================================================================
    for name in ("car_charging_energy", "car_charging_power"):
        print(f"  [transient_ok] {name} reading 'unavailable' passes")
        _run(my_predbat, {name: "sensor.test_charger_energy"}, extra_states={"sensor.test_charger_energy": "unavailable"}, expect_clean=[name])

        print(f"  [transient_ok] {name} reading 'unknown' passes")
        _run(my_predbat, {name: "sensor.test_charger_energy"}, extra_states={"sensor.test_charger_energy": "unknown"}, expect_clean=[name])

        print(f"  [transient_ok] {name} reading a real number still passes")
        _run(my_predbat, {name: "sensor.test_charger_energy"}, extra_states={"sensor.test_charger_energy": 4.2}, expect_clean=[name])

        print(f"  [transient_ok] {name} reading a non-numeric value still fails")
        _run(my_predbat, {name: "sensor.test_charger_energy"}, extra_states={"sensor.test_charger_energy": "banana"}, expect_errors=[name])

        print(f"  [transient_ok] {name} pointing at an entity that does not exist still fails")
        _run(my_predbat, {name: "sensor.test_charger_typo"}, expect_errors=[name])

    # ==========================================================================
    # car_charging_battery_size  (#2172)
    #
    # A fixed battery size is written as a list with one entry per car, the form
    # every apps.yaml template uses. A bare number on the same line as the key
    # is not accepted: the sensor branch wraps a scalar into a list only when it
    # is a string (predbat.py), so a numeric scalar never reaches the "fixed
    # float values are allowed" check. The car-charging docs used to describe
    # that failing form ("must be entered with one decimal place, e.g. 50.0"),
    # which is what #2172 reported.
    # ==========================================================================
    print("  [sensor float] car_charging_battery_size as a one-entry list passes")
    _run(my_predbat, {"car_charging_battery_size": [77.4], "num_cars": 1}, expect_clean=["car_charging_battery_size"])

    print("  [sensor float] car_charging_battery_size as a whole number in a list passes (templates use '- 75')")
    _run(my_predbat, {"car_charging_battery_size": [75], "num_cars": 1}, expect_clean=["car_charging_battery_size"])

    print("  [sensor float] car_charging_battery_size written inline as a number fails (#2172)")
    _run(my_predbat, {"car_charging_battery_size": 77.4, "num_cars": 1}, expect_errors=["car_charging_battery_size"])

    # A string scalar IS wrapped into a list, so it validates - the docs must not
    # claim a list is the only accepted form, only that an inline number fails.
    print("  [sensor float] car_charging_battery_size as an entity name still passes (scalar strings are wrapped)")
    _run(
        my_predbat,
        {"car_charging_battery_size": "sensor.test_car_battery_size", "num_cars": 1},
        extra_states={"sensor.test_car_battery_size": 77.4},
        expect_clean=["car_charging_battery_size"],
    )

    # entries is "num_cars", so the list must have one entry per car. With two
    # cars an inline number fails earlier, as the wrong type rather than the
    # wrong sensor, so the reported error differs from the one-car case above.
    print("  [sensor float] car_charging_battery_size needs one entry per car")
    _run(my_predbat, {"car_charging_battery_size": [77.4, 64.0], "num_cars": 2}, expect_clean=["car_charging_battery_size"])
    _run(my_predbat, {"car_charging_battery_size": 77.4, "num_cars": 2}, expect_errors=["car_charging_battery_size"])

    # A pointer to one entity repeated to the maximum car count (8). The validator trims a list to
    # num_cars, so one 8-entry list passes for every num_cars up to 8, whereas a single entity name
    # is rejected as the wrong type as soon as num_cars exceeds 1.
    pointer = ["sensor.test_car_profile_battery_size"] * 8
    for cars in (0, 1, 2, 8):
        print("  [sensor float] 8-entry car_charging_battery_size pointer passes with num_cars={}".format(cars))
        _run(
            my_predbat,
            {"car_charging_battery_size": pointer, "num_cars": cars},
            extra_states={"sensor.test_car_profile_battery_size": "10.5"},
            expect_clean=["car_charging_battery_size"],
        )

    print("  [sensor float] a single entity pointer fails once num_cars exceeds 1")
    _run(
        my_predbat,
        {"car_charging_battery_size": "sensor.test_car_profile_battery_size", "num_cars": 2},
        extra_states={"sensor.test_car_profile_battery_size": "10.5"},
        expect_errors=["car_charging_battery_size"],
    )

    print("  [sensor float] every slot of the pointer resolves the entity as a float")
    saved_args = my_predbat.args.copy()
    saved_states = my_predbat.ha_interface.dummy_items.copy()
    try:
        my_predbat.args["car_charging_battery_size"] = pointer
        my_predbat.ha_interface.dummy_items["sensor.test_car_profile_battery_size"] = "10.5"
        for slot in (0, 1, 7):
            value = my_predbat.get_arg("car_charging_battery_size", 100.0, index=slot)
            assert value == 10.5, "slot {} resolved {!r}, expected 10.5".format(slot, value)
    finally:
        my_predbat.args = saved_args
        my_predbat.ha_interface.dummy_items = saved_states

    # inverter_reserve_max (#5369): single_value_ok lets one value cover every inverter, as the docs
    # show, while a per-inverter list must still have an entry for each one
    print("  [integer single_value_ok] inverter_reserve_max single value passes with two inverters")
    _run(my_predbat, {"inverter_reserve_max": 98, "num_inverters": 2}, expect_clean=["inverter_reserve_max"])
    print("  [integer single_value_ok] inverter_reserve_max list per inverter passes")
    _run(my_predbat, {"inverter_reserve_max": [98, 98], "num_inverters": 2}, expect_clean=["inverter_reserve_max"])
    print("  [integer single_value_ok] inverter_reserve_max short list still fails")
    _run(my_predbat, {"inverter_reserve_max": [98], "num_inverters": 2}, expect_errors=["inverter_reserve_max"])
    print("  [integer single_value_ok] inverter_reserve_max zero still fails")
    _run(my_predbat, {"inverter_reserve_max": 0, "num_inverters": 2}, expect_errors=["inverter_reserve_max"])
    # inverter_battery_rate_min has the same documented single-value form
    print("  [integer single_value_ok] inverter_battery_rate_min single value passes with two inverters")
    _run(my_predbat, {"inverter_battery_rate_min": 200, "num_inverters": 2}, expect_clean=["inverter_battery_rate_min"])
    print("  [integer single_value_ok] inverter_battery_rate_min list per inverter passes")
    _run(my_predbat, {"inverter_battery_rate_min": [200, 100], "num_inverters": 2}, expect_clean=["inverter_battery_rate_min"])
    print("  [integer single_value_ok] inverter_battery_rate_min short list still fails")
    _run(my_predbat, {"inverter_battery_rate_min": [200], "num_inverters": 2}, expect_errors=["inverter_battery_rate_min"])

    print("**** test_validate_config PASSED ****")
    return False


def test_validate_config_inverter_definition(my_predbat):
    """
    An apps.yaml 'inverter:' block that cannot be applied is a validation error naming the inverter definition settings
    stranded beside it at the top level (#6113) - a template merged one indent level too shallow leaves exactly that.
    Only settings that are really being dropped are an error: an empty block with a built-in type, and a stranded setting
    next to a usable 'inverter:', change nothing, so they are only logged.
    """
    print("**** test_validate_config_inverter_definition ****")

    print("  no inverter definition setting is also a top-level apps.yaml setting, so a stranded one cannot be a legitimate option")
    config_item_names = {item["name"] for item in CONFIG_ITEMS}
    assert not INVERTER_DEF_KEYS & config_item_names, "CONFIG_ITEMS names collide with inverter definition settings: {}".format(sorted(INVERTER_DEF_KEYS & config_item_names))
    assert not INVERTER_DEF_KEYS & set(APPS_SCHEMA), "APPS_SCHEMA keys collide with inverter definition settings: {}".format(sorted(INVERTER_DEF_KEYS & set(APPS_SCHEMA)))

    print("  no shipped template puts an inverter definition setting at the top level, where it is inert and every install warns")
    templates_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "templates")
    template_paths = sorted(glob.glob(os.path.join(templates_dir, "*.yaml")))
    assert template_paths, "no templates found in {}".format(templates_dir)
    stranded_in_templates = {}
    for path in template_paths:
        with open(path) as handle:
            template = yaml.load(handle, Loader=_TemplateLoader)
        if not isinstance(template, dict):
            continue
        for app in template.values():
            if isinstance(app, dict):
                stranded = sorted(key for key in app if key in INVERTER_DEF_KEYS)
                if stranded:
                    stranded_in_templates[os.path.basename(path)] = stranded
    assert not stranded_in_templates, "templates with inverter definition settings at the top level instead of under 'inverter:': {}".format(stranded_in_templates)

    saved_args = my_predbat.args.copy()
    saved_log = my_predbat.log
    log_messages = []
    try:
        my_predbat.args.pop("inverter", None)
        my_predbat.log = lambda msg, *args, **kwargs: log_messages.append(str(msg))

        print("  the solis_local template merged one level too shallow: 'inverter:' empty, its settings beside it")
        _run(my_predbat, {"inverter": None, "name": "SolisRC", "has_rest_api": False, "charge_time_format": "S"}, expect_errors=["inverter"])
        problem = [msg for msg in log_messages if "Validation of apps.yaml" in msg and "'inverter:'" in msg]
        assert problem, "no validation log line names 'inverter:': {}".format(log_messages)
        assert "charge_time_format, has_rest_api, name" in problem[0] and "indented" in problem[0], "the log line does not name the stranded settings and the indent: {}".format(problem[0])

        print("  a correctly indented 'inverter:' block is clean")
        _run(my_predbat, {"inverter": {"name": "SolisRC", "has_rest_api": False, "charge_time_format": "S"}}, expect_clean=["inverter"])

        print("  a list of definitions is clean, and an entry that is not a dictionary is an error")
        _run(my_predbat, {"inverter": [{"name": "A"}, {"name": "B"}]}, expect_clean=["inverter"])
        _run(my_predbat, {"inverter": [{"name": "A"}, None]}, expect_errors=["inverter"])

        print("  a scalar 'inverter:' is an error")
        _run(my_predbat, {"inverter": "SolisRC"}, expect_errors=["inverter"])

        print("  a credential quoted in the error is masked, as the web pages and metrics show the message")
        _run(my_predbat, {"inverter": "uses sk-inverter-1234", "octopus_api_key": "sk-inverter-1234"}, expect_errors=["inverter"])
        message = my_predbat.arg_errors["inverter"]
        assert "sk-inverter-1234" not in message and "<octopus_api_key>" in message, "the credential was not masked: {}".format(message)

        print("  no 'inverter:' at all is clean, and a stranded inverter setting beside it is logged, not an error")
        _run(my_predbat, {}, expect_clean=["inverter"])
        del log_messages[:]
        _run(my_predbat, {"charge_control_immediate": False}, expect_clean=["inverter", "charge_control_immediate"])
        assert any("top level" in msg and "charge_control_immediate" in msg for msg in log_messages), "the stranded setting was not logged: {}".format(log_messages)

        print("  a stranded setting beside a usable 'inverter:' is logged, not an error, even for a custom type")
        del log_messages[:]
        _run(my_predbat, {"inverter_type": ["CUSTOM6114"], "inverter": {"name": "Custom"}, "charge_control_immediate": False}, expect_clean=["inverter"])
        assert any("top level" in msg and "charge_control_immediate" in msg for msg in log_messages), "the stranded setting was not logged: {}".format(log_messages)

        print("  an empty 'inverter:' with a built-in type and nothing stranded has no effect: one warning, not an error")
        for empty, inverter_type in ((None, ["GE"]), ({}, ["GE"]), (None, "GE"), ([None, {}], ["GE", "GS"])):
            del log_messages[:]
            _run(my_predbat, {"inverter": empty, "inverter_type": inverter_type}, expect_clean=["inverter"])
            warnings = [msg for msg in log_messages if "'inverter:'" in msg]
            assert len(warnings) == 1 and warnings[0].startswith("Warn:") and "can be deleted" in warnings[0], "inverter {} type {} expected one warning: {}".format(empty, inverter_type, warnings)

        print("  an empty 'inverter:' is an error for a custom type, a type that is not set, or with settings stranded beside it")
        for empty in (None, {}):
            for inverter_type in (["CUSTOM6114"], "CUSTOM6114", ["GE", "CUSTOM6114"], None, []):
                _run(my_predbat, {"inverter": empty, "inverter_type": inverter_type}, expect_errors=["inverter"])
                assert "is empty" in my_predbat.arg_errors["inverter"], "inverter {} type {} does not say it is empty: {}".format(empty, inverter_type, my_predbat.arg_errors["inverter"])
            _run(my_predbat, {"inverter": empty, "inverter_type": ["GE"], "has_rest_api": False}, expect_errors=["inverter"])
            assert "has_rest_api" in my_predbat.arg_errors["inverter"], "the stranded setting is not named: {}".format(my_predbat.arg_errors["inverter"])

        print("  a per-inverter list is paired with inverter_type by index: only the custom type's empty entry is an error")
        for empty in (None, {}):
            _run(my_predbat, {"inverter": [empty, empty], "inverter_type": ["GE", "CUSTOM6114"]}, expect_errors=["inverter"])
            assert "at index 1 are" in my_predbat.arg_errors["inverter"], "the wrong entries are named: {}".format(my_predbat.arg_errors["inverter"])
            del log_messages[:]
            _run(my_predbat, {"inverter": [empty, {"name": "Custom"}], "inverter_type": ["GE", "CUSTOM6114"]}, expect_clean=["inverter"])
            assert not [msg for msg in log_messages if "'inverter:'" in msg], "an entry that only holds the built-in inverter's place was reported: {}".format(log_messages)

        print("  a custom type stays custom after refresh_config() has added it to INVERTER_DEF")
        assert "CUSTOM6114" not in BUILTIN_INVERTER_TYPES and "GE" in BUILTIN_INVERTER_TYPES
        INVERTER_DEF["CUSTOM6114"] = INVERTER_DEF["GE"].copy()
        _run(my_predbat, {"inverter": None, "inverter_type": ["CUSTOM6114"]}, expect_errors=["inverter"])

        print("  a lost 'inverter:' line is an error for a custom type, whose settings are all dropped, but not for a built-in or unset one")
        _run(my_predbat, {"inverter_type": ["CUSTOM6114"], "has_rest_api": False, "charge_time_format": "S"}, expect_errors=["inverter"])
        message = my_predbat.arg_errors["inverter"]
        assert "no 'inverter:' block" in message and "CUSTOM6114" in message and "charge_time_format, has_rest_api" in message, "the error does not name the cause: {}".format(message)
        for inverter_type in (["GE"], None):
            _run(my_predbat, {"inverter_type": inverter_type, "has_rest_api": False}, expect_clean=["inverter"])
        _run(my_predbat, {"inverter_type": ["CUSTOM6114"]}, expect_clean=["inverter"])
    finally:
        INVERTER_DEF.pop("CUSTOM6114", None)
        my_predbat.log = saved_log
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)

    print("**** test_validate_config_inverter_definition PASSED ****")
    return False


def test_validate_config_secrets(my_predbat):
    """
    Tests check_apps_yaml_secrets() (#4787) - re-reads apps.yaml with PyYAML, keeping '!secret'
    references as SecretReference, and flags credential-like values that are stored in plain
    text rather than referenced via the '!secret' mechanism.

    Writes a real temp apps.yaml so the round-trip loader has something genuine to parse:
    provenance (whether a value came from a '!secret' tag or was written inline) only
    survives in the raw file, not in self.args, which is why the check has to re-read it
    rather than working off the already-resolved config the rest of validate_config() uses.
    check_apps_yaml_secrets() takes an explicit path so this is independent of
    PREDBAT_APPS_FILE and the working directory the test suite happens to run from.
    """
    print("**** test_validate_config_secrets ****")

    apps_yaml_content = """
pred_bat:
  module: predbat
  class: PredBat
  mcp_secret: !secret my_mcp_secret
  ohme_password: plaintext_password
  kraken_key: ""
  forecast_solar:
    api_key: plaintext_nested_key
  solar_sites:
    - api_key: !secret solcast_key
    - api_key: plaintext_list_key
  solcast_api_key:
    - !secret solcast_key_1
    - !secret solcast_key_2
  fox_key:
    - !secret fox_key_1
    - plaintext_fox_key
  gateway_mqtt_host: mqtt.example.com
  rates_import:
    - start: "00:00"
      end: "05:00"
      rate: 0.07
"""

    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        temp_path = f.name
        f.write(apps_yaml_content)

    try:
        my_predbat.check_apps_yaml_secrets(apps_yaml_path=temp_path)
        warnings = my_predbat.arg_warnings

        print("  Inline credential value is flagged")
        assert "ohme_password" in warnings, f"Expected inline ohme_password to be flagged, got {warnings}"

        print("  Nested inline credential value is flagged")
        assert "forecast_solar.api_key" in warnings, f"Expected nested forecast_solar.api_key to be flagged, got {warnings}"

        print("  '!secret'-referenced value is not flagged")
        assert "mcp_secret" not in warnings, f"'!secret'-referenced mcp_secret must not be flagged, got {warnings}"

        print("  Empty credential-like value is not flagged")
        assert "kraken_key" not in warnings, f"Empty string value must not be flagged, got {warnings}"

        print("  Non-credential key is not flagged")
        assert "gateway_mqtt_host" not in warnings, f"Non-credential key must not be flagged, got {warnings}"
        assert not any(w.startswith("rates_import") for w in warnings), f"Non-credential nested list must not be flagged, got {warnings}"

        print("  Inside a list, only the inline credential is flagged")
        assert "solar_sites[1].api_key" in warnings, f"Expected inline solar_sites[1].api_key to be flagged, got {warnings}"
        assert "solar_sites[0].api_key" not in warnings, f"'!secret'-referenced solar_sites[0].api_key must not be flagged, got {warnings}"

        print("  A credential key holding a list of '!secret' references is not flagged")
        assert not any(w.startswith("solcast_api_key") for w in warnings), f"A list of '!secret' references under solcast_api_key must not be flagged, got {warnings}"

        print("  A credential key holding a mixed list flags only its inline entries")
        assert "fox_key[1]" in warnings, f"Expected inline fox_key[1] to be flagged, got {warnings}"
        assert "fox_key[0]" not in warnings and "fox_key" not in warnings, f"Only the inline entry of fox_key may be flagged, got {warnings}"
        assert len(warnings) == 4, f"Expected exactly 4 warnings, got {warnings}"

        print("  The '!secret' reference loads as its name, and stays off the shared SafeLoader")
        with open(temp_path) as handle:
            loaded = yaml.load(handle, Loader=secret_reference_yaml_loader())  # nosec B506 - a SafeLoader subclass
        reference = loaded["pred_bat"]["mcp_secret"]
        assert isinstance(reference, SecretReference) and reference == "my_mcp_secret", f"Expected SecretReference('my_mcp_secret'), got {reference!r}"
        assert "!secret" not in yaml.SafeLoader.yaml_constructors, "secret_reference_yaml_loader() must not register !secret on yaml.SafeLoader"
    finally:
        os.remove(temp_path)

    print("  An apps.yaml that will not parse warns and flags nothing")
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        bad_path = f.name
        f.write("pred_bat:\n  ohme_password: [unclosed\n")
    try:
        my_predbat.check_apps_yaml_secrets(apps_yaml_path=bad_path)
        assert my_predbat.arg_warnings == {}, f"Expected no warnings for a file that will not parse, got {my_predbat.arg_warnings}"
    finally:
        os.remove(bad_path)

    print("  A key written twice fails the check, naming the key and the line it was first written on")
    check_duplicate_keys_refused(my_predbat)

    print("  A missing apps.yaml is handled without error")
    my_predbat.check_apps_yaml_secrets(apps_yaml_path="/tmp/does_not_exist_predbat_test_4787.yaml")
    assert my_predbat.arg_warnings == {}, f"Expected no warnings for a missing file, got {my_predbat.arg_warnings}"

    print("**** test_validate_config_secrets PASSED ****")
    return False


# Each refused as a key written twice, with the line it was first written on
DUPLICATE_KEY_APPS_YAML = {
    "a credential written twice": ("pred_bat:\n  module: predbat\n  ohme_password: first\n  ohme_password: second\n", "ohme_password", 3, 4),
    "a nested key written twice": ("pred_bat:\n  forecast_solar:\n    api_key: !secret one\n    api_key: plaintext\n", "api_key", 3, 4),
    "a key written twice inside a list item": ("pred_bat:\n  solar_sites:\n    - api_key: a\n      api_key: b\n", "api_key", 3, 4),
    "the pred_bat section written twice": ("pred_bat:\n  ohme_password: first\npred_bat:\n  module: predbat\n", "pred_bat", 1, 3),
    "a key written twice in a flow mapping": ("pred_bat: {ohme_password: a, ohme_password: b}\n", "ohme_password", 1, 1),
    "a member written twice in a !!set": ("pred_bat:\n  names: !!set\n    ? a\n    ? a\n", "a", 3, 4),
    "an inner duplicate inside an outer one": ("pred_bat:\n  m:\n    a: 1\n    a: 2\n  m: 3\n", "m", 2, 5),
    "a key written twice with YAML 1.1 boolean values": ("pred_bat:\n  a: yes\n  a: no\n", "a", 2, 3),
    # Predbat reads apps.yaml as YAML 1.1, where yes, true and on are all the key True
    "boolean keys that YAML 1.1 reads as the same key": ("pred_bat:\n  yes: 1\n  true: 2\n  on: 3\n", "True", 2, 3),
}

# Loaded as Predbat loads them: a key that overrides one merged in by '<<', and two '<<' merge keys
MERGE_OVERRIDE_APPS_YAML = "base: &base\n  ohme_password: merged\npred_bat:\n  <<: *base\n  ohme_password: explicit\n"
TWO_MERGE_KEYS_APPS_YAML = "base: &base\n  module: predbat\nother: &other\n  ohme_password: merged\npred_bat:\n  <<: *base\n  <<: *other\n"


def check_duplicate_keys_refused(my_predbat):
    """
    The re-read must refuse an apps.yaml with a key written twice, naming the key and the line it was first on

    Predbat's own load keeps the last value of a duplicate key without a word, so this check is where a duplicate
    gets reported: check_apps_yaml_secrets() logs "Unable to re-read" with the key and both lines, and flags
    nothing, as it did when the ruamel loader refused the file. A key that only overrides one merged in by '<<',
    and a second '<<', load as Predbat loads them.
    """

    def run_check(content):
        """Run the check on content written to a temporary file; return the file's path and the lines logged."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            path = f.name
            f.write(content)
        logged = []
        original_log = my_predbat.log
        my_predbat.log = logged.append
        try:
            my_predbat.check_apps_yaml_secrets(apps_yaml_path=path)
        finally:
            my_predbat.log = original_log
            os.remove(path)
        return path, logged

    for description, (content, key, first_line, second_line) in DUPLICATE_KEY_APPS_YAML.items():
        path, logged = run_check(content)
        assert len(logged) == 1 and logged[0].startswith("Warn: Unable to re-read {} to check for unmasked secrets: ".format(path)), f"For {description} expected one 'Unable to re-read' warning, got {logged}"
        assert 'found duplicate key "{}", first written on line {}'.format(key, first_line) in logged[0], f"For {description} expected key {key} first on line {first_line}, got {logged[0]}"
        assert "line {},".format(second_line) in logged[0], f"For {description} expected the duplicate on line {second_line}, got {logged[0]}"
        assert my_predbat.arg_warnings == {}, f"For {description} expected no warnings, got {my_predbat.arg_warnings}"

    _, logged = run_check(MERGE_OVERRIDE_APPS_YAML)
    assert not any("Unable to re-read" in line for line in logged), f"A key overriding a merged one must load, got {logged}"
    assert list(my_predbat.arg_warnings) == ["ohme_password"], f"Expected the inline ohme_password flagged, got {my_predbat.arg_warnings}"

    _, logged = run_check(TWO_MERGE_KEYS_APPS_YAML)
    assert not any("Unable to re-read" in line for line in logged), f"Two '<<' merge keys must load, as Predbat loads them, got {logged}"
    assert list(my_predbat.arg_warnings) == ["ohme_password"], f"Expected the merged inline ohme_password flagged, got {my_predbat.arg_warnings}"


def test_validate_config_retry(my_predbat):
    """
    Tests validate_config_schedule_retry()/validate_config_check_retry() - the retry mechanism
    added for #4379 so a validation failure that self-heals on its own (e.g. a slow-starting
    integration's sensor not populated yet) clears its own error status without needing a
    manual restart, instead of sitting stale until the next restart/config change.

    Stubs validate_config() itself with a controlled sequence of results rather than relying on
    real apps.yaml validation reaching a clean state - the test fixture's own baseline args
    already carry pre-existing validation warnings unrelated to this feature, so "clean" can't
    be reached just by fixing one deliberately-broken field. This isolates the retry-scheduling
    logic under test from that ambient noise.
    """
    from datetime import timedelta

    print("**** test_validate_config_retry ****")

    saved_args = my_predbat.args.copy()
    saved_retries_remaining = my_predbat.validate_config_retries_remaining
    saved_next_retry_time = my_predbat.validate_config_next_retry_time
    saved_slow_retries_done = getattr(my_predbat, "validate_config_slow_retries_done", 0)
    saved_now_utc = my_predbat.now_utc
    saved_validate_config = my_predbat.validate_config

    def _should_not_be_called():
        raise AssertionError("validate_config() should not have been called here")

    try:
        # A clean validation should never arm a retry sequence
        my_predbat.validate_config_retries_remaining = 0
        my_predbat.validate_config_next_retry_time = None
        my_predbat.validate_config_schedule_retry(0)
        assert my_predbat.validate_config_retries_remaining == 0, "Clean validation should not arm a retry"
        assert my_predbat.validate_config_next_retry_time is None

        # A failing validation arms the default (2 retries, 1 minute)
        my_predbat.args.pop("validate_config_retries", None)
        my_predbat.args.pop("validate_config_retry_minutes", None)
        my_predbat.validate_config_schedule_retry(1)
        assert my_predbat.validate_config_retries_remaining == 2, f"Expected 2 retries armed by default, got {my_predbat.validate_config_retries_remaining}"
        assert my_predbat.validate_config_next_retry_time == my_predbat.now_utc + timedelta(minutes=1)

        # check_retry() is a no-op before the retry time is due - must not even call validate_config()
        my_predbat.validate_config = _should_not_be_called
        my_predbat.validate_config_check_retry()
        assert my_predbat.validate_config_retries_remaining == 2, "Should not have retried before the due time"

        # Once due, a still-failing re-validation decrements the counter and reschedules
        my_predbat.now_utc = saved_now_utc + timedelta(minutes=1)
        my_predbat.validate_config = lambda: 1  # simulate validation still failing
        my_predbat.validate_config_check_retry()
        assert my_predbat.validate_config_retries_remaining == 1, f"Expected 1 retry remaining, got {my_predbat.validate_config_retries_remaining}"
        assert my_predbat.validate_config_next_retry_time == my_predbat.now_utc + timedelta(minutes=1)

        # Exhausting the final quick retry while still failing moves to the slow re-check (#6881):
        # every 15 minutes for the first hour, then hourly, rather than giving up until a restart
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=1)
        my_predbat.validate_config_check_retry()
        assert my_predbat.validate_config_retries_remaining == 0, "Quick retries should be used up after the last one"
        assert my_predbat.validate_config_next_retry_time == my_predbat.now_utc + timedelta(minutes=15), f"Expected a slow re-check in 15 minutes, got {my_predbat.validate_config_next_retry_time}"
        assert my_predbat.validate_config_slow_retries_done == 0

        # Nothing happens before the slow re-check is due
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=14)
        my_predbat.validate_config = _should_not_be_called
        my_predbat.validate_config_check_retry()
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=1)

        # Four 15-minute re-checks cover the first hour, then it drops to hourly
        validate_calls = []

        def _still_failing():
            """Record the call and report validation still failing."""
            validate_calls.append(my_predbat.now_utc)
            return 1

        my_predbat.validate_config = _still_failing
        for expected_gap in [15, 15, 15, 60, 60, 60]:
            my_predbat.validate_config_check_retry()
            assert my_predbat.validate_config_next_retry_time == my_predbat.now_utc + timedelta(
                minutes=expected_gap
            ), f"Expected next re-check in {expected_gap} minutes after {len(validate_calls)} slow checks, got {my_predbat.validate_config_next_retry_time}"
            my_predbat.now_utc = my_predbat.validate_config_next_retry_time
        assert len(validate_calls) == 6, f"Expected 6 slow re-checks, got {len(validate_calls)}"
        assert my_predbat.validate_config_retries_remaining == 0

        # A slow re-check that passes - the sensor recovered hours later - clears the warning and stops re-checking
        my_predbat.validate_config = lambda: 0
        my_predbat.validate_config_check_retry()
        assert my_predbat.validate_config_next_retry_time is None, "A passing slow re-check should stop the sequence"
        assert my_predbat.validate_config_slow_retries_done == 0
        my_predbat.now_utc = my_predbat.now_utc + timedelta(hours=10)
        my_predbat.validate_config = _should_not_be_called
        my_predbat.validate_config_check_retry()

        # A fresh failure (e.g. on the 8-hour config refresh) re-arms the quick retries and restarts the slow schedule from 15 minutes
        my_predbat.validate_config_slow_retries_done = 7
        my_predbat.validate_config_schedule_retry(1)
        assert my_predbat.validate_config_retries_remaining == 2
        assert my_predbat.validate_config_slow_retries_done == 0

        # A retry that succeeds clears the sequence immediately, not just decrements it
        my_predbat.validate_config = lambda: 1
        my_predbat.validate_config_schedule_retry(1)
        assert my_predbat.validate_config_retries_remaining == 2
        my_predbat.now_utc = my_predbat.now_utc + timedelta(minutes=1)
        my_predbat.validate_config = lambda: 0  # simulate the underlying issue having self-healed
        my_predbat.validate_config_check_retry()
        assert my_predbat.validate_config_retries_remaining == 0, "A successful retry should clear the sequence, not just decrement it"
        assert my_predbat.validate_config_next_retry_time is None

        # validate_config_retries: 0 disables the feature entirely (and cancels any armed retry sequence)
        my_predbat.validate_config_retries_remaining = 2
        my_predbat.validate_config_next_retry_time = my_predbat.now_utc + timedelta(minutes=1)
        my_predbat.args["validate_config_retries"] = 0
        my_predbat.validate_config_schedule_retry(1)
        assert my_predbat.validate_config_retries_remaining == 0, "validate_config_retries=0 should disable retries"
        assert my_predbat.validate_config_next_retry_time is None
        # A custom retry count/interval is respected
        my_predbat.args["validate_config_retries"] = 5
        my_predbat.args["validate_config_retry_minutes"] = 3
        my_predbat.validate_config_schedule_retry(1)
        assert my_predbat.validate_config_retries_remaining == 5
        assert my_predbat.validate_config_next_retry_time == my_predbat.now_utc + timedelta(minutes=3)

        print("**** test_validate_config_retry PASSED ****")
        return False
    finally:
        my_predbat.args = saved_args
        my_predbat.validate_config = saved_validate_config
        my_predbat.validate_config_retries_remaining = saved_retries_remaining
        my_predbat.validate_config_next_retry_time = saved_next_retry_time
        my_predbat.validate_config_slow_retries_done = saved_slow_retries_done
        my_predbat.now_utc = saved_now_utc
