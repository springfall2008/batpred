# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for named additional house load forecasts."""

import copy
from datetime import datetime, timedelta
from types import SimpleNamespace

import additional_load as additional_load_module
from tests.test_infra import run_async


def configure_additional_load_test(my_predbat):
    """Configure deterministic clock and plan settings for additional load tests."""
    my_predbat.minutes_now = 10 * 60
    my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=my_predbat.minutes_now)
    my_predbat.plan_interval_minutes = 30
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.args["plan_interval_minutes"] = 30
    my_predbat.days_previous = [1]
    my_predbat.days_previous_weight = [1]
    my_predbat.max_days_previous = 2
    my_predbat.house_load_additional_forecast_entities = set()
    my_predbat.house_load_additional_forecasts = {}
    my_predbat.house_load_additional_forecast_adjust = {}
    my_predbat.house_load_additional_forecast_today = {}
    my_predbat.house_load_additional_flexible_selections = {}
    my_predbat.prediction = SimpleNamespace(pv_forecast_minute90_step={}, load_minutes_step90={}, car_charging_slots=[], car_cancel=None)
    if "load_forecast_delta_api" in my_predbat.config_index:
        my_predbat.config_index["load_forecast_delta_api"]["value"] = "off"


def set_additional_load_test_clock(my_predbat, minutes):
    """Move minutes_now and now_utc together, as the update cycle does; forecasts read the clock from now_utc."""
    my_predbat.minutes_now = minutes
    my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=minutes)


def configure_additional_load_rates(my_predbat, cheap_start, cheap_end):
    """Configure deterministic import rates for flexible load tests."""
    my_predbat.rate_import = {minute: 30.0 for minute in range(0, 3 * 24 * 60)}
    for minute in range(cheap_start, cheap_end):
        my_predbat.rate_import[minute] = 5.0


def select_and_commit_flexible_loads(my_predbat, load_step=None, load_step10=None):
    """Select flexible loads and commit the selection, in the two steps calculate_plan() uses when it publishes."""
    result = my_predbat.select_flexible_additional_loads({} if load_step is None else load_step, {} if load_step10 is None else load_step10, {}, {})
    if result[4]:
        assert my_predbat.apply_flexible_additional_loads(result[4])
    return result


def check_slot(load_adjust, minute, expected, label):
    """Check one generated load adjustment minute value."""
    actual = load_adjust.get(minute, 0.0)
    if actual != expected:
        print("ERROR: {} expected {} at minute {} got {}".format(label, expected, minute, actual))
        return 1
    return 0


def test_additional_load_disabled(my_predbat):
    """Test duration 0 disables an additional load forecast."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 0, "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust:
        print("ERROR: Disabled additional load should not produce adjustments, got {}".format(load_adjust))
        failed = 1
    if forecasts.get("dishwasher", {}).get("state") != "off":
        print("ERROR: Disabled additional load should publish off state")
        failed = 1
    return failed


def test_additional_load_enabled_false_profile(my_predbat):
    """Test enabled false publishes a disabled profile without load adjustment."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "enabled": False, "start_time": "20:00", "duration": 2.0, "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust:
        print("ERROR: enabled false profile should not produce adjustments, got {}".format(load_adjust))
        failed = 1
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("state") != "off" or forecast.get("enabled"):
        print("ERROR: enabled false profile should publish off and enabled false, got {}".format(forecast))
        failed = 1
    return failed


def test_additional_load_enabled_string_profile(my_predbat):
    """Test additional loads use the shared string-to-boolean conversion."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "disabled", "enabled": "false", "start_time": "20:00", "duration": 1.0, "energy": 0.5},
        {"name": "numeric", "enabled": "1", "start_time": "21:00", "duration": 1.0, "energy": 0.5},
        {"name": "connected", "enabled": "connected", "start_time": "22:00", "duration": 1.0, "energy": 0.5},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if forecasts.get("disabled", {}).get("enabled") or load_adjust.get(20 * 60, 0.0):
        print("ERROR: String false should disable an additional load")
        failed = 1
    if not forecasts.get("numeric", {}).get("enabled") or not forecasts.get("connected", {}).get("enabled"):
        print("ERROR: Shared truthy string forms should enable additional loads")
        failed = 1
    return failed


def test_additional_load_dishwasher_simple(my_predbat):
    """Test a simple dishwasher total energy forecast."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 2.0},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute in [20 * 60, 20 * 60 + 30, 21 * 60, 21 * 60 + 30]:
        failed |= check_slot(load_adjust, minute, 0.5, "dishwasher simple")
    failed |= check_slot(load_adjust, 22 * 60, 0.0, "dishwasher simple end")
    if forecasts.get("dishwasher", {}).get("state") != "on":
        print("ERROR: Dishwasher additional load should publish on state")
        failed = 1
    if len(forecasts.get("dishwasher", {}).get("target_times", [])) != 4:
        print("ERROR: Dishwasher target_times should contain 4 slots")
        failed = 1
    my_predbat.house_load_additional_forecasts = forecasts
    my_predbat.publish_additional_load_forecasts()
    sensor = my_predbat.dashboard_values.get("binary_sensor.predbat_load_forecast_delta_dishwasher", {})
    if sensor.get("state") != "on":
        print("ERROR: Dishwasher binary sensor should be published on")
        failed = 1
    if len(sensor.get("attributes", {}).get("target_times", [])) != 4:
        print("ERROR: Dishwasher binary sensor should publish target_times")
        failed = 1
    return failed


def test_additional_load_end_time_without_duration(my_predbat):
    """Test fixed additional load can use end_time instead of duration."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "cooking", "start_time": "18:00", "end_time": "19:30", "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 18 * 60, 0.4, "end time without duration")
    failed |= check_slot(load_adjust, 18 * 60 + 30, 0.4, "end time without duration")
    failed |= check_slot(load_adjust, 19 * 60, 0.4, "end time without duration")
    if forecasts.get("cooking", {}).get("slots") != 3:
        print("ERROR: end_time without duration should create 3 slots")
        failed = 1

    # The same times written without quotes, which YAML reads as the integers 1080 (minutes) and 70200 (seconds)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "cooking", "start_time": 18 * 60, "end_time": 19 * 3600 + 30 * 60, "energy": 1.2}]
    unquoted_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute in [18 * 60, 18 * 60 + 30, 19 * 60]:
        failed |= check_slot(unquoted_adjust, minute, 0.4, "unquoted start and end time")
    return failed


def test_additional_load_slot_energy_weighting(my_predbat):
    """Test advanced slot energy weighting multiplies the per-slot energy."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "heating", "start_time": "20:00", "duration": 2.0, "slot_energy": 0.5, "weighting": "2,2,*"},
    ]

    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 20 * 60, 1.0, "slot energy weighting")
    failed |= check_slot(load_adjust, 20 * 60 + 30, 1.0, "slot energy weighting")
    failed |= check_slot(load_adjust, 21 * 60, 0.5, "slot energy weighting")
    failed |= check_slot(load_adjust, 21 * 60 + 30, 0.5, "slot energy weighting")
    return failed


def test_additional_load_dishwasher_total_energy(my_predbat):
    """Test dishwasher total energy is distributed across plan slots."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute in [20 * 60, 20 * 60 + 15, 20 * 60 + 30, 20 * 60 + 45, 21 * 60, 21 * 60 + 15, 21 * 60 + 30, 21 * 60 + 45]:
        failed |= check_slot(load_adjust, minute, 0.15, "dishwasher total energy")
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("load_mode") != "total_energy":
        print("ERROR: Dishwasher energy mode should be total_energy")
        failed = 1
    if forecast.get("slots") != 8:
        print("ERROR: Dishwasher energy mode should create 8 slots, got {}".format(forecast.get("slots")))
        failed = 1
    if forecast.get("total_energy") != 1.2:
        print("ERROR: Dishwasher total energy should be 1.2, got {}".format(forecast.get("total_energy")))
        failed = 1
    return failed


def test_additional_load_dishwasher_total_energy_weighting(my_predbat):
    """Test total energy weighting redistributes, rather than increases, energy."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 1.2, "weighting": "2,2,*"},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 20 * 60, 0.4, "dishwasher total energy weighting")
    failed |= check_slot(load_adjust, 20 * 60 + 30, 0.4, "dishwasher total energy weighting")
    failed |= check_slot(load_adjust, 21 * 60, 0.2, "dishwasher total energy weighting")
    failed |= check_slot(load_adjust, 21 * 60 + 30, 0.2, "dishwasher total energy weighting")
    if forecasts.get("dishwasher", {}).get("total_energy") != 1.2:
        print("ERROR: Dishwasher weighted total energy should remain 1.2")
        failed = 1
    return failed


def test_additional_load_is_not_scaled_with_historical_load(my_predbat):
    """Test known additional loads are added unscaled on top of a historical load that load_scaling does scale."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.forecast_minutes = 60
    my_predbat.load_forecast_only = False
    my_predbat.load_inday_adjustment = 1.0
    # A steady historical load, so the scaling has something to act on
    load_minutes = {minute: minute * 0.001 for minute in range(0, 4 * 24 * 60)}

    def history(scale):
        """Step the historical load as calculate_plan() does, at the given load_scaling."""
        return my_predbat.step_data_history(load_minutes, my_predbat.minutes_now, forward=False, scale_today=1.0, scale_fixed=scale, type_load=True, load_forecast={}, load_scaling_dynamic={}, load_adjust={}, load_baseline={})

    unscaled = history(1.0)
    scaled = history(1.2)
    if not unscaled.get(0) or abs(scaled[0] - unscaled[0] * 1.2) > 0.0002:
        print("ERROR: The historical base should be non-zero and scaled by 1.2, got {} -> {}".format(unscaled.get(0), scaled.get(0)))
        failed = 1
    # 0.6 kWh per 30-minute slot is 0.1 kWh per 5-minute step
    load_step = my_predbat.add_additional_load_to_step_data(scaled, {minute: 0.6 for minute in range(my_predbat.minutes_now, my_predbat.minutes_now + 30)})
    if abs(load_step.get(0, 0) - (scaled[0] + 0.1)) > 0.00005:
        print("ERROR: Additional load should add exactly 0.1kWh to the scaled base {}, got {} (scaled too would be {})".format(scaled[0], load_step.get(0), round(scaled[0] + 0.12, 4)))
        failed = 1
    if load_step.get(30) != scaled.get(30):
        print("ERROR: Steps outside the additional load window should be the scaled base unchanged")
        failed = 1
    return failed


def test_additional_load_partial_duration_keeps_total_energy(my_predbat):
    """Test partial final slots preserve the configured total energy."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 1.25, "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 20 * 60, 0.4, "partial duration first slot")
    failed |= check_slot(load_adjust, 20 * 60 + 30, 0.4, "partial duration second slot")
    failed |= check_slot(load_adjust, 21 * 60, 0.8, "partial duration final half slot")
    forecast = forecasts.get("dishwasher", {})
    target_total = round(sum(slot.get("energy", 0.0) for slot in forecast.get("target_times", [])), 4)
    if forecast.get("total_energy") != 1.2 or target_total != 1.2:
        print("ERROR: Partial duration should publish the configured total energy, got forecast {} target total {}".format(forecast, target_total))
        failed = 1
    return failed


def test_additional_load_duration_rounding_keeps_final_slot(my_predbat):
    """Test float round-off cannot remove the final scheduling slot."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 5
    my_predbat.args["plan_interval_minutes"] = 5
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "12:00", "duration": 4.1, "slot_energy": 0.1},
    ]

    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    target_times = forecast.get("target_times", [])
    if forecast.get("slots") != 50 or forecast.get("total_energy") != 5.0:
        print("ERROR: 4.1h at 5-minute intervals should keep 50 slots and 5.0kWh, got {}".format(forecast))
        failed = 1
    if not target_times or "T16:05:00" not in target_times[-1].get("start", "") or "T16:06:00" not in target_times[-1].get("end", ""):
        print("ERROR: Duration rounding should retain the final one-minute slot, got {}".format(target_times[-1] if target_times else None))
        failed = 1
    return failed


def test_additional_load_multiple_and_api_override(my_predbat):
    """Test multiple loads add together and API override updates one named load."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 2.0},
        {"name": "heating", "start_time": "20:30", "duration": 1.0, "energy": 0.5},
    ]

    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 20 * 60, 0.5, "multiple loads dishwasher")
    failed |= check_slot(load_adjust, 20 * 60 + 30, 0.75, "multiple loads overlap")
    failed |= check_slot(load_adjust, 21 * 60, 0.75, "multiple loads overlap")

    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=18:00&duration=1.0&energy=0.8")
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 18 * 60, 0.4, "api override dishwasher")
    failed |= check_slot(load_adjust, 18 * 60 + 30, 0.4, "api override dishwasher")
    failed |= check_slot(load_adjust, 20 * 60, 0.0, "api override removed old dishwasher")
    failed |= check_slot(load_adjust, 20 * 60 + 30, 0.25, "api override kept heating")
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_select_api_and_events(my_predbat):
    """Test a select event stores the command and flags a replan, the update cycle publishes it, and both removal forms clear it."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    command = "dishwasher?start_time=18:00&duration=2.0&energy=1.2&weighting=2|2|*"
    my_predbat.update_pending = False
    my_predbat.plan_valid = True
    run_async(my_predbat.trigger_callback({"domain": "select", "service": "select_option", "service_data": {"entity_id": "select.predbat_load_forecast_delta_api", "option": command}}))
    if not my_predbat.update_pending or my_predbat.plan_valid or not my_predbat.has_additional_load_api_command("dishwasher"):
        print("ERROR: A select event should store the command and flag a replan")
        failed = 1
    my_predbat.rebuild_additional_load_forecasts()
    for minute, expected in [(1080, 0.4), (1110, 0.4), (1140, 0.2), (1170, 0.2)]:
        failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, minute, expected, "select event")
    sensor = my_predbat.dashboard_values.get("binary_sensor.predbat_load_forecast_delta_dishwasher", {})
    if sensor.get("state") != "on" or sensor.get("attributes", {}).get("total_energy") != 1.2:
        print("ERROR: The update cycle should publish the full weighted forecast")
        failed = 1
    stored = my_predbat.api_select_update("load_forecast_delta_api")[0]
    my_predbat.api_select("load_forecast_delta_api", "[{}]".format(stored))
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.api_select_update("load_forecast_delta_api") or my_predbat.house_load_additional_forecasts:
        print("ERROR: Bracket removal should clear the command and forecast")
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", command)
    my_predbat.api_select("load_forecast_delta_api", "dryer?start_time=21:00&duration=1&energy=0.5")
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.api_select("load_forecast_delta_api", "off")
    if my_predbat.api_select_update("load_forecast_delta_api"):
        print("ERROR: Selecting off should clear every command")
        failed = 1
    return failed


def test_additional_load_delete_buttons(my_predbat):
    """Test ordinary, sanitised and internal-delete names remove only their own forecast and entities."""
    failed = 0
    for name, suffix in [("dishwasher", "dishwasher"), ("Dishwasher Eco", "dishwasher_eco"), ("auto_delete_timer", "auto_delete_timer")]:
        configure_additional_load_test(my_predbat)
        my_predbat.args["house_load_additional_forecast"] = []
        my_predbat.api_select("load_forecast_delta_api", name + "?start_time=20:00&duration=1&energy=0.4")
        my_predbat.api_select("load_forecast_delta_api", "other_load?start_time=21:00&duration=1&energy=0.5")
        my_predbat.rebuild_additional_load_forecasts()
        button = "button.predbat_load_forecast_delta_" + suffix + "_delete"
        sensor = "binary_sensor.predbat_load_forecast_delta_" + suffix
        if my_predbat.dashboard_values.get(button, {}).get("state") != "idle":
            print("ERROR: Dynamic load should publish its delete button")
            failed = 1
        run_async(my_predbat.trigger_callback({"domain": "button", "service": "press", "service_data": {"entity_id": button}}))
        remaining = {my_predbat.additional_load_command_name(value) for value in my_predbat.api_select_update("load_forecast_delta_api")}
        if remaining != {"other_load"} or button in my_predbat.dashboard_values or sensor in my_predbat.dashboard_values:
            print("ERROR: Delete should remove only {} and both its entities".format(name))
            failed = 1
        if not {button, sensor}.issubset(set(my_predbat.ha_interface.delete_state_calls)):
            print("ERROR: Delete should reach the HA interface for both entities")
            failed = 1
        my_predbat.api_select("load_forecast_delta_api", "off")
    return failed


def test_additional_load_asks_for_plan(my_predbat):
    """Test that storing or deleting a command asks for a new plan whoever calls, and that a call which changes nothing does not."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    for label, change, value, expected in [
        ("storing a command", lambda value: my_predbat.api_select("load_forecast_delta_api", value), "dishwasher?start_time=20:00&duration=1&energy=0.4", True),
        ("a bad command", lambda value: my_predbat.api_select("load_forecast_delta_api", value), "dryer", False),
        ("deleting a command", my_predbat.delete_additional_load_forecast, "dishwasher", True),
        ("deleting it again", my_predbat.delete_additional_load_forecast, "dishwasher", False),
    ]:
        my_predbat.update_pending, my_predbat.plan_valid = False, True
        change(value)
        if (my_predbat.update_pending, my_predbat.plan_valid) != (expected, not expected):
            print("ERROR: {}: new plan expected {}, got update_pending={} plan_valid={}".format(label, expected, my_predbat.update_pending, my_predbat.plan_valid))
            failed = 1
    return failed


def test_additional_load_restart_cleanup(my_predbat):
    """Test the first publish after a restart deletes entities left by a load removed while Predbat was down."""
    failed = 0
    configure_additional_load_test(my_predbat)
    # A fresh process has no tracking set yet
    del my_predbat.house_load_additional_forecast_entities
    stale_sensor = "binary_sensor.predbat_load_forecast_delta_old_heater"
    stale_button = "button.predbat_load_forecast_delta_old_heater_delete"
    kept_sensor = "binary_sensor.predbat_load_forecast_delta_dishwasher"
    other_prefix = "binary_sensor.other_load_forecast_delta_old_heater"
    unrelated_button = "button.predbat_load_forecast_delta_old_heater"
    # Earlier tests share this store; start from only the entities this test plants
    for entity_id in [entity_id for entity_id in my_predbat.ha_interface.dummy_items if "_load_forecast_delta_" in entity_id]:
        my_predbat.ha_interface.dummy_items.pop(entity_id, None)
    for entity_id in [stale_sensor, stale_button, kept_sensor, other_prefix, unrelated_button]:
        my_predbat.ha_interface.dummy_items[entity_id] = "on"
    my_predbat.ha_interface.delete_state_calls = []
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 1, "energy": 0.4}]
    my_predbat.rebuild_additional_load_forecasts()
    deleted = set(my_predbat.ha_interface.delete_state_calls)
    if deleted != {stale_sensor, stale_button}:
        print("ERROR: Restart cleanup should delete only this prefix's stale entities, got {}".format(sorted(deleted)))
        failed = 1
    if kept_sensor not in my_predbat.ha_interface.dummy_items or kept_sensor not in my_predbat.house_load_additional_forecast_entities:
        print("ERROR: A load still configured after restart should stay published and tracked")
        failed = 1
    if other_prefix not in my_predbat.ha_interface.dummy_items or unrelated_button not in my_predbat.ha_interface.dummy_items:
        print("ERROR: Restart cleanup should leave other prefixes and non-delete buttons alone")
        failed = 1
    for entity_id in [other_prefix, unrelated_button]:
        my_predbat.ha_interface.dummy_items.pop(entity_id, None)
    return failed


def test_additional_load_rejects_duplicate_safe_names(my_predbat):
    """Test different names with the same HA-safe suffix cannot collide."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "Dishwasher Eco", "start_time": "20:00", "duration": 1.0, "energy": 0.4},
        {"name": "dishwasher-eco", "start_time": "21:00", "duration": 1.0, "energy": 0.5},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if set(forecasts.keys()) != {"Dishwasher Eco"}:
        print("ERROR: Duplicate safe names should keep only the first forecast, got {}".format(forecasts.keys()))
        failed = 1
    failed |= check_slot(load_adjust, 20 * 60, 0.2, "duplicate safe names kept first")
    failed |= check_slot(load_adjust, 21 * 60, 0.0, "duplicate safe names skipped second")

    my_predbat.api_select("load_forecast_delta_api", "dishwasher-eco?start_time=22:00&duration=1.0&energy=0.6")
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if set(forecasts.keys()) != {"Dishwasher Eco"} or load_adjust.get(22 * 60, 0.0):
        print("ERROR: Duplicate API safe name should be skipped when YAML name exists, got forecasts {} adjust {}".format(forecasts.keys(), load_adjust))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_publishing_and_expiry(my_predbat):
    """Test static buttons, empty placeholders, runtime expiry and expired startup entity cleanup."""
    failed = 0
    configure_additional_load_test(my_predbat)
    button = "button.predbat_load_forecast_delta_dishwasher_delete"
    sensor = "binary_sensor.predbat_load_forecast_delta_dishwasher"
    my_predbat.dashboard_values.pop(button, None)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 2, "energy": 1.2}]
    my_predbat.rebuild_additional_load_forecasts()
    if button in my_predbat.dashboard_values:
        print("ERROR: Static YAML loads should not have delete buttons")
        failed = 1
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher"}]
    my_predbat.rebuild_additional_load_forecasts()
    if sensor in my_predbat.dashboard_values:
        print("ERROR: Empty YAML placeholders should not publish dead sensors")
        failed = 1
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=18:00&duration=1&energy=0.8")
    my_predbat.rebuild_additional_load_forecasts()
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 1080, 0.4, "before expiry")
    set_additional_load_test_clock(my_predbat, 1140)
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.api_select_update("load_forecast_delta_api") or my_predbat.house_load_additional_forecasts or sensor in my_predbat.dashboard_values or button in my_predbat.dashboard_values:
        print("ERROR: Expiry should remove the request, forecast and both entities")
        failed = 1
    my_predbat.config_index["load_forecast_delta_api"]["value"] = "+dishwasher?start_time=08:00&duration=1&energy=0.8&_requested_start=" + my_predbat.additional_load_minutes_to_stamp(480)
    my_predbat.dashboard_values[sensor] = {"state": "on", "attributes": {}}
    my_predbat.dashboard_values[button] = {"state": "idle", "attributes": {}}
    my_predbat.dashboard_index.extend([sensor, button])
    set_additional_load_test_clock(my_predbat, 600)
    my_predbat.rebuild_additional_load_forecasts()
    if sensor in my_predbat.dashboard_values or button in my_predbat.dashboard_values:
        print("ERROR: Expired requests discovered on startup should unpublish both entities")
        failed = 1
    my_predbat.update_pending = False
    my_predbat.plan_valid = True
    run_async(my_predbat.trigger_callback({"domain": "button", "service": "press", "service_data": {"entity_id": button}}))
    if my_predbat.update_pending or not my_predbat.plan_valid:
        print("ERROR: A stale delete button should not trigger a replan")
        failed = 1
    return failed


def test_additional_load_flexible_api_selection_survives_refresh(my_predbat):
    """Test selected flexible API metadata augments, not replaces, the API command."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=22:00&duration=2.0&energy=1.2")
    my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(11 * 60 + 15), "_expires_at": my_predbat.additional_load_minutes_to_stamp(13 * 60 + 15)})
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if forecast.get("source") != "api" or not forecast.get("auto_expire"):
        print("ERROR: Flexible API forecast should keep API source after selection refresh, got {}".format(forecast))
        failed = 1
    if forecast.get("mode") != "flexible" or forecast.get("energy") != 1.2 or forecast.get("duration") != 2.0:
        print("ERROR: Flexible API forecast should keep command fields after selection refresh, got {}".format(forecast))
        failed = 1
    if forecast.get("state") != "off" or forecast.get("slots") != 0 or forecast.get("target_times") or forecast.get("selection_locked"):
        print("ERROR: Flexible API forecast before suggested start should publish suggestion only, got {}".format(forecast))
        failed = 1
    if "T11:15:00" not in forecast.get("suggested_start", "") or "T13:15:00" not in forecast.get("suggested_end", ""):
        print("ERROR: Flexible API forecast should publish selected window after refresh, got {}".format(forecast))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_api_reselects_before_suggested_start(my_predbat):
    """Test selected flexible API forecasts can be reselected before their suggested start."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 10 * 60)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&start_time=10:00&end_time=22:00&duration=2.0&energy=1.2")
    my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(18 * 60), "_expires_at": my_predbat.additional_load_minutes_to_stamp(20 * 60)})
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if "T18:00:00" not in forecast.get("suggested_start", "") or forecast.get("target_times") or forecast.get("selection_locked"):
        print("ERROR: Pre-start selected flexible API forecast should be suggestion only before reselection, got {}".format(forecast))
        failed = 1

    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = my_predbat.forecast_minutes
    original_prediction = additional_load_module.Prediction

    class FakePrediction:
        """Fake prediction scores 12:00 as cheapest regardless of the previous suggestion."""

        def __init__(self, base, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Store load step data."""
            self.load_step = load_step

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv10, end_record, series=True):
            """Return a metric based on when the injected load appears."""
            first_load_minute = None
            for minute, load in self.load_step.items():
                if load > 0:
                    first_load_minute = my_predbat.minutes_now + minute if first_load_minute is None else min(first_load_minute, my_predbat.minutes_now + minute)
            metric = abs(first_load_minute - 12 * 60) if first_load_minute is not None else 1000.0
            return (metric, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

    try:
        additional_load_module.Prediction = FakePrediction
        selected, load_step, _, _selected_adjust, _selected_flexible = select_and_commit_flexible_loads(my_predbat)
    finally:
        additional_load_module.Prediction = original_prediction

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if not selected or "T12:00:00" not in forecast.get("suggested_start", "") or forecast.get("target_times") or forecast.get("selection_locked"):
        print("ERROR: Pre-start flexible API forecast should reselect to 12:00 without committing target slots, got {}".format(forecast))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_api_stale_selection_not_before_requested_start(my_predbat):
    """Test stale selected flexible metadata is not published before the frozen requested start."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 12 * 60 + 30)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5.0&energy=0.7")
    my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(12 * 60), "_expires_at": my_predbat.additional_load_minutes_to_stamp(17 * 60)})
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if "T12:30:00" not in forecast.get("requested_start", "") or "T12:30:00" not in forecast.get("suggested_start", ""):
        print("ERROR: Flexible API stale selection should not start before requested_start, got {}".format(forecast))
        failed = 1
    if forecast.get("total_energy") != 0.7 or forecast.get("slots") != 20 or "T17:30:00" not in forecast.get("expires_at", ""):
        print("ERROR: Flexible API stale selection should keep full shifted load and expiry, got {}".format(forecast))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_api_locks_after_suggested_start(my_predbat):
    """Test a selected flexible API forecast locks once the suggested start is reached and then expires."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 12 * 60 + 30)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5.0&energy=0.7")
    my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(12 * 60 + 30), "_expires_at": my_predbat.additional_load_minutes_to_stamp(17 * 60 + 30)})
    set_additional_load_test_clock(my_predbat, 13 * 60)
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    target_times = forecast.get("target_times", [])
    if not forecast.get("selection_locked"):
        print("ERROR: Flexible API forecast should lock after suggested start, got {}".format(forecast))
        failed = 1
    if "T12:30:00" not in forecast.get("suggested_start", "") or forecast.get("slots") != 18 or forecast.get("total_energy") != 0.63:
        print("ERROR: Locked flexible API forecast should keep original start with remaining slots, got {}".format(forecast))
        failed = 1
    if not target_times or "T13:00:00" not in target_times[0].get("start", ""):
        print("ERROR: Locked flexible API forecast should only publish remaining target slots, got {}".format(target_times))
        failed = 1

    set_additional_load_test_clock(my_predbat, 17 * 60 + 30)
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecasts or my_predbat.api_select_update("load_forecast_delta_api"):
        print("ERROR: Locked flexible API forecast should expire at suggested end, got forecasts {} api {}".format(my_predbat.house_load_additional_forecasts, my_predbat.api_select_update("load_forecast_delta_api")))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_locked_selection_not_reselected(my_predbat):
    """Test a running locked flexible forecast is not reselected by the planner."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 12 * 60 + 30)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5.0&energy=0.7")
    my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(12 * 60 + 30), "_expires_at": my_predbat.additional_load_minutes_to_stamp(17 * 60 + 30)})
    set_additional_load_test_clock(my_predbat, 13 * 60)
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    selected, _load_step, _load10_step, selected_adjust, _selected_flexible = select_and_commit_flexible_loads(my_predbat)
    forecast_after = my_predbat.house_load_additional_forecasts.get("dishwasher", {})

    if selected or selected_adjust:
        print("ERROR: Locked flexible forecast should not be reselected or change the predicted load")
        failed = 1
    if not forecast.get("selection_locked") or not forecast_after.get("selection_locked"):
        print("ERROR: Flexible forecast should be locked before and after selection attempt, before {} after {}".format(forecast, forecast_after))
        failed = 1
    if "T12:30:00" not in forecast_after.get("suggested_start", "") or forecast_after.get("suggested_start") != forecast.get("suggested_start"):
        print("ERROR: Locked flexible forecast should keep original suggested start, before {} after {}".format(forecast, forecast_after))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_api_metadata_survives_restart(my_predbat):
    """Test omitted start_time and selected flexible metadata survive API command reparse."""
    failed = 0
    configure_additional_load_test(my_predbat)
    original_midnight = my_predbat.midnight_utc
    set_additional_load_test_clock(my_predbat, 20 * 60 + 45)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5.0&energy=0.7")
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.update_additional_load_api_command_metadata(
        "dishwasher",
        {
            "_selected_start": my_predbat.additional_load_minutes_to_stamp(21 * 60),
            "_selected_end": my_predbat.additional_load_minutes_to_stamp(26 * 60),
            "_expires_at": my_predbat.additional_load_minutes_to_stamp(26 * 60),
        },
    )

    api_command = my_predbat.api_select_update("load_forecast_delta_api")[0]
    if "_requested_start=" not in api_command or "_selected_start=" not in api_command or "_expires_at=" not in api_command:
        print("ERROR: API command should persist requested, selected, and expiry metadata, got {}".format(api_command))
        failed = 1
    if len(api_command) > 255 or "_selected_end=" in api_command or "_candidate_count=" in api_command:
        print("ERROR: API command metadata should remain bounded for HA state storage, got length {} command {}".format(len(api_command), api_command))
        failed = 1

    my_predbat.house_load_additional_forecast_overrides = {}
    my_predbat.midnight_utc = original_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 30)
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if not forecast.get("selection_locked") or "T21:00:00" not in forecast.get("suggested_start", "") or "T02:00:00" not in forecast.get("suggested_end", ""):
        print("ERROR: Reparsed API command should restore old locked selection after restart, got {}".format(forecast))
        failed = 1

    set_additional_load_test_clock(my_predbat, 20 * 60 + 45)
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecasts or my_predbat.api_select_update("load_forecast_delta_api"):
        print("ERROR: Reparsed expired API command should be removed, got forecasts {} api {}".format(my_predbat.house_load_additional_forecasts, my_predbat.api_select_update("load_forecast_delta_api")))
        failed = 1

    my_predbat.midnight_utc = original_midnight
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_api_repeat_preserves_metadata(my_predbat):
    """Test repeating an active API command preserves existing one-shot metadata."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 20 * 60 + 45)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    api_command = "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=5.0&energy=0.7"
    my_predbat.api_select("load_forecast_delta_api", api_command)
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.update_additional_load_api_command_metadata(
        "dishwasher",
        {
            "_selected_start": my_predbat.additional_load_minutes_to_stamp(21 * 60),
            "_selected_end": my_predbat.additional_load_minutes_to_stamp(26 * 60),
            "_expires_at": my_predbat.additional_load_minutes_to_stamp(26 * 60),
        },
    )

    set_additional_load_test_clock(my_predbat, 21 * 60 + 15)
    my_predbat.api_select("load_forecast_delta_api", api_command)
    my_predbat.rebuild_additional_load_forecasts()

    stored_command = my_predbat.api_select_update("load_forecast_delta_api")[0]
    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if "_selected_start=" not in stored_command or "T21:00:00" not in forecast.get("suggested_start", "") or not forecast.get("selection_locked"):
        print("ERROR: Repeated active API command should preserve selected metadata, command {} forecast {}".format(stored_command, forecast))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_pending_until_plan(my_predbat):
    """Test flexible additional load is left for plan-time prediction selection."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "duration": 2.0, "energy": 1.2},
    ]

    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust:
        print("ERROR: Flexible load should not produce adjustments until plan-time selection, got {}".format(load_adjust))
        failed = 1
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("state") != "off" or forecast.get("selection_reason") != "pending_prediction_metric":
        print("ERROR: Flexible load should publish pending prediction selection, got {}".format(forecast))
        failed = 1
    return failed


def test_additional_load_flexible_done_by_window(my_predbat):
    """Test flexible end_time means done by, with omitted start_time using now."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 16 * 60)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "end_time": "07:00", "duration": 2.0, "energy": 1.2},
    ]

    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    if "T16:00:00" not in forecast.get("requested_start", "") or "T07:00:00" not in forecast.get("requested_end", ""):
        print("ERROR: Flexible done-by window should run from now until 07:00, got {}".format(forecast))
        failed = 1
    return failed


def test_additional_load_flexible_done_by_next_reachable_deadline(my_predbat):
    """Test flexible end_time rolls to the next reachable deadline when today's deadline cannot fit."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.forecast_minutes = 30 * 60
    set_additional_load_test_clock(my_predbat, 6 * 60)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "end_time": "07:00", "duration": 5.0, "energy": 0.7},
    ]

    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    if "T06:00:00" not in forecast.get("requested_start", "") or "T07:00:00" not in forecast.get("requested_end", ""):
        print("ERROR: Flexible done-by window should run from 06:00 to the next reachable 07:00, got {}".format(forecast))
        failed = 1
    if forecast.get("_requested_end_minutes") != 31 * 60:
        print("ERROR: Flexible done-by deadline should roll to tomorrow 07:00, got {}".format(forecast))
        failed = 1

    set_additional_load_test_clock(my_predbat, 30)
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("_requested_end_minutes") != 7 * 60:
        print("ERROR: Flexible done-by deadline should use today's 07:00 when the load fits, got {}".format(forecast))
        failed = 1

    set_additional_load_test_clock(my_predbat, 3 * 60)
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("_requested_end_minutes") != 31 * 60:
        print("ERROR: Flexible done-by deadline should roll when 5h cannot fit by today's 07:00, got {}".format(forecast))
        failed = 1
    return failed


def test_additional_load_flexible_explicit_overnight_window(my_predbat):
    """Test explicit overnight windows advance between real daily occurrences."""
    failed = 0
    configure_additional_load_test(my_predbat)
    load_item = {"start_time": "22:00", "end_time": "06:00"}
    cases = [
        (8 * 60 + 30, 22 * 60, 30 * 60),
        (23 * 60, 23 * 60, 30 * 60),
        (60, 60, 6 * 60),
        (5 * 60, 22 * 60, 30 * 60),
    ]
    for minutes_now, expected_start, expected_end in cases:
        start_minutes, end_minutes = my_predbat.get_additional_load_window(load_item, "flexible", 2.0, minutes_now)
        if (start_minutes, end_minutes) != (expected_start, expected_end):
            print("ERROR: Overnight window at minute {} expected {}-{} got {}-{}".format(minutes_now, expected_start, expected_end, start_minutes, end_minutes))
            failed = 1
    return failed


def test_additional_load_flexible_api_omitted_start_is_frozen(my_predbat):
    """Test API flexible forecasts without start_time keep their initial requested start."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 16 * 60 + 15)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=2.0&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()

    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    first_requested_start = forecast.get("requested_start", "")
    if "T16:15:00" not in first_requested_start:
        print("ERROR: Flexible API omitted start should stamp initial plan slot, got {}".format(forecast))
        failed = 1

    set_additional_load_test_clock(my_predbat, 17 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if forecast.get("requested_start", "") != first_requested_start:
        print("ERROR: Flexible API omitted start should not drift after refresh, got {}".format(forecast))
        failed = 1

    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.house_load_additional_forecast_overrides = {}
    return failed


def test_additional_load_flexible_yaml_omitted_start_rolls(my_predbat):
    """Test YAML flexible forecasts without start_time continue using the current plan slot."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 16 * 60)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "end_time": "07:00", "duration": 2.0, "energy": 1.2},
    ]

    _, forecasts = my_predbat.fetch_additional_load_forecast()
    first_requested_start = forecasts.get("dishwasher", {}).get("requested_start", "")
    set_additional_load_test_clock(my_predbat, 17 * 60)
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    second_requested_start = forecasts.get("dishwasher", {}).get("requested_start", "")

    if "T16:00:00" not in first_requested_start or "T17:00:00" not in second_requested_start:
        print("ERROR: Flexible YAML omitted start should roll with current time, got {} then {}".format(first_requested_start, second_requested_start))
        failed = 1
    return failed


def test_additional_load_flexible_prediction_metric_selection(my_predbat):
    """Test flexible additional load uses full prediction metric, not raw cost."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 16 * 60)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "end_time": "07:00", "duration": 2.0, "energy": 1.2},
    ]
    my_predbat.house_load_additional_forecast_adjust, my_predbat.house_load_additional_forecasts = my_predbat.fetch_additional_load_forecast()
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = my_predbat.forecast_minutes

    original_prediction = additional_load_module.Prediction
    original_compute_metric = my_predbat.compute_metric

    class FakePrediction:
        """Fake prediction makes raw cost prefer 00:00 while full metric prefers 01:00."""

        def __init__(self, base, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Store load step data."""
            self.load_step = load_step

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv10, end_record, series=True):
            """Return raw cost and encode the selected load start in soc."""
            cost = 1000.0
            first_load_minute = None
            for minute, load in self.load_step.items():
                if load > 0:
                    first_load_minute = my_predbat.minutes_now + minute if first_load_minute is None else min(first_load_minute, my_predbat.minutes_now + minute)
            if first_load_minute is not None:
                cost = abs(first_load_minute - 24 * 60)
            return (cost, 0, 0, 0, 0, first_load_minute or 0, 0, 0, 0, 0, 0, {}, [], [], False, False, False)

    def fake_compute_metric(end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
        """Score 01:00 as the best full metric even though raw cost prefers midnight."""
        return (abs(soc - 25 * 60), 0)

    try:
        additional_load_module.Prediction = FakePrediction
        my_predbat.compute_metric = fake_compute_metric
        selected, load_step, _, _selected_adjust, _selected_flexible = select_and_commit_flexible_loads(my_predbat)
    finally:
        additional_load_module.Prediction = original_prediction
        my_predbat.compute_metric = original_compute_metric

    if not selected:
        print("ERROR: Flexible prediction metric selection should select a slot")
        failed = 1
    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if "T01:00:00" not in forecast.get("suggested_start", "") or forecast.get("selection_reason") != "prediction_metric" or forecast.get("target_times"):
        print("ERROR: Flexible prediction metric should select 01:00, got {}".format(forecast))
        failed = 1
    if not load_step:
        print("ERROR: Flexible prediction metric should include selected load in returned plan step data")
        failed = 1
    return failed


def test_additional_load_flexible_prediction_uses_pv90_and_car_cancel(my_predbat):
    """Test candidate ranking uses PV90 and the active plan's car-cancellation context."""
    from unit_test import create_predbat

    failed = 0
    base = create_predbat()
    configure_additional_load_test(base)
    set_additional_load_test_clock(base, 10 * 60)
    base.forecast_minutes = 2 * 60
    base.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "11:30", "duration": 0.5, "energy": 0.3},
    ]
    base.house_load_additional_forecast_adjust, base.house_load_additional_forecasts = base.fetch_additional_load_forecast()
    base.charge_limit_best = []
    base.charge_window_best = []
    base.export_window_best = []
    base.export_limits_best = []
    base.end_record = base.forecast_minutes
    base.pv_metric90_weight = 0.15

    pv90_step = {0: 9.0}
    car_slots = [{"start": 10 * 60, "end": 10 * 60 + 30}]
    car_cancel = object()
    base.prediction = SimpleNamespace(pv_forecast_minute90_step=pv90_step, load_minutes_step90={}, car_charging_slots=car_slots, car_cancel=car_cancel)
    prediction_contexts = []
    metric_cost90 = []
    original_prediction = additional_load_module.Prediction
    original_compute_metric = base.compute_metric

    class FakePrediction:
        """Expose the PV90 candidate series and prediction context to deterministic scoring."""

        def __init__(self, base_arg, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Record the scenario arrays and active car context."""
            self.load_minutes_step90 = load_minutes_step90
            prediction_contexts.append((pv_forecast_minute90_step, car_charging_slots, car_cancel))

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, series=True):
            """Make PV90 prefer the candidate beginning 30 minutes from now."""
            cost = 0.0
            if pv_scenario == additional_load_module.PV_SCENARIO_PV90:
                starts = [minute for minute, value in self.load_minutes_step90.items() if value > 0]
                cost = abs(min(starts) - 30) if starts else 1000.0
            return (cost, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, {}, [], [], False, False, False)

    def fake_compute_metric(end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
        """Rank candidates solely by the PV90 cost and record that it was supplied."""
        metric_cost90.append(cost90)
        return (cost90, 0)

    try:
        additional_load_module.Prediction = FakePrediction
        base.compute_metric = fake_compute_metric
        selected, _, _, _selected_adjust, _selected_flexible = select_and_commit_flexible_loads(base)
    finally:
        additional_load_module.Prediction = original_prediction
        base.compute_metric = original_compute_metric

    forecast = base.house_load_additional_forecasts.get("dishwasher", {})
    if not selected or "T10:30:00" not in forecast.get("suggested_start", ""):
        print("ERROR: PV90 candidate metric should select 10:30, got {}".format(forecast))
        failed = 1
    if not metric_cost90 or any(cost90 is None for cost90 in metric_cost90):
        print("ERROR: Every flexible candidate metric should include PV90, got {}".format(metric_cost90))
        failed = 1
    if not prediction_contexts or any(context != (pv90_step, car_slots, car_cancel) for context in prediction_contexts):
        print("ERROR: Flexible candidates should retain PV90 and car-cancellation context, got {}".format(prediction_contexts))
        failed = 1
    return failed


def test_additional_load_flexible_candidate_energy_conserved(my_predbat):
    """Test flexible candidate scoring adds the configured energy exactly once."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "start_time": "10:15", "end_time": "11:00", "duration": 0.25, "energy": 0.15},
    ]

    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    candidate_adjust, _, total_energy = my_predbat.additional_load_candidate_profile(forecast, 10 * 60 + 15)
    load_step = my_predbat.add_additional_load_to_step_data({}, candidate_adjust)
    step_total = round(sum(load_step.values()), 4)

    if total_energy != 0.15 or step_total != 0.15:
        print("ERROR: Flexible candidate should add exactly 0.15kWh, got profile {} step {} data {}".format(total_energy, step_total, load_step))
        failed = 1

    my_predbat.plan_interval_minutes = 5
    my_predbat.args["plan_interval_minutes"] = 5
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "start_time": "10:15", "end_time": "15:00", "duration": 4.1, "energy": 5.0},
    ]
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    candidate_adjust, target_times, total_energy = my_predbat.additional_load_candidate_profile(forecast, 10 * 60 + 15)
    if len(target_times) != 50 or total_energy != 5.0 or round(sum(my_predbat.add_additional_load_to_step_data({}, candidate_adjust).values()), 4) != 5.0 or "T14:21:00" not in target_times[-1].get("end", ""):
        print("ERROR: Flexible 4.1h candidate should retain 50 slots through 14:21 and 5.0kWh, got slots {} energy {} last {}".format(len(target_times), total_energy, target_times[-1] if target_times else None))
        failed = 1
    return failed


def test_additional_load_flexible_max_hours_caps_search(my_predbat):
    """Test house_load_additional_flexible_max_hours bounds the deadline-less flexible candidate search."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 10 * 60)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.args["house_load_additional_flexible_max_hours"] = 2
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "duration": 0.5, "energy": 0.5},
    ]
    my_predbat.house_load_additional_forecast_adjust, my_predbat.house_load_additional_forecasts = my_predbat.fetch_additional_load_forecast()
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = my_predbat.forecast_minutes

    original_prediction = additional_load_module.Prediction
    original_compute_metric = my_predbat.compute_metric
    prediction_caches = []

    class FakePrediction:
        """Trivial prediction returning a constant cost for every candidate."""

        def __init__(self, base, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Record the shared kernel static cache."""
            prediction_caches.append(kernel_static_cache)

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv10, end_record, series=True):
            """Return a constant zero-cost prediction tuple."""
            return (0.0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, {}, [], [], False, False, False)

    def fake_compute_metric(*args, **kwargs):
        """Score every candidate identically."""
        return (0.0, 0)

    try:
        additional_load_module.Prediction = FakePrediction
        my_predbat.compute_metric = fake_compute_metric
        select_and_commit_flexible_loads(my_predbat)
    finally:
        additional_load_module.Prediction = original_prediction
        my_predbat.compute_metric = original_compute_metric
        my_predbat.args.pop("house_load_additional_flexible_max_hours", None)

    # now=10:00, duration=0.5h, plan_interval=30, cap=2h => latest_start = now + 120 - 30 => candidates at now, +30, +60, +90 = 4
    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if forecast.get("candidate_count") != 4:
        print("ERROR: flexible_max_hours=2 should bound the search to 4 candidates, got {}".format(forecast.get("candidate_count")))
        failed = 1
    if len(prediction_caches) != 5 or prediction_caches[0] is None or any(cache is not prediction_caches[0] for cache in prediction_caches):
        print("ERROR: Flexible candidate predictions should share one kernel static cache, got {}".format(prediction_caches))
        failed = 1
    return failed


def test_additional_load_flexible_scoring_covers_search_window(my_predbat):
    """Test every candidate is scored through the end of the flexible search window."""
    from unit_test import create_predbat

    failed = 0
    base = create_predbat()
    configure_additional_load_test(base)
    set_additional_load_test_clock(base, 10 * 60)
    base.forecast_minutes = 2 * 60
    base.end_record = 60
    base.pv_metric90_weight = 0.0
    base.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "12:00", "duration": 0.5, "energy": 0.3},
    ]
    base.house_load_additional_forecast_adjust, base.house_load_additional_forecasts = base.fetch_additional_load_forecast()
    base.charge_limit_best = []
    base.charge_window_best = []
    base.export_window_best = []
    base.export_limits_best = []
    end_records = []
    original_prediction = additional_load_module.Prediction
    original_compute_metric = base.compute_metric

    class FakePrediction:
        """Mirror the real record gate so an unscored candidate appears free."""

        def __init__(self, base_arg, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Store the nominal candidate load."""
            self.load_step = load_step

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv_scenario, end_record, series=True):
            """Return zero for a baseline or a load beginning outside the scored record."""
            end_records.append(end_record)
            starts = [minute for minute, value in self.load_step.items() if value > 0]
            cost = 0.0 if not starts or min(starts) >= end_record else abs(min(starts) - 30) + 1.0
            return (cost, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, {}, [], [], False, False, False)

    def fake_compute_metric(end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
        """Use the nominal fake cost as the candidate metric."""
        return (cost, 0)

    try:
        additional_load_module.Prediction = FakePrediction
        base.compute_metric = fake_compute_metric
        changed, _, _, _, _selected_flexible = select_and_commit_flexible_loads(base)
    finally:
        additional_load_module.Prediction = original_prediction
        base.compute_metric = original_compute_metric

    forecast = base.house_load_additional_forecasts.get("dishwasher", {})
    if not changed or "T10:30:00" not in forecast.get("suggested_start", ""):
        print("ERROR: Scoring the complete search window should select 10:30, got {}".format(forecast))
        failed = 1
    if not end_records or set(end_records) != {2 * 60}:
        print("ERROR: Every candidate should use a 120-minute scoring record, got {}".format(sorted(set(end_records))))
        failed = 1
    return failed


def test_additional_load_flexible_non_publishing_selection_is_pure(my_predbat):
    """Test a modelling-only selection returns its load without changing live forecast state."""
    from unit_test import create_predbat

    failed = 0
    base = create_predbat()
    configure_additional_load_test(base)
    set_additional_load_test_clock(base, 10 * 60)
    base.forecast_minutes = 2 * 60
    base.end_record = 2 * 60
    base.args["house_load_additional_forecast"] = []
    base.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=10:00&end_time=12:00&duration=0.5&energy=0.3")
    base.rebuild_additional_load_forecasts()
    base.charge_limit_best = []
    base.charge_window_best = []
    base.export_window_best = []
    base.export_limits_best = []
    selector_value = base.config_index["load_forecast_delta_api"]["value"]
    forecasts = copy.deepcopy(base.house_load_additional_forecasts)
    load_adjust = dict(base.house_load_additional_forecast_adjust)
    yaml_selections = copy.deepcopy(base.house_load_additional_flexible_selections)
    sensor_id = base.additional_load_entity_name("dishwasher")
    dashboard_value = copy.deepcopy(base.dashboard_values.get(sensor_id))
    original_prediction = additional_load_module.Prediction
    original_score = base.score_flexible_additional_load_prediction

    class FakePrediction:
        """Expose the candidate load to deterministic scoring."""

        def __init__(self, base_arg, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Store the nominal candidate load."""
            self.load_step = load_step

    def score(prediction, end_record=None):
        """Prefer the candidate beginning 30 minutes from now."""
        starts = [minute for minute, value in prediction.load_step.items() if value > 0]
        return abs(min(starts) - 30) if starts else 1000.0

    try:
        additional_load_module.Prediction = FakePrediction
        base.score_flexible_additional_load_prediction = score
        changed, _, _, selected_adjust, _selected_flexible = base.select_flexible_additional_loads({}, {}, {}, {})
    finally:
        additional_load_module.Prediction = original_prediction
        base.score_flexible_additional_load_prediction = original_score

    if not changed or not selected_adjust:
        print("ERROR: Modelling-only selection should return a changed load profile")
        failed = 1
    if base.config_index["load_forecast_delta_api"]["value"] != selector_value or base.house_load_additional_forecasts != forecasts or base.house_load_additional_forecast_adjust != load_adjust:
        print("ERROR: Modelling-only selection changed API or forecast state")
        failed = 1
    if base.house_load_additional_flexible_selections != yaml_selections or base.dashboard_values.get(sensor_id) != dashboard_value:
        print("ERROR: Modelling-only selection changed YAML cache or dashboard state")
        failed = 1
    return failed


def test_additional_load_flexible_selection_skips_fast_plan_cycle(my_predbat):
    """Test fast cycles skip selection and non-publishing replans select once without committing."""
    from unit_test import create_predbat

    failed = 0
    test_predbat = create_predbat()
    configure_additional_load_test(test_predbat)
    test_predbat.args["threads"] = 0
    test_predbat.calculate_best = True
    test_predbat.plan_last_updated_minutes = test_predbat.minutes_now
    selector_calls = []

    commit_calls = []

    def record_selector(load_step, load_step10, pv_step, pv_step10):
        """Record a flexible candidate search that kept its existing start."""
        selector_calls.append(True)
        return False, load_step, load_step10, {}, {"dishwasher": {}}

    test_predbat.select_flexible_additional_loads = record_selector
    test_predbat.apply_flexible_additional_loads = lambda selected: commit_calls.append(selected) or True
    recomputed = test_predbat.calculate_plan(recompute=False, publish=False)
    if recomputed or selector_calls:
        print("ERROR: Fast plan cycle should not recompute or select flexible loads, got recompute {} calls {}".format(recomputed, len(selector_calls)))
        failed = 1
    recomputed = test_predbat.calculate_plan(recompute=True, publish=False)
    if not recomputed or len(selector_calls) != 1 or commit_calls:
        print("ERROR: Non-publishing replan should select once and commit nothing, got recompute {} selections {} commits {}".format(recomputed, len(selector_calls), commit_calls))
        failed = 1
    return failed


def test_additional_load_flexible_followup_retains_better_plan(my_predbat):
    """Test flexible-load follow-up optimisation uses the normal plan-retention gate."""
    from unit_test import create_predbat

    failed = 0
    test_predbat = create_predbat()
    configure_additional_load_test(test_predbat)
    test_predbat.args["threads"] = 0
    test_predbat.calculate_best = True
    test_predbat.plan_valid = False
    test_predbat.metric_min_improvement_plan = 2.0
    optimise_calls = []
    metric_plans = []

    plan_a = ([5.0], [{"start": 700, "end": 730, "average": 5.0}], [{"start": 800, "end": 830, "average": 20.0}], [100.0])
    plan_b = ([6.0], [{"start": 710, "end": 740, "average": 5.0}], [{"start": 810, "end": 840, "average": 20.0}], [50.0])

    def copy_plan(plan):
        """Copy a four-part test plan including nested windows."""
        return (plan[0].copy(), [window.copy() for window in plan[1]], [window.copy() for window in plan[2]], plan[3].copy())

    def fake_run_prediction(*args, **kwargs):
        """Return a deterministic valid prediction result."""
        return (0.0,) * 11

    def fake_optimise(metric, metric_keep, debug_mode):
        """Install plan A first, then a slightly cheaper but less stable plan B."""
        optimise_calls.append(True)
        selected = plan_a if len(optimise_calls) == 1 else plan_b
        test_predbat.charge_limit_best, test_predbat.charge_window_best, test_predbat.export_window_best, test_predbat.export_limits_best = copy_plan(selected)
        return copy_plan(selected)

    def fake_select(load_step, load_step10, pv_step, pv_step10):
        """Simulate a changed flexible-load selection that requires a second optimisation."""
        test_predbat.house_load_additional_forecast_adjust = {900: 0.5}
        return True, load_step, load_step10, {900: 0.5}, {}

    def fake_run_prediction_metric(charge_limit, charge_window, export_window, export_limits, end_record=None):
        """Score plan B one unit better, below the configured replacement threshold."""
        metric_plans.append(copy_plan((charge_limit, charge_window, export_window, export_limits)))
        metric = 99.0 if charge_limit == plan_b[0] else 100.0
        return metric, 0.0, metric, 0.0, 0.0, 0.0, 0.0, 0.0

    test_predbat.run_prediction = fake_run_prediction
    test_predbat.optimise_best_windows_once = fake_optimise
    test_predbat.select_flexible_additional_loads = fake_select
    test_predbat.run_prediction_metric = fake_run_prediction_metric
    test_predbat.calculate_plan(recompute=True, publish=False)

    final_plan = (test_predbat.charge_limit_best, test_predbat.charge_window_best, test_predbat.export_window_best, test_predbat.export_limits_best)
    if len(optimise_calls) != 2:
        print("ERROR: Flexible selection should trigger exactly two optimisation passes, got {}".format(len(optimise_calls)))
        failed = 1
    if final_plan != plan_a or test_predbat.plan_preclip != plan_a:
        print("ERROR: Follow-up plan below the improvement threshold should restore plan A, got plan {} preclip {}".format(final_plan, test_predbat.plan_preclip))
        failed = 1
    if metric_plans != [plan_b, plan_a]:
        print("ERROR: Follow-up retention should compare pre-clip plan B against plan A, got {}".format(metric_plans))
        failed = 1
    return failed


def test_additional_load_optimisation_merges_export_steps(my_predbat):
    """Test shared optimisation merges export steps without changing its scoring snapshot."""
    from tests.test_export_floor import install_nominal_stub, setup, staircase, target
    from unit_test import create_predbat

    test_predbat = create_predbat()
    setup(test_predbat)
    staircase(test_predbat, [60, 40])
    test_predbat.calculate_best_export = True
    test_predbat.calculate_best_charge = False
    test_predbat.optimise_all_windows = lambda *args: None
    test_predbat.update_target_values = lambda: None
    test_predbat.prune_dead_plan_slots = lambda: None
    test_predbat.run_prediction = lambda *args, **kwargs: (0.0,) * 11
    test_predbat.clip_export_slots = lambda now, soc, windows, limits, count, step: (windows, limits)
    install_nominal_stub(test_predbat, lambda shape: 100.0)

    preclip = test_predbat.optimise_best_windows_once(100.0, 0.0, False)
    windows = test_predbat.export_window_best
    if len(windows) != 1 or (windows[0]["start"], windows[0]["end"]) != (1020, 1080) or test_predbat.export_limits_best != [target(40)]:
        print("ERROR: Shared optimisation should merge contiguous export steps, got {} {}".format(windows, test_predbat.export_limits_best))
        return 1
    if len(preclip[2]) != 2 or preclip[3] != [target(60), target(40)]:
        print("ERROR: Export merging should preserve the pre-clip scoring snapshot, got {}".format(preclip))
        return 1
    return 0


def test_additional_load_retention_honours_iog_tiebreak(my_predbat):
    """Test shared plan retention honours the cost-aware Intelligent dispatch tie-break."""
    from unit_test import create_predbat

    failed = 0
    test_predbat = create_predbat()
    test_predbat.metric_min_improvement_plan = 2.0
    test_predbat.reserve = 0.4
    test_predbat.end_record = 1440
    plan_prev = ([5.0], [{"start": 700, "end": 730}], [], [])
    plan_new = ([6.0], [{"start": 710, "end": 740}], [], [])

    def score_plan(charge_limit, charge_window, export_window, export_limits, end_record=None):
        """Give the new plan a near-tie score while varying its actual cost independently."""
        is_new = charge_limit == plan_new[0]
        metric = 99.0 if is_new else 100.0
        cost = candidate_cost if is_new else 100.0
        return metric, 0.0, cost, 0.0, 0.0, 0.0, 0.0, 0.0

    test_predbat.run_prediction_metric = score_plan
    for boosted, candidate_cost, adopt_new in [(False, 100.0, False), (True, 100.0, True), (True, 99.5, True), (True, 100.5, False)]:
        test_predbat.io_confirmed_tiebreak = boosted
        test_predbat.charge_limit_best = plan_new[0].copy()
        test_predbat.charge_window_best = [window.copy() for window in plan_new[1]]
        test_predbat.export_window_best = []
        test_predbat.export_limits_best = []

        retained = test_predbat.retain_best_plan(plan_prev, plan_prev, plan_new, False)
        final_plan = (test_predbat.charge_limit_best, test_predbat.charge_window_best, test_predbat.export_window_best, test_predbat.export_limits_best)
        expected = plan_new if adopt_new else plan_prev
        if retained != expected or final_plan != expected:
            print("ERROR: Plan retention with Intelligent boost {} and cost {} should adopt new {}, got {}".format(boosted, candidate_cost, adopt_new, final_plan))
            failed = 1
    return failed


def test_additional_load_flexible_unchanged_selection_not_marked_changed(my_predbat):
    """Test an unchanged flexible selection retains its chosen start and load-aware prediction."""
    failed = 0
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 16 * 60)
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "dishwasher", "mode": "flexible", "end_time": "07:00", "duration": 2.0, "energy": 1.2},
    ]
    my_predbat.house_load_additional_forecast_adjust, my_predbat.house_load_additional_forecasts = my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 25 * 60, "_selection_reason": "prediction_metric"}})
    my_predbat.charge_limit_best = []
    my_predbat.charge_window_best = []
    my_predbat.export_window_best = []
    my_predbat.export_limits_best = []
    my_predbat.end_record = my_predbat.forecast_minutes

    original_prediction = additional_load_module.Prediction
    original_compute_metric = my_predbat.compute_metric

    class FakePrediction:
        """Fake prediction scores the existing 01:00 selection as cheapest."""

        def __init__(self, base, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Store load step data."""
            self.load_step = load_step

        def run_prediction(self, charge_limit, charge_window, export_window, export_limits, pv10, end_record, series=True):
            """Return raw cost and encode the selected load start in soc."""
            first_load_minute = None
            for minute, load in self.load_step.items():
                if load > 0:
                    first_load_minute = my_predbat.minutes_now + minute if first_load_minute is None else min(first_load_minute, my_predbat.minutes_now + minute)
            metric = abs(first_load_minute - 25 * 60) if first_load_minute is not None else 1000.0
            return (metric, 0, 0, 0, 0, first_load_minute or 0, 0, 0, 0, 0, 0, {}, [], [], False, False, False)

    def fake_compute_metric(end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
        """Score the existing 01:00 selection as the best full metric."""
        return (abs(soc - 25 * 60), 0)

    try:
        additional_load_module.Prediction = FakePrediction
        my_predbat.compute_metric = fake_compute_metric
        selected, _, _, _selected_adjust, _selected_flexible = select_and_commit_flexible_loads(my_predbat)
    finally:
        additional_load_module.Prediction = original_prediction
        my_predbat.compute_metric = original_compute_metric

    if selected or "T01:00:00" not in my_predbat.house_load_additional_forecasts["dishwasher"]["suggested_start"]:
        print("ERROR: Unchanged flexible selection should retain its start without requesting a second optimisation")
        failed = 1
    return failed


def test_additional_load_bad_time_does_not_abort(my_predbat):
    """Test an unparseable start_time or end_time is warned about instead of raising out of the update cycle."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "bad_start", "start_time": "8pm", "duration": 1, "energy": 1.0},
        {"name": "bad_end", "start_time": "20:00", "end_time": "unknown", "energy": 1.0},
    ]
    try:
        load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    except TypeError as error:
        print("ERROR: A bad start_time/end_time should not raise: {}".format(error))
        return 1
    if forecasts.get("bad_start", {}).get("state") != "off" or any(minute < 1200 for minute in load_adjust):
        print("ERROR: A bad start_time should leave the load off, got {} / {}".format(forecasts.get("bad_start"), sorted(load_adjust)[:3]))
        failed = 1
    my_predbat.args["house_load_additional_forecast"] = []
    return failed


def test_additional_load_midnight_rollover(my_predbat):
    """Test a one-shot API load started before midnight keeps its absolute start and expiry after midnight rolls."""
    failed = 0
    configure_additional_load_test(my_predbat)
    base_midnight = my_predbat.midnight_utc
    my_predbat.args["house_load_additional_forecast"] = []
    set_additional_load_test_clock(my_predbat, 22 * 60 + 30)
    my_predbat.api_select("load_forecast_delta_api", "heater?duration=2&energy=2")
    my_predbat.rebuild_additional_load_forecasts()
    expires_at = my_predbat.house_load_additional_forecasts["heater"]["expires_at"]
    requested_start = my_predbat.house_load_additional_forecasts["heater"]["requested_start"]
    # The next update runs five minutes after midnight
    my_predbat.midnight_utc = base_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 5)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("heater", {})
    if forecast.get("expires_at") != expires_at or forecast.get("requested_start") != requested_start:
        print("ERROR: Midnight should not move the load: expiry {} -> {}, start {} -> {}".format(expires_at, forecast.get("expires_at"), requested_start, forecast.get("requested_start")))
        failed = 1
    if any(minute >= 60 for minute in my_predbat.house_load_additional_forecast_adjust):
        print("ERROR: After midnight only the 00:00-00:30 remainder should be planned, got {}".format(sorted(my_predbat.house_load_additional_forecast_adjust)[-1]))
        failed = 1
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 0, 0.5, "remainder after midnight")
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.midnight_utc = base_midnight
    set_additional_load_test_clock(my_predbat, 10 * 60)
    return failed


def test_additional_load_resend_moves_expiry(my_predbat):
    """Test re-sending an active command with a later window recomputes its expiry instead of keeping the old one."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=20:00&duration=2&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=21:00&duration=2&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    expected = my_predbat.additional_load_minutes_to_iso(23 * 60)
    if my_predbat.house_load_additional_forecasts.get("dishwasher", {}).get("expires_at") != expected:
        print("ERROR: Re-sent window should expire at {}, got {}".format(expected, my_predbat.house_load_additional_forecasts.get("dishwasher", {}).get("expires_at")))
        failed = 1
    set_additional_load_test_clock(my_predbat, 22 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 22 * 60 + 30, 0.3, "last hour of the moved window")
    my_predbat.api_select("load_forecast_delta_api", "off")
    set_additional_load_test_clock(my_predbat, 10 * 60)
    return failed


def test_additional_load_decimal_weighting(my_predbat):
    """Test literal weightings with decimals are used as given rather than looked up as an entity."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dryer", "start_time": "20:00", "duration": 1.5, "energy": 1.5, "weighting": "1.5|1|0.5"}]
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1200, 0.75), (1230, 0.5), (1260, 0.25)]:
        failed |= check_slot(load_adjust, minute, expected, "decimal weighting")
    my_predbat.args["house_load_additional_forecast"] = []
    return failed


def test_additional_load_end_time_and_duration(my_predbat):
    """Test end_time sets the window when duration is also given, and an API duration replaces a YAML end_time."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "cooking", "start_time": "18:00", "end_time": "19:00", "duration": 2, "energy": 2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if len(forecasts["cooking"]["target_times"]) != 2 or forecasts["cooking"]["total_energy"] != 2.0:
        print("ERROR: end_time should bound the slots and keep the full energy, got {}".format(forecasts["cooking"]["target_times"]))
        failed = 1
    failed |= check_slot(load_adjust, 1080, 1.0, "end_time window")
    failed |= check_slot(load_adjust, 1140, 0.0, "nothing after end_time")
    my_predbat.args["house_load_additional_forecast"] = [{"name": "cooking", "start_time": "18:00", "end_time": "19:00", "energy": 2}]
    my_predbat.api_select("load_forecast_delta_api", "cooking?duration=2")
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["cooking"]
    if len(forecast["target_times"]) != 4 or forecast["total_energy"] != 2.0:
        print("ERROR: An API duration should replace the YAML end_time, got {}".format(forecast["target_times"]))
        failed = 1
    if any(slot["start"] == slot["end"] for slot in forecast["target_times"]):
        print("ERROR: No zero-length target slots should be published")
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.args["house_load_additional_forecast"] = []
    return failed


def test_additional_load_event_thread_clock(my_predbat):
    """Test a command selected on the event thread is anchored from now_utc, not the clock calculate_yesterday() rewrites."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    real_midnight = my_predbat.midnight_utc
    # What another thread sees while calculate_yesterday() runs
    my_predbat.midnight_utc = real_midnight - timedelta(days=1)
    my_predbat.minutes_now = 0
    my_predbat.api_select("load_forecast_delta_api", "heating?duration=2&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.midnight_utc = real_midnight
    set_additional_load_test_clock(my_predbat, 10 * 60)
    expected = (real_midnight + timedelta(minutes=10 * 60)).isoformat()
    if my_predbat.house_load_additional_forecasts.get("heating", {}).get("requested_start") != expected:
        print("ERROR: Omitted start should freeze at today's slot {}, got {}".format(expected, my_predbat.house_load_additional_forecasts.get("heating", {}).get("requested_start")))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    return failed


def test_additional_load_window_crosses_midnight(my_predbat):
    """Test a window with an explicit start that crosses midnight keeps its running part after midnight."""
    failed = 0
    configure_additional_load_test(my_predbat)
    base_midnight = my_predbat.midnight_utc
    # Daily YAML entry, 23:00-01:00, 0.5kWh per 30-minute slot
    my_predbat.args["house_load_additional_forecast"] = [{"name": "night", "start_time": "23:00", "end_time": "01:00", "energy": 2}]
    set_additional_load_test_clock(my_predbat, 23 * 60 + 30)
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1410, 0.5), (1440, 0.5), (1470, 0.5)]:
        failed |= check_slot(load_adjust, minute, expected, "YAML before midnight")
    my_predbat.midnight_utc = base_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 30)
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 30, 0.5, "YAML running remainder after midnight")
    failed |= check_slot(load_adjust, 1380, 0.5, "YAML repeats daily, so tonight's run is planned too")
    my_predbat.args["house_load_additional_forecast"] = []

    # One-shot API load with an explicit start, sent before midnight
    my_predbat.midnight_utc = base_midnight
    set_additional_load_test_clock(my_predbat, 22 * 60)
    my_predbat.api_select("load_forecast_delta_api", "heater?start_time=23:00&duration=2&energy=2")
    my_predbat.rebuild_additional_load_forecasts()
    expires_at = my_predbat.house_load_additional_forecasts["heater"]["expires_at"]
    my_predbat.midnight_utc = base_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 30)
    my_predbat.rebuild_additional_load_forecasts()
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 30, 0.5, "API running remainder after midnight")
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 1380, 0.0, "API not re-planned for tonight")
    if my_predbat.house_load_additional_forecasts.get("heater", {}).get("expires_at") != expires_at:
        print("ERROR: API expiry should stay at {}, got {}".format(expires_at, my_predbat.house_load_additional_forecasts.get("heater", {}).get("expires_at")))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.midnight_utc = base_midnight
    set_additional_load_test_clock(my_predbat, 10 * 60)
    return failed


def test_additional_load_bracket_removal_by_name(my_predbat):
    """Test removing a command with brackets and the string the automation sent clears it, metadata appended or not."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    command = "dishwasher?start_time=20:00&duration=2.0&energy=1.2"
    my_predbat.api_select("load_forecast_delta_api", command)
    my_predbat.api_select("load_forecast_delta_api", "dryer?start_time=21:00&duration=1&energy=0.5")
    my_predbat.rebuild_additional_load_forecasts()
    if "_requested_start=" not in ",".join(my_predbat.api_select_update("load_forecast_delta_api")):
        print("ERROR: Test setup expects the anchored start appended to the stored command")
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "[{}]".format(command))
    my_predbat.rebuild_additional_load_forecasts()
    remaining = {my_predbat.additional_load_command_name(value) for value in my_predbat.api_select_update("load_forecast_delta_api")}
    if remaining != {"dryer"} or "dishwasher" in my_predbat.house_load_additional_forecasts:
        print("ERROR: Bracket removal should clear only dishwasher, remaining {}".format(remaining))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    return failed


def test_additional_load_negative_energy_is_off(my_predbat):
    """Test a negative energy is reported and left off, rather than published as an active load the plan ignores."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "negative", "start_time": "20:00", "duration": 1, "energy": -1},
        {"name": "negative_slot", "start_time": "21:00", "duration": 1, "slot_energy": -0.5},
    ]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for name in ["negative", "negative_slot"]:
        if forecasts.get(name, {}).get("state") != "off" or forecasts.get(name, {}).get("target_times"):
            print("ERROR: Negative energy load {} should be off, got {}".format(name, forecasts.get(name)))
            failed = 1
    if load_adjust:
        print("ERROR: Negative energy should not adjust the plan")
        failed = 1
    my_predbat.args["house_load_additional_forecast"] = []
    return failed


def test_additional_load_bool_parsing(my_predbat):
    """Test '1'/'0' enable a load, while the shared get_arg boolean parsing keeps its original truthy list."""
    failed = 0
    if my_predbat.get_additional_load_bool({"enabled": "1"}, "enabled") is not True or my_predbat.get_additional_load_bool({"enabled": "0"}, "enabled") is not False:
        print("ERROR: Additional loads should accept enabled=1 / enabled=0")
        failed = 1
    if my_predbat.get_arg_bool("1") is not False or my_predbat.get_arg_bool("on") is not True:
        print("ERROR: get_arg_bool should not treat '1' as true for every boolean arg")
        failed = 1
    return failed


def test_additional_load_resend_keeps_frozen_start(my_predbat):
    """Test re-sending an active command without a start_time keeps its first start, and only one command is stored."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "heating?duration=2&energy=1.2")
    set_additional_load_test_clock(my_predbat, 11 * 60)
    my_predbat.api_select("load_forecast_delta_api", "heating?duration=3&energy=1.8")
    my_predbat.rebuild_additional_load_forecasts()
    stored = my_predbat.api_select_update("load_forecast_delta_api")
    forecast = my_predbat.house_load_additional_forecasts.get("heating", {})
    expected_start = my_predbat.additional_load_minutes_to_iso(10 * 60)
    if len(stored) != 1 or "duration=3" not in stored[0]:
        print("ERROR: A re-sent command should replace the stored one, got {}".format(stored))
        failed = 1
    if forecast.get("requested_start") != expected_start or forecast.get("expires_at") != my_predbat.additional_load_minutes_to_iso(13 * 60):
        print("ERROR: Re-sent without start_time should keep the 10:00 start and run 3h, got {} to {}".format(forecast.get("requested_start"), forecast.get("expires_at")))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    set_additional_load_test_clock(my_predbat, 10 * 60)
    return failed


def test_additional_load_legacy_command_is_anchored(my_predbat):
    """Test a command stored without a _requested_start (by an earlier version) is anchored once by the update cycle."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.config_index["load_forecast_delta_api"]["value"] = "+heating?duration=1&energy=0.5"
    my_predbat.rebuild_additional_load_forecasts()
    stored = my_predbat.api_select_update("load_forecast_delta_api")
    if len(stored) != 1 or "_requested_start=" + my_predbat.additional_load_minutes_to_stamp(10 * 60) not in stored[0]:
        print("ERROR: A stored command without a start should be anchored at the current slot, got {}".format(stored))
        failed = 1
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 10 * 60, 0.25, "anchored legacy command")
    my_predbat.api_select("load_forecast_delta_api", "off")
    return failed


def test_additional_load_bad_command_rejected(my_predbat):
    """Test a command without arguments or a name is warned about and not stored."""
    failed = 0
    configure_additional_load_test(my_predbat)
    for command in ["heating", "?duration=1&energy=1"]:
        my_predbat.api_select("load_forecast_delta_api", command)
        if my_predbat.api_select_update("load_forecast_delta_api"):
            print("ERROR: Bad command {} should not be stored".format(command))
            failed = 1
    return failed


def test_additional_load_yaml_repeats_daily(my_predbat):
    """Test a YAML load is planned on every day the plan covers, not just the next occurrence."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.forecast_minutes = 48 * 60
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    for minute in [20 * 60, 44 * 60]:
        failed |= check_slot(load_adjust, minute, 0.3, "daily repeat at 10:00")
    if forecast.get("slots") != 8 or forecast.get("total_energy") != 2.4 or forecast.get("requested_start") != my_predbat.additional_load_minutes_to_iso(20 * 60):
        print("ERROR: Two days of a daily load should give 8 slots and 2.4kWh from tonight, got {} slots {}kWh from {}".format(forecast.get("slots"), forecast.get("total_energy"), forecast.get("requested_start")))
        failed = 1
    my_predbat.house_load_additional_forecasts = forecasts
    text = my_predbat.get_additional_load_text()
    if "dishwasher from 20:00 to 22:00 using 1.20 kWh is planned" not in text:
        print("ERROR: The text plan should describe the next run only, got {}".format(text))
        failed = 1
    # After tonight's run the plan reaches 22:30 two days on, so tomorrow's and the next day's runs are planned
    set_additional_load_test_clock(my_predbat, 22 * 60 + 30)
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    failed |= check_slot(load_adjust, 20 * 60, 0.0, "tonight's run has ended")
    failed |= check_slot(load_adjust, 44 * 60, 0.3, "tomorrow's run")
    failed |= check_slot(load_adjust, 68 * 60, 0.3, "the next day's run")
    if any(minute >= 22 * 60 + 30 + 48 * 60 for minute in load_adjust):
        print("ERROR: Nothing should be planned beyond the 48-hour horizon")
        failed = 1
    my_predbat.house_load_additional_forecasts = {}
    set_additional_load_test_clock(my_predbat, 10 * 60)
    my_predbat.forecast_minutes = 24 * 60
    return failed


def test_additional_load_weighting_list(my_predbat):
    """Test a weighting written as a YAML list is the same as the comma-separated string."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "heating", "start_time": "20:00", "duration": 2.0, "slot_energy": 0.5, "weighting": [2, 2, "*"]}]
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1200, 1.0), (1230, 1.0), (1260, 0.5), (1290, 0.5)]:
        failed |= check_slot(load_adjust, minute, expected, "list weighting")
    return failed


def test_additional_load_case_variant_resend(my_predbat):
    """Test re-sending a load under a name differing only in case replaces it rather than being ignored."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "Dishwasher?start_time=20:00&duration=2&energy=1.2")
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=21:00&duration=1&energy=3")
    stored = my_predbat.api_select_update("load_forecast_delta_api")
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if len(stored) != 1 or not stored[0].startswith("dishwasher?"):
        print("ERROR: The case-variant re-send should replace the stored command, got {}".format(stored))
        failed = 1
    if set(forecasts) != {"dishwasher"}:
        print("ERROR: Only the re-sent load should be forecast, got {}".format(sorted(forecasts)))
        failed = 1
    failed |= check_slot(load_adjust, 20 * 60, 0.0, "old window dropped")
    failed |= check_slot(load_adjust, 21 * 60, 1.5, "new window planned")
    my_predbat.api_select("load_forecast_delta_api", "off")
    return failed


def test_additional_load_keeps_elapsed_today(my_predbat):
    """Test today's elapsed named-load minutes are kept for the day totals, including after a one-shot load expires."""
    failed = 0
    configure_additional_load_test(my_predbat)
    base_midnight = my_predbat.midnight_utc
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "heater?duration=1&energy=1")
    my_predbat.rebuild_additional_load_forecasts()
    set_additional_load_test_clock(my_predbat, 10 * 60 + 30)
    my_predbat.rebuild_additional_load_forecasts()
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 10 * 60, 0.5, "elapsed slot kept")
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 10 * 60 + 30, 0.5, "running slot")
    set_additional_load_test_clock(my_predbat, 11 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    if "heater" in my_predbat.house_load_additional_forecasts or my_predbat.api_select_update("load_forecast_delta_api"):
        print("ERROR: The load should have expired at 11:00")
        failed = 1
    for minute in [10 * 60, 10 * 60 + 30]:
        failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, minute, 0.5, "expired load kept for today")
    # The next day starts afresh
    my_predbat.midnight_utc = base_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 11 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecast_adjust:
        print("ERROR: Yesterday's loads should be dropped at midnight, got {}".format(my_predbat.house_load_additional_forecast_adjust))
        failed = 1
    my_predbat.midnight_utc = base_midnight
    set_additional_load_test_clock(my_predbat, 10 * 60)
    return failed


def test_additional_load_textual_plan_summary(my_predbat):
    """Test textual plan includes confirmed and suggested additional load forecasts only."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.house_load_additional_forecasts = {
        "dishwasher": {
            "enabled": True,
            "total_energy": 1.2,
            "target_times": [
                {"start": "2026-05-07T10:00:00+02:00", "end": "2026-05-07T10:30:00+02:00", "energy": 0.6},
                {"start": "2026-05-07T10:30:00+02:00", "end": "2026-05-07T11:00:00+02:00", "energy": 0.6},
            ],
        },
        "washer": {
            "enabled": True,
            "mode": "flexible",
            "energy": 0.7,
            "slot_energy": 0.0,
            "duration": 5.0,
            "plan_interval_minutes": 15,
            "target_times": [],
            "total_energy": 0.0,
            "suggested_start": "2026-05-07T20:15:00+02:00",
            "suggested_end": "2026-05-08T01:15:00+02:00",
        },
        "dryer": {
            "enabled": True,
            "mode": "flexible",
            "energy": 0.9,
            "slot_energy": 0.0,
            "duration": 3.0,
            "plan_interval_minutes": 15,
            "selection_locked": True,
            "target_times": [
                {"start": "2026-05-07T21:15:00+02:00", "end": "2026-05-07T21:30:00+02:00", "energy": 0.075},
                {"start": "2026-05-07T21:30:00+02:00", "end": "2026-05-08T00:00:00+02:00", "energy": 0.825},
            ],
            "total_energy": 0.825,
            "suggested_start": "2026-05-07T21:00:00+02:00",
            "suggested_end": "2026-05-08T00:00:00+02:00",
        },
        "heater": {
            "enabled": True,
            "mode": "flexible",
            "energy": 0.0,
            "slot_energy": 0.1,
            "duration": 4.1,
            "plan_interval_minutes": 5,
            "target_times": [],
            "total_energy": 0.0,
            "suggested_start": "2026-05-07T12:00:00+02:00",
            "suggested_end": "2026-05-07T16:06:00+02:00",
        },
        "pending": {"enabled": True, "total_energy": 1.0, "target_times": []},
    }

    text = my_predbat.get_additional_load_text()
    if "dishwasher from 10:00 to 11:00 using 1.20 kWh is planned" not in text:
        print("ERROR: Textual plan should include planned dishwasher load, got {}".format(text))
        failed = 1
    if "washer is suggested from 20:15 to 01:15 using 0.70 kWh" not in text:
        print("ERROR: Textual plan should include suggested washer load, got {}".format(text))
        failed = 1
    if "dryer is running from 21:00 to 00:00 using 0.90 kWh" not in text:
        print("ERROR: Textual plan should include running dryer load, got {}".format(text))
        failed = 1
    if "heater is suggested from 12:00 to 16:06 using 5.00 kWh" not in text:
        print("ERROR: Textual plan should retain the rounded heater duration, got {}".format(text))
        failed = 1
    if "pending" in text:
        print("ERROR: Textual plan should not include pending load, got {}".format(text))
        failed = 1
    my_predbat.house_load_additional_forecasts = {}
    return failed


def test_additional_load_fixed_metadata(my_predbat):
    """Test fixed API anchors survive refreshes and unknown scheduling modes are rejected."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "heating?duration=2&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    first = my_predbat.house_load_additional_forecasts["heating"]["requested_start"]
    stored = my_predbat.api_select_update("load_forecast_delta_api")[0]
    set_additional_load_test_clock(my_predbat, 630)
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecasts["heating"]["requested_start"] != first or "_requested_start=" not in stored:
        print("ERROR: Omitted fixed API start should remain frozen across refresh/restart")
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.args["house_load_additional_forecast"] = [{"name": "unsupported", "mode": "unknown", "start_time": "20:00", "duration": 1, "energy": 1}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust or forecasts:
        print("ERROR: Unknown scheduling modes should be rejected")
        failed = 1
    return failed


def test_additional_load_api_rejects_naive_timestamp(my_predbat):
    """Test API schedule metadata rejects timestamps without a timezone."""
    failed = 0
    configure_additional_load_test(my_predbat)
    recent_start = my_predbat.now_utc - timedelta(hours=1)
    naive_start = recent_start.replace(tzinfo=None)

    if my_predbat.additional_load_stamp_to_minutes(naive_start.isoformat()) is not None:
        print("ERROR: Naive API metadata timestamp should be rejected")
        failed = 1
    return failed


def test_additional_load_numeric_and_blank_weighting(my_predbat):
    """Test numeric and blank weighting values parse to per-slot multipliers."""
    failed = 0
    if my_predbat.parse_additional_load_weighting(2, 3) != [2.0, 2.0, 2.0]:
        print("ERROR: numeric weighting should expand to one float per period")
        failed = 1
    if my_predbat.parse_additional_load_weighting("   ", 2) != [1.0, 1.0]:
        print("ERROR: blank weighting should expand to unity multipliers")
        failed = 1
    return failed


def test_additional_load_api_start_day(my_predbat):
    """Test an API start_time with a weekday ("Mon 13:00") is planned on that day, and is refused on a daily YAML entry."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.forecast_minutes = 48 * 60
    my_predbat.args["house_load_additional_forecast"] = []
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    today = my_predbat.midnight_utc.weekday()
    tomorrow_name = day_names[(today + 1) % 7]
    today_name = day_names[today]
    yesterday_name = day_names[(today - 1) % 7]

    # Tomorrow, given in lower case: planned tomorrow 13:00-15:00 and not today
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time={} 13:00&duration=2&energy=1.2".format(tomorrow_name.lower()))
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("dishwasher", {})
    if forecast.get("state") != "on" or forecast.get("slots") != 4 or forecast.get("requested_start") != my_predbat.additional_load_minutes_to_iso(24 * 60 + 13 * 60):
        print("ERROR: {} 13:00 should plan tomorrow 13:00 over 4 slots, got {}".format(tomorrow_name, forecast))
        failed = 1
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 24 * 60 + 13 * 60, 0.3, "tomorrow's first slot")
    failed |= check_slot(my_predbat.house_load_additional_forecast_adjust, 13 * 60, 0.0, "today at the same time")
    my_predbat.api_select("load_forecast_delta_api", "off")

    # A flexible request uses the weekday as its absolute earliest start and anchors the matching done-by time.
    my_predbat.api_select("load_forecast_delta_api", "washer?mode=flexible&start_time={} 13:00&end_time=16:00&duration=2&energy=1.2".format(tomorrow_name))
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("washer", {})
    expected_start = my_predbat.additional_load_minutes_to_iso(24 * 60 + 13 * 60)
    expected_end = my_predbat.additional_load_minutes_to_iso(24 * 60 + 16 * 60)
    if forecast.get("requested_start") != expected_start or forecast.get("requested_end") != expected_end or forecast.get("selection_reason") != "pending_prediction_metric" or not my_predbat.has_additional_load_api_command("washer"):
        print("ERROR: Flexible {} 13:00-16:00 should keep its weekday window, got {}".format(tomorrow_name, forecast))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")

    # Today's name, later today: today
    my_predbat.api_select("load_forecast_delta_api", "dryer?start_time={} 20:00&duration=1&energy=1".format(today_name))
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecasts.get("dryer", {}).get("requested_start") != my_predbat.additional_load_minutes_to_iso(20 * 60):
        print("ERROR: {} 20:00 sent at 10:00 the same day should plan today, got {}".format(today_name, my_predbat.house_load_additional_forecasts.get("dryer")))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")

    # Today's name, window already over: the same day next week, kept (not expired) but outside the plan
    my_predbat.api_select("load_forecast_delta_api", "oven?start_time={} 08:00&duration=1&energy=1".format(today_name))
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("oven", {})
    if forecast.get("requested_start") != my_predbat.additional_load_minutes_to_iso(7 * 24 * 60 + 8 * 60) or forecast.get("state") != "off" or not my_predbat.has_additional_load_api_command("oven"):
        print("ERROR: {} 08:00 sent at 10:00 the same day should wait for next week, got {}".format(today_name, forecast))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")

    # Yesterday's name, window crossing midnight and still running at 00:30: the running window
    set_additional_load_test_clock(my_predbat, 30)
    my_predbat.api_select("load_forecast_delta_api", "heater?start_time={} 23:00&end_time=01:00&energy=2".format(yesterday_name))
    my_predbat.rebuild_additional_load_forecasts()
    if my_predbat.house_load_additional_forecasts.get("heater", {}).get("requested_start") != my_predbat.additional_load_minutes_to_iso(-60):
        print("ERROR: {} 23:00-01:00 seen at 00:30 should be the running window, got {}".format(yesterday_name, my_predbat.house_load_additional_forecasts.get("heater")))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    set_additional_load_test_clock(my_predbat, 10 * 60)

    # A daily YAML entry cannot take a day: it stays off
    my_predbat.args["house_load_additional_forecast"] = [{"name": "kettle", "start_time": "{} 13:00".format(tomorrow_name), "duration": 1, "energy": 1.0}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if forecasts.get("kettle", {}).get("state") != "off" or load_adjust:
        print("ERROR: A YAML start_time with a day should leave the load off, got {}".format(forecasts.get("kettle")))
        failed = 1

    # An API command without a start_time does not inherit the YAML entry's day: it is not pinned to that day, and
    # like the YAML entry itself it stays off
    my_predbat.api_select("load_forecast_delta_api", "kettle?enabled=true")
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts.get("kettle", {})
    if forecast.get("requested_start") == my_predbat.additional_load_minutes_to_iso(24 * 60 + 13 * 60) or forecast.get("state") != "off" or forecast.get("target_times"):
        print("ERROR: An API command inheriting a YAML start_time with a day should not be planned on that day, got {}".format(forecast))
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.forecast_minutes = 24 * 60
    return failed


def test_flexible_start_only_keeps_earliest_start(my_predbat):
    """A start-only YAML/API window respects today's earliest start and the remaining forecast horizon."""
    configure_additional_load_test(my_predbat)
    set_additional_load_test_clock(my_predbat, 8 * 60)
    my_predbat.forecast_minutes = 48 * 60
    item = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "duration": 2.0, "energy": 1.2}
    my_predbat.args["house_load_additional_forecast"] = [item]
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts["dishwasher"]
    assert forecast["_requested_start_minutes"] == 10 * 60, forecast
    assert forecast["_requested_end_minutes"] == 56 * 60, forecast
    assert my_predbat.get_additional_load_window(item, "flexible", 2.0, 12 * 60) == (12 * 60, 60 * 60)

    my_predbat.args["house_load_additional_forecast"] = []
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=10:00&duration=2&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    requested = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert requested["_requested_start_minutes"] == 10 * 60
    assert requested["_requested_end_minutes"] == 56 * 60
    set_additional_load_test_clock(my_predbat, 9 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    assert my_predbat.house_load_additional_forecasts["dishwasher"]["requested_end"] == requested["requested_end"]
    my_predbat.api_select("load_forecast_delta_api", "off")
    return 0


def test_flexible_partial_api_override_preserves_window_fields(my_predbat):
    """Flexible duration and deadline are independent when an API command overrides a YAML profile."""
    configure_additional_load_test(my_predbat)
    profile = {"name": "dishwasher", "mode": "flexible", "duration": 2.0, "end_time": "07:00", "energy": 1.2}
    deadline = my_predbat.additional_load_merge(profile, {"end_time": "08:00"})
    duration = my_predbat.additional_load_merge(profile, {"duration": "3"})
    assert deadline["duration"] == 2.0 and deadline["end_time"] == "08:00", deadline
    assert duration["duration"] == "3" and duration["end_time"] == "07:00", duration

    fixed = my_predbat.additional_load_merge(dict(profile, mode="fixed"), {"duration": "3"})
    assert "end_time" not in fixed, fixed
    return 0


def test_flexible_zero_energy_is_not_searched(my_predbat):
    """Disabled-energy flexible profiles never launch candidate predictions or a second optimisation."""
    for item in (
        {"energy": 0},
        {"energy": -1},
        {"slot_energy": 0},
        {"slot_energy": -1},
    ):
        configure_additional_load_test(my_predbat)
        my_predbat.args["house_load_additional_forecast"] = [{"name": "idle", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 1.0, **item}]
        my_predbat.rebuild_additional_load_forecasts()
        original_score = my_predbat.score_flexible_additional_load_prediction
        my_predbat.score_flexible_additional_load_prediction = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("zero-energy profile was scored"))
        try:
            changed, nominal, downside, adjustment, selected = my_predbat.select_flexible_additional_loads({}, {}, {}, {})
        finally:
            my_predbat.score_flexible_additional_load_prediction = original_score
        assert not changed and nominal == {} and downside == {} and adjustment == {} and selected == {}, (item, my_predbat.house_load_additional_forecasts)
    return 0


def test_flexible_api_expires_at_exact_run_end(my_predbat):
    """A non-slot-aligned API run expires at its exact end, not the next plan boundary."""
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = []
    set_additional_load_test_clock(my_predbat, 10 * 60)
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=10:00&end_time=12:00&duration=1.1&energy=1.2")
    my_predbat.rebuild_additional_load_forecasts()
    my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 10 * 60}})
    set_additional_load_test_clock(my_predbat, 11 * 60 + 10)
    my_predbat.rebuild_additional_load_forecasts()
    assert not my_predbat.house_load_additional_forecasts and not my_predbat.additional_load_api_commands(), (my_predbat.house_load_additional_forecasts, my_predbat.additional_load_api_commands())
    return 0


def test_additional_load_timestamps_follow_dst_wall_clock(my_predbat):
    """Published and stored timestamps preserve configured wall times across DST changes."""
    import pytz

    configure_additional_load_test(my_predbat)
    london = pytz.timezone("Europe/London")
    my_predbat.local_tz = london
    my_predbat.now_utc = london.localize(datetime(2026, 3, 29, 0, 30))
    spring = datetime.fromisoformat(my_predbat.additional_load_minutes_to_iso(6 * 60))
    assert spring.hour == 6 and spring.utcoffset() == timedelta(hours=1), spring
    assert my_predbat.additional_load_stamp_to_minutes(my_predbat.additional_load_minutes_to_stamp(6 * 60)) == 6 * 60

    my_predbat.now_utc = london.localize(datetime(2026, 10, 25, 0, 30), is_dst=True)
    autumn = datetime.fromisoformat(my_predbat.additional_load_minutes_to_iso(90))
    assert autumn.hour == 1 and autumn.utcoffset() == timedelta(hours=1), autumn
    assert my_predbat.additional_load_stamp_to_minutes(my_predbat.additional_load_minutes_to_stamp(90)) == 90
    return 0


def test_stale_flexible_api_proposal_is_not_committed(my_predbat):
    """A delete-and-resend during optimisation prevents the old scored API proposal being applied."""
    configure_additional_load_test(my_predbat)
    old_value = "+dishwasher?mode=flexible&_requested_start=1"
    new_value = "+dishwasher?mode=flexible&_requested_start=2"
    my_predbat.config_index["load_forecast_delta_api"]["value"] = new_value
    selected = {
        "dishwasher": {
            "_requested_start_minutes": 600,
            "_requested_end_minutes": 900,
            "_selected_start_minutes": 660,
            "_expires_minutes": 720,
            "_expected_api_value": old_value,
        }
    }
    assert my_predbat.apply_flexible_additional_loads(selected) is False
    assert my_predbat.config_index["load_forecast_delta_api"]["value"] == new_value
    return 0


def test_flexible_selection_survives_fast_cycles(my_predbat):
    """Future YAML and API suggestions remain in the sensor and all three prediction scenarios on a fast cycle."""
    from unit_test import create_predbat

    for source in ("yaml", "api"):
        base = create_predbat()
        configure_additional_load_test(base)
        base.forecast_minutes = 240
        base.end_record = 240
        base.calculate_best = True
        base.prediction_kernel_enable = True
        fixed = {"name": "cooking", "start_time": "11:00", "duration": 1.0, "energy": 0.3}
        flexible = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "14:00", "duration": 1.0, "energy": 0.6}
        base.args["house_load_additional_forecast"] = [fixed, flexible] if source == "yaml" else [fixed]
        if source == "api":
            base.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=10:00&end_time=14:00&duration=1&energy=0.6")
        set_additional_load_test_clock(base, 605)
        base.rebuild_additional_load_forecasts()
        base.calculate_plan(recompute=False, publish=False)
        baseline = [sum(getattr(base, key).values()) for key in ("load_minutes_step", "load_minutes_step10", "load_minutes_step90")]
        if source == "api":
            base.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": base.additional_load_minutes_to_stamp(720), "_expires_at": base.additional_load_minutes_to_stamp(780)})
        adjust, forecasts = base.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 12 * 60}})
        base.house_load_additional_forecasts = forecasts
        base.house_load_additional_forecast_adjust = base.additional_load_keep_elapsed(adjust)

        for _ in range(2):
            base.rebuild_additional_load_forecasts()
            forecast = base.house_load_additional_forecasts["dishwasher"]
            assert forecast["suggested_start"] and "T12:00:00" in forecast["suggested_start"], (source, forecast)
            assert forecast["selection_reason"] == "prediction_metric" and not forecast["selection_locked"]
            assert forecast["state"] == "off" and not forecast["target_times"]
            assert "_selected_adjust" not in base.dashboard_values[forecast["entity_id"]]["attributes"]
            base.calculate_plan(recompute=False, publish=False)
            for key, original in zip(("load_minutes_step", "load_minutes_step10", "load_minutes_step90"), baseline):
                assert abs(sum(getattr(base, key).values()) - original - 0.6) < 0.0001, (source, key)
    return 0


def test_flexible_yaml_running_selection_keeps_energy(my_predbat):
    """A YAML selection runs once per window occurrence and keeps its energy across midnight."""
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 2.0, "energy": 1.2}]
    adjust, forecasts = my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 600}})
    my_predbat.house_load_additional_forecasts = forecasts
    my_predbat.house_load_additional_forecast_adjust = my_predbat.additional_load_keep_elapsed(adjust)
    original_start = forecasts["dishwasher"]["suggested_start"]
    for minute in (605, 630, 660, 690):
        set_additional_load_test_clock(my_predbat, minute)
        my_predbat.rebuild_additional_load_forecasts()
        forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
        assert forecast["selection_locked"] and forecast["suggested_start"] == original_start, forecast
        assert abs(sum(my_predbat.house_load_additional_forecast_adjust.values()) / 30 - 1.2) < 0.0001
        assert select_and_commit_flexible_loads(my_predbat)[0] is False
    set_additional_load_test_clock(my_predbat, 720)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert my_predbat.house_load_additional_flexible_selections
    assert forecast["selection_reason"] == "completed_window" and forecast["suggested_start"] is None, forecast
    assert not any(minute >= 720 for minute in my_predbat.house_load_additional_forecast_adjust)
    assert select_and_commit_flexible_loads(my_predbat)[0] is False
    set_additional_load_test_clock(my_predbat, 1080)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert not my_predbat.house_load_additional_flexible_selections
    assert forecast["selection_reason"] == "pending_prediction_metric", forecast

    configure_additional_load_test(my_predbat)
    original_midnight = my_predbat.midnight_utc
    set_additional_load_test_clock(my_predbat, 22 * 60)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "night", "mode": "flexible", "start_time": "22:00", "end_time": "07:00", "duration": 4.0, "energy": 2.0}]
    adjust, forecasts = my_predbat.fetch_additional_load_forecast(selected_flexible={"night": {"_selected_start_minutes": 22 * 60}})
    my_predbat.house_load_additional_forecasts = forecasts
    my_predbat.house_load_additional_forecast_adjust = my_predbat.additional_load_keep_elapsed(adjust)
    original_start = forecasts["night"]["suggested_start"]
    my_predbat.midnight_utc = original_midnight + timedelta(days=1)
    set_additional_load_test_clock(my_predbat, 30)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["night"]
    assert forecast["selection_locked"] and forecast["suggested_start"] == original_start, forecast
    assert "T02:00:00" in forecast["suggested_end"] and forecast["total_energy"] == 0.75
    set_additional_load_test_clock(my_predbat, 120)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["night"]
    assert forecast["selection_reason"] == "completed_window" and forecast["suggested_start"] is None, forecast
    assert my_predbat.house_load_additional_flexible_selections
    assert select_and_commit_flexible_loads(my_predbat)[0] is False
    set_additional_load_test_clock(my_predbat, 420)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["night"]
    assert not my_predbat.house_load_additional_flexible_selections
    assert forecast["selection_reason"] == "pending_prediction_metric", forecast
    my_predbat.midnight_utc = original_midnight

    configure_additional_load_test(my_predbat)
    my_predbat.forecast_minutes = 48 * 60
    set_additional_load_test_clock(my_predbat, 8 * 60)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dryer", "mode": "flexible", "start_time": "10:00", "duration": 2.0, "energy": 1.2}]
    my_predbat.fetch_additional_load_forecast(selected_flexible={"dryer": {"_selected_start_minutes": 10 * 60}})
    requested_end = my_predbat.house_load_additional_flexible_selections["dryer"]["requested_end"]
    set_additional_load_test_clock(my_predbat, 12 * 60)
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dryer"]
    assert forecast["selection_reason"] == "completed_window" and my_predbat.house_load_additional_flexible_selections, forecast
    assert select_and_commit_flexible_loads(my_predbat)[0] is False
    set_additional_load_test_clock(my_predbat, my_predbat.additional_load_stamp_to_minutes(requested_end))
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dryer"]
    assert not my_predbat.house_load_additional_flexible_selections
    assert forecast["selection_reason"] == "pending_prediction_metric", forecast
    return 0


def test_flexible_yaml_selection_profile_invalidation(my_predbat):
    """Pre-start changes invalidate a YAML selection; a started run keeps its selected profile."""
    configure_additional_load_test(my_predbat)
    item = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 2.0, "energy": 1.2}
    my_predbat.args["house_load_additional_forecast"] = [item]
    my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 720}})
    assert my_predbat.house_load_additional_flexible_selections
    item["energy"] = 2.0
    adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    assert not adjust and forecasts["dishwasher"]["suggested_start"] is None
    assert not my_predbat.house_load_additional_flexible_selections
    for disabled in (True, False):
        my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 720}})
        if disabled:
            item["enabled"] = False
        else:
            my_predbat.args["house_load_additional_forecast"] = []
        my_predbat.fetch_additional_load_forecast()
        assert not my_predbat.house_load_additional_flexible_selections
        item["enabled"] = True

    configure_additional_load_test(my_predbat)
    item = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 2.0, "energy": 1.2}
    my_predbat.args["house_load_additional_forecast"] = [item]
    my_predbat.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 600}})
    item.update(energy=2.0, duration=3.0, weighting="2,1")
    my_predbat.args["plan_interval_minutes"] = 60
    my_predbat.plan_interval_minutes = 60
    set_additional_load_test_clock(my_predbat, 645)
    adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts["dishwasher"]
    assert forecast["selection_locked"] and forecast["energy"] == 1.2 and forecast["duration"] == 2.0 and forecast["weighting"] is None, forecast
    assert abs(sum(adjust.values()) / my_predbat.plan_interval_minutes - 1.2) < 0.0001, adjust
    return 0


def test_flexible_reselection_replaces_previous_energy(my_predbat):
    """Moving a YAML or API suggestion replaces the old profile once, including the PV90 delta."""
    from unit_test import create_predbat

    class FakePrediction:
        """Expose candidate load data to the deterministic scoring function."""

        def __init__(self, base, pv_step, pv10_step, load_step, load10_step, pv_forecast_minute90_step=None, load_minutes_step90=None, kernel_static_cache=None, car_charging_slots=None, car_cancel=None):
            """Remember the nominal candidate series."""
            self.load_step = load_step

    for source in ("yaml", "api"):
        base = create_predbat()
        configure_additional_load_test(base)
        base.forecast_minutes = 360
        item = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "16:00", "duration": 1.0, "energy": 0.6}
        base.args["house_load_additional_forecast"] = [item] if source == "yaml" else []
        if source == "api":
            base.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=10:00&end_time=16:00&duration=1&energy=0.6")
            base.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": base.additional_load_minutes_to_stamp(720), "_expires_at": base.additional_load_minutes_to_stamp(780)})
        adjust, forecasts = base.fetch_additional_load_forecast(selected_flexible={"dishwasher": {"_selected_start_minutes": 720}})
        base.house_load_additional_forecasts = forecasts
        baseline = {minute: 0.02 for minute in range(0, 360, 5)}
        previous = base.add_additional_load_to_step_data(baseline, adjust)

        def score(prediction, end_record=None):
            """Prefer the candidate whose added energy begins at 13:00."""
            starts = [minute for minute, value in prediction.load_step.items() if value > 0.02001]
            return abs(600 + min(starts) - 780) if starts else 10000.0

        original_prediction = additional_load_module.Prediction
        base.score_flexible_additional_load_prediction = score
        try:
            additional_load_module.Prediction = FakePrediction
            selected, nominal, downside, upside_adjust, _selected_flexible = select_and_commit_flexible_loads(base, previous, previous.copy())
        finally:
            additional_load_module.Prediction = original_prediction
        assert selected and "T13:00:00" in base.house_load_additional_forecasts["dishwasher"]["suggested_start"]
        assert abs(sum(nominal.values()) - sum(baseline.values()) - 0.6) < 0.0001
        assert nominal == downside
        assert nominal[120] == baseline[120] and nominal[180] > baseline[180]
        upside = base.add_additional_load_to_step_data(previous, upside_adjust, allow_negative=True)
        assert upside == nominal, (source, upside, nominal)
    return 0


def test_flexible_followup_restores_pruned_candidates(my_predbat):
    """The load-aware pass can use a charge/export candidate discarded by the initial optimisation."""
    from unit_test import create_predbat

    base = create_predbat()
    configure_additional_load_test(base)
    base.calculate_best = True
    base.calculate_savings = False
    base.plan_valid = False
    base.update_pending = False
    base.calculate_best_charge = base.calculate_best_export = True
    base.set_charge_window = base.set_export_window = True
    base.low_rates = [{"start": 660, "end": 690, "average": 5.0}, {"start": 720, "end": 750, "average": 6.0}]
    base.high_export_rates = [{"start": 800, "end": 830, "average": 20.0}, {"start": 900, "end": 930, "average": 21.0}]
    calls = []
    recap_calls = []
    fail_second_pass = [False]
    request_update = [False]

    def optimise(metric, metric_keep, debug_mode):
        """Prune the unused second windows in pass one, then choose them once load is present."""
        calls.append(([window["start"] for window in base.charge_window_best], [window["start"] for window in base.export_window_best]))
        assert calls[-1] == ([660, 720], [800, 900]), calls
        if len(calls) == 2 and fail_second_pass[0]:
            raise RuntimeError("flexible follow-up failed")
        if len(calls) == 2 and request_update[0]:
            base.update_pending = True
        index = 0 if len(calls) == 1 else 1
        base.charge_window_best = [dict(base.low_rates[index])]
        base.charge_limit_best = [5.0 if index == 0 else 6.0]
        base.export_window_best = [dict(base.high_export_rates[index])]
        base.export_limits_best = [100.0]
        return (base.charge_limit_best.copy(), [dict(window) for window in base.charge_window_best], [dict(window) for window in base.export_window_best], base.export_limits_best.copy())

    def select(load_step, load_step10, pv_step, pv10_step):
        """Supply the newly selected flexible load and its scenario adjustment."""
        return True, load_step, load_step10, {780: 0.6}, {"dishwasher": {}}

    def metric(charge_limit, charge_window, export_window, export_limits, end_record=None):
        """The previously pruned candidate is substantially better with the appliance load."""
        value = 20.0 if charge_window[0]["start"] == 720 else 100.0
        return (value, 0.0, value, 0.0, 0.0, 0.0, 0.0, 0.0)

    base.run_prediction = lambda *args, **kwargs: (0.0,) * 11
    base.calculate_marginal_costs = lambda: None
    base.recap_car_slots_for_site_import = lambda load_step: recap_calls.append(copy.deepcopy(load_step))
    base.optimise_best_windows_once = optimise
    base.select_flexible_additional_loads = select
    base.run_prediction_metric = metric
    applied = []
    base.apply_flexible_additional_loads = lambda selected: applied.append(copy.deepcopy(selected)) or True
    base.calculate_plan(recompute=True, publish=False)
    assert len(calls) == 2 and base.charge_window_best[0]["start"] == 720
    assert base.export_window_best[0]["start"] == 900
    assert [window["start"] for window in base.low_rates] == [660, 720]
    assert len(recap_calls) == 2, recap_calls

    fail_second_pass[0] = True
    calls.clear()
    recap_calls.clear()
    base.plan_valid = True
    try:
        base.calculate_plan(recompute=True, publish=True)
    except RuntimeError as error:
        assert str(error) == "flexible follow-up failed"
    else:
        assert False, "the simulated follow-up failure should propagate"
    assert not base.plan_valid and not applied

    fail_second_pass[0] = False
    request_update[0] = True
    calls.clear()
    recap_calls.clear()
    base.update_pending = False
    base.calculate_plan(recompute=True, publish=True)
    assert base.update_pending and not base.plan_valid and not applied
    return 0


def test_flexible_api_override_serves_yaml_window(my_predbat):
    """An API override that ran inside an enabled flexible YAML entry's window uses that window up, so the entry is not selected again in it."""
    item = {"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 2.0, "energy": 1.2}
    for window, command, run_start, run_end, served in (
        ({}, "dishwasher?energy=1.5", 660, 780, True),
        ({"start_time": None}, "dishwasher?energy=1.5", 660, 780, True),
        ({}, "dishwasher?mode=fixed&start_time=11:00&duration=2", 660, 780, True),
        # A run that finished before the entry's window opened leaves that window free
        ({"start_time": "14:00"}, "dishwasher?mode=fixed&start_time=11:00&duration=2", 660, 780, False),
    ):
        configure_additional_load_test(my_predbat)
        yaml_item = {key: value for key, value in {**item, **window}.items() if value is not None}
        my_predbat.args["house_load_additional_forecast"] = [yaml_item]
        my_predbat.api_select("load_forecast_delta_api", command)
        my_predbat.rebuild_additional_load_forecasts()
        if "mode=fixed" not in command:
            my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(run_start), "_expires_at": my_predbat.additional_load_minutes_to_stamp(run_end)})
        set_additional_load_test_clock(my_predbat, run_end)
        my_predbat.rebuild_additional_load_forecasts()
        assert not my_predbat.has_additional_load_api_command("dishwasher"), command
        set_additional_load_test_clock(my_predbat, run_end + 5)
        my_predbat.rebuild_additional_load_forecasts()
        forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
        assert forecast["source"] == "yaml"
        assert forecast["selection_reason"] == ("completed_window" if served else "pending_prediction_metric"), (window, command, forecast)
        assert forecast["suggested_start"] is None, forecast
        # The next day's window is free again
        set_additional_load_test_clock(my_predbat, 18 * 60)
        my_predbat.rebuild_additional_load_forecasts()
        assert my_predbat.house_load_additional_forecasts["dishwasher"]["selection_reason"] == "pending_prediction_metric", (window, command)
    return 0


def test_flexible_api_expired_unselected_leaves_yaml_window(my_predbat):
    """An API override whose deadline passed without a run being chosen does not use up the YAML entry's window."""
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "mode": "flexible", "start_time": "10:00", "end_time": "18:00", "duration": 2.0, "energy": 1.2}]
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?end_time=12:00")
    set_additional_load_test_clock(my_predbat, 12 * 60)
    for _ in range(2):
        my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert forecast["source"] == "yaml" and forecast["selection_reason"] == "pending_prediction_metric", forecast
    return 0


def test_flexible_api_changed_resend_recomputes_window(my_predbat):
    """Re-sending an active flexible request with other values keeps its frozen request time but not its deadline or selection."""

    def resend(first, second, now=22 * 60, selected=None, yaml=None):
        """Send first at 16:00, optionally select a start, send second at now, and return the rebuilt forecast."""
        configure_additional_load_test(my_predbat)
        my_predbat.args["house_load_additional_forecast"] = yaml or []
        set_additional_load_test_clock(my_predbat, 16 * 60)
        my_predbat.api_select("load_forecast_delta_api", first)
        my_predbat.rebuild_additional_load_forecasts()
        if selected is not None:
            my_predbat.update_additional_load_api_command_metadata("dishwasher", {"_selected_start": my_predbat.additional_load_minutes_to_stamp(selected), "_expires_at": my_predbat.additional_load_minutes_to_stamp(selected + 120)})
        set_additional_load_test_clock(my_predbat, now)
        my_predbat.api_select("load_forecast_delta_api", second)
        my_predbat.rebuild_additional_load_forecasts()
        return my_predbat.house_load_additional_forecasts["dishwasher"]

    base = "dishwasher?mode=flexible&energy=1.2"
    # An earlier deadline takes effect, and the start chosen for the old one is dropped
    forecast = resend(base + "&end_time=07:00&duration=2", base + "&end_time=05:00&duration=2", selected=29 * 60)
    assert forecast["_requested_start_minutes"] == 16 * 60 and forecast["_requested_end_minutes"] == 29 * 60, forecast
    assert forecast["selection_reason"] == "pending_prediction_metric" and forecast["suggested_start"] is None, forecast
    # A longer run is not left on a start that would overrun the deadline
    forecast = resend(base + "&end_time=07:00&duration=2", base + "&end_time=07:00&duration=5", selected=29 * 60)
    assert forecast["_requested_end_minutes"] == 31 * 60 and forecast["suggested_start"] is None, forecast
    # A deadline too close to reach moves to the next day rather than leaving the request stuck
    forecast = resend(base + "&end_time=07:00&duration=2", base + "&end_time=23:00&duration=2", now=22 * 60)
    assert forecast["_requested_end_minutes"] == 47 * 60, forecast
    # With no deadline the horizon still counts from the frozen request time
    forecast = resend(base + "&duration=2", base + "&duration=3")
    assert forecast["_requested_start_minutes"] == 16 * 60 and forecast["_requested_end_minutes"] == 40 * 60, forecast
    # An earliest start inherited from the YAML entry still applies
    night = [{"name": "dishwasher", "mode": "flexible", "start_time": "22:00", "end_time": "07:00", "duration": 2.0, "energy": 1.2}]
    forecast = resend("dishwasher?energy=1.5", "dishwasher?energy=1.5&end_time=05:00", now=18 * 60, yaml=night)
    assert forecast["_requested_start_minutes"] == 22 * 60 and forecast["_requested_end_minutes"] == 29 * 60, forecast
    # A run that has started stays where it is, with the corrected values
    forecast = resend(base + "&end_time=07:00&duration=2", "dishwasher?mode=flexible&energy=2.0&end_time=07:00&duration=2", now=22 * 60, selected=21 * 60)
    assert forecast["selection_locked"] and "T21:00:00" in forecast["suggested_start"] and forecast["energy"] == 2.0, forecast
    # The same command again changes nothing
    command = base + "&end_time=07:00&duration=2"
    forecast = resend(command, command, selected=29 * 60)
    assert "T05:00:00" in forecast["suggested_start"] and forecast["_requested_end_minutes"] == 31 * 60, forecast
    my_predbat.api_select("load_forecast_delta_api", "off")
    return 0


def test_flexible_to_fixed_override_drops_deadline(my_predbat):
    """A mode=fixed override of a flexible YAML entry runs for its duration, not until the entry's done-by time."""
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "enabled": False, "mode": "flexible", "start_time": "22:00", "end_time": "07:00", "duration": 2.0, "energy": 1.2}]
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=fixed&start_time=13:00")
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert forecast["duration"] == 2.0 and forecast["slots"] == 4 and forecast["total_energy"] == 1.2, forecast
    assert "T15:00:00" in forecast["requested_end"], forecast
    # An end_time the command gives itself is the end of the fixed run
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?enabled=true&mode=fixed&start_time=13:00&end_time=16:00")
    my_predbat.rebuild_additional_load_forecasts()
    forecast = my_predbat.house_load_additional_forecasts["dishwasher"]
    assert forecast["slots"] == 6 and "T16:00:00" in forecast["requested_end"], forecast
    my_predbat.api_select("load_forecast_delta_api", "off")
    return 0


def test_flexible_duration_longer_than_window(my_predbat):
    """A flexible load that cannot fit its own window is refused from the API, and off with a warning from apps.yaml."""
    messages = []
    original_log = my_predbat.log
    my_predbat.log = lambda message, *args, **kwargs: messages.append(message)
    try:
        for start_time in ("22:00", "Mon 22:00"):
            configure_additional_load_test(my_predbat)
            my_predbat.args["house_load_additional_forecast"] = []
            messages.clear()
            my_predbat.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time={}&end_time=23:00&duration=2&energy=1.2".format(start_time))
            assert not my_predbat.has_additional_load_api_command("dishwasher"), my_predbat.config_index["load_forecast_delta_api"]["value"]
            assert any("does not fit" in message for message in messages), messages

        # Nor can one whose start_time cannot be read, which would have no window either
        my_predbat.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=8pm&end_time=23:00&duration=2&energy=1.2")
        assert not my_predbat.has_additional_load_api_command("dishwasher")

        # A bad replacement leaves the active request alone, including one that differs only in case
        good = "dishwasher?mode=flexible&start_time=22:00&end_time=07:00&duration=2&energy=1.2"
        my_predbat.api_select("load_forecast_delta_api", good)
        stored = my_predbat.config_index["load_forecast_delta_api"]["value"]
        my_predbat.api_select("load_forecast_delta_api", "Dishwasher?mode=flexible&start_time=22:00&end_time=23:00&duration=2&energy=1.2")
        assert my_predbat.config_index["load_forecast_delta_api"]["value"] == stored
        my_predbat.api_select("load_forecast_delta_api", "off")

        # Exactly filling the window is fine
        my_predbat.api_select("load_forecast_delta_api", "dishwasher?mode=flexible&start_time=22:00&end_time=00:00&duration=2&energy=1.2")
        assert my_predbat.has_additional_load_api_command("dishwasher")
        my_predbat.api_select("load_forecast_delta_api", "off")

        messages.clear()
        my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "mode": "flexible", "start_time": "22:00", "end_time": "23:00", "duration": 2.0, "energy": 1.2}]
        my_predbat.rebuild_additional_load_forecasts()
        assert my_predbat.house_load_additional_forecasts["dishwasher"]["state"] == "off"
        assert any("does not fit" in message for message in messages), messages
    finally:
        my_predbat.log = original_log
        my_predbat.had_errors = False
    return 0


def run_additional_load_forecast_tests(my_predbat):
    """Run additional load forecast tests."""
    failed = 0
    for test in [
        test_additional_load_disabled,
        test_additional_load_enabled_false_profile,
        test_additional_load_enabled_string_profile,
        test_additional_load_dishwasher_simple,
        test_additional_load_end_time_without_duration,
        test_additional_load_slot_energy_weighting,
        test_additional_load_dishwasher_total_energy,
        test_additional_load_dishwasher_total_energy_weighting,
        test_additional_load_is_not_scaled_with_historical_load,
        test_additional_load_partial_duration_keeps_total_energy,
        test_additional_load_duration_rounding_keeps_final_slot,
        test_additional_load_multiple_and_api_override,
        test_additional_load_select_api_and_events,
        test_additional_load_delete_buttons,
        test_additional_load_asks_for_plan,
        test_additional_load_restart_cleanup,
        test_additional_load_rejects_duplicate_safe_names,
        test_additional_load_publishing_and_expiry,
        test_additional_load_fixed_metadata,
        test_additional_load_bad_time_does_not_abort,
        test_additional_load_midnight_rollover,
        test_additional_load_resend_moves_expiry,
        test_additional_load_decimal_weighting,
        test_additional_load_end_time_and_duration,
        test_additional_load_event_thread_clock,
        test_additional_load_bool_parsing,
        test_additional_load_window_crosses_midnight,
        test_additional_load_bracket_removal_by_name,
        test_additional_load_negative_energy_is_off,
        test_additional_load_resend_keeps_frozen_start,
        test_additional_load_legacy_command_is_anchored,
        test_additional_load_bad_command_rejected,
        test_additional_load_yaml_repeats_daily,
        test_additional_load_weighting_list,
        test_additional_load_numeric_and_blank_weighting,
        test_additional_load_case_variant_resend,
        test_additional_load_keeps_elapsed_today,
        test_additional_load_flexible_api_selection_survives_refresh,
        test_additional_load_flexible_api_reselects_before_suggested_start,
        test_additional_load_flexible_api_stale_selection_not_before_requested_start,
        test_additional_load_flexible_api_locks_after_suggested_start,
        test_additional_load_flexible_locked_selection_not_reselected,
        test_additional_load_flexible_api_metadata_survives_restart,
        test_additional_load_flexible_api_repeat_preserves_metadata,
        test_additional_load_flexible_pending_until_plan,
        test_additional_load_flexible_done_by_window,
        test_additional_load_flexible_done_by_next_reachable_deadline,
        test_additional_load_flexible_explicit_overnight_window,
        test_additional_load_flexible_api_omitted_start_is_frozen,
        test_additional_load_flexible_yaml_omitted_start_rolls,
        test_additional_load_flexible_prediction_metric_selection,
        test_additional_load_flexible_prediction_uses_pv90_and_car_cancel,
        test_additional_load_flexible_candidate_energy_conserved,
        test_additional_load_flexible_max_hours_caps_search,
        test_additional_load_flexible_scoring_covers_search_window,
        test_additional_load_flexible_non_publishing_selection_is_pure,
        test_additional_load_flexible_selection_skips_fast_plan_cycle,
        test_additional_load_flexible_followup_retains_better_plan,
        test_additional_load_optimisation_merges_export_steps,
        test_additional_load_retention_honours_iog_tiebreak,
        test_additional_load_flexible_unchanged_selection_not_marked_changed,
        test_additional_load_textual_plan_summary,
        test_additional_load_api_start_day,
        test_additional_load_api_rejects_naive_timestamp,
        test_flexible_start_only_keeps_earliest_start,
        test_flexible_partial_api_override_preserves_window_fields,
        test_flexible_zero_energy_is_not_searched,
        test_flexible_api_expires_at_exact_run_end,
        test_additional_load_timestamps_follow_dst_wall_clock,
        test_stale_flexible_api_proposal_is_not_committed,
        test_flexible_selection_survives_fast_cycles,
        test_flexible_yaml_running_selection_keeps_energy,
        test_flexible_yaml_selection_profile_invalidation,
        test_flexible_reselection_replaces_previous_energy,
        test_flexible_followup_restores_pruned_candidates,
        test_flexible_api_override_serves_yaml_window,
        test_flexible_api_expired_unselected_leaves_yaml_window,
        test_flexible_api_changed_resend_recomputes_window,
        test_flexible_to_fixed_override_drops_deadline,
        test_flexible_duration_longer_than_window,
    ]:
        failed |= test(my_predbat)
    return failed
