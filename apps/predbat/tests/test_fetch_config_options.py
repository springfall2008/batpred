# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

from tests.test_infra import MockConfigProvider
from const import LOSS_SETTING_MAX


def test_fetch_config_options(my_predbat):
    """
    Test the fetch_config_options function in isolation with mocked dependencies

    This test verifies that fetch_config_options correctly:
    - Retrieves configuration values via get_arg
    - Sets instance attributes based on configuration
    - Handles Axle control logic
    - Sets read-only modes correctly
    - Configures operation modes (Monitor, Control SOC, Control charge, Control charge & discharge)
    """
    print("**** Running fetch_config_options test ****")

    # Save original methods to restore at end
    original_get_arg = my_predbat.get_arg
    original_manual_times = my_predbat.manual_times
    original_manual_rates = my_predbat.manual_rates
    original_api_select_update = my_predbat.api_select_update
    original_get_state_wrapper = my_predbat.get_state_wrapper
    original_update_save_restore_list = my_predbat.update_save_restore_list
    original_expose_config = my_predbat.expose_config
    original_args = my_predbat.args

    # Create mock config provider
    mock_config = MockConfigProvider()
    # Set axle_session entity_id in config
    mock_config.config["axle_session"] = "binary_sensor.predbat_axle_event"

    # Mock get_arg to use config provider
    my_predbat.get_arg = mock_config.get_arg

    # Mock manual_times to return empty lists
    def mock_manual_times(key):
        return []

    # Mock manual_rates to return empty dicts
    def mock_manual_rates(key, default_rate=None):
        return {}

    # Mock api_select_update to return empty list
    def mock_api_select_update(key):
        return []

    # Mock get_state_wrapper to control Axle sensor state and previous status
    # Axle sensor state: "off" = no active event, "on" = active event
    axle_sensor_state = {"state": "off"}  # Mutable dict to allow updates in tests

    def mock_get_state_wrapper(entity_id, default=None, attribute=None):
        if entity_id == "predbat.status":
            return "Demand"
        elif entity_id == "binary_sensor.predbat_axle_event":
            return axle_sensor_state["state"]
        return default

    # Mock update_save_restore_list
    def mock_update_save_restore_list():
        pass

    # Mock expose_config
    exposed_config_calls = []

    def mock_expose_config(key, value):
        exposed_config_calls.append((key, value))

    # Apply mocks
    my_predbat.manual_times = mock_manual_times
    my_predbat.manual_rates = mock_manual_rates
    my_predbat.api_select_update = mock_api_select_update
    my_predbat.get_state_wrapper = mock_get_state_wrapper
    my_predbat.update_save_restore_list = mock_update_save_restore_list
    my_predbat.expose_config = mock_expose_config

    # Mock the args dict for battery curves
    my_predbat.args = {
        "battery_charge_power_curve": {},
        "battery_charge_power_curve_default": {},
        "battery_discharge_power_curve": {},
        "battery_discharge_power_curve_default": {},
        "battery_temperature_charge_curve": {},
        "battery_temperature_discharge_curve": {},
    }

    # Test 1: Basic configuration loading
    print("\n*** Test 1: Basic configuration loading ***")

    # Axle sensor is "off" by default (no active event)
    my_predbat.fetch_config_options()

    # Verify basic configuration was loaded
    assert my_predbat.debug_enable is True, "debug_enable should be True"
    assert my_predbat.plan_debug is False, "plan_debug should be False"
    assert my_predbat.forecast_days == 2, "forecast_days should be 2 (48 hours / 24)"
    assert my_predbat.forecast_minutes == 48 * 60, "forecast_minutes should be 2880"
    assert my_predbat.num_cars == 2, "num_cars should be 2"
    assert my_predbat.calculate_plan_every == 10, "calculate_plan_every should be 10"

    # Verify days_previous configuration
    assert my_predbat.days_previous == [7, 14], "days_previous should be [7, 14]"
    assert my_predbat.days_previous_weight == [1.0, 0.5], "days_previous_weight should be [1.0, 0.5]"
    assert my_predbat.max_days_previous == 15, "max_days_previous should be 15 (max of days_previous + 1)"

    # Verify metric configuration
    assert my_predbat.metric_min_improvement == 0.1, "metric_min_improvement should be 0.1"
    assert my_predbat.metric_battery_cycle == 0.6, "metric_battery_cycle should be 0.6"
    assert my_predbat.rate_low_threshold == 0.75, "rate_low_threshold should be 0.75"
    assert my_predbat.rate_high_threshold == 1.25, "rate_high_threshold should be 1.25"

    # Verify battery configuration
    assert my_predbat.battery_capacity_nominal == 10.0, "battery_capacity_nominal should be 10.0"
    assert my_predbat.battery_loss == 0.95, "battery_loss should be 0.95 (1 - 0.05)"
    assert my_predbat.battery_loss_discharge == 0.95, "battery_loss_discharge should be 0.95"
    assert my_predbat.inverter_loss == 0.95, "inverter_loss should be 0.95"
    assert my_predbat.inverter_hybrid is False, "inverter_hybrid should be False"
    assert my_predbat.base_load == 0.1, "base_load should be 0.1 (100 / 1000)"

    # Verify SOC configuration
    assert my_predbat.best_soc_min == 0.0, "best_soc_min should be 0.0"
    assert my_predbat.best_soc_max == 10.0, "best_soc_max should be 10.0"
    assert my_predbat.best_soc_step == 0.25, "best_soc_step should be 0.25"

    # Verify car configuration
    assert my_predbat.car_charging_from_battery is False, "car_charging_from_battery should be False"
    assert my_predbat.car_charging_hold is True, "car_charging_hold should be True"
    assert my_predbat.car_charging_threshold == 1.0, "car_charging_threshold should be 1.0 (60 / 60)"

    # Verify read-only mode (should be False since axle_control is False)
    assert my_predbat.set_read_only is False, "set_read_only should be False"
    assert my_predbat.set_read_only_axle is False, "set_read_only_axle should be False"

    # Verify mode configuration (Control charge & discharge)
    assert my_predbat.calculate_best_charge is True, "calculate_best_charge should be True"
    assert my_predbat.calculate_best_export is True, "calculate_best_export should be True"
    assert my_predbat.set_charge_window is True, "set_charge_window should be True"
    assert my_predbat.set_export_window is True, "set_export_window should be True"
    assert my_predbat.set_soc_enable is True, "set_soc_enable should be True"

    # Verify iBoost configuration
    assert my_predbat.iboost_enable is False, "iboost_enable should be False"
    assert my_predbat.iboost_gas == 4.0, "iboost_gas should be 4.0"
    assert my_predbat.iboost_max_power == 0.05, "iboost_max_power should be 0.05 (3000 / 60000)"
    assert abs(my_predbat.iboost_min_power - 0.00833) < 0.001, "iboost_min_power should be ~0.00833 (500 / 60000)"

    print("✓ Basic configuration test passed")

    # Test 2: Axle control enabled with active event
    print("\n*** Test 2: Axle control enabled with active event ***")

    # Reset config and enable axle_control
    mock_config.config["axle_control"] = True
    mock_config.config["set_read_only"] = False
    # Set Axle sensor to "on" (active event)
    axle_sensor_state["state"] = "on"

    my_predbat.fetch_config_options()

    # Verify read-only mode was enabled by Axle
    assert my_predbat.set_read_only is True, "set_read_only should be True when Axle event is active"
    assert my_predbat.set_read_only_axle is True, "set_read_only_axle should be True when Axle event is active"

    print("✓ Axle control with active event test passed")

    # Test 3: Axle control enabled but no active event
    print("\n*** Test 3: Axle control enabled but no active event ***")

    # Set Axle sensor to "off" (no active event)
    axle_sensor_state["state"] = "off"

    my_predbat.fetch_config_options()

    # Verify read-only mode was NOT enabled
    assert my_predbat.set_read_only is False, "set_read_only should be False when no Axle event is active"
    assert my_predbat.set_read_only_axle is False, "set_read_only_axle should be False when no Axle event is active"

    print("✓ Axle control with no active event test passed")

    # Test 4: Manual read-only mode (overrides Axle)
    print("\n*** Test 4: Manual read-only mode (overrides Axle) ***")

    mock_config.config["set_read_only"] = True
    mock_config.config["axle_control"] = True
    # Set Axle sensor to "on" (should be ignored due to manual read-only)
    axle_sensor_state["state"] = "on"

    my_predbat.fetch_config_options()

    # Verify manual read-only takes precedence (Axle logic skipped)
    assert my_predbat.set_read_only is True, "set_read_only should be True from manual setting"
    assert my_predbat.set_read_only_axle is False, "set_read_only_axle should be False when manual read-only is set"

    print("✓ Manual read-only mode test passed")

    # Test 5: Monitor mode configuration
    print("\n*** Test 5: Monitor mode configuration ***")

    mock_config.config["mode"] = "Monitor"
    mock_config.config["set_read_only"] = False
    mock_config.config["axle_control"] = False
    axle_sensor_state["state"] = "off"

    my_predbat.fetch_config_options()

    # Verify Monitor mode settings
    assert my_predbat.predbat_mode == "Monitor", "predbat_mode should be Monitor"
    assert my_predbat.calculate_best_charge is False, "calculate_best_charge should be False in Monitor mode"
    assert my_predbat.calculate_best_export is False, "calculate_best_export should be False in Monitor mode"
    assert my_predbat.set_charge_window is False, "set_charge_window should be False in Monitor mode"
    assert my_predbat.set_export_window is False, "set_export_window should be False in Monitor mode"
    assert my_predbat.set_soc_enable is False, "set_soc_enable should be False in Monitor mode"

    print("✓ Monitor mode configuration test passed")

    # Test 6: Control SOC only mode
    print("\n*** Test 6: Control SOC only mode ***")

    mock_config.config["mode"] = "Control SOC only"

    my_predbat.fetch_config_options()

    assert my_predbat.predbat_mode == "Control SOC only", "predbat_mode should be Control SOC only"
    assert my_predbat.calculate_best_charge is True, "calculate_best_charge should be True"
    assert my_predbat.calculate_best_export is False, "calculate_best_export should be False"
    assert my_predbat.set_charge_window is False, "set_charge_window should be False"
    assert my_predbat.set_export_window is False, "set_export_window should be False"
    assert my_predbat.set_soc_enable is True, "set_soc_enable should be True"

    print("✓ Control SOC only mode test passed")

    # Test 7: Control charge mode
    print("\n*** Test 7: Control charge mode ***")

    mock_config.config["mode"] = "Control charge"

    my_predbat.fetch_config_options()

    assert my_predbat.predbat_mode == "Control charge", "predbat_mode should be Control charge"
    assert my_predbat.calculate_best_charge is True, "calculate_best_charge should be True"
    assert my_predbat.calculate_best_export is False, "calculate_best_export should be False"
    assert my_predbat.set_charge_window is True, "set_charge_window should be True"
    assert my_predbat.set_export_window is False, "set_export_window should be False"
    assert my_predbat.set_soc_enable is True, "set_soc_enable should be True"

    print("✓ Control charge mode test passed")

    # Test 8: Control charge & discharge mode
    print("\n*** Test 8: Control charge & discharge mode ***")

    mock_config.config["mode"] = "Control charge & discharge"

    my_predbat.fetch_config_options()

    assert my_predbat.predbat_mode == "Control charge & discharge", "predbat_mode should be Control charge & discharge"
    assert my_predbat.calculate_best_charge is True, "calculate_best_charge should be True"
    assert my_predbat.calculate_best_export is True, "calculate_best_export should be True"
    assert my_predbat.set_charge_window is True, "set_charge_window should be True"
    assert my_predbat.set_export_window is True, "set_export_window should be True"
    assert my_predbat.set_soc_enable is True, "set_soc_enable should be True"

    print("✓ Control charge & discharge mode test passed")

    # Test 9: Invalid mode defaults to Monitor
    print("\n*** Test 9: Invalid mode defaults to Monitor ***")

    mock_config.config["mode"] = "Invalid Mode"

    my_predbat.fetch_config_options()

    assert my_predbat.predbat_mode == "Monitor", "Invalid mode should default to Monitor"
    assert my_predbat.calculate_best_charge is False, "calculate_best_charge should be False for invalid mode"
    assert my_predbat.set_soc_enable is False, "set_soc_enable should be False for invalid mode"

    print("✓ Invalid mode defaults to Monitor test passed")

    # Test 10: Holiday mode override
    print("\n*** Test 10: Holiday mode configuration ***")

    mock_config.config["holiday_days_left"] = 5
    mock_config.config["days_previous"] = [7, 14]
    mock_config.config["mode"] = "Control charge & discharge"

    my_predbat.fetch_config_options()

    # Verify holiday mode overrides days_previous
    assert my_predbat.holiday_days_left == 5, "holiday_days_left should be 5"
    assert my_predbat.days_previous == [1], "days_previous should be [1] in holiday mode"
    assert my_predbat.max_days_previous == 2, "max_days_previous should be 2 (1 + 1) in holiday mode"

    print("✓ Holiday mode configuration test passed")

    # Test 11: Forecast calculations
    print("\n*** Test 11: Forecast calculations ***")

    mock_config.config["forecast_hours"] = 25
    mock_config.config["holiday_days_left"] = 0
    mock_config.config["days_previous"] = [7]

    my_predbat.fetch_config_options()

    # Verify forecast day rounding (25 + 23) / 24 = 2
    assert my_predbat.forecast_days == 2, "forecast_days should be 2 for 25 hours"
    assert my_predbat.forecast_minutes == 25 * 60, "forecast_minutes should be 1500"

    print("✓ Forecast calculations test passed")

    # Test 12: LoadML should not modify the in-day adjustment config setting
    print("\n*** Test 12: LoadML does not change in-day adjustment config setting ***")

    mock_config.config["load_ml_enable"] = True
    mock_config.config["load_ml_source"] = True
    mock_config.config["calculate_inday_adjustment"] = True
    exposed_config_calls.clear()

    my_predbat.fetch_config_options()

    assert my_predbat.calculate_inday_adjustment is True, "calculate_inday_adjustment config should remain unchanged"
    assert ("calculate_inday_adjustment", False) not in exposed_config_calls, "calculate_inday_adjustment should not be force-updated in config"

    print("✓ LoadML config-preservation test passed")

    # Test 13: car_charging_planned/now response matching is case-insensitive
    print("\n*** Test 13: car_charging_planned/now response case-insensitivity ***")

    # Many EV charger integrations (e.g. myenergi Zappi) report state strings in Title Case
    # (e.g. "EV Connected"), while apps.yaml examples/templates use lowercase response lists.
    # Matching must be case-insensitive on both sides, not just the sensor value.
    mock_config.config["car_charging_planned_response"] = ["Yes", "On", "True", "Connected", "EV Connected"]
    mock_config.config["car_charging_now_response"] = ["Yes", "On", "True", "Charging"]
    mock_config.config["car_charging_planned"] = "EV Connected"
    mock_config.config["car_charging_now"] = "Charging"

    my_predbat.fetch_config_options()

    assert my_predbat.car_charging_planned[0] is True, "car_charging_planned should be True when sensor state matches response list case-insensitively"
    assert my_predbat.car_charging_now[0] is True, "car_charging_now should be True when sensor state matches response list case-insensitively"

    # A genuinely non-matching state should still be False
    mock_config.config["car_charging_planned"] = "EV Disconnected"
    mock_config.config["car_charging_now"] = "Idle"

    my_predbat.fetch_config_options()

    assert my_predbat.car_charging_planned[0] is False, "car_charging_planned should be False when sensor state does not match response list"
    assert my_predbat.car_charging_now[0] is False, "car_charging_now should be False when sensor state does not match response list"

    print("✓ Case-insensitivity test passed")

    # Test 14: num_cars is clamped to the maximum Predbat/kernel supports
    print("\n*** Test 14: num_cars is clamped to the supported maximum ***")

    # An Octopus account with more registered devices than Predbat supports (or any other
    # misconfiguration) must not be allowed through - car indices beyond the supported maximum
    # have no HA config entity, which previously crashed get_car_charging_planned() with
    # TypeError: float() argument must be a string or a real number, not 'NoneType'.
    mock_config.config["num_cars"] = 12

    my_predbat.fetch_config_options()

    assert my_predbat.num_cars == 8, "num_cars should be clamped to 8 (the supported maximum), got {}".format(my_predbat.num_cars)

    print("✓ num_cars clamp test passed")

    # Restore num_cars for any tests appended after this one
    mock_config.config["num_cars"] = 2

    # Restore original methods
    my_predbat.get_arg = original_get_arg
    my_predbat.manual_times = original_manual_times
    my_predbat.manual_rates = original_manual_rates
    my_predbat.api_select_update = original_api_select_update
    my_predbat.get_state_wrapper = original_get_state_wrapper
    my_predbat.update_save_restore_list = original_update_save_restore_list
    my_predbat.expose_config = original_expose_config
    my_predbat.args = original_args

    # Test 15: get_car_charging_planned resolves all 8 supported cars against the real
    # CONFIG_ITEMS/config_index (not the MockConfigProvider above) - this is the exact code path
    # that crashed with TypeError: float() argument must be a string or a real number, not
    # 'NoneType' when num_cars exceeded the number of car_charging_rate_N entities defined.
    print("\n*** Test 15: get_car_charging_planned resolves all 8 cars via real config_index ***")

    original_num_cars = my_predbat.num_cars
    my_predbat.num_cars = 8
    my_predbat.get_car_charging_planned()

    assert len(my_predbat.car_charging_rate) == 8, "car_charging_rate should have 8 entries, got {}".format(len(my_predbat.car_charging_rate))
    for car_n, rate in enumerate(my_predbat.car_charging_rate):
        assert rate == 7.4, "car {} charging rate should default to 7.4, got {}".format(car_n, rate)

    # Restore real config state for any tests that run after this one
    my_predbat.num_cars = original_num_cars
    my_predbat.fetch_config_options()

    print("✓ 8-car config resolution test passed")

    # Test 16: car_charging_rate given in apps.yaml as one list on the base name is split across
    # the per-car items (car_charging_rate, car_charging_rate_1, ...) rather than reaching float()
    # as a list and raising TypeError every cycle (GH#5366).
    print("\n*** Test 16: car_charging_rate apps.yaml list is split per car ***")

    rate_names = ["car_charging_rate", "car_charging_rate_1", "car_charging_loss", "car_charging_manual_soc_kwh", "car_charging_manual_soc_kwh_1"]
    rate_items = [item for item in my_predbat.CONFIG_ITEMS if item["name"] in rate_names]
    assert len(rate_items) == len(rate_names), "the car config items under test should exist"
    item_by_name = {item["name"]: item for item in rate_items}
    original_rate_defaults = [item.get("default") for item in rate_items]
    original_rate_values = [item.get("value") for item in rate_items]
    original_args = my_predbat.args
    original_num_cars = my_predbat.num_cars
    original_history_loader = my_predbat.load_previous_value_from_ha
    rate_entities = ["input_number.{}_{}".format(my_predbat.prefix, item["name"]) for item in rate_items]

    def fresh_rate_history(entity, attribute=None):
        """
        Hide any stored rate entity state, so the items behave as freshly enabled ones
        """
        if entity in rate_entities:
            return None
        return original_history_loader(entity, attribute=attribute)

    def load_car_rates(rate_args):
        """
        Load the config with the given car rate args on freshly enabled rate items, and return the per-car rates
        """
        my_predbat.args = original_args.copy()
        my_predbat.args["num_cars"] = 2
        for name in rate_names:
            my_predbat.args.pop(name, None)
        my_predbat.args.update(rate_args)
        for item, default in zip(rate_items, original_rate_defaults):
            item["default"] = default
            item["value"] = None
        my_predbat.load_user_config()
        my_predbat.num_cars = 2
        my_predbat.get_car_charging_planned()
        return my_predbat.car_charging_rate

    my_predbat.load_previous_value_from_ha = fresh_rate_history
    try:
        rates = load_car_rates({"car_charging_rate": [11.0, 6.5]})
        assert rates == [11.0, 6.5], "car_charging_rate list should be split per car, got {}".format(rates)

        # A list shorter than num_cars leaves the remaining cars on their default
        rates = load_car_rates({"car_charging_rate": [11.0]})
        assert rates == [11.0, 7.4], "short car_charging_rate list should leave car 1 on its default, got {}".format(rates)

        # The car's own key wins over the list entry
        rates = load_car_rates({"car_charging_rate": [11.0, 6.5], "car_charging_rate_1": 3.6})
        assert rates == [11.0, 3.6], "car_charging_rate_1 should win over the list entry, got {}".format(rates)

        # A list entry that is not a number is ignored rather than crashing
        rates = load_car_rates({"car_charging_rate": ["input_number.not_a_rate", 6.5]})
        assert rates == [7.4, 6.5], "non-numeric car_charging_rate entry should fall back to the default, got {}".format(rates)

        # The per-car keys still work as before
        rates = load_car_rates({"car_charging_rate": 11.0, "car_charging_rate_1": 5.0})
        assert rates == [11.0, 5.0], "scalar per-car rates should be unchanged, got {}".format(rates)

        # A list on a car's own key is ignored rather than reaching float() as a list
        rates = load_car_rates({"car_charging_rate_1": [8.0, 6.5]})
        assert rates == [7.4, 7.4], "a list on car_charging_rate_1 should be ignored, got {}".format(rates)
        rates = load_car_rates({"car_charging_rate": [11.0, 6.5], "car_charging_rate_1": [8.0]})
        assert rates == [11.0, 6.5], "a list on car_charging_rate_1 should fall back to the base list entry, got {}".format(rates)

        # A car item with no per-car siblings takes the first entry of a list rather than the list itself
        load_car_rates({"car_charging_loss": [0.1, 0.2]})
        loss = my_predbat.get_arg("car_charging_loss")
        assert loss == 0.1, "car_charging_loss list should resolve to its first entry, got {}".format(loss)
        load_car_rates({"car_charging_loss": ["not_a_number"]})
        loss = my_predbat.get_arg("car_charging_loss")
        assert loss == 0.08, "non-numeric car_charging_loss entry should fall back to the default, got {}".format(loss)

        # A per-car family that is not enabled by num_cars is split the same way
        load_car_rates({"car_charging_manual_soc_kwh": [5.0, 8.0]})
        soc_defaults = [item_by_name[name]["default"] for name in ["car_charging_manual_soc_kwh", "car_charging_manual_soc_kwh_1"]]
        assert soc_defaults == [5.0, 8.0], "car_charging_manual_soc_kwh list should be split per car, got {}".format(soc_defaults)
    finally:
        my_predbat.load_previous_value_from_ha = original_history_loader
        my_predbat.args = original_args
        for item, default, value in zip(rate_items, original_rate_defaults, original_rate_values):
            item["default"] = default
            item["value"] = value
        my_predbat.num_cars = original_num_cars
        my_predbat.load_user_config()
        my_predbat.fetch_config_options()

    print("✓ car_charging_rate list test passed")

    print("\n**** All fetch_config_options tests passed! ****")
    return False


def test_save_restore_options_are_per_engine(my_predbat):
    """
    update_save_restore_list must build its options per engine: two engines with different
    config folders must not see each other's saved files, and the module global and the
    shared default list in config must not be written.
    """
    import os
    import tempfile
    import userinterface
    import config

    class FakeEngine:
        update_save_restore_list = userinterface.UserInterface.update_save_restore_list

        def __init__(self, config_root):
            self.config_root = config_root
            self.config_index = {"saverestore": {"options": config.PREDBAT_SAVE_RESTORE}}
            self.exposed = []

        def expose_config(self, name, value):
            self.exposed.append(name)

    default_before = list(config.PREDBAT_SAVE_RESTORE)
    missing = object()
    global_before = getattr(userinterface, "PREDBAT_SAVE_RESTORE", missing)

    with tempfile.TemporaryDirectory() as root_a, tempfile.TemporaryDirectory() as root_b:
        for root, name in ((root_a, "a.yaml"), (root_b, "b.yaml")):
            os.makedirs(os.path.join(root, "predbat_save"))
            with open(os.path.join(root, "predbat_save", name), "w") as handle:
                handle.write("{}\n")

        engine_a = FakeEngine(root_a)
        engine_b = FakeEngine(root_b)
        engine_a.update_save_restore_list()
        engine_b.update_save_restore_list()

        options_a = engine_a.config_index["saverestore"]["options"]
        options_b = engine_b.config_index["saverestore"]["options"]

        assert options_a == ["save current", "restore default", "a.yaml"], "engine a options wrong: {}".format(options_a)
        assert "b.yaml" in options_b and "a.yaml" not in options_b, "engine b options wrong: {}".format(options_b)
        assert options_a is not options_b, "engines share one options list"
        assert options_a is not config.PREDBAT_SAVE_RESTORE, "options is the shared default list"

    assert getattr(userinterface, "PREDBAT_SAVE_RESTORE", missing) is global_before, "module global was written"
    assert config.PREDBAT_SAVE_RESTORE == default_before, "shared default list was mutated: {}".format(config.PREDBAT_SAVE_RESTORE)
    print("OK: test_save_restore_options_are_per_engine")
    return False


def test_loss_settings_clamped(my_predbat):
    """
    battery_loss, battery_loss_discharge and inverter_loss are losses: fetch_config_options() stores 1 - loss as
    the efficiency the prediction divides by. A loss of 1.0 (the entity maximum) must not give an efficiency of 0,
    one below 0 must not give an efficiency above 1, and a loss above 0.5 - an efficiency typed into a loss
    setting, as in #6235 where 0.97 modelled a 3% efficient battery - is warned about once per value.
    car_charging_loss gets the same clamp through fetch_sensor_data_cars(), and all four entities stop at LOSS_SETTING_MAX.
    """
    print("**** Running loss settings clamp test ****")
    names = ["battery_loss", "battery_loss_discharge", "inverter_loss"]
    original_get_arg = my_predbat.get_arg
    original_log = my_predbat.log
    losses = {}
    logged = []

    def mock_get_arg(arg, default=None, *args, **kwargs):
        """Return the test loss for the three loss settings, everything else from the real config"""
        if arg in losses:
            return losses[arg]
        return original_get_arg(arg, default, *args, **kwargs)

    def efficiencies(battery_loss, battery_loss_discharge, inverter_loss):
        """Run fetch_config_options() with these losses and return the efficiencies and the loss warnings it logged"""
        losses.update({"battery_loss": battery_loss, "battery_loss_discharge": battery_loss_discharge, "inverter_loss": inverter_loss})
        logged.clear()
        my_predbat.fetch_config_options()
        warnings = [line for line in logged if line.startswith("Warn:") and any(name + " is set to" in line for name in names)]
        return (my_predbat.battery_loss, my_predbat.battery_loss_discharge, my_predbat.inverter_loss), warnings

    my_predbat.get_arg = mock_get_arg
    my_predbat.log = lambda text, *args, **kwargs: logged.append(text)
    try:
        # Typical losses: efficiency is 1 - loss and nothing is warned about
        result, warnings = efficiencies(0.03, 0.03, 0.04)
        assert [round(value, 6) for value in result] == [0.97, 0.97, 0.96], "typical losses should give 1 - loss, got {}".format(result)
        assert warnings == [], "typical losses should not warn, got {}".format(warnings)

        # The #6235 misconfiguration: 0.97 is in range so it is used as set, but it is warned about
        result, warnings = efficiencies(0.03, 0.97, 0.04)
        assert round(result[1], 6) == 0.03, "battery_loss_discharge 0.97 should give 0.03 efficiency, got {}".format(result[1])
        assert len(warnings) == 1 and "battery_loss_discharge is set to 0.97" in warnings[0] and "97% loss" in warnings[0], "0.97 should warn once, got {}".format(warnings)

        # Same value on the next cycle: not warned again
        result, warnings = efficiencies(0.03, 0.97, 0.04)
        assert warnings == [], "the same implausible value should only be warned about once, got {}".format(warnings)

        # A loss of 1.0 (the entity maximum) would be an efficiency of 0 and a divide by zero - clamped and warned about
        result, warnings = efficiencies(1.0, 1.0, 1.0)
        for name, value in zip(names, result):
            assert round(value, 6) == 0.01, "{} loss 1.0 should be clamped to 0.99 (efficiency 0.01), got {}".format(name, value)
        assert len(warnings) == 3 and all("outside 0-0.99 so using 0.99" in line for line in warnings), "loss 1.0 should warn for each setting with the clamp, got {}".format(warnings)

        # Above 1.0 (an apps.yaml value, the entity caps at 1.0) would be a negative efficiency
        result, warnings = efficiencies(4, 0.03, 0.04)
        assert round(result[0], 6) == 0.01, "battery_loss 4 should be clamped to efficiency 0.01, got {}".format(result[0])
        assert len(warnings) == 1 and "battery_loss is set to 4" in warnings[0], "battery_loss 4 should warn, got {}".format(warnings)
        assert "99% loss, 1% efficient" in warnings[0] and "-300%" not in warnings[0], "the clamp warning should quote the clamped efficiency, got {}".format(warnings)

        # A negative loss would be an efficiency above 1 (energy from nowhere) - clamped to 0 loss and warned about
        result, warnings = efficiencies(0.03, 0.03, -0.1)
        assert result[2] == 1.0, "inverter_loss -0.1 should be clamped to efficiency 1.0, got {}".format(result[2])
        assert len(warnings) == 1 and "inverter_loss is set to -0.1" in warnings[0] and "using 0.0" in warnings[0], "inverter_loss -0.1 should warn with the clamp, got {}".format(warnings)

        # A sensible value re-arms the warning, so the same mistake made again is reported again
        efficiencies(0.03, 0.03, 0.04)
        result, warnings = efficiencies(0.03, 0.97, 0.04)
        assert len(warnings) == 1 and "battery_loss_discharge" in warnings[0], "0.97 after a sensible value should warn again, got {}".format(warnings)

        # car_charging_loss is read by fetch_sensor_data_cars(), not fetch_config_options(): run that call site so dropping
        # its loss_setting_efficiency() call is caught. 1.0 would divide by zero in the prediction
        my_predbat.car_charging_manual_soc = [False for _ in range(my_predbat.num_cars)]
        my_predbat.car_charging_battery_size = [100.0 for _ in range(my_predbat.num_cars)]
        my_predbat.octopus_slots = [[] for _ in range(my_predbat.num_cars)]
        my_predbat.dispatch_timeline_pending = []
        losses["car_charging_loss"] = 1.0
        logged.clear()
        my_predbat.fetch_sensor_data_cars(save=False)
        car_warnings = [line for line in logged if "car_charging_loss is set to" in line]
        assert round(my_predbat.car_charging_loss, 6) == 0.01, "fetch_sensor_data_cars() should clamp car_charging_loss 1.0 to efficiency 0.01, got {}".format(my_predbat.car_charging_loss)
        assert len(car_warnings) == 1 and "car_charging_loss is set to 1.0, outside 0-0.99 so using 0.99" in car_warnings[0], "car_charging_loss 1.0 should warn with the clamp, got {}".format(car_warnings)
        losses["car_charging_loss"] = 0.08
        logged.clear()
        my_predbat.fetch_sensor_data_cars(save=False)
        car_warnings = [line for line in logged if "car_charging_loss is set to" in line]
        assert round(my_predbat.car_charging_loss, 6) == 0.92 and car_warnings == [], "car_charging_loss 0.08 should give 0.92 without a warning, got {} {}".format(my_predbat.car_charging_loss, car_warnings)

        # The entities themselves stop at LOSS_SETTING_MAX, so the HA slider cannot reach the clamp in the first place
        maxima = {item["name"]: item.get("max") for item in my_predbat.CONFIG_ITEMS if item["name"] in names + ["car_charging_loss"]}
        assert maxima == {name: LOSS_SETTING_MAX for name in names + ["car_charging_loss"]}, "loss entities should have max {}, got {}".format(LOSS_SETTING_MAX, maxima)
    finally:
        my_predbat.get_arg = original_get_arg
        my_predbat.log = original_log
        my_predbat.fetch_config_options()
        my_predbat.loss_setting_warned = {}

    print("OK: test_loss_settings_clamped")
    return False
