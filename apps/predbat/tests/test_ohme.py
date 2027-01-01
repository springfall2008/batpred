# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for Ohme EV charger integration
"""

import datetime
import time
import unittest.mock
import pytz
from unittest.mock import patch, MagicMock, AsyncMock
from typing import Dict, Optional
from tests.test_infra import run_async

# Import ohme module components
import sys
import os

# Add parent directory to path for imports
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
from car_charger_control import ChargerControlDeferred
from component_base import ComponentBase
from coordinator import Coordinator, charger_record
from fetch import Fetch
from ohme import (
    CAR_DISCOVERY_ENTITY_SPEC,
    CHARGER_DISCOVERY_ENTITY_SPEC,
    ENERGY_TODAY_ENTITY,
    MAX_ENERGY_GAP_SECONDS,
    OHME_CONTROL_STATE,
    OHME_STORAGE_MODULE,
    POWER_WATTS_ENTITY,
    ApiException,
    OhmeAPI,
    OhmeApiClient,
    ChargerStatus,
    ChargerMode,
    ChargeSlot,
    ChargerPower,
    time_next_occurs,
    slot_list,
    vehicle_to_name,
)


# ============================================================================
# Mock data constants
# ============================================================================

MOCK_LOGIN_RESPONSE = {
    "idToken": "test_firebase_token_abc123",
    "refreshToken": "test_refresh_token_xyz789",
    "expiresIn": "3600"
}

MOCK_DEVICE_INFO_RESPONSE = {
    "chargeDevices": [{
        "id": "TEST-SERIAL-123",
        "modelTypeDisplayName": "Ohme Home Pro",
        "firmwareVersionLabel": "1.2.3",
        "modelCapabilities": {
            "solarModes": ["solar_boost"],
            "ct_clamp": True
        },
        "optionalSettings": {
            "solar_enabled": False
        }
    }],
    "cars": [{
        "id": "car-123",
        "name": "Tesla Model 3",
        "model": {
            "make": "Tesla",
            "modelName": "Model 3",
            "availableFromYear": 2017,
            "brand": {"name": "Tesla"}
        }
    }],
    "userSettings": {
        "chargeSettings": [{
            "enabled": True,
            "value": 15.0
        }]
    },
    "tariff": None
}

MOCK_CHARGE_SESSION_RESPONSE = {
    "mode": "SMART_CHARGE",
    "power": {"watt": 7200, "amp": 32, "volt": 230},
    "batterySoc": {"wh": 15000, "percent": 75},
    "car": {"batterySoc": {"percent": 75}},
    "appliedRule": {
        "targetPercent": 80,
        "targetTime": 25200,  # 07:00 in seconds
        "preconditioningEnabled": True,
        "preconditionLengthMins": 30
    },
    "allSessionSlots": [
        {"startTimeMs": 1703030400000, "endTimeMs": 1703034000000, "watts": 7200},
        {"startTimeMs": 1703034000000, "endTimeMs": 1703037600000, "watts": 7200}
    ]
}

MOCK_NEXT_SESSION_RESPONSE = {
    "rule": {
        "id": "rule-123",
        "targetPercent": 80,
        "targetTime": 25200,
        "preconditioningEnabled": False,
        "preconditionLengthMins": 0
    }
}

MOCK_ADVANCED_SETTINGS_RESPONSE = {
    "online": True,
    "clampConnected": True,
    "clampAmps": 32.5
}


# ============================================================================
# Mock OhmeApiClient
# ============================================================================

class MockOhmeApiClient(OhmeApiClient):
    """Mock API client for testing without real HTTP calls"""

    def __init__(self, email="test@example.com", password="test_password"):
        """Initialize mock client"""
        # Mock log function
        self.log_messages = []
        def mock_log(msg):
            self.log_messages.append(msg)

        # Initialize parent with mock log
        super().__init__(email, password, mock_log)

        # Mock response data
        self.mock_responses = {}
        self.request_log = []

        # Set default mock responses
        self.setup_default_responses()

    def setup_default_responses(self):
        """Setup default mock responses"""
        self.mock_responses = {
            ("GET", "/v1/chargeSessions"): [MOCK_CHARGE_SESSION_RESPONSE],
            ("GET", "/v1/chargeSessions/nextSessionInfo"): MOCK_NEXT_SESSION_RESPONSE,
            ("GET", "/v1/users/me/account"): MOCK_DEVICE_INFO_RESPONSE,
            ("GET", "/v1/chargeDevices/TEST-SERIAL-123/advancedSettings"): MOCK_ADVANCED_SETTINGS_RESPONSE,
            ("PUT", "/v1/chargeSessions/TEST-SERIAL-123/approve?approve=true"): True,
            ("POST", "/v1/chargeSessions/TEST-SERIAL-123/stop"): "OK",
            ("POST", "/v1/chargeSessions/TEST-SERIAL-123/resume"): "OK",
        }

    def set_mock_response(self, method, url, response):
        """Set a specific mock response"""
        self.mock_responses[(method, url)] = response

    async def _make_request(self, method: str, url: str, data: Optional[Dict] = None, skip_json: bool = False):
        """Mock _make_request to return predefined responses"""
        # Log the request
        self.request_log.append({
            "method": method,
            "url": url,
            "data": data,
            "skip_json": skip_json
        })

        # Find matching response
        # Try exact URL match first
        key = (method, url)
        if key in self.mock_responses:
            return self.mock_responses[key]

        # Try pattern matching for parameterized URLs
        for (mock_method, mock_url), response in self.mock_responses.items():
            if method == mock_method:
                # Check if URL patterns match (e.g., with {serial} placeholder)
                if "/v1/chargeSessions/" in mock_url and "/v1/chargeSessions/" in url:
                    return response
                elif "/v1/chargeDevices/" in mock_url and "/v1/chargeDevices/" in url:
                    return response
                elif "/v1/chargeRules/" in mock_url and "/v1/chargeRules/" in url:
                    return response
                elif "/v1/car/" in mock_url and "/v1/car/" in url:
                    return response

        # Default response for PUT requests
        if method == "PUT":
            return True

        # Default response for POST requests with skip_json
        if method == "POST" and skip_json:
            return "OK"

        # If no match, return empty dict
        return {}


# ============================================================================
# Helper Function Tests
# ============================================================================


def test_ohme(my_predbat=None):
    """
    ======================================================================
    OHME EV CHARGER TEST SUITE
    ======================================================================
    Comprehensive test suite for Ohme EV charger integration including:
    - Helper functions (time_next_occurs, slot_list, vehicle_to_name)
    - OhmeApiClient methods (status, mode, power, slots, vehicles)
    - API operations (login, refresh, get_charge_session, update_device_info)
    - HTTP operations (_make_request with GET/POST/PUT)
    - OhmeAPI component (publish_data, run method, event handlers)
    - HA event handlers (select, number, switch)
    """
    print("\n" + "="*70)
    print("OHME EV CHARGER TEST SUITE")
    print("="*70)

    # Sub-test registry - each entry is (key, function, description)
    sub_tests = [
        ("time_next_today", _test_ohme_time_next_occurs_today, "time_next_occurs for a time later today"),
        ("time_next_tomorrow", _test_ohme_time_next_occurs_tomorrow, "time_next_occurs for a time tomorrow"),
        ("slot_list_empty", _test_ohme_slot_list_empty, "slot_list with empty slots"),
        ("slot_list_single", _test_ohme_slot_list_single, "slot_list with single slot"),
        ("slot_list_merged", _test_ohme_slot_list_merged, "slot_list with merged slots"),
        ("vehicle_name_custom", _test_ohme_vehicle_to_name_custom, "vehicle_to_name with custom name"),
        ("vehicle_name_model", _test_ohme_vehicle_to_name_model, "vehicle_to_name with model name"),
        ("status_charging", _test_ohme_client_status_charging, "OhmeApiClient status CHARGING"),
        ("status_unplugged", _test_ohme_client_status_unplugged, "OhmeApiClient status UNPLUGGED"),
        ("status_pending", _test_ohme_client_status_pending_approval, "OhmeApiClient status PENDING_APPROVAL"),
        ("mode_smart", _test_ohme_client_mode_smart_charge, "OhmeApiClient mode SMART_CHARGE"),
        ("mode_max", _test_ohme_client_mode_max_charge, "OhmeApiClient mode MAX_CHARGE"),
        ("power", _test_ohme_client_power, "OhmeApiClient power property"),
        ("target_soc_progress", _test_ohme_client_target_soc_in_progress, "OhmeApiClient target_soc in progress"),
        ("target_soc_paused", _test_ohme_client_target_soc_paused, "OhmeApiClient target_soc paused"),
        ("target_time", _test_ohme_client_target_time, "OhmeApiClient target_time"),
        ("slots", _test_ohme_client_slots, "OhmeApiClient slots property"),
        ("vehicles", _test_ohme_client_vehicles, "OhmeApiClient vehicles property"),
        ("current_vehicle", _test_ohme_client_current_vehicle, "OhmeApiClient current_vehicle"),
        ("pause_charge", _test_ohme_client_async_pause_charge, "async_pause_charge"),
        ("resume_charge", _test_ohme_client_async_resume_charge, "async_resume_charge"),
        ("approve_charge", _test_ohme_client_async_approve_charge, "async_approve_charge"),
        ("max_charge_enable", _test_ohme_client_async_max_charge_enable, "max_charge enable"),
        ("max_charge_disable", _test_ohme_client_async_max_charge_disable, "max_charge disable"),
        ("set_target", _test_ohme_client_async_set_target, "async_set_target"),
        ("set_target_unplugged", _test_ohme_client_async_set_target_unplugged, "async_set_target after the car is unplugged"),
        ("set_target_replugged", _test_ohme_client_async_set_target_replugged, "async_set_target does not reuse a rule from an earlier plug-in"),
        ("get_session", _test_ohme_client_async_get_charge_session, "async_get_charge_session"),
        ("update_device", _test_ohme_client_async_update_device_info, "async_update_device_info"),
        ("login_success", _test_ohme_client_async_login_success, "login success"),
        ("refresh_no_token", _test_ohme_client_async_refresh_session_no_token, "refresh session no token"),
        ("refresh_recent", _test_ohme_client_async_refresh_session_recent_token, "refresh session recent token"),
        ("refresh_expired", _test_ohme_client_async_refresh_session_expired_token, "refresh session expired"),
        ("refresh_failure", _test_ohme_client_async_refresh_session_failure, "refresh session failure"),
        ("make_request_get", _test_ohme_client_make_request_get_success, "_make_request GET"),
        ("make_request_put", _test_ohme_client_make_request_put_success, "_make_request PUT"),
        ("make_request_post_json", _test_ohme_client_make_request_post_json, "_make_request POST JSON"),
        ("make_request_post_text", _test_ohme_client_make_request_post_skip_json, "_make_request POST text"),
        ("make_request_error", _test_ohme_client_make_request_api_error, "_make_request API error"),
        ("make_request_session", _test_ohme_client_make_request_creates_session, "_make_request creates session"),
        ("session_retry", _test_ohme_client_async_get_charge_session_retry, "session retry on CALCULATING"),
        ("set_mode_max", _test_ohme_client_async_set_mode_max_charge, "async_set_mode MAX_CHARGE"),
        ("set_mode_smart", _test_ohme_client_async_set_mode_smart_charge, "async_set_mode SMART_CHARGE"),
        ("set_mode_paused", _test_ohme_client_async_set_mode_paused, "async_set_mode PAUSED"),
        ("set_mode_string", _test_ohme_client_async_set_mode_string, "async_set_mode string"),
        ("set_vehicle_found", _test_ohme_client_async_set_vehicle_found, "async_set_vehicle found"),
        ("set_vehicle_not_found", _test_ohme_client_async_set_vehicle_not_found, "async_set_vehicle not found"),
        ("update_schedule_all", _test_ohme_client_async_update_schedule_all_params, "async_update_schedule all params"),
        ("update_schedule_partial", _test_ohme_client_async_update_schedule_partial_params, "async_update_schedule partial"),
        ("update_schedule_no_rule", _test_ohme_client_async_update_schedule_no_rule, "async_update_schedule no rule"),
        ("energy_steady", _test_ohme_energy_today_steady_power, "energy_today integrates steady power"),
        ("energy_left_sum", _test_ohme_energy_today_left_riemann, "energy_today uses a left Riemann sum"),
        ("energy_gap", _test_ohme_energy_today_long_gap, "energy_today skips over-long gaps"),
        ("energy_midnight", _test_ohme_energy_today_midnight_rollover, "energy_today resets at midnight"),
        ("energy_gap_midnight", _test_ohme_energy_today_gap_across_midnight, "energy_today rolls the day over a long gap"),
        ("energy_restore", _test_ohme_energy_today_restore, "energy_today restores across a restart"),
        ("energy_restore_stale", _test_ohme_energy_today_restore_stale, "energy_today ignores a stale total"),
        ("energy_published", _test_ohme_energy_today_published, "publish_data publishes energy_today"),
        ("energy_timezone", _test_ohme_energy_today_uses_configured_timezone, "energy_today follows the configured timezone"),
        ("auto_config_energy", _test_ohme_auto_config_wires_car_charging_energy, "auto config wires car_charging_energy"),
        ("iog_flag_forces_on", _test_ohme_iog_flag_forces_on, "explicit flag forces Intelligent on"),
        ("iog_flag_forces_off", _test_ohme_iog_flag_forces_off, "explicit flag forces Intelligent off"),
        ("iog_autodetect", _test_ohme_iog_autodetected_from_octopus, "Intelligent auto-detected from Octopus"),
        ("iog_autodetect_gated", _test_ohme_iog_autodetect_needs_ohme_automatic, "auto-detect needs ohme_automatic"),
        ("iog_claims_slots", _test_ohme_iog_claims_car_slots, "Intelligent wiring claims the car slots"),
        ("iog_dispatch_sensor", _test_ohme_octopus_dispatch_sensor_rules, "which octopus_intelligent_slot is Octopus's record of the dispatches"),
        ("iog_planned_slots", _test_ohme_iog_planned_slots_beside_octopus, "Intelligent wiring takes only the planned slots beside an Octopus sensor"),
        ("run_iog_dispatch_sensor", _test_ohme_run_iog_dispatch_sensor_followed, "OhmeAPI run follows the Octopus dispatch sensor coming and going"),
        ("run_iog_leaves_planned", _test_ohme_run_leaving_intelligent_clears_planned, "OhmeAPI run clears the planned slot wiring on leaving Intelligent"),
        ("iog_device_decides", _test_ohme_iog_device_decides, "the Intelligent device decides whose slots are used"),
        ("run_iog_device_car", _test_ohme_run_iog_device_is_car, "OhmeAPI run leaves the slots to Octopus when the car is the device"),
        ("run_iog_device_ohme", _test_ohme_run_iog_device_is_ohme, "OhmeAPI run leaves the slots, ready time and charge limit to Octopus when the Ohme is the device"),
        ("run_iog_device_changes", _test_ohme_run_iog_device_changes, "OhmeAPI run follows a change of Intelligent device"),
        ("follows_car_switch", _test_ohme_follows_car_switch, "octopus_intelligent_charger_follows_car lets ohme_control follow the car"),
        ("charger_slots_rules", _test_ohme_charger_slots_wanted_rules, "when Ohme's own schedule is the car plan"),
        ("charger_slots_wiring", _test_ohme_charger_slots_wiring, "charger schedule wiring leaves the car slots unclaimed"),
        ("charger_slots_published", _test_ohme_charger_slots_published_source, "charger schedule slots carry their source"),
        ("run_charger_slots", _test_ohme_run_first_with_charger_slots, "OhmeAPI run takes the plan from Ohme"),
        ("run_tariff_to_iog", _test_ohme_run_tariff_change_to_intelligent, "OhmeAPI run follows a move onto Intelligent"),
        ("run_tariff_from_iog", _test_ohme_run_tariff_change_from_intelligent, "OhmeAPI run follows a move off Intelligent"),
        ("run_tariff_gap", _test_ohme_run_tariff_gap_keeps_mode, "OhmeAPI run keeps its mode over a gap in the tariff"),
        ("run_tariff_control", _test_ohme_run_tariff_change_with_control, "OhmeAPI run moves ohme_control with the tariff"),
        ("run_wiring_retry", _test_ohme_run_wiring_retried_after_failed_poll, "OhmeAPI run still wires the slots after a failed poll"),
        ("run_release_retry", _test_ohme_run_release_retried_after_failure, "OhmeAPI run retries a failed charger hand-back"),
        ("discovery_ids_match", _test_ohme_discovery_ids_match, "The device_id control asks the coordinator about is the one reported"),
        ("held_charger_waits_for_new_plan", _test_ohme_held_charger_waits_for_new_plan, "A charger held over a restart waits for a plan newer than its car number"),
        ("opt_in_retried_until_done", _test_ohme_opt_in_retried_until_done, "A charger found after the first cycle is still registered, once"),
        ("not_told_is_handed_back", _test_ohme_not_told_is_handed_back, "Each hand-back works before the Ohme is told its car"),
        ("no_coordinator", _test_ohme_no_coordinator, "No discovery coordinator: one warning, and control by position"),
        ("automatic_off_is_not_opted_in", _test_ohme_automatic_off_is_not_opted_in, "ohme_automatic off: reported, given no car, and a held charger released"),
        ("energy_kept_line", _test_ohme_energy_kept_line, "The log says car_charging_energy is kept only when it is"),
        ("waits_until_car_0", _test_ohme_waits_until_it_is_car_0, "Nothing is wired to car 0 until the Ohme has it"),
        ("slots_wired_after_its_car", _test_ohme_slots_wired_after_its_car, "The Ohme slots are wired once the Ohme has car 0"),
        ("control_off_releases_held", _test_ohme_control_off_releases_held, "OhmeAPI releases a charger an earlier session held once ohme_control is off"),
        ("connected_sensor", _test_ohme_connected_sensor, "connected binary sensor tracks plug state"),
        ("plugged_sensor", _test_ohme_plugged_sensor, "plugged binary sensor stays on after a finished charge"),
        ("control_enable", _test_ohme_control_enable_rules, "ohme_control enable rules"),
        ("control_windows", _test_ohme_control_window_parsing, "control window parsing"),
        ("control_midnight", _test_ohme_control_window_year_rollover, "control windows across new year"),
        ("control_midnight_after", _test_ohme_control_window_year_rollover_after_midnight, "control window across new year, read back after midnight has rolled over"),
        ("control_long_active", _test_ohme_control_window_long_active_not_shifted, "long active window not mistaken for a rollover"),
        ("control_startup", _test_ohme_control_waits_for_plan, "control waits for a published plan"),
        ("control_edges", _test_ohme_control_edge_triggered, "control only acts on transitions"),
        ("control_drift", _test_ohme_control_reapplies_on_drift, "control re-applies after app changes"),
        ("control_read_only", _test_ohme_control_read_only_release, "read only releases the charger"),
        ("control_read_only_src", _test_ohme_control_read_only_effective, "read only uses the effective state"),
        ("control_release_retry", _test_ohme_control_failed_release_retries, "a refused release is retried without failing the run"),
        ("control_target_restore", _test_ohme_control_restores_target, "release restores the charger target"),
        ("control_hand_to_octopus", _test_ohme_control_hand_to_octopus, "handing to Octopus turns max charge off first"),
        ("force_hold_pauses_then_resumes", _test_ohme_force_hold_pauses_then_resumes, "a hold for an export pauses, then resumes the charger"),
        ("force_hold_user_stop", _test_ohme_force_hold_leaves_a_user_stop_alone, "a hold leaves a charger the user paused paused"),
        ("force_saved_is_json", _test_ohme_force_saved_is_json, "a hold's saved state survives a restart"),
        ("force_unknown_defers", _test_ohme_force_unknown_status_defers, "a hold on a charger with no session read waits"),
        ("force_needs_automatic", _test_ohme_force_hold_needs_automatic, "a hold needs ohme_automatic"),
        ("force_runs_without_control", _test_ohme_force_hold_runs_without_control, "a hold runs with ohme_control off"),
        ("control_car_plugged", _test_ohme_control_car_plugged, "plug state for ending guest charging"),
        ("auto_config_keeps", _test_ohme_auto_config_keeps_existing_car_charging_energy, "auto config keeps a real charger sensor"),
        ("auto_config_keeps_now", _test_ohme_auto_config_keeps_user_car_charging_now, "auto config keeps the user's car_charging_now"),
        ("auto_config_keeps_soc", _test_ohme_auto_config_keeps_user_car_charging_soc, "auto config keeps the user's car_charging_soc"),
        ("auto_config_power", _test_ohme_auto_config_wires_car_charging_power, "auto config wires car_charging_power"),
        ("publish_data", _test_ohme_publish_data, "OhmeAPI publish_data"),
        ("publish_disconnected", _test_ohme_publish_data_disconnected, "OhmeAPI publish_data disconnected"),
        ("run_first", _test_ohme_run_first_call, "OhmeAPI run first call"),
        ("run_30min", _test_ohme_run_periodic_30min, "OhmeAPI run 30min periodic"),
        ("run_120s", _test_ohme_run_periodic_120s, "OhmeAPI run 120s periodic"),
        ("run_no_periodic", _test_ohme_run_no_periodic, "OhmeAPI run no periodic"),
        ("run_queued_events", _test_ohme_run_with_queued_events, "OhmeAPI run with queued events"),
        ("run_exception", _test_ohme_run_event_handler_exception, "OhmeAPI run event handler exception"),
        ("run_octopus", _test_ohme_run_first_with_octopus_intelligent, "OhmeAPI run with octopus intelligent"),
        ("select_target_time", _test_ohme_select_event_handler_target_time, "select_event_handler target_time"),
        ("select_invalid_time", _test_ohme_select_event_handler_invalid_time, "select_event_handler invalid time"),
        ("number_target_soc", _test_ohme_number_event_handler_target_soc, "number_event_handler target_soc"),
        ("number_entities_wired", _test_ohme_number_event_handler_matches_published_entities, "published number entities are all handled"),
        ("number_target_soc_invalid", _test_ohme_number_event_handler_target_soc_invalid, "number_event_handler invalid SoC"),
        ("number_preconditioning", _test_ohme_number_event_handler_preconditioning, "number_event_handler preconditioning"),
        ("number_preconditioning_off", _test_ohme_number_event_handler_preconditioning_off, "number_event_handler preconditioning off"),
        ("number_preconditioning_invalid", _test_ohme_number_event_handler_preconditioning_invalid, "number_event_handler invalid preconditioning"),
        ("switch_max_charge_on", _test_ohme_switch_event_handler_max_charge_on, "switch_event_handler max_charge on"),
        ("switch_max_charge_off", _test_ohme_switch_event_handler_max_charge_off, "switch_event_handler max_charge off"),
        ("switch_approve_charge", _test_ohme_switch_event_handler_approve_charge, "switch_event_handler approve_charge"),
        ("switch_approve_wrong_status", _test_ohme_switch_event_handler_approve_charge_wrong_status, "switch_event_handler approve wrong status"),
        ("discovery_split", _test_ohme_build_discovery_charger_and_car_split, "build_discovery produces cross-linked charger and car records"),
        ("discovery_stub_car", _test_ohme_build_discovery_stub_car_when_no_vehicle, "build_discovery stubs the car when no vehicle is known"),
        ("discovery_stub_car_validation", _test_ohme_stub_car_round_trips_validation, "a stub car keeps its stub flag through the real Coordinator"),
        ("discovery_known_vehicle", _test_ohme_build_discovery_known_vehicle, "build_discovery reports a genuine car identity when a vehicle is known"),
        ("discovery_vehicle_real_parse", _test_ohme_build_discovery_vehicle_from_real_client_parse, "the non-stub car path works against the real client parsing pipeline"),
        ("discovery_entity_split", _test_ohme_build_discovery_entities_split_by_record, "charger and car entities land in the correct record"),
        ("discovery_entities_partial", _test_ohme_build_discovery_entities_only_when_published, "only published entities are reported"),
        ("discovery_no_max_power", _test_ohme_build_discovery_omits_unknown_ratings, "build_discovery reports no ratings when none are genuinely known"),
        ("discovery_automatic_flag", _test_ohme_build_discovery_records_automatic_flag, "build_discovery records self.ohme_automatic regardless of its value"),
        ("discovery_marker_incomplete", _test_ohme_discovery_report_not_advanced_while_entities_incomplete, "the reported-marker does not advance while entities are incomplete"),
        ("discovery_failure_retry", _test_ohme_discovery_report_failure_contained_and_retried, "a build_discovery failure is contained and retried"),
        ("discovery_run_unconditional", _test_ohme_discovery_report_retried_via_unconditional_run_call, "a first-cycle failure is retried by run()'s unconditional call"),
        ("discovery_automatic_false_run", _test_ohme_discovery_report_produced_when_automatic_false, "run() reports to the catalogue even when ohme_automatic is False"),
        ("discovery_no_serial_yet", _test_ohme_discovery_report_skipped_before_serial_known, "run() does not report before the client's serial is known"),
        ("discovery_round_trip", _test_ohme_build_discovery_round_trips_through_coordinator_and_redaction, "build_discovery round-trips through the real Coordinator and Redactor"),
        ("discovery_no_email_leak", _test_ohme_build_discovery_never_leaks_login_email, "the Ohme login email never enters the discovery report in any form"),
    ]

    # Run all sub-tests
    passed = 0
    failed = 0
    for key, test_func, description in sub_tests:
        print(f"\n[{key}] {description}")
        print("-" * 70)
        try:
            result = test_func(my_predbat)
            if result:
                print(f"✗ FAILED: {key}")
                failed += 1
            else:
                print(f"✓ PASSED: {key}")
                passed += 1
        except Exception as e:
            print(f"✗ EXCEPTION in {key}: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    # Print summary
    print("\n" + "="*70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("="*70)

    return failed > 0


def _test_ohme_time_next_occurs_today(my_predbat=None):
    """Test time_next_occurs for a time later today"""
    print("**** Running test_ohme_time_next_occurs_today ****")

    # Pin to 14:00 so "2 hours from now" (16:00) is unambiguously today
    fixed_now = datetime.datetime(2026, 3, 15, 14, 0, 0)
    future_time = fixed_now + datetime.timedelta(hours=2)

    with unittest.mock.patch("ohme.datetime") as mock_dt:
        mock_dt.datetime.now.return_value = fixed_now
        mock_dt.datetime.side_effect = lambda *a, **kw: datetime.datetime(*a, **kw)
        mock_dt.timedelta = datetime.timedelta
        result = time_next_occurs(future_time.hour, future_time.minute)

    assert result.date() == fixed_now.date(), f"Expected date {fixed_now.date()}, got {result.date()}"
    assert result.hour == future_time.hour, f"Expected hour {future_time.hour}, got {result.hour}"
    assert result.minute == future_time.minute, f"Expected minute {future_time.minute}, got {result.minute}"

    print("PASS: time_next_occurs correctly returns future time today")
    return 0


def _test_ohme_time_next_occurs_tomorrow(my_predbat=None):
    """Test time_next_occurs for a time that should be tomorrow"""
    print("**** Running test_ohme_time_next_occurs_tomorrow ****")

    # Pin to 14:00 so "1 hour ago" (13:00) is unambiguously in the past
    fixed_now = datetime.datetime(2026, 3, 15, 14, 0, 0)
    past_time = fixed_now - datetime.timedelta(hours=1)

    with unittest.mock.patch("ohme.datetime") as mock_dt:
        mock_dt.datetime.now.return_value = fixed_now
        mock_dt.datetime.side_effect = lambda *a, **kw: datetime.datetime(*a, **kw)
        mock_dt.timedelta = datetime.timedelta
        result = time_next_occurs(past_time.hour, past_time.minute)

    expected_date = (fixed_now + datetime.timedelta(days=1)).date()
    assert result.date() == expected_date, f"Expected date {expected_date}, got {result.date()}"
    assert result.hour == past_time.hour, f"Expected hour {past_time.hour}, got {result.hour}"
    assert result.minute == past_time.minute, f"Expected minute {past_time.minute}, got {result.minute}"

    print("PASS: time_next_occurs correctly returns time tomorrow")
    return 0


def _test_ohme_slot_list_empty(my_predbat=None):
    """Test slot_list with no slots"""
    print("**** Running test_ohme_slot_list_empty ****")

    data = {"allSessionSlots": []}
    slots = slot_list(data)

    assert len(slots) == 0, f"Expected 0 slots, got {len(slots)}"

    print("PASS: slot_list returns empty list for no slots")
    return 0


def _test_ohme_slot_list_single(my_predbat=None):
    """Test slot_list with single slot"""
    print("**** Running test_ohme_slot_list_single ****")

    # Create a slot for 1 hour at 7200W
    start_ms = 1703030400000  # 2023-12-20 00:00:00 UTC
    end_ms = 1703034000000    # 2023-12-20 01:00:00 UTC

    data = {
        "allSessionSlots": [
            {"startTimeMs": start_ms, "endTimeMs": end_ms, "watts": 7200}
        ]
    }

    slots = slot_list(data)

    assert len(slots) == 1, f"Expected 1 slot, got {len(slots)}"

    slot = slots[0]
    assert slot.energy == 7.2, f"Expected 7.2 kWh, got {slot.energy}"

    print("PASS: slot_list correctly parses single slot")
    return 0


def _test_ohme_slot_list_merged(my_predbat=None):
    """Test slot_list merges adjacent slots"""
    print("**** Running test_ohme_slot_list_merged ****")

    # Create two adjacent 1-hour slots at 7200W each
    start_ms_1 = 1703030400000  # 2023-12-20 00:00:00 UTC
    end_ms_1 = 1703034000000    # 2023-12-20 01:00:00 UTC
    start_ms_2 = 1703034000000  # 2023-12-20 01:00:00 UTC (same as end_ms_1)
    end_ms_2 = 1703037600000    # 2023-12-20 02:00:00 UTC

    data = {
        "allSessionSlots": [
            {"startTimeMs": start_ms_1, "endTimeMs": end_ms_1, "watts": 7200},
            {"startTimeMs": start_ms_2, "endTimeMs": end_ms_2, "watts": 7200}
        ]
    }

    slots = slot_list(data)

    # Should be merged into 1 slot
    assert len(slots) == 1, f"Expected 1 merged slot, got {len(slots)}"

    slot = slots[0]
    # 2 hours at 7200W = 14.4 kWh
    assert slot.energy == 14.4, f"Expected 14.4 kWh, got {slot.energy}"

    print("PASS: slot_list correctly merges adjacent slots")
    return 0


def _test_ohme_vehicle_to_name_custom(my_predbat=None):
    """Test vehicle_to_name with custom name"""
    print("**** Running test_ohme_vehicle_to_name_custom ****")

    vehicle = {"name": "My Tesla"}
    result = vehicle_to_name(vehicle)

    assert result == "My Tesla", f"Expected 'My Tesla', got '{result}'"

    print("PASS: vehicle_to_name returns custom name")
    return 0


def _test_ohme_vehicle_to_name_model(my_predbat=None):
    """Test vehicle_to_name with model data"""
    print("**** Running test_ohme_vehicle_to_name_model ****")

    vehicle = {
        "model": {
            "brand": {"name": "Tesla"},
            "modelName": "Model 3",
            "availableFromYear": 2017,
            "availableToYear": 2023
        }
    }
    result = vehicle_to_name(vehicle)

    expected = "Tesla Model 3 (2017-2023)"
    assert result == expected, f"Expected '{expected}', got '{result}'"

    print("PASS: vehicle_to_name generates name from model data")
    return 0


# ============================================================================
# OhmeApiClient Property Tests
# ============================================================================

def _test_ohme_client_status_charging(my_predbat=None):
    """Test status property returns CHARGING"""
    print("**** Running test_ohme_client_status_charging ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200}
    }

    status = client.status
    assert status == ChargerStatus.CHARGING, f"Expected CHARGING, got {status}"

    print("PASS: status property returns CHARGING")
    return 0


def _test_ohme_client_status_unplugged(my_predbat=None):
    """Test status property returns UNPLUGGED"""
    print("**** Running test_ohme_client_status_unplugged ****")

    client = MockOhmeApiClient()
    client._charge_session = {"mode": "DISCONNECTED"}

    status = client.status
    assert status == ChargerStatus.UNPLUGGED, f"Expected UNPLUGGED, got {status}"

    print("PASS: status property returns UNPLUGGED")
    return 0


def _test_ohme_client_status_pending_approval(my_predbat=None):
    """Test status property returns PENDING_APPROVAL"""
    print("**** Running test_ohme_client_status_pending_approval ****")

    client = MockOhmeApiClient()
    client._charge_session = {"mode": "PENDING_APPROVAL"}

    status = client.status
    assert status == ChargerStatus.PENDING_APPROVAL, f"Expected PENDING_APPROVAL, got {status}"

    print("PASS: status property returns PENDING_APPROVAL")
    return 0


def _test_ohme_client_mode_smart_charge(my_predbat=None):
    """Test mode property returns SMART_CHARGE"""
    print("**** Running test_ohme_client_mode_smart_charge ****")

    client = MockOhmeApiClient()
    client._charge_session = {"mode": "SMART_CHARGE"}

    mode = client.mode
    assert mode == ChargerMode.SMART_CHARGE, f"Expected SMART_CHARGE, got {mode}"

    print("PASS: mode property returns SMART_CHARGE")
    return 0


def _test_ohme_client_mode_max_charge(my_predbat=None):
    """Test mode property returns MAX_CHARGE"""
    print("**** Running test_ohme_client_mode_max_charge ****")

    client = MockOhmeApiClient()
    client._charge_session = {"mode": "MAX_CHARGE"}

    mode = client.mode
    assert mode == ChargerMode.MAX_CHARGE, f"Expected MAX_CHARGE, got {mode}"

    print("PASS: mode property returns MAX_CHARGE")
    return 0


def _test_ohme_client_power(my_predbat=None):
    """Test power property returns ChargerPower"""
    print("**** Running test_ohme_client_power ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "power": {"watt": 7200, "amp": 32, "volt": 230}
    }
    client._advanced_settings = {"clampAmps": 30.5}

    power = client.power

    assert isinstance(power, ChargerPower), f"Expected ChargerPower, got {type(power)}"
    assert power.watts == 7200, f"Expected 7200W, got {power.watts}"
    assert power.amps == 32, f"Expected 32A, got {power.amps}"
    assert power.volts == 230, f"Expected 230V, got {power.volts}"
    assert power.ct_amps == 30.5, f"Expected 30.5A CT, got {power.ct_amps}"

    print("PASS: power property returns correct ChargerPower")
    return 0


def _test_ohme_client_target_soc_in_progress(my_predbat=None):
    """Test target_soc for charge in progress"""
    print("**** Running test_ohme_client_target_soc_in_progress ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200},
        "appliedRule": {"targetPercent": 85}
    }

    target = client.target_soc
    assert target == 85, f"Expected 85%, got {target}%"

    print("PASS: target_soc returns appliedRule target for charge in progress")
    return 0


def _test_ohme_client_target_soc_paused(my_predbat=None):
    """Test target_soc for paused charge with suspended rule"""
    print("**** Running test_ohme_client_target_soc_paused ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "mode": "STOPPED",
        "suspendedRule": {"targetPercent": 90}
    }

    target = client.target_soc
    assert target == 90, f"Expected 90%, got {target}%"

    print("PASS: target_soc returns suspendedRule target for paused charge")
    return 0


def _test_ohme_client_target_time(my_predbat=None):
    """Test target_time calculation"""
    print("**** Running test_ohme_client_target_time ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200},
        "appliedRule": {"targetTime": 25200}  # 07:00 (7 * 3600)
    }

    target = client.target_time
    assert target == (7, 0), f"Expected (7, 0), got {target}"

    print("PASS: target_time correctly converts seconds to (hour, minute)")
    return 0


def _test_ohme_client_slots(my_predbat=None):
    """Test slots property"""
    print("**** Running test_ohme_client_slots ****")

    client = MockOhmeApiClient()
    client._charge_session = {
        "allSessionSlots": [
            {"startTimeMs": 1703030400000, "endTimeMs": 1703034000000, "watts": 7200}
        ]
    }

    slots = client.slots
    assert len(slots) == 1, f"Expected 1 slot, got {len(slots)}"
    assert isinstance(slots[0], ChargeSlot), f"Expected ChargeSlot, got {type(slots[0])}"

    print("PASS: slots property returns list of ChargeSlot")
    return 0


def _test_ohme_client_vehicles(my_predbat=None):
    """Test vehicles property"""
    print("**** Running test_ohme_client_vehicles ****")

    client = MockOhmeApiClient()
    client._cars = [
        {"name": "Tesla Model 3"},
        {"name": "Nissan Leaf"}
    ]

    vehicles = client.vehicles
    assert len(vehicles) == 2, f"Expected 2 vehicles, got {len(vehicles)}"
    assert "Tesla Model 3" in vehicles, "Tesla Model 3 not in vehicles list"
    assert "Nissan Leaf" in vehicles, "Nissan Leaf not in vehicles list"

    print("PASS: vehicles property returns list of vehicle names")
    return 0


def _test_ohme_client_current_vehicle(my_predbat=None):
    """Test current_vehicle property"""
    print("**** Running test_ohme_client_current_vehicle ****")

    client = MockOhmeApiClient()
    client._cars = [
        {"name": "Tesla Model 3"},
        {"name": "Nissan Leaf"}
    ]

    vehicle = client.current_vehicle
    assert vehicle == "Tesla Model 3", f"Expected 'Tesla Model 3', got '{vehicle}'"

    print("PASS: current_vehicle returns first vehicle in list")
    return 0


# ============================================================================
# OhmeApiClient Push Method Tests
# ============================================================================

def _test_ohme_client_async_pause_charge(my_predbat=None):
    """Test async_pause_charge sends correct request"""
    print("**** Running test_ohme_client_async_pause_charge ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    result = run_async(client.async_pause_charge())

    assert result is True, f"Expected True, got {result}"

    # Check request was logged
    assert len(client.request_log) > 0, "No requests logged"
    last_request = client.request_log[-1]
    assert last_request["method"] == "POST", f"Expected POST, got {last_request['method']}"
    assert "/stop" in last_request["url"], f"Expected /stop in URL, got {last_request['url']}"

    print("PASS: async_pause_charge sends correct POST request")
    return 0


def _test_ohme_client_async_resume_charge(my_predbat=None):
    """Test async_resume_charge sends correct request"""
    print("**** Running test_ohme_client_async_resume_charge ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    result = run_async(client.async_resume_charge())

    assert result is True, f"Expected True, got {result}"

    # Check request was logged
    last_request = client.request_log[-1]
    assert last_request["method"] == "POST", f"Expected POST, got {last_request['method']}"
    assert "/resume" in last_request["url"], f"Expected /resume in URL, got {last_request['url']}"

    print("PASS: async_resume_charge sends correct POST request")
    return 0


def _test_ohme_client_async_approve_charge(my_predbat=None):
    """Test async_approve_charge sends correct request"""
    print("**** Running test_ohme_client_async_approve_charge ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    result = run_async(client.async_approve_charge())

    assert result is True, f"Expected True, got {result}"

    # Check request was logged
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "/approve" in last_request["url"], f"Expected /approve in URL, got {last_request['url']}"

    print("PASS: async_approve_charge sends correct PUT request")
    return 0


def _test_ohme_client_async_max_charge_enable(my_predbat=None):
    """Test async_max_charge enables max charge"""
    print("**** Running test_ohme_client_async_max_charge_enable ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    result = run_async(client.async_max_charge(True))

    assert result is True, f"Expected True, got {result}"

    # Check request was logged
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "enabled=true" in last_request["url"], f"Expected enabled=true in URL, got {last_request['url']}"

    print("PASS: async_max_charge enables max charge")
    return 0


def _test_ohme_client_async_max_charge_disable(my_predbat=None):
    """Test async_max_charge disables max charge"""
    print("**** Running test_ohme_client_async_max_charge_disable ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    result = run_async(client.async_max_charge(False))

    assert result is True, f"Expected True, got {result}"

    # Check request was logged
    last_request = client.request_log[-1]
    assert "enabled=false" in last_request["url"], f"Expected enabled=false in URL, got {last_request['url']}"

    print("PASS: async_max_charge disables max charge")
    return 0


def _test_ohme_client_async_set_target(my_predbat=None):
    """Test async_set_target for active session"""
    print("**** Running test_ohme_client_async_set_target ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"
    client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200},
        "appliedRule": {"targetPercent": 80}
    }
    client._last_rule = {"id": "RULE-456", "targetPercent": 80, "targetTime": 25200, "preconditioningEnabled": False}

    result = run_async(client.async_set_target(target_percent=90, target_time=(8, 30)))

    assert result is True, f"Expected True, got {result}"

    # Check request was logged - a PATCH against the rule id from _last_rule, with the changed
    # fields in the JSON body rather than the URL (#4719: the old PUT-with-query-params rule
    # endpoint was withdrawn upstream)
    last_request = client.request_log[-1]
    assert last_request["method"] == "PATCH", f"Expected PATCH, got {last_request['method']}"
    assert "/v2/users/me/charge-rules/RULE-456" in last_request["url"], f"Expected the rule id in the URL, got {last_request['url']}"
    assert last_request["data"]["targetPercent"] == 90, f"Expected targetPercent=90 in the body, got {last_request['data']}"
    assert last_request["data"]["targetTime"] == 30600, f"Expected targetTime=30600 in the body, got {last_request['data']}"

    print("PASS: async_set_target sets target for active session")
    return 0


def _test_ohme_client_async_set_target_unplugged(my_predbat=None):
    """Test async_set_target uses the next session's rule once the car is unplugged"""
    print("**** Running test_ohme_client_async_set_target_unplugged ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"
    # The car has been unplugged after a smart charge: _last_rule still holds that session's rule,
    # which Ohme has dropped (a PATCH against it returns 404)
    client._charge_session = {"mode": "DISCONNECTED", "power": {"watt": 0}}
    client._last_rule = {"id": "RULE-ENDED", "targetPercent": 100}
    client._next_session = {"id": "RULE-NEXT", "targetPercent": 100}

    result = run_async(client.async_set_target(target_percent=80))

    assert result is True, f"Expected True, got {result}"
    last_request = client.request_log[-1]
    assert last_request["method"] == "PATCH", f"Expected PATCH, got {last_request['method']}"
    assert "/v2/users/me/charge-rules/RULE-NEXT" in last_request["url"], f"Expected the next session's rule id in the URL, got {last_request['url']}"
    assert last_request["data"]["targetPercent"] == 80, f"Expected targetPercent=80 in the body, got {last_request['data']}"

    print("PASS: async_set_target uses the next session's rule when unplugged")
    return 0


def _test_ohme_client_async_set_target_replugged(my_predbat=None):
    """Test async_set_target never writes to a rule read during an earlier plug-in"""
    print("**** Running test_ohme_client_async_set_target_replugged ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"
    client.set_mock_response("GET", "/v1/chargeSessions/nextSessionInfo", {"rule": {"id": "RULE-NEXT", "targetPercent": 100}})

    # A smart charge is polled, so its rule is remembered
    client.set_mock_response("GET", "/v1/chargeSessions", [{"mode": "SMART_CHARGE", "power": {"watt": 0}, "appliedRule": {"id": "RULE-ENDED", "targetPercent": 100}}])
    run_async(client.async_get_charge_session())
    assert client._last_rule.get("id") == "RULE-ENDED", f"Expected the smart-charge rule to be remembered, got {client._last_rule}"

    # The car is unplugged: the remembered rule must not outlive that plug-in
    client.set_mock_response("GET", "/v1/chargeSessions", [{"mode": "DISCONNECTED", "power": {"watt": 0}}])
    run_async(client.async_get_charge_session())
    assert client._last_rule == {}, f"Expected _last_rule cleared on unplug, got {client._last_rule}"

    # Plugged in again and never polled in SMART_CHARGE (max charge): a charge is in progress, but
    # the only rule known for it is the next session's
    client.set_mock_response("GET", "/v1/chargeSessions", [{"mode": "MAX_CHARGE", "power": {"watt": 7000}, "appliedRule": {"targetPercent": 100}}])
    run_async(client.async_get_charge_session())

    result = run_async(client.async_set_target(target_percent=80))

    assert result is True, f"Expected True, got {result}"
    last_request = client.request_log[-1]
    assert last_request["method"] == "PATCH", f"Expected PATCH, got {last_request['method']}"
    assert "/v2/users/me/charge-rules/RULE-NEXT" in last_request["url"], f"Expected the next session's rule id in the URL, got {last_request['url']}"

    print("PASS: async_set_target does not reuse a rule from an earlier plug-in")
    return 0


# ============================================================================
# OhmeApiClient Pull Method Tests
# ============================================================================

def _test_ohme_client_async_get_charge_session(my_predbat=None):
    """Test async_get_charge_session fetches and parses data"""
    print("**** Running test_ohme_client_async_get_charge_session ****")

    client = MockOhmeApiClient()

    run_async(client.async_get_charge_session())

    # Check that _charge_session was populated
    assert client._charge_session is not None, "_charge_session is None"
    assert client._charge_session.get("mode") == "SMART_CHARGE", f"Expected SMART_CHARGE mode, got {client._charge_session.get('mode')}"

    # Check that energy was set
    assert client.energy > 0, f"Expected energy > 0, got {client.energy}"

    # Check that battery was set
    assert client.battery == 75, f"Expected battery 75%, got {client.battery}%"

    print("PASS: async_get_charge_session fetches and parses data")
    return 0


def _test_ohme_client_async_update_device_info(my_predbat=None):
    """Test async_update_device_info fetches device details"""
    print("**** Running test_ohme_client_async_update_device_info ****")

    client = MockOhmeApiClient()

    result = run_async(client.async_update_device_info())

    assert result is True, f"Expected True, got {result}"

    # Check that serial was set
    assert client.serial == "TEST-SERIAL-123", f"Expected TEST-SERIAL-123, got {client.serial}"

    # Check that device_info was populated
    assert "name" in client.device_info, "device_info missing 'name' key"
    assert client.device_info["name"] == "Ohme Home Pro", f"Expected 'Ohme Home Pro', got {client.device_info['name']}"

    # Check that cars were populated
    assert len(client._cars) == 1, f"Expected 1 car, got {len(client._cars)}"

    print("PASS: async_update_device_info fetches device details")
    return 0


def _test_ohme_client_async_login_success(my_predbat=None):
    """Test async_login with successful authentication"""
    print("**** Running test_ohme_client_async_login_success ****")

    client = MockOhmeApiClient()

    # Mock the session.post for login
    with patch.object(client, '_session', None):
        mock_session = MagicMock()
        mock_response = AsyncMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value=MOCK_LOGIN_RESPONSE)

        mock_context = AsyncMock()
        mock_context.__aenter__.return_value = mock_response
        mock_context.__aexit__.return_value = None

        mock_session.post.return_value = mock_context

        with patch('aiohttp.ClientSession', return_value=mock_session):
            result = run_async(client.async_login())

        assert result is True, f"Expected True, got {result}"
        assert client._token is not None, "Token not set after login"
        assert client._refresh_token is not None, "Refresh token not set after login"

    print("PASS: async_login succeeds with correct credentials")
    return 0


def _test_ohme_client_async_refresh_session_no_token(my_predbat=None):
    """Test _async_refresh_session calls async_login when no token"""
    print("**** Running test_ohme_client_async_refresh_session_no_token ****")

    client = MockOhmeApiClient()
    client._token = None  # No token set

    # Mock async_login
    login_called = []
    async def mock_login():
        login_called.append(True)
        client._token = "new_token"
        client._refresh_token = "new_refresh"
        return True

    client.async_login = mock_login

    result = run_async(client._async_refresh_session())

    assert result is True, f"Expected True, got {result}"
    assert len(login_called) == 1, f"Expected async_login called once, got {len(login_called)}"

    print("PASS: _async_refresh_session calls async_login when no token")
    return 0


def _test_ohme_client_async_refresh_session_recent_token(my_predbat=None):
    """Test _async_refresh_session skips refresh for recent token"""
    print("**** Running test_ohme_client_async_refresh_session_recent_token ****")

    client = MockOhmeApiClient()
    client._token = "existing_token"
    client._refresh_token = "existing_refresh"
    client._token_birth = time.time() - 1000  # 1000 seconds ago (less than 45 mins = 2700s)

    # Mock async_login to ensure it's not called
    login_called = []
    async def mock_login():
        login_called.append(True)
        return True

    client.async_login = mock_login

    result = run_async(client._async_refresh_session())

    assert result is True, f"Expected True, got {result}"
    assert len(login_called) == 0, f"Expected async_login not called, got {len(login_called)}"

    print("PASS: _async_refresh_session skips refresh for recent token")
    return 0


def _test_ohme_client_async_refresh_session_expired_token(my_predbat=None):
    """Test _async_refresh_session refreshes expired token"""
    print("**** Running test_ohme_client_async_refresh_session_expired_token ****")

    client = MockOhmeApiClient()
    client._token = "old_token"
    client._refresh_token = "old_refresh"
    client._token_birth = time.time() - 3000  # 3000 seconds ago (over 45 mins = 2700s)

    # Mock the refresh token response
    mock_refresh_response = {
        "id_token": "refreshed_token",
        "refresh_token": "refreshed_refresh"
    }

    # Mock the session.post for token refresh
    mock_session = MagicMock()
    mock_response = AsyncMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value=mock_refresh_response)

    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_response
    mock_context.__aexit__.return_value = None

    mock_session.post.return_value = mock_context
    client._session = mock_session

    result = run_async(client._async_refresh_session())

    assert result is True, f"Expected True, got {result}"
    assert client._token == "refreshed_token", f"Expected token 'refreshed_token', got {client._token}"
    assert client._refresh_token == "refreshed_refresh", f"Expected refresh token 'refreshed_refresh', got {client._refresh_token}"

    # Verify the POST request was made
    assert mock_session.post.called, "Expected session.post to be called"
    call_args = mock_session.post.call_args
    assert "securetoken.googleapis.com" in call_args[0][0], f"Expected googleapis URL, got {call_args[0][0]}"

    print("PASS: _async_refresh_session refreshes expired token")
    return 0


def _test_ohme_client_async_refresh_session_failure(my_predbat=None):
    """Test _async_refresh_session handles refresh failure"""
    print("**** Running test_ohme_client_async_refresh_session_failure ****")

    client = MockOhmeApiClient()
    client._token = "old_token"
    client._refresh_token = "old_refresh"
    client._token_birth = time.time() - 3000  # Expired token

    # Mock the session.post for failed token refresh
    mock_session = MagicMock()
    mock_response = AsyncMock()
    mock_response.status = 401  # Unauthorized
    mock_response.text = AsyncMock(return_value="Invalid refresh token")

    mock_context = AsyncMock()
    mock_context.__aenter__.return_value = mock_response
    mock_context.__aexit__.return_value = None

    mock_session.post.return_value = mock_context
    client._session = mock_session

    # Should raise AuthException
    try:
        run_async(client._async_refresh_session())
        assert False, "Expected AuthException to be raised"
    except Exception as e:
        from ohme import AuthException
        assert isinstance(e, AuthException), f"Expected AuthException, got {type(e)}"
        assert "Ohme auth refresh" in str(e), f"Expected error message about auth refresh, got {str(e)}"

    print("PASS: _async_refresh_session handles refresh failure")
    return 0


def _test_ohme_client_make_request_get_success(my_predbat=None):
    """Test _make_request GET request returns JSON"""
    print("**** Running test_ohme_client_make_request_get_success ****")

    from unittest.mock import MagicMock, AsyncMock
    from ohme import OhmeApiClient

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()

    # Mock aiohttp.ClientSession
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={"key": "value"})

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session.request.return_value = mock_context
    client._session = mock_session

    # Make GET request
    result = run_async(client._make_request("GET", "/v1/test"))

    # Verify result
    assert result == {"key": "value"}, f"Expected dict response, got {result}"

    # Verify request was made correctly
    mock_session.request.assert_called_once()
    call_args = mock_session.request.call_args
    assert call_args[1]["method"] == "GET"
    assert call_args[1]["url"] == "https://api.ohme.io/v1/test"
    assert call_args[1]["headers"]["Authorization"] == "Firebase test_token"
    assert call_args[1]["headers"]["Content-Type"] == "application/json"

    print("PASS: _make_request GET request returns JSON")
    return 0


def _test_ohme_client_make_request_put_success(my_predbat=None):
    """Test _make_request PUT request returns True"""
    print("**** Running test_ohme_client_make_request_put_success ****")

    from unittest.mock import MagicMock, AsyncMock
    from ohme import OhmeApiClient
    import json

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()

    # Mock aiohttp.ClientSession
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session.request.return_value = mock_context
    client._session = mock_session

    # Make PUT request with data
    data = {"setting": "value"}
    result = run_async(client._make_request("PUT", "/v1/test", data=data))

    # Verify result
    assert result is True, f"Expected True for PUT request, got {result}"

    # Verify request was made with correct JSON data
    call_args = mock_session.request.call_args
    assert call_args[1]["method"] == "PUT"
    assert call_args[1]["data"] == json.dumps(data)

    print("PASS: _make_request PUT request returns True")
    return 0


def _test_ohme_client_make_request_post_json(my_predbat=None):
    """Test _make_request POST request returns JSON by default"""
    print("**** Running test_ohme_client_make_request_post_json ****")

    from unittest.mock import MagicMock, AsyncMock
    from ohme import OhmeApiClient
    import json

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()

    # Mock aiohttp.ClientSession
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={"result": "success"})

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session.request.return_value = mock_context
    client._session = mock_session

    # Make POST request with data
    data = {"action": "start"}
    result = run_async(client._make_request("POST", "/v1/test", data=data))

    # Verify result is JSON
    assert result == {"result": "success"}, f"Expected JSON response, got {result}"

    # Verify request was made with correct JSON data
    call_args = mock_session.request.call_args
    assert call_args[1]["method"] == "POST"
    assert call_args[1]["data"] == json.dumps(data)

    print("PASS: _make_request POST request returns JSON by default")
    return 0


def _test_ohme_client_make_request_post_skip_json(my_predbat=None):
    """Test _make_request POST request with skip_json returns text"""
    print("**** Running test_ohme_client_make_request_post_skip_json ****")

    from unittest.mock import MagicMock, AsyncMock
    from ohme import OhmeApiClient

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()

    # Mock aiohttp.ClientSession
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.text = AsyncMock(return_value="OK")

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session.request.return_value = mock_context
    client._session = mock_session

    # Make POST request with skip_json=True
    result = run_async(client._make_request("POST", "/v1/test", skip_json=True))

    # Verify result is text
    assert result == "OK", f"Expected text response 'OK', got {result}"

    print("PASS: _make_request POST request with skip_json returns text")
    return 0


def _test_ohme_client_make_request_api_error(my_predbat=None):
    """Test _make_request raises ApiException on non-200 status"""
    print("**** Running test_ohme_client_make_request_api_error ****")

    from unittest.mock import MagicMock, AsyncMock
    from ohme import OhmeApiClient

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()

    # Mock aiohttp.ClientSession
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 401
    mock_response.text = AsyncMock(return_value="Unauthorized")

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session.request.return_value = mock_context
    client._session = mock_session

    # Should raise ApiException
    try:
        run_async(client._make_request("GET", "/v1/test"))
        assert False, "Expected ApiException to be raised"
    except Exception as e:
        from ohme import ApiException
        assert isinstance(e, ApiException), f"Expected ApiException, got {type(e)}"
        assert "401" in str(e), f"Expected status 401 in error, got {str(e)}"
        assert "Unauthorized" in str(e), f"Expected 'Unauthorized' in error, got {str(e)}"

    print("PASS: _make_request raises ApiException on non-200 status")
    return 0


def _test_ohme_client_make_request_creates_session(my_predbat=None):
    """Test _make_request creates session if none exists"""
    print("**** Running test_ohme_client_make_request_creates_session ****")

    from unittest.mock import patch, MagicMock, AsyncMock
    from ohme import OhmeApiClient

    # Use real OhmeApiClient (not mock) - need to provide log function
    def mock_log(msg):
        pass

    client = OhmeApiClient(email="test@example.com", password="password", log=mock_log)
    client._token = "test_token"
    client._token_birth = time.time()
    client._session = None  # No session

    # Mock aiohttp.ClientSession constructor
    mock_session_instance = MagicMock()
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value={})

    mock_context = MagicMock()
    mock_context.__aenter__ = AsyncMock(return_value=mock_response)
    mock_context.__aexit__ = AsyncMock(return_value=None)

    mock_session_instance.request.return_value = mock_context

    with patch('aiohttp.ClientSession', return_value=mock_session_instance):
        run_async(client._make_request("GET", "/v1/test"))

        # Verify session was created
        assert client._session is not None, "Expected session to be created"
        assert client._close_session is True, "Expected close_session to be True"

    print("PASS: _make_request creates session if none exists")
    return 0


def _test_ohme_client_async_get_charge_session_retry(my_predbat=None):
    """Test async_get_charge_session retries on CALCULATING state"""
    print("**** Running test_ohme_client_async_get_charge_session_retry ****")

    client = MockOhmeApiClient()

    # Setup mock responses: first CALCULATING, then normal
    calculating_response = {"mode": "CALCULATING"}
    normal_response = MOCK_CHARGE_SESSION_RESPONSE.copy()

    # Track call count
    call_count = [0]
    original_make_request = client._make_request

    async def mock_make_request_with_retry(method, url, data=None, skip_json=False):
        if url == "/v1/chargeSessions":
            call_count[0] += 1
            if call_count[0] == 1:
                return [calculating_response]
            else:
                return [normal_response]
        return await original_make_request(method, url, data, skip_json)

    client._make_request = mock_make_request_with_retry

    # async_get_charge_session waits a real second between attempts to give the charger time to
    # leave CALCULATING. What is under test is that it retries at all, not how long it pauses
    # first, so the wait is skipped rather than served.
    with patch("ohme.asyncio.sleep", new_callable=AsyncMock):
        run_async(client.async_get_charge_session())

    # Should have retried at least once
    assert call_count[0] >= 2, f"Expected at least 2 calls, got {call_count[0]}"
    assert client._charge_session["mode"] == "SMART_CHARGE", "Should eventually get normal response"

    print("PASS: async_get_charge_session retries on CALCULATING state")
    return 0


def _test_ohme_client_async_set_mode_max_charge(my_predbat=None):
    """Test async_set_mode with MAX_CHARGE mode"""
    print("**** Running test_ohme_client_async_set_mode_max_charge ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    # Call async_set_mode with MAX_CHARGE
    run_async(client.async_set_mode(ChargerMode.MAX_CHARGE))

    # Check request was made to enable max charge
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "enabled=true" in last_request["url"], f"Expected enabled=true in URL, got {last_request['url']}"

    print("PASS: async_set_mode correctly enables MAX_CHARGE")
    return 0


def _test_ohme_client_async_set_mode_smart_charge(my_predbat=None):
    """Test async_set_mode with SMART_CHARGE mode"""
    print("**** Running test_ohme_client_async_set_mode_smart_charge ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    # Call async_set_mode with SMART_CHARGE
    run_async(client.async_set_mode(ChargerMode.SMART_CHARGE))

    # Check request was made to disable max charge
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "enabled=false" in last_request["url"], f"Expected enabled=false in URL, got {last_request['url']}"

    print("PASS: async_set_mode correctly enables SMART_CHARGE")
    return 0


def _test_ohme_client_async_set_mode_paused(my_predbat=None):
    """Test async_set_mode with PAUSED mode"""
    print("**** Running test_ohme_client_async_set_mode_paused ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    # Call async_set_mode with PAUSED
    run_async(client.async_set_mode(ChargerMode.PAUSED))

    # Check request was made to pause charge
    last_request = client.request_log[-1]
    assert last_request["method"] == "POST", f"Expected POST, got {last_request['method']}"
    assert "/stop" in last_request["url"], f"Expected /stop in URL, got {last_request['url']}"

    print("PASS: async_set_mode correctly pauses charge")
    return 0


def _test_ohme_client_async_set_mode_string(my_predbat=None):
    """Test async_set_mode with string mode"""
    print("**** Running test_ohme_client_async_set_mode_string ****")

    client = MockOhmeApiClient()
    client.serial = "TEST-SERIAL-123"

    # Call async_set_mode with string mode
    run_async(client.async_set_mode("smart_charge"))

    # Check request was made to disable max charge
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "enabled=false" in last_request["url"], f"Expected enabled=false in URL, got {last_request['url']}"

    print("PASS: async_set_mode correctly handles string mode")
    return 0


def _test_ohme_client_async_set_vehicle_found(my_predbat=None):
    """Test async_set_vehicle with matching vehicle"""
    print("**** Running test_ohme_client_async_set_vehicle_found ****")

    client = MockOhmeApiClient()
    client._cars = [
        {"id": "car-123", "name": "Tesla Model 3"},
        {"id": "car-456", "make": "Nissan", "model": "Leaf"}
    ]

    # Call async_set_vehicle with matching name
    result = run_async(client.async_set_vehicle("Tesla Model 3"))

    assert result is True, f"Expected True, got {result}"

    # Check request was made to select vehicle
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "/v1/car/car-123/select" in last_request["url"], f"Expected /v1/car/car-123/select in URL, got {last_request['url']}"

    print("PASS: async_set_vehicle correctly selects matching vehicle")
    return 0


def _test_ohme_client_async_set_vehicle_not_found(my_predbat=None):
    """Test async_set_vehicle with non-matching vehicle"""
    print("**** Running test_ohme_client_async_set_vehicle_not_found ****")

    client = MockOhmeApiClient()
    client._cars = [
        {"id": "car-123", "name": "Tesla Model 3"}
    ]

    # Call async_set_vehicle with non-matching name
    result = run_async(client.async_set_vehicle("BMW i3"))

    assert result is False, f"Expected False, got {result}"

    # Check no request was made
    assert len(client.request_log) == 0, f"Expected no requests, got {len(client.request_log)}"

    print("PASS: async_set_vehicle correctly returns False for non-matching vehicle")
    return 0


def _test_ohme_client_async_update_schedule_all_params(my_predbat=None):
    """Test async_update_schedule with all parameters"""
    print("**** Running test_ohme_client_async_update_schedule_all_params ****")

    client = MockOhmeApiClient()
    client._next_session = {
        "id": "rule-123",
        "targetPercent": 80,
        "targetTime": 25200,  # 07:00
        "preconditioningEnabled": False,
        "preconditionLengthMins": 30
    }

    # Call async_update_schedule with all parameters
    result = run_async(client.async_update_schedule(
        target_percent=90,
        target_time=(8, 30),
        pre_condition=True,
        pre_condition_length=45
    ))

    assert result is True, f"Expected True, got {result}"

    # Check rule was updated correctly
    assert client._next_session["targetPercent"] == 90, f"Expected 90%, got {client._next_session['targetPercent']}"
    assert client._next_session["targetTime"] == 30600, f"Expected 30600 seconds (8:30), got {client._next_session['targetTime']}"  # 8*3600 + 30*60
    assert client._next_session["preconditioningEnabled"] is True, f"Expected True, got {client._next_session['preconditioningEnabled']}"
    assert client._next_session["preconditionLengthMins"] == 45, f"Expected 45 mins, got {client._next_session['preconditionLengthMins']}"

    # Check PUT request was made
    last_request = client.request_log[-1]
    assert last_request["method"] == "PUT", f"Expected PUT, got {last_request['method']}"
    assert "/v1/chargeRules/rule-123" in last_request["url"], f"Expected /v1/chargeRules/rule-123 in URL, got {last_request['url']}"

    print("PASS: async_update_schedule correctly updates all parameters")
    return 0


def _test_ohme_client_async_update_schedule_partial_params(my_predbat=None):
    """Test async_update_schedule with partial parameters"""
    print("**** Running test_ohme_client_async_update_schedule_partial_params ****")

    client = MockOhmeApiClient()
    client._next_session = {
        "id": "rule-456",
        "targetPercent": 80,
        "targetTime": 25200,
        "preconditioningEnabled": False,
        "preconditionLengthMins": 30
    }

    # Call async_update_schedule with only target_percent
    result = run_async(client.async_update_schedule(target_percent=85))

    assert result is True, f"Expected True, got {result}"

    # Check only target_percent was updated
    assert client._next_session["targetPercent"] == 85, f"Expected 85%, got {client._next_session['targetPercent']}"
    assert client._next_session["targetTime"] == 25200, f"Expected 25200 (unchanged), got {client._next_session['targetTime']}"
    assert client._next_session["preconditioningEnabled"] is False, f"Expected False (unchanged), got {client._next_session['preconditioningEnabled']}"

    print("PASS: async_update_schedule correctly updates only provided parameters")
    return 0


def _test_ohme_client_async_update_schedule_no_rule(my_predbat=None):
    """Test async_update_schedule with no rule"""
    print("**** Running test_ohme_client_async_update_schedule_no_rule ****")

    client = MockOhmeApiClient()
    client._next_session = None  # No rule

    # Call async_update_schedule
    result = run_async(client.async_update_schedule(target_percent=90))

    assert result is False, f"Expected False, got {result}"

    # Check no request was made
    assert len(client.request_log) == 0, f"Expected no requests, got {len(client.request_log)}"

    print("PASS: async_update_schedule correctly returns False when no rule exists")
    return 0


# ============================================================================
# OhmeAPI Component Tests
# ============================================================================

class MockOctopusComponent:
    """Stand-in for the OctopusAPI component, reporting a tariff code"""

    def __init__(self, tariff_code=None, devices=None):
        """Initialize with the import tariff code to report, and the Intelligent devices keyed by device id"""
        self.tariffs = {"import": {"tariffCode": tariff_code}} if tariff_code else {}
        self.intelligent_devices = devices or {}
        # Not wiring car slots of its own, so charger control has nothing to wait for
        self.automatic = False

    def get_intelligent_devices(self):
        """Mirror of OctopusAPI.get_intelligent_devices"""
        return self.intelligent_devices

    @staticmethod
    def is_intelligent_go_tariff(tariff_code):
        """Mirror of OctopusAPI.is_intelligent_go_tariff"""
        if not tariff_code:
            return False
        return ("INTELLI-" in tariff_code) or ("IOG-" in tariff_code)


class MockComponents:
    """Stand-in for the component registry"""

    def __init__(self):
        """Initialize with no components registered, and no discovery coordinator until MockOhmeAPI gives it one"""
        self.components = {}
        self.coordinator = None

    def get_component(self, name):
        """Return the registered stand-in component, if any"""
        return self.components.get(name)


class MockOhmeBase:
    """Stand-in for the PredBat base object, serving previously published entity values, with a real discovery Coordinator"""

    def __init__(self, api):
        """Initialize with a back-reference to the owning mock API"""
        self.api = api
        self.log = api.log
        self.args = api.args
        self.args_from_apps_yaml = {}
        self.apps_yaml_override_warned = set()
        self.apps_yaml_overridden = set()
        self.ha_interface = None
        # The start of a plan cycle, and no car plan published yet
        self.now_utc = datetime.datetime(2026, 8, 22, 20, 0, tzinfo=datetime.timezone.utc)
        self.car_plan_published = None
        self.car_slot_owner = None
        self.components = MockComponents()
        # As reset() leaves it: no Axle VPP event is forcing read only
        self.set_read_only_axle = False
        # As reset() leaves them: no car force-held off by a charger, no guest's car
        self.car_force_hold_until = {}
        self.car_charging_guest = {}
        self.components.coordinator = Coordinator(self)

    def set_arg(self, arg, value, index=None):
        """Write a whole setting to the stub args; None deletes it"""
        if value is None:
            self.args.pop(arg, None)
        else:
            self.args[arg] = value

    def load_previous_value_from_ha(self, entity, attribute=None):
        """Return whatever the test staged for this entity/attribute"""
        return self.api.previous_values.get((entity, attribute))

    def get_arg(self, arg, default=None, indirect=True, **kwargs):
        """Read the owning mock API's stub args, as the real base's raw (indirect=False) read does"""
        return self.api.args.get(arg, default)

    # The real per-car check, reading the stub args through get_arg above
    car_arg_configured = Fetch.car_arg_configured


class MockOhmeAPI(OhmeAPI):
    """Mock OhmeAPI for testing publish_data without ComponentBase dependencies"""

    def __init__(self):
        """Initialize mock without calling parent __init__"""
        # Don't call parent __init__ to avoid ComponentBase initialization
        self.email = "test@example.com"
        self.password = "test_password"
        self.log_messages = []
        self.dashboard_items = {}
        self.queued_events = []
        self.ohme_automatic = False
        self.ohme_automatic_octopus_intelligent = None
        self.ohme_control = False
        self.charger_control_setup("Ohme API", "charger", OHME_STORAGE_MODULE, OHME_CONTROL_STATE, "control_enabled", switch_prefix="ohme")
        self.octopus_intelligent = None
        self.octopus_other_device = False
        self.octopus_drives_ohme = False
        self.follows_car = False
        self.slot_mode = None
        self.slot_mode_applied = None
        self.slot_source = None
        self.slot_source_applied = None
        self.charger_slots = False
        self.charger_slots_blocked = None
        self.automatic_config_done = False
        self.no_coordinator_warned = False
        self.control_saved_target = None
        self.control_max_charge_started = False
        self.prefix = "predbat"
        self.local_tz = pytz.timezone("Europe/London")
        self.states = {}
        self.energy_today = 0.0
        self.energy_today_date = None
        self.energy_last_time = None
        self.energy_last_watts = 0.0
        self.energy_restored = False
        # Both set by ComponentBase.__init__/Components.initialize() on the real component, which
        # this mock stands in for rather than inherits - refresh_discovery() reads them.
        self.component_name = "ohme"
        self._discovery_report = None

        # Stand-in for the PredBat base object, so arg wiring and state read-back can be tested
        self.args = {}
        self.previous_values = {}
        self.base = MockOhmeBase(self)

        # Create mock client
        self.client = MockOhmeApiClient()

    def get_arg(self, arg, default=None, indirect=True, combine=False, attribute=None, index=None, domain=None, can_override=True, required_unit=None):
        """Mock get_arg reading from the stub args"""
        return self.args.get(arg, default)

    def set_arg(self, arg, value):
        """Mock set_arg writing to the stub args"""
        self.args[arg] = value

    def set_arg_auto(self, arg, value, overwrite=True):
        """The real set_arg_auto, which reads base.args_from_apps_yaml and delegates to set_arg"""
        return ComponentBase.set_arg_auto(self, arg, value, overwrite=overwrite)

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Mock state read, serving whatever the test staged"""
        return self.states.get((entity_id, attribute), default)

    @property
    def now_utc_exact(self):
        """Current local time, overridable by tests via _now_override"""
        return getattr(self, "_now_override", None) or datetime.datetime.now(self.local_tz)

    def log(self, message):
        """Mock log function"""
        self.log_messages.append(message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Mock dashboard_item to capture published entities"""
        self.dashboard_items[entity_id] = {
            "state": state,
            "attributes": attributes,
            "app": app
        }


def _ohme_control_api(windows=None, now=None, read_only=False):
    """Build a MockOhmeAPI with control enabled and a staged car charging plan"""
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_control = True
    api.charger_control_active = True
    api.args["set_read_only"] = read_only
    api._now_override = now or datetime.datetime(2026, 8, 22, 23, 0, 0, tzinfo=datetime.timezone.utc).astimezone(api.local_tz)
    if windows is not None:
        api.states[("binary_sensor.predbat_car_charging_slot", "planned")] = windows
    # A plugged-in car so charger_mode() has something to read
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}}
    return api


def _ohme_held(api):
    """The state Predbat last set the charger to, None when it is not holding it"""
    return next(iter(api.charger_control_state.values()), None)


def _ohme_plan_window(start, end):
    """Build a planned window in the format Predbat publishes"""
    return {"start": start.strftime("%m-%d %H:%M:%S"), "end": end.strftime("%m-%d %H:%M:%S"), "kwh": 7.0}


def _test_ohme_control_enable_rules(my_predbat=None):
    """Test when Predbat-led charge control is allowed to run"""
    print("**** Running test_ohme_control_enable_rules ****")

    # Unset control stays off, even with ohme_automatic and the car's size and limit set: the Ohme
    # keeps to its own schedule, which becomes the car plan - and saying so is not a warning
    for automatic in (False, True):
        api = MockOhmeAPI()
        api.ohme_automatic = automatic
        api.base.args_from_apps_yaml = {"car_charging_battery_size": 77, "car_charging_limit": 80}
        api.enable_control(False)
        assert api.charger_control_active is False, f"Expected unset control off (ohme_automatic {automatic})"
        assert not any("Warn" in msg for msg in api.log_messages), f"Unset control is not a request, got {api.log_messages}"

    # An explicit false keeps it off
    api = MockOhmeAPI()
    api.ohme_control = False
    api.ohme_automatic = True
    api.enable_control(False)
    assert api.charger_control_active is False, "Expected ohme_control: false to keep control off"

    # Needs the car registered, or there is no plan to enforce
    api = MockOhmeAPI()
    api.ohme_control = True
    api.ohme_automatic = False
    api.enable_control(False)
    assert api.charger_control_active is False, "Expected control to need ohme_automatic"
    assert any("needs ohme_automatic" in msg for msg in api.log_messages), f"Expected a warning, got {api.log_messages}"

    # Pointless alongside Intelligent - Octopus already schedules the charge
    api = MockOhmeAPI()
    api.ohme_control = True
    api.ohme_automatic = True
    api.enable_control(True)
    assert api.charger_control_active is False, "Expected control to stand down in Intelligent mode"
    assert any("Octopus already schedules" in msg for msg in api.log_messages), f"Expected a warning, got {api.log_messages}"

    # Enabled when both conditions hold
    api = MockOhmeAPI()
    api.ohme_control = True
    api.ohme_automatic = True
    api.enable_control(False)
    assert api.charger_control_active is True, "Expected control to enable"

    print("PASS: control enable rules held")
    return 0


def _test_ohme_control_window_parsing(my_predbat=None):
    """Test planned windows are parsed and matched against the clock"""
    print("**** Running test_ohme_control_window_parsing ****")

    tz = pytz.timezone("Europe/London")
    now = tz.localize(datetime.datetime(2026, 8, 22, 23, 30, 0))
    inside = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[inside], now=now)

    assert api.charger_control_refresh_windows(api.now_utc_exact) is True, "Expected the plan to be read"
    assert len(api.charger_control_windows[0]) == 1, f"Expected one window, got {api.charger_control_windows}"
    assert api.charger_control_should_charge(0, api.now_utc_exact) is True, "Expected 23:30 to fall inside a 23:00-01:00 window"

    # Just before the window starts, and exactly at the end, are both outside
    api._now_override = tz.localize(datetime.datetime(2026, 8, 22, 22, 59, 0))
    assert api.charger_control_should_charge(0, api.now_utc_exact) is False, "Expected 22:59 to be outside the window"
    api._now_override = tz.localize(datetime.datetime(2026, 8, 23, 1, 0, 0))
    assert api.charger_control_should_charge(0, api.now_utc_exact) is False, "Expected the window end to be exclusive"

    # A malformed entry is skipped rather than killing the whole plan
    api.states[("binary_sensor.predbat_car_charging_slot", "planned")] = [{"start": "nonsense"}, inside]
    assert api.charger_control_refresh_windows(api.now_utc_exact) is True, "Expected a malformed entry to be tolerated"
    assert len(api.charger_control_windows[0]) == 1, f"Expected the good window to survive, got {api.charger_control_windows}"

    print("PASS: control window parsing handled the plan")
    return 0


def _test_ohme_control_window_year_rollover(my_predbat=None):
    """Test windows that straddle new year are rebuilt around now"""
    print("**** Running test_ohme_control_window_year_rollover ****")

    tz = pytz.timezone("Europe/London")
    # 23:30 on new year's eve, charging into 01:30 on new year's day. The plan carries no year,
    # so the end parses as January of the *current* year and must be pushed forward
    now = tz.localize(datetime.datetime(2026, 12, 31, 23, 45, 0))
    window = {"start": "12-31 23:30:00", "end": "01-01 01:30:00", "kwh": 7.0}
    api = _ohme_control_api(windows=[window], now=now)

    api.charger_control_refresh_windows(api.now_utc_exact)
    start, end = api.charger_control_windows[0][0]
    assert end > start, f"Expected the window end to follow its start, got {start} to {end}"
    assert api.charger_control_should_charge(0, api.now_utc_exact) is True, "Expected to be charging at 23:45 on new year's eve"

    # The same window read just after midnight: its December start now parses into the new
    # year and has to be pulled back, or the charge stops mid-window
    api._now_override = tz.localize(datetime.datetime(2027, 1, 1, 0, 30, 0))
    api.charger_control_refresh_windows(api.now_utc_exact)
    assert api.charger_control_should_charge(0, api.now_utc_exact) is True, "Expected to still be charging at 00:30 on new year's day"

    print("PASS: new year window handled")
    return 0


def _test_ohme_control_window_year_rollover_after_midnight(my_predbat=None):
    """A Dec 31 -> Jan 1 window read back once now has itself rolled into January (Copilot review on #5120)"""
    print("**** Running test_ohme_control_window_year_rollover_after_midnight ****")

    tz = pytz.timezone("Europe/London")
    # Same window as the new year's eve test above, but now is read a little after midnight, once
    # the clock has already ticked into January. Naively anchoring both start and end to now.year
    # previously put the Dec 31 start a full year in the future (next Dec 31) rather than the
    # actual previous one, so charger_control_should_charge() stopped seeing the still-active window at all.
    now = tz.localize(datetime.datetime(2027, 1, 1, 0, 15, 0))
    window = {"start": "12-31 23:30:00", "end": "01-01 01:30:00", "kwh": 7.0}
    api = _ohme_control_api(windows=[window], now=now)

    api.charger_control_refresh_windows(api.now_utc_exact)
    start, end = api.charger_control_windows[0][0]
    assert start.year == 2026, f"Dec 31 start should anchor to the previous year, got {start}"
    assert end.year == 2027, f"Jan 1 end should anchor to the current year, got {end}"
    assert api.charger_control_should_charge(0, api.now_utc_exact) is True, "Expected to still be charging at 00:15 on new year's day"

    print("PASS: new year window handled after midnight rollover")
    return 0


def _test_ohme_control_window_long_active_not_shifted(my_predbat=None):
    """Test a still-active window whose start is over 23 hours old is not mistaken for a New Year rollover (#269)"""
    print("**** Running test_ohme_control_window_long_active_not_shifted ****")

    tz = pytz.timezone("Europe/London")
    # A long/flat-rate window starting just after midnight yesterday and still running: at 23:05
    # the next day its start is nearly 47 hours old, well past the 23 hour rollover heuristic, but
    # its end is still ahead of now, so it must be read as genuinely active rather than shifted a
    # year forward and dropped out of charger_control_should_charge().
    now = tz.localize(datetime.datetime(2026, 6, 15, 23, 5, 0))
    window = {"start": "06-14 00:10:00", "end": "06-16 02:00:00", "kwh": 40.0}
    api = _ohme_control_api(windows=[window], now=now)

    api.charger_control_refresh_windows(api.now_utc_exact)
    start, end = api.charger_control_windows[0][0]
    assert start.year == now.year, f"Expected the still-active window's start left in the current year, got {start}"
    assert api.charger_control_should_charge(0, api.now_utc_exact) is True, "Expected to still be charging inside a long active window over 23 hours after its start"

    print("PASS: long active window left unshifted")
    return 0


def _test_ohme_control_waits_for_plan(my_predbat=None):
    """Test control sends nothing until a plan has actually been published"""
    print("**** Running test_ohme_control_waits_for_plan ****")

    # No plan sensor yet - pausing a car on no information would be the wrong default
    api = _ohme_control_api(windows=None)
    run_async(api.charger_control_tick(api.now_utc_exact))

    assert len(api.client.request_log) == 0, f"Expected no commands before a plan exists, got {api.client.request_log}"
    assert _ohme_held(api) is None, "Expected no tracked state before a plan exists"

    # An empty plan is a real answer, not a missing one - the charger is held paused
    api.states[("binary_sensor.predbat_car_charging_slot", "planned")] = []
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 1, f"Expected a pause once the plan is known, got {api.client.request_log}"
    assert "stop" in api.client.request_log[0]["url"], f"Expected a pause command, got {api.client.request_log[0]['url']}"

    print("PASS: control waited for a published plan")
    return 0


def _test_ohme_control_edge_triggered(my_predbat=None):
    """Test control commands the charger only when the desired state changes"""
    print("**** Running test_ohme_control_edge_triggered ****")

    tz = pytz.timezone("Europe/London")
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[window], now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))

    # Entering the window sets max charge once
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 1, f"Expected one command, got {api.client.request_log}"
    assert "enabled=true" in api.client.request_log[0]["url"], f"Expected max charge, got {api.client.request_log[0]['url']}"

    # Still inside it, and the charger already agrees - no repeat command
    api.client._charge_session = {"mode": "MAX_CHARGE"}
    run_async(api.charger_control_tick(api.now_utc_exact))
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 1, f"Expected no repeat commands, got {api.client.request_log}"

    # Leaving the window pauses once
    api._now_override = tz.localize(datetime.datetime(2026, 8, 23, 1, 30))
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 2, f"Expected a pause command, got {api.client.request_log}"
    assert "stop" in api.client.request_log[1]["url"], f"Expected a pause, got {api.client.request_log[1]['url']}"

    api.client._charge_session = {"mode": "STOPPED"}
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 2, f"Expected no repeat pause, got {api.client.request_log}"

    print("PASS: control was edge triggered")
    return 0


def _test_ohme_control_reapplies_on_drift(my_predbat=None):
    """Test control corrects the charger after someone changes it in the Ohme app"""
    print("**** Running test_ohme_control_reapplies_on_drift ****")

    tz = pytz.timezone("Europe/London")
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[window], now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))

    run_async(api.charger_control_tick(api.now_utc_exact))
    api.client._charge_session = {"mode": "MAX_CHARGE"}
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 1, "Expected a settled state before drifting"

    # Someone pauses it in the Ohme app while Predbat still wants it charging
    api.client._charge_session = {"mode": "STOPPED"}
    run_async(api.charger_control_tick(api.now_utc_exact))

    assert len(api.client.request_log) == 2, f"Expected the change to be corrected, got {api.client.request_log}"
    assert "enabled=true" in api.client.request_log[1]["url"], f"Expected max charge re-applied, got {api.client.request_log[1]['url']}"
    assert any("changed away from what Predbat set" in msg for msg in api.log_messages), f"Expected a drift log, got {api.log_messages}"

    # An unplugged charger has nothing to correct
    api.client._charge_session = {"mode": "DISCONNECTED"}
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == 2, f"Expected no command for an unplugged charger, got {api.client.request_log}"

    print("PASS: control re-applied after drift")
    return 0


def _test_ohme_control_read_only_release(my_predbat=None):
    """Test read only mode hands the charger back and control resumes when it clears"""
    print("**** Running test_ohme_control_read_only_release ****")

    tz = pytz.timezone("Europe/London")
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[window], now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))

    run_async(api.charger_control_tick(api.now_utc_exact))
    assert _ohme_held(api) is True, "Expected Predbat to be holding the charger"

    # Read only - hand it back to Ohme's own schedule
    api.args["set_read_only"] = True
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert any("Releasing the charger back to Ohme" in msg for msg in api.log_messages), f"Expected a release log, got {api.log_messages}"
    assert "enabled=false" in api.client.request_log[-1]["url"], f"Expected max charge cleared, got {api.client.request_log[-1]['url']}"
    assert _ohme_held(api) is None, "Expected tracked state cleared after releasing"

    # Staying in read only must not keep sending commands
    count = len(api.client.request_log)
    run_async(api.charger_control_tick(api.now_utc_exact))
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == count, f"Expected no further commands while read only, got {api.client.request_log}"

    # Clearing read only resumes control
    api.args["set_read_only"] = False
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert len(api.client.request_log) == count + 1, f"Expected control to resume, got {api.client.request_log}"
    assert "enabled=true" in api.client.request_log[-1]["url"], f"Expected max charge re-applied, got {api.client.request_log[-1]['url']}"
    assert any("Read only mode cleared" in msg for msg in api.log_messages), f"Expected a resume log, got {api.log_messages}"

    print("PASS: read only released and resumed the charger")
    return 0


def _test_ohme_control_hand_to_octopus(my_predbat=None):
    """Test handing a paused charger to Octopus turns max charge off before resuming it"""
    print("**** Running test_ohme_control_hand_to_octopus ****")

    api = _ohme_control_api()
    api.control_saved_target = 70
    api.control_max_charge_started = True
    run_async(api.charger_control_hand_to_octopus(api.client, False))
    urls = [request["url"] for request in api.client.request_log]
    max_off = next(i for i, url in enumerate(urls) if "max-charge?enabled=false" in url)
    resume = next(i for i, url in enumerate(urls) if url.endswith("/resume"))
    assert max_off < resume, f"Max charge must be off before the charger is resumed, got {urls}"
    assert api.control_saved_target is None, "Expected the saved target to be restored and cleared"

    # Max charge started with no readable target to save, then paused: the max charge is still Predbat's to undo
    api = _ohme_control_api()
    assert api.control_saved_target is None
    api.control_max_charge_started = True
    run_async(api.charger_control_hand_to_octopus(api.client, False))
    urls = [request["url"] for request in api.client.request_log]
    max_off = next(i for i, url in enumerate(urls) if "max-charge?enabled=false" in url)
    resume = next(i for i, url in enumerate(urls) if url.endswith("/resume"))
    assert max_off < resume, f"Max charge must be off before the resume even with no saved target, got {urls}"
    assert api.control_max_charge_started is False, "Expected the flag cleared once max charge is off"

    # A charger Predbat only paused, never on max charge, has no max charge of Predbat's to undo -
    # one the user set in the Ohme app is left alone
    api = _ohme_control_api()
    assert api.control_saved_target is None
    run_async(api.charger_control_hand_to_octopus(api.client, False))
    urls = [request["url"] for request in api.client.request_log]
    assert not any("max-charge" in url for url in urls), f"Expected no max charge change for a charger Predbat never put on max charge, got {urls}"
    assert any(url.endswith("/resume") for url in urls), f"Expected the paused charger resumed, got {urls}"
    return 0


def _ohme_requests(api):
    """The paths of the requests the mock client has sent since the last call, clearing the log."""
    paths = [request["url"] for request in api.client.request_log]
    api.client.request_log.clear()
    return paths


def _test_ohme_force_hold_pauses_then_resumes(my_predbat=None):
    """A hold for an export records the charger was not paused, pauses it, confirms the stop, then resumes it and confirms the hand-back"""
    print("**** Running test_ohme_force_hold_pauses_then_resumes ****")
    api = _ohme_control_api()
    assert api.charger_control_can_force_hold(api.client)
    # The first step only records the state, so it is saved before anything is sent
    saved = run_async(api.charger_control_force_pause(api.client, None))
    assert saved == {"was_paused": False}, saved
    assert _ohme_requests(api) == []
    assert not api.charger_control_force_stopped(api.client, saved)
    saved = run_async(api.charger_control_force_pause(api.client, saved))
    paths = _ohme_requests(api)
    assert len(paths) == 1 and paths[0].endswith("/stop"), paths
    # Paused: confirmed stopped, and no second pause
    api.client._charge_session = {"mode": "STOPPED", "power": {"watt": 0}}
    assert api.charger_control_force_stopped(api.client, saved)
    run_async(api.charger_control_force_pause(api.client, saved))
    assert _ohme_requests(api) == []
    # An unplugged car is as good as stopped, and nothing is sent to the charger
    api.client._charge_session = {"mode": "DISCONNECTED", "power": {"watt": 0}}
    assert api.charger_control_force_stopped(api.client, saved)
    run_async(api.charger_control_force_pause(api.client, saved))
    assert _ohme_requests(api) == []
    # The hand-back resumes the pause the hold sent
    api.client._charge_session = {"mode": "STOPPED", "power": {"watt": 0}}
    run_async(api.charger_control_force_resume(api.client, saved))
    paths = _ohme_requests(api)
    assert len(paths) == 1 and paths[0].endswith("/resume"), paths
    assert not run_async(api.charger_control_force_handed_back(api.client, saved))
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}}
    assert run_async(api.charger_control_force_handed_back(api.client, saved))
    run_async(api.charger_control_force_resume(api.client, saved))
    assert _ohme_requests(api) == [], "nothing to resume once it is not paused"
    return 0


def _test_ohme_force_hold_leaves_a_user_stop_alone(my_predbat=None):
    """A charger the user had paused before the hold is left paused after it"""
    print("**** Running test_ohme_force_hold_leaves_a_user_stop_alone ****")
    api = _ohme_control_api()
    api.client._charge_session = {"mode": "STOPPED", "power": {"watt": 0}}
    saved = run_async(api.charger_control_force_pause(api.client, None))
    assert saved == {"was_paused": True}, saved
    saved = run_async(api.charger_control_force_pause(api.client, saved))
    assert _ohme_requests(api) == []
    run_async(api.charger_control_force_resume(api.client, saved))
    assert _ohme_requests(api) == [], "a pause the user made is not the hold's to undo"
    assert run_async(api.charger_control_force_handed_back(api.client, saved))
    # A hold that ended before its first step returned has nothing saved, and so nothing to undo
    run_async(api.charger_control_force_resume(api.client, {}))
    assert _ohme_requests(api) == []
    assert run_async(api.charger_control_force_handed_back(api.client, {}))
    return 0


def _test_ohme_force_saved_is_json(my_predbat=None):
    """The saved state a hold keeps survives a JSON round trip, as the hold is stored, and still drives the resume"""
    print("**** Running test_ohme_force_saved_is_json ****")
    api = _ohme_control_api()
    saved = run_async(api.charger_control_force_pause(api.client, None))
    restored = json.loads(json.dumps(saved))
    assert restored == saved, restored
    api.client._charge_session = {"mode": "STOPPED", "power": {"watt": 0}}
    run_async(api.charger_control_force_resume(api.client, restored))
    paths = _ohme_requests(api)
    assert len(paths) == 1 and paths[0].endswith("/resume"), paths
    return 0


def _test_ohme_force_hold_runs_without_control(my_predbat=None):
    """With ohme_control off - an Octopus-led car - a slot cancelled for an export still pauses the Ohme"""
    print("**** Running test_ohme_force_hold_runs_without_control ****")
    tz = pytz.timezone("Europe/London")
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))
    api.update_success_timestamp = lambda: None
    api.charger_control_active = False
    api.args["car_charging_cancel_for_export"] = True
    api.states[("binary_sensor.predbat_car_charging_slot", "cancelled_for_export")] = [window]
    run_async(api.run(seconds=60, first=False))
    run_async(api.run(seconds=120, first=False))
    paths = [request["url"] for request in api.client.request_log]
    assert any(path.endswith("/stop") for path in paths), f"Expected the charger paused for the hold, got {paths}"
    assert api.charger_control_force_holds, "Expected a hold under way"
    # With the switch off and no hold under way, nothing is sent
    api = _ohme_control_api(now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))
    api.update_success_timestamp = lambda: None
    api.charger_control_active = False
    api.states[("binary_sensor.predbat_car_charging_slot", "cancelled_for_export")] = [window]
    run_async(api.run(seconds=60, first=False))
    assert not any(request["url"].endswith("/stop") for request in api.client.request_log), api.client.request_log
    assert not api.charger_control_force_holds
    return 0


def _test_ohme_force_hold_needs_automatic(my_predbat=None):
    """Without ohme_automatic the Ohme is not registered as car 0, so a slot cancelled for car 0 might be another car's charger"""
    print("**** Running test_ohme_force_hold_needs_automatic ****")
    api = _ohme_control_api()
    assert api.charger_control_can_force_hold(api.client)
    api.ohme_automatic = False
    assert not api.charger_control_can_force_hold(api.client)
    return 0


def _test_ohme_force_unknown_status_defers(my_predbat=None):
    """With no charge session read the charger's state is unknown, so a hold step waits for the next cycle"""
    print("**** Running test_ohme_force_unknown_status_defers ****")
    api = _ohme_control_api()
    api.client._charge_session = {}
    for step in (lambda: api.charger_control_force_pause(api.client, None), lambda: api.charger_control_force_resume(api.client, {"was_paused": False})):
        try:
            run_async(step())
        except ChargerControlDeferred:
            pass
        else:
            assert False, "expected ChargerControlDeferred"
    assert not api.charger_control_force_stopped(api.client, {"was_paused": False})
    assert not run_async(api.charger_control_force_handed_back(api.client, {"was_paused": False}))
    assert _ohme_requests(api) == []
    return 0


def _test_ohme_control_car_plugged(my_predbat=None):
    """Test the Ohme's plug state, used to end guest charging"""
    print("**** Running test_ohme_control_car_plugged ****")

    api = _ohme_control_api()
    api.client._charge_session = {}
    assert api.charger_control_car_plugged(api.client) is True, "No session yet should read as plugged in"
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}}
    assert api.charger_control_car_plugged(api.client) is True
    api.client._charge_session = {"mode": "DISCONNECTED"}
    assert api.charger_control_car_plugged(api.client) is False

    # The guest switch reaches the mixin through the Ohme's own switch handler
    run_async(api.switch_event_handler("switch.predbat_ohme_guest_charging", "turn_on"))
    assert api.charger_control_guest is True, "Expected the Ohme guest switch to turn guest charging on"
    return 0


def _test_ohme_control_restores_target(my_predbat=None):
    """Test the user's charger target is put back when Predbat releases the charger"""
    print("**** Running test_ohme_control_restores_target ****")

    tz = pytz.timezone("Europe/London")
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[window], now=tz.localize(datetime.datetime(2026, 8, 22, 23, 30)))
    # The user's own target, which max charge overrides while Predbat is in control
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}, "appliedRule": {"targetPercent": 70, "targetTime": 25200}}
    api.client._last_rule = {"id": "RULE-70", "targetPercent": 70}

    run_async(api.charger_control_tick(api.now_utc_exact))
    assert api.control_saved_target == 70, f"Expected the target to be snapshotted before max charge, got {api.control_saved_target}"

    # Snapshot must be taken before the max charge command, not after it
    assert "enabled=true" in api.client.request_log[0]["url"], f"Expected max charge, got {api.client.request_log[0]['url']}"

    # Releasing puts the user's target back so Ohme's own schedule is left correct
    api.args["set_read_only"] = True
    run_async(api.charger_control_tick(api.now_utc_exact))

    restore_requests = [request for request in api.client.request_log if request["method"] == "PATCH"]
    assert any(request["data"].get("targetPercent") == 70 for request in restore_requests), f"Expected the target to be restored, got {restore_requests}"
    assert api.control_saved_target is None, "Expected the saved target to be cleared after restoring"
    assert any("Restored the charger target to 70%" in msg for msg in api.log_messages), f"Expected a restore log, got {api.log_messages}"

    # Taking control again snapshots afresh rather than reusing the old value
    api.args["set_read_only"] = False
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}, "appliedRule": {"targetPercent": 90, "targetTime": 25200}}
    run_async(api.charger_control_tick(api.now_utc_exact))
    assert api.control_saved_target == 90, f"Expected a fresh snapshot, got {api.control_saved_target}"

    print("PASS: the charger target was restored on release")
    return 0


def _test_ohme_control_failed_release_retries(my_predbat=None):
    """Test a release Ohme refuses is retried next cycle without failing the component's run"""
    print("**** Running test_ohme_control_failed_release_retries ****")
    from ohme import ApiException

    tz = pytz.timezone("Europe/London")
    # Outside the only window, so Predbat holds the charger paused
    window = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))
    api = _ohme_control_api(windows=[window], now=tz.localize(datetime.datetime(2026, 8, 22, 21, 0)))
    api.update_success_timestamp = lambda: None
    run_async(api.run(seconds=60, first=False))
    assert _ohme_held(api) is False, "Expected Predbat to be holding the charger paused"

    # Read only, and Ohme refuses the resume - the car was unplugged since it was paused, say
    api.args["set_read_only"] = True
    resume_calls = []

    async def refuse_resume():
        """Refuse the resume, as Ohme would when the car is gone."""
        resume_calls.append(True)
        raise ApiException("refused")

    real_resume = api.client.async_resume_charge
    api.client.async_resume_charge = refuse_resume
    assert run_async(api.run(seconds=120, first=False)) is True, "A refused release must not fail the cycle"
    assert any("Charge control failed" in msg for msg in api.log_messages), f"Expected a warning, got {api.log_messages}"
    assert _ohme_held(api) is False, "Nothing was released, so Predbat still holds the charger"

    # The next cycle tries again, and once Ohme accepts it the charger is handed back
    api.client.async_resume_charge = real_resume
    assert run_async(api.run(seconds=180, first=False)) is True
    assert len(resume_calls) == 1, f"Expected one refused attempt, got {len(resume_calls)}"
    assert _ohme_held(api) is None, "Expected the charger to be released on the retry"
    assert any("/resume" in request["url"] for request in api.client.request_log), f"Expected the resume to be sent, got {api.client.request_log}"

    print("PASS: a refused release was retried without failing the run")
    return 0


def _test_ohme_control_read_only_effective(my_predbat=None):
    """Test read only is the setting or Axle's flag, not the base attribute that reset() leaves True"""
    print("**** Running test_ohme_control_read_only_effective ****")

    # reset() leaves the attribute True until the first update_pred(), so it alone is not read only
    api = MockOhmeAPI()
    api.base.set_read_only = True
    api.args["set_read_only"] = False
    assert api.charger_control_read_only_now() is False, "Expected a restart not to read as read only"

    # axle_control forces read only by setting the attribute and its own flag, not the arg
    api.base.set_read_only_axle = True
    assert api.charger_control_read_only_now() is True, "Expected Axle's read only to count"

    api = MockOhmeAPI()
    api.args["set_read_only"] = True
    assert api.charger_control_read_only_now() is True, "Expected the setting to count"

    api.args["set_read_only"] = False
    assert api.charger_control_read_only_now() is False, "Expected control to run when not read only"

    print("PASS: read only used the effective state")
    return 0


def _ohme_energy_api(start_watts=0.0):
    """Build a MockOhmeAPI with the energy accumulator primed at a known time"""
    api = MockOhmeAPI()
    now = datetime.datetime(2026, 8, 22, 23, 0, 0).astimezone()
    api.update_energy_today(start_watts, now)
    return api, now


def _test_ohme_energy_today_steady_power(my_predbat=None):
    """Test energy_today integrates a steady power reading into kWh"""
    print("**** Running test_ohme_energy_today_steady_power ****")

    # 7200W held across six 120s polls is 7200 * (720/3600) = 1.44 kWh
    api, now = _ohme_energy_api(start_watts=7200)
    for step in range(1, 7):
        energy = api.update_energy_today(7200, now + datetime.timedelta(seconds=120 * step))

    assert abs(energy - 1.44) < 1e-6, f"Expected 1.44 kWh, got {energy}"
    assert api.energy_today_date == now.date(), f"Expected date {now.date()}, got {api.energy_today_date}"

    print(f"PASS: energy_today integrated steady power to {energy} kWh")
    return 0


def _test_ohme_energy_today_left_riemann(my_predbat=None):
    """Test energy_today charges each interval at the power seen at its start"""
    print("**** Running test_ohme_energy_today_left_riemann ****")

    # Charger idle, then 7200W for one interval, then idle again. A left sum credits the
    # interval that *followed* the 7200W reading, so exactly one interval is counted
    api, now = _ohme_energy_api(start_watts=0)
    api.update_energy_today(7200, now + datetime.timedelta(seconds=120))  # idle interval -> 0
    energy = api.update_energy_today(0, now + datetime.timedelta(seconds=240))  # 7200W interval

    expected = 7200 * (120 / 3600.0) / 1000.0
    assert abs(energy - expected) < 1e-6, f"Expected {expected} kWh, got {energy}"

    # A further idle poll must not add anything
    energy = api.update_energy_today(0, now + datetime.timedelta(seconds=360))
    assert abs(energy - expected) < 1e-6, f"Expected {expected} kWh after idle poll, got {energy}"

    print(f"PASS: left Riemann sum counted one interval as {energy} kWh")
    return 0


def _test_ohme_energy_today_long_gap(my_predbat=None):
    """Test energy_today does not invent energy across an over-long polling gap"""
    print("**** Running test_ohme_energy_today_long_gap ****")

    # Predbat stalled - we have no evidence the charger ran, so the gap must not be counted
    api, now = _ohme_energy_api(start_watts=7200)
    energy = api.update_energy_today(7200, now + datetime.timedelta(seconds=MAX_ENERGY_GAP_SECONDS + 60))

    assert energy == 0.0, f"Expected 0 kWh across the gap, got {energy}"
    assert any("not counting that gap" in msg for msg in api.log_messages), f"Expected a gap warning, got {api.log_messages}"

    # Polling resumes normally afterwards
    energy = api.update_energy_today(7200, now + datetime.timedelta(seconds=MAX_ENERGY_GAP_SECONDS + 180))
    assert abs(energy - 7200 * (120 / 3600.0) / 1000.0) < 1e-6, f"Expected counting to resume, got {energy}"

    print("PASS: energy_today skipped the gap and resumed afterwards")
    return 0


def _test_ohme_energy_today_midnight_rollover(my_predbat=None):
    """Test energy_today resets at midnight and counts only the new day's share"""
    print("**** Running test_ohme_energy_today_midnight_rollover ****")

    # Charging at 7200W from 23:58, polled again at 00:02 - only the 120s after midnight counts
    api = MockOhmeAPI()
    before = datetime.datetime(2026, 8, 22, 23, 58, 0).astimezone()
    api.update_energy_today(7200, before)
    api.update_energy_today(7200, datetime.datetime(2026, 8, 22, 23, 59, 0).astimezone())
    assert api.energy_today > 0, "Expected energy to accumulate before midnight"

    after = datetime.datetime(2026, 8, 23, 0, 2, 0).astimezone()
    energy = api.update_energy_today(7200, after)

    expected = 7200 * (120 / 3600.0) / 1000.0
    assert abs(energy - expected) < 1e-6, f"Expected only the post-midnight {expected} kWh, got {energy}"
    assert api.energy_today_date == after.date(), f"Expected date to roll to {after.date()}, got {api.energy_today_date}"

    print(f"PASS: energy_today reset at midnight and counted {energy} kWh into the new day")
    return 0


def _test_ohme_energy_today_gap_across_midnight(my_predbat=None):
    """Test a stall spanning midnight still rolls the day over"""
    print("**** Running test_ohme_energy_today_gap_across_midnight ****")

    # Charging yesterday evening, then Predbat stalls until after midnight. The gap is too long to
    # integrate, but the day must still roll - otherwise the first publish of the new day reports
    # yesterday's total against yesterday's date
    api = MockOhmeAPI()
    before = datetime.datetime(2026, 8, 22, 23, 0, 0).astimezone()
    api.update_energy_today(7200, before)
    api.update_energy_today(7200, datetime.datetime(2026, 8, 22, 23, 2, 0).astimezone())
    assert api.energy_today > 0, "Expected energy to accumulate before the stall"

    after = datetime.datetime(2026, 8, 23, 0, 30, 0).astimezone()
    energy = api.update_energy_today(7200, after)

    assert energy == 0.0, f"Expected the new day to start at zero, got {energy}"
    assert api.energy_today_date == after.date(), f"Expected the date to roll to {after.date()}, got {api.energy_today_date}"
    assert any("not counting that gap" in msg for msg in api.log_messages), f"Expected the gap to still be skipped, got {api.log_messages}"

    # The stalled interval itself is not counted - we have no evidence the charger ran through it
    energy = api.update_energy_today(7200, after + datetime.timedelta(seconds=120))
    assert abs(energy - 7200 * (120 / 3600.0) / 1000.0) < 1e-6, f"Expected only the post-stall interval, got {energy}"

    print("PASS: the day rolled over across a long gap")
    return 0


def _test_ohme_energy_today_restore(my_predbat=None):
    """Test energy_today picks up today's total again after a restart"""
    print("**** Running test_ohme_energy_today_restore ****")

    api = MockOhmeAPI()
    now = datetime.datetime(2026, 8, 22, 18, 0, 0).astimezone()
    api.previous_values[(ENERGY_TODAY_ENTITY, "energy_date")] = now.date().isoformat()
    api.previous_values[(ENERGY_TODAY_ENTITY, None)] = "12.5"

    api.update_energy_today(7200, now)
    assert abs(api.energy_today - 12.5) < 1e-6, f"Expected 12.5 kWh restored, got {api.energy_today}"

    # And carries on from there
    energy = api.update_energy_today(7200, now + datetime.timedelta(seconds=120))
    assert abs(energy - (12.5 + 0.24)) < 1e-6, f"Expected 12.74 kWh, got {energy}"

    print(f"PASS: energy_today restored 12.5 kWh and continued to {energy} kWh")
    return 0


def _test_ohme_energy_today_restore_stale(my_predbat=None):
    """Test energy_today ignores a total published on an earlier day"""
    print("**** Running test_ohme_energy_today_restore_stale ****")

    api = MockOhmeAPI()
    now = datetime.datetime(2026, 8, 22, 6, 0, 0).astimezone()
    api.previous_values[(ENERGY_TODAY_ENTITY, "energy_date")] = "2026-08-21"
    api.previous_values[(ENERGY_TODAY_ENTITY, None)] = "30.0"

    api.update_energy_today(0, now)
    assert api.energy_today == 0.0, f"Expected yesterday's total to be ignored, got {api.energy_today}"

    print("PASS: energy_today ignored a stale total from an earlier day")
    return 0


def _test_ohme_energy_today_published(my_predbat=None):
    """Test publish_data publishes energy_today with the attributes Home Assistant needs"""
    print("**** Running test_ohme_energy_today_published ****")

    api = MockOhmeAPI()
    api.client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200, "amp": 32, "volt": 230},
        "appliedRule": {"targetPercent": 80, "targetTime": 25200},
        "batterySoc": {"wh": 15000, "percent": 75},
        "allSessionSlots": [],
    }
    api.client._next_session = {"targetPercent": 80, "targetTime": 25200}
    api.client._last_rule = {"targetPercent": 80}
    api.client._cars = [{"name": "Tesla Model 3"}]

    run_async(api.publish_data())

    assert ENERGY_TODAY_ENTITY in api.dashboard_items, f"Expected {ENERGY_TODAY_ENTITY} to be published, got {list(api.dashboard_items)}"
    item = api.dashboard_items[ENERGY_TODAY_ENTITY]
    assert item["attributes"]["unit_of_measurement"] == "kWh", f"Expected kWh, got {item['attributes']}"
    assert item["attributes"]["device_class"] == "energy", f"Expected device_class energy, got {item['attributes']}"
    # Compared against the accumulator's own date rather than a fresh now(), which would make the
    # test straddle midnight and fail on a correct publish. The date itself is covered by the
    # rollover tests
    assert item["attributes"]["energy_date"] == api.energy_today_date.isoformat(), f"Expected the published date to match the accumulator, got {item['attributes']}"

    # First publish has no prior reading to integrate over, so it starts at zero
    assert item["state"] == 0.0, f"Expected 0.0 kWh on the first publish, got {item['state']}"

    print("PASS: publish_data published energy_today correctly")
    return 0


def _ohme_api_with_octopus(tariff_code=None, devices=None):
    """Build a MockOhmeAPI with an Octopus component reporting the given tariff code and Intelligent devices"""
    api = MockOhmeAPI()
    if tariff_code is not None:
        api.base.components.components["octopus"] = MockOctopusComponent(tariff_code, devices)
    return api


IOG_TARIFF = "E-1R-INTELLI-VAR-22-10-14-A"
# Octopus Intelligent devices as OctopusAPI.async_get_intelligent_devices() records them
IOG_DEVICE_OHME = {"deviceType": "CHARGE_POINTS", "status": "LIVE", "provider": "Ohme", "model": "Home Pro", "is_charger": True, "suspended": False}
IOG_DEVICE_CAR = {"deviceType": "ELECTRIC_VEHICLES", "status": "LIVE", "provider": "BMW", "model": "i4", "is_charger": False, "suspended": False}
IOG_DEVICE_OTHER_CHARGER = {"deviceType": "CHARGE_POINTS", "status": "LIVE", "provider": "myenergi", "model": "Zappi", "is_charger": True, "suspended": False}
OCTOPUS_DISPATCH_ENTITY = "binary_sensor.predbat_octopus_test_intelligent_dispatch"


def _test_ohme_iog_device_decides(my_predbat=None):
    """Test auto-detection goes by the device Octopus Intelligent drives, not the tariff alone (#5402)"""
    print("**** Running test_ohme_iog_device_decides ****")

    def detect(devices, flag=None, tariff=IOG_TARIFF):
        """Auto-detect against the given Octopus devices, returning (wanted, octopus_other_device)"""
        api = _ohme_api_with_octopus(tariff, devices)
        api.ohme_automatic = True
        api.ohme_automatic_octopus_intelligent = flag
        return api.octopus_intelligent_wanted(), api.octopus_other_device

    # The Components page used to save the setting as text, and "false" must not read as on
    for text, wanted in (("false", False), ("False", False), ("true", True), (False, False), (True, True)):
        api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_OHME})
        with patch.object(MockOhmeAPI, "http_session", None, create=True):
            api.initialize("test@example.com", "test_password", ohme_automatic=True, ohme_automatic_octopus_intelligent=text)
        assert api.octopus_intelligent_wanted() is wanted, f"Expected {text!r} to read as {wanted}"

    # Octopus drives the Ohme: Octopus's own dispatch sensor has the slots, ready time and charge limit, so
    # they are left with the Octopus component as for any other device - Ohme's session slots are only a
    # relayed copy of the same dispatches, with no source to tell a boost from a dispatch
    assert detect({"dev1": IOG_DEVICE_OHME}) == (False, True), "Expected the slots left to Octopus when the Intelligent device is the Ohme"
    assert detect({"dev1": dict(IOG_DEVICE_OHME, provider="OHME ")}) == (False, True), "Expected the slots left to Octopus whatever the provider's case and padding"
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": dict(IOG_DEVICE_OHME, provider="OHME ")})
    api.ohme_automatic = True
    api.octopus_intelligent_wanted()
    assert api.octopus_drives_ohme is True, "Expected the Ohme recognised as the device Octopus drives, ignoring case and padding"

    # Octopus drives the car: the Ohme is only the socket, and the slots stay with Octopus
    assert detect({"dev1": IOG_DEVICE_CAR}) == (False, True), "Expected the slots left to Octopus when the Intelligent device is the car"
    # Likewise a charger of another make
    assert detect({"dev1": IOG_DEVICE_OTHER_CHARGER}) == (False, True), "Expected the slots left to Octopus for another make of charger"
    # Both registered: Octopus wires each its own dispatch sensor
    assert detect({"dev1": IOG_DEVICE_CAR, "dev2": IOG_DEVICE_OHME}) == (False, True), "Expected the slots left to Octopus when the Ohme is among the live devices"

    # A suspended device is not being scheduled by Octopus. A suspended car beside a live Ohme changes nothing...
    assert detect({"dev1": dict(IOG_DEVICE_CAR, suspended=True), "dev2": IOG_DEVICE_OHME}) == (False, True), "Expected a suspended car to be ignored"
    # ...a suspended Ohme beside a live car leaves the car as the device
    assert detect({"dev1": IOG_DEVICE_CAR, "dev2": dict(IOG_DEVICE_OHME, suspended=True)}) == (False, True), "Expected a suspended Ohme not to claim the slots"
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR, "dev2": dict(IOG_DEVICE_OHME, suspended=True)})
    api.ohme_automatic = True
    api.octopus_intelligent_wanted()
    assert api.octopus_drives_ohme is False, "Expected a suspended Ohme not taken as the device Octopus drives"
    # ...and with everything suspended there are no dispatches at all: not Intelligent slots, and not Octopus's to supply either
    assert detect({"dev1": dict(IOG_DEVICE_OHME, suspended=True)}) == (False, False), "Expected no Intelligent slots while the Ohme is suspended"
    assert detect({"dev1": dict(IOG_DEVICE_CAR, suspended=True)}) == (False, False), "Expected no Intelligent slots while the car is suspended"

    # An Intelligent tariff with no device at all: the deliberate fallback, Ohme keeps the slots as before
    assert detect({}) == (True, False), "Expected the Ohme slots when Octopus has no Intelligent device to wire"

    # The explicit flag still wins either way, whatever the device
    assert detect({"dev1": IOG_DEVICE_CAR}, flag=True) == (True, False), "Expected an explicit true to beat the device check"
    assert detect({"dev1": IOG_DEVICE_OHME}, flag=False) == (False, False), "Expected an explicit false to beat the device check"

    # And off an Intelligent tariff the devices are not consulted
    assert detect({"dev1": IOG_DEVICE_CAR}, tariff="E-1R-COSY-22-12-08-A") == (False, False), "Expected no Intelligent slots off an Intelligent tariff"

    print("PASS: the Intelligent device decided whose slots are used")
    return 0


def _test_ohme_run_iog_device_is_car(my_predbat=None):
    """Test nothing of Ohme's is the car plan while Octopus Intelligent drives the car (#5402)"""
    print("**** Running test_ohme_run_iog_device_is_car ****")

    # The usual order: the Octopus component runs first and has wired the car's own dispatch entity
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    assert _ohme_run_poll(api, first=True) == [False], "Expected the Ohme slots not labelled as the plan"
    assert api.slot_mode is None and api.base.car_slot_owner is None, f"Expected no Ohme slot wiring and no claim, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's wiring untouched, got {api.args}"
    # The Ohme is still registered as the charger: it is where the power is measured
    assert api.args.get("car_charging_planned") == ["binary_sensor.predbat_ohme_connected"], f"Expected the charger registered, got {api.args}"
    assert api.args.get("car_charging_energy") == [ENERGY_TODAY_ENTITY], f"Expected the charge energy wired, got {api.args}"
    assert any("driving another device" in msg for msg in api.log_messages), f"Expected the reason logged, got {api.log_messages}"
    assert _ohme_run_poll(api, seconds=120) == [False] and api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    # Even with the car slots not wired by anyone, Ohme's own schedule does not stand in: Octopus
    # schedules this charge through the car, so Ohme's session says nothing about it
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected the Ohme slots not labelled as the plan"
    assert api.slot_mode is None and "octopus_intelligent_slot" not in api.args, f"Expected the car slots left for Octopus, got {api.slot_mode} {api.args}"

    # ohme_control stays off: Octopus is scheduling the charge, through the car
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    api.ohme_control = True
    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is False, "Expected control to stand down while Octopus drives the car"
    assert any("Octopus already schedules" in msg for msg in api.log_messages), f"Expected a warning, got {api.log_messages}"

    print("PASS: the car slots were left to Octopus")
    return 0


def _test_ohme_run_iog_device_is_ohme(my_predbat=None):
    """Test the car slots, ready time and charge limit are left to Octopus while Octopus Intelligent drives the Ohme"""
    print("**** Running test_ohme_run_iog_device_is_ohme ****")

    # The Octopus component runs first and has wired its own dispatch sensor for the Ohme
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_OHME})
    api.ohme_automatic = True
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    api.args["octopus_ready_time"] = "select.predbat_octopus_test_intelligent_target_time"
    api.args["octopus_charge_limit"] = "number.predbat_octopus_test_intelligent_target_soc"
    assert _ohme_run_poll(api, first=True) == [False], "Expected the Ohme slots not labelled as the plan"
    assert api.slot_mode is None and api.base.car_slot_owner is None, f"Expected no Ohme slot wiring and no claim, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor untouched, got {api.args}"
    assert "octopus_intelligent_planned_slot" not in api.args, f"Expected no planned slot wiring, got {api.args}"
    assert api.args["octopus_ready_time"] == "select.predbat_octopus_test_intelligent_target_time", f"Expected Octopus's ready time untouched, got {api.args}"
    assert api.args["octopus_charge_limit"] == "number.predbat_octopus_test_intelligent_target_soc", f"Expected Octopus's charge limit untouched, got {api.args}"
    # The Ohme is still the charger: its power, energy and car data are used
    assert api.args.get("car_charging_now") == [POWER_WATTS_ENTITY], f"Expected the charger power wired as car_charging_now, got {api.args}"
    assert api.args.get("car_charging_energy") == [ENERGY_TODAY_ENTITY], f"Expected the charge energy wired, got {api.args}"
    assert any("drives this Ohme" in msg for msg in api.log_messages), f"Expected the reason logged, got {api.log_messages}"
    assert _ohme_run_poll(api, seconds=120) == [False] and api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    # ohme_control stays off, even with the charger set to follow the car: Octopus drives this very charger
    for follows in (False, True):
        api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_OHME})
        api.ohme_automatic = True
        api.ohme_control = True
        api.args["octopus_intelligent_charger_follows_car"] = follows
        _ohme_run_poll(api, first=True)
        assert api.charger_control_active is False, f"Expected control to stand down while Octopus drives the Ohme (follows car {follows})"

    print("PASS: the Ohme left Octopus to supply the car slots, ready time and charge limit")
    return 0


def _test_ohme_run_iog_device_changes(my_predbat=None):
    """Test the Intelligent device being found, swapped or suspended under a running Predbat is followed"""
    print("**** Running test_ohme_run_iog_device_changes ****")

    # Started before Octopus had any device: the fallback, Ohme claims the slots
    api = _ohme_api_with_octopus(IOG_TARIFF, {})
    api.ohme_automatic = True
    octopus = api.base.components.components["octopus"]
    assert _ohme_run_poll(api, first=True) == [False], "Expected plain dispatches on Intelligent"
    assert api.slot_mode == "octopus_intelligent" and api.base.car_slot_owner == "ohme", f"Expected Ohme to claim the slots, got {api.slot_mode} owner {api.base.car_slot_owner}"

    # The device turns out to be the car: the claim is given up and Ohme's wiring cleared, so the
    # Octopus component can wire the car's dispatches (it re-wires when the owner changes)
    octopus.intelligent_devices = {"dev1": IOG_DEVICE_CAR}
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected the Ohme slots not labelled as the plan"
    assert api.slot_mode is None and api.base.car_slot_owner is None, f"Expected the claim released, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == [], f"Expected Ohme's wiring cleared, got {api.args}"

    # Octopus wires its own entity; a gap in its data then changes nothing
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    saved_tariffs = octopus.tariffs
    octopus.tariffs = {}
    assert _ohme_run_poll(api, seconds=240) == [False], "Expected nothing to move over a gap"
    assert api.slot_mode is None and api.octopus_other_device is True, f"Expected the car still known as the device, got {api.slot_mode} {api.octopus_other_device}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's wiring untouched, got {api.args}"
    octopus.tariffs = saved_tariffs

    # The customer links the Ohme to Octopus instead of the car: Octopus drives the Ohme, and its own
    # sensor goes on supplying the car slots, ready time and charge limit
    octopus.intelligent_devices = {"dev2": IOG_DEVICE_OHME}
    assert _ohme_run_poll(api, seconds=360) == [False], "Expected the Ohme slots not labelled as the plan"
    assert api.slot_mode is None and api.base.car_slot_owner is None, f"Expected no Ohme slot wiring and no claim, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.octopus_drives_ohme is True, "Expected the Ohme known as the device Octopus drives"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor kept, got {api.args}"
    assert not api.args.get("octopus_intelligent_planned_slot"), f"Expected no planned slot wiring, got {api.args}"

    # Smart charging suspended on it: no dispatches from anyone, so the Ohme schedule is the plan at the
    # tariff rate. With no active device left the Octopus component clears the wiring it made, as
    # OctopusAPI.automatic_config() does, and the Ohme schedule takes its place
    octopus.intelligent_devices = {"dev2": dict(IOG_DEVICE_OHME, suspended=True)}
    api.args["octopus_intelligent_slot"] = []
    assert _ohme_run_poll(api, seconds=480) == [True], "Expected the charger schedule while smart charging is suspended"
    assert api.slot_mode == "charger_schedule" and api.base.car_slot_owner is None, f"Expected charger schedule mode unclaimed, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.args["octopus_intelligent_slot"] == "binary_sensor.predbat_ohme_slot_active", f"Expected the Ohme schedule wired as the plan, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [], f"Expected no separate planned sensor on the charger schedule, got {api.args}"

    print("PASS: a change of Intelligent device was followed")
    return 0


def _test_ohme_follows_car_switch(my_predbat=None):
    """Test octopus_intelligent_charger_follows_car lets ohme_control run while Octopus drives the car, and back"""
    print("**** Running test_ohme_follows_car_switch ****")

    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    api.ohme_control = True
    _ohme_run_poll(api, first=True)
    assert api.octopus_other_device is True and api.charger_control_active is False, "Expected control off while Octopus drives the car"

    # Switched on at runtime: picked up on the next poll, without any change of device
    api.args["octopus_intelligent_charger_follows_car"] = True
    _ohme_run_poll(api, seconds=120)
    assert api.charger_control_active is True, f"Expected control on to follow the car, got {api.log_messages}"
    assert any("Predbat now drives the charger" in msg for msg in api.log_messages), api.log_messages
    assert not any("Octopus Intelligent is" in msg for msg in api.log_messages), f"Expected no tariff change logged, got {api.log_messages}"
    assert api.slot_mode is None, f"Expected the car slots left to the Octopus component, got {api.slot_mode}"

    # And off again: control stands down, and a charger Predbat holds is handed back
    api.charger_control_state = {api.charger_control_chargers()[0][0]: False}
    released = []

    async def mock_resume():
        """Record the resume"""
        released.append("resume")

    async def mock_max_charge(state=True):
        """Record the max charge change"""
        released.append(("max_charge", state))

    api.client.async_resume_charge = mock_resume
    api.client.async_max_charge = mock_max_charge
    api.args["octopus_intelligent_charger_follows_car"] = False
    _ohme_run_poll(api, seconds=240)
    assert api.charger_control_active is False and not api.charger_control_state, f"Expected control off and the charger released, got {api.charger_control_state}"
    assert released == ["resume", ("max_charge", False)], f"Expected a normal release (resume first) when Octopus drives the car, got {released}"

    # Octopus Intelligent charging off in Predbat: Predbat plans the car itself, so it drives the charger
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    api.ohme_control = True
    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is False, "Expected control off while Octopus drives the car"
    api.args["octopus_intelligent_charging"] = False
    _ohme_run_poll(api, seconds=120)
    assert api.charger_control_active is True, f"Expected control on with Intelligent charging off, got {api.log_messages}"

    # Away from Octopus Intelligent the switch changes nothing, and says nothing about Octopus
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_control = True
    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is True, "Expected control on away from Octopus Intelligent"
    del api.log_messages[:]
    api.args["octopus_intelligent_charger_follows_car"] = True
    _ohme_run_poll(api, seconds=120)
    assert api.charger_control_active is True and api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    # Without ohme_control: true the switch alone does not turn control on
    api = _ohme_api_with_octopus(IOG_TARIFF, {"dev1": IOG_DEVICE_CAR})
    api.ohme_automatic = True
    api.args["octopus_intelligent_charger_follows_car"] = True
    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is False, "Expected the switch alone not to turn control on"

    print("PASS: the follows-car switch was followed")
    return 0


def _test_ohme_iog_flag_forces_on(my_predbat=None):
    """Test an explicit flag turns Intelligent on even with no Octopus component"""
    print("**** Running test_ohme_iog_flag_forces_on ****")

    # The case that matters: no Predbat Octopus component to detect from, so the user says so
    api = MockOhmeAPI()
    api.ohme_automatic_octopus_intelligent = True
    assert api.octopus_intelligent_wanted() is True, "Expected the explicit flag to force Intelligent on"

    # And it still wins when ohme_automatic is off, preserving existing configurations
    api = MockOhmeAPI()
    api.ohme_automatic = False
    api.ohme_automatic_octopus_intelligent = True
    assert api.octopus_intelligent_wanted() is True, "Expected the flag to work without ohme_automatic"

    print("PASS: explicit flag forced Intelligent on")
    return 0


def _test_ohme_iog_flag_forces_off(my_predbat=None):
    """Test an explicit False beats auto-detection"""
    print("**** Running test_ohme_iog_flag_forces_off ****")

    # Detection would say yes, but the user wants the slots straight from Octopus
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    api.ohme_automatic_octopus_intelligent = False
    assert api.octopus_intelligent_wanted() is False, "Expected an explicit False to beat detection"

    print("PASS: explicit False beat auto-detection")
    return 0


def _test_ohme_iog_autodetected_from_octopus(my_predbat=None):
    """Test Intelligent is auto-detected from the Octopus component's tariff code"""
    print("**** Running test_ohme_iog_autodetected_from_octopus ****")

    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    assert api.octopus_intelligent_wanted() is True, "Expected an INTELLI tariff to be detected"

    # A non-Intelligent tariff must not trigger it
    api = _ohme_api_with_octopus("E-1R-AGILE-24-10-01-A")
    api.ohme_automatic = True
    assert api.octopus_intelligent_wanted() is False, "Expected Agile not to be detected as Intelligent"

    # Neither must a missing Octopus component
    api = MockOhmeAPI()
    api.ohme_automatic = True
    assert api.octopus_intelligent_wanted() is False, "Expected no detection without an Octopus component"

    print("PASS: Intelligent auto-detected from the Octopus tariff code")
    return 0


def _test_ohme_iog_autodetect_needs_ohme_automatic(my_predbat=None):
    """Test auto-detection stays off for users who asked Predbat for nothing"""
    print("**** Running test_ohme_iog_autodetect_needs_ohme_automatic ****")

    # An existing user with neither flag set must keep getting no automatic wiring at all,
    # even though the tariff is Intelligent and we could detect it
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = False
    assert api.octopus_intelligent_wanted() is False, "Expected no auto-detection without ohme_automatic"

    print("PASS: auto-detection stayed off without ohme_automatic")
    return 0


def _test_ohme_iog_claims_car_slots(my_predbat=None):
    """Test the Intelligent wiring claims the car slots so Octopus stops re-wiring them"""
    print("**** Running test_ohme_iog_claims_car_slots ****")

    api = MockOhmeAPI()
    assert api.base.car_slot_owner is None, "Expected no owner before configuring"

    run_async(api.automatic_config_octopus_intelligent())

    assert api.base.car_slot_owner == "ohme", f"Expected ohme to own the car slots, got {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == "binary_sensor.predbat_ohme_slot_active", f"Expected slot entity, got {api.args.get('octopus_intelligent_slot')}"
    assert api.args.get("octopus_ready_time") == "select.predbat_ohme_target_time", f"Expected ready time entity, got {api.args.get('octopus_ready_time')}"
    assert api.args.get("octopus_charge_limit") == "number.predbat_ohme_target_percent", f"Expected charge limit entity, got {api.args.get('octopus_charge_limit')}"

    # Car registration is a separate concern and must not have happened here
    assert api.args.get("car_charging_energy") is None, f"Expected no car registration, got {api.args.get('car_charging_energy')}"

    print("PASS: Intelligent wiring claimed the car slots")
    return 0


def _test_ohme_octopus_dispatch_sensor_rules(my_predbat=None):
    """Test which octopus_intelligent_slot settings count as Octopus's own record of the dispatches (#5413)"""
    print("**** Running test_ohme_octopus_dispatch_sensor_rules ****")

    bcd_entity = "binary_sensor.octopus_energy_a_12345678_intelligent_dispatching"
    cases = [
        (None, None, "nothing set"),
        ([], None, "an empty list"),
        ("re:(binary_sensor.octopus_energy([0-9a-z_]+|)_intelligent_dispatching)", None, "an unmatched regex"),
        ("binary_sensor.predbat_ohme_slot_active", None, "our own slot sensor"),
        (["binary_sensor.predbat_ohme_slot_active"], None, "our own slot sensor in a list"),
        ("binary_sensor.ohme_slot_active", None, "the Ohme integration's slot sensor"),
        (bcd_entity, bcd_entity, "the Octopus Energy integration's sensor"),
        ([OCTOPUS_DISPATCH_ENTITY], OCTOPUS_DISPATCH_ENTITY, "the Octopus component's sensor in a list"),
        ([OCTOPUS_DISPATCH_ENTITY, "binary_sensor.second_car"], OCTOPUS_DISPATCH_ENTITY, "the first car of several"),
    ]
    for value, expected, name in cases:
        api = MockOhmeAPI()
        api.args["octopus_intelligent_slot"] = value
        result = api.octopus_dispatch_sensor()
        assert result == expected, f"With {name} expected {expected}, got {result}"

    print("PASS: only a sensor of Octopus's counted as the record of the dispatches")
    return 0


def _test_ohme_iog_planned_slots_beside_octopus(my_predbat=None):
    """Test the Intelligent wiring leaves Octopus's dispatch sensor in place and takes only the planned slots (#5413)"""
    print("**** Running test_ohme_iog_planned_slots_beside_octopus ****")

    api = MockOhmeAPI()
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    api.args["octopus_ready_time"] = ["select.predbat_octopus_test_intelligent_target_time"]
    api.args["octopus_charge_limit"] = ["number.predbat_octopus_test_intelligent_target_soc"]
    api.slot_source = api.octopus_dispatch_sensor()

    run_async(api.automatic_config_octopus_intelligent())

    assert api.base.car_slot_owner == "ohme", f"Expected ohme to claim the ready time and charge limit, got {api.base.car_slot_owner}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor left as the completed record, got {api.args['octopus_intelligent_slot']}"
    assert api.args["octopus_intelligent_planned_slot"] == ["binary_sensor.predbat_ohme_slot_active"], f"Expected the planned slots from Ohme, got {api.args.get('octopus_intelligent_planned_slot')}"
    assert api.args["octopus_ready_time"] == "select.predbat_ohme_target_time", f"Expected the Ohme ready time, got {api.args['octopus_ready_time']}"
    assert api.args["octopus_charge_limit"] == "number.predbat_ohme_target_percent", f"Expected the Ohme charge limit, got {api.args['octopus_charge_limit']}"

    # With no Octopus sensor to read beside, Ohme supplies everything and no planned sensor is left set
    api.slot_source = None
    run_async(api.automatic_config_octopus_intelligent())
    assert api.args["octopus_intelligent_slot"] == "binary_sensor.predbat_ohme_slot_active", f"Expected the Ohme slot sensor, got {api.args['octopus_intelligent_slot']}"
    assert api.args["octopus_intelligent_planned_slot"] == [], f"Expected no separate planned sensor, got {api.args['octopus_intelligent_planned_slot']}"

    print("PASS: the planned slots were taken beside Octopus's dispatch sensor")
    return 0


def _test_ohme_run_iog_dispatch_sensor_followed(my_predbat=None):
    """Test the wiring follows the Octopus component wiring and clearing its dispatch sensor under a running Predbat (#5413)"""
    print("**** Running test_ohme_run_iog_dispatch_sensor_followed ****")

    ohme_entity = "binary_sensor.predbat_ohme_slot_active"

    # Octopus has already wired its sensor for the Ohme by the time the Ohme component first runs
    api = _ohme_api_with_octopus(IOG_TARIFF, {})
    api.ohme_automatic = True
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    assert _ohme_run_poll(api, first=True) == [False], "Expected plain dispatches on Intelligent"
    assert api.slot_mode == "octopus_intelligent" and api.slot_source == OCTOPUS_DISPATCH_ENTITY, f"Expected the Octopus sensor found, got {api.slot_mode} {api.slot_source}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor kept, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [ohme_entity], f"Expected the planned slots from Ohme, got {api.args}"
    assert any("completed dispatches from {}".format(OCTOPUS_DISPATCH_ENTITY) in msg for msg in api.log_messages), f"Expected the split to be logged, got {api.log_messages}"

    # Nothing moving is not re-wired or logged again
    api.args["octopus_ready_time"] = "select.changed_by_hand"
    _ohme_run_poll(api, seconds=120)
    assert api.args["octopus_ready_time"] == "select.changed_by_hand", f"Expected no re-wire with nothing changed, got {api.args}"
    assert not any("completed dispatches from" in msg for msg in api.log_messages), f"Expected nothing logged with nothing changed, got {api.log_messages}"

    # Octopus clears its sensor: Ohme's slots are all there is, so they supply the completed ones too
    api.args["octopus_intelligent_slot"] = []
    _ohme_run_poll(api, seconds=240)
    assert api.slot_mode == "octopus_intelligent" and api.slot_source is None, f"Expected Intelligent mode with no Octopus sensor, got {api.slot_mode} {api.slot_source}"
    assert api.args["octopus_intelligent_slot"] == ohme_entity, f"Expected the Ohme slot sensor, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [], f"Expected no separate planned sensor, got {api.args}"
    assert any("only kept until the car is unplugged" in msg for msg in api.log_messages), f"Expected the fallback to be logged, got {api.log_messages}"

    # And wires it again: back to Octopus for the completed dispatches
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    _ohme_run_poll(api, seconds=360)
    assert api.slot_source == OCTOPUS_DISPATCH_ENTITY, f"Expected the Octopus sensor found again, got {api.slot_source}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor kept, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [ohme_entity], f"Expected the planned slots from Ohme, got {api.args}"

    # ohme_control stays ignored throughout: Octopus schedules the charge whichever sensor is read
    api = _ohme_api_with_octopus(IOG_TARIFF, {})
    api.ohme_automatic = True
    api.ohme_control = True
    api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is False, "Expected Predbat-led control ignored on Intelligent with the completed dispatches from Octopus"

    print("PASS: the Octopus dispatch sensor coming and going was followed")
    return 0


def _test_ohme_run_leaving_intelligent_clears_planned(my_predbat=None):
    """Test leaving Intelligent takes the planned slot wiring back off Ohme, and the spent Octopus sensor with it (#5413)"""
    print("**** Running test_ohme_run_leaving_intelligent_clears_planned ****")

    ohme_entity = "binary_sensor.predbat_ohme_slot_active"

    def start(control=False):
        """An Ohme on Intelligent, reading its completed dispatches from the Octopus sensor"""
        api = _ohme_api_with_octopus(IOG_TARIFF, {})
        api.ohme_automatic = True
        api.ohme_control = control
        api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY]
        _ohme_run_poll(api, first=True)
        assert api.args["octopus_intelligent_planned_slot"] == [ohme_entity], f"Expected the planned slots from Ohme, got {api.args}"
        return api

    # Off the Intelligent tariff: the Octopus sensor has no more dispatches, so Ohme's schedule is the plan
    api = start()
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    assert _ohme_run_poll(api, seconds=120) == [True], "Expected the charger schedule once off Intelligent"
    assert api.slot_mode == "charger_schedule" and api.base.car_slot_owner is None, f"Expected charger schedule mode unclaimed, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.args["octopus_intelligent_slot"] == ohme_entity, f"Expected the Ohme schedule wired as the plan, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [], f"Expected the planned sensor cleared, got {api.args}"

    # With Predbat-led control taking over, nothing of Ohme's or Octopus's is left as the car plan
    api = start(control=True)
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    _ohme_run_poll(api, seconds=120)
    assert api.charger_control_active is True and api.slot_mode is None, f"Expected Predbat-led control with no slot wiring, got {api.charger_control_active} {api.slot_mode}"
    for arg in ("octopus_intelligent_slot", "octopus_intelligent_planned_slot", "octopus_ready_time", "octopus_charge_limit"):
        assert api.args[arg] == [], f"Expected {arg} cleared for Predbat-led control, got {api.args[arg]}"

    # The device turns out to be the car: Octopus's sensor is about to carry the car's dispatches and is left
    api = start()
    api.base.components.components["octopus"].intelligent_devices = {"dev2": IOG_DEVICE_CAR}
    _ohme_run_poll(api, seconds=120)
    assert api.slot_mode is None and api.octopus_other_device is True, f"Expected the slots left to Octopus, got {api.slot_mode} {api.octopus_other_device}"
    assert api.args["octopus_intelligent_slot"] == [OCTOPUS_DISPATCH_ENTITY], f"Expected Octopus's sensor left, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [] and api.args["octopus_ready_time"] == [], f"Expected the Ohme planned wiring cleared, got {api.args}"

    # A ready time the user has since pointed elsewhere is not ours to clear
    api = start()
    api.args["octopus_ready_time"] = "select.set_by_hand"
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    api.ohme_automatic_octopus_intelligent = False
    api.args["octopus_intelligent_slot"] = ["binary_sensor.another_charger"]
    _ohme_run_poll(api, seconds=120)
    assert api.args["octopus_ready_time"] == "select.set_by_hand", f"Expected the hand-set ready time left, got {api.args}"
    assert api.args["octopus_intelligent_slot"] == ["binary_sensor.another_charger"], f"Expected another sensor's wiring left, got {api.args}"

    # Two Intelligent devices on the account, so Octopus has wired a sensor for each car. The whole
    # list is spent once the tariff has gone, not only the one sensor the completed dispatches came from
    second_entity = "binary_sensor.predbat_octopus_test2_intelligent_dispatch"

    def start_two_cars(control=False):
        """An Ohme on Intelligent beside a second Intelligent device, each with a dispatch sensor of Octopus's"""
        api = _ohme_api_with_octopus(IOG_TARIFF, {})
        api.ohme_automatic = True
        api.ohme_control = control
        api.args["octopus_intelligent_slot"] = [OCTOPUS_DISPATCH_ENTITY, second_entity]
        _ohme_run_poll(api, first=True)
        assert api.slot_source == OCTOPUS_DISPATCH_ENTITY, f"Expected the first Octopus sensor found, got {api.slot_source}"
        assert api.args["octopus_intelligent_planned_slot"] == [ohme_entity], f"Expected the planned slots from Ohme, got {api.args}"
        return api

    api = start_two_cars()
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    assert _ohme_run_poll(api, seconds=120) == [True], "Expected the charger schedule once off Intelligent with two cars wired"
    assert api.slot_mode == "charger_schedule" and api.charger_slots_blocked is None, f"Expected charger schedule mode, got {api.slot_mode} blocked {api.charger_slots_blocked}"
    assert api.args["octopus_intelligent_slot"] == ohme_entity, f"Expected the Ohme schedule wired as the plan, got {api.args}"
    assert api.args["octopus_intelligent_planned_slot"] == [], f"Expected the planned sensor cleared, got {api.args}"

    api = start_two_cars(control=True)
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    _ohme_run_poll(api, seconds=120)
    assert api.charger_control_active is True and api.slot_mode is None, f"Expected Predbat-led control with no slot wiring, got {api.charger_control_active} {api.slot_mode}"
    for arg in ("octopus_intelligent_slot", "octopus_intelligent_planned_slot", "octopus_ready_time", "octopus_charge_limit"):
        assert api.args[arg] == [], f"Expected {arg} cleared for Predbat-led control with two cars wired, got {api.args[arg]}"

    # A list the completed dispatches were never read from is somebody else's wiring, and is left
    api = start_two_cars()
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    other_list = ["binary_sensor.another_charger", "binary_sensor.another_charger_2"]
    api.args["octopus_intelligent_slot"] = list(other_list)
    _ohme_run_poll(api, seconds=120)
    assert api.slot_mode is None, f"Expected the slots left to the other wiring, got {api.slot_mode}"
    assert api.args["octopus_intelligent_slot"] == other_list, f"Expected another list's wiring left, got {api.args}"

    print("PASS: leaving Intelligent cleared the planned slot wiring")
    return 0


def _test_ohme_charger_slots_wanted_rules(my_predbat=None):
    """Test when Ohme's own schedule is used as Predbat's car charging plan (#5399)"""
    print("**** Running test_ohme_charger_slots_wanted_rules ****")

    # The case in the issue: car registered, not Intelligent, Predbat not controlling the charger
    api = MockOhmeAPI()
    api.ohme_automatic = True
    assert api.charger_slots_wanted(False) is True, "Expected Ohme's schedule to be the plan when nothing else schedules the car"

    # Nothing is wired for a user who has not asked for automatic setup
    api = MockOhmeAPI()
    api.ohme_automatic = False
    assert api.charger_slots_wanted(False) is False, "Expected no wiring without ohme_automatic"

    # On Intelligent the slots are dispatches, wired by automatic_config_octopus_intelligent()
    api = MockOhmeAPI()
    api.ohme_automatic = True
    assert api.charger_slots_wanted(True) is False, "Expected the Intelligent wiring to be used instead"

    # Predbat driving the charger plans the charge itself
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_control = True
    api.enable_control(False)
    assert api.charger_control_active is True, "Expected control to enable"
    assert api.charger_slots_wanted(False) is False, "Expected Predbat's own plan while it controls the charger"

    # Car slots already wired to something else are left alone, single entity or list of one
    for existing in ["binary_sensor.octopus_energy_intelligent_dispatching", ["binary_sensor.octopus_energy_intelligent_dispatching"]]:
        api = MockOhmeAPI()
        api.ohme_automatic = True
        api.args["octopus_intelligent_slot"] = existing
        assert api.charger_slots_wanted(False) is False, f"Expected {existing} to be left alone"
        assert any("Leaving octopus_intelligent_slot" in msg for msg in api.log_messages), f"Expected a log line, got {api.log_messages}"

    # An unmatched regex default is not a real entity, and our own entity is no reason to stand down
    for existing in ["re:(binary_sensor.octopus_energy_([0-9a-z_]+)_intelligent_dispatching)", "binary_sensor.predbat_ohme_slot_active"]:
        api = MockOhmeAPI()
        api.ohme_automatic = True
        api.args["octopus_intelligent_slot"] = existing
        assert api.charger_slots_wanted(False) is True, f"Expected {existing} not to block the wiring"

    print("PASS: charger schedule rules held")
    return 0


def _test_ohme_charger_slots_wiring(my_predbat=None):
    """Test the charger schedule wiring points the car slot args at Ohme and claims them"""
    print("**** Running test_ohme_charger_slots_wiring ****")

    api = MockOhmeAPI()
    run_async(api.automatic_config_charger_slots())

    # Not claimed: an Intelligent device the Octopus component finds later must still be able to take
    # the car slots, or that car's dispatches would never earn their cheap rate
    assert api.base.car_slot_owner is None, f"Expected the car slots left unclaimed, got {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == "binary_sensor.predbat_ohme_slot_active", f"Expected slot entity, got {api.args.get('octopus_intelligent_slot')}"
    assert api.args.get("octopus_ready_time") == "select.predbat_ohme_target_time", f"Expected ready time entity, got {api.args.get('octopus_ready_time')}"
    assert api.args.get("octopus_charge_limit") == "number.predbat_ohme_target_percent", f"Expected charge limit entity, got {api.args.get('octopus_charge_limit')}"
    assert any("taking the car charging plan from Ohme" in msg for msg in api.log_messages), f"Expected a log line, got {api.log_messages}"

    print("PASS: charger schedule wiring pointed the car slots at Ohme")
    return 0


def _test_ohme_charger_slots_published_source(my_predbat=None):
    """Test the session slots are labelled as a charger schedule only when they are the car plan"""
    print("**** Running test_ohme_charger_slots_published_source ****")

    now = datetime.datetime.now()
    session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200, "amp": 32, "volt": 230},
        "appliedRule": {"targetPercent": 80, "targetTime": 25200},
        "batterySoc": {"wh": 15000, "percent": 75},
        "allSessionSlots": [
            {"startTimeMs": int((now - datetime.timedelta(hours=3)).timestamp() * 1000), "endTimeMs": int((now - datetime.timedelta(hours=2)).timestamp() * 1000), "watts": 7200},
            {"startTimeMs": int((now + datetime.timedelta(hours=1)).timestamp() * 1000), "endTimeMs": int((now + datetime.timedelta(hours=2)).timestamp() * 1000), "watts": 7200},
        ],
    }

    # As the car plan: every dispatch, planned or completed, says it is not a cheap slot
    api = MockOhmeAPI()
    api.client._charge_session = session
    api.charger_slots = True
    run_async(api.publish_data())
    attributes = api.dashboard_items["binary_sensor.predbat_ohme_slot_active"]["attributes"]
    dispatches = attributes["planned_dispatches"] + attributes["completed_dispatches"]
    assert len(attributes["planned_dispatches"]) == 1 and len(attributes["completed_dispatches"]) == 1, f"Expected one planned and one completed dispatch, got {attributes}"
    assert all(dispatch.get("source") == "charger-schedule" for dispatch in dispatches), f"Expected the charger schedule source, got {dispatches}"
    assert all(dispatch.get("location") == "AT_HOME" for dispatch in dispatches), f"Expected AT_HOME, got {dispatches}"

    # On Intelligent they are published as before, with no source, so they still earn the cheap rate
    api = MockOhmeAPI()
    api.client._charge_session = session
    run_async(api.publish_data())
    attributes = api.dashboard_items["binary_sensor.predbat_ohme_slot_active"]["attributes"]
    dispatches = attributes["planned_dispatches"] + attributes["completed_dispatches"]
    assert len(dispatches) == 2, f"Expected two dispatches, got {dispatches}"
    assert all("source" not in dispatch for dispatch in dispatches), f"Expected no source, got {dispatches}"

    print("PASS: charger schedule slots carried their source")
    return 0


def _test_ohme_connected_sensor(my_predbat=None):
    """Test the connected binary sensor reflects whether a car wants charge"""
    print("**** Running test_ohme_connected_sensor ****")

    # Statuses that mean a car is plugged in and still wants charge
    for mode, session, expected in [
        ("SMART_CHARGE", {"mode": "SMART_CHARGE", "power": {"watt": 7200}}, "on"),  # charging
        ("SMART_CHARGE", {"mode": "SMART_CHARGE", "power": {"watt": 0}}, "on"),  # plugged in
        ("PENDING_APPROVAL", {"mode": "PENDING_APPROVAL"}, "on"),
        ("STOPPED", {"mode": "STOPPED"}, "on"),  # paused
        ("DISCONNECTED", {"mode": "DISCONNECTED"}, "off"),  # unplugged
        ("FINISHED_CHARGE", {"mode": "FINISHED_CHARGE"}, "off"),  # nothing left to take
    ]:
        api = MockOhmeAPI()
        # publish_data reads the applied rule for any session that is in progress
        api.client._charge_session = dict(session, appliedRule={"targetPercent": 80, "targetTime": 25200})
        api.client._next_session = {"targetPercent": 80, "targetTime": 25200}
        api.client._last_rule = {"targetPercent": 80}
        api.client._cars = []
        run_async(api.publish_data())

        state = api.dashboard_items["binary_sensor.predbat_ohme_connected"]["state"]
        assert state == expected, f"Expected {mode} to publish connected={expected}, got {state}"

    print("PASS: connected binary sensor tracked the plug state")
    return 0


def _test_ohme_plugged_sensor(my_predbat=None):
    """Test the plugged binary sensor is on whenever the cable is in, including once a charge has finished"""
    print("**** Running test_ohme_plugged_sensor ****")

    for mode, session, expected in [
        ("SMART_CHARGE", {"mode": "SMART_CHARGE", "power": {"watt": 7200}}, "on"),  # charging
        ("SMART_CHARGE", {"mode": "SMART_CHARGE", "power": {"watt": 0}}, "on"),  # plugged in
        ("PENDING_APPROVAL", {"mode": "PENDING_APPROVAL"}, "on"),
        ("STOPPED", {"mode": "STOPPED"}, "on"),  # paused
        ("FINISHED_CHARGE", {"mode": "FINISHED_CHARGE"}, "on"),  # finished, but still plugged in
        ("DISCONNECTED", {"mode": "DISCONNECTED"}, "off"),  # unplugged
    ]:
        api = MockOhmeAPI()
        api.client._charge_session = dict(session, appliedRule={"targetPercent": 80, "targetTime": 25200})
        api.client._next_session = {"targetPercent": 80, "targetTime": 25200}
        api.client._last_rule = {"targetPercent": 80}
        api.client._cars = []
        run_async(api.publish_data())

        state = api.dashboard_items["binary_sensor.predbat_ohme_plugged"]["state"]
        assert state == expected, f"Expected {mode} to publish plugged={expected}, got {state}"

    print("PASS: plugged binary sensor tracked the cable, not the charge")
    return 0


def _test_ohme_energy_today_uses_configured_timezone(my_predbat=None):
    """Test the daily total follows Predbat's configured timezone, not the host clock"""
    print("**** Running test_ohme_energy_today_uses_configured_timezone ****")

    # A container running UTC with timezone: Europe/London configured must still reset at the
    # user's local midnight, so publish_data has to take its clock from Predbat rather than now()
    api = MockOhmeAPI()
    api._now_override = api.local_tz.localize(datetime.datetime(2026, 1, 2, 3, 4, 5))
    api.client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200, "amp": 32, "volt": 230},
        "appliedRule": {"targetPercent": 80, "targetTime": 25200},
        "allSessionSlots": [],
    }
    api.client._next_session = {"targetPercent": 80, "targetTime": 25200}
    api.client._last_rule = {"targetPercent": 80}
    api.client._cars = []

    run_async(api.publish_data())

    published = api.dashboard_items[ENERGY_TODAY_ENTITY]["attributes"]["energy_date"]
    assert published == "2026-01-02", f"Expected the configured clock's date, got {published}"
    assert api.energy_today_date == datetime.date(2026, 1, 2), f"Expected the accumulator to follow it too, got {api.energy_today_date}"

    print("PASS: energy_today followed the configured timezone")
    return 0


def _ohme_automatic_config(api):
    """Register the Ohme, found on the account, with a discovery coordinator that Predbat's start up has already run"""
    api.ohme_automatic = True
    api.client.serial = "TEST-SERIAL-123"
    api.base.components.coordinator.configure()
    api.refresh_discovery()
    run_async(api.automatic_config())


def _test_ohme_auto_config_wires_car_charging_energy(my_predbat=None):
    """Test car registration points car_charging_energy at the delivered-energy sensor"""
    print("**** Running test_ohme_auto_config_wires_car_charging_energy ****")

    # Nothing configured at all
    api = MockOhmeAPI()
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_energy") == [ENERGY_TODAY_ENTITY], f"Expected {ENERGY_TODAY_ENTITY}, got {api.args.get('car_charging_energy')}"

    # The apps.yaml default regex, still unresolved because no Zappi or Wallbox matched it.
    # auto_config(final=True) has not run yet at this point in startup, so it is still present
    api = MockOhmeAPI()
    api.args["car_charging_energy"] = "re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session|sensor.wallbox_portal_added_energy)"
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_energy") == [ENERGY_TODAY_ENTITY], f"Expected unmatched regex to be replaced, got {api.args.get('car_charging_energy')}"

    # The rest of the car registration happens too
    assert api.args.get("num_cars") == 1, f"Expected num_cars 1, got {api.args.get('num_cars')}"
    assert api.args.get("car_charging_planned") == ["binary_sensor.predbat_ohme_connected"], f"Expected connected sensor, got {api.args.get('car_charging_planned')}"
    assert api.args.get("car_charging_plugged") == ["binary_sensor.predbat_ohme_plugged"], f"Expected plugged sensor, got {api.args.get('car_charging_plugged')}"
    assert api.args.get("car_charging_soc") == ["sensor.predbat_ohme_battery_percent"], f"Expected battery percent sensor, got {api.args.get('car_charging_soc')}"
    assert api.args.get("car_charging_now") == [POWER_WATTS_ENTITY], f"Expected the power sensor, got {api.args.get('car_charging_now')}"

    # ...but the Octopus Intelligent args are left to the separate method
    assert api.args.get("octopus_intelligent_slot") is None, f"Expected no slot wiring from car registration, got {api.args.get('octopus_intelligent_slot')}"

    print("PASS: auto config wired car_charging_energy")
    return 0


def _test_ohme_auto_config_keeps_user_car_charging_soc(my_predbat=None):
    """Test auto config keeps a car_charging_soc sensor the user set in apps.yaml (#6475)"""
    print("**** Running test_ohme_auto_config_keeps_user_car_charging_soc ****")
    ohme_soc = ["sensor.predbat_ohme_battery_percent"]

    # The car's own SoC sensor, for a car Ohme cannot read (Ohme then reports 0), is kept
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_soc": "sensor.my_car_soc"}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_soc"] = "sensor.my_car_soc"
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_soc") == "sensor.my_car_soc", f"Expected the user's sensor to be kept, got {api.args.get('car_charging_soc')}"
    assert any("keeping your apps.yaml setting" in msg and "car_charging_soc" in msg for msg in api.log_messages), f"Expected a note about keeping it, got {api.log_messages}"

    # A list of one, as the templates write it, is kept the same way
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_soc": ["sensor.my_car_soc"]}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_soc"] = ["sensor.my_car_soc"]
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_soc") == ["sensor.my_car_soc"], f"Expected the user's list to be kept, got {api.args.get('car_charging_soc')}"
    assert any("keeping your apps.yaml setting" in msg and "car_charging_soc" in msg for msg in api.log_messages), f"Expected a note about keeping it, got {api.log_messages}"

    # A template's regex that matched nothing is not a choice: Ohme's sensor replaces it, with no override note.
    # A list's unmatched entries are already None by the time Ohme starts; a single string is still its re: pattern
    for apps_yaml, args in ((["re:sensor.tsunami_battery"], [None]), ("re:sensor.tsunami_battery", "re:sensor.tsunami_battery")):
        api = MockOhmeAPI()
        api.base.args_from_apps_yaml = {"car_charging_soc": apps_yaml}
        api.base.apps_yaml_override_warned = set()
        api.args["car_charging_soc"] = args
        _ohme_automatic_config(api)
        assert api.args.get("car_charging_soc") == ohme_soc, f"Expected the unmatched regex {args} to be replaced, got {api.args.get('car_charging_soc')}"
        assert not any("car_charging_soc" in msg for msg in api.log_messages), f"Expected no override note for an unmatched regex, got {api.log_messages}"

    # Ohme registers car 0 only: an unmatched car 0 entry gets Ohme's sensor and another car's own sensor is kept
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_soc": ["re:sensor.unmatched", "sensor.car2_soc"]}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_soc"] = [None, "sensor.car2_soc"]
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_soc") == ohme_soc + ["sensor.car2_soc"], f"Expected car 0 wired to Ohme and car 1 kept, got {api.args.get('car_charging_soc')}"

    # A sensor left over from the Home Assistant Ohme integration is replaced by this component's own
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_soc": "sensor.ohme_home_pro_battery_state_of_charge"}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_soc"] = "sensor.ohme_home_pro_battery_state_of_charge"
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_soc") == ohme_soc, f"Expected the HA Ohme integration's sensor to be replaced, got {api.args.get('car_charging_soc')}"

    # Ohme's own sensor written into apps.yaml by hand stays Ohme's
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_soc": "sensor.predbat_ohme_battery_percent"}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_soc"] = "sensor.predbat_ohme_battery_percent"
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_soc") == ohme_soc, f"Expected Ohme's sensor, got {api.args.get('car_charging_soc')}"

    print("PASS: auto config kept the user's car_charging_soc sensor")
    return 0


def _test_ohme_auto_config_keeps_user_car_charging_now(my_predbat=None):
    """Test auto config keeps a car_charging_now sensor the user set in apps.yaml"""
    print("**** Running test_ohme_auto_config_keeps_user_car_charging_now ****")

    # The car's own charging sensor, set by hand, is the user's choice - only its live state is read,
    # so there is no history to protect, but it may well report faster than Ohme's cloud poll
    api = MockOhmeAPI()
    api.base.args_from_apps_yaml = {"car_charging_now": "binary_sensor.my_car_charging"}
    api.base.apps_yaml_override_warned = set()
    api.args["car_charging_now"] = "binary_sensor.my_car_charging"
    _ohme_automatic_config(api)

    assert api.args.get("car_charging_now") == "binary_sensor.my_car_charging", f"Expected the user's sensor to be kept, got {api.args.get('car_charging_now')}"
    assert any("keeping your apps.yaml setting" in msg for msg in api.log_messages), f"Expected a note about keeping it, got {api.log_messages}"

    print("PASS: auto config kept the user's car_charging_now sensor")
    return 0


def _test_ohme_auto_config_keeps_existing_car_charging_energy(my_predbat=None):
    """Test auto config leaves a real charger's energy sensor alone"""
    print("**** Running test_ohme_auto_config_keeps_existing_car_charging_energy ****")

    # A resolved Zappi sensor means the user has another charger measuring car energy - taking
    # that over with an Ohme-only figure would lose the car charging it is already reporting
    api = MockOhmeAPI()
    api.args["car_charging_energy"] = "sensor.myenergi_zappi_1234_charge_added_session"
    api.base.args_from_apps_yaml["car_charging_energy"] = "sensor.myenergi_zappi_1234_charge_added_session"
    _ohme_automatic_config(api)

    assert api.args.get("car_charging_energy") == "sensor.myenergi_zappi_1234_charge_added_session", f"Expected the Zappi sensor to be kept, got {api.args.get('car_charging_energy')}"
    assert any("keeping your apps.yaml setting" in msg and "car_charging_energy" in msg for msg in api.log_messages), f"Expected a note about keeping it, got {api.log_messages}"

    print("PASS: auto config kept the existing car_charging_energy sensor")
    return 0


def _test_ohme_auto_config_wires_car_charging_power(my_predbat=None):
    """Test car registration points car_charging_power at the live charge power sensor"""
    print("**** Running test_ohme_auto_config_wires_car_charging_power ****")

    api = MockOhmeAPI()
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_power") == [POWER_WATTS_ENTITY], f"Expected {POWER_WATTS_ENTITY}, got {api.args.get('car_charging_power')}"

    # The energy and power sensors have to describe the same charger, so when a real third-party
    # energy sensor is kept, Ohme's own power figure must not be wired in beside it
    api = MockOhmeAPI()
    api.args["car_charging_energy"] = "sensor.myenergi_zappi_1234_charge_added_session"
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_power") is None, f"Expected no power wiring when another charger owns the energy sensor, got {api.args.get('car_charging_power')}"
    # ...while car_charging_now still is: it is the Ohme charger drawing the power whoever measures the energy
    assert api.args.get("car_charging_now") == [POWER_WATTS_ENTITY], f"Expected car_charging_now wired regardless, got {api.args.get('car_charging_now')}"

    # ...but Ohme's own energy entity, set explicitly in apps.yaml or left behind by an earlier
    # run, is still Ohme's charger, so the power sensor belongs with it (#4715 review)
    api = MockOhmeAPI()
    api.args["car_charging_energy"] = ENERGY_TODAY_ENTITY
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_power") == [POWER_WATTS_ENTITY], f"Expected power wiring alongside Ohme's own energy entity, got {api.args.get('car_charging_power')}"

    # The same entity handed over as a single-item list, which is how it round-trips through apps.yaml
    api = MockOhmeAPI()
    api.args["car_charging_energy"] = [ENERGY_TODAY_ENTITY]
    _ohme_automatic_config(api)
    assert api.args.get("car_charging_power") == [POWER_WATTS_ENTITY], f"Expected power wiring for the list form, got {api.args.get('car_charging_power')}"

    print("PASS: auto config wired car_charging_power")
    return 0


def _test_ohme_publish_data(my_predbat=None):
    """Test publish_data publishes all entities correctly"""
    print("**** Running test_ohme_publish_data ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200, "amp": 32, "volt": 230},
        "appliedRule": {"targetPercent": 80, "targetTime": 25200},  # 07:00
        "batterySoc": {"wh": 15000, "percent": 75},
        "allSessionSlots": [
            {
                "startTimeMs": int((datetime.datetime.now() - datetime.timedelta(minutes=30)).timestamp() * 1000),
                "endTimeMs": int((datetime.datetime.now() + datetime.timedelta(minutes=30)).timestamp() * 1000),
                "watts": 7200
            },
            {
                "startTimeMs": int((datetime.datetime.now() + datetime.timedelta(hours=1)).timestamp() * 1000),
                "endTimeMs": int((datetime.datetime.now() + datetime.timedelta(hours=2)).timestamp() * 1000),
                "watts": 7200
            }
        ]
    }
    api.client._advanced_settings = {"online": True, "clampAmps": 30.5}
    api.client._next_session = {"targetPercent": 80, "targetTime": 25200, "preconditioningEnabled": True, "preconditionLengthMins": 30}
    api.client._last_rule = {"preconditioningEnabled": True, "preconditionLengthMins": 30}
    api.client._cars = [{"name": "Tesla Model 3"}]

    # Set energy and battery directly (these are normally set in async_get_charge_session)
    api.client.energy = 15000.0  # Energy in Wh
    api.client.battery = 75  # Battery percent

    # Call publish_data
    run_async(api.publish_data())

    # Verify all expected entities were published
    expected_entities = [
        "sensor.predbat_ohme_mode",
        "sensor.predbat_ohme_status",
        "sensor.predbat_ohme_power_watts",
        "sensor.predbat_ohme_power_amps",
        "sensor.predbat_ohme_power_volts",
        "switch.predbat_ohme_max_charge",
        "binary_sensor.predbat_ohme_available",
        "number.predbat_ohme_target_percent",
        "select.predbat_ohme_target_time",
        "number.predbat_ohme_preconditioning",
        "binary_sensor.predbat_ohme_slot_active",
        "sensor.predbat_ohme_energy",
        "sensor.predbat_ohme_battery_percent",
        "sensor.predbat_ohme_current_vehicle",
        "switch.predbat_ohme_approve_charge"
    ]

    for entity in expected_entities:
        assert entity in api.dashboard_items, f"Entity {entity} not published"

    # Verify mode and status
    assert api.dashboard_items["sensor.predbat_ohme_mode"]["state"] == "smart_charge", \
        f"Expected mode 'smart_charge', got {api.dashboard_items['sensor.predbat_ohme_mode']['state']}"
    assert api.dashboard_items["sensor.predbat_ohme_status"]["state"] == "charging", \
        f"Expected status 'charging', got {api.dashboard_items['sensor.predbat_ohme_status']['state']}"

    # Verify power data
    assert api.dashboard_items["sensor.predbat_ohme_power_watts"]["state"] == 7200, \
        f"Expected 7200W, got {api.dashboard_items['sensor.predbat_ohme_power_watts']['state']}"
    assert api.dashboard_items["sensor.predbat_ohme_power_amps"]["state"] == 32, \
        f"Expected 32A, got {api.dashboard_items['sensor.predbat_ohme_power_amps']['state']}"
    assert api.dashboard_items["sensor.predbat_ohme_power_volts"]["state"] == 230, \
        f"Expected 230V, got {api.dashboard_items['sensor.predbat_ohme_power_volts']['state']}"

    # Verify target data
    assert api.dashboard_items["number.predbat_ohme_target_percent"]["state"] == 80, \
        f"Expected target 80%, got {api.dashboard_items['number.predbat_ohme_target_percent']['state']}"
    assert api.dashboard_items["select.predbat_ohme_target_time"]["state"] == "07:00", \
        f"Expected target time '07:00', got {api.dashboard_items['select.predbat_ohme_target_time']['state']}"

    # Verify preconditioning
    assert api.dashboard_items["number.predbat_ohme_preconditioning"]["state"] == 30, \
        f"Expected preconditioning 30 mins, got {api.dashboard_items['number.predbat_ohme_preconditioning']['state']}"

    # Verify slot_active (should be True since we have an active slot)
    assert api.dashboard_items["binary_sensor.predbat_ohme_slot_active"]["state"] is True, \
        f"Expected slot_active True, got {api.dashboard_items['binary_sensor.predbat_ohme_slot_active']['state']}"

    # Verify planned_dispatches attribute exists
    slot_attributes = api.dashboard_items["binary_sensor.predbat_ohme_slot_active"]["attributes"]
    assert "planned_dispatches" in slot_attributes, "planned_dispatches not in slot attributes"
    assert "completed_dispatches" in slot_attributes, "completed_dispatches not in slot attributes"

    # Verify energy and battery
    assert api.dashboard_items["sensor.predbat_ohme_energy"]["state"] == 15000, \
        f"Expected energy 15000Wh, got {api.dashboard_items['sensor.predbat_ohme_energy']['state']}"
    assert api.dashboard_items["sensor.predbat_ohme_battery_percent"]["state"] == 75, \
        f"Expected battery 75%, got {api.dashboard_items['sensor.predbat_ohme_battery_percent']['state']}"

    # Verify vehicle
    assert api.dashboard_items["sensor.predbat_ohme_current_vehicle"]["state"] == "Tesla Model 3", \
        f"Expected vehicle 'Tesla Model 3', got {api.dashboard_items['sensor.predbat_ohme_current_vehicle']['state']}"

    # Verify all entities have the correct app
    for entity_id, data in api.dashboard_items.items():
        assert data["app"] == "ohme", f"Entity {entity_id} has wrong app: {data['app']}"

    print("PASS: publish_data correctly publishes all entities")
    return 0


def _test_ohme_publish_data_disconnected(my_predbat=None):
    """Test publish_data when charger is disconnected"""
    print("**** Running test_ohme_publish_data_disconnected ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with disconnected state
    api.client._charge_session = {"mode": "DISCONNECTED", "allSessionSlots": []}
    api.client._advanced_settings = {"online": False}
    api.client._next_session = {"targetPercent": 80, "targetTime": 25200}
    api.client._last_rule = {}
    api.client._cars = []
    api.client.energy = 0
    api.client.battery = 0

    # Call publish_data
    run_async(api.publish_data())

    # Verify mode is "disconnected"
    assert api.dashboard_items["sensor.predbat_ohme_mode"]["state"] == "disconnected", \
        f"Expected mode 'disconnected', got {api.dashboard_items['sensor.predbat_ohme_mode']['state']}"

    # Verify status is "unplugged"
    assert api.dashboard_items["sensor.predbat_ohme_status"]["state"] == "unplugged", \
        f"Expected status 'unplugged', got {api.dashboard_items['sensor.predbat_ohme_status']['state']}"

    # Verify slot_active is False (no slots)
    assert api.dashboard_items["binary_sensor.predbat_ohme_slot_active"]["state"] is False, \
        f"Expected slot_active False, got {api.dashboard_items['binary_sensor.predbat_ohme_slot_active']['state']}"

    # Verify available is "off"
    assert api.dashboard_items["binary_sensor.predbat_ohme_available"]["state"] == "off", \
        f"Expected available 'off', got {api.dashboard_items['binary_sensor.predbat_ohme_available']['state']}"

    print("PASS: publish_data correctly handles disconnected state")
    return 0


def _test_ohme_run_first_call(my_predbat=None):
    """Test run method on first call"""
    print("**** Running test_ohme_run_first_call ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    # Track method calls
    update_device_called = []
    get_session_called = []
    publish_data_called = []
    update_success_called = []

    async def mock_update_device():
        update_device_called.append(True)

    async def mock_get_session():
        get_session_called.append(True)

    async def mock_publish_data():
        publish_data_called.append(True)

    def mock_update_success():
        update_success_called.append(True)

    # Replace methods with mocks
    api.client.async_update_device_info = mock_update_device
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_publish_data
    api.update_success_timestamp = mock_update_success

    # Call run with first=True
    result = run_async(api.run(seconds=0, first=True))

    assert result is True, f"Expected True, got {result}"

    # Verify first call log
    assert any("Ohme API: Started" in msg for msg in api.log_messages), "Expected 'Started' log message"

    # Verify methods were called
    assert len(update_device_called) == 1, f"Expected async_update_device_info called once, got {len(update_device_called)}"
    assert len(get_session_called) == 1, f"Expected async_get_charge_session called once, got {len(get_session_called)}"
    assert len(publish_data_called) == 1, f"Expected publish_data called once, got {len(publish_data_called)}"
    assert len(update_success_called) == 1, f"Expected update_success_timestamp called once, got {len(update_success_called)}"

    print("PASS: run correctly handles first call")
    return 0


def _test_ohme_run_periodic_30min(my_predbat=None):
    """Test run method on 30-minute periodic call"""
    print("**** Running test_ohme_run_periodic_30min ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    # Track method calls
    update_device_called = []
    get_session_called = []
    publish_data_called = []

    async def mock_update_device():
        update_device_called.append(True)

    async def mock_get_session():
        get_session_called.append(True)

    async def mock_publish_data():
        publish_data_called.append(True)

    # Replace methods with mocks
    api.client.async_update_device_info = mock_update_device
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None

    # Call run with seconds=1800 (30 minutes)
    result = run_async(api.run(seconds=1800, first=False))

    assert result is True, f"Expected True, got {result}"

    # Verify async_update_device_info was called (30 min = 30*60 = 1800 seconds)
    assert len(update_device_called) == 1, f"Expected async_update_device_info called once, got {len(update_device_called)}"

    # Verify async_get_charge_session was called (120 seconds also divides 1800)
    assert len(get_session_called) == 1, f"Expected async_get_charge_session called once, got {len(get_session_called)}"
    assert len(publish_data_called) == 1, f"Expected publish_data called once, got {len(publish_data_called)}"

    print("PASS: run correctly handles 30-minute periodic call")
    return 0


def _test_ohme_run_periodic_120s(my_predbat=None):
    """Test run method on 120-second periodic call"""
    print("**** Running test_ohme_run_periodic_120s ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    # Track method calls
    update_device_called = []
    get_session_called = []
    publish_data_called = []

    async def mock_update_device():
        update_device_called.append(True)

    async def mock_get_session():
        get_session_called.append(True)

    async def mock_publish_data():
        publish_data_called.append(True)

    # Replace methods with mocks
    api.client.async_update_device_info = mock_update_device
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None

    # Call run with seconds=120 (2 minutes)
    result = run_async(api.run(seconds=120, first=False))

    assert result is True, f"Expected True, got {result}"

    # Verify async_update_device_info was NOT called (120 doesn't divide 1800)
    assert len(update_device_called) == 0, f"Expected async_update_device_info not called, got {len(update_device_called)}"

    # Verify async_get_charge_session WAS called (120 divides 120)
    assert len(get_session_called) == 1, f"Expected async_get_charge_session called once, got {len(get_session_called)}"
    assert len(publish_data_called) == 1, f"Expected publish_data called once, got {len(publish_data_called)}"

    print("PASS: run correctly handles 120-second periodic call")
    return 0


def _test_ohme_run_no_periodic(my_predbat=None):
    """Test run method on non-periodic call"""
    print("**** Running test_ohme_run_no_periodic ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    # Track method calls
    update_device_called = []
    get_session_called = []
    publish_data_called = []

    async def mock_update_device():
        update_device_called.append(True)

    async def mock_get_session():
        get_session_called.append(True)

    async def mock_publish_data():
        publish_data_called.append(True)

    # Replace methods with mocks
    api.client.async_update_device_info = mock_update_device
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None

    # Call run with seconds=60 (doesn't trigger periodic updates)
    result = run_async(api.run(seconds=60, first=False))

    assert result is True, f"Expected True, got {result}"

    # Verify no periodic methods were called
    assert len(update_device_called) == 0, f"Expected async_update_device_info not called, got {len(update_device_called)}"
    assert len(get_session_called) == 0, f"Expected async_get_charge_session not called, got {len(get_session_called)}"
    assert len(publish_data_called) == 0, f"Expected publish_data not called, got {len(publish_data_called)}"

    print("PASS: run correctly skips updates on non-periodic call")
    return 0


def _test_ohme_run_with_queued_events(my_predbat=None):
    """Test run method with queued events"""
    print("**** Running test_ohme_run_with_queued_events ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    # Track method calls
    handler_called = []
    update_device_called = []
    get_session_called = []
    publish_data_called = []

    async def mock_handler(entity_id, value):
        handler_called.append((entity_id, value))

    async def mock_update_device():
        update_device_called.append(True)

    async def mock_get_session():
        get_session_called.append(True)

    async def mock_publish_data():
        publish_data_called.append(True)

    # Replace methods with mocks
    api.client.async_update_device_info = mock_update_device
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None

    # Add queued event
    api.queued_events.append((mock_handler, "test.entity", 42))

    # Call run with seconds=60 (normally wouldn't trigger updates)
    result = run_async(api.run(seconds=60, first=False))

    assert result is True, f"Expected True, got {result}"

    # Verify handler was called
    assert len(handler_called) == 1, f"Expected handler called once, got {len(handler_called)}"
    assert handler_called[0] == ("test.entity", 42), f"Expected handler args ('test.entity', 42), got {handler_called[0]}"

    # Verify queued events were cleared
    assert len(api.queued_events) == 0, f"Expected queued_events cleared, got {len(api.queued_events)}"

    # Verify refresh triggered updates (because refresh=True after processing events)
    assert len(update_device_called) == 1, f"Expected async_update_device_info called due to refresh, got {len(update_device_called)}"
    assert len(get_session_called) == 1, f"Expected async_get_charge_session called due to refresh, got {len(get_session_called)}"

    print("PASS: run correctly processes queued events and triggers refresh")
    return 0


def _test_ohme_run_event_handler_exception(my_predbat=None):
    """Test run method handles event handler exceptions"""
    print("**** Running test_ohme_run_event_handler_exception ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"

    async def mock_handler_that_fails():
        from ohme import ApiException
        raise ApiException("Test error")

    async def mock_async_noop():
        pass

    # Replace methods with mocks
    api.client.async_update_device_info = mock_async_noop
    api.client.async_get_charge_session = mock_async_noop
    api.publish_data = mock_async_noop
    api.update_success_timestamp = lambda: None

    # Add queued event that will fail
    api.queued_events.append((mock_handler_that_fails,))

    # Call run - should not raise exception
    result = run_async(api.run(seconds=60, first=False))

    assert result is True, f"Expected True, got {result}"

    # Verify error was logged
    assert any("Event handler error" in msg for msg in api.log_messages), "Expected 'Event handler error' log message"

    print("PASS: run correctly handles event handler exceptions")
    return 0


def _test_ohme_run_first_with_octopus_intelligent(my_predbat=None):
    """Test run method on first call with octopus intelligent enabled"""
    print("**** Running test_ohme_run_first_with_octopus_intelligent ****")

    # Create mock OhmeAPI with tracking
    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    api.ohme_automatic_octopus_intelligent = True

    # Track method calls
    auto_config_called = []
    set_arg_calls = []

    async def mock_auto_config():
        auto_config_called.append(True)

    def mock_set_arg(key, value):
        set_arg_calls.append((key, value))

    async def mock_async_noop():
        pass

    # Replace methods with mocks
    api.client.async_update_device_info = mock_async_noop
    api.client.async_get_charge_session = mock_async_noop
    api.publish_data = mock_async_noop
    api.update_success_timestamp = lambda: None
    api.automatic_config_octopus_intelligent = mock_auto_config

    # Call run with first=True
    result = run_async(api.run(seconds=0, first=True))

    assert result is True, f"Expected True, got {result}"

    # Verify automatic_config_octopus_intelligent was called
    assert len(auto_config_called) == 1, f"Expected automatic_config_octopus_intelligent called once, got {len(auto_config_called)}"

    print("PASS: run correctly handles first call with octopus intelligent")
    return 0


def _ohme_run_first(api):
    """Run the first cycle with the network stubbed, returning what charger_slots was at each publish and the wiring calls made"""
    published = []
    wired = []

    async def mock_async_noop():
        pass

    async def mock_publish_data():
        published.append(api.charger_slots)

    async def mock_wire_octopus():
        wired.append("octopus_intelligent")

    async def mock_wire_charger():
        wired.append("charger_slots")

    api.client.serial = "TEST-SERIAL-123"
    api.client.async_update_device_info = mock_async_noop
    api.client.async_get_charge_session = mock_async_noop
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None
    api.automatic_config_octopus_intelligent = mock_wire_octopus
    api.automatic_config_charger_slots = mock_wire_charger
    result = run_async(api.run(seconds=0, first=True))
    assert result is True, f"Expected True, got {result}"
    return published, wired


def _test_ohme_run_first_with_charger_slots(my_predbat=None):
    """Test the first run takes the car plan from Ohme when nothing else schedules the car (#5399)"""
    print("**** Running test_ohme_run_first_with_charger_slots ****")

    # Not Intelligent, no control: Ohme's schedule is the plan, and that is settled before the first
    # publish so the very first set of slots Predbat reads is already labelled as not cheap
    api = MockOhmeAPI()
    api.ohme_automatic = True
    published, wired = _ohme_run_first(api)
    assert published == [True], f"Expected the first publish to be labelled as a charger schedule, got {published}"
    assert wired == ["charger_slots"], f"Expected the charger schedule wiring, got {wired}"
    assert api.args.get("car_charging_planned") == ["binary_sensor.predbat_ohme_connected"], "Expected the car to be registered as well"

    # Intelligent tariff: the dispatch wiring, and the slots keep their cheap rate
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    published, wired = _ohme_run_first(api)
    assert published == [False], f"Expected plain dispatches on Intelligent, got {published}"
    assert wired == ["octopus_intelligent"], f"Expected the Intelligent wiring, got {wired}"

    # Intelligent forced on with no Octopus component to detect from: also plain dispatches
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_automatic_octopus_intelligent = True
    published, wired = _ohme_run_first(api)
    assert published == [False] and wired == ["octopus_intelligent"], f"Expected the Intelligent wiring when forced on, got {published} {wired}"

    # The Octopus component has already wired its own Intelligent dispatches (ohme_automatic_octopus_intelligent
    # set to false on an Intelligent tariff): they are left alone, and Ohme's slots are not relabelled
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    api.ohme_automatic_octopus_intelligent = False
    api.args["octopus_intelligent_slot"] = ["binary_sensor.predbat_octopus_intelligent_dispatch"]
    published, wired = _ohme_run_first(api)
    assert published == [False] and wired == [], f"Expected Octopus's own slots left alone, got {published} {wired}"
    assert api.args["octopus_intelligent_slot"] == ["binary_sensor.predbat_octopus_intelligent_dispatch"], f"Expected the Octopus wiring untouched, got {api.args}"

    # ohme_control: Predbat plans the charge itself, so the car slots are not wired at all
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_control = True
    published, wired = _ohme_run_first(api)
    assert api.charger_control_active is True, "Expected control to enable"
    assert published == [False] and wired == [], f"Expected no slot wiring under ohme_control, got {published} {wired}"
    assert "octopus_intelligent_slot" not in api.args, f"Expected the car slots left unwired, got {api.args}"

    # No automatic setup asked for: nothing changes
    api = MockOhmeAPI()
    published, wired = _ohme_run_first(api)
    assert published == [False] and wired == [], f"Expected no wiring without ohme_automatic, got {published} {wired}"

    print("PASS: run took the car plan from Ohme only when nothing else schedules the car")
    return 0


def _ohme_run_poll(api, seconds=0, first=False):
    """Run one cycle with the network stubbed but the real wiring, returning what charger_slots was at each publish"""
    published = []

    async def mock_async_noop():
        pass

    async def mock_publish_data():
        published.append(api.charger_slots)

    api.client.serial = "TEST-SERIAL-123"
    api.client.async_update_device_info = mock_async_noop
    api.client.async_get_charge_session = mock_async_noop
    api.publish_data = mock_publish_data
    api.update_success_timestamp = lambda: None
    del api.log_messages[:]
    result = run_async(api.run(seconds=seconds, first=first))
    assert result is True, f"Expected True, got {result}"
    return published


def _ohme_set_tariff(api, tariff_code):
    """Change the import tariff the stand-in Octopus component reports, None for no tariff known"""
    api.base.components.components["octopus"].tariffs = {"import": {"tariffCode": tariff_code}} if tariff_code else {}


def _test_ohme_run_tariff_change_to_intelligent(my_predbat=None):
    """Test a move onto an Intelligent tariff is picked up on the next poll, without a restart"""
    print("**** Running test_ohme_run_tariff_change_to_intelligent ****")

    api = _ohme_api_with_octopus("E-1R-COSY-22-12-08-A")
    api.ohme_automatic = True
    assert _ohme_run_poll(api, first=True) == [True], "Expected the charger schedule to start with"
    assert api.slot_mode == "charger_schedule" and api.base.car_slot_owner is None, f"Expected charger schedule mode, got {api.slot_mode} owner {api.base.car_slot_owner}"

    # Nothing moves, and nothing is said, while the tariff stays as it is
    assert _ohme_run_poll(api, seconds=120) == [True], "Expected the charger schedule to hold"
    assert api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    # A cycle that does not poll does not re-decide either
    _ohme_set_tariff(api, "E-1R-INTELLI-VAR-22-10-14-A")
    assert _ohme_run_poll(api, seconds=125) == [], "Expected no publish between polls"
    assert api.slot_mode == "charger_schedule", "Expected the mode to wait for the poll"

    # The next poll: the slots are published as plain dispatches again - so they earn the cheap rate -
    # and that same publish is the first one made after the change
    assert _ohme_run_poll(api, seconds=240) == [False], "Expected plain dispatches once on Intelligent"
    assert api.slot_mode == "octopus_intelligent", f"Expected Intelligent mode, got {api.slot_mode}"
    assert api.base.car_slot_owner == "ohme", f"Expected ohme to claim the car slots, got {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == "binary_sensor.predbat_ohme_slot_active", f"Expected the slot wiring kept, got {api.args}"
    assert any("Octopus Intelligent is in use" in msg for msg in api.log_messages), f"Expected the change to be logged, got {api.log_messages}"

    assert _ohme_run_poll(api, seconds=360) == [False], "Expected Intelligent to hold"
    assert api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    print("PASS: a move onto Intelligent was followed")
    return 0


def _test_ohme_run_tariff_change_from_intelligent(my_predbat=None):
    """Test a move off an Intelligent tariff stops the Ohme slots being priced as dispatches"""
    print("**** Running test_ohme_run_tariff_change_from_intelligent ****")

    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected plain dispatches on Intelligent"
    assert api.slot_mode == "octopus_intelligent" and api.base.car_slot_owner == "ohme", f"Expected Intelligent mode, got {api.slot_mode} owner {api.base.car_slot_owner}"

    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    assert _ohme_run_poll(api, seconds=120) == [True], "Expected the slots labelled as a charger schedule once off Intelligent"
    assert api.slot_mode == "charger_schedule", f"Expected charger schedule mode, got {api.slot_mode}"
    # The claim is given up, so an Intelligent device Octopus itself finds can still take the slots
    assert api.base.car_slot_owner is None, f"Expected the car slot claim released, got {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == "binary_sensor.predbat_ohme_slot_active", f"Expected the Ohme schedule still wired as the plan, got {api.args}"
    assert any("no longer in use" in msg for msg in api.log_messages), f"Expected the change to be logged, got {api.log_messages}"

    # An explicit flag is the user's call and no tariff moves it
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    api.ohme_automatic_octopus_intelligent = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected plain dispatches when forced on"
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected the explicit flag to hold through a tariff change"
    assert api.slot_mode == "octopus_intelligent", f"Expected Intelligent mode kept, got {api.slot_mode}"

    print("PASS: a move off Intelligent was followed")
    return 0


def _test_ohme_run_tariff_gap_keeps_mode(my_predbat=None):
    """Test a gap in the Octopus tariff data does not drop an Intelligent car's cheap rate"""
    print("**** Running test_ohme_run_tariff_gap_keeps_mode ****")

    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected plain dispatches on Intelligent"

    # No tariff known, then no Octopus component at all (it is restarting): the last answer stands
    _ohme_set_tariff(api, None)
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected Intelligent kept while the tariff is unknown"
    api.base.components.components.pop("octopus")
    assert _ohme_run_poll(api, seconds=240) == [False], "Expected Intelligent kept while Octopus is away"
    assert api.slot_mode == "octopus_intelligent" and api.base.car_slot_owner == "ohme", f"Expected Intelligent mode kept, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    # And the other way: a tariff that turns up late is acted on as soon as it is known
    api = _ohme_api_with_octopus("E-1R-INTELLI-VAR-22-10-14-A")
    api.ohme_automatic = True
    _ohme_set_tariff(api, None)
    assert _ohme_run_poll(api, first=True) == [True], "Expected the charger schedule while the tariff is unknown"
    _ohme_set_tariff(api, "E-1R-INTELLI-VAR-22-10-14-A")
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected Intelligent once the tariff is known"

    print("PASS: a gap in the tariff kept the mode")
    return 0


def _test_ohme_run_tariff_change_with_control(my_predbat=None):
    """Test ohme_control stands down on Intelligent and takes over again off it, as the tariff moves"""
    print("**** Running test_ohme_run_tariff_change_with_control ****")

    # Off Intelligent: Predbat controls the charger and plans the car itself, nothing of Ohme's is wired
    api = _ohme_api_with_octopus("E-1R-COSY-22-12-08-A")
    api.ohme_automatic = True
    api.ohme_control = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected no charger schedule under ohme_control"
    assert api.charger_control_active is True and api.slot_mode is None, f"Expected control with no slot wiring, got {api.charger_control_active} {api.slot_mode}"
    assert "octopus_intelligent_slot" not in api.args, f"Expected the car slots left unwired, got {api.args}"

    # Onto Intelligent while Predbat is holding the charger paused: Octopus schedules the charge now,
    # so the charger is handed back rather than left paused, and the slots are wired as dispatches
    released = []

    async def mock_resume():
        released.append("resume")

    async def mock_max_charge(state=True):
        released.append(("max_charge", state))

    async def mock_set_target(target_percent=None):
        """Accept the target being put back"""

    api.client.async_resume_charge = mock_resume
    api.client.async_max_charge = mock_max_charge
    api.client.async_set_target = mock_set_target
    # Paused after an earlier max charge, so Predbat has a max charge and a user target to undo
    api.control_saved_target = 70
    api.control_max_charge_started = True
    api.charger_control_state = {api.charger_control_chargers()[0][0]: False}
    _ohme_set_tariff(api, "E-1R-INTELLI-VAR-22-10-14-A")
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected plain dispatches on Intelligent"
    assert api.charger_control_active is False, "Expected control to stand down on Intelligent"
    assert released == [("max_charge", False), "resume"], f"Expected max charge off before the resume, so no charge starts outside a dispatch, got {released}"
    assert not api.charger_control_state, "Expected the control state cleared"
    assert api.slot_mode == "octopus_intelligent" and api.base.car_slot_owner == "ohme", f"Expected Intelligent mode, got {api.slot_mode} owner {api.base.car_slot_owner}"
    assert any("handing the charger to Octopus" in msg for msg in api.log_messages), f"Expected the release to say why, got {api.log_messages}"

    # Back off Intelligent: control resumes, and the Ohme slots must stop being the car plan or
    # Predbat's own plan - the one it is now enforcing - would never be built
    _ohme_set_tariff(api, "E-1R-COSY-22-12-08-A")
    assert _ohme_run_poll(api, seconds=240) == [False], "Expected no charger schedule under ohme_control"
    assert api.charger_control_active is True and api.slot_mode is None, f"Expected control back with no slot wiring, got {api.charger_control_active} {api.slot_mode}"
    assert api.base.car_slot_owner is None, f"Expected the car slot claim released, got {api.base.car_slot_owner}"
    assert api.args.get("octopus_intelligent_slot") == [], f"Expected the car slot wiring cleared, got {api.args}"

    # Wiring that someone else has since taken over is not ours to clear
    api = MockOhmeAPI()
    api.args["octopus_intelligent_slot"] = ["binary_sensor.predbat_octopus_intelligent_dispatch"]
    api.clear_car_slots()
    assert api.args["octopus_intelligent_slot"] == ["binary_sensor.predbat_octopus_intelligent_dispatch"], f"Expected another owner's wiring kept, got {api.args}"

    print("PASS: ohme_control moved with the tariff")
    return 0


def _test_ohme_run_wiring_retried_after_failed_poll(my_predbat=None):
    """Test a slot wiring change is still made when the poll that decided it fails before wiring"""
    print("**** Running test_ohme_run_wiring_retried_after_failed_poll ****")

    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.client.serial = "TEST-SERIAL-123"
    fail = [True]

    async def mock_async_noop():
        pass

    async def mock_get_session():
        if fail[0]:
            raise ApiException("session fetch failed")

    api.client.async_update_device_info = mock_async_noop
    api.client.async_get_charge_session = mock_get_session
    api.publish_data = mock_async_noop
    api.update_success_timestamp = lambda: None

    # The very first poll decides on the charger schedule, then fails before anything is wired
    try:
        run_async(api.run(seconds=0, first=True))
        assert False, "Expected the failed session fetch to raise"
    except ApiException:
        pass
    assert api.slot_mode == "charger_schedule", f"Expected the mode decided, got {api.slot_mode}"
    assert "octopus_intelligent_slot" not in api.args, f"Expected nothing wired by the failed poll, got {api.args}"

    # The next poll decides the same thing - and must still do the wiring it owes
    fail[0] = False
    run_async(api.run(seconds=120, first=False))
    assert api.args.get("octopus_intelligent_slot") == "binary_sensor.predbat_ohme_slot_active", f"Expected the wiring made on the retry, got {api.args}"
    assert api.slot_mode_applied == "charger_schedule", f"Expected the wiring recorded, got {api.slot_mode_applied}"

    # And once made it is not repeated
    del api.log_messages[:]
    run_async(api.run(seconds=240, first=False))
    assert api.log_messages == [], f"Expected a quiet poll, got {api.log_messages}"

    print("PASS: the wiring was made after a failed poll")
    return 0


def _test_ohme_run_release_retried_after_failure(my_predbat=None):
    """Test a charger hand-back that fails part way is tried again until the charger is released"""
    print("**** Running test_ohme_run_release_retried_after_failure ****")

    api = _ohme_api_with_octopus("E-1R-COSY-22-12-08-A")
    api.ohme_automatic = True
    api.ohme_control = True
    assert _ohme_run_poll(api, first=True) == [False], "Expected no charger schedule under ohme_control"
    assert api.charger_control_active is True, "Expected control to enable"

    calls = []
    fail = [True]

    async def mock_resume():
        calls.append("resume")

    async def mock_max_charge(state=True):
        calls.append(("max_charge", state))
        if fail[0]:
            raise ApiException("max charge failed")

    async def mock_set_target(target_percent=None):
        """Accept the target being put back"""

    api.client.async_resume_charge = mock_resume
    api.client.async_max_charge = mock_max_charge
    api.client.async_set_target = mock_set_target
    api.control_saved_target = 70  # Predbat is holding the charger paused, after an earlier max charge
    api.control_max_charge_started = True
    api.charger_control_state = {api.charger_control_chargers()[0][0]: False}

    # Onto Intelligent, and the hand-back fails half way: control has stood down, the charger is not
    # released - and the refusal is a warning, not a failed poll, so the rest of the poll still runs
    _ohme_set_tariff(api, "E-1R-INTELLI-VAR-22-10-14-A")
    assert _ohme_run_poll(api, seconds=120) == [False], "Expected the poll to publish despite the refused hand-back"
    assert any("Handing the charger back failed" in msg for msg in api.log_messages), f"Expected a warning, got {api.log_messages}"
    assert api.charger_control_active is False, "Expected control to have stood down"
    assert list(api.charger_control_state.values()) == [False], "Expected the charger still recorded as held"

    # The next poll sees no change of tariff, and must hand the charger back all the same
    fail[0] = False
    del calls[:]
    assert _ohme_run_poll(api, seconds=240) == [False], "Expected plain dispatches on Intelligent"
    assert calls == [("max_charge", False), "resume"], f"Expected the hand-back retried, got {calls}"
    assert not api.charger_control_state, "Expected the charger released"
    assert api.slot_mode_applied == "octopus_intelligent" and api.base.car_slot_owner == "ohme", f"Expected the Intelligent wiring made, got {api.slot_mode_applied}"

    # Released once, not on every poll after
    del calls[:]
    _ohme_run_poll(api, seconds=360)
    assert calls == [], f"Expected no further hand-back, got {calls}"

    print("PASS: a failed charger hand-back was retried")
    return 0


def _test_ohme_control_off_releases_held(my_predbat=None):
    """#5788: with ohme_control turned off and a restart, a charger an earlier session held paused is
    released on the first poll, with the target the user had before put back"""
    print("**** Running test_ohme_control_off_releases_held ****")

    api = _ohme_api_with_octopus("E-1R-COSY-22-12-08-A")
    api.ohme_automatic = True
    api.ohme_control = False
    # The serial _ohme_run_poll() gives the charger, which keys what Predbat holds
    key = "TEST-SERIAL-123"
    saved = {(OHME_STORAGE_MODULE, OHME_CONTROL_STATE): {"control_enabled": True, "held": {key: False}, "saved_target": 70, "max_charge_started": True}}

    class _Storage:
        """In-memory stand-in for the Storage component."""

        async def save(self, module, filename, data, **kwargs):
            """Record a save."""
            saved[(module, filename)] = data

        async def load(self, module, filename):
            """Return what was saved."""
            return saved.get((module, filename))

    api.base.components.components["storage"] = _Storage()
    calls = []

    async def mock_resume():
        calls.append("resume")

    async def mock_max_charge(state=True):
        calls.append(("max_charge", state))

    async def mock_set_target(target_percent=None):
        calls.append(("target", target_percent))

    api.client.async_resume_charge = mock_resume
    api.client.async_max_charge = mock_max_charge
    api.client.async_set_target = mock_set_target

    _ohme_run_poll(api, first=True)
    assert api.charger_control_active is False, "Expected control off"
    assert calls == ["resume", ("max_charge", False), ("target", 70)], f"Expected the held charger released with its target put back, got {calls}"
    assert not api.charger_control_state and saved[(OHME_STORAGE_MODULE, OHME_CONTROL_STATE)]["held"] == {}, f"Expected the release saved, got {saved}"
    assert saved[(OHME_STORAGE_MODULE, OHME_CONTROL_STATE)]["saved_target"] is None

    del calls[:]
    _ohme_run_poll(api, seconds=120)
    assert calls == [], f"Expected no further hand-back, got {calls}"

    print("PASS: control turned off in config still releases a held charger")
    return 0


# ============================================================================
# Car number from the discovery coordinator
# ============================================================================


class _OhmeStorage:
    """In-memory stand-in for the Storage component"""

    def __init__(self, document):
        """Hold the control state an earlier session saved"""
        self.document = document

    async def save(self, module, filename, data, **kwargs):
        """Record a save"""
        self.document = data

    async def load(self, module, filename):
        """Return what was saved"""
        return self.document


def _ohme_discovery_api(planned=None, control=True, held=False, **saved):
    """A MockOhmeAPI about to start with ohme_automatic on and a charger an earlier session held, stopped unless told; the clock is 23:30 on 22 August"""
    api = MockOhmeAPI()
    api.ohme_automatic = True
    api.ohme_control = control
    api.client.serial = "TEST-SERIAL-123"
    api.client._charge_session = {"mode": "STOPPED", "power": {"watt": 0}}
    _stub_run_network_calls(api)
    api._now_override = pytz.timezone("Europe/London").localize(datetime.datetime(2026, 8, 22, 23, 30))
    document = {"control_enabled": True, "held": {} if held is None else {"TEST-SERIAL-123": held}}
    document.update(saved)
    api.base.components.components["storage"] = _OhmeStorage(document)
    if planned is not None:
        api.states[("binary_sensor.predbat_car_charging_slot", "planned")] = planned
    return api


OHME_WINDOW_NOW = _ohme_plan_window(datetime.datetime(2026, 8, 22, 23, 0), datetime.datetime(2026, 8, 23, 1, 0))


def _ohme_new_plan(api):
    """Publish a car plan from a new cycle, so one newer than any car number given so far"""
    api.base.now_utc += datetime.timedelta(minutes=5)
    api.base.car_plan_published = api.base.now_utc


def _ohme_sent(api):
    """The commands sent to the charger since the last call, by name"""
    names = (("/stop", "pause"), ("/resume", "resume"), ("max-charge?enabled=true", "max charge on"), ("max-charge?enabled=false", "max charge off"))
    return [name for path in _ohme_requests(api) for ending, name in names if path.endswith(ending)]


def _test_ohme_discovery_ids_match(my_predbat=None):
    """The device_id control asks the coordinator about is the one reported, and there is none before the serial"""
    print("**** Running test_ohme_discovery_ids_match ****")
    api = MockOhmeAPI()
    key, client = api.charger_control_chargers()[0]
    assert api.charger_control_device_id(key, client) is None
    api.client.serial = "TEST-SERIAL-123"
    charger = api.build_discovery()["chargers"][0]
    key, client = api.charger_control_chargers()[0]
    assert api.charger_control_device_id(key, client) == charger["device_id"] == "ohme:TEST-SERIAL-123"
    assert charger["connection"] == "cloud", charger
    return 0


def _test_ohme_held_charger_waits_for_new_plan(my_predbat=None):
    """After a restart a stopped charger is neither started nor stopped from the plan of the earlier run, then follows the first new one"""
    print("**** Running test_ohme_held_charger_waits_for_new_plan ****")
    for planned, expected in (([OHME_WINDOW_NOW], "max charge on"), ([], "pause")):
        api = _ohme_discovery_api(planned)
        for seconds in (0, 60, 120):
            run_async(api.run(seconds, seconds == 0))
            assert _ohme_sent(api) == [] and _ohme_held(api) is False, f"{planned} at {seconds}: the plan is an earlier run's"
        assert api.base.components.coordinator.charger_car("ohme", "ohme:TEST-SERIAL-123")[0] == 0
        _ohme_new_plan(api)
        run_async(api.run(180, False))
        assert _ohme_sent(api) == [expected], planned
    return 0


def _test_ohme_opt_in_retried_until_done(my_predbat=None):
    """A charger found only after the first cycle is still registered, once, and left alone until then"""
    print("**** Running test_ohme_opt_in_retried_until_done ****")
    api = _ohme_discovery_api([OHME_WINDOW_NOW])
    coordinator = api.base.components.coordinator
    opt_ins = []
    allow = coordinator.allow_automatic_chargers

    def record(name, **options):
        """Note each opt-in"""
        opt_ins.append((name, options))
        return allow(name, **options)

    coordinator.allow_automatic_chargers = record
    api.client.serial = ""
    _ohme_new_plan(api)
    for seconds in (0, 60):
        run_async(api.run(seconds, seconds == 0))
    assert opt_ins == [] and "num_cars" not in api.args
    assert _ohme_sent(api) == [] and _ohme_held(api) is False, "not told its car, so left as it is"

    api.client.serial = "TEST-SERIAL-123"
    for seconds in (1800, 1860, 1920):
        run_async(api.run(seconds, False))
    assert opt_ins == [("ohme", {"first": True, "keep_user_settings": ("car_charging_now",), "keep_resolved_user_settings": ("car_charging_energy",)})], opt_ins
    assert api.args["num_cars"] == 1 and api.args["car_charging_planned"] == ["binary_sensor.predbat_ohme_connected"], api.args
    assert api.args["car_charging_soc"] == ["sensor.predbat_ohme_battery_percent"], api.args
    assert _ohme_sent(api) == [], "the plan is from before it had a car"
    _ohme_new_plan(api)
    run_async(api.run(1980, False))
    assert _ohme_sent(api) == ["max charge on"]
    return 0


def _test_ohme_not_told_is_handed_back(my_predbat=None):
    """Every way of handing the charger back works while the Ohme has not been told its car, and nothing else is sent"""
    print("**** Running test_ohme_not_told_is_handed_back ****")

    def start(octopus=None, control=True, args=None, guest=False, **saved):
        """Run two cycles inside a planned window with the opt-in never done, returning the api"""
        api = _ohme_discovery_api([OHME_WINDOW_NOW], control=control, **saved)
        api.automatic_config = _discovery_async_noop
        api.args.update(args or {})
        api.charger_control_guest = guest
        if octopus:
            api.base.components.components["octopus"] = MockOctopusComponent(IOG_TARIFF, {"device": octopus})
        _ohme_new_plan(api)
        run_async(api.run(0, True))
        run_async(api.run(60, False))
        assert api.discovery_charger_car("ohme:TEST-SERIAL-123") is None
        return api

    api = start()
    assert _ohme_sent(api) == [] and _ohme_held(api) is False, "it would be started if it followed car 0 by position"

    released = ["resume", "max charge off"]
    for why, api, expected in (
        ("read only", start(args={"set_read_only": True}), released),
        ("ohme_control off", start(control=False), released),
        ("guest charging", start(guest=True), released),
        ("Octopus drives the car", start(octopus=IOG_DEVICE_CAR), released),
        ("Octopus drives the Ohme", start(octopus=IOG_DEVICE_OHME), ["resume"]),
        ("Octopus drives the Ohme, on max charge", start(octopus=IOG_DEVICE_OHME, held=True), ["max charge off"]),
    ):
        assert _ohme_sent(api) == expected, why
        assert not api.charger_control_state and api.base.components.get_component("storage").document["held"] == {}, why

    # A hold for an export that an earlier session started runs to its end, then is handed back
    for control in (True, False):
        hold = {"car": 0, "end": "2026-08-22T23:00:00+00:00", "saved": {"was_paused": False}, "stopped": True, "warned": False}
        api = start(control=control, held=None, force_holds={"TEST-SERIAL-123": hold}, args={"car_charging_cancel_for_export": True})
        assert _ohme_sent(api) == [] and list(api.charger_control_force_holds) == ["TEST-SERIAL-123"], control
        api._now_override += datetime.timedelta(hours=1)
        run_async(api.run(120, False))
        assert _ohme_sent(api) == ["resume"], control
        api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 0}}
        run_async(api.run(180, False))
        assert _ohme_sent(api) == [] and not api.charger_control_force_holds, control
    return 0


def _test_ohme_no_coordinator(my_predbat=None):
    """With no coordinator the user is told once, nothing is configured, and control follows car 0 as it always has"""
    print("**** Running test_ohme_no_coordinator ****")
    api = _ohme_discovery_api([OHME_WINDOW_NOW])
    api.base.components.coordinator = None
    run_async(api.run(0, True))
    assert _ohme_sent(api) == ["max charge on"] and _ohme_held(api) is True
    api.client._charge_session = {"mode": "MAX_CHARGE", "power": {"watt": 7000}}
    for seconds in (60, 120):
        run_async(api.run(seconds, False))
    assert _ohme_sent(api) == []
    warning = "Warn: Ohme API: automatic configuration needs the discovery coordinator, which is not available - no charger is configured"
    assert api.log_messages.count(warning) == 1, api.log_messages
    assert not [arg for arg in api.args if arg == "num_cars" or arg.startswith("car_charging")], api.args
    return 0


def _test_ohme_automatic_off_is_not_opted_in(my_predbat=None):
    """With ohme_automatic off the charger is reported but given no car, and one an earlier session held is released at once"""
    print("**** Running test_ohme_automatic_off_is_not_opted_in ****")
    api = _ohme_discovery_api([OHME_WINDOW_NOW])
    api.ohme_automatic = False
    run_async(api.run(0, True))
    run_async(api.run(60, False))
    coordinator = api.base.components.coordinator
    assert coordinator.reports["ohme"]["automatic"] is False and coordinator.chargers == {}
    assert not api.charger_control_discovery and "num_cars" not in api.args
    assert _ohme_sent(api) == ["resume", "max charge off"] and not api.charger_control_state
    return 0


def _ohme_beside_wallbox(coordinator):
    """Hand over a Wallbox charger, as its own integration does"""
    coordinator.allow_automatic_chargers("wallbox")
    entities = {name: {"entity_id": spec["entity_id"].replace("ohme", "wallbox"), "access": "r"} for name, spec in CHARGER_DISCOVERY_ENTITY_SPEC.items()}
    coordinator.report("wallbox", {"automatic": True, "chargers": [charger_record("wallbox:1", serves_cars=["wallbox:1:car"], entities=entities)]})


def _test_ohme_energy_kept_line(my_predbat=None):
    """Start-up says the user's car_charging_energy is kept only where it is: with the Ohme alone, not beside a Wallbox in either start order"""
    print("**** Running test_ohme_energy_kept_line ****")
    kept = "Info: apps.yaml sets 'car_charging_energy: sensor.user_energy' - keeping your apps.yaml setting rather than auto-discovering '['{}']'".format(ENERGY_TODAY_ENTITY)
    both = [ENERGY_TODAY_ENTITY, "sensor.predbat_wallbox_energy_today"]
    for order, energy, lines in ((["ohme"], "sensor.user_energy", [kept]), (["ohme", "wallbox"], both, []), (["wallbox", "ohme"], both, [])):
        api = _ohme_discovery_api(control=False, held=None)
        api.args["car_charging_energy"] = "sensor.user_energy"
        api.base.args_from_apps_yaml["car_charging_energy"] = "sensor.user_energy"
        for name in order:
            if name == "ohme":
                run_async(api.run(0, True))
            else:
                _ohme_beside_wallbox(api.base.components.coordinator)
        # As Predbat's start up does once every integration has started
        api.base.components.coordinator.configure()
        assert api.args["car_charging_energy"] == energy, (order, api.args)
        assert [line for line in api.log_messages if "car_charging_energy" in line] == lines, (order, api.log_messages)
    return 0


def _test_ohme_waits_until_it_is_car_0(my_predbat=None):
    """While the coordinator cannot make the Ohme car 0 nothing is wired to car 0, which is still another charger's, and it is not repeated in the log"""
    print("**** Running test_ohme_waits_until_it_is_car_0 ****")

    def fail(*args, **kwargs):
        """Stand-in for a step that fails"""
        raise RuntimeError("not today")

    # A setting that cannot be written, which undoes the pass, and a report that is not filed
    for broken in ("set_arg", "report"):
        api = _ohme_discovery_api(control=False, held=None)
        coordinator = api.base.components.coordinator
        _ohme_beside_wallbox(coordinator)
        before = dict(api.args)
        with patch.object(api.base if broken == "set_arg" else coordinator, broken, side_effect=fail):
            for seconds in (0, 60, 120, 180):
                run_async(api.run(seconds, seconds == 0))
        assert api.args == before, (broken, api.args)
        assert not [line for line in api.log_messages if "Registered the Ohme" in line], (broken, api.log_messages)
        assert len([line for line in api.log_messages if "automatic car configuration failed" in line]) == (1 if broken == "set_arg" else 0), (broken, api.log_messages)

        # The next cycle registers it, and the wiring still owed follows on the next poll
        run_async(api.run(240, False))
        assert coordinator.charger_car("ohme", "ohme:TEST-SERIAL-123")[0] == 0 and coordinator.charger_car("wallbox", "wallbox:1")[0] == 1
        assert api.args["car_charging_soc"] == ["sensor.predbat_ohme_battery_percent"], (broken, api.args)
        assert api.args["octopus_intelligent_slot"] == "binary_sensor.predbat_ohme_slot_active", (broken, api.args)
        run_async(api.run(300, False))
        assert len([line for line in api.log_messages if "Registered the Ohme" in line]) == 1, (broken, api.log_messages)
    return 0


def _test_ohme_slots_wired_after_its_car(my_predbat=None):
    """Joining after another charger, the Ohme's slots are car 0's plan only once that charger has moved to car 1"""
    print("**** Running test_ohme_slots_wired_after_its_car ****")
    api = _ohme_discovery_api(control=False, held=None)
    coordinator = api.base.components.coordinator
    _ohme_beside_wallbox(coordinator)
    assert coordinator.charger_car("wallbox", "wallbox:1")[0] == 0
    cars = []
    set_arg = api.set_arg

    def record(arg, value):
        """Note the Wallbox's car when the slots are wired"""
        if arg == "octopus_intelligent_slot":
            cars.append((value, coordinator.charger_car("wallbox", "wallbox:1")[0]))
        set_arg(arg, value)

    api.set_arg = record
    run_async(api.run(0, True))
    assert cars == [("binary_sensor.predbat_ohme_slot_active", 1)], cars
    return 0


# ============================================================================
# Event Handler Tests
# ============================================================================

def _test_ohme_select_event_handler_target_time(my_predbat=None):
    """Test select_event_handler for target_time"""
    print("**** Running test_ohme_select_event_handler_target_time ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"id": "RULE-TIME", "targetTime": 25200}  # 07:00

    # Call select_event_handler with valid target time
    run_async(api.select_event_handler("select.predbat_ohme_target_time", "08:30"))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PATCH", f"Expected PATCH request, got {request['method']}"
    assert "/v2/users/me/charge-rules/RULE-TIME" in request["url"], f"Expected charge-rules URL, got {request['url']}"
    assert request["data"]["targetTime"] == 30600, f"Expected targetTime=30600 (08:30) in the body, got {request['data']}"

    # Verify log message
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Set target time to 08:30" in api.log_messages[0], f"Expected target time log, got {api.log_messages[0]}"

    print("PASS: select_event_handler correctly handles target_time")
    return 0


def _test_ohme_select_event_handler_invalid_time(my_predbat=None):
    """Test select_event_handler with invalid target_time"""
    print("**** Running test_ohme_select_event_handler_invalid_time ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"targetTime": 25200}

    # Call select_event_handler with invalid target time (not in OPTIONS_TIME)
    run_async(api.select_event_handler("select.predbat_ohme_target_time", "25:99"))

    # Verify no request was made
    assert len(api.client.request_log) == 0, f"Expected 0 requests, got {len(api.client.request_log)}"

    # Verify warning log message
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Invalid target time value" in api.log_messages[0], f"Expected invalid time warning, got {api.log_messages[0]}"

    print("PASS: select_event_handler correctly rejects invalid target_time")
    return 0


def _test_ohme_number_event_handler_target_soc(my_predbat=None):
    """Test number_event_handler for target_soc"""
    print("**** Running test_ohme_number_event_handler_target_soc ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"id": "RULE-80", "targetPercent": 80}

    # Call number_event_handler with valid target SoC
    run_async(api.number_event_handler("number.predbat_ohme_target_percent", 90))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PATCH", f"Expected PATCH request, got {request['method']}"
    assert request["data"]["targetPercent"] == 90, f"Expected targetPercent=90 in the body, got {request['data']}"

    print("PASS: number_event_handler correctly handles target_soc")
    return 0


def _test_ohme_number_event_handler_matches_published_entities(my_predbat=None):
    """Test every number entity published by publish_data is accepted by number_event_handler"""
    print("**** Running test_ohme_number_event_handler_matches_published_entities ****")

    # Publish the full entity set so we test against the real entity names rather than
    # hand-written ones - a mismatch between publish_data and the handler silently drops
    # the user's change, which is how number.predbat_ohme_target_percent was left inert
    api = MockOhmeAPI()
    api.client._charge_session = {
        "mode": "SMART_CHARGE",
        "power": {"watt": 7200, "amp": 32, "volt": 230},
        "appliedRule": {"targetPercent": 80, "targetTime": 25200},
        "batterySoc": {"wh": 15000, "percent": 75},
        "allSessionSlots": [],
    }
    api.client._next_session = {"id": "NEXT-80", "targetPercent": 80, "targetTime": 25200}
    api.client._last_rule = {"id": "RULE-80", "targetPercent": 80, "preconditioningEnabled": True, "preconditionLengthMins": 30}
    api.client._cars = [{"name": "Tesla Model 3"}]
    run_async(api.publish_data())

    published = [entity_id for entity_id in api.dashboard_items if entity_id.startswith("number.")]
    assert published, "Expected publish_data to publish at least one number entity"
    assert "number.predbat_ohme_target_percent" in published, f"Expected target percent entity to be published, got {published}"

    # Every published number entity must reach the API when changed
    for entity_id in published:
        api.client.request_log = []
        run_async(api.number_event_handler(entity_id, 50))
        assert len(api.client.request_log) == 1, f"Entity {entity_id} is published but number_event_handler made {len(api.client.request_log)} requests - it is not wired up"

    # Specifically check the target percent value reaches the rule
    api.client.request_log = []
    run_async(api.number_event_handler("number.predbat_ohme_target_percent", 65))
    assert api.client.request_log[0]["data"]["targetPercent"] == 65, f"Expected targetPercent=65 in the body, got {api.client.request_log[0]}"

    print(f"PASS: all {len(published)} published number entities are handled")
    return 0


def _test_ohme_number_event_handler_target_soc_invalid(my_predbat=None):
    """Test number_event_handler with invalid target_soc"""
    print("**** Running test_ohme_number_event_handler_target_soc_invalid ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"targetPercent": 80}

    # Test with value > 100
    run_async(api.number_event_handler("number.predbat_ohme_target_percent", 150))

    # Verify no request was made
    assert len(api.client.request_log) == 0, f"Expected 0 requests, got {len(api.client.request_log)}"

    # Verify warning log
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Invalid target SoC value" in api.log_messages[0], f"Expected invalid SoC warning, got {api.log_messages[0]}"

    print("PASS: number_event_handler correctly rejects invalid target_soc")
    return 0


def _test_ohme_number_event_handler_preconditioning(my_predbat=None):
    """Test number_event_handler for preconditioning"""
    print("**** Running test_ohme_number_event_handler_preconditioning ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"id": "RULE-9", "preconditioningEnabled": False, "preconditionLengthMins": 30}

    # Call number_event_handler with preconditioning length
    run_async(api.number_event_handler("number.predbat_ohme_preconditioning", 45))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PATCH", f"Expected PATCH request, got {request['method']}"
    assert request["data"]["preconditioning"]["lengthMins"] == 45, f"Expected preconditioning lengthMins=45, got {request['data']}"
    assert request["data"]["preconditioning"]["enabled"] is True, f"Expected preconditioning enabled=True, got {request['data']}"

    # Verify log message
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Set preconditioning length to 45 mins" in api.log_messages[0], f"Expected preconditioning log, got {api.log_messages[0]}"

    print("PASS: number_event_handler correctly handles preconditioning")
    return 0


def _test_ohme_number_event_handler_preconditioning_off(my_predbat=None):
    """Test number_event_handler for preconditioning set to 0 (off)"""
    print("**** Running test_ohme_number_event_handler_preconditioning_off ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"preconditioningEnabled": True, "preconditionLengthMins": 30}

    # Call number_event_handler with 0 to disable preconditioning
    run_async(api.number_event_handler("number.predbat_ohme_preconditioning", 0))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"

    # Verify log message
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Set preconditioning to off" in api.log_messages[0], f"Expected preconditioning off log, got {api.log_messages[0]}"

    print("PASS: number_event_handler correctly handles preconditioning off")
    return 0


def _test_ohme_number_event_handler_preconditioning_invalid(my_predbat=None):
    """Test number_event_handler with invalid preconditioning value"""
    print("**** Running test_ohme_number_event_handler_preconditioning_invalid ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}
    api.client._last_rule = {"preconditioningEnabled": False}

    # Call number_event_handler with invalid value
    run_async(api.number_event_handler("number.predbat_ohme_preconditioning", "invalid"))

    # Verify no request was made
    assert len(api.client.request_log) == 0, f"Expected 0 requests, got {len(api.client.request_log)}"

    # Verify warning log
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Invalid preconditioning value" in api.log_messages[0], f"Expected invalid value warning, got {api.log_messages[0]}"

    print("PASS: number_event_handler correctly rejects invalid preconditioning")
    return 0


def _test_ohme_switch_event_handler_max_charge_on(my_predbat=None):
    """Test switch_event_handler for max_charge turn_on"""
    print("**** Running test_ohme_switch_event_handler_max_charge_on ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "SMART_CHARGE"}

    # Call switch_event_handler to turn on max charge
    run_async(api.switch_event_handler("switch.predbat_ohme_max_charge", "turn_on"))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PUT", f"Expected PUT request, got {request['method']}"
    assert "enabled=true" in request["url"], f"Expected enabled=true, got {request['url']}"

    print("PASS: switch_event_handler correctly handles max_charge turn_on")
    return 0


def _test_ohme_switch_event_handler_max_charge_off(my_predbat=None):
    """Test switch_event_handler for max_charge turn_off"""
    print("**** Running test_ohme_switch_event_handler_max_charge_off ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data
    api.client._charge_session = {"mode": "MAX_CHARGE"}

    # Call switch_event_handler to turn off max charge
    run_async(api.switch_event_handler("switch.predbat_ohme_max_charge", "turn_off"))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PUT", f"Expected PUT request, got {request['method']}"
    assert "enabled=false" in request["url"], f"Expected enabled=false, got {request['url']}"

    print("PASS: switch_event_handler correctly handles max_charge turn_off")
    return 0


def _test_ohme_switch_event_handler_approve_charge(my_predbat=None):
    """Test switch_event_handler for approve_charge"""
    print("**** Running test_ohme_switch_event_handler_approve_charge ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data - status must be PENDING_APPROVAL
    api.client._charge_session = {"mode": "PENDING_APPROVAL"}

    # Call switch_event_handler to approve charge
    run_async(api.switch_event_handler("switch.predbat_ohme_approve_charge", "turn_on"))

    # Verify request was made
    assert len(api.client.request_log) == 1, f"Expected 1 request, got {len(api.client.request_log)}"
    request = api.client.request_log[0]
    assert request["method"] == "PUT", f"Expected PUT request, got {request['method']}"
    assert "approve?approve=true" in request["url"], f"Expected approve?approve=true, got {request['url']}"

    # Verify log message
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "Approved charge" in api.log_messages[0], f"Expected approved charge log, got {api.log_messages[0]}"

    print("PASS: switch_event_handler correctly handles approve_charge")
    return 0


def _test_ohme_switch_event_handler_approve_charge_wrong_status(my_predbat=None):
    """Test switch_event_handler for approve_charge with wrong status"""
    print("**** Running test_ohme_switch_event_handler_approve_charge_wrong_status ****")

    # Create mock OhmeAPI
    api = MockOhmeAPI()

    # Setup client with test data - status is NOT PENDING_APPROVAL
    api.client._charge_session = {"mode": "SMART_CHARGE", "power": {"watt": 7200}}

    # Call switch_event_handler to approve charge
    run_async(api.switch_event_handler("switch.predbat_ohme_approve_charge", "turn_on"))

    # Verify no request was made
    assert len(api.client.request_log) == 0, f"Expected 0 requests, got {len(api.client.request_log)}"

    # Verify warning log
    assert len(api.log_messages) == 1, f"Expected 1 log message, got {len(api.log_messages)}"
    assert "not pending approval" in api.log_messages[0], f"Expected not pending approval warning, got {api.log_messages[0]}"

    print("PASS: switch_event_handler correctly rejects approve_charge when not pending")
    return 0


# ============================================================================
# Discovery Catalogue Tests (build_discovery, refresh_discovery)
# ============================================================================
#
# Task 8: the Ohme reporter is what proves the charger-and-car split the discovery catalogue
# design rests on - one charger record and one car record, cross-linked in both directions, with
# the car carrying a genuine identity when Ohme's own account data knows the vehicle and a stub
# otherwise. MockOhmeAPI's own states dict stands in for the state store here, exactly as
# _ohme_control_api() already stages entries in it for the control tests above -
# MockOhmeAPI.dashboard_item() does not feed published entities back into get_state_wrapper() the
# way the real ComponentBase/PredBat one does (see output.py's dashboard_item(), which calls
# set_state_wrapper()), so a test that needs build_discovery()'s entity-existence check to see an
# entity as published stages it into api.states directly.
# ============================================================================


def _stage_all_discovery_entities(api):
    """Publish every charger and car discovery entity into the mock state store."""
    for descriptor in CHARGER_DISCOVERY_ENTITY_SPEC.values():
        api.states[(descriptor["entity_id"], None)] = "on"
    for descriptor in CAR_DISCOVERY_ENTITY_SPEC.values():
        api.states[(descriptor["entity_id"], None)] = "on"


def _known_vehicle():
    """One realistic Ohme "cars" API entry, matching MOCK_DEVICE_INFO_RESPONSE's shape."""
    return {
        "id": "car-123",
        "name": "Tesla Model 3",
        "model": {
            "make": "Tesla",
            "modelName": "Model 3",
            "availableFromYear": 2017,
            "brand": {"name": "Tesla"},
        },
    }


async def _discovery_async_noop(*args, **kwargs):
    """Stand in for a network-facing async call whose real return value a run()-level discovery test does not depend on."""
    return None


def _stub_run_network_calls(api):
    """Replace run()'s network-facing async calls with no-ops, so a discovery test can drive a real run() cycle without touching the network."""
    api.client.async_update_device_info = _discovery_async_noop
    api.client.async_get_charge_session = _discovery_async_noop
    api.publish_data = _discovery_async_noop
    api.update_success_timestamp = lambda: None


def _test_ohme_build_discovery_charger_and_car_split(my_predbat=None):
    """One charger record and one car record are produced, cross-linked in both directions"""
    print("**** Running test_ohme_build_discovery_charger_and_car_split ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    assert len(report["chargers"]) == 1, f"Expected exactly one charger record, got {len(report['chargers'])}"
    assert len(report["cars"]) == 1, f"Expected exactly one car record, got {len(report['cars'])}"
    charger = report["chargers"][0]
    car = report["cars"][0]
    assert charger["device_id"] == "ohme:TEST-SERIAL-123", f"Unexpected charger device_id: {charger['device_id']}"
    assert car["charged_by"] == charger["device_id"], f"car.charged_by should point back at the charger, got {car.get('charged_by')}"
    assert charger["serves_cars"] == [car["device_id"]], f"charger.serves_cars should list the car, got {charger.get('serves_cars')}"

    print("PASS: build_discovery produces one charger and one car record, cross-linked in both directions")
    return 0


def _test_ohme_build_discovery_stub_car_when_no_vehicle(my_predbat=None):
    """With no vehicle known the car record is a stub - device_id "ohme:{serial}:car", flags ["stub"]"""
    print("**** Running test_ohme_build_discovery_stub_car_when_no_vehicle ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    api.client._cars = []
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    car = report["cars"][0]
    assert car["device_id"] == "ohme:TEST-SERIAL-123:car", f"Unexpected stub device_id: {car['device_id']}"
    assert car.get("flags") == ["stub"], f"Expected flags ['stub'] for a stub car, got {car.get('flags')}"
    assert "info" not in car, f"Expected no info for a stub car, got {car.get('info')}"

    print("PASS: with no vehicle known, build_discovery stubs the car with flags ['stub']")
    return 0


def _test_ohme_stub_car_round_trips_validation(my_predbat=None):
    """A stub car keeps its stub flag through the real Coordinator, with nothing logged (GH#5849).

    The marker used to be info.stub True; info only holds strings, so validation dropped it and logged
    a warning on every report filed, while the build-level test above still passed.
    """
    print("**** Running test_ohme_stub_car_round_trips_validation ****")

    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    api.client._cars = []
    _stage_all_discovery_entities(api)

    base = SharedMockBase()
    logs = []
    coordinator = Coordinator(base)
    coordinator.log = logs.append
    coordinator.report("ohme", api.build_discovery())

    car = coordinator.reports["ohme"]["cars"][0]
    assert car.get("flags") == ["stub"], f"stub flag lost in validation: {car}"
    assert not [line for line in logs if line.startswith("Warn")], f"validation warned about the Ohme report: {logs}"

    print("PASS: a stub car keeps its stub flag through the real Coordinator")
    return 0


def _test_ohme_build_discovery_known_vehicle(my_predbat=None):
    """With a vehicle known the car carries its make and model and a non-stub device_id"""
    print("**** Running test_ohme_build_discovery_known_vehicle ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    api.client._cars = [_known_vehicle()]
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    car = report["cars"][0]
    assert car["device_id"] == "ohme:car-123", f"Unexpected car device_id: {car['device_id']}"
    assert car["info"].get("make") == "Tesla", f"Expected info.make 'Tesla', got {car.get('info')}"
    assert car["info"].get("model") == "Model 3", f"Expected info.model 'Model 3', got {car.get('info')}"
    assert "stub" not in car["info"], f"Expected no info.stub for a known vehicle, got {car.get('info')}"

    print("PASS: with a vehicle known, build_discovery reports its make/model and a non-stub device_id")
    return 0


def _test_ohme_build_discovery_vehicle_from_real_client_parse(my_predbat=None):
    """The non-stub car path works against data parsed by the real client, not a hand-built _cars list"""
    print("**** Running test_ohme_build_discovery_vehicle_from_real_client_parse ****")

    api = MockOhmeAPI()
    # async_update_device_info() is the real OhmeApiClient method, parsing MockOhmeApiClient's
    # canned /v1/users/me/account response (MOCK_DEVICE_INFO_RESPONSE) exactly as it would parse a
    # real Ohme API response - nothing about _cars is hand-built here.
    run_async(api.client.async_update_device_info())
    _stage_all_discovery_entities(api)

    assert api.client.serial == "TEST-SERIAL-123", f"Expected the real parse to set serial, got {api.client.serial}"
    assert len(api.client._cars) == 1, f"Expected the real parse to populate one car, got {api.client._cars}"

    report = api.build_discovery()

    car = report["cars"][0]
    assert car["device_id"] == "ohme:car-123", f"Unexpected car device_id from real client parse: {car['device_id']}"
    assert car["info"].get("make") == "Tesla", f"Expected info.make 'Tesla' from real client parse, got {car.get('info')}"
    assert car["info"].get("model") == "Model 3", f"Expected info.model 'Model 3' from real client parse, got {car.get('info')}"

    print("PASS: the non-stub car path works end to end against data the real client parsed")
    return 0


def _test_ohme_build_discovery_entities_split_by_record(my_predbat=None):
    """Charger entities land on the charger record, car entities land on the car record"""
    print("**** Running test_ohme_build_discovery_entities_split_by_record ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    charger_entities = set(report["chargers"][0]["entities"])
    car_entities = set(report["cars"][0]["entities"])

    assert charger_entities == set(CHARGER_DISCOVERY_ENTITY_SPEC), f"Unexpected charger entities: {charger_entities}"
    assert car_entities == set(CAR_DISCOVERY_ENTITY_SPEC), f"Unexpected car entities: {car_entities}"
    assert "car_charging_planned" in charger_entities and "car_charging_planned" not in car_entities, "car_charging_planned should be a charger fact"
    assert "car_charging_soc" in car_entities and "car_charging_soc" not in charger_entities, "car_charging_soc should be a car fact"
    assert report["chargers"][0]["entities"]["car_charging_planned"]["entity_id"] == "binary_sensor.predbat_ohme_connected"
    assert report["cars"][0]["entities"]["car_charging_soc"]["entity_id"] == "sensor.predbat_ohme_battery_percent"

    print("PASS: charger and car entities are split into the correct record")
    return 0


def _test_ohme_build_discovery_entities_only_when_published(my_predbat=None):
    """The car's entities are reported only once they exist in the state store; the charger's are always all reported"""
    print("**** Running test_ohme_build_discovery_entities_only_when_published ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    # Only the connected sensor and the battery percent sensor have been published so far.
    api.states[("binary_sensor.predbat_ohme_connected", None)] = "on"
    api.states[("sensor.predbat_ohme_battery_percent", None)] = 75

    report = api.build_discovery()

    # The charger's own are fixed names and all reported: one short of them, it would be left waiting for a car
    assert set(report["chargers"][0]["entities"]) == set(CHARGER_DISCOVERY_ENTITY_SPEC), f"Expected every charger entity, got {list(report['chargers'][0]['entities'])}"
    assert set(report["cars"][0]["entities"]) == {"car_charging_soc"}, f"Expected only car_charging_soc, got {list(report['cars'][0]['entities'])}"

    print("PASS: build_discovery reports the charger's entities, and the car's that exist in the state store")
    return 0


def _test_ohme_build_discovery_omits_unknown_ratings(my_predbat=None):
    """No ratings.max_power_kw is invented when this client parses no such field"""
    print("**** Running test_ohme_build_discovery_omits_unknown_ratings ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    assert "ratings" not in report["chargers"][0], f"Expected no fabricated ratings, got {report['chargers'][0].get('ratings')}"

    print("PASS: build_discovery reports no ratings rather than inventing a max_power_kw")
    return 0


def _test_ohme_build_discovery_records_automatic_flag(my_predbat=None):
    """The report's "automatic" flag mirrors self.ohme_automatic, and reporting is not gated on it"""
    print("**** Running test_ohme_build_discovery_records_automatic_flag ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)

    api.ohme_automatic = False
    report_off = api.build_discovery()
    api.ohme_automatic = True
    report_on = api.build_discovery()

    assert report_off["automatic"] is False, f"Expected automatic False, got {report_off['automatic']}"
    assert report_on["automatic"] is True, f"Expected automatic True, got {report_on['automatic']}"
    assert len(report_off["chargers"]) == 1 and len(report_off["cars"]) == 1, "A report should still be produced with ohme_automatic False"

    print("PASS: build_discovery records self.ohme_automatic and is produced regardless of its value")
    return 0


def _test_ohme_discovery_report_not_advanced_while_entities_incomplete(my_predbat=None):
    """
    A report built before publish_data() has ever run is replaced once the entities appear.

    The catalogue is allowed to describe an incomplete charger - what Ohme knows so far is worth
    recording - but it must never be STUCK describing one. refresh_discovery() compares the whole
    report rather than a snapshot key, so the partial report files, and the complete one that
    follows differs from it and replaces it. An unchanged cycle must file nothing, or every
    install would churn the catalogue once a minute.
    """
    print("**** Running test_ohme_discovery_report_not_advanced_while_entities_incomplete ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    api.refresh_discovery()

    assert len(reports) == 1, f"Expected the partial report to be filed, got {len(reports)}"
    assert not reports[0]["cars"][0].get("entities"), "The first report should carry no car entities - none are published yet"

    _stage_all_discovery_entities(api)
    api.refresh_discovery()

    assert len(reports) == 2, f"Expected the completed report to replace the partial one, got {len(reports)}"
    assert len(reports[1]["chargers"][0]["entities"]) == len(CHARGER_DISCOVERY_ENTITY_SPEC), "The second report should carry every charger entity"
    assert len(reports[1]["cars"][0]["entities"]) == len(CAR_DISCOVERY_ENTITY_SPEC), "The second report should carry every car entity"

    api.refresh_discovery()

    assert len(reports) == 2, f"An unchanged cycle must not re-file the report, got {len(reports)}"

    print("PASS: a partial report is replaced once the charger and car entities are published, then stops churning")
    return 0


def _test_ohme_discovery_report_failure_contained_and_retried(my_predbat=None):
    """A build_discovery failure must not propagate, and is retried the next time it is called"""
    print("**** Running test_ohme_discovery_report_failure_contained_and_retried ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)
    real_build_discovery = api.build_discovery
    api.build_discovery = MagicMock(side_effect=Exception("boom"))
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    api.refresh_discovery()

    assert not reports, "No report should have been recorded on the failing attempt"
    assert api._discovery_report is None, "A failed report must not be marked as reported"
    assert any("failed to report discovery" in msg for msg in api.log_messages), f"Expected a warning log, got {api.log_messages}"

    api.build_discovery = real_build_discovery
    api.refresh_discovery()

    assert len(reports) == 1, f"Expected the retried report to succeed, got {len(reports)} reports"
    assert api._discovery_report is not None, "The marker should advance once the retried report succeeds"

    print("PASS: a build_discovery failure is contained and retried on the next call, not lost forever")
    return 0


def _test_ohme_discovery_report_retried_via_unconditional_run_call(my_predbat=None):
    """
    A build_discovery failure on the very first run() cycle is retried on a later, unchanging
    cycle via run()'s unconditional call to refresh_discovery() - not lost for the life of
    the process, even though the automatic_config() it sits beside is not run again once done.
    """
    print("**** Running test_ohme_discovery_report_retried_via_unconditional_run_call ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    _stage_all_discovery_entities(api)
    _stub_run_network_calls(api)

    real_build_discovery = api.build_discovery
    api.build_discovery = MagicMock(side_effect=Exception("boom"))
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    result1 = run_async(api.run(seconds=0, first=True))

    assert result1 is True, "run() should still succeed on a cycle where only the discovery report fails"
    assert not reports, f"No report should have succeeded on the failing first cycle, got {len(reports)}"
    assert api._discovery_report is None, "A failed report must not be marked as reported"

    api.build_discovery = real_build_discovery
    result2 = run_async(api.run(seconds=600, first=False))

    assert result2 is True, "run() should succeed on the retried cycle"
    assert len(reports) == 1, f"Expected exactly one successful report after the retry, got {len(reports)}"
    assert api._discovery_report is not None, "The marker should have advanced once the retried report succeeded"

    print("PASS: a first-cycle build_discovery failure is retried on a later cycle via run()'s unconditional call")
    return 0


def _test_ohme_discovery_report_produced_when_automatic_false(my_predbat=None):
    """
    An installation running ohme_automatic: false - precisely the manually-configured
    installation a discovery catalogue most wants to describe - still gets a discovery report from
    a real run() cycle, even though automatic_config() is gated on ohme_automatic and never runs.
    """
    print("**** Running test_ohme_discovery_report_produced_when_automatic_false ****")

    api = MockOhmeAPI()
    api.client.serial = "TEST-SERIAL-123"
    api.ohme_automatic = False
    _stage_all_discovery_entities(api)
    _stub_run_network_calls(api)
    automatic_config_calls = []

    async def _mock_automatic_config():
        """Record that automatic_config() was called, without performing its real apps.yaml wiring."""
        automatic_config_calls.append(True)

    api.automatic_config = _mock_automatic_config
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    result = run_async(api.run(seconds=0, first=True))

    assert result is True, "run() should succeed"
    assert not automatic_config_calls, "automatic_config() must not run when ohme_automatic is False"
    assert len(reports) == 1, f"Expected exactly one discovery report even with ohme_automatic False, got {len(reports)}"
    assert reports[0].get("automatic") is False, f"Expected the report to record automatic False, got {reports[0].get('automatic')}"
    assert api._discovery_report is not None, "The marker should have advanced once the report succeeded"

    print("PASS: run() reports to the discovery catalogue even when ohme_automatic is False")
    return 0


def _test_ohme_discovery_report_skipped_before_serial_known(my_predbat=None):
    """
    A real run() cycle with no serial yet - the charger's very first cycle, before
    async_update_device_info() has ever identified it - must not report at all: no charger record
    with a missing serial reaches the coordinator.

    refresh_discovery() runs unconditionally every cycle (see run()'s comment on why), so what
    stops it firing too early is
    build_discovery()'s own falsy-serial guard returning None - every identity in both records is
    derived from the serial, so there is nothing to describe until it arrives.
    MockOhmeApiClient's serial defaults to "" (OhmeApiClient.__init__), matching the real state
    before the account has ever been fetched, so this test deliberately never sets it.
    """
    print("**** Running test_ohme_discovery_report_skipped_before_serial_known ****")

    api = MockOhmeAPI()
    assert not api.client.serial, f"Expected the client to start with no serial, got {api.client.serial!r}"
    _stub_run_network_calls(api)
    reports = []
    api.report_discovery = lambda report: reports.append(report)

    result = run_async(api.run(seconds=0, first=True))

    assert result is True, "run() should still succeed on a cycle with no serial yet"
    assert api.build_discovery() is None, "build_discovery() must return None before the client has a serial"
    assert not reports, f"No report should reach the coordinator before the serial is known, got {reports}"
    assert api._discovery_report is None, "The marker must not advance before the serial is known"

    print("PASS: run() does not report to the discovery catalogue before the client's serial is known")
    return 0


def _test_ohme_build_discovery_round_trips_through_coordinator_and_redaction(my_predbat=None):
    """
    Feed build_discovery()'s output through the real Coordinator.report()/assemble() and then
    through the real Redactor, exactly as it will be at runtime.

    Checks two things: that nothing intended for a typed container was silently dropped by
    validation (the round-trip check that has caught a real bug in each of the previous
    reporters - a truncated option list, an integer dropped by a strings-only container, an
    identifier embedded in a transformed form), and that the redacted catalogue never publishes
    the Ohme login email in the clear in any form - see
    _test_ohme_build_discovery_never_leaks_login_email for that half in isolation, with more forms
    checked.
    """
    print("**** Running test_ohme_build_discovery_round_trips_through_coordinator_and_redaction ****")

    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    api = MockOhmeAPI()
    api.client.serial = "OHME-SERIAL-99887"
    api.client.device_info = {"model": "Home Pro"}
    api.client._cars = [_known_vehicle()]
    _stage_all_discovery_entities(api)

    report = api.build_discovery()

    coordinator = Coordinator(SharedMockBase())
    coordinator.report("ohme", report)
    cleaned = coordinator.reports["ohme"]

    failed = 0

    def check(condition, message):
        """Record one failed assertion, printing its message, without aborting the remaining checks."""
        nonlocal failed
        if not condition:
            print("ERROR: " + message)
            failed += 1

    charger = next(r for r in cleaned["chargers"] if r["device_id"] == "ohme:OHME-SERIAL-99887")
    check(charger.get("hardware_ids", {}).get("serial") == "OHME-SERIAL-99887", "serial dropped or altered by validation: {}".format(charger.get("hardware_ids")))
    check(charger.get("info", {}).get("vendor") == "Ohme", "vendor dropped by validation: {}".format(charger.get("info")))
    check(charger.get("info", {}).get("model") == "Home Pro", "model dropped by validation: {}".format(charger.get("info")))
    check(charger.get("serves_cars") == ["ohme:car-123"], "serves_cars dropped or altered by validation: {}".format(charger.get("serves_cars")))
    check(len(charger.get("entities", {})) == len(CHARGER_DISCOVERY_ENTITY_SPEC), "not every charger entity survived validation: {}".format(charger.get("entities")))

    car = next(r for r in cleaned["cars"] if r["device_id"] == "ohme:car-123")
    check(car.get("charged_by") == "ohme:OHME-SERIAL-99887", "charged_by dropped or altered by validation: {}".format(car.get("charged_by")))
    check(car.get("info", {}).get("make") == "Tesla", "make dropped by validation: {}".format(car.get("info")))
    check(car.get("info", {}).get("model") == "Model 3", "model dropped by validation: {}".format(car.get("info")))
    check(len(car.get("entities", {})) == len(CAR_DISCOVERY_ENTITY_SPEC), "not every car entity survived validation: {}".format(car.get("entities")))

    coordinator.assemble()
    catalogue_text = str(coordinator.catalogue())

    check("OHME-SERIAL-99887" in catalogue_text, "the serial should survive in the clear (it is hardware_ids, not a credential), but is missing from the redacted catalogue")
    check("car-123" in catalogue_text, "the vehicle id should survive in the clear, but is missing from the redacted catalogue")
    check("Tesla" in catalogue_text and "Model 3" in catalogue_text, "make/model should survive in the clear, but are missing from the redacted catalogue")
    check(api.client.email not in catalogue_text, "the Ohme login email appears in the clear in the redacted catalogue")

    if failed == 0:
        print("PASS: build_discovery round-trips through the real Coordinator and Redactor - nothing intended was dropped, and no login email leaked")
    return failed


def _test_ohme_build_discovery_never_leaks_login_email(my_predbat=None):
    """
    The Ohme login email must never enter the catalogue - not in info, not in a device_id, not
    embedded in an entity name - in any form, not just its raw string.

    build_discovery() never reads self.client.email/_password at all, so this is a regression
    guard: it fails loudly if a future change ever starts threading the login identifier into any
    field this reporter populates, checking the raw address, its case-folded form and its local
    part in isolation (the fragment most likely to survive a careless partial redaction).
    """
    print("**** Running test_ohme_build_discovery_never_leaks_login_email ****")

    api = MockOhmeAPI()
    api.email = "Driver@Example.com"
    api.client.email = "Driver@Example.com"
    api.client.serial = "TEST-SERIAL-123"
    api.client._cars = [_known_vehicle()]
    _stage_all_discovery_entities(api)

    report = api.build_discovery()
    report_text = str(report)

    email = api.client.email
    local_part = email.split("@")[0]

    assert email not in report_text, "the raw login email appears in build_discovery()'s output"
    assert email.lower() not in report_text.lower(), "a case-folded form of the login email appears in build_discovery()'s output"
    assert local_part not in report_text, "the login email's local part appears in build_discovery()'s output"

    print("PASS: the Ohme login email does not enter the discovery report in any form")
    return 0
