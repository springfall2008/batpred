# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import os
import time
import sys
import glob
import argparse
import random
import tempfile
from datetime import timedelta

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# The environment as the caller gave it. Importing predbat sets default BLAS thread counts, which worker_environment()
# would otherwise take for the caller's own and give every --jobs worker instead of its share of the cores
CALLER_ENVIRONMENT = dict(os.environ)

from predbat import PredBat
from tests.test_infra import FIXTURE_MINUTES_NOW, TestHAInterface, set_plot_enabled
from tests.test_compute_metric import run_compute_metric_tests
from tests.test_pv90 import run_pv90_tests
from tests.test_performance_tweaks import run_performance_tweaks_tests
from tests.test_perf import run_perf_test
from tests.test_model import run_model_tests
from tests.test_plot import run_plot_tests
from tests.test_predict_pv_power import run_predict_pv_power_tests
from tests.test_dashboard_device_class import test_dashboard_device_class, test_dashboard_attribute_keys
from tests.test_inverter_config_sensor import test_inverter_config_sensor
from tests.test_solar_surplus import run_solar_surplus_tests
from tests.test_kernel_parity import run_kernel_parity_tests, run_model_kernel_tests
from tests.test_fleet_power_curves import test_fleet_demand_sequence, test_fleet_power_curves, test_fleet_power_curves_log, test_fleet_power_curves_prediction, test_fleet_power_curves_kernel, test_fleet_static_cache
from tests.test_fleet_power_curves_edge import test_fleet_config_options, test_fleet_debug_dump, test_fleet_demand_sequence_random, test_fleet_planner_on_off, test_fleet_power_curves_edge, test_fleet_power_curves_options, test_fleet_reserve_reachable
from tests.test_prediction_batch import run_prediction_batch_tests
from tests.test_kernel_static_cache import run_kernel_static_cache_tests
from tests.test_prediction_release_caches import run_prediction_release_caches_tests
from tests.test_execute import run_execute_tests
from tests.test_inverter_rate_no_entity import run_inverter_rate_no_entity_tests, run_inverter_rate_no_entity_execute_tests, run_inverter_rate_no_entity_execute_10kw_tests
from tests.test_solis_rc_template import run_solis_rc_template_tests
from tests.test_execute_multi_inverter_status import test_multi_inverter_status
from tests.test_load_car_energy import test_load_car_energy_warns_when_configured_entity_has_no_data
from tests.test_predheat import (
    test_predheat,
    test_predheat_smart_thermostat,
    test_predheat_pr5767_regressions,
    test_predheat_optional_energy_history,
    test_predheat_temperature_units,
    test_predheat_volume_temp,
    test_predheat_volume_temp_persistence,
    test_predheat_heat_to_temp_off_marker,
)
from tests.test_predheat_climate_scheduler import test_predheat_climate_scheduler
from tests.test_debug_enable_auto_scope import test_debug_enable_auto_scope
from tests.test_temperature_units import test_temperature_unit_conversion
from tests.test_charge_hold import run_charge_hold_tests
from tests.test_octopus_slots import run_load_octopus_slots_tests, run_octopus_slot_max_default_tests
from tests.test_multi_car_iog import run_multi_car_iog_tests
from tests.test_octopus_smart_control import run_octopus_smart_control_tests
from tests.test_octopus_smart_control_switch import test_octopus_smart_control_switch
from tests.test_car_manual_soc import run_car_manual_soc_tests
from tests.test_car_max_rate import run_car_max_rate_tests
from tests.test_car_soc import run_car_soc_tests
from tests.test_fetch_config_options import test_fetch_config_options, test_save_restore_options_are_per_engine
from tests.test_multi_inverter import run_inverter_multi_tests
from tests.test_heterogeneous_fleet import test_heterogeneous_fleet
from tests.test_balance_sim import run_balance_sim_matrix, run_balance_sim_tests
from tests.test_window2minutes import test_window2minutes
from tests.test_car_plan_windows import test_car_plan_windows
from tests.test_hass_watcher import test_hass_watcher
from tests.test_hass_timer import test_hass_timer
from tests.test_new_install_detection import test_new_install_detection
from tests.test_config_json_format import test_config_json_format
from tests.test_history_attribute import test_history_attribute
from tests.test_previous_value_provider import test_previous_value_provider
from tests.test_inverter import run_inverter_tests
from tests.test_basic_rates import test_basic_rates
from tests.test_clock import run_clock_tests
from tests.test_clock_change_day import test_clock_change_day
from tests.test_car_charging_sentence import test_car_charging_sentence
from tests.test_rate_export_max_forward_calc import test_rate_export_max_forward_calc
from tests.test_rate_min_forward_calc import test_rate_min_forward_calc
from tests.test_battery_rate_grid import run_battery_rate_grid_tests
from tests.test_battery_rate_grid_scan import run_battery_rate_grid_scan_tests
from tests.test_battery_rate_grid_update import run_battery_rate_grid_update_tests
from tests.test_find_battery_size import run_find_battery_size_tests
from tests.test_optimise_all_windows import run_optimise_all_windows_kernel_tests
from tests.test_optimise_solar import run_optimise_solar_tests
from tests.test_optimise_swap_charge import run_optimise_swap_charge_tests
from tests.test_optimise_export_with_charge import run_optimise_export_with_charge_tests
from tests.test_metric_series import run_metric_series_tests
from tests.test_optimise_swap_export import run_optimise_detailed_pass_tests, run_optimise_swap_export_tests
from tests.test_nordpool import run_nordpool_test
from tests.test_futurerate_auto import test_futurerate_auto
from tests.test_futurerate_agilepredict import test_futurerate_agilepredict
from tests.test_rate_band import test_rate_band
from tests.test_car_charging_smart import run_car_charging_smart_tests
from tests.test_battery_accuracy import run_battery_accuracy_tests
from tests.test_plugin_startup import test_plugin_startup_order
from tests.test_plugin_system import test_plugin_system
from tests.test_active_flag import test_active_flag
from tests.test_time_loop_guard import test_time_loop_guard
from tests.test_states_refresh_on_reconnect import test_states_refresh_on_reconnect, test_refresh_states_after_reconnect, test_ha_core_running
from tests.test_plan_execute_split import test_plan_execute_split
from tests.test_savings_bookkeeping import run_savings_bookkeeping_tests
from tests.test_component_health_status import (
    test_component_health_status,
    test_record_status_state_clamped,
    test_record_status_under_warning,
    test_record_status_concurrent,
    test_record_status_reset_locked,
    test_record_status_after_comparison,
    test_record_status_run_state,
    test_record_status_icon,
)
from tests.test_optimise_levels import run_optimise_levels_tests
from tests.test_trim_export import run_trim_export_tests
from tests.test_plan_tiebreak import run_plan_tiebreak_tests
from tests.test_plan_preclip import run_plan_preclip_tests
from tests.test_clip_exposure import run_clip_exposure_tests
from tests.test_plugin_pages import run_plugin_pages_tests
from tests.test_plugin_pages_modern import run_plugin_pages_modern_tests
from tests.test_replay_manual_times import run_replay_manual_times_tests
from tests.test_plan_version_replace import run_plan_version_replace_tests
from tests.test_plan_charge_keep import run_plan_charge_keep_tests
from tests.test_record_length import run_record_length_tests
from tests.test_charge_soc_step import run_charge_soc_step_tests
from tests.test_pv_calibration import run_pv_calibration_tests
from tests.test_pv_calibration_clipping import run_pv_calibration_clipping_tests
from tests.test_pv_calibration_scan import run_pv_calibration_scan_tests
from tests.test_pv_calibration_update import run_pv_calibration_update_tests
from tests.test_pv_calibration_day_scaling import run_pv_calibration_day_scaling_tests
from tests.test_export_commitment import run_export_commitment_tests
from tests.test_export_threshold_per_step import run_export_threshold_per_step_tests
from tests.test_export_gate_nominal import run_export_gate_nominal_tests
from tests.test_min_export_length import run_min_export_length_tests
from tests.test_export_oncharge_slot import run_export_oncharge_slot_tests
from tests.test_band_hold_penalty import run_band_hold_penalty_tests
from tests.test_optimise_export_copy import run_optimise_export_copy_tests
from tests.test_energydataservice import run_energydataservice_tests
from tests.test_iboost import run_iboost_smart_tests
from tests.test_alert_feed import test_alert_feed
from tests.test_solax import run_solax_tests
from tests.test_sigenergy import run_sigenergy_tests
from tests.test_stromligning import test_stromligning
from tests.test_single_debug import run_single_debug
from tests.replay_forward import replay_forward, summarise, chart_replay, soc_rms_error, parse_override, capture_log, write_replay_json, outcome_summary, format_outcome_table, outcome_filename, PV_OUTCOMES
from tests.test_replay_forward import run_replay_forward_tests
from tests.test_dummy_inverter import run_dummy_inverter_tests
from tests.test_saving_session import (
    test_saving_session,
    test_saving_session_null_octopoints,
    test_octopus_free_session_null_code,
    test_kraken_flextras_free_electricity,
    test_saving_session_notify_config,
    test_saving_session_malformed_first_joined_event,
    test_saving_session_default_rate,
    test_saving_session_axle_conflict,
    test_saving_session_join_service_fallback,
    test_trigger_callback_success_signal,
    test_saving_session_auto_join_toggle,
    test_saving_session_custom_entity_no_rewrite_match,
    test_saving_session_zero_rate_skip,
    test_saving_session_min_octopoints_threshold,
    test_saving_session_entity_regex_power_rename,
    test_templates_ship_octopus_free_session,
    test_templates_do_not_watch_octopus_saving_session,
    test_saving_session_select_entity_join_defers_notify,
    test_saving_session_zero_octopoints_joined_is_free_slot,
    test_saving_session_legacy_html_fallback,
    test_saving_session_flexibility_api_payload,
    test_saving_session_fetch_fallback_and_malformed,
    test_saving_session_load_slot_injection,
)
from tests.test_secrets import run_secrets_tests
from tests.test_env_config import run_env_config_tests
from tests.test_ge_cloud import test_ge_cloud
from tests.test_teslemetry import test_teslemetry
from tests.test_teslemetry_car_hold import run_teslemetry_car_hold_tests
from tests.test_teslemetry_sim import run_teslemetry_sim_tests
from tests.test_teslemetry_soc_estimate import run_teslemetry_soc_estimate_tests
from tests.test_compare import test_compare
from tests.test_gateway import run_gateway_tests
from tests.test_axle import test_axle
from tests.test_db_manager import test_db_manager
from tests.test_hahistory import run_hahistory_tests
from tests.test_hainterface_state import run_hainterface_state_tests
from tests.test_hainterface_api import run_hainterface_api_tests
from tests.test_hainterface_service import run_hainterface_service_tests
from tests.test_hainterface_lifecycle import run_hainterface_lifecycle_tests
from tests.test_hainterface_websocket import run_hainterface_websocket_tests
from tests.test_hainterface_owned_controls import run_hainterface_owned_controls_tests
from tests.test_history_chunking import run_history_chunking_tests
from tests.test_web_if import run_test_web_if
from tests.test_web_apps_edit import run_web_apps_api_tests, run_web_apps_edit_tests, run_web_apps_filter_tests
from tests.test_web_lazy_pages import run_web_lazy_pages_tests
from tests.test_web_curves_chart import run_web_curves_chart_tests
from tests.test_web_chart_currency import test_rates_chart_series_names_use_currency_symbol, test_pv_chart_forecast_history_is_uncalibrated, test_currency_code
from tests.test_currency_scale import run_currency_scale_tests
from tests.test_web_debug_history_routes import test_web_debug_history_routes
from tests.test_agent_tools import run_agent_tools_tests
from tests.test_chat_store import run_chat_store_tests
from tests.test_chat_tools import run_chat_tools_tests
from tests.test_chat import run_chat_tests
from tests.test_web_chat import run_web_chat_tests
from tests.test_web_mcp import run_web_mcp_tests
from tests.test_web_mcp_auth import run_web_mcp_auth_tests
from tests.test_jwt_hs256 import run_jwt_hs256_tests
from tests.test_web_auth import run_web_auth_tests
from tests.test_userinterface import run_userinterface_tests
from tests.test_web import run_web_tests
from tests.test_debug_history_client_js import test_debug_history_client_js
from tests.test_plan_staleness_js import test_plan_staleness_js
from tests.test_plan_totals_js import test_plan_totals_js
from tests.test_plan_sticky_header import test_plan_sticky_header
from tests.test_metrics_dashboard_soc_refresh import test_soc_chart_center_text_reads_live_data
from tests.test_metrics_dashboard_cost_colours import test_metrics_dashboard_cost_colours, test_plan_page_uses_shared_money_helper, test_metrics_publish_adjusted_predbat_saving
from tests.test_web_functions import run_web_functions_tests, run_web_logo_image_tests, run_web_dark_mode_preference_tests, run_web_internals_css_tests, run_web_page_refresh_tests
from tests.test_web_power_flow import run_web_power_flow_tests
from tests.test_web_theme import run_web_theme_tests
from tests.test_web_house import run_web_house_tests
from tests.test_web_security import run_web_security_tests
from tests.test_web_curve_data import run_web_curve_data_tests
from tests.test_web_discovery import run_web_discovery_tests
from tests.test_web_component_config import run_web_component_config_tests
from tests.test_web_components_layout import run_web_components_layout_tests
from tests.test_web_entity_history import run_web_entity_history_tests
from tests.test_web_classic_escaping import run_web_classic_escaping_tests
from tests.test_web_history_table import run_web_history_table_tests
from tests.test_web_charts import run_web_charts_tests
from tests.test_web_pv_calibration_chart import run_web_pv_calibration_chart_tests
from tests.test_web_chart_grouping import run_web_chart_grouping_tests
from tests.test_web_entity_unit_resolution import run_web_entity_unit_resolution_tests
from tests.test_web_attributes_history import run_web_attributes_history_tests
from tests.test_web_annual import (
    test_web_annual,
    test_web_annual_api,
    test_web_annual_compare_page,
    test_web_annual_error_isolation,
    test_web_annual_fast_mode,
    test_web_annual_form,
    test_web_annual_pages,
    test_web_annual_plan_route,
    test_web_annual_post_numeric_coercion,
    test_web_annual_results,
    test_web_annual_routes,
    test_web_annual_routes_registered,
    test_web_annual_run_refuses_while_running,
    test_web_annual_store_failure_surfaces,
    test_web_annual_terminal_state,
    test_web_annual_validation_error_preserves_input,
)
from tests.test_window import run_window_sort_tests, run_intersect_window_tests, run_clone_windows_tests, run_window_cache_tests
from tests.test_trial_memo import run_trial_memo_tests
from tests.test_batch_job_packing import run_batch_job_packing_tests
from tests.test_kernel_rounding import run_kernel_rounding_tests
from tests.test_hit_charge_cache import run_hit_charge_cache_tests
from tests.test_levels_block_replay import run_levels_block_replay_tests
from tests.test_window_selection import run_window_selection_tests
from tests.test_export_encoding import run_export_encoding_tests
from tests.test_export_more_solar_warning import run_export_more_solar_warning_tests
from tests.test_find_charge_rate import test_rate_grid_ceiling, test_find_charge_rate, test_find_charge_rate_pv_overlap, test_find_charge_rate_string_temperature, test_find_charge_rate_string_charge_curve
from tests.test_manual_api import run_test_manual_api
from tests.test_manual_soc import run_test_manual_soc
from tests.test_manual_soc_max import run_test_manual_soc_max
from tests.test_manual_times import run_test_manual_times
from tests.test_manual_select import run_test_manual_select
from tests.test_minute_array import test_minute_array
from tests.test_minute_data import test_minute_data, test_minute_data_load, test_minute_data_no_smoothing_backwards, test_minute_data_no_smoothing_forward, test_minute_data_held_counter, test_minute_data_rebased_counter_step
from tests.test_minute_data_import_export import test_minute_data_import_export
from tests.test_minute_data_local_midnight import test_minute_data_local_midnight
from tests.test_faq_recorder_config import test_faq_recorder_config
from tests.test_docs_marketplace import test_docs_marketplace
from tests.test_docs_time_window import test_docs_time_window
from tests.test_docs_solax_mode8 import test_docs_solax_mode8
from tests.test_docs_tesla_token_parts import test_docs_tesla_token_parts
from tests.test_plan_card_soc_symbols import test_plan_card_soc_symbols
from tests.test_plan_curtail_colour import test_plan_curtail_colour
from tests.test_plan_curtail_control import test_plan_curtail_control
from tests.test_minute_data_state import test_minute_data_state
from tests.test_minute_data_copy import run_minute_data_copy_tests
from tests.test_format_time_ago import test_format_time_ago
from tests.test_str2time import test_str2time
from tests.test_override_time import test_get_override_time_from_string
from tests.test_units import run_test_units
from tests.test_previous_days_modal import test_previous_days_modal_filter
from tests.test_load_forecast_history import test_load_forecast_history
from tests.test_holiday_mode import test_holiday_mode
from tests.test_heating_load import test_heating_load
from tests.test_inday_adjustment_carry import test_inday_adjustment_carry
from tests.test_filtered_load_minute import test_filtered_load_minute
from tests.test_load_exclude_energy import test_load_exclude_energy
from tests.test_fill_load_from_power import run_all_tests as test_fill_load_from_power
from tests.test_fill_load_from_history import run_all_tests as test_fill_load_from_history
from tests.test_fetch_pv_forecast import run_all_tests as test_fetch_pv_forecast
from tests.test_octopus_free import test_octopus_free
from tests.test_octopus_url_cache import test_octopus_url_cache
from tests.test_prune_today import test_prune_today
from tests.test_cumulative import test_get_now_from_cumulative
from tests.test_octopus_url import test_octopus_url
from tests.test_octopus_cache import test_octopus_cache_wrapper
from tests.test_octopus_events import test_octopus_events_wrapper
from tests.test_octopus_refresh_token import test_octopus_refresh_token_wrapper
from tests.test_octopus_misc import test_octopus_misc_wrapper
from tests.test_octopus_read_response import test_octopus_read_response_wrapper
from tests.test_octopus_read_response_retry import test_octopus_read_response_retry_wrapper
from tests.test_octopus_saving_event_type import test_octopus_saving_event_type
from tests.test_saving_baseline import run_saving_baseline_tests
from tests.test_octopus_waf_block import test_octopus_waf_block_wrapper
from tests.test_octopus_catalogue_cache import test_octopus_catalogue_cache_wrapper
from tests.test_octopus_rate_limit import test_octopus_rate_limit_wrapper
from tests.test_octopus_backoff import test_octopus_backoff_wrapper
from tests.test_octopus_mint_block_recovery import test_octopus_mint_block_recovery_wrapper
from tests.test_octopus_logging import test_octopus_logging_wrapper
from tests.test_octopus_fetch_previous_dispatch import test_octopus_fetch_previous_dispatch_wrapper
from tests.test_octopus_intelligent_devices import test_octopus_intelligent_devices_wrapper
from tests.test_octopus_sensor_due import test_octopus_sensor_due_wrapper
from tests.test_octopus_day_night_rates import test_octopus_day_night_rates_wrapper
from tests.test_octopus_tou_windows import test_octopus_tou_windows_wrapper
from tests.test_basic_rates_utc import test_basic_rates_utc
from tests.test_fetch_octopus_rates import test_fetch_octopus_rates
from tests.test_fetch_spot_rates import test_fetch_spot_rates, test_octopus_auto_rates, test_rate_sources, test_fetch_rate_sources, test_auto_config_precedence
from tests.test_fetch_tariffs import test_fetch_tariffs
from tests.test_fetch_url_cached import test_fetch_url_cached
from tests.test_load_free_slot import test_load_free_slot
from tests.test_car_charging_now import test_car_charging_now
from tests.test_car_charging_plan_enable import test_car_charging_plan_enable
from tests.test_octopus_charge_target import test_octopus_charge_target
from tests.test_octopus_slots_change import test_octopus_slots_change
from tests.test_dynamic_load import test_dynamic_load_car_slot_cancellation, test_dynamic_load_high_load_baseline, test_dynamic_load_high_live_confirm
from tests.test_dynamic_load_car import test_dynamic_load_car_not_charging
from tests.test_octopus_dispatch_hold import test_octopus_dispatch_hold
from tests.test_dispatch_billing_window import test_dispatch_billing_window
from tests.test_iog_cap_cost_today import test_iog_cap_cost_today
from tests.test_today_cost_car_clamp import test_today_cost_car_clamp
from tests.test_octopus_feed_withdrawn import test_octopus_feed_withdrawn
from tests.test_fox_api import run_fox_api_tests
from tests.test_deye_const import run_deye_const_tests
from tests.test_deye_config import run_deye_config_tests
from tests.test_deye_api import run_deye_api_tests
from tests.test_deye_oauth import run_deye_oauth_tests
from tests.test_deye_control import run_deye_control_tests
from tests.test_tou_schedule import run_tou_schedule_tests
from tests.test_deye_publish import run_deye_publish_tests
from tests.test_deye_storage import run_deye_storage_tests
from tests.test_sunsynk_const import run_sunsynk_const_tests
from tests.test_sunsynk_auth import run_sunsynk_auth_tests
from tests.test_sunsynk_api import run_sunsynk_api_tests
from tests.test_sunsynk_control import run_sunsynk_control_tests
from tests.test_control_ledger import run_control_ledger_tests
from tests.test_control_monitor import run_control_monitor_tests
from tests.test_sunsynk_publish import run_sunsynk_publish_tests
from tests.test_sunsynk_storage import run_sunsynk_storage_tests
from tests.test_sunsynk_config import run_sunsynk_config_tests
from tests.test_discovery_config import run_discovery_config_tests
from tests.test_sunsynk_parallel import run_sunsynk_parallel_tests
from tests.test_alphaess_const import run_alphaess_const_tests
from tests.test_hanchu_const import run_hanchu_const_tests
from tests.test_hanchu_config import run_hanchu_config_tests
from tests.test_hanchu_api import run_hanchu_api_tests
from tests.test_hanchu_control import run_hanchu_control_tests
from tests.test_hanchu_publish import run_hanchu_publish_tests
from tests.test_hanchu_cli import run_hanchu_cli_tests
from tests.test_growatt import run_growatt_tests
from tests.test_alphaess_api import run_alphaess_api_tests
from tests.test_alphaess_config import run_alphaess_config_tests
from tests.test_alphaess_publish import run_alphaess_publish_tests
from tests.test_alphaess_control import run_alphaess_control_tests
from tests.test_alphaess_storage import run_alphaess_storage_tests
from tests.test_enphase_api import run_enphase_api_tests
from tests.test_solcast import run_solcast_tests
from tests.test_open_meteo import run_open_meteo_tests
from tests.test_solar_model import test_solar_model
from tests.test_annual_profiles import test_annual_profiles
from tests.test_annual_http import test_annual_http
from tests.test_annual_load import test_annual_load, test_annual_load_octopus, test_annual_load_shapes, test_annual_load_octopus_http
from tests.test_annual_weather import test_annual_weather, test_annual_weather_orientation_cache, test_annual_weather_window
from tests.test_annual_tariff import test_annual_tariff
from tests.test_octopus_domain import test_octopus_domain
from tests.test_packed_rates import test_packed_rates
from tests.test_rate_add_io_slots import run_rate_add_io_slots_tests
from tests.test_iog_car_need_gate import run_iog_car_need_gate_tests
from tests.test_iog_charge_skew import run_iog_charge_skew_tests
from tests.test_iog_bird_in_hand import run_iog_bird_in_hand_tests
from tests.test_iog_early_slot_flat_battery import run_iog_early_slot_flat_battery_tests
from tests.test_multi_car_load import run_multi_car_load_tests
from tests.test_site_import_limit import run_site_import_limit_tests
from tests.test_dispatch_timeline import run_dispatch_timeline_tests
from tests.test_log_rotation import run_log_rotation_tests
from tests.test_battery_curve_keys import run_battery_curve_keys_tests
from tests.test_balance_inverters import run_balance_inverters_tests
from tests.test_balance_pure import run_balance_pure_tests
from tests.test_utils_allocate import run_allocate_export_tests
from tests.test_utils_nested_yaml import run_update_nested_yaml_tests
from tests.test_octopus_download_rates import test_octopus_download_rates_wrapper
from tests.test_integer_config import (
    test_integer_config_entities,
    test_expose_config_preserves_integer,
    test_config_item_range_clamp,
    test_config_item_step_min_max_types_consistent,
    test_get_ha_config_normalises_int_default_for_fractional_step,
    test_metric_battery_cycle_fractional_value_not_truncated,
    test_metric_battery_value_scaling_step_resolves_export_margin,
    test_float_declared_keys_never_read_with_int_default,
    test_component_arg_specs_resolve_float_declared_keys_as_float,
)
from tests.test_predbat_metrics_data_age import test_data_age_metrics_round_trip
from tests.test_predbat_metrics_noop import test_predbat_metrics_noop
from tests.test_metrics_dashboard_control_conflicts import test_control_conflicts_metrics_round_trip, test_control_conflicts_dashboard_renders_section
from tests.test_metrics_dashboard_control_failures import test_control_failures_metrics_round_trip, test_control_failures_dashboard_renders_section
from tests.test_validate_config import test_validate_config, test_validate_config_retry, test_validate_config_secrets
from tests.test_apps_schema_descriptions import run_apps_schema_descriptions_tests
from tests.test_get_arg_missing_index import test_get_arg_missing_index_uses_default_quietly
from tests.test_get_arg_combine_units import test_get_arg_combine_units
from tests.test_plan_json_rate_adjust import run_test_plan_json_rate_adjust
from tests.test_plan_why_reason import run_test_plan_why_reason
from tests.test_plan_scenarios import run_test_plan_scenarios
from tests.test_plan_scenario_summary import run_test_plan_scenario_summary
from tests.test_rate_replicate_missing_slots import test_rate_replicate
from tests.test_find_charge_window import test_find_charge_window
from tests.test_fetch_pv_mid_cycle import test_fetch_pv_mid_cycle
from tests.test_fetch_no_load_source import test_fetch_no_load_source, test_fetch_extra_load_forecast
from tests.test_fetch_ge_cloud_load_source import test_fetch_ge_cloud_load_source, test_fetch_ge_cloud_download_tail
from tests.test_fetch_historical_paths import test_fetch_historical_paths
from tests.test_fetch_sensor_data import test_fetch_sensor_data
from tests.test_set_rate_thresholds import run_set_rate_thresholds_tests
from tests.test_export_block_cheap_import import run_export_block_cheap_import_tests
from tests.test_random_scenarios import (
    generate_scenarios,
    save_scenarios,
    run_scenarios_from_file,
    compare_results,
    profile_scenario,
    run_random_scenario_tests,
    run_random_scenario_reapply_tests,
    run_random_scenario_metric_tests,
    run_random_scenario_dawn_surplus_tests,
    run_random_scenario_axle_precharge_tests,
    run_random_scenario_generator_tests,
)
from tests import network_guard
from tests.test_network_guard import test_network_guard
from tests.test_debug_yaml_cache import test_debug_yaml_cache
from tests.test_debug_yaml_safe_load import run_debug_yaml_safe_load_tests
from tests.test_gecloud_budget import run_gecloud_budget_harness_tests, run_gecloud_api_budget
from tests.test_gecloud_restart import run_gecloud_restart_tests
from tests.test_carbon import test_carbon
from tests.test_storage import test_storage
from tests.test_plan_persistence import test_plan_persistence
from tests.test_github import test_github, test_update_options_are_per_engine
from tests.test_download import test_download
from tests.test_ohme import test_ohme
from tests.test_givtcp_component import test_givtcp_component
from tests.test_debug_yaml_scope import run_debug_yaml_scope_tests
from tests.test_debug_yaml_series_writer import test_debug_yaml_series_writer
from tests.test_log_replay_inputs import run_log_replay_inputs_tests
from tests.test_replay_roundtrip import run_replay_roundtrip_tests, run_replay_roundtrip_day_tests, run_replay_pv_outcome_tests
from tests.test_memory_release import run_memory_release_tests
from tests.test_inverter_write_poll import run_inverter_write_poll_tests
from tests.test_givtcp_rest import run_givtcp_rest_tests
from tests.test_myenergi import test_myenergi
from tests.test_wallbox import test_wallbox
from tests.test_hypervolt import test_hypervolt
from tests.test_car_charger_control import run_car_charger_control_tests
from tests.test_car_cancel import run_car_cancel_tests
from tests.test_component_base import test_component_base_all
from tests.test_components import test_components_all
from tests.test_openblas_env import test_openblas_env
from tests.test_coordinator import test_coordinator_all
from tests.test_bindings import test_bindings_all
from tests.test_car_bindings import run_car_bindings_tests
from tests.test_discovery_cars import run_discovery_cars_tests
from tests.test_discovery_contract import run_discovery_contract_tests
from tests.test_discovery_catalogue import test_discovery_catalogue_all
from tests.test_discovery_automatic import test_discovery_automatic_all
from tests.test_mock_base import test_mock_base_all
from tests.test_solis import run_solis_tests
from tests.test_load_ml import test_load_ml
from tests.test_load_ml_component import test_load_ml_component
from tests.test_load_ml_component_quick import test_load_ml_component_quick
from tests.test_load_predictor_quick import test_load_predictor_quick
from tests.test_annual_quick import test_annual_quick
from tests.test_load_ml_rollout import run_load_ml_rollout_tests
from tests.test_ml_memory import run_ml_memory_tests
from tests.test_ml_training_bitwise import run_ml_training_bitwise_tests
from tests.test_ml_lean_inference import run_ml_lean_inference_tests
from tests.test_ml_training_perf import run_ml_training_perf_tests
from tests.test_temperature import test_temperature
from tests.test_http_sync import run_http_sync_tests
from tests.test_battery_temperature_fetch import (
    test_battery_temperature_fetch,
    test_battery_temperature_fetch_average,
    test_battery_temperature_history_stuck_warning,
    test_battery_temperature_history_stuck_warning_fetch,
    test_battery_temperature_history_stuck_warning_once,
    test_templates_set_battery_temperature_history,
)
from tests.test_oauth_mixin import run_oauth_mixin_tests
from tests.test_fox_oauth import run_fox_oauth_tests
from tests.test_band_rate_text import test_band_rate_text
from tests.test_rate_text_scan import test_rate_text_scan
from tests.test_kraken import run_kraken_tests
from tests.test_kraken_auth_mixin import run_kraken_auth_mixin_tests
from tests.test_kraken_key import run_kraken_key_tests
from tests.test_clip_export_slots import run_clip_export_slots_tests
from tests.test_manual_overrides import run_manual_overrides_tests
from tests.test_charge_freeze_only import run_charge_freeze_only_tests
from tests.test_prune_dead_slots import run_prune_dead_slots_tests
from tests.test_export_floor import run_export_floor_tests
from tests.test_plan_pv10_hedge import run_plan_pv10_hedge_tests
from tests.test_plan_freeze_export_fallback import run_plan_freeze_export_fallback_tests
from tests.test_plan_dark_freeze import run_plan_dark_freeze_tests
from tests.test_clip_charge_slots import run_clip_charge_slots_tests
from tests.test_discard_unused_charge_slots import run_discard_unused_charge_slots_tests
from tests.test_discard_unused_export_slots import run_discard_unused_export_slots_tests
from tests.test_marginal_costs import test_marginal_costs
from tests.test_savings_stability import test_savings_stability
from tests.test_calculate_yesterday import test_calculate_yesterday
from tests.test_history_days import run_history_days_tests
from tests.test_billing import run_billing_tests
from tests.test_billing_client_js import test_billing_client_js
from tests.test_cloud_modulation import run_cloud_modulation_tests
from tests.test_load_today_comparison import test_load_today_comparison
from tests.test_annual_config import test_annual_config
from tests.test_annual_bootstrap import test_annual_bootstrap
from tests.test_annual_sampling import test_annual_sampling
from tests.test_annual_weekday_sampling import test_annual_weekday_sampling
from tests.test_annual_interpolate import test_annual_fast_mode_assembly, test_annual_interpolate
from tests.test_annual_curve_reference import test_annual_curve_reference
from tests.test_annual_scenarios import test_annual_scenarios
from tests.test_annual_results import test_annual_results
from tests.test_annual_integration import test_annual_integration
from tests.test_annual_cli import test_annual_cli, test_annual_cli_fast_flag, test_annual_cli_machine, test_annual_cli_machine_end_to_end, test_annual_cli_export_compare_flags, test_annual_cli_apply_cli_overrides_config_shapes
from tests.test_annual_cli import test_annual_cli_export_compare_table
from tests.test_annual_cli import test_annual_cli_export_compare_table_partial_failure, test_annual_cli_export_compare_table_baseline_fallback, test_annual_cli_export_compare_table_months_requested_wording
from tests.test_annual_job import test_annual_job, test_annual_job_error_paths
from tests.test_tariff_catalogue import test_tariff_catalogue
from tests.test_annual_store import test_annual_store
from tests.test_annual_costs import test_annual_costs
from tests.test_annual_export_sweep import (
    test_annual_export_sweep,
    test_annual_export_sweep_card_shape,
    test_annual_export_sweep_dno_region,
    test_annual_export_sweep_rates_synthesised,
    test_annual_export_sweep_run,
    test_annual_export_sweep_tariff_threading,
    test_annual_export_sweep_baseline_fallback,
)
from tests.test_annual_run import test_annual_run_single, test_annual_run_fast_mode, test_annual_run_weather, test_annual_run_day_failures, test_annual_run_day_plans, test_annual_run_load_source
from tests.test_debug_history import test_debug_history
from tests.select_tests import choose_tests, order_longest_first
from tests.run_parallel import AUTO_JOBS, BLAS_THREAD_VARIABLES, Progress, gate_worker_coverage, load_timings, merge_timings, progress_line, resolve_jobs, run_workers, usable_cpus, worker_commands, worker_environment, worker_timings_paths, write_timings
from utils import available_cpu_count
from tests.test_select_tests import test_select_tests
from tests.test_run_parallel import test_run_parallel
from tests.test_debug_history_capture import test_debug_history_capture, test_debug_history_capture_slot_alignment, test_debug_history_count_range
from tests.test_additional_load_forecast import run_additional_load_forecast_tests

# Mock the components and plugin system

KEEP_SCALE = 0.5

# How long each test takes, which --jobs uses to hand out the longest tests first. Refresh it with
# ./run_all --quick --jobs 1 --timings-out ../apps/predbat/tests/test_timings.json when the tests' run times have moved on
TIMINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "test_timings.json")


def run_debug_cases(my_predbat):
    """Run debug case files from the cases directory.

    my_predbat is deliberately unused: each case gets a freshly created instance instead. read_debug_yaml
    only restores the attributes its dump actually carries, so on a shared instance anything the dump omits
    inherits whatever the previous test happened to leave behind - which made these cases depend on test
    ordering, and made the plan produced here differ from the one `--debug <case>` produces standalone.
    Neither is a property a golden regression test can afford. Building the instance the same way the
    standalone path does makes the two agree and makes the result independent of what ran before.

    Every case replays with --redo, the supported route: a dump written since #4853 ships its PV and load
    step arrays empty, and the older cases, which carry them, give the same plans either way.
    """
    failed = False
    print("**** Running debug case files ****")

    total_calculate_plan_time = 0.0
    case_count = 0

    # Scan .yaml files in cases directory
    for filename in glob.glob("cases/*.yaml"):
        basename = os.path.basename(filename)
        pathname = os.path.dirname(filename)
        if basename == "random_scenarios.yaml":
            continue  # Skip the random scenarios template file
        case_predbat = create_predbat()
        test_failed = run_single_debug(basename, case_predbat, filename, pathname + "/" + basename + ".expected.json", redo=True, write_debug_dump=False)
        total_calculate_plan_time += getattr(case_predbat, "last_calculate_plan_time", 0.0)
        case_count += 1
        if test_failed:
            print(f"**** Debug case {basename}: FAILED ****")
            failed = True
            break
        else:
            print(f"**** Debug case {basename}: PASSED ****")

    if case_count:
        print("**** Debug cases calculate_plan total time: {} seconds across {} case(s), average {} seconds ****".format(round(total_calculate_plan_time, 3), case_count, round(total_calculate_plan_time / case_count, 3)))

    return failed


def run_annual_integration_isolated(my_predbat):
    """Run the annual integration test against a freshly created instance.

    my_predbat is unused, for the same reason run_debug_cases ignores it: this test plans a year of
    sampled days against whatever state the shared instance is carrying, and never sets that state up
    itself. It used to be shielded by debug_cases running immediately before it and overwriting most of
    the instance from a debug dump; once debug_cases stopped mutating the shared instance, the ambient
    state it inherited instead made it 13x slower (34s -> 463s) without ever failing, which is exactly
    the kind of coupling a test suite should not have.
    """
    return test_annual_integration(create_predbat())


def run_window_cache_tests_isolated(my_predbat):
    """Run the window bounds cache tests against a freshly created instance.

    my_predbat is unused, for the same reason run_annual_integration_isolated ignores it: the last
    test in the group replays a full calculate_plan with the cache validator on, and the shared
    instance carries whatever planning state earlier tests left behind - enough that calculate_plan
    raises on it before the cache is ever exercised. A fresh instance is loaded from a debug dump
    inside the test so the replay is deterministic wherever it runs in the suite.
    """
    return run_window_cache_tests(create_predbat())


def run_trial_memo_tests_isolated(my_predbat):
    """Run the trial memo tests against a freshly created instance.

    my_predbat is unused for the reason run_window_cache_tests_isolated gives: the group ends by
    replaying full plans from debug dumps with the memo validator on, which needs complete and
    deterministic planning state rather than whatever earlier tests left on the shared instance.
    """
    return run_trial_memo_tests(create_predbat())


def run_batch_job_packing_tests_isolated(my_predbat):
    """Run the batch job packing tests against a freshly created instance.

    my_predbat is unused for the same reason as run_trial_memo_tests_isolated: the group replays full
    plans from debug dumps, which needs complete and deterministic planning state.
    """
    return run_batch_job_packing_tests(create_predbat())


def run_kernel_rounding_tests_isolated(my_predbat):
    """Run the kernel result rounding tests against a freshly created instance.

    my_predbat is unused for the same reason as run_trial_memo_tests_isolated: the group replays full
    plans from debug dumps, which needs complete and deterministic planning state.
    """
    return run_kernel_rounding_tests(create_predbat())


def create_predbat():
    my_predbat = PredBat()
    my_predbat.states = {}
    my_predbat.reset()
    my_predbat.update_time()
    # update_time() takes the clock from the host, so the same module used to behave differently
    # standalone and in the suite - a suite run sat at reset_inverter's noon residue while a
    # standalone run inherited the wall clock, and a time-of-day-dependent test could pass one way
    # and fail the other (#5026). Pin the fixture clock here instead, now_utc from midnight_utc so
    # the two stay consistent, the same way the scenario loader pins a scenario's own clock
    # (test_random_scenarios.py apply_random_scenario). Only minutes_now and now_utc are pinned
    # here - update_time() has already taken midnight_utc and now_utc_real from the host clock
    # and they are left alone. Modules that want more still pin and hand their clock back
    # themselves, but no module inherits the wall clock into those two fields any more.
    my_predbat.minutes_now = FIXTURE_MINUTES_NOW
    my_predbat.now_utc = my_predbat.midnight_utc + timedelta(minutes=FIXTURE_MINUTES_NOW)
    my_predbat.ha_interface = TestHAInterface()
    my_predbat.ha_interface.base = my_predbat
    my_predbat.ha_interface.history_enable = False
    my_predbat.auto_config()
    # inverter_type no longer defaults to GE, so name it once for every test that never set one
    my_predbat.args["inverter_type"] = ["GE"]
    my_predbat.load_user_config()
    my_predbat.fetch_config_options()
    my_predbat.forecast_minutes = 24 * 60
    my_predbat.ha_interface.history_enable = True
    my_predbat.expose_config("plan_debug", True)
    return my_predbat


def run_log_replay(my_predbat, args, overrides, pv_outcome=None, suffix=None):
    """Replay args.replay_log forwards from args.debug_file on my_predbat, write the JSON and chart asked for, and print the summary.

    pv_outcome (from --replay_pv_outcome) simulates the battery with that PV; suffix, when several outcomes are
    replayed in one run, is added to the JSON and chart filenames so each keeps its own. Returns the outcome
    summary of a simulated replay (outcome_summary), or None.
    """
    simulate = args.replay_simulate or pv_outcome is not None
    replay_lines = []
    if args.replay_json:
        capture_log(my_predbat, replay_lines)
    rows = replay_forward(my_predbat, args.debug_file, args.replay_log, until=args.replay_until, simulate=simulate, overrides=overrides, pv_outcome=pv_outcome)
    summary = outcome_summary(my_predbat, rows) if pv_outcome else None
    label = " ({} PV)".format(pv_outcome) if pv_outcome else ""
    if args.replay_json:
        with open(args.replay_log, errors="replace") as handle:
            live_lines = handle.readlines()
        meta = {"debug_file": args.debug_file, "log_file": args.replay_log, "mode": "simulated" if simulate else "exact", "until": args.replay_until, "overrides": overrides or {}}
        if pv_outcome:
            meta["pv_outcome"] = pv_outcome
            meta["outcome"] = summary
        filename = outcome_filename(args.replay_json, suffix)
        write_replay_json(filename, rows, live_lines, replay_lines, meta)
        print("Wrote replay JSON to {}".format(filename))
    if args.replay_chart:
        filename = outcome_filename(args.replay_chart, suffix)
        chart_replay(rows, filename, title="Replay of {} from {}{}".format(os.path.basename(args.replay_log), os.path.basename(args.debug_file), label))
        print("Wrote replay chart to {}".format(filename))
    for after in (False, True):
        if after and not any(row.get("after_version_change") for row in rows):
            break
        after_label = " after the version change" if after else ""
        replanned, identical, same_start = summarise(rows, after_version_change=after)
        print("Replay{}: adopted plans{} - of {} re-plans, {} identical to the log and {} with the same first export window start".format(label, after_label, replanned, identical, same_start))
        replanned, identical, same_start = summarise(rows, logged="logged_candidate", replayed="replayed_candidate", after_version_change=after)
        print("Replay{}: candidate plans{} - of {} re-plans, {} identical to the log and {} with the same first export window start".format(label, after_label, replanned, identical, same_start))
    rms = soc_rms_error(rows)
    if pv_outcome not in (None, "actual"):
        # The battery was fed different PV on purpose, so drifting from the logged SoC and plans is the point, not a fault
        print("Replay{}: SoC and plans are expected to differ from the log, as the battery was fed different PV".format(label))
    elif rms is not None:
        print("Replay{}: simulated SoC differs from the logged SoC by {:.2f}% RMS over {} runs".format(label, rms, len(rows)))
    return summary


def run_log_replays(my_predbat, args, overrides, new_instance=None, replay=None):
    """Replay args.replay_log once, or once per PV outcome with --replay_pv_outcome all, and return the outcome summaries.

    Each outcome after the first replays on a fresh instance from new_instance (create_predbat), so nothing one
    simulated day leaves behind reaches the next, and with several outcomes each run's files carry the outcome as a
    suffix. replay is run_log_replay, passed in by tests. Raises ValueError when --replay_pv_outcome is given without
    both --debug_file and --replay_log. Returns a list of (outcome, summary) for the replays that produced one.
    """
    new_instance = new_instance or create_predbat
    replay = replay or run_log_replay
    if args.replay_pv_outcome and not (args.debug_file and args.replay_log):
        raise ValueError("--replay_pv_outcome replays a log, so it needs both --debug_file and --replay_log")
    outcomes = list(PV_OUTCOMES) if args.replay_pv_outcome == "all" else [args.replay_pv_outcome]
    results = []
    for index, outcome in enumerate(outcomes):
        instance = my_predbat if index == 0 else new_instance()
        suffix = outcome if len(outcomes) > 1 else None
        summary = replay(instance, args, overrides, outcome, suffix)
        if summary is not None:
            results.append((outcome or "actual", summary))
    return results


def main():
    # The suite replays the same few debug dumps dozens of times; parse each once (see DEBUG_YAML_PARSE_CACHE)
    import userinterface

    userinterface.DEBUG_YAML_PARSE_CACHE = {}

    # Test registry - table of all available tests
    # Format: (name, function, description, slow)
    TEST_REGISTRY = [
        ("secrets", run_secrets_tests, "Secrets loading tests", False),
        ("select_tests", test_select_tests, "--test and -k test selection accepts function names and a test_ prefix", False),
        ("run_parallel", test_run_parallel, "--jobs shares the tests between workers in their own directories and prints a failed worker's log", False),
        ("env_config", run_env_config_tests, "Per-instance PREDBAT_APPS_FILE / PREDBAT_SECRETS_FILE config tests", False),
        ("export_encoding", run_export_encoding_tests, "Packed export limit encoding accessor tests", False),
        ("export_more_solar_warning", run_export_more_solar_warning_tests, "export_more_solar / set_export_freeze dependency warning tests", False),
        ("perf", run_perf_test, "Performance tests", False),
        ("model", run_model_tests, "Model tests", False),
        ("plot", run_plot_tests, "Failure plot display is opt-in (--plot) tests", False),
        ("predict_pv_power", run_predict_pv_power_tests, "predict_pv_power plan-interval scaling tests", False),
        ("dashboard_device_class", test_dashboard_device_class, "Dashboard sensor device_class regression tests (#3352)", False),
        ("dashboard_attribute_keys", test_dashboard_attribute_keys, "Dashboard sensor HA attribute keys spelt correctly, soc_kw_best_h* in kWh (#6388)", False),
        ("inverter_config_sensor", test_inverter_config_sensor, "Aggregated static prediction inputs published as sensor.<prefix>_inverter_config", False),
        ("solar_surplus", run_solar_surplus_tests, "Solar surplus power and force export slot sensor tests", False),
        ("model_kernel", run_model_kernel_tests, "Model tests run with the C++ prediction kernel enabled", False),
        ("kernel_parity", run_kernel_parity_tests, "C++ prediction kernel vs Python engine parity tests", False),
        ("fleet_power_curves", test_fleet_power_curves, "Derived multi-inverter power curves", False),
        ("fleet_power_curves_prediction", test_fleet_power_curves_prediction, "Derived multi-inverter curves reach the Prediction rate curves", False),
        ("fleet_power_curves_log", test_fleet_power_curves_log, "Fleet power curve logging", False),
        ("fleet_demand_sequence", test_fleet_demand_sequence, "Fleet demand sequence setting and drift-aware curves", False),
        ("fleet_power_curves_kernel", test_fleet_power_curves_kernel, "Fleet curves change a whole prediction run and the kernel agrees with the Python engine", False),
        ("fleet_static_cache", test_fleet_static_cache, "Fleet curves that depend on the load do not share the kernel static cache", False),
        ("fleet_config_options", test_fleet_config_options, "Fleet apps.yaml settings: missing, partial, full and wrong", False),
        ("fleet_demand_sequence_random", test_fleet_demand_sequence_random, "Random hostile demand_discharge_sequence values never raise", False),
        ("fleet_power_curves_edge", test_fleet_power_curves_edge, "Fleet curves for awkward fleets, drains and windows", False),
        ("fleet_power_curves_options", test_fleet_power_curves_options, "Fleet option on and off in the Prediction: one inverter, none, bad windows and sequences", False),
        ("fleet_reserve_reachable", test_fleet_reserve_reachable, "Fleet curves let the batteries run down to reserve and fill to full", False),
        ("fleet_debug_dump", test_fleet_debug_dump, "Debug dump still loads once fleet curves have been built", False),
        ("fleet_planner_on_off", test_fleet_planner_on_off, "Whole planner with the fleet option on and off on benchmark scenarios", True),
        ("prediction_batch", run_prediction_batch_tests, "Batched prediction fan-out tests", False),
        ("inverter", run_inverter_tests, "Inverter tests", False),
        ("inverter_rate_no_entity", run_inverter_rate_no_entity_tests, "Rate read-back for an inverter with no rate entity, sent as {power} (#3311)", False),
        ("inverter_rate_no_entity_execute", run_inverter_rate_no_entity_execute_tests, "execute_plan() sends this cycle's rate as {power} to a script-driven inverter (#3311, #5252)", False),
        ("inverter_rate_no_entity_execute_10kw", run_inverter_rate_no_entity_execute_10kw_tests, "As inverter_rate_no_entity_execute at 10kW: a low power charge after an export is not held at 0", False),
        ("solis_rc_template", run_solis_rc_template_tests, "solis_local template: holds put the RC select on force discharge at 0W (#6772)", False),
        ("execute", run_execute_tests, "Execute tests", False),
        ("multi_inverter_status", test_multi_inverter_status, "Multi-inverter headline status resolution tests (#4446)", False),
        ("load_car_energy", test_load_car_energy_warns_when_configured_entity_has_no_data, "car_charging_energy configured-but-empty warning tests (#4458 follow-up)", False),
        ("predheat", test_predheat, "Predheat scheduler and predheat_enable gate tests (#4670)", False),
        ("predheat_smart_thermostat", test_predheat_smart_thermostat, "Predheat smart thermostat pre-heat window tests", False),
        ("predheat_pr5767_regressions", test_predheat_pr5767_regressions, "Predheat fallback, hysteresis and COP regression tests (#5767)", False),
        ("predheat_optional_energy_history", test_predheat_optional_energy_history, "Predheat without optional energy history tests", False),
        ("predheat_temperature_units", test_predheat_temperature_units, "Predheat converts °F entities to °C and publishes in the internal sensor unit (#5153)", False),
        ("predheat_volume_temp", test_predheat_volume_temp, "Predheat volume temperature initialisation tests", False),
        ("temperature_units", test_temperature_unit_conversion, "Shared unit conversion handles temperatures, other units unchanged (#5153)", False),
        ("predheat_volume_temp_persistence", test_predheat_volume_temp_persistence, "Predheat persisted volume temperature range tests", False),
        ("predheat_heat_to_temp_off", test_predheat_heat_to_temp_off_marker, "Predheat heat_to_temp off-marker tests (#6078)", False),
        ("predheat_climate_scheduler", test_predheat_climate_scheduler, "Predheat Climate Scheduler regression tests", False),
        ("debug_enable_auto_scope", test_debug_enable_auto_scope, "debug_enable auto-disable-after-N-hours tests (#4438 review)", False),
        ("charge_hold", run_charge_hold_tests, "Charge freeze hold modelling tests", False),
        ("basic_rates", test_basic_rates, "Basic rates tests", False),
        ("clock", run_clock_tests, "update_time clock tests", False),
        ("clock_change_day", test_clock_change_day, "Today's figures and yesterday's on a clock-change day (GH#5760)", False),
        ("rate_min_forward_calc", test_rate_min_forward_calc, "Rate min forward calc tests", False),
        ("rate_export_max_forward_calc", test_rate_export_max_forward_calc, "Rate export max forward calc tests", False),
        ("window_sort", run_window_sort_tests, "Window sort tests", False),
        ("window2minutes", test_window2minutes, "Window to minutes tests", False),
        ("car_plan_windows", test_car_plan_windows, "parse_car_plan_windows year anchoring: New Year either side, long windows, leap day", False),
        ("car_charging_sentence", test_car_charging_sentence, "Plan details say the car is charging only when it reports charging (GH#3017)", False),
        ("hass_watcher", test_hass_watcher, "Standalone-mode file watcher tests (#4397/#4396)", False),
        ("hass_timer", test_hass_timer, "Standalone-mode scheduler keeps its pace across clock changes (#5770)", False),
        ("new_install_detection", test_new_install_detection, "New-install misdetection tests (Bug B, #4397/#4396, #3259, #3306)", False),
        ("config_json_format", test_config_json_format, "predbat_config.json written one setting per line and loads back", False),
        ("compute_metric", run_compute_metric_tests, "Compute metric tests", False),
        ("pv90", run_pv90_tests, "pv90 upside scenario tests", False),
        ("performance_tweaks", run_performance_tweaks_tests, "performance_tweaks toggle tests", False),
        ("minute_array", test_minute_array, "MinuteArray class tests", False),
        ("minute_data", test_minute_data, "Minute data tests", False),
        ("minute_data_load", test_minute_data_load, "Minute data load tests", False),
        ("minute_data_held_counter", test_minute_data_held_counter, "Minute data rates a held counter's rise from its last change", False),
        ("minute_data_rebased_counter_step", test_minute_data_rebased_counter_step, "Minute data drops a re-based lifetime counter's one-off step", False),
        ("minute_data_import_export", test_minute_data_import_export, "Minute data import/export tests", False),
        ("minute_data_local_midnight", test_minute_data_local_midnight, "Minute data daily reset at local midnight", False),
        ("faq_recorder_config", test_faq_recorder_config, "FAQ recorder filter example matches the entities Predbat reads history for", False),
        ("docs_marketplace", test_docs_marketplace, "Docs and templates cover the Marketplace wherever they give HACS install steps", False),
        ("docs_time_window", test_docs_time_window, "Script-controlled templates leave window times to Predbat's placeholders and the docs warn about the 00:00:00 charge and discharge disable", False),
        ("docs_solax_mode8", test_docs_solax_mode8, "Solax Mode 8 docs and template name the sensors the Mode 8 trigger needs enabled", False),
        ("docs_tesla_token_parts", test_docs_tesla_token_parts, "Tesla docs store and reassemble the API tokens through one consistent set of input_text helpers", False),
        ("plan_card_soc_symbols", test_plan_card_soc_symbols, "Plan card SoC symbol legend explains every symbol the plan shows on the SoC % cell", False),
        ("plan_curtail_colour", test_plan_curtail_colour, "Plan PV colour marks only slots where solar is held back under curtail_on_negative_export_price", False),
        ("plan_curtail_control", test_plan_curtail_control, "Curtail export and solar sensors follow the plan under curtail_on_negative_export_price", False),
        ("minute_data_no_smoothing_backwards", test_minute_data_no_smoothing_backwards, "Minute data no-smoothing backwards tests", False),
        ("minute_data_no_smoothing_forward", test_minute_data_no_smoothing_forward, "Minute data no-smoothing forward tests", False),
        ("get_now_cumulative", test_get_now_from_cumulative, "Get now from cumulative tests", False),
        ("prune_today", test_prune_today, "Prune today tests", False),
        ("history_attribute", test_history_attribute, "History attribute tests", False),
        ("previous_value_provider", test_previous_value_provider, "Previous value provider hook tests", False),
        ("minute_data_state", test_minute_data_state, "Minute data state tests", False),
        ("minute_data_copy", run_minute_data_copy_tests, "Minute data history copying tests", False),
        ("format_time_ago", test_format_time_ago, "Format time ago tests", False),
        ("str2time", test_str2time, "Time string parsing tests", False),
        ("override_time", test_get_override_time_from_string, "Override time from string tests", False),
        ("previous_days_modal", test_previous_days_modal_filter, "Previous days modal filter tests", False),
        ("load_forecast_history", test_load_forecast_history, "Weighted historical load forecast tests", False),
        ("holiday_mode", test_holiday_mode, "Holiday mode load forecast tests", False),
        ("heating_load", test_heating_load, "Temperature-aware load forecast: heating need, learnt share, storage and correction", False),
        ("inday_adjustment_carry", test_inday_adjustment_carry, "In-day adjustment midnight carry-over tests", False),
        ("filtered_load_minute", test_filtered_load_minute, "Filtered load minute / window tests", False),
        ("load_exclude_energy", test_load_exclude_energy, "load_exclude_energy: other loads removed from the load history (#6769)", False),
        ("fill_load_from_power", test_fill_load_from_power, "Fill load from power sensor tests", False),
        ("fill_load_from_history", test_fill_load_from_history, "Fill load_today gaps from load_energy_h0 history tests", False),
        ("fetch_pv_forecast", test_fetch_pv_forecast, "Fetch PV forecast with relative_time offset tests", False),
        # Octopus Energy URL/API tests
        ("octopus_url", test_octopus_url, "Octopus URL/API comprehensive tests (downloads, day/night rates, saving sessions, intelligent dispatch, tariffs, EDF)", False),
        ("octopus_cache", test_octopus_cache_wrapper, "Octopus cache save/load tests", False),
        ("octopus_events", test_octopus_events_wrapper, "Octopus event handler tests", False),
        ("octopus_refresh_token", test_octopus_refresh_token_wrapper, "Octopus refresh token tests", False),
        ("octopus_misc", test_octopus_misc_wrapper, "Octopus misc API tests (set intelligent schedule, join saving sessions)", False),
        ("octopus_read_response", test_octopus_read_response_wrapper, "Octopus read response tests", False),
        ("octopus_read_response_retry", test_octopus_read_response_retry_wrapper, "Octopus read response (read once) tests", False),
        ("octopus_saving_event_type", test_octopus_saving_event_type, "Octopus savingSessions eventType classification tests (issue #4851)", False),
        ("saving_baseline", run_saving_baseline_tests, "Octopus saving session baseline store and calculator tests (issue #2090)", False),
        ("octopus_waf_block", test_octopus_waf_block_wrapper, "Octopus CloudFront/WAF 403 handling tests", False),
        ("octopus_catalogue_cache", test_octopus_catalogue_cache_wrapper, "Octopus EV catalogue caching tests", False),
        ("octopus_rate_limit", test_octopus_rate_limit_wrapper, "Octopus API rate limit tests", False),
        ("octopus_backoff", test_octopus_backoff_wrapper, "Octopus rate limit backoff tests", False),
        ("octopus_mint_block_recovery", test_octopus_mint_block_recovery_wrapper, "Octopus token mint block recovery and health tests", False),
        ("octopus_logging", test_octopus_logging_wrapper, "Octopus GraphQL logging redaction tests", False),
        ("octopus_fetch_previous_dispatch", test_octopus_fetch_previous_dispatch_wrapper, "Octopus fetch previous dispatch tests", False),
        ("octopus_intelligent_devices", test_octopus_intelligent_devices_wrapper, "Octopus intelligent devices tests (flexPlannedDispatches, energyAddedKwh)", False),
        ("octopus_sensor_due", test_octopus_sensor_due_wrapper, "Octopus intelligent sensor 2-minute update scheduling tests", False),
        ("octopus_day_night_rates", test_octopus_day_night_rates_wrapper, "Octopus day/night rate window selection tests (IOG TOU, GO, Economy 7)", False),
        ("octopus_tou_windows", test_octopus_tou_windows_wrapper, "Octopus TOU window detection and UTC-anchored fallback window tests", False),
        ("basic_rates_utc", test_basic_rates_utc, "basic_rates utc option tests", False),
        ("download_octopus_rates", test_octopus_download_rates_wrapper, "Test download octopus rates", False),
        ("fetch_octopus_rates", test_fetch_octopus_rates, "Fetch Octopus rates tests", False),
        ("fetch_spot_rates", test_fetch_spot_rates, "Fetch generic spot rates tests", False),
        ("octopus_auto_rates", test_octopus_auto_rates, "Octopus auto-config keeps user-chosen rate sources", False),
        ("rate_sources", test_rate_sources, "Rate source precedence list", False),
        ("fetch_rate_sources", test_fetch_rate_sources, "Import and export rate source selection", False),
        ("auto_config_precedence", test_auto_config_precedence, "Octopus auto-config keeps the user's rate source", False),
        ("fetch_tariffs", test_fetch_tariffs, "Fetch tariffs tests", False),
        ("fetch_url_cached", test_fetch_url_cached, "Fetch URL cached tests", False),
        ("fetch_config_options", test_fetch_config_options, "Fetch config options tests", False),
        ("fetch_sensor_data", test_fetch_sensor_data, "fetch_sensor_data behaviour tests (alerts, iBoost, change detection, rate sources, gas/carbon, load bands)", False),
        ("fetch_historical_paths", test_fetch_historical_paths, "get_historical weighted-history tests (weighted days_previous, negative-index wrap, empty and zero-weight guards, age clamp)", False),
        ("fetch_ge_cloud_download_tail", test_fetch_ge_cloud_download_tail, "download_ge_data tail tests (minute_data conversions, derived now-values, immediate-sensor branches)", False),
        ("fetch_extra_load_forecast", test_fetch_extra_load_forecast, "fetch_extra_load_forecast tests (string/dict/$attribute sources, empty-entity and exception guards, additive merge, ml pass-through)", False),
        ("save_restore_options_per_engine", test_save_restore_options_are_per_engine, "Save/restore options are per engine tests", False),
        ("load_free_slot", test_load_free_slot, "Load free slot tests", False),
        ("octopus_slots_change", test_octopus_slots_change, "Octopus slots change-detection signature tests (in-progress re-clock vs genuine change)", False),
        ("plugin_startup", test_plugin_startup_order, "Plugin startup order tests", False),
        ("plugin_system", test_plugin_system, "Plugin system tests (discovery strategies, hook bus, shutdown)", False),
        ("active_flag", test_active_flag, "Active flag cleared on exception tests", False),
        ("time_loop_guard", test_time_loop_guard, "Run-loop guard reports a missing HA interface and sets fatal_error (#5135)", False),
        ("states_refresh_on_reconnect", test_states_refresh_on_reconnect, "State cache refreshed after a web socket reconnect (#6355)", False),
        ("refresh_states_after_reconnect", test_refresh_states_after_reconnect, "Reconnect state refresh waits for HA to start and stays owed on failure (#6355)", False),
        ("ha_core_running", test_ha_core_running, "ha_core_running() reads Home Assistant start-up state (#6355)", False),
        ("plan_execute_split", test_plan_execute_split, "plan_once/execute_once split and update_pred characterisation tests", False),
        ("savings_bookkeeping", run_savings_bookkeeping_tests, "Daily savings totals, rollover and repeated-call tests", False),
        ("component_health_status", test_component_health_status, "Component errors fail the recorded run status tests", False),
        ("record_status_state_clamped", test_record_status_state_clamped, "Status sensor state is clamped at the 255 characters Home Assistant accepts", False),
        ("record_status_under_warning", test_record_status_under_warning, "A run's state is recorded after the warning it raised, in brackets", False),
        ("record_status_concurrent", test_record_status_concurrent, "Concurrent record_status calls keep every error_count increment", False),
        ("record_status_reset_locked", test_record_status_reset_locked, "The start-of-run status reset waits for the status lock", False),
        ("record_status_after_comparison", test_record_status_after_comparison, "A tariff comparison warning keeps the run's state after it", False),
        ("record_status_run_state", test_record_status_run_state, "The status sensor's run_state attribute holds the run's plain state", False),
        ("record_status_icon", test_record_status_icon, "The status sensor publishes a canonical MDI icon for each state", False),
        ("dynamic_load_car", test_dynamic_load_car_slot_cancellation, "Dynamic load car slot cancellation tests", False),
        ("dynamic_load_high", test_dynamic_load_high_load_baseline, "Dynamic load high-load baseline tests", False),
        ("dynamic_load_high_live", test_dynamic_load_high_live_confirm, "Dynamic load high load confirmed by live load tests", False),
        ("dynamic_load_car_not_charging", test_dynamic_load_car_not_charging, "Dynamic load car not charging tests", False),
        ("octopus_dispatch_hold", test_octopus_dispatch_hold, "Octopus dispatch hold tests", False),
        ("dispatch_billing_window", test_dispatch_billing_window, "Dispatch billing window tests (E.ON)", False),
        ("iog_cap_cost_today", test_iog_cap_cost_today, "IOG cap premium in today's cost", False),
        ("today_cost_car_clamp", test_today_cost_car_clamp, "Today's cost with the car outside the CT clamp", False),
        ("octopus_feed_withdrawn", test_octopus_feed_withdrawn, "Octopus feed discount for a withdrawn dispatch tests", False),
        ("car_charging_now", test_car_charging_now, "car_charging_now holds the battery and feeds the model but never adds a car slot", False),
        ("car_charging_plan_enable", test_car_charging_plan_enable, "car_charging_plan_enable off plans no car slots, leaving only the hold car_charging_now gives", False),
        ("octopus_charge_target", test_octopus_charge_target, "A charger-linked Octopus Intelligent target adds to the SoC at plug-in (#3034)", False),
        ("units", run_test_units, "Unit tests", False),
        ("manual_api", run_test_manual_api, "Manual API tests", False),
        ("additional_load_forecast", run_additional_load_forecast_tests, "Additional load forecast tests", False),
        ("manual_soc", run_test_manual_soc, "Manual SOC target tests", False),
        ("manual_soc_max", run_test_manual_soc_max, "Manual SOC maximum (ceiling) target tests (issue #1578)", False),
        ("manual_times", run_test_manual_times, "Manual times tests", False),
        ("manual_select", run_test_manual_select, "Manual select tests", False),
        ("web_if", run_test_web_if, "Web interface tests", False),
        ("plugin_pages", run_plugin_pages_tests, "Plugin page registration, navigation and rendering tests", False),
        ("plugin_pages_modern", run_plugin_pages_modern_tests, "Plugin pages in the modern web interface", False),
        ("web_apps_edit", run_web_apps_edit_tests, "Apps.yaml editor add/delete tests (issue #4714)", False),
        ("web_lazy_pages", run_web_lazy_pages_tests, "Lazily loaded annual/chat pages, ruamel, tarfile and PredHeat tests", False),
        ("web_apps_api", run_web_apps_api_tests, "Modern Apps page settings API tests", False),
        ("web_apps_filter", run_web_apps_filter_tests, "Apps.yaml page filter box tests (issue #5210)", False),
        ("web_curves_chart", run_web_curves_chart_tests, "Curves chart page: curve sensor status, SoC and temperature curve charts", False),
        ("web_chart_currency", test_rates_chart_series_names_use_currency_symbol, "Rates chart series names follow currency_symbols tests", False),
        ("currency_code", test_currency_code, "ISO currency code for the web UI from apps.yaml or Home Assistant tests", False),
        ("currency_scale", run_currency_scale_tests, "apps.yaml currency_scale widens money setting ranges tests (#6155)", False),
        ("web_chart_pv_forecast", test_pv_chart_forecast_history_is_uncalibrated, "PV chart plots the uncalibrated forecast history tests", False),
        ("web_debug_history_routes", test_web_debug_history_routes, "Debug-history web routes tests (#4438 review items 4, 6, 21)", False),
        ("agent_tools", run_agent_tools_tests, "Shared agent tool layer and schema projection tests", False),
        ("chat_store", run_chat_store_tests, "Chat conversation store tests (expiry, deletion, LRU, trimming)", False),
        ("chat_tools", run_chat_tools_tests, "Chat agent docs search, source access and URL fetch guard tests", False),
        ("chat", run_chat_tests, "Chat agent component, snapshot and event buffer tests", False),
        ("web_chat", run_web_chat_tests, "Chat tab route, SSE framing and markdown escaping tests", False),
        ("web_mcp", run_web_mcp_tests, "MCP get_log and apps.yaml redaction tests (issue #4768)", False),
        ("web_auth", run_web_auth_tests, "Web interface optional username/password login tests (issue #6103)", False),
        ("web_mcp_auth", run_web_mcp_auth_tests, "MCP OAuth registration, signing key, default secret and scope tests (issue #5847)", False),
        ("userinterface", run_userinterface_tests, "HA event dispatch, config loading and settings save/restore tests", False),
        ("web", run_web_tests, "web.py pure helper tests: chart maths, YAML path editing, entity filters, introspection", False),
        ("jwt_hs256", run_jwt_hs256_tests, "Standard-library HS256 JWT signer: PyJWT-compatible tokens, rejections, and MCP not loading PyJWT", False),
        ("debug_history_client_js", test_debug_history_client_js, "Debug-history client-side JS structure tests (#4438 review item 22)", False),
        ("plan_staleness_js", test_plan_staleness_js, "Plan page stale-data warning JS: per-view data and refresh interval", False),
        ("plan_totals_js", test_plan_totals_js, "Plan card summary row total cost 2dp formatting JS (#5785)", False),
        ("plan_sticky_header", test_plan_sticky_header, "Plan table header row stays visible below the menu bar while scrolling (#6444)", False),
        ("metrics_dashboard_soc_refresh", test_soc_chart_center_text_reads_live_data, "Metrics dashboard SoC chart live-refresh tests", False),
        ("metrics_dashboard_cost_colours", test_metrics_dashboard_cost_colours, "Metrics dashboard cost cards coloured by sign", False),
        ("plan_page_shared_money_helper", test_plan_page_uses_shared_money_helper, "Plan page formats money with the shared helper", False),
        ("metrics_adjusted_predbat_saving", test_metrics_publish_adjusted_predbat_saving, "Metrics publish the battery-adjusted PredBat saving", False),
        ("web_functions", run_web_functions_tests, "Web function unit tests", False),
        ("web_power_flow", run_web_power_flow_tests, "Power flow diagram car charging tests", False),
        ("web_theme", run_web_theme_tests, "Shared theme settings tests", False),
        ("web_security", run_web_security_tests, "Web listener and file security regressions", False),
        ("web_house", run_web_house_tests, "Custom house artwork storage and connector positions tests", False),
        ("web_curve_data", run_web_curve_data_tests, "Battery rate grid curves chart data tests", False),
        ("web_discovery", run_web_discovery_tests, "Discovery catalogue web page tests", False),
        ("web_component_config", run_web_component_config_tests, "Component editor configuration endpoint tests", False),
        ("web_components_layout", run_web_components_layout_tests, "Components page layout at phone width", False),
        ("web_logo_image", run_web_logo_image_tests, "Local logo image route tests (issue #4562)", False),
        ("web_dark_mode_preference", run_web_dark_mode_preference_tests, "Dark mode follows OS prefers-color-scheme when unset (issue #4800)", False),
        ("web_page_refresh", run_web_page_refresh_tests, "Classic page refresh waits for a visible, reachable page (issue #6713)", False),
        ("web_internals_css", run_web_internals_css_tests, "Internals Browser thread rows stay inside their box on narrow windows (issue #5967)", False),
        ("web_annual", test_web_annual, "Annual web tab prefill tests", False),
        ("web_annual_api", test_web_annual_api, "Modern What If page API tests", False),
        ("web_annual_form", test_web_annual_form, "Annual web tab form tests", False),
        ("web_annual_fast_mode", test_web_annual_fast_mode, "Annual web tab fast mode tests", False),
        ("web_annual_routes", test_web_annual_routes, "Annual web tab route tests", False),
        ("web_annual_results", test_web_annual_results, "Annual web tab results tests", False),
        ("web_annual_terminal_state", test_web_annual_terminal_state, "Annual web tab terminal-state claim/no-redirect-loop tests", False),
        ("web_annual_error_isolation", test_web_annual_error_isolation, "Annual web tab per-request error isolation tests", False),
        ("web_annual_routes_registered", test_web_annual_routes_registered, "Annual web tab route registration test", False),
        ("web_annual_validation_error_preserves_input", test_web_annual_validation_error_preserves_input, "Annual web tab validation error keeps posted form input tests", False),
        ("web_annual_run_refuses_while_running", test_web_annual_run_refuses_while_running, "Annual web tab second-run refusal tests", False),
        ("web_annual_store_failure_surfaces", test_web_annual_store_failure_surfaces, "Annual web tab storage-failure visibility tests", False),
        ("web_annual_post_numeric_coercion", test_web_annual_post_numeric_coercion, "Annual web tab posted-form numeric coercion tests", False),
        ("web_annual_plan_route", test_web_annual_plan_route, "Annual web tab captured-plan route tests", False),
        ("web_annual_pages", test_web_annual_pages, "Annual web tab config/viewer/compare page split and nav tests", False),
        ("web_annual_compare_page", test_web_annual_compare_page, "Annual web tab compare page handler tests", False),
        ("web_entity_history", run_web_entity_history_tests, "Entity history API tests, for the Modern UI's entity page", False),
        ("web_classic_escaping", run_web_classic_escaping_tests, "Classic web UI escaping for Home Assistant names and units (#7015)", False),
        ("web_history_table", run_web_history_table_tests, "Web /entity history table bucketing tests", False),
        ("web_pv_calibration_chart", run_web_pv_calibration_chart_tests, "PV Calibration page: status table, slot and day evidence charts", False),
        ("web_charts", run_web_charts_tests, "Web chart rendering tests (percent/special-character units)", False),
        ("web_chart_grouping", run_web_chart_grouping_tests, "Web /entity chart numeric vs timeline grouping tests", False),
        ("web_entity_unit_resolution", run_web_entity_unit_resolution_tests, "Web /entity chart unit/name resolution tests", False),
        ("web_attributes_history", run_web_attributes_history_tests, "Web entity attributes read from history without tracking", False),
        ("nordpool", run_nordpool_test, "Nordpool tests", False),
        ("futurerate_auto", test_futurerate_auto, "FutureRate auto Agile detection tests", False),
        ("futurerate_agilepredict", test_futurerate_agilepredict, "FutureRate AgilePredict forecast tests", False),
        ("rate_band", test_rate_band, "Rate low/high range tests", False),
        ("octopus_slots", run_load_octopus_slots_tests, "Load Octopus slots tests", False),
        ("octopus_slot_max_default", run_octopus_slot_max_default_tests, "Octopus slot max auto-detection from IOG-SMB tariff code", False),
        ("multi_car_iog", run_multi_car_iog_tests, "Multi-car IOG tests", False),
        ("octopus_smart_control_switch", test_octopus_smart_control_switch, "Built-in Octopus component Smart Control switch: state, SUSPEND/UNSUSPEND commands, rollback, wiring", False),
        ("octopus_smart_control", run_octopus_smart_control_tests, "Planned Octopus dispatches are ignored while Smart Control is off", False),
        ("car_manual_soc", run_car_manual_soc_tests, "Manual car SoC: automatic enable, reset on unplug, energy-sensor tracking", False),
        ("car_soc", run_car_soc_tests, "Which car each car_charging_soc entry is for, with more cars than entries", False),
        ("car_max_rate", run_car_max_rate_tests, "car_charging_max_rate caps each car's charge rate, per car, held through sensor drop-outs, and against the Octopus raise", False),
        ("rate_add_io_slots", run_rate_add_io_slots_tests, "Rate add IO slots tests", False),
        ("iog_car_need_gate", run_iog_car_need_gate_tests, "IOG car-need gate: no cheap rate for dispatch minutes no car needs", False),
        ("iog_charge_skew", run_iog_charge_skew_tests, "IOG earlier-charge skew characterisation tests", False),
        ("iog_bird_in_hand", run_iog_bird_in_hand_tests, "IOG bird-in-hand credit for a confirmed dispatch run", False),
        ("iog_early_slot_flat_battery", run_iog_early_slot_flat_battery_tests, "IOG bonus dispatch before the night window with a flat battery", False),
        ("multi_car_load", run_multi_car_load_tests, "Cars charging at once each add their own energy to the load", False),
        ("site_import_limit", run_site_import_limit_tests, "Site import limit: cars share the headroom left after the house, the battery charges within the rest (#5490)", False),
        ("dispatch_timeline", run_dispatch_timeline_tests, "Dispatch timeline diagnostic tests (#4516 Stage 1)", False),
        ("log_rotation", run_log_rotation_tests, "Configurable log rotation and two-digit naming (#5076)", False),
        ("rate_replicate", test_rate_replicate, "Rate replicate comprehensive tests (missing slots, IO, offsets, gas)", False),
        ("find_charge_window", test_find_charge_window, "Find charge window gap handling tests", False),
        ("fetch_pv_mid_cycle", test_fetch_pv_mid_cycle, "PV forecasts not empty part way through fetch_sensor_data (#4317)", False),
        ("fetch_no_load_source", test_fetch_no_load_source, "No load source raises LoadSourceMissing with the right status (#5092)", False),
        ("fetch_ge_cloud_load_source", test_fetch_ge_cloud_load_source, "Behind a GivEnergy EMS ge_cloud_data falls back to load_today", False),
        ("set_rate_thresholds", run_set_rate_thresholds_tests, "Rate threshold saving-session exclusion tests (GH#5050)", False),
        ("export_block_cheap_import", run_export_block_cheap_import_tests, "No export where import is cheaper than export after losses (#3325)", False),
        ("find_charge_rate", test_find_charge_rate, "Find charge rate tests", False),
        ("find_charge_rate_pv", test_find_charge_rate_pv_overlap, "Find charge rate with PV overlap", False),
        ("find_charge_rate_string_temp", test_find_charge_rate_string_temperature, "Find charge rate string temperature", False),
        ("find_charge_rate_string_curve", test_find_charge_rate_string_charge_curve, "Find charge rate string charge curve", False),
        ("rate_grid_ceiling", test_rate_grid_ceiling, "Rate grid ceiling is absolute on every path", False),
        ("battery_rate_grid", run_battery_rate_grid_tests, "Battery rate grids: manual grid, isotonic fit, lookup", False),
        ("battery_rate_grid_scan", run_battery_rate_grid_scan_tests, "Battery rate grids: full-rate runs scanned into segments", False),
        ("battery_rate_grid_update", run_battery_rate_grid_update_tests, "Battery rate grids: storage, fallback to manual curves, sensors", False),
        ("find_battery_size", run_find_battery_size_tests, "Find battery size tests", False),
        ("energydataservice", run_energydataservice_tests, "Energy data service tests", False),
        ("stromligning", test_stromligning, "Strømligning rate mapping tests (today/tomorrow entities, unit scaling, timestamp robustness)", False),
        ("saving_session", test_saving_session, "Saving session tests", False),
        ("saving_session_null", test_saving_session_null_octopoints, "Saving session null octopoints test (issue #3079)", False),
        ("octopus_free_session_null_code", test_octopus_free_session_null_code, "Octopus free-session code: null acceptance test (issue #4835)", False),
        ("kraken_flextras_free_electricity", test_kraken_flextras_free_electricity, "EDF Flextras booked hours priced at 0p via octopus_free_electricity", False),
        ("saving_session_notify", test_saving_session_notify_config, "Saving session notification config tests", False),
        ("saving_session_malformed_first_joined_event", test_saving_session_malformed_first_joined_event, "Malformed first joined event is logged and skipped, not fatal (except handler formats raw values)", False),
        ("saving_session_default_rate", test_saving_session_default_rate, "Saving session default rate injection test", False),
        ("saving_session_axle_conflict", test_saving_session_axle_conflict, "Saving session Axle conflict avoidance test (issue #4120)", False),
        ("saving_session_join_service_fallback", test_saving_session_join_service_fallback, "Saving session join service fallback test (issue #4548 point 3)", False),
        ("trigger_callback_success_signal", test_trigger_callback_success_signal, "trigger_callback loopback success signal test (PR #4601 review)", False),
        ("saving_session_auto_join_toggle", test_saving_session_auto_join_toggle, "Saving session auto-join toggle test (issue #4120)", False),
        ("saving_session_custom_entity_no_rewrite_match", test_saving_session_custom_entity_no_rewrite_match, "Saving session custom entity no rewrite match test (issue #4573)", False),
        ("saving_session_zero_rate_skip", test_saving_session_zero_rate_skip, "Saving session zero reward rate skip test (issue #4593)", False),
        ("saving_session_min_octopoints_threshold", test_saving_session_min_octopoints_threshold, "Saving session configurable minimum octopoints threshold test (issue #4595)", False),
        ("saving_session_entity_regex_power_rename", test_saving_session_entity_regex_power_rename, "Saving/free session entity regex Power Down/Up rename test (issue #4548 point 2)", False),
        ("templates_octopus_free_session", test_templates_ship_octopus_free_session, "apps.yaml templates ship octopus_free_session alongside octopus_saving_session (issue #5912)", False),
        ("templates_no_saving_session_watch", test_templates_do_not_watch_octopus_saving_session, "apps.yaml templates and docs do not watch octopus_saving_session or car_charging_soc (issue #6106)", False),
        ("saving_session_select_entity_join_defers_notify", test_saving_session_select_entity_join_defers_notify, "Select-entity join defers the joined notification test (issue #4593)", False),
        ("saving_session_zero_octopoints_free_slot", test_saving_session_zero_octopoints_joined_is_free_slot, "Joined zero octopoints session becomes a free import slot test (issue #4851)", False),
        ("saving_session_legacy_html_fallback", test_saving_session_legacy_html_fallback, "Legacy HTML fallback for free sessions (download_octopus_free_legacy/create_free_session_simple)", False),
        ("saving_session_flexibility_api_payload", test_saving_session_flexibility_api_payload, "Flexibility API payload branches in get_saving_session_data (null reward, unparseable dates, free events)", False),
        ("saving_session_fetch_fallback_and_malformed", test_saving_session_fetch_fallback_and_malformed, "fetch_octopus_sessions legacy entity fallback and malformed joined times", False),
        ("saving_session_load_slot_injection", test_saving_session_load_slot_injection, "load_saving_slot rate-injection defensive branches", False),
        ("alert_feed", test_alert_feed, "Alert feed tests", False),
        ("fox_api", run_fox_api_tests, "Fox API tests", False),
        ("tou_schedule", run_tou_schedule_tests, "Shared TOU slot programme tests", False),
        ("deye_const", run_deye_const_tests, "DEYE constants tests", False),
        ("deye_config", run_deye_config_tests, "DEYE config/INVERTER_DEF tests", False),
        ("deye_api", run_deye_api_tests, "DEYE API tests", False),
        ("deye_oauth", run_deye_oauth_tests, "DEYE auth tests", False),
        ("deye_control", run_deye_control_tests, "DEYE control-logic tests", False),
        ("deye_publish", run_deye_publish_tests, "DEYE publish/config tests", False),
        ("deye_storage", run_deye_storage_tests, "DEYE storage persistence tests", False),
        ("sunsynk_const", run_sunsynk_const_tests, "Sunsynk constants tests", False),
        ("sunsynk_auth", run_sunsynk_auth_tests, "Sunsynk auth tests", False),
        ("sunsynk_api", run_sunsynk_api_tests, "Sunsynk API tests", False),
        ("sunsynk_control", run_sunsynk_control_tests, "Sunsynk control-logic tests", False),
        ("control_ledger", run_control_ledger_tests, "Control ownership ledger tests", False),
        ("control_monitor", run_control_monitor_tests, "Control failure monitor tests", False),
        ("sunsynk_publish", run_sunsynk_publish_tests, "Sunsynk publish tests", False),
        ("sunsynk_storage", run_sunsynk_storage_tests, "Sunsynk storage tests", False),
        ("sunsynk_config", run_sunsynk_config_tests, "Sunsynk config/INVERTER_DEF tests", False),
        ("discovery_config", run_discovery_config_tests, "Shared automatic configuration through discovery", False),
        ("sunsynk_parallel", run_sunsynk_parallel_tests, "Sunsynk parallel master/slave group tests", False),
        ("alphaess_const", run_alphaess_const_tests, "AlphaESS constants tests", False),
        ("alphaess_api", run_alphaess_api_tests, "AlphaESS API tests", False),
        ("alphaess_config", run_alphaess_config_tests, "AlphaESS config/INVERTER_DEF tests", False),
        ("alphaess_publish", run_alphaess_publish_tests, "AlphaESS publish/config tests", False),
        ("alphaess_control", run_alphaess_control_tests, "AlphaESS control-logic tests", False),
        ("alphaess_storage", run_alphaess_storage_tests, "AlphaESS storage tests", False),
        ("hanchu_const", run_hanchu_const_tests, "Hanchu constants tests", False),
        ("hanchu_config", run_hanchu_config_tests, "Hanchu config/INVERTER_DEF tests", False),
        ("hanchu_api", run_hanchu_api_tests, "Hanchu API/auth tests", False),
        ("hanchu_control", run_hanchu_control_tests, "Hanchu control-logic tests", False),
        ("hanchu_publish", run_hanchu_publish_tests, "Hanchu publish/config tests", False),
        ("hanchu_cli", run_hanchu_cli_tests, "Hanchu command-line harness helper tests", False),
        ("growatt", run_growatt_tests, "Growatt OpenAPI component tests", False),
        ("enphase_api", run_enphase_api_tests, "Enphase API tests", False),
        ("solcast", run_solcast_tests, "Solcast API tests", False),
        ("open_meteo", run_open_meteo_tests, "Open-Meteo solar forecast provider tests", False),
        ("solar_model", test_solar_model, "Shared solar GTI conversion model tests", False),
        ("annual_profiles", test_annual_profiles, "Annual prediction load profile table tests", False),
        ("annual_http", test_annual_http, "Shared JSON-over-HTTP fetch helper tests", False),
        ("annual_load", test_annual_load, "Annual prediction load profile tests", False),
        ("annual_load_octopus", test_annual_load_octopus, "Annual prediction Octopus consumption tests", False),
        ("annual_load_shapes", test_annual_load_shapes, "Annual load tilt, base-class and parser-edge tests", False),
        ("annual_load_octopus_http", test_annual_load_octopus_http, "Annual Octopus consumption HTTP-path tests", False),
        ("annual_weather", test_annual_weather, "Annual prediction Open-Meteo weather tests", False),
        ("annual_weather_orientation_cache", test_annual_weather_orientation_cache, "Annual weather cache keys separate roof orientations", False),
        ("annual_weather_window", test_annual_weather_window, "Annual weather month-window fetch tests", False),
        ("annual_tariff", test_annual_tariff, "Annual prediction tariff tests", False),
        ("octopus_domain", test_octopus_domain, "Octopus API domain move to api.oegb-kraken.energy (GH#5786)", False),
        ("packed_rates", test_packed_rates, "PackedRates per-minute rate series held packed in memory", False),
        ("solax", run_solax_tests, "SolaX API tests", False),
        ("sigenergy", run_sigenergy_tests, "Sigenergy Cloud API tests", False),
        ("iboost_smart", run_iboost_smart_tests, "iBoost smart tests", False),
        ("car_charging_smart", run_car_charging_smart_tests, "Car charging smart tests", False),
        ("battery_accuracy", run_battery_accuracy_tests, "Battery prediction accuracy recording tests", False),
        ("intersect_window", run_intersect_window_tests, "Intersect window tests", False),
        ("clone_windows", run_clone_windows_tests, "Clone windows tests", False),
        ("window_cache", run_window_cache_tests_isolated, "Window bounds cache tests", False),
        ("trial_memo", run_trial_memo_tests_isolated, "Batch trial memo: PV scenarios of one trial share its prepared inputs", False),
        ("batch_job_packing", run_batch_job_packing_tests_isolated, "Kernel batch jobs packed with struct match the per-field fill", False),
        ("kernel_rounding", run_kernel_rounding_tests_isolated, "Kernel returns its scalar results already rounded to 4dp", False),
        ("hit_charge_cache", run_hit_charge_cache_tests, "Hit charge window cache tests", False),
        ("levels_block_replay", run_levels_block_replay_tests, "Levels pass block replay matches a full rebuild", False),
        ("window_selection", run_window_selection_tests, "Window selection picker tests", False),
        ("kernel_static_cache", run_kernel_static_cache_tests, "Kernel static context cache tests", False),
        ("prediction_release_caches", run_prediction_release_caches_tests, "Prediction caches released after the plan search", False),
        ("optimise_export_copy", run_optimise_export_copy_tests, "Optimise export window copying tests", False),
        ("inverter_multi", run_inverter_multi_tests, "Inverter multi tests", False),
        ("octopus_free", test_octopus_free, "Octopus free electricity tests", False),
        ("octopus_url_cache", test_octopus_url_cache, "Octopus URL cache stored as compact JSON", False),
        ("battery_curve_keys", run_battery_curve_keys_tests, "Battery curve keys tests", False),
        ("balance_inverters", run_balance_inverters_tests, "Balance inverters tests", False),
        ("heterogeneous_fleet", test_heterogeneous_fleet, "Heterogeneous multi-inverter fleet tests (#4856)", False),
        ("balance_pure", run_balance_pure_tests, "Pure balance_inverters function tests", False),
        ("balance_sim", run_balance_sim_tests, "Closed-loop balancing harness: misbehaving, derated and CT-driven inverters", False),
        ("balance_sim_matrix", run_balance_sim_matrix, "Full CT balancing matrix report: every mode, loop type, fleet size and cloud profile", True),
        ("allocate_export", run_allocate_export_tests, "Export rate allocator tests", False),
        ("utils_nested_yaml", run_update_nested_yaml_tests, "update_nested_yaml_value dot-path writer tests (#4768)", False),
        # GE Cloud unit tests
        ("ge_cloud", test_ge_cloud, "GE Cloud comprehensive tests (API, devices, EVC, inverter ops, events, publishing, config, downloads, cache)", False),
        ("gecloud_restart", run_gecloud_restart_tests, "GE Cloud restarts from its saved device list, status and HTTP 429 hold (#6924)", False),
        ("teslemetry", test_teslemetry, "Teslemetry Tesla Powerwall component tests (data path, control, tariff)", False),
        ("teslemetry_sim", run_teslemetry_sim_tests, "Teslemetry simulated Powerwall: execute to device over a freeze charge (GH#6046)", False),
        ("teslemetry_car_hold", run_teslemetry_car_hold_tests, "Teslemetry does not discharge into the car after a restart or when a charge ends (GH#6925)", False),
        ("teslemetry_soc_estimate", run_teslemetry_soc_estimate_tests, "Teslemetry SoC estimated between Tesla's ~5 minute percentage_charged updates", False),
        ("integer_config", test_integer_config_entities, "Integer config entities tests", False),
        ("validate_config", test_validate_config, "APPS_SCHEMA validator tests (string types, sensor boolean states)", False),
        ("apps_schema_descriptions", run_apps_schema_descriptions_tests, "APPS_SCHEMA descriptions and added-key validation", False),
        ("get_arg_missing_index", test_get_arg_missing_index_uses_default_quietly, "get_arg missing (out-of-range index) vs malformed numeric coercion tests", False),
        ("get_arg_combine_units", test_get_arg_combine_units, "get_arg combine=True converts each entry to required_unit", False),
        ("validate_config_retry", test_validate_config_retry, "Config validation retry-after-failure tests (#4379)", False),
        ("validate_config_secrets", test_validate_config_secrets, "check_apps_yaml_secrets() unmasked-credential detection tests (#4787)", False),
        ("expose_config_integer", test_expose_config_preserves_integer, "Expose config preserves integer tests", False),
        ("config_item_range_clamp", test_config_item_range_clamp, "Config item min/max range clamp tests", False),
        ("config_item_step_min_max_types", test_config_item_step_min_max_types_consistent, "Config item step/min/max type consistency tests", False),
        ("get_ha_config_fractional_default", test_get_ha_config_normalises_int_default_for_fractional_step, "get_ha_config normalises int default to float for fractional-step items (#4296)", False),
        ("metric_battery_cycle_fractional", test_metric_battery_cycle_fractional_value_not_truncated, "metric_battery_cycle fractional value not truncated by get_arg (#4296)", False),
        ("metric_battery_value_scaling_step", test_metric_battery_value_scaling_step_resolves_export_margin, "metric_battery_value_scaling step resolves the export margin (#4840)", False),
        ("float_keys_float_defaults", test_float_declared_keys_never_read_with_int_default, "No float-declared APPS_SCHEMA key is read with an int default (#4925)", False),
        ("component_arg_float_specs", test_component_arg_specs_resolve_float_declared_keys_as_float, "COMPONENT_LIST arg specs resolve float-declared keys as float (#4925)", False),
        ("data_age_metrics", test_data_age_metrics_round_trip, "Metrics dashboard data_age_days/data_age_required_days tests", False),
        ("predbat_metrics_noop", test_predbat_metrics_noop, "Prometheus-absent no-op contract: factories, to_dict zeros and 503 handlers", False),
        ("control_conflicts_metrics", test_control_conflicts_metrics_round_trip, "Metrics dashboard control_conflicts round-trip tests", False),
        ("control_conflicts_dashboard", test_control_conflicts_dashboard_renders_section, "Metrics dashboard control_conflicts section render tests", False),
        ("control_failures_metrics", test_control_failures_metrics_round_trip, "Metrics dashboard control_failures round-trip tests", False),
        ("control_failures_dashboard", test_control_failures_dashboard_renders_section, "Metrics dashboard control_failures section render tests", False),
        ("plan_json_rate_adjust", run_test_plan_json_rate_adjust, "Plan JSON rate adjust type field tests", False),
        ("plan_why_reason", run_test_plan_why_reason, "Plan JSON per-slot 'why' reason text tests", False),
        ("plan_scenarios", run_test_plan_scenarios, "Plan table PV10/PV90 scenario values and tooltips (#5871)", False),
        ("plan_scenario_summary", run_test_plan_scenario_summary, "Plan scenario_summary_state export-limit tuple regression test", False),
        # Download tests
        ("download", test_download, "Predbat download/update comprehensive tests (GitHub API, SHA1, install check, file ops)", False),
        # Axle Energy VPP unit tests
        ("axle", test_axle, "Axle Energy VPP comprehensive tests (init, event fetching, error handling, history, sessions)", False),
        # Database Manager unit tests
        ("db_manager", test_db_manager, "DatabaseManager comprehensive tests (state ops, entities/history, error handling, persistence, commit throttling)", False),
        # HAHistory component tests
        ("hahistory", run_hahistory_tests, "HAHistory component tests", False),
        # HAInterface state management tests
        ("hainterface_state", run_hainterface_state_tests, "HAInterface state management tests", False),
        # HAInterface API tests
        ("hainterface_api", run_hainterface_api_tests, "HAInterface API tests", False),
        # HAInterface service tests
        ("hainterface_service", run_hainterface_service_tests, "HAInterface service tests", False),
        # HAInterface lifecycle tests
        ("hainterface_lifecycle", run_hainterface_lifecycle_tests, "HAInterface lifecycle tests", False),
        # HAInterface websocket tests
        ("hainterface_websocket", run_hainterface_websocket_tests, "HAInterface websocket tests", False),
        # HAInterface routing of Predbat-published controls (#6223)
        ("hainterface_owned_controls", run_hainterface_owned_controls_tests, "HAInterface Predbat-published control routing tests", False),
        # History chunking (long windows fetched in pieces) tests
        ("history_chunking", run_history_chunking_tests, "History chunking tests", False),
        # Carbon Intensity API unit tests
        ("carbon", test_carbon, "Carbon Intensity API comprehensive tests (fetch, cache, publish, config)", False),
        # Storage component unit tests
        ("storage", test_storage, "Storage component tests (yaml/json/text round-trip, expiry, cleanup)", False),
        ("plan_persistence", test_plan_persistence, "Plan persistence tests (save/load round-trip, expiry, missing storage)", False),
        ("github", test_github, "GitHub mixin tests (cache hit/miss/stale, HTTP errors, release parsing, auto-update)", False),
        ("update_options_per_engine", test_update_options_are_per_engine, "Update dropdown options are built per engine, not in a module global", False),
        # Ohme EV charger API unit tests
        ("ohme", test_ohme, "Ohme EV charger comprehensive tests (helper functions, client methods, API operations, event handlers)", False),
        ("givtcp_component", test_givtcp_component, "GivTCP component tests (entity publishing, automatic_config, event handlers)", False),
        ("debug_yaml_scope", run_debug_yaml_scope_tests, "create_debug_yaml() reachability/scope tests", False),
        ("debug_yaml_series_writer", test_debug_yaml_series_writer, "Debug dump writes minute series directly and reads back as yaml.dump would", False),
        ("dummy_inverter", run_dummy_inverter_tests, "Simulated inverter and battery component (model physics, controls, automatic config)", False),
        ("replay_forward", run_replay_forward_tests, "Forward replay of a log from a debug yaml (log parsing, history shifting, window comparison)", False),
        ("replay_roundtrip", run_replay_roundtrip_tests, "Round trip: an hour of the main loop against the dummy inverter, then a replay of its log must match line for line", False),
        ("replay_pv_outcome", run_replay_pv_outcome_tests, "Closed-loop replay fed the yaml's PV10/PV50/PV90 forecast instead of the logged PV (--replay_pv_outcome)", False),
        ("replay_roundtrip_day", run_replay_roundtrip_day_tests, "Round trip: a recorded day of real load and PV through midnight, then a replay of its log must match line for line", True),
        ("log_replay_inputs", run_log_replay_inputs_tests, "Replay-input log lines (forecasts, rates, plan state, cars, inverter)", False),
        ("memory_release", run_memory_release_tests, "glibc malloc_trim()/arena cap helper tests", False),
        ("inverter_write_poll", run_inverter_write_poll_tests, "Inverter write-and-poll timing tests", False),
        ("givtcp_rest", run_givtcp_rest_tests, "GivTCP REST client write/retry/transport tests", False),
        ("car_charger_control", run_car_charger_control_tests, "Shared Predbat-led EV charger control tests", False),
        ("car_cancel", run_car_cancel_tests, "Cancel a car slot for export tests", False),
        # myenergi Zappi and Eddi unit tests
        ("myenergi", test_myenergi, "myenergi Zappi and Eddi comprehensive tests (normalisation, transports, publishing, auto-config, controls)", False),
        ("wallbox", test_wallbox, "Wallbox EV charger tests (transport, normalisation, publishing, auto-config, controls, plan-led charging)", False),
        ("hypervolt", test_hypervolt, "Hypervolt EV charger tests (auth, sockets, state, publishing, auto-config, controls, plan-led charging)", False),
        # ComponentBase lifecycle tests
        ("component_base", test_component_base_all, "ComponentBase tests (all)", False),
        ("components", test_components_all, "Components registry tests (all)", False),
        ("openblas_env", test_openblas_env, "OpenBLAS spin timeout and BLAS thread limit set before NumPy loads", False),
        ("coordinator", test_coordinator_all, "Discovery catalogue coordinator tests", False),
        ("bindings", test_bindings_all, "Discovery bindings: manual slots, allocation and replay", False),
        ("car_bindings", run_car_bindings_tests, "Discovery car bindings: charger order and car settings", False),
        ("discovery_cars", run_discovery_cars_tests, "Discovery car pass: chargers opting in and the car settings written", False),
        ("discovery_contract", run_discovery_contract_tests, "Discovery reporter contract checks", False),
        ("discovery_catalogue", test_discovery_catalogue_all, "End-to-end discovery catalogue assembly and the observe-only invariant", False),
        ("discovery_automatic", test_discovery_automatic_all, "Discovery automatic inverter configuration: triggers and GE Cloud acceptance", False),
        # Shared MockBase tests
        ("mock_base", test_mock_base_all, "Shared CLI-harness MockBase tests", False),
        # Solis Cloud API unit tests
        ("solis", run_solis_tests, "Solis Cloud API tests (V1/V2 time window writes, change detection)", False),
        # External Temperature API tests
        ("http_sync", run_http_sync_tests, "Synchronous aiohttp HTTP helper (replaces requests) and no-requests guard", False),
        ("battery_temperature_fetch", test_battery_temperature_fetch, "Battery temperature history fetched for the prediction window only", False),
        ("battery_temperature_fetch_average", test_battery_temperature_fetch_average, "Battery temperature history from several sensors is their average, not their sum", False),
        ("battery_temperature_stuck_warning", test_battery_temperature_history_stuck_warning, "Battery temperature history stuck at 0 warns, naming the GivTCP rename (#6193)", False),
        ("battery_temperature_stuck_warning_fetch", test_battery_temperature_history_stuck_warning_fetch, "Battery temperature stuck warning through the real fetch path (#6193)", False),
        ("battery_temperature_stuck_warning_once", test_battery_temperature_history_stuck_warning_once, "Battery temperature stuck warning reported once, curve-aware wording (#6193)", False),
        ("templates_battery_temperature_history", test_templates_set_battery_temperature_history, "apps.yaml templates that set battery_temperature also set battery_temperature_history (#6270)", False),
        ("temperature", test_temperature, "External Temperature API tests (initialization, zone.home fallback, timezone conversion, caching)", False),
        ("band_rate_text", test_band_rate_text, "Band rate text tests (flat rate, Cosy, Flux import/export)", False),
        ("rate_text_scan", test_rate_text_scan, "Rate text scan tests (multi-band min/max range grouping)", False),
        # OAuth infrastructure tests
        ("oauth_mixin", run_oauth_mixin_tests, "OAuth mixin tests (token refresh, expiry, 401 handling, env var fallback)", False),
        ("fox_oauth", run_fox_oauth_tests, "Fox API OAuth tests (dual auth headers, 401 retry, initialize params)", False),
        # Kraken Energy (EDF/E.ON) tests
        ("kraken", run_kraken_tests, "Kraken API tests (init, GraphQL, tariff discovery, rate fetching, run lifecycle)", False),
        ("kraken_auth", run_kraken_auth_mixin_tests, "Kraken auth mixin tests (API key, email, refresh, 401 handling)", False),
        ("kraken_key", run_kraken_key_tests, "Kraken API key generator page tests (token check, key generation, Advanced menu)", False),
        ("clip_export_slots", run_clip_export_slots_tests, "Clip export slots tests", False),
        ("manual_overrides", run_manual_overrides_tests, "Manual window override tests", False),
        ("charge_freeze_only", run_charge_freeze_only_tests, "set_charge_freeze_only (no grid charging) tests", False),
        ("prune_dead_slots", run_prune_dead_slots_tests, "Prune dead plan slots tests", False),
        ("export_floor", run_export_floor_tests, "Realistic pv10 export floor, pinning and staircase merge tests", False),
        ("plan_pv10_hedge", run_plan_pv10_hedge_tests, "End to end: a bad PV10 forecast makes the overnight charge bigger", False),
        ("plan_freeze_export_fallback", run_plan_freeze_export_fallback_tests, "End to end: without Freeze Export a target export stands in for it", False),
        ("plan_dark_freeze", run_plan_dark_freeze_tests, "End to end: a Freeze Export with no solar is pruned to Demand", False),
        ("clip_charge_slots", run_clip_charge_slots_tests, "Clip charge slots tests", False),
        ("discard_unused_charge_slots", run_discard_unused_charge_slots_tests, "Discard unused charge slots tests", False),
        ("discard_unused_export_slots", run_discard_unused_export_slots_tests, "Discard unused export slots tests", False),
        ("marginal_costs", test_marginal_costs, "Marginal energy cost matrix tests", False),
        ("savings_stability", test_savings_stability, "Savings yesterday rate_low stability tests", False),
        ("calculate_yesterday", test_calculate_yesterday, "Calculate yesterday savings and IOG car-slot subtraction tests", False),
        ("history_days", run_history_days_tests, "History view replay and 7-day history", False),
        ("billing", run_billing_tests, "Octopus/Kraken billing parser, cache, sensor and History attach", False),
        ("billing_client_js", test_billing_client_js, "History billing columns, summary strip and day picker JS + API", False),
        ("cloud_modulation", run_cloud_modulation_tests, "Cloud/load divergence modulation tests", False),
        ("load_today_comparison", test_load_today_comparison, "load_today_comparison None-guard regression test", False),
        ("compare", test_compare, "Compare tariff engine tests (hardware overrides, bleed isolation)", False),
        ("gateway", run_gateway_tests, "GatewayMQTT component tests (protobuf, plan serialization, commands, telemetry)", False),
        ("optimise_levels", run_optimise_levels_tests, "Optimise levels tests", False),
        ("trim_export", run_trim_export_tests, "Export trim ordering (buffer from cheapest slot) tests", False),
        ("plan_tiebreak", run_plan_tiebreak_tests, "Plan fragmentation near-tie tie-break tests", False),
        ("plan_preclip", run_plan_preclip_tests, "Plan selection scores the pre-clip plan", True),
        ("clip_exposure", run_clip_exposure_tests, "Clipping exposure measure and the predbat.clip_exposure sensor", False),
        ("replay_manual_times", run_replay_manual_times_tests, "manual_all_times is derived from the manual time lists, including in a debug replay", False),
        ("plan_version_replace", run_plan_version_replace_tests, "A plan made by another Predbat version is always replaced", False),
        ("plan_charge_keep", run_plan_charge_keep_tests, "calculate_plan works out the running charge once for optimise_charge_limit to keep", False),
        ("record_length", run_record_length_tests, "The plan record ends just before the repeat of the cheap charge, also while a window is running", False),
        ("charge_soc_step", run_charge_soc_step_tests, "Charge optimiser SoC step grows with the battery to at most CHARGE_SOC_STEPS_MAX levels (#6454)", False),
        ("pv_calibration", run_pv_calibration_tests, "PV calibration: shrunk fit, band, evidence merge", False),
        ("pv_calibration_scan", run_pv_calibration_scan_tests, "PV calibration: history scanned into per-slot day evidence", False),
        ("pv_calibration_update", run_pv_calibration_update_tests, "PV calibration: evidence storage, scan schedule and save guards", False),
        ("pv_calibration_clipping", run_pv_calibration_clipping_tests, "PV calibration does not learn inverter clipping as forecast error", False),
        ("pv_calibration_day_scaling", run_pv_calibration_day_scaling_tests, "PV calibration per-day scaling keeps dull days at raw x adjustment", False),
        ("export_commitment", run_export_commitment_tests, "Forced-export commitment / anti-flapping tests", False),
        ("export_threshold_per_step", run_export_threshold_per_step_tests, "metric_min_improvement_export charged per 5 minutes of export", False),
        ("export_gate_nominal", run_export_gate_nominal_tests, "An export must earn its keep on the nominal metric", False),
        ("min_export_length", run_min_export_length_tests, "Minimum export window length per inverter type (#6434)", False),
        ("export_oncharge_slot", run_export_oncharge_slot_tests, "No slot both charges and exports with export-on-charge off (#6553)", False),
        ("band_hold_penalty", run_band_hold_penalty_tests, "Powerwall 81-96% hold costs its grid top-up losses in metric_keep (#6423)", False),
        ("optimise_solar", run_optimise_solar_tests, "Optimise export more solar tests", False),
        ("optimise_windows_kernel", run_optimise_all_windows_kernel_tests, "Optimise all windows tests with the C++ kernel", False),
        ("optimise_swap_charge", run_optimise_swap_charge_tests, "Optimise pairwise charge-window swap tests", False),
        ("optimise_export_with_charge", run_optimise_export_with_charge_tests, "Joint charge/export move on combined export windows", False),
        ("metric_series", run_metric_series_tests, "run_prediction_metric skips the SoC series of its pv10 and pv90 runs", False),
        ("optimise_swap_export", run_optimise_swap_export_tests, "Optimise pairwise export-window swap tests", False),
        ("optimise_detailed_pass", run_optimise_detailed_pass_tests, "Detailed charge/export window pass mainline bands", False),
        ("network_guard", test_network_guard, "Unit tests may not reach the network: non-local lookups and connects fail the test", False),
        ("debug_yaml_cache", test_debug_yaml_cache, "Debug dump parse cache used by the test runner", False),
        ("debug_yaml_safe_load", run_debug_yaml_safe_load_tests, "Replaying a debug dump never runs code the dump names", False),
        ("debug_cases", run_debug_cases, "Debug case file tests", False),
        ("annual_config", test_annual_config, "Annual prediction config validation tests", False),
        ("annual_bootstrap", test_annual_bootstrap, "Annual prediction bootstrap and state reset tests", False),
        ("annual_sampling", test_annual_sampling, "Annual prediction sample selection tests", False),
        ("annual_weekday_sampling", test_annual_weekday_sampling, "Annual weekday-spread sample selection tests", False),
        ("annual_scenarios", test_annual_scenarios, "Annual prediction scenario helper tests", False),
        ("annual_results", test_annual_results, "Annual prediction results assembly tests", False),
        ("annual_cli", test_annual_cli, "Annual prediction CLI output tests", False),
        ("annual_cli_fast_flag", test_annual_cli_fast_flag, "Annual CLI --fast flag tests", False),
        ("annual_interpolate", test_annual_interpolate, "Annual fast-mode interpolation curve tests", False),
        ("annual_fast_mode_assembly", test_annual_fast_mode_assembly, "Annual fast-mode assembly tests", False),
        ("annual_curve_reference", test_annual_curve_reference, "Annual fast-mode curve reference scoring", False),
        ("annual_cli_machine", test_annual_cli_machine, "Annual CLI machine mode tests", False),
        ("annual_cli_machine_end_to_end", test_annual_cli_machine_end_to_end, "Annual CLI machine mode end-to-end tests", False),
        ("annual_cli_export_compare", test_annual_cli_export_compare_flags, "Annual CLI export-compare flag tests", False),
        ("annual_cli_overrides_shapes", test_annual_cli_apply_cli_overrides_config_shapes, "Annual CLI apply_cli_overrides config-shape and error-handling tests", False),
        ("annual_cli_export_compare_table", test_annual_cli_export_compare_table, "Annual CLI export-compare table tests", False),
        ("annual_cli_export_compare_table_partial_failure", test_annual_cli_export_compare_table_partial_failure, "Annual CLI export-compare table partial-failure (scenarios=None) tests", False),
        ("annual_cli_export_compare_table_baseline_fallback", test_annual_cli_export_compare_table_baseline_fallback, "Annual CLI export-compare table baseline-fallback and delta-sign tests", False),
        ("annual_cli_export_compare_table_months_requested_wording", test_annual_cli_export_compare_table_months_requested_wording, "Annual CLI export-compare table months_requested wording tests", False),
        ("annual_job", test_annual_job, "Annual subprocess job control tests", False),
        ("annual_job_error_paths", test_annual_job_error_paths, "Annual subprocess cancel, supervisor-callback and progress-read error branches", False),
        ("annual_run_single", test_annual_run_single, "Annual prediction end-to-end run tests (single month)", False),
        ("annual_run_fast_mode", test_annual_run_fast_mode, "Annual prediction fast-mode run tests", False),
        ("annual_run_weather", test_annual_run_weather, "Annual prediction weather-driven run tests", False),
        ("annual_run_day_failures", test_annual_run_day_failures, "Annual prediction per-day failure handling tests", False),
        ("annual_run_day_plans", test_annual_run_day_plans, "Annual prediction per-day plan shape tests", False),
        ("annual_run_load_source", test_annual_run_load_source, "Annual prediction load-source handling tests", False),
        ("annual_export_sweep_baseline_fallback", test_annual_export_sweep_baseline_fallback, "Annual export sweep baseline-fallback tests", False),
        ("annual_store", test_annual_store, "Annual run store tests", False),
        ("annual_costs", test_annual_costs, "Annual install cost and payback model tests", False),
        ("annual_export_sweep", test_annual_export_sweep, "Annual multi-export-tariff sweep tests", False),
        ("annual_export_sweep_dno_region", test_annual_export_sweep_dno_region, "Annual export sweep dno_region templating validation tests", False),
        ("annual_export_sweep_tariff_threading", test_annual_export_sweep_tariff_threading, "Annual export sweep per-tariff threading regression tests", False),
        ("annual_export_sweep_card_shape", test_annual_export_sweep_card_shape, "Annual export sweep by_export card shape tests", False),
        ("annual_export_sweep_rates_synthesised", test_annual_export_sweep_rates_synthesised, "Annual export sweep rates_synthesised semantics tests", False),
        ("annual_export_sweep_run", test_annual_export_sweep_run, "Annual export sweep run() caveat-scoping and terminal-progress tests", False),
        ("tariff_catalogue", test_tariff_catalogue, "Tariff catalogue tests", False),
        ("annual_integration", run_annual_integration_isolated, "Annual prediction integration tests", True),
        ("load_ml", test_load_ml, "ML Load Forecaster tests (MLP, training, persistence, validation)", True),
        ("load_ml_component", test_load_ml_component, "LoadMLComponent wrapper tests (init guards, fetch variants, run gates, training outcomes, database history, entity publish)", False),
        ("load_ml_component_quick", test_load_ml_component_quick, "Fast LoadMLComponent plumbing tests (subtractions, fetch variants, channel shifting, run branches, database round trip)", False),
        ("load_predictor_quick", test_load_predictor_quick, "Fast LoadPredictor guard and conversion tests (chunking, dataset guards, normalisation, predict/save/load, curriculum)", False),
        ("annual_quick", test_annual_quick, "Fast annual.py guard and orchestration tests (step data, billing, prepare_sample, scenarios), and two real days with unpaid export", False),
        # Autoregressive rollout collapse: long-range forecast must keep repeatable daily events (#4673)
        ("load_ml_rollout", run_load_ml_rollout_tests, "ML load rollout vs daily-pattern blend tests", False),
        # ML training memory: dataset construction, normalisation dtype and statistics accuracy
        ("ml_memory", run_ml_memory_tests, "ML training memory tests", False),
        ("ml_training_bitwise", run_ml_training_bitwise_tests, "ML training bit-identity tests", False),
        ("ml_lean_inference", run_ml_lean_inference_tests, "ML lean inference between trainings tests", False),
        # Production-scale ML training harness against a captured history fixture
        ("ml_training_perf", run_ml_training_perf_tests, "ML training performance tests", True),
        ("random", run_random_scenario_tests, "Random scenario plan regression against the committed baseline", False),
        ("random_reapply", run_random_scenario_reapply_tests, "Running a random scenario leaves it unchanged, so a re-run plans identically", False),
        ("random_metric", run_random_scenario_metric_tests, "The random scenario harness records the planner's own metric for the final plan", False),
        ("random_dawn_surplus", run_random_scenario_dawn_surplus_tests, "A battery holding energy at dawn before a clipped solar day exports it at the night rate", False),
        ("random_axle_precharge", run_random_scenario_axle_precharge_tests, "Charging at the peak rate ahead of an Axle event does not make the peak a published low rate", False),
        ("random_generator", run_random_scenario_generator_tests, "The committed random scenarios are what the generator makes, with no iBoost conflict", False),
        # Slow: 17 harness start-ups, each a full plan and execute (about 18s locally, 44s on CI)
        ("gecloud_budget_harness", run_gecloud_budget_harness_tests, "GE Cloud API budget harness unit tests", True),
        ("gecloud_api_budget", run_gecloud_api_budget, "GE Cloud API calls over a simulated day (baseline measurement)", True),
        ("debug_history", test_debug_history, "Rolling debug-history snapshot buffer tests", False),
        ("debug_history_capture", test_debug_history_capture, "Debug history capture throttle/force-capture tests", False),
        ("debug_history_capture_alignment", test_debug_history_capture_slot_alignment, "Debug history capture timestamp is floored to the plan slot grid", False),
        ("debug_history_count_range", test_debug_history_count_range, "Debug history snapshot count range reaches a fortnight and still clamps (#5070)", False),
    ]

    # Parse command line arguments
    parser = argparse.ArgumentParser(description="Predbat unit tests")
    parser.add_argument("--debug_file", action="store", help="Enable debug output")
    parser.add_argument("--replay_log", action="store", help="With --debug_file: replay this Predbat log forwards from the debug yaml and compare each re-plan's export windows with the log's")
    parser.add_argument("--replay_until", action="store", help="With --replay_log: stop the replay at the first HH:MM after the yaml (the next day if that time has passed)")
    parser.add_argument("--replay_simulate", action="store_true", help="With --replay_log: simulate the battery under the replayed plan from actual PV and load, instead of taking SoC from the log")
    parser.add_argument(
        "--replay_pv_outcome",
        action="store",
        choices=list(PV_OUTCOMES) + ["all"],
        help="With --replay_log (implies --replay_simulate): feed the simulated battery the yaml's PV10/PV50/PV90 forecast instead of the logged PV, while re-plans keep the live forecasts; 'all' runs each outcome in turn and prints a cost table",
    )
    parser.add_argument("--override", action="append", help="With --debug_file: override a setting after restoring the yaml, as name=value (repeatable), for what-if replays")
    parser.add_argument("--replay_chart", action="store", help="With --replay_log: also write a PNG chart of SoC and the live vs replayed export plan to this file")
    parser.add_argument("--replay_json", action="store", help="With --replay_log: also write the comparison as JSON to this file - a summary, then one record per run with the plans and prediction metrics that differ and the first differing plan line")
    parser.add_argument("--full_debug", action="store_true", help="Enable full debug output")
    parser.add_argument("--redo", action="store_true", help="Redo rates, load model and octopus slots for debug test")
    parser.add_argument("--compare", action="store_true", help="Run compare")
    parser.add_argument("--test", "-t", action="append", help="Run specific test(s) by name or test function name (can be used multiple times, use --list to see available tests)")
    parser.add_argument("--keyword", "-k", action="store", help="Run tests whose name or function name contains the keyword (e.g., -k carbon_ runs all carbon tests; a leading test_ is ignored)")
    parser.add_argument("--list", "-l", action="store_true", help="List all available tests")
    # Named from the registry rather than hard-coded: the previous literal list had drifted to
    # name three tests that are not marked slow at all, while the four that are went unmentioned.
    slow_test_names = ", ".join(name for name, _func, _desc, slow in TEST_REGISTRY if slow) or "none currently marked slow"
    parser.add_argument("--quick", "-q", action="store_true", help=f"Skip slow tests ({slow_test_names})")
    parser.add_argument(
        "--jobs",
        "-j",
        default="1",
        metavar="N",
        help=f"Run the selected tests in N worker processes at once, each taking the next test as it finishes one; a failed worker's log is printed at the end. 'auto' (what ./run_all passes) runs up to {AUTO_JOBS} for the whole suite, and one when tests are picked with --test or -k, or with --shuffle",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)  # One of --jobs's workers: runs the tests named on stdin
    parser.add_argument("--timings-out", action="store", metavar="PATH", help="Write each test's run time to PATH as JSON, as tests/test_timings.json holds for --jobs to hand out the longest first")
    parser.add_argument("--shuffle", action="store_true", help="Run the selected tests in a random order, to look for shared-fixture state leaks between tests (see #5079)")
    parser.add_argument("--shuffle-seed", type=int, default=None, metavar="N", help="Seed for --shuffle (default: a random seed, printed at the start of the run)")
    parser.add_argument("--plot", action="store_true", help="Display failure plots on screen (blocks until closed); the PNG is written either way")
    parser.add_argument("--random-generate", action="store_true", help="Generate random benchmark scenarios and write to a YAML file")
    parser.add_argument("--random-count", type=int, default=100, metavar="N", help="Number of random scenarios to generate (default: 100)")
    parser.add_argument("--random-seed", type=int, default=0, metavar="N", help="Starting random seed (default: 0)")
    parser.add_argument("--random-output", default="random_scenarios.yaml", metavar="PATH", help="Output YAML file for generated scenarios (default: random_scenarios.yaml)")
    parser.add_argument("--random-run", action="store_true", help="Run all scenarios from a scenarios YAML file and save results to JSON")
    parser.add_argument("--random-scenarios", default="random_scenarios.yaml", metavar="PATH", help="Scenarios YAML file to load for --random-run (default: random_scenarios.yaml)")
    parser.add_argument("--random-scenario", type=int, default=None, metavar="N", help="Run only scenario with this id number (default: run all)")
    parser.add_argument("--random-template", metavar="PATH", help="Template debug YAML file to use as baseline for --random-run (required)")
    parser.add_argument("--random-results", default="random_results.json", metavar="PATH", help="Output JSON file for benchmark results (default: random_results.json)")
    parser.add_argument("--random-compare", nargs=2, metavar=("FILE_A", "FILE_B"), help="Compare two random_results JSON files and print a diff table")
    parser.add_argument("--random-profile", action="store_true", help="Run cProfile on a single scenario's optimisation")
    parser.add_argument("--random-profile-lines", type=int, default=30, metavar="N", help="Number of top functions to show in profile output (default: 30)")
    parser.add_argument("--random-profile-sort", default="cumulative", metavar="KEY", help="pstats sort key: cumulative, tottime, calls (default: cumulative)")
    parser.add_argument("--random-profile-output", default=None, metavar="PATH", help="Optional .prof file to write raw profile data to")
    parser.add_argument("--random-profile-callers", default=None, metavar="FUNC", help="Print caller breakdown for a specific function name (e.g. round)")
    parser.add_argument("--random-profile-line", action="append", metavar="MOD:FUNC", dest="random_profile_line", help="Line-profile a specific function (e.g. prediction:run_prediction). Can be used multiple times. Requires line_profiler.")
    args = parser.parse_args()

    # Failure plots are written to PNG either way; --plot also opens them on screen, which blocks
    # until the window is closed and so would stall an unattended run.
    set_plot_enabled(args.plot)

    # List available tests
    if args.list:
        print("Available tests:")
        print("-" * 70)
        for name, _, desc, slow in TEST_REGISTRY:
            slow_marker = " [slow]" if slow else ""
            print(f"  {name:25s} - {desc}{slow_marker}")
        print("-" * 70)
        print("\nUsage: python unit_test.py --test <test_name>")
        print("       python unit_test.py --test basic_rates")
        print("       python unit_test.py --test basic_rates --test units  # Multiple tests")
        print("       python unit_test.py -k carbon_  # Run all tests matching 'carbon_'")
        print("       python unit_test.py --quick  # Skip slow tests")
        sys.exit(0)

    if args.random_generate:
        print("**** Generating {} random scenario(s) starting from seed {} ****".format(args.random_count, args.random_seed))
        scenarios = generate_scenarios(args.random_count, args.random_seed)
        save_scenarios(scenarios, args.random_output)
        sys.exit(0)

    serial_reason = next(
        (
            reason
            for reason, applies in (("--test", args.test), ("-k", args.keyword), ("--shuffle", args.shuffle), ("--worker", args.worker), ("--debug_file", args.debug_file), ("--random", args.random_run or args.random_profile or args.random_compare))
            if applies
        ),
        None,
    )
    jobs = resolve_jobs(args.jobs, usable_cpus(available_cpu_count()), serial_reason)
    if jobs is None:
        print("ERROR: --jobs takes a number of workers or 'auto', not '{}'".format(args.jobs))
        sys.exit(1)
    args.jobs = jobs

    if args.jobs > 1:
        # Each line out as it is printed: the workers' progress is the only sign a long run is alive, and stdout is a
        # pipe on CI (and a file when redirected), which Python would otherwise buffer until the run ends
        sys.stdout.reconfigure(line_buffering=True)
        if args.worker or args.debug_file or args.random_run or args.random_profile or args.random_compare:
            print("ERROR: --jobs runs the test registry; it can't be combined with --debug_file or the --random options")
            sys.exit(1)
        tests_to_run, error = choose_tests(TEST_REGISTRY, keyword=args.keyword, test_names=args.test)
        if error:
            print(error)
            sys.exit(1)
        skipped_count = sum(1 for entry in tests_to_run if args.quick and entry[3])
        tests_to_run = [entry for entry in tests_to_run if not (args.quick and entry[3])]
        timings = load_timings(TIMINGS_FILE)
        if args.shuffle:
            shuffle_seed = args.shuffle_seed if args.shuffle_seed is not None else random.randrange(2**32)
            random.Random(shuffle_seed).shuffle(tests_to_run)
            print(f"**** Shuffled test order with seed {shuffle_seed} ****")
        else:
            tests_to_run = order_longest_first(tests_to_run, timings)
        log_dir = tempfile.mkdtemp(prefix="predbat_workers_")
        # PREDBAT_COVERAGE makes each worker measure itself (see worker_commands) and gate the run on the
        # module coverage floor below, as the nightly coverage-floor job does for the whole suite
        commands = worker_commands(os.path.abspath(__file__), args.jobs, log_dir, ["--plot"] if args.plot else [], coverage=os.environ.get("PREDBAT_COVERAGE") == "1")
        env = worker_environment(CALLER_ENVIRONMENT, args.jobs, usable_cpus(available_cpu_count()))
        print("**** Running {} test(s) in {} workers with {} BLAS thread(s) each, logs in {} ****".format(len(tests_to_run), args.jobs, env[BLAS_THREAD_VARIABLES[0]], log_dir))
        start = time.time()
        results, never_run = run_workers(commands, [entry[0] for entry in tests_to_run], log_dir, run_dir=os.getcwd(), env=env, timings=timings)
        if args.timings_out:
            merge_timings(worker_timings_paths(commands), args.timings_out)
        for index, returncode, elapsed, _, worker_ran in results:
            print("**** Worker {}/{} {} after {:.0f}s, {} test(s) ****".format(index, args.jobs, "passed" if returncode == 0 else "FAILED", elapsed, len(worker_ran)))
        if never_run:
            print("**** ERROR: {} test(s) never ran, as every worker had stopped: {} ****".format(len(never_run), " ".join(never_run)))
        if never_run or any(returncode != 0 for _, returncode, _, _, _ in results):
            print("**** ERROR: Some tests failed ({:.0f}s) ****".format(time.time() - start))
            sys.exit(1)
        skipped = "{} slow tests skipped, ".format(skipped_count) if skipped_count else ""
        print("**** All tests passed in {} workers ({}{:.0f}s) ****".format(args.jobs, skipped, time.time() - start))
        if os.environ.get("PREDBAT_COVERAGE") == "1":
            checker = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools", "check_module_coverage.py"))
            gate_code = gate_worker_coverage(log_dir, os.path.join(os.getcwd(), ".coverage"), checker)
            if gate_code != 0:
                print("**** ERROR: coverage floor not met ****")
                sys.exit(gate_code)
            print("**** Coverage floor met ****")
        sys.exit(0)

    if os.environ.get("PREDBAT_COVERAGE") == "1" and not args.worker:
        # The gate only runs when --jobs hands the tests to workers that measure themselves; a serial run
        # would check nothing and exit 0, so fail loudly instead of letting the flag do nothing
        print("**** ERROR: PREDBAT_COVERAGE needs --jobs 2 or more, as only workers measure themselves ****")
        sys.exit(1)

    print("**** Starting Predbat tests ****")
    # Used by the debug-file, random-scenario and profiling paths below. The registry test
    # loop does not share this one - it builds a fresh instance per test (see GH#5079).
    my_predbat = create_predbat()
    print("**** Testing Predbat ****")
    failed = False

    if args.random_run:
        if not args.random_template:
            print("ERROR: --random-template is required with --random-run")
            sys.exit(1)
        run_scenarios_from_file(my_predbat, args.random_scenarios, args.random_template, args.random_results, debug=args.full_debug, scenario_id=args.random_scenario)
        sys.exit(0)

    if args.random_compare:
        compare_results(args.random_compare[0], args.random_compare[1])
        sys.exit(0)

    if args.random_profile:
        if not args.random_template:
            print("ERROR: --random-template is required with --random-profile")
            sys.exit(1)
        profile_scenario(
            my_predbat,
            args.random_scenarios,
            args.random_template,
            scenario_id=args.random_scenario if args.random_scenario is not None else 0,
            top_n=args.random_profile_lines,
            sort_key=args.random_profile_sort,
            prof_output=args.random_profile_output,
            callers_of=args.random_profile_callers,
            line_profile_funcs=args.random_profile_line,
        )
        sys.exit(0)

    overrides = dict(parse_override(text) for text in (args.override or []))
    if args.replay_pv_outcome or (args.debug_file and args.replay_log):
        try:
            results = run_log_replays(my_predbat, args, overrides)
        except ValueError as error:
            print("ERROR: {}".format(error))
            sys.exit(2)
        if args.replay_pv_outcome:
            print("\n".join(format_outcome_table(results)))
        sys.exit(0)

    if args.debug_file:
        run_single_debug(args.debug_file, my_predbat, args.debug_file, compare=args.compare, debug=args.full_debug, redo=args.redo, overrides=overrides)
        sys.exit(0)

    # Collect tests to run based on arguments: -k, then --test, else everything. Both accept the registry name, the test function name, or a
    # registry name typed with "test_" in front
    tests_to_run, error = choose_tests(TEST_REGISTRY, keyword=args.keyword, test_names=args.test)
    if error:
        print(error)
        sys.exit(1)

    if args.worker:
        # One of --jobs's workers: the tests come one at a time on stdin, each sent once the last has finished
        registry_by_name = {entry[0]: entry for entry in TEST_REGISTRY}
        tests_to_run = (registry_by_name[line.strip()] for line in sys.stdin if line.strip())

    if args.shuffle and not args.worker:
        shuffle_seed = args.shuffle_seed if args.shuffle_seed is not None else random.randrange(2**32)
        random.Random(shuffle_seed).shuffle(tests_to_run)
        print(f"**** Shuffled test order with seed {shuffle_seed} ****")

    if not args.worker:
        print(f"**** Running {len(tests_to_run)} test(s) ****")
    # Any test that reaches past the loopback interface fails, naming the host - see tests/network_guard.py
    network_guard.install()
    # Single loop to run all collected tests
    total_time = 0
    skipped_count = 0
    timings = {}
    # A serial run's per-test lines start as --jobs's do: the time so far, an estimate of the time left from the timings
    # table, and [N/M], here the test's place in the run rather than its worker. A worker prints them bare, as the --jobs
    # parent reads them from the start of the line and adds its own
    run_names = [entry[0] for entry in tests_to_run if not (args.quick and entry[3])] if not args.worker else []
    progress = None if args.worker else Progress(run_names, load_timings(TIMINGS_FILE))
    run_index = 0

    def say(line):
        """Print one of the runner's per-test lines, with the progress column in front in a serial run."""
        print(progress_line(progress.column(), run_index, len(run_names), line) if progress else line)

    for name, func, desc, slow in tests_to_run:
        if args.quick and slow:
            print(f"**** Skipping: {name} (slow) ****")
            skipped_count += 1
            continue
        run_index += 1
        if progress:
            progress.started(name)

        # Show descriptive message for keyword/specific tests, simple for full suite.
        # The wall-clock stamps bracket each test so a run that stalls can be read straight
        # from the log: the elapsed figure below only appears once a test returns, so a test
        # still running (or one that hung) is identified by its unmatched start stamp.
        say(f"**** Running: {name} - {desc} (start {time.strftime('%H:%M:%S')}) ****")

        # Each test gets a PredBat of its own, so state an earlier test left behind cannot
        # reach it. Sharing one instance across the whole run made a test that mutated it
        # without restoring break whichever unrelated test happened to follow, depending on
        # the order they ran in (GH#5079). create_predbat() costs about 22ms, which is lost
        # in the noise of the suite as a whole.
        my_predbat = create_predbat()

        start_time = time.time()
        test_failed = func(my_predbat)
        elapsed = time.time() - start_time
        for attempt in network_guard.take_attempts():
            say(f"**** ERROR: Test {name} tried to reach the network: {attempt} - stub the call instead ****")
            test_failed = True
        total_time += elapsed
        timings[name] = elapsed
        if progress:
            progress.finished(name, elapsed)
        end_stamp = time.strftime("%H:%M:%S")

        if test_failed:
            if args.keyword or args.test:
                say(f"**** ERROR: Test {name} FAILED in {elapsed:.2f}s (end {end_stamp}) ****")
            else:
                say(f"**** {name}: FAILED in {elapsed:.2f}s (end {end_stamp}) ****")
            failed = True
        else:
            if args.keyword or args.test:
                say(f"**** Test {name} PASSED in {elapsed:.2f}s (end {end_stamp}) ****")
            else:
                say(f"**** {name}: PASSED in {elapsed:.2f}s (end {end_stamp}) ****")
        if args.worker:
            # Asks --jobs for the next test. A failure also ends the loop below, as it ends a serial run
            print(f"**** Worker finished: {name} {'failed' if test_failed else 'passed'} ****", flush=True)
        if failed:
            break

    if args.timings_out:
        write_timings(timings, args.timings_out)

    # Report results
    if failed:
        print(f"**** ERROR: Some tests failed (total time: {total_time:.2f}s) ****")
        sys.exit(1)

    if skipped_count > 0:
        print(f"**** All tests passed ({skipped_count} slow tests skipped, total time: {total_time:.2f}s) ****")
    else:
        print(f"**** All tests passed (total time: {total_time:.2f}s) ****")
    sys.exit(0)


if __name__ == "__main__":
    main()
