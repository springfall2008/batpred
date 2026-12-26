# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for named fixed house load forecasts."""

from datetime import timedelta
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
    if "load_forecast_delta_api" in my_predbat.config_index:
        my_predbat.config_index["load_forecast_delta_api"]["value"] = "off"


def set_additional_load_test_clock(my_predbat, minutes):
    """Move minutes_now and now_utc together, as the update cycle does; forecasts read the clock from now_utc."""
    my_predbat.minutes_now = minutes
    my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=minutes)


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
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 0, "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust or forecasts.get("dishwasher", {}).get("state") != "off":
        print("ERROR: Disabled additional load should have no adjustments and publish off")
        failed = 1
    return failed


def test_additional_load_enabled_false_profile(my_predbat):
    """Test enabled false publishes a disabled profile without load adjustment."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "enabled": False, "start_time": "20:00", "duration": 2.0, "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    if load_adjust or forecast.get("state") != "off" or forecast.get("enabled"):
        print("ERROR: enabled false profile should publish off without adjustments")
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
    """Test a simple dishwasher total energy forecast and its published sensor."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 2.0}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute in [20 * 60, 20 * 60 + 30, 21 * 60, 21 * 60 + 30]:
        failed |= check_slot(load_adjust, minute, 0.5, "dishwasher simple")
    failed |= check_slot(load_adjust, 22 * 60, 0.0, "dishwasher simple end")
    my_predbat.house_load_additional_forecasts = forecasts
    my_predbat.publish_additional_load_forecasts()
    sensor = my_predbat.dashboard_values.get("binary_sensor.predbat_load_forecast_delta_dishwasher", {})
    if forecasts.get("dishwasher", {}).get("state") != "on" or sensor.get("state") != "on" or len(sensor.get("attributes", {}).get("target_times", [])) != 4:
        print("ERROR: Dishwasher should publish an on sensor with four slots")
        failed = 1
    return failed


def test_additional_load_end_time_without_duration(my_predbat):
    """Test fixed additional load can use end_time instead of duration."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "cooking", "start_time": "18:00", "end_time": "19:30", "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute in [18 * 60, 18 * 60 + 30, 19 * 60]:
        failed |= check_slot(load_adjust, minute, 0.4, "end time without duration")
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
    my_predbat.args["house_load_additional_forecast"] = [{"name": "heating", "start_time": "20:00", "duration": 2.0, "slot_energy": 0.5, "weighting": "2,2,*"}]
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1200, 1.0), (1230, 1.0), (1260, 0.5), (1290, 0.5)]:
        failed |= check_slot(load_adjust, minute, expected, "slot energy weighting")
    return failed


def test_additional_load_dishwasher_total_energy(my_predbat):
    """Test dishwasher total energy is distributed across plan slots."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 15
    my_predbat.args["plan_interval_minutes"] = 15
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute in range(20 * 60, 22 * 60, 15):
        failed |= check_slot(load_adjust, minute, 0.15, "dishwasher total energy")
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("load_mode") != "total_energy" or forecast.get("slots") != 8 or forecast.get("total_energy") != 1.2:
        print("ERROR: Dishwasher should keep 1.2kWh over eight 15-minute slots")
        failed = 1
    return failed


def test_additional_load_dishwasher_total_energy_weighting(my_predbat):
    """Test total energy weighting redistributes, rather than increases, energy."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 2.0, "energy": 1.2, "weighting": "2,2,*"}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1200, 0.4), (1230, 0.4), (1260, 0.2), (1290, 0.2)]:
        failed |= check_slot(load_adjust, minute, expected, "dishwasher total energy weighting")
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
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "20:00", "duration": 1.25, "energy": 1.2}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1200, 0.4), (1230, 0.4), (1260, 0.8)]:
        failed |= check_slot(load_adjust, minute, expected, "partial duration")
    forecast = forecasts.get("dishwasher", {})
    if forecast.get("total_energy") != 1.2 or round(sum(slot["energy"] for slot in forecast.get("target_times", [])), 4) != 1.2:
        print("ERROR: Partial duration should preserve 1.2kWh in prediction and target slots")
        failed = 1
    return failed


def test_additional_load_duration_rounding_keeps_final_slot(my_predbat):
    """Test float round-off cannot remove the final scheduling slot."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.plan_interval_minutes = 5
    my_predbat.args["plan_interval_minutes"] = 5
    my_predbat.args["house_load_additional_forecast"] = [{"name": "dishwasher", "start_time": "12:00", "duration": 4.1, "slot_energy": 0.1}]
    _, forecasts = my_predbat.fetch_additional_load_forecast()
    forecast = forecasts.get("dishwasher", {})
    slots = forecast.get("target_times", [])
    if forecast.get("slots") != 50 or forecast.get("total_energy") != 5.0 or not slots or "T16:06:00" not in slots[-1].get("end", ""):
        print("ERROR: 4.1h at 5-minute intervals must keep the final one-minute slot and 5kWh")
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
    for minute, expected in [(1200, 0.5), (1230, 0.75), (1260, 0.75)]:
        failed |= check_slot(load_adjust, minute, expected, "multiple loads")
    my_predbat.api_select("load_forecast_delta_api", "dishwasher?start_time=18:00&duration=1.0&energy=0.8")
    load_adjust, _ = my_predbat.fetch_additional_load_forecast()
    for minute, expected in [(1080, 0.4), (1110, 0.4), (1200, 0.0), (1230, 0.25)]:
        failed |= check_slot(load_adjust, minute, expected, "API override")
    my_predbat.api_select("load_forecast_delta_api", "off")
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
    """Test YAML and API names cannot collide after Home Assistant sanitising."""
    failed = 0
    configure_additional_load_test(my_predbat)
    my_predbat.args["house_load_additional_forecast"] = [
        {"name": "Dishwasher Eco", "start_time": "20:00", "duration": 1.0, "energy": 0.4},
        {"name": "dishwasher-eco", "start_time": "21:00", "duration": 1.0, "energy": 0.5},
    ]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if set(forecasts) != {"Dishwasher Eco"}:
        print("ERROR: Duplicate safe names should keep only the first forecast")
        failed = 1
    failed |= check_slot(load_adjust, 1200, 0.2, "duplicate kept first")
    failed |= check_slot(load_adjust, 1260, 0.0, "duplicate skipped second")
    my_predbat.api_select("load_forecast_delta_api", "dishwasher-eco?start_time=22:00&duration=1&energy=0.6")
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if set(forecasts) != {"Dishwasher Eco"} or load_adjust.get(1320, 0.0):
        print("ERROR: API safe-name collision should be skipped")
        failed = 1
    my_predbat.api_select("load_forecast_delta_api", "off")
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


def test_additional_load_fixed_metadata(my_predbat):
    """Test omitted API starts survive refreshes and unsupported scheduling modes are rejected."""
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
    my_predbat.args["house_load_additional_forecast"] = [{"name": "unsupported", "mode": "flexible", "start_time": "20:00", "duration": 1, "energy": 1}]
    load_adjust, forecasts = my_predbat.fetch_additional_load_forecast()
    if load_adjust or forecasts:
        print("ERROR: Fixed-only forecasts must reject unsupported scheduling modes")
        failed = 1
    naive = (my_predbat.now_utc - timedelta(hours=1)).replace(tzinfo=None).isoformat()
    if my_predbat.additional_load_stamp_to_minutes(naive) is not None:
        print("ERROR: API timestamps without a timezone should be rejected")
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
    """Test textual plans include confirmed fixed loads and omit empty profiles."""
    configure_additional_load_test(my_predbat)
    my_predbat.house_load_additional_forecasts = {
        "heating": {"enabled": True, "total_energy": 2.0, "target_times": [{"start": "2026-05-07T17:00:00+02:00", "end": "2026-05-07T19:00:00+02:00", "energy": 2.0}]},
        "empty": {"enabled": True, "total_energy": 0.0, "target_times": []},
    }
    text = my_predbat.get_additional_load_text()
    my_predbat.house_load_additional_forecasts = {}
    if "heating from 17:00 to 19:00 using 2.00 kWh is planned" not in text or "empty" in text:
        print("ERROR: Fixed textual plan should describe only confirmed target slots")
        return 1
    return 0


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


def run_additional_load_forecast_tests(my_predbat):
    """Run named fixed-load forecast regressions."""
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
        test_additional_load_textual_plan_summary,
        test_additional_load_api_start_day,
    ]:
        failed |= test(my_predbat)
    return failed
