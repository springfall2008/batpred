# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt on

from gecloud import GECloudDirect, GECloudData, regname_to_ha
from gecloud import GE_API_ACCOUNT, GE_API_DEVICES, GE_API_EVC_SEND_COMMAND, GE_API_INVERTER_READ_SETTING, GE_API_INVERTER_WRITE_SETTING, GE_API_SITE
from gecloud import EVC_COMMAND_START, EVC_COMMAND_STOP, EVCCommandFailed, GECloudTerminalError, SITE_MAX_AGE_MINUTES, parse_site_export_limit
from gecloud import CONTROL_SETTINGS_REFRESH_SECONDS, DEVICE_REFRESH_RETRY_SECONDS, DEVICE_REFRESH_SECONDS, GE_API_EVC_DEVICES, find_ems_slot_overrides, normalise_register_time
from gecloud import ems_today_counters, GE_API_INVERTER_METER
from givenergy_ems import ems_load_balance
from gecloud import DEVICE_HOLD_INITIAL_SECONDS, DEVICE_HOLD_MAX_SECONDS, DEVICE_TIMEOUT_ATTEMPTS
from gecloud import GE_API_INVERTER_STATUS, GECloudRateLimited, RATE_LIMIT_COOLDOWN_SECONDS, RATE_LIMIT_INITIAL_SECONDS, RATE_LIMIT_MAX_SECONDS, RATE_LIMIT_RESET_SPREAD_SECONDS, RETRIES, STATUS_POLL_SECONDS
from gecloud import STATUS_TIME_CARRY_MARGIN_SECONDS, allowance_hold_until, last_clock_mark, next_allowance_reset, status_poll_seconds_from
from gecloud import GE_CLOUD_CONFIGURATION_SETTINGS, GE_CLOUD_KEEP_USER_SETTINGS, GE_CLOUD_RESET_SETTINGS, apply_legacy_bindings, discovery_review_lines
from utils import dp4, givenergy_model_is_hybrid
from control_monitor import CONFIRM_READINGS, GRACE_S, MODE_EXPORTING, ControlMonitor
import asyncio
import copy
import json
import pytz
from unittest.mock import MagicMock, patch, AsyncMock
from types import SimpleNamespace
import tempfile
from datetime import datetime, timedelta, timezone
from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session, run_async
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from coordinator import Coordinator, inverter_definition
from storage import StorageLocalFiles


class MockGECloudDirect(GECloudDirect):
    """Mock GECloudDirect class for testing without ComponentBase dependencies"""

    def __init__(self):
        # Don't call parent __init__ to avoid ComponentBase
        self.api_key = "test_api_key"
        self._init_oauth(None, self.api_key, None, "givenergy_cloud")
        self.automatic = True
        # ge_cloud_direct set, and ge_cloud_inverter_control on, the components.py default when apps.yaml does not mention it
        self.inverter_monitor = True
        self.inverter_control = True
        self.mock_api_responses = {}
        self.dashboard_items = {}
        self.log_messages = []
        # Every setting written through set_arg (and so set_arg_auto), in order
        self.set_arg_names = []
        self.config_args = {}
        # ComponentBase shares base.args as self.args; get_arg reads config_args here, so they are one dict
        self.args = self.config_args
        self.prefix = "predbat"  # Add prefix attribute for entity naming

        # Initialise instance variables that GECloudDirect expects
        self.requests_total = 0
        self.failures_total = 0
        self.api_auth_failed = False
        self.auth_denied_reported = False
        self.register_list = {}
        self.settings = {}
        self.status = {}
        self.live_display_samples = {}
        self.meter = {}
        self.ems_device = None
        self.ems_load_state = {}
        self.info = {}
        self.device_list = []
        self.evc_device_list = []
        self.evc_device = {}
        self.evc_data = {}
        self.evc_data_fresh = {}
        self.evc_sessions = {}
        self.evc_status_unknown = set()
        self.evc_start_skipped = set()
        self.automatic_evc = False
        self.evc_opted_in = False
        # Off, the components.py default when apps.yaml does not mention it
        self.evc_control = False
        self.charger_control_setup("GECloud", "EV charger", "gecloud", "evc_control_state", "evc_control_enabled", switch_prefix="gecloud")
        self.entity_states = {}
        self.entity_attributes = {}
        self.pending_writes = {}
        self.unconfirmed_settings = {}
        self.register_entity_map = {}
        self.polling_mode = False
        # ge_cloud_poll_settings off, the components.py default; register read state as initialize() leaves it
        self.poll_settings = False
        # ge_cloud_status_poll_minutes unset, and no HTTP 429 hold running, as initialize() leaves them
        self.status_poll_seconds = STATUS_POLL_SECONDS
        self.last_status_poll = None
        self.last_charger_tick = None
        self.device_refresh_pending = False
        self.device_refresh_retry_at = None
        self.failed_reads = 0
        self.rate_limit_allowance = False
        self.rate_limit_cooldown_until = None
        self.rate_limit_cooldown_seconds = 0
        self.rate_limit_refusals = 0
        self.status_time_seen = {}
        self.status_time_carried_published = {}
        self.status_time_held = {}
        self.load_read_at = {}
        self.meter_new = {}
        self.evc_status_polled_at = {}
        self.evc_command_at = {}
        self.rate_limit_until = None
        self.rate_limit_seconds = 0
        self.rate_limit_since = None
        self.rate_limit_reported = False
        self.rate_limit_status = None
        self.rate_limit_restored = False
        # Nothing saved for a restart yet, as initialize() leaves it
        self.device_list_read_at = None
        self.evc_list_read = False
        self.saved_state = {}
        self.credentials_seen = set()
        self.settings_read_stamps = {}
        self.info_stamp = {}
        self.settings_read_reason = ""
        self.control_reread_reason = None
        self.control_failures_seen = None
        self.control_failure_reread_stamp = None
        self.control_reread_left_read_only = False
        self.control_failure_follow_up_at = None
        self.read_only_seen = None
        self.last_success_timestamp = None
        self.devices_dict = {}
        self.evc_devices_dict = []
        self.ems_device = None
        self.gateway_device = None
        self.ems_slot_warned = set()
        self.ems_repair_backoff = {}
        self.ems_spare_slot_hold = {}
        self.validation_parse_warned = set()
        self.model_rate_warned = set()
        self.inverter_error_since = {}
        self.inverter_error_restored = False
        self._discovery_report = None
        self._now_utc_exact = datetime.now(timezone.utc)
        self.device_hold = {}
        self.settings_from_cache = False
        self.default_options_stamp = None
        self.pending_default_options = set()
        self._read_only = False
        self.local_tz = pytz.timezone("Europe/London")
        self.account = {}
        self.account_timezone = None
        self.account_timezone_name = None
        self.account_stamp = None
        self.account_fetch_stamp = None
        self.site = {}
        self.site_id = None
        self.site_export_limit = None
        self.site_inverters = []
        self.site_stamp = None
        self.site_fetch_stamp = None
        # As GECloudDirect.initialize() sets them
        self.automatic_check_logged = set()
        self.automatic_unavailable_warned = False
        self.no_coordinator_warned = False

        class MockHAInterface:
            def __init__(self):
                self.external_states = {}

            async def set_state_external(self, entity_id, state, attributes=None):
                if attributes is None:
                    attributes = {}
                self.external_states[entity_id] = state

        class MockBase:
            def __init__(self):
                self.ha_interface = MockHAInterface()
                self.num_cars = 0
                # As reset() leaves it: no Axle VPP event is forcing read only
                self.set_read_only_axle = False
                # As reset() leaves it: the grid is up
                self.grid_down = False
                # What the user actually wrote in apps.yaml, which set_arg_auto uses to decide
                # whether auto-discovery may replace a setting
                self.args_from_apps_yaml = {}
                self.apps_yaml_override_warned = set()
                # As PredBat.reset() leaves it: no cloud load reading recorded yet
                self.load_reading_at = {}
                # As PredBat before its registry is built: no discovery coordinator
                self.components = None

        self.base = MockBase()

    @property
    def now_utc_exact(self):
        """Mock now_utc_exact property"""
        return self._now_utc_exact

    def log(self, message):
        """Mock log method"""
        self.log_messages.append(message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Mock dashboard_item - tracks calls"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes}

    def get_arg(self, name, default=None, **kwargs):
        """Mock get_arg - set_read_only answers from the same flag as the read only switch, as it does in Predbat"""
        if name == "set_read_only":
            return self._read_only
        return self.config_args.get(name, default)

    def set_arg(self, name, value):
        """Mock set_arg, noting the setting written"""
        self.set_arg_names.append(name)
        self.config_args[name] = value

    def get_state_wrapper(self, entity_id, default=None, attribute=None, **kwargs):
        """Mock get_state_wrapper"""
        if "_set_read_only" in entity_id:
            return "on" if self._read_only else "off"
        if attribute is not None:
            return self.entity_attributes.get(entity_id, {}).get(attribute, default)
        return self.entity_states.get(entity_id, default)

    def update_success_timestamp(self):
        """Mock update_success_timestamp - records the time, as the real component does"""
        self.last_success_timestamp = datetime.now(timezone.utc)

    @property
    def storage(self):
        """Mock storage property - returns injected mock or None"""
        return getattr(self, "_mock_storage", None)


# What async_automatic_config() logs, once, when no discovery coordinator is there to configure the inverters
NO_COORDINATOR_WARNING = "Warn: GECloud: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"


def _assert_no_binding_written(ge):
    """GE Cloud wrote no inverter binding itself (num_inverters, inverter_type, a binding or site setting) through set_arg or set_arg_auto."""
    written = [name for name in ge.set_arg_names if name in GE_CLOUD_CONFIGURATION_SETTINGS]
    assert not written, "GE Cloud configures only through discovery, but wrote {}".format(written)


def _legacy_args(ge, devices):
    """ge's args with _legacy_bindings(devices) applied by the previous automatic configuration's rules: what it would have left in args."""
    return apply_legacy_bindings(ge._legacy_bindings(devices), ge.config_args, ge.base.args_from_apps_yaml)


def _capture_legacy(ge):
    """{setting: value} the previous automatic configuration binds for ge's install: GE Cloud's stand-in for capture_automatic_config()."""
    return dict(ge._legacy_bindings(ge.devices_dict))


class MockGECloudData(GECloudData):
    """Mock GECloudData class for testing without ComponentBase dependencies"""

    def __init__(self, config_root="/tmp"):
        # Don't call parent initialise
        self.ge_cloud_key = "test_api_key"
        self._init_oauth(None, self.ge_cloud_key, None, "givenergy_cloud")
        self.ge_cloud_serial_config_item = "ge_cloud_serial"
        self.ge_cloud_serial = "test123"
        self.days_previous = [7, 30]
        self.max_days_previous = 31
        self.api_fatal = False
        self.ge_url_cache = {}
        self.ge_cloud_data = True
        self.mdata = []
        # As GECloudData.initialize() leaves them: no HTTP 429 hold on the history download
        self.rate_limit_until = None
        self.rate_limited = False
        self.ems_skip_logged = False
        self.serial_missing_logged = False
        self.requests_total = 0
        self.failures_total = 0
        self.oldest_data_time = None
        self._config_root = config_root
        self.log_messages = []
        self.config_args = {}
        self._now_utc_exact = datetime.now(timezone.utc)
        self.device_hold = {}

    @property
    def config_root(self):
        """Mock config_root property"""
        return self._config_root

    @property
    def now_utc_exact(self):
        """Mock now_utc_exact property"""
        return self._now_utc_exact

    def log(self, message):
        """Mock log method"""
        self.log_messages.append(message)

    def get_arg(self, name, default=None):
        """Mock get_arg"""
        return self.config_args.get(name, default)

    def update_success_timestamp(self):
        """Mock update_success_timestamp"""
        pass

    @property
    def storage(self):
        """Mock storage property - returns injected mock or None"""
        return getattr(self, "_mock_storage", None)


# =============================================================================


def test_ge_cloud(my_predbat=None):
    """
    ======================================================================
    GE CLOUD API TEST SUITE
    ======================================================================
    Comprehensive test suite for GivEnergy Cloud integration including:
    - API infrastructure (success, auth errors, rate limits, timeouts, JSON errors, retry logic)
    - Account details (customer timezone used for the start/end time registers)
    - Device management (EMS, gateway, batteries, EV chargers, smart devices)
    - EVC operations (commands, device data, sessions)
    - Inverter operations (status, meter, device info, settings read/write)
    - Event handlers (switch, number, select)
    - Data publishing (status, meter, info, registers, EVC data)
    - Configuration (automatic config, enable defaults)
    - Data download (single day, multi-day, pagination)
    - Cache management (hit, miss, clean, persist, corrupt file)
    - Utility functions (regname_to_ha, get_data)
    """
    print("\n" + "=" * 70)
    print("GE CLOUD API TEST SUITE")
    print("=" * 70)

    # Sub-test registry - each entry is (key, function, description)
    sub_tests = [
        ("api_success", _test_async_get_inverter_data_success, "API call success"),
        ("partner_token_refresh", _test_givenergy_oauth_refresh, "Partner tokens refresh for live and history reads"),
        ("api_auth_error", _test_async_get_inverter_data_auth_error, "API auth error handling"),
        ("api_auth_sets_flag", _test_async_get_inverter_data_auth_sets_flag, "API 403 sets api_auth_failed flag"),
        ("api_success_clears_auth_flag", _test_async_get_inverter_data_success_clears_auth_flag, "API success clears api_auth_failed flag"),
        ("publish_status_auth_unavailable", _test_publish_status_auth_failure_marks_time_unavailable, "Auth failure marks time sensor unavailable"),
        ("run_auth_denied_scoped", _test_run_reports_auth_denied_scoped, "Auth-denied status scoped to inverter poll cycle"),
        ("non_auth_clears_auth_flag", _test_async_get_inverter_data_non_auth_clears_flag, "Non-401/403 response clears api_auth_failed"),
        ("rejection_logs_name_device", _test_rejection_logs_name_device_and_setting, "Rejected setting reads log the serial and setting id, not the URL template"),
        ("auth_status_transition_only", _test_run_auth_status_reported_on_transition_only, "Auth-denied status reported once per episode"),
        ("auth_status_mode_aware", _test_run_auth_denied_status_mode_aware, "Auth-denied status tells a partner connection to reconnect, API key mode keeps its wording"),
        ("inverter_error_reported", _test_run_reports_inverter_error, "An inverter left at Error status makes the component unhealthy with a message naming it"),
        ("inverter_error_unknown_restart", _test_inverter_error_survives_unknown_and_restart, "An inverter Error report survives Unknown status polls and restarts, and names its start day"),
        ("inverter_error_dropped_with_device", _test_inverter_error_dropped_with_device, "A device leaving the account drops its Error start, so a re-add starts the clock again"),
        ("api_rate_limit", _test_async_get_inverter_data_rate_limit, "API rate limit handling"),
        ("api_rate_limit_one_request", _test_rate_limit_retry_makes_one_request, "A 429 is not retried"),
        ("api_rate_limit_backoff", _test_rate_limit_backoff_and_status, "429 hold doubles, a shorter Retry-After does not cut it, reported once"),
        ("api_rate_limit_retry_after_floor", _test_rate_limit_retry_after_floor, "Retry-After is a floor for the 429 hold, not a replacement"),
        ("api_rate_limit_cooldown", _test_rate_limit_cooldown_continues_backoff, "A 429 soon after a hold ends doubles it rather than starting again"),
        ("api_rate_limit_allowance", _test_rate_limit_allowance_used, "Allowance-used 429 holds until midnight UK time"),
        ("api_rate_limit_after_reset", _test_rate_limit_allowance_just_after_reset, "Allowance 429 just after midnight backs off instead"),
        ("api_rate_limit_write_logged", _test_rate_limit_write_logged, "Held-off write is logged, no request"),
        ("status_time_carried", _test_status_time_carried_and_charger_tick, "Clock carried between polls; charger ticks every 5 minutes"),
        ("download_rate_limited", _test_download_rate_limited, "History download stops and holds on 429"),
        ("evc_status_after_command", _test_evc_status_after_command, "Charger status older than the last command is not drift"),
        ("evc_stop_no_status_read", _test_evc_stop_no_status_read, "A stop does not re-read an out-of-date charger status; a start does"),
        ("refused_read_short_hold", _test_refused_read_short_hold, "A read refused under a hold already over does not mark the register unconfirmed"),
        ("api_rate_limit_concurrent", _test_rate_limit_concurrent, "In-flight 429s don't double the hold"),
        ("status_poll_due_drift", _test_status_poll_due_drift, "Clock-mark polls survive drift; none during a hold"),
        ("status_poll_due_midnight", _test_status_poll_due_drift_tail, "Clock mark across midnight"),
        ("device_refresh_failed_read_retried", _test_device_refresh_failed_read_retried, "Failed device refresh retried an hour later"),
        ("note_load_reading", _test_note_load_reading, "New status readings date the house load for the IOG load test"),
        ("meter_has_load_reading", _test_meter_has_load_reading, "A meter response is a new load reading only with what load_today reads"),
        ("ems_meter_read_skipped", _test_ems_meter_read_skipped, "Behind an EMS an unused device meter is not read with an API key"),
        ("poll_after_hold", _test_poll_after_hold, "Refused poll not counted; first run after a hold polls"),
        ("status_poll_minutes", _test_status_poll_minutes, "ge_cloud_status_poll_minutes parsing"),
        ("api_timeout", _test_async_get_inverter_data_timeout, "API timeout handling"),
        ("api_json_error", _test_async_get_inverter_data_json_error, "API JSON error handling"),
        ("api_retry", _test_async_get_inverter_data_retry, "API retry logic"),
        ("api_post", _test_async_get_inverter_data_post, "API POST with/without datain"),
        ("account", _test_async_get_account, "Get account details and timezone"),
        ("account_failure", _test_async_get_account_failure, "Failed account fetch retains previous details"),
        ("account_saved_to_storage", _test_account_saved_to_storage, "Account details saved to storage"),
        ("account_restored_from_cache", _test_account_restored_from_cache, "Account restored from a fresh storage cache"),
        ("account_stale_cache", _test_account_stale_cache_refetch, "Stale cached account is re-fetched"),
        ("account_no_cache", _test_account_no_cache_fetches, "Account fetched when nothing is cached"),
        ("account_failed_fetch_retry", _test_account_failed_fetch_retries, "Failed account fetch retries without polling"),
        ("account_timezone", _test_set_account_timezone, "Account timezone parsing and fallbacks"),
        ("publish_account", _test_publish_account, "Publish account and timezone sensors"),
        ("publish_account_empty", _test_publish_account_empty, "Publish account with missing details"),
        ("shift_time_string", _test_shift_time_string, "Shift register time strings across midnight"),
        ("register_time_timezone", _test_register_time_timezone, "Time registers use the account timezone"),
        ("register_time_no_timezone", _test_register_time_no_timezone, "Time registers unchanged with no account timezone"),
        ("devices_ems", _test_async_get_devices_with_ems, "Get devices with EMS"),
        ("devices_gateway", _test_async_get_devices_with_gateway, "Get devices with Gateway"),
        ("site_export_limit", _test_site_export_limit, "Site export limit discovery, caching, publication and overrides"),
        ("devices_batteries", _test_async_get_devices_with_batteries, "Get devices with batteries"),
        ("devices_legacy_battery", _test_async_get_devices_legacy_battery, "Get devices with legacy battery (empty connections)"),
        ("devices_empty", _test_async_get_devices_empty, "Get empty devices"),
        ("devices_stale_last_updated", _test_async_get_devices_stale_last_updated, "Devices with stale last_updated are skipped"),
        ("evc_devices", _test_async_get_evc_devices, "Get EV charger devices"),
        ("smart_devices", _test_async_get_smart_devices, "Get smart devices"),
        ("evc_commands", _test_async_get_evc_commands, "Get EV charger commands"),
        ("evc_device_data", _test_async_get_evc_device_data, "Get EV charger device data"),
        ("evc_device", _test_async_get_evc_device, "Get EV charger device"),
        ("send_evc_command", _test_async_send_evc_command, "Send EV charger command"),
        ("smart_device", _test_async_get_smart_device, "Get smart device"),
        ("evc_sessions", _test_async_get_evc_sessions, "Get EV charger sessions"),
        ("run_method", _test_run_method, "Run method execution"),
        ("ems_slot_overrides", _test_ems_slot_overrides, "EMS slot 1 override detection"),
        ("ems_settings_reread", _test_run_ems_rereads_inverter_settings, "EMS battery inverter settings re-read and slot warning"),
        ("ems_spare_slots", _test_ems_spare_slots, "EMS slots 2-4 turned off, as Predbat only uses slot 1"),
        ("ems_slot_repair", _test_ems_slot_repair, "EMS battery inverter slot 1 put back to the whole day"),
        ("ems_leaf_left_alone", _test_ems_leaf_left_alone, "Under an EMS the defaults pass and full power eco never write a battery inverter"),
        ("rediscover_added_inverter", _test_run_rediscovers_added_inverter, "Inverter added after startup is picked up without a restart"),
        ("rediscover_removed_inverter", _test_run_rediscovers_removed_inverter, "Inverter removed after startup stops being polled"),
        ("rediscover_unchanged_or_failed", _test_run_rediscovery_unchanged_or_failed, "Unchanged or failed device read leaves devices alone"),
        ("rediscover_topology_change", _test_run_rediscovery_topology_change, "Gateway or EMS appearing after startup changes the polled devices"),
        ("rediscover_new_device_settings", _test_run_rediscovery_reads_new_device_settings, "Device found by the periodic check has its settings read at once"),
        ("rediscover_evc_devices", _test_run_rediscovers_evc_devices, "EV charger added or removed after startup is picked up"),
        ("rediscover_meter_change", _test_run_rediscovery_meter_change, "CT/meter rewiring re-runs automatic config"),
        ("rediscover_keeps_batteries", _test_run_rediscovery_keeps_batteries_when_none_reported, "Read with no batteries left is not adopted"),
        ("rediscover_read_only_defers_defaults", _test_run_rediscovery_read_only_defers_defaults, "Read only defers a new device's default options"),
        ("rediscover_ems_change_rearms_warning", _test_apply_devices_ems_change_rearms_slot_warning, "A new EMS re-arms the slot override warning"),
        ("rediscover_drops_unpolled_state", _test_apply_devices_drops_unpolled_state, "State for unpolled devices is dropped"),
        ("settings_cache_drops_departed", _test_settings_cache_drops_departed_devices, "Settings cache keeps only devices found at startup"),
        ("automatic_config_leaves_ge_cloud_data", _test_automatic_config_leaves_ge_cloud_data_across_ems, "ge_cloud_data left alone as the EMS comes and goes"),
        ("settings_refetch_failed_register_list", _test_inverter_settings_refetch_after_failed_register_list, "Failed register list fetch is retried"),
        ("settings_saved_to_storage", _test_settings_saved_to_storage, "Settings saved to storage after poll"),
        ("settings_restored_from_cache", _test_settings_restored_from_fresh_cache, "Settings restored from fresh storage cache"),
        ("inverter_status", _test_async_get_inverter_status, "Get inverter status"),
        ("inverter_meter", _test_async_get_inverter_meter, "Get inverter meter"),
        ("status_null_leaves", _test_inverter_status_null_leaves_retained, "Null status leaves retain previous reading"),
        ("status_null_first_poll", _test_inverter_status_null_leaves_first_poll, "Null status leaves dropped when no previous reading"),
        ("meter_null_leaves", _test_inverter_meter_null_leaves_retained, "Null meter leaves retain previous totals"),
        ("meter_null_section", _test_inverter_meter_null_section_first_poll, "Null meter section dropped when no previous data"),
        ("device_info", _test_async_get_device_info, "Get device info"),
        ("settings_success", _test_async_get_inverter_settings_success, "Get inverter settings success"),
        ("settings_partial", _test_async_get_inverter_settings_partial_failure, "Get inverter settings partial failure"),
        ("read_setting", _test_async_read_inverter_setting_success, "Read inverter setting success"),
        ("read_errors", _test_async_read_inverter_setting_error_codes, "Read inverter setting error codes"),
        ("write_success", _test_async_write_inverter_setting_success, "Write inverter setting success"),
        ("write_failure", _test_async_write_inverter_setting_failure, "Write inverter setting failure"),
        ("api_locked", _test_async_get_inverter_data_inverter_locked, "Inverter locked body is a failure, not a success"),
        ("api_body_retryable", _test_async_get_inverter_data_retryable_body_failure, "Retryable body failure returns None"),
        ("write_locked", _test_async_write_inverter_setting_locked, "Write aborts on a terminal failure"),
        ("device_hold_codes", _test_device_hold_on_device_level_codes, "Offline, no response and locked hold off the device's setting requests"),
        ("device_hold_probe", _test_device_hold_probe_escalates_and_clears, "Device hold probe escalates to the cap and clears on success"),
        ("device_timeout_capped", _test_device_timeout_retries_capped, "Device timeouts are retried a capped number of times"),
        ("api_bare_code", _test_async_get_inverter_data_terminal_code_without_success_flag, "Terminal code without a success flag is a failure"),
        ("api_negative_value", _test_async_get_inverter_data_negative_value_other_endpoint, "Negative value outside the setting endpoints is data"),
        ("reread_restored_total", _test_control_reread_restored_total_is_not_a_failure, "Restored control failure total is not a new failure"),
        ("reread_follow_up", _test_control_reread_follow_up, "Control failure still failing after 30 minutes is re-read once more"),
        ("reread_follow_up_hold_off", _test_control_reread_follow_up_ignores_hold_off, "Follow-up re-read is not blocked by the 4 hour hold-off"),
        ("reread_unrestored_total", _test_control_reread_unrestored_total_still_a_failure, "First failure on a fresh install is re-read though the publish marks the monitor restored"),
        ("reread_follow_up_not_pushed_back", _test_control_reread_follow_up_not_pushed_back, "Failures counted while a follow-up is pending do not push it back"),
        ("reread_reason_left_read_only", _test_control_reread_reason_kept_on_leaving_read_only, "Control failure reason kept when Predbat leaves read only in the same cycle"),
        ("switch_event", _test_switch_event, "Switch event handler"),
        ("switch_event_writeonly_action", _test_switch_event_writeonly_action, "Write-only action register writes its exact value, nothing on turn_off"),
        ("number_event", _test_number_event, "Number event handler"),
        ("select_event", _test_select_event, "Select event handler"),
        ("select_event_bracketed_options", _test_select_event_bracketed_options, "Select event with bracketed or unparseable option validation"),
        ("parse_validation_options", _test_parse_validation_options, "Parse options from validation text"),
        ("publish_status", _test_publish_status, "Publish status"),
        ("publish_meter", _test_publish_meter, "Publish meter"),
        ("ems_load_today", _test_ems_load_today, "EMS load_today by energy balance across the midnight reset"),
        ("publish_info", _test_publish_info, "Publish info"),
        ("publish_info_soh", _test_publish_info_soh, "Publish info SOH calculation"),
        ("publish_registers", _test_publish_registers, "Publish registers"),
        ("publish_registers_bracketed_options", _test_publish_registers_bracketed_options, "Publish registers with bracketed or unparseable option validation"),
        ("publish_evc_data", _test_publish_evc_data, "Publish EVC data"),
        ("evc_data_stale", _test_evc_data_stale, "A charger with no fresh data point publishes no import power"),
        ("automatic_config", _test_async_automatic_config, "Automatic config"),
        ("grid_charge_only", _test_grid_charge_only, "Charge rate marked grid_charge_only on the 3-phase register set"),
        ("discovery_direct", _test_build_discovery_battery_only_direct, "build_discovery: single battery, direct composition"),
        ("discovery_grid_charge_only", _test_build_discovery_grid_charge_only, "build_discovery: no Freeze Export on the 3-phase register set"),
        ("discovery_gateway", _test_build_discovery_gateway_composition, "build_discovery: gateway fronting multiple batteries"),
        ("discovery_ems", _test_build_discovery_ems_composition, "build_discovery: EMS composition"),
        ("discovery_pv_only", _test_build_discovery_pv_only_devices, "build_discovery: sensor-only PV devices"),
        ("discovery_shared_meter", _test_build_discovery_shared_meter, "build_discovery: shared-CT meter cross-link"),
        ("discovery_unique_meters", _test_build_discovery_unique_meters, "build_discovery: distinct meter cross-links"),
        ("discovery_regardless_of_automatic", _test_build_discovery_reports_regardless_of_automatic, "build_discovery reports with automatic off"),
        ("discovery_round_trip", _test_build_discovery_round_trips_through_the_coordinator, "build_discovery round-trips through the real Coordinator"),
        ("discovery_report_failure_contained", _test_report_discovery_failure_does_not_degrade_component_health, "a build_discovery failure is contained, not left to degrade health"),
        ("discovery_report_retries", _test_discovery_report_retries_after_a_failure, "a build_discovery failure is retried on a later cycle"),
        ("discovery_ge_rows_soc_units", _test_discovery_ge_rows_soc_units, "GEC and GEE rows give soc_units %"),
        ("discovery_record_complete_gec", _test_discovery_record_complete_gec, "discovery record rebuilds the GEC row"),
        ("discovery_record_clock_format", _test_discovery_record_clock_format_is_true, "inverter_time format parses the published sensor"),
        ("discovery_record_agrees_gec", _test_discovery_record_agrees_gec, "discovery record agrees with automatic_config"),
        ("discovery_record_two_devices", _test_discovery_record_two_devices, "two devices give two agreeing records with distinct entities"),
        ("discovery_record_shared_ct", _test_discovery_record_shared_ct, "shared-CT records mirror the single-source binding"),
        ("discovery_record_ems", _test_discovery_record_ems, "EMS records rebuild the GEE row and agree"),
        ("automatic_config_golden", _test_automatic_config_golden, "the previous automatic configuration's plan, the live writes and the log order are unchanged for every layout"),
        ("legacy_bindings_is_pure", _test_legacy_bindings_is_pure, "_legacy_bindings() matches the automatic configuration and writes nothing"),
        ("switch_on_writes_no_binding", _test_switch_on_opts_in_and_writes_no_binding, "opts in, files the report, writes no binding"),
        ("no_coordinator_configures_nothing", _test_no_coordinator_configures_nothing, "no coordinator: one warning, no binding, live work still done"),
        ("discovery_review_lines", _test_discovery_review_lines, "the command-line discovery review of a two-inverter install"),
        ("opt_in_options_follow_config", _test_opt_in_options_follow_config, "opt-in options follow ge_cloud_load_today_ignore and ge_cloud_automatic_split_pv"),
        ("switch_on_control_registers", _test_switch_on_configures_before_control_registers, "args configured by the coordinator before the control registers are read"),
        ("checker_clean", _test_checker_clean, "check_automatic_config: matching args"),
        ("status_fresh", _test_status_fresh, "status_fresh follows the status time"),
        ("discovery_online", _test_discovery_online, "record online follows the status time"),
        ("checker_standby", _test_checker_standby_is_info, "check_automatic_config: standby inverter is Info"),
        ("checker_reports_difference", _test_checker_reports_difference, "check_automatic_config: a differing slot is a warning"),
        ("checker_slot_offset", _test_checker_slot_offset, "check_automatic_config: compares at the coordinator's slot"),
        ("checker_known_difference", _test_checker_known_difference_is_info, "check_automatic_config: a known difference is Info"),
        ("checker_kept_and_skipped", _test_checker_kept_and_skipped_are_info, "check_automatic_config: kept and skipped settings are Info"),
        ("checker_warns_once", _test_checker_warns_once, "check_automatic_config: a repeated warning is logged once"),
        ("checker_never_raises", _test_checker_never_raises, "check_automatic_config: never raises"),
        ("checker_inverter_without_slot", _test_checker_inverter_without_slot, "check_automatic_config: an inverter given no slot is a warning"),
        ("known_differences_are_real", _test_known_differences_are_real, "GE_CLOUD_KNOWN_DIFFERENCES holds only differences a coordinator run shows"),
        ("checker_no_warnings_on_layouts", _test_checker_no_warnings_on_layouts, "coordinator run: no checker warning on any layout"),
        ("discovery_record_gateway", _test_discovery_record_gateway, "gateway record rebuilds the GEC row and agrees"),
        ("discovery_record_percentage_rate", _test_discovery_record_percentage_rate, "percentage-rate model records charge_rate_percent"),
        ("discovery_record_export_limit", _test_discovery_record_export_limit_share, "export_limit rating is the published per-inverter share"),
        ("discovery_record_load_today_ignored", _test_discovery_record_load_today_ignored, "load_today stays in the record despite ge_cloud_load_today_ignore"),
        ("discovery_record_pv_only", _test_discovery_record_pv_only_carries_generation, "PV-only record carries pv_power and pv_today only"),
        ("discovery_write_and_poll_sleep", _test_discovery_write_and_poll_sleep, "GE Cloud write_and_poll_sleep is 10"),
        ("discovery_evc", _test_build_discovery_evc, "build_discovery reports EV chargers with a stub car"),
        ("discovery_evc_round_trip", _test_build_discovery_evc_round_trip, "EV charger records round-trip through the Coordinator and Redactor"),
        ("discovery_evc_skips_unread", _test_build_discovery_evc_skips_unread_charger, "an EV charger with no serial yet is not reported"),
        ("publish_evc_device", _test_publish_evc_device, "Publish EVC device status"),
        ("automatic_config_evc", _test_async_automatic_config_evc, "Automatic config for EV chargers"),
        ("evc_without_inverter_automatic", _test_evc_without_inverter_automatic, "EV chargers are configured with the inverter configuration off"),
        ("evc_late_serial", _test_evc_late_serial, "An EV charger whose serial arrives later is configured without a restart"),
        ("evc_tick_before_register_reads", _test_evc_tick_before_register_reads, "Charger control runs before the register reads"),
        ("evc_first_tick_waits", _test_evc_first_tick_waits_for_opt_in, "Charger control sends nothing before the chargers are opted in"),
        ("evc_read_only_release", _test_evc_read_only_release_when_settings_pass_raises, "A held charger is released in read only mode when the settings pass raises"),
        ("evc_control_off_release_first_tick", _test_evc_control_off_release_on_first_tick, "With control off a held charger is released on the first tick"),
        ("evc_opt_in_after_429", _test_evc_opt_in_after_rate_limited_pass, "A charger opt-in missed by a 429 is made at the next settings pass"),
        ("evc_opt_in_after_raise", _test_evc_opt_in_after_raising_pass, "A charger opt-in missed by an exception is made at the next settings pass"),
        ("evc_new_inverter_registers", _test_evc_new_inverter_waits_for_its_registers, "A new inverter is configured only once its registers are read"),
        ("evc_control_ids", _test_evc_control_ids_are_reported, "Charger control asks about the ids that are reported"),
        ("evc_no_coordinator", _test_evc_no_coordinator, "No discovery coordinator: one warning and no car setting"),
        ("evc_control", _test_evc_control, "EV charger control from the car plan"),
        ("givenergy_model_is_hybrid", _test_givenergy_model_is_hybrid, "GivEnergy model name to hybrid"),
        ("hybrid_detection", _test_hybrid_detection, "Records report hybrid from the model; no inverter_hybrid write"),
        ("enable_defaults", _test_enable_default_options, "Enable default options"),
        ("enable_defaults_skip_target", _test_enable_default_options_skips_discharge_target, "Enable defaults skips the discharge target register"),
        ("force_charge_control", _test_force_charge_control, "Force charge is the scheduled charge control when both charge switches exist"),
        ("ac_charge_gate_on_force_charge", _test_ac_charge_gate_on_force_charge, "Force charge turn on re-enables a cleared AC charge gate"),
        ("ac_charge_gate_on_settings_refresh", _test_ac_charge_gate_on_settings_refresh, "Settings refresh re-enables a cleared AC charge gate while force charging"),
        ("control_registers_include_ac_charge_gate", _test_control_registers_include_ac_charge_gate, "Control registers include the AC charge gate Predbat re-asserts"),
        ("gateway_not_swept_every_cycle", _test_gateway_not_swept_every_cycle, "A Gateway follows the same register read rules as any device"),
        ("automatic_config_full_power_discharge_eco", _test_automatic_config_full_power_discharge_eco, "A full power eco inverter gets no inverter_mode"),
        ("default_options_restore_full_power_eco", _test_default_options_restore_full_power_eco, "Default options turn eco back on for a full power eco inverter"),
        ("inverter_control_setting", _test_inverter_control_setting, "ge_cloud_inverter_control defaults to on"),
        ("inverter_control_off_run", _test_inverter_control_off_run, "Inverter control off skips inverter config and default options"),
        ("inverter_control_off_user_writes", _test_inverter_control_off_user_writes, "Inverter control off still sends the user's writes, but not Predbat's"),
        ("read_keeps_write_made_during_read", _test_read_keeps_write_made_during_read, "A register read does not rewind a write made while it was running"),
        ("pending_write_latest_wins", _test_pending_write_latest_wins, "A read answered from pending writes returns the newest write"),
        ("failed_read_marks_unconfirmed", _test_failed_read_marks_unconfirmed, "A failed register read marks the setting unconfirmed, a good read or write clears it"),
        ("rewrite_unconfirmed_settings", _test_rewrite_unconfirmed_settings, "An unconfirmed control register is rewritten once on the next cycle"),
        ("rewrite_skips_ems_watched_slots", _test_rewrite_skips_ems_watched_slots, "A battery inverter's watched slot 1 under an EMS is never rewritten from the cache"),
        ("rewrite_unconfirmed_concurrent_write", _test_rewrite_unconfirmed_concurrent_write, "A plan write that lands during the rewrite of an unconfirmed register is kept"),
        ("rewrite_unconfirmed_respects_control", _test_rewrite_unconfirmed_respects_control, "Unconfirmed registers are not rewritten read only, without inverter control or while held"),
        ("run_rewrites_unconfirmed", _test_run_rewrites_unconfirmed, "The settings cycle rewrites a control register whose read failed last cycle"),
        ("evc_direct_setting", _test_evc_direct_setting, "ge_cloud_evc_direct starts GE Cloud Direct for the EV charger alone"),
        ("inverter_roles", _test_inverter_roles_from_settings, "ge_cloud_direct monitors the inverter, ge_cloud_inverter_control controls it"),
        ("evc_control_off_releases_held", _test_evc_control_off_releases_held, "EVC control turned off in config still releases a charger an earlier session stopped"),
        ("evc_only_run", _test_evc_only_run, "EV charger only never reads, writes or reports an inverter"),
        ("evc_only_not_inverter_source", _test_evc_only_not_inverter_source, "EV charger only is not an inverter source"),
        ("enable_defaults_read_only", _test_run_read_only_skips_reset, "Enable defaults skipped in read-only mode"),
        ("enable_defaults_after_read_only", _test_run_enables_reset_after_read_only, "Enable defaults on first non-read-only run"),
        ("enable_defaults_24h", _test_run_enables_reset_after_24h, "Enable defaults re-runs after 24 hours"),
        ("cloud_data_serial_from_apps_yaml", _test_cloud_data_serial_from_apps_yaml, "GE Cloud Data: the user's ge_cloud_serial wins over discovery"),
        ("cloud_data_serial_from_record", _test_cloud_data_serial_from_record, "GE Cloud Data: serial from a direct GE Cloud record"),
        ("cloud_data_serial_from_gateway", _test_cloud_data_serial_from_gateway, "GE Cloud Data: serial from a gateway record's first battery"),
        ("cloud_data_serial_lowest_slot", _test_cloud_data_serial_lowest_slot, "GE Cloud Data: serial from the record in the lowest slot"),
        ("cloud_data_serial_arrives_late", _test_cloud_data_serial_arrives_late, "GE Cloud Data: a GE Cloud report that arrives late is picked up"),
        ("cloud_data_ems_comes_and_goes", _test_cloud_data_ems_comes_and_goes, "GE Cloud Data: declines behind an EMS and resumes when it goes"),
        ("gecloud_sets_neither", _test_gecloud_sets_neither, "GE Cloud writes neither ge_cloud_serial nor ge_cloud_data"),
        ("download_single", _test_download_ge_data_single_day, "Download single day"),
        ("download_multi", _test_download_ge_data_multi_day, "Download multi-day"),
        ("download_pagination", _test_download_ge_data_pagination, "Download pagination"),
        ("history_oauth_preflight_failure", _test_history_oauth_preflight_failure, "Partner history with no usable token fails visibly, without a request, keeping the last good history"),
        ("history_oauth_terminal_after_good_pages", _test_history_oauth_terminal_after_good_pages, "Partner 401 after one retry abandons a batch with good pages, keeping the last good history"),
        ("cache_hit", _test_get_ge_url_cache_hit, "Cache hit"),
        ("cache_miss", _test_get_ge_url_cache_miss, "Cache miss"),
        ("cache_clean", _test_clean_ge_url_cache, "Cache cleanup"),
        ("cache_persist", _test_load_save_ge_cache, "Cache persistence"),
        ("cache_corrupt", _test_load_ge_cache_corrupt_file, "Cache corrupt file"),
        ("regname_to_ha", _test_regname_to_ha, "Regname to HA conversion"),
        ("get_data", _test_get_data, "Get data method"),
        ("filter_data", _test_filter_data, "Filter data method"),
        ("max_inverter_rate", _test_get_max_inverter_rate_from_model, "Get max inverter rate from model"),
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
    print("\n" + "=" * 70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("=" * 70)

    return failed > 0


def _test_async_get_inverter_data_success(my_predbat):
    """Test successful API call"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Mock successful response
        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"serial": "test123", "status": "NORMAL"}})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                if result != {"serial": "test123", "status": "NORMAL"}:
                    print("ERROR: Expected dict with data, got {}".format(result))
                    return 1
                if ge_cloud.requests_total != 1:
                    print("ERROR: Expected requests_total=1, got {}".format(ge_cloud.requests_total))
                    return 1
                if ge_cloud.failures_total != 0:
                    print("ERROR: Expected failures_total=0, got {}".format(ge_cloud.failures_total))
                    return 1
        return 0

    return run_async(test())


def _test_givenergy_oauth_refresh(my_predbat):
    """Live and history reads retry a rejected partner token once and keep the legacy key unused."""

    async def test():
        expiry = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        response = create_aiohttp_mock_response(status=200, json_data={"data": []})
        denied = create_aiohttp_mock_response(status=401, json_data={})

        for component in (MockGECloudDirect(), MockGECloudData()):
            component._init_oauth("oauth", "old-token", expiry, "givenergy_cloud")
            component.token_hash = "old-hash"
            refresh = AsyncMock(return_value={"success": True, "access_token": "new-token", "expires_at": expiry, "token_hash": "new-hash"})
            component.base = SimpleNamespace(args={"user_id": "test-site"}, oauth_refresh_provider=refresh)
            session = create_aiohttp_mock_session([denied, response])
            with patch("aiohttp.ClientSession", return_value=session):
                if isinstance(component, GECloudDirect):
                    assert await component.async_get_inverter_data(GE_API_DEVICES) == []
                    assert not component.api_auth_failed
                else:
                    now = datetime.now(timezone.utc)
                    assert await component.get_ge_url("https://api.givenergy.cloud/v1/inverter/TEST/data-points/2026-12-01", {}, now) == ([], None)
                    assert await component.get_ge_url("https://other.example/test", {}, now) == ({}, None)

            assert [request.kwargs["headers"]["Authorization"] for request in session.get.call_args_list] == ["Bearer old-token", "Bearer new-token"]
            assert component.token_hash == "new-hash"
            refresh.assert_awaited_once_with("test-site", "givenergy_cloud", "old-hash", force=True, reason="401")
        return 0

    return run_async(test())


def _test_async_get_inverter_data_auth_error(my_predbat):
    """Test authentication error (401)"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=401, json_data={"error": "Unauthorized"})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                if result != {}:
                    print("ERROR: Expected empty dict for 401, got {}".format(result))
                    return 1
                if ge_cloud.failures_total != 1:
                    print("ERROR: Expected failures_total=1, got {}".format(ge_cloud.failures_total))
                    return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_auth_sets_flag(my_predbat):
    """Test that a 403 (e.g. GivEnergy Premium / subscription required) sets the api_auth_failed flag"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.api_auth_failed = False

        mock_response = create_aiohttp_mock_response(status=403, json_data={"error": "Forbidden"})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                if result != {}:
                    print("ERROR: Expected empty dict for 403, got {}".format(result))
                    return 1
                if not ge_cloud.api_auth_failed:
                    print("ERROR: Expected api_auth_failed=True after 403")
                    return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_success_clears_auth_flag(my_predbat):
    """Test that a successful call clears a previously-set api_auth_failed flag"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.api_auth_failed = True

        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"ok": 1}})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                if ge_cloud.api_auth_failed:
                    print("ERROR: Expected api_auth_failed=False after a successful call")
                    return 1
        return 0

    return run_async(test())


def _test_publish_status_auth_failure_marks_time_unavailable(my_predbat):
    """Test that when auth has failed and no fresh status is available, the inverter time
    sensor is marked unavailable rather than left holding a stale (frozen) timestamp.

    A frozen timestamp drifts against wall-clock and is misdiagnosed downstream as inverter
    clock skew, triggering false warnings and auto-restart loops.
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.api_auth_failed = True

        await ge_cloud.publish_status("ABC123", {})

        entity = "sensor.predbat_gecloud_abc123_time"
        item = ge_cloud.dashboard_items.get(entity, {})
        if item.get("state") != "unavailable":
            print("ERROR: Expected {} state 'unavailable', got {}".format(entity, item.get("state")))
            return 1
        return 0

    return run_async(test())


def _test_run_reports_auth_denied_scoped(my_predbat):
    """run() must report GivEnergy access-denied only on a poll cycle and only for INVERTER auth
    failures — not from a stale flag on an in-between 60s tick, and not from an EVC/other-endpoint
    403 while inverter polling succeeded.
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.device_list = ["inv001"]
        ge_cloud.evc_device_list = ["evc-001"]
        ge_cloud.pending_writes = {"inv001": []}

        status_messages = []

        def capture_status(message, had_errors=False, **kwargs):
            status_messages.append(message)

        ge_cloud.base.record_status = capture_status

        async def benign(*args, **kwargs):
            return {}

        async def status_ok(device, previous):
            ge_cloud.api_auth_failed = False
            return {"power": 1}

        async def status_auth_fail(device, previous):
            ge_cloud.api_auth_failed = True
            return {}

        async def evc_clears_flag(uuid, previous):
            ge_cloud.api_auth_failed = False
            return {"serial_number": "evc-serial"}

        async def evc_sets_flag(uuid, previous):
            ge_cloud.api_auth_failed = True
            return {"serial_number": "evc-serial"}

        ge_cloud.publish_status = benign
        ge_cloud.async_get_inverter_meter = benign
        ge_cloud.publish_meter = benign
        ge_cloud.async_get_device_info = benign
        ge_cloud.publish_info = benign
        ge_cloud.async_get_evc_device_data = benign
        ge_cloud.async_get_evc_sessions = benign
        ge_cloud.publish_evc_data = benign
        # Account details are not under test; without a stub, run() fetches them from the live API with fake credentials
        ge_cloud.async_get_account = benign

        denied = "access denied"

        # Case 1: inverter status auth-fails on a poll cycle -> report denied, even though the later
        # EVC call clears the global flag.
        ge_cloud.async_get_inverter_status = status_auth_fail
        ge_cloud.async_get_evc_device = evc_clears_flag
        status_messages.clear()
        await ge_cloud.run(seconds=300, first=False)
        if not any(denied in m for m in status_messages):
            print("ERROR: inverter auth failure on a poll cycle should report access-denied, got {}".format(status_messages))
            return 1

        # Case 2 (cadence): a stale flag on a non-poll 60s tick must NOT re-report.
        ge_cloud.api_auth_failed = True
        status_messages.clear()
        await ge_cloud.run(seconds=60, first=False)
        if any(denied in m for m in status_messages):
            print("ERROR: non-poll 60s tick must not re-report denied from a stale flag, got {}".format(status_messages))
            return 1

        # Case 3 (scope): inverter ok but an EVC-only 403 must NOT report inverter access-denied.
        ge_cloud.api_auth_failed = False
        ge_cloud.async_get_inverter_status = status_ok
        ge_cloud.async_get_evc_device = evc_sets_flag
        status_messages.clear()
        await ge_cloud.run(seconds=300, first=False)
        if any(denied in m for m in status_messages):
            print("ERROR: an EVC-only auth failure must not report inverter access-denied, got {}".format(status_messages))
            return 1

        return 0

    return run_async(test())


def _test_async_get_inverter_data_non_auth_clears_flag(my_predbat):
    """A non-401/403 response (404/429/5xx) must clear a previously-set api_auth_failed flag, so a
    transient failure after an auth failure is not reported as an ongoing access-denied condition."""

    async def test():
        ge_cloud = MockGECloudDirect()

        for status in (404, 429, 500):
            ge_cloud.api_auth_failed = True
            mock_response = create_aiohttp_mock_response(status=status, json_data={"error": "x"})
            mock_session = create_aiohttp_mock_session(mock_response)

            with patch("aiohttp.ClientSession") as mock_session_class:
                with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                    mock_session_class.return_value = mock_session

                    try:
                        await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
                    except GECloudRateLimited:
                        # A 429 raises and holds off later calls; end the hold so the next status is sent
                        ge_cloud.end_rate_limit_hold()

                    if ge_cloud.api_auth_failed:
                        print("ERROR: a {} response should clear api_auth_failed (not an auth failure)".format(status))
                        return 1
        return 0

    return run_async(test())


def _test_rejection_logs_name_device_and_setting(my_predbat):
    """A settings read GivEnergy rejects must log the device serial and setting id it was for, not the
    raw endpoint template with literal {inverter_serial_number}/{setting_id} placeholders (#5777) -
    for the per-attempt retryable warning, the retries-exhausted warning and the terminal one."""

    async def test():
        expected = "inverter/inv001/settings/17/read"
        cases = [
            # (description, HTTP status, response body, expected log fragments)
            ("retryable -1", 200, {"data": {"success": True, "value": -1}}, ["Request to {} was rejected: the device did not respond before the request timed out (code -1)".format(expected)]),
            ("terminal -7", 200, {"data": {"success": False, "value": -7, "message": "Inverter Locked"}}, ["Request to {} was rejected: Inverter Locked (code -7), not retrying".format(expected)]),
            ("retries exhausted", 500, {"error": "x"}, ["Failed to get data from {}, response code 500".format(expected), "Failed to get data from {}".format(expected)]),
        ]
        for description, status, body, fragments in cases:
            ge_cloud = MockGECloudDirect()
            mock_response = create_aiohttp_mock_response(status=status, json_data=body)
            mock_session = create_aiohttp_mock_session(mock_response)

            with patch("aiohttp.ClientSession") as mock_session_class:
                with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                    mock_session_class.return_value = mock_session
                    await ge_cloud.async_get_inverter_data_retry(GE_API_INVERTER_READ_SETTING, serial="inv001", setting_id=17, post=True)

            templated = [message for message in ge_cloud.log_messages if "{inverter_serial_number}" in message or "{setting_id}" in message]
            if templated:
                print("ERROR: {}: log printed the unformatted endpoint template: {}".format(description, templated))
                return 1
            # Matched as line endings, so the retry wrapper's bare "Failed to get data from <path>" is told apart from the per-request one
            for fragment in fragments:
                if not any(message.endswith(fragment) for message in ge_cloud.log_messages):
                    print("ERROR: {}: expected a log ending '{}', got {}".format(description, fragment, ge_cloud.log_messages))
                    return 1
        return 0

    return run_async(test())


def _test_run_auth_status_reported_on_transition_only(my_predbat):
    """A persistent inverter auth failure must report access-denied only once (on transition), not
    on every poll cycle, to avoid inflating the HA error_count. A new episode after recovery reports
    again."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.device_list = ["inv001"]
        ge_cloud.evc_device_list = []
        ge_cloud.pending_writes = {"inv001": []}

        status_messages = []
        ge_cloud.base.record_status = lambda message, had_errors=False, **kwargs: status_messages.append(message)

        async def benign(*args, **kwargs):
            return {}

        async def status_auth_fail(device, previous):
            ge_cloud.api_auth_failed = True
            return {}

        async def status_ok(device, previous):
            ge_cloud.api_auth_failed = False
            return {"power": 1}

        ge_cloud.publish_status = benign
        ge_cloud.async_get_inverter_meter = benign
        ge_cloud.publish_meter = benign
        ge_cloud.async_get_device_info = benign
        ge_cloud.publish_info = benign
        # Account details are not under test; without a stub, run() fetches them from the live API with fake credentials
        ge_cloud.async_get_account = benign
        # The 600s tick is also a register read
        ge_cloud.async_get_inverter_settings = benign

        denied = "access denied"

        # Two consecutive denied poll cycles -> reported only once.
        ge_cloud.async_get_inverter_status = status_auth_fail
        await ge_cloud.run(seconds=300, first=False)
        await ge_cloud.run(seconds=600, first=False)
        count = sum(1 for m in status_messages if denied in m)
        if count != 1:
            print("ERROR: a persistent auth denial should report once (transition), got {} reports".format(count))
            return 1

        # Recover, then deny again -> reported again (new episode).
        ge_cloud.async_get_inverter_status = status_ok
        # Polls are made by the clock, which this mock holds still, so let this run poll as a later minute would
        ge_cloud.last_status_poll = None
        await ge_cloud.run(seconds=900, first=False)
        ge_cloud.async_get_inverter_status = status_auth_fail
        status_messages.clear()
        ge_cloud.last_status_poll = None
        await ge_cloud.run(seconds=1200, first=False)
        if not any(denied in m for m in status_messages):
            print("ERROR: a new denial episode after recovery should report again")
            return 1
        return 0

    return run_async(test())


def _rate_limit_session(responses):
    """A patched aiohttp session answering with responses in turn (each a status, or a (status, headers) pair)."""
    built = []
    for item in responses:
        status, headers = item if isinstance(item, tuple) else (item, {})
        response = create_aiohttp_mock_response(status=status, json_data={"data": {"ok": True}} if status == 200 else {"error": "Too many requests"})
        response.headers = headers
        built.append(response)
    return create_aiohttp_mock_session(built)


def _test_run_auth_denied_status_mode_aware(my_predbat):
    """The access-denied status names the remedy for the auth mode: a partner (OAuth) connection is reconnected in
    Predbat.com, as it has no personal API key, while API key mode keeps its existing wording."""

    async def test():
        key_wording = "Warn: GivEnergy cloud API access denied — check your GivEnergy API key. A GivEnergy Premium subscription is now required for API access (since May 2026). PredBat cannot read live inverter data."
        for oauth in (False, True):
            ge_cloud = MockGECloudDirect()
            if oauth:
                ge_cloud._init_oauth("oauth", "partner-token", (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(), "givenergy_cloud")
            ge_cloud.automatic = False
            ge_cloud.device_list = ["inv001"]
            ge_cloud.evc_device_list = []
            ge_cloud.pending_writes = {"inv001": []}

            status_messages = []
            ge_cloud.base.record_status = lambda message, had_errors=False, **kwargs: status_messages.append((message, had_errors))

            async def benign(*args, **kwargs):
                return {}

            async def status_auth_fail(device, previous, ge_cloud=ge_cloud):
                ge_cloud.api_auth_failed = True
                return {}

            ge_cloud.publish_status = benign
            ge_cloud.async_get_inverter_meter = benign
            ge_cloud.publish_meter = benign
            ge_cloud.async_get_device_info = benign
            ge_cloud.publish_info = benign
            # Account details are not under test; without a stub, run() fetches them from the live API with fake credentials
            ge_cloud.async_get_account = benign
            ge_cloud.async_get_inverter_status = status_auth_fail

            await ge_cloud.run(seconds=300, first=False)
            if len(status_messages) != 1 or not status_messages[0][1]:
                print("ERROR: oauth={} expected one access-denied status with had_errors, got {}".format(oauth, status_messages))
                return 1
            message = status_messages[0][0]
            if oauth:
                if "reconnect GivEnergy" not in message or "API key" in message or "access denied" not in message:
                    print("ERROR: a partner connection should be told to reconnect GivEnergy, not to check an API key, got {}".format(message))
                    return 1
            elif message != key_wording:
                print("ERROR: API key mode should keep its existing wording, got {}".format(message))
                return 1
        return 0

    return run_async(test())


def _test_run_reports_inverter_error(my_predbat):
    """An inverter whose GivEnergy status stays at Error makes the component unhealthy, so the run status names it.

    The status comes from system-data/latest on each poll cycle. A battery that has stopped charging and
    discharging otherwise leaves Predbat planning as normal with a clean status. A short Error is not
    reported, a device no longer polled is not reported, and recovery clears it.
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.api_started = True
        ge_cloud.device_list = ["inv001"]
        ge_cloud.evc_device_list = []
        ge_cloud.pending_writes = {"inv001": [], "inv002": []}

        async def benign(*args, **kwargs):
            return {}

        current = {"status": "Error"}

        async def status(device, previous):
            return dict(current)

        ge_cloud.async_get_inverter_status = status
        ge_cloud.publish_status = benign
        ge_cloud.async_get_inverter_meter = benign
        ge_cloud.publish_meter = benign
        ge_cloud.async_get_device_info = benign
        ge_cloud.publish_info = benign
        ge_cloud.async_get_account = benign
        ge_cloud.async_get_inverter_settings = benign

        start = ge_cloud._now_utc_exact
        await ge_cloud.run(seconds=300, first=False)
        if not ge_cloud.is_alive() or ge_cloud.health_message() is not None:
            print("ERROR: an Error status just seen should not yet be reported, got alive={} message={}".format(ge_cloud.is_alive(), ge_cloud.health_message()))
            return 1

        ge_cloud._now_utc_exact = start + timedelta(minutes=29)
        await ge_cloud.run(seconds=600, first=False)
        if not ge_cloud.is_alive():
            print("ERROR: an Error status under 30 minutes old should not be reported")
            return 1

        ge_cloud._now_utc_exact = start + timedelta(minutes=31)
        await ge_cloud.run(seconds=900, first=False)
        message = ge_cloud.health_message() or ""
        if ge_cloud.is_alive():
            print("ERROR: an inverter reporting Error for over 30 minutes should make the component unhealthy")
            return 1
        if "INV001" not in message or "Error" not in message or start.astimezone(ge_cloud.local_tz).strftime("%H:%M") not in message:
            print("ERROR: the health message should name the inverter, the Error status and when it started, got {}".format(message))
            return 1

        # A device that is no longer polled is not reported, even though its last status was Error
        ge_cloud.device_list = ["inv002"]
        current = {"status": "Normal"}
        await ge_cloud.run(seconds=1200, first=False)
        if not ge_cloud.is_alive() or ge_cloud.health_message() is not None:
            print("ERROR: a device no longer polled should not be reported, got {}".format(ge_cloud.health_message()))
            return 1

        # Compared without case, and recovery clears it
        ge_cloud.device_list = ["inv001"]
        current = {"status": "ERROR"}
        await ge_cloud.run(seconds=1500, first=False)
        ge_cloud._now_utc_exact = start + timedelta(minutes=70)
        await ge_cloud.run(seconds=1800, first=False)
        if ge_cloud.is_alive():
            print("ERROR: an ERROR status should be reported like Error")
            return 1
        current = {"status": "Normal"}
        # Status polls follow the clock (#6471), so move it on to the next poll mark
        ge_cloud._now_utc_exact = start + timedelta(minutes=75)
        await ge_cloud.run(seconds=2100, first=False)
        if not ge_cloud.is_alive() or ge_cloud.health_message() is not None:
            print("ERROR: a Normal status should clear the report, got {}".format(ge_cloud.health_message()))
            return 1
        return 0

    return run_async(test())


def _inverter_error_ge_cloud(statuses, storage=None):
    """A MockGECloudDirect polling inv001 whose status reads are taken from statuses[0]["status"], with everything else stubbed."""
    ge_cloud = MockGECloudDirect()
    ge_cloud.automatic = False
    ge_cloud.api_started = True
    ge_cloud.device_list = ["inv001"]
    ge_cloud.evc_device_list = []
    ge_cloud.pending_writes = {"inv001": []}
    ge_cloud._mock_storage = storage

    async def benign(*args, **kwargs):
        return {}

    async def status(device, previous):
        return {"status": statuses[0]}

    ge_cloud.async_get_inverter_status = status
    ge_cloud.publish_status = benign
    ge_cloud.async_get_inverter_meter = benign
    ge_cloud.publish_meter = benign
    ge_cloud.async_get_device_info = benign
    ge_cloud.publish_info = benign
    ge_cloud.async_get_account = benign
    ge_cloud.async_get_inverter_settings = benign
    return ge_cloud


def _test_inverter_error_survives_unknown_and_restart(my_predbat):
    """An Error report is not reset by a poll with no status, nor by a restart, and names the day it started.

    Gateway systems intermittently answer with every value null and status "Unknown", which says nothing
    about the fault. A restart (Predbat itself unhealthy can be restarted by a liveness check) must keep
    when the error was first seen, or every restart would hide the fault for another 30 minutes.
    """

    async def test():
        statuses = ["Error"]
        start = datetime(2026, 12, 3, 9, 26, tzinfo=timezone.utc)

        # "Unknown" and an empty status leave the error clock running
        ge_cloud = _inverter_error_ge_cloud(statuses)
        ge_cloud._now_utc_exact = start
        await ge_cloud.run(seconds=300, first=False)
        for minutes, status in ((10, "Unknown"), (20, ""), (35, "Error")):
            statuses[0] = status
            ge_cloud._now_utc_exact = start + timedelta(minutes=minutes)
            await ge_cloud.run(seconds=300 * (minutes // 5 + 2), first=False)
        if ge_cloud.is_alive():
            print("ERROR: Unknown or empty status polls must not restart the 30 minute error clock")
            return 1
        statuses[0] = "Unknown"
        ge_cloud._now_utc_exact = start + timedelta(minutes=40)
        await ge_cloud.run(seconds=3000, first=False)
        if ge_cloud.is_alive():
            print("ERROR: an Unknown status poll must not clear a reported error")
            return 1
        message = ge_cloud.health_message() or ""
        if "3 Dec 09:26" not in message:
            print("ERROR: the message should give the day and local time the error was first seen, got {}".format(message))
            return 1

        # A restart keeps when the error was first seen, so it is reported on the first poll rather than 30 minutes later
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = StorageLocalFiles(tmpdir, print)
            statuses[0] = "Error"
            first = _inverter_error_ge_cloud(statuses, storage)
            first._now_utc_exact = start
            await first.run(seconds=300, first=False)

            restarted = _inverter_error_ge_cloud(statuses, storage)
            restarted._now_utc_exact = start + timedelta(days=2)
            await restarted.run(seconds=300, first=False)
            if restarted.is_alive() or "3 Dec 09:26" not in (restarted.health_message() or ""):
                print("ERROR: after a restart the error should be reported at once with its original start, got {}".format(restarted.health_message()))
                return 1

            # Recovery is kept in storage too, so the next restart does not bring the old error back
            statuses[0] = "Normal"
            # Status polls follow the clock (#6471), so move it on to the next poll mark
            restarted._now_utc_exact = start + timedelta(days=2, minutes=5)
            await restarted.run(seconds=600, first=False)
            statuses[0] = "Error"
            again = _inverter_error_ge_cloud(statuses, storage)
            again._now_utc_exact = start + timedelta(days=3)
            await again.run(seconds=300, first=False)
            if not again.is_alive():
                print("ERROR: a cleared error must not come back from storage after a restart")
                return 1
        return 0

    return run_async(test())


def _test_inverter_error_dropped_with_device(my_predbat):
    """A device that leaves the account loses its Error start, so if it comes back the 30 minute clock starts again rather than reporting at once."""

    async def test():
        start = datetime(2026, 12, 3, 9, 26, tzinfo=timezone.utc)
        ge_cloud = MockGECloudDirect()
        ge_cloud.apply_devices(_gec_devices(battery=["inv001", "inv002"]), [])
        ge_cloud._now_utc_exact = start
        await ge_cloud.track_inverter_error("inv001", {"status": "Error"})
        await ge_cloud.track_inverter_error("inv002", {"status": "Error"})

        ge_cloud.apply_devices(_gec_devices(battery=["inv002"]), [])
        if "inv001" in ge_cloud.inverter_error_since or "inv002" not in ge_cloud.inverter_error_since:
            print("ERROR: only the departed device's Error start should be dropped, got {}".format(ge_cloud.inverter_error_since))
            return 1

        # Back in the account and still at Error: a new episode, not reported until it has lasted 30 minutes
        ge_cloud.apply_devices(_gec_devices(battery=["inv001", "inv002"]), [])
        ge_cloud._now_utc_exact = start + timedelta(hours=2)
        await ge_cloud.track_inverter_error("inv001", {"status": "Error"})
        await ge_cloud.track_inverter_error("inv002", {"status": "Error"})
        errors = ge_cloud.inverter_errors()
        if "inv001" in errors or "inv002" not in errors:
            print("ERROR: a re-added device should start a fresh Error clock while the device that stayed keeps its own, got {}".format(errors))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_rate_limit(my_predbat):
    """An HTTP 429 raises GECloudRateLimited at once (no 30-second sleep), holds off every later call
    without a request, and says in the log what GivEnergy's daily allowance is (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        mock_session = _rate_limit_session([429, 200])

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
                mock_session_class.return_value = mock_session

                try:
                    await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
                    print("ERROR: Expected GECloudRateLimited for a 429")
                    return 1
                except GECloudRateLimited as e:
                    if not e.quiet:
                        print("ERROR: the 429 is logged where it is received, so the exception should be quiet")
                        return 1
                if mock_sleep.await_count:
                    print("ERROR: a 429 should not sleep, got {} sleeps".format(mock_sleep.await_count))
                    return 1
                if ge_cloud.failures_total != 1 or ge_cloud.requests_total != 1:
                    print("ERROR: Expected one request and one failure, got {} and {}".format(ge_cloud.requests_total, ge_cloud.failures_total))
                    return 1
                if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS:
                    print("ERROR: Expected a {}s hold, got {}".format(RATE_LIMIT_INITIAL_SECONDS, ge_cloud.rate_limit_seconds))
                    return 1
                if not any("HTTP 429" in m and "daily allowance" in m for m in ge_cloud.log_messages):
                    print("ERROR: Expected a warning naming the 429 and the daily allowance, got {}".format(ge_cloud.log_messages))
                    return 1

                # While the hold runs no request is made, and nothing more is logged
                logged = len(ge_cloud.log_messages)
                result = await ge_cloud.async_get_inverter_data_retry(GE_API_DEVICES)
                if result is not None:
                    print("ERROR: Expected None from a held-off retry call, got {}".format(result))
                    return 1
                if ge_cloud.requests_total != 1 or mock_session.get.call_count != 1:
                    print("ERROR: a held-off call made a request ({} requests)".format(ge_cloud.requests_total))
                    return 1
                if len(ge_cloud.log_messages) != logged:
                    print("ERROR: a held-off call should log nothing, got {}".format(ge_cloud.log_messages[logged:]))
                    return 1

                # Once the hold has run out the next call goes out, and an answer ends the hold
                ge_cloud._now_utc_exact = ge_cloud.rate_limit_until + timedelta(seconds=1)
                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
                if result != {"ok": True}:
                    print("ERROR: Expected the call after the hold to succeed, got {}".format(result))
                    return 1
                if ge_cloud.rate_limit_until is not None or ge_cloud.rate_limit_since is not None:
                    print("ERROR: a successful answer should end the hold")
                    return 1
                if not any("answering API calls again" in m for m in ge_cloud.log_messages):
                    print("ERROR: Expected the end of the hold to be logged")
                    return 1
        return 0

    return run_async(test())


def _test_rate_limit_retry_makes_one_request(my_predbat):
    """The retry wrapper gives up after a 429 instead of making ten refused requests (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        mock_session = _rate_limit_session([429] * RETRIES)
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                result = await ge_cloud.async_get_inverter_data_retry(GE_API_INVERTER_STATUS, "inv001")
        if result is not None:
            print("ERROR: Expected None after a 429, got {}".format(result))
            return 1
        if mock_session.get.call_count != 1:
            print("ERROR: Expected 1 request after a 429, got {}".format(mock_session.get.call_count))
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_backoff_and_status(my_predbat):
    """A refused probe doubles the hold up to RATE_LIMIT_MAX_SECONDS, a shorter Retry-After does not cut it, and
    refusals lasting RATE_LIMIT_REPORT_SECONDS are put in Predbat's status once (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        statuses = []
        ge_cloud.base.record_status = lambda message, had_errors=False, **kwargs: statuses.append(message)
        start = ge_cloud._now_utc_exact
        expected = []
        seconds = RATE_LIMIT_INITIAL_SECONDS
        for _ in range(9):
            expected.append(seconds)
            seconds = min(seconds * 2, RATE_LIMIT_MAX_SECONDS)

        mock_session = _rate_limit_session([429] * len(expected) + [(429, {"Retry-After": "300"})])
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                got = []
                for _ in range(len(expected) + 1):
                    try:
                        await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
                    except GECloudRateLimited:
                        pass
                    got.append(ge_cloud.rate_limit_seconds)
                    ge_cloud._now_utc_exact = ge_cloud.rate_limit_until
        if got[:-1] != expected:
            print("ERROR: Expected holds {}, got {}".format(expected, got[:-1]))
            return 1
        if got[-1] != RATE_LIMIT_MAX_SECONDS:
            print("ERROR: Expected a 300s Retry-After not to cut the {}s backoff, got {}".format(RATE_LIMIT_MAX_SECONDS, got[-1]))
            return 1
        if len(statuses) != 1 or "daily API allowance" not in statuses[0]:
            print("ERROR: Expected one status report, got {}".format(statuses))
            return 1
        if ge_cloud.rate_limit_since != start:
            print("ERROR: the episode should date from the first 429")
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_allowance_used(my_predbat):
    """GivEnergy's "fair usage allowance" 429 holds every call until just after midnight UK time, quoting its
    message in the log and, straight away, in Predbat's status (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        statuses = []
        ge_cloud.base.record_status = lambda message, had_errors=False, **kwargs: statuses.append(message)
        # 09:15 GMT on 1 December, as in the report on #6471
        ge_cloud._now_utc_exact = datetime(2026, 12, 1, 9, 15, tzinfo=timezone.utc)
        message = "You\u2019ve used today\u2019s fair usage allowance of 333 calls on your personal API keys. It resets at midnight UK time. See https://api.givenergy.cloud/givenergy-faq?q=fair-usage."
        response = create_aiohttp_mock_response(status=429, json_data={"message": message})
        response.headers = {}
        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session_class.return_value = create_aiohttp_mock_session(response)
            try:
                await ge_cloud.async_get_inverter_data(GE_API_INVERTER_STATUS, "inv001")
                print("ERROR: Expected GECloudRateLimited")
                return 1
            except GECloudRateLimited:
                pass
        midnight = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
        if not (midnight + timedelta(seconds=60) <= ge_cloud.rate_limit_until <= midnight + timedelta(seconds=RATE_LIMIT_RESET_SPREAD_SECONDS)):
            print("ERROR: Expected the hold to end just after midnight UK time, got {}".format(ge_cloud.rate_limit_until))
            return 1
        if len(statuses) != 1 or "333 calls" not in statuses[0]:
            print("ERROR: Expected one status quoting GivEnergy's message, got {}".format(statuses))
            return 1
        if not any("fair usage allowance" in m and "Holding off" in m for m in ge_cloud.log_messages):
            print("ERROR: Expected the log to quote GivEnergy's message, got {}".format(ge_cloud.log_messages))
            return 1
        # British Summer Time: the reset is 23:00 UTC
        summer = next_allowance_reset(datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc))
        if summer != datetime(2026, 7, 1, 23, 0, tzinfo=timezone.utc):
            print("ERROR: in summer the reset should be 23:00 UTC, got {}".format(summer))
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_allowance_just_after_reset(my_predbat):
    """An allowance 429 in the first hour after the midnight reset is backed off and probed, not held for a whole day (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        # 00:20 GMT: a clock a little out, or GivEnergy resetting late
        ge_cloud._now_utc_exact = datetime(2026, 12, 2, 0, 20, tzinfo=timezone.utc)
        response = create_aiohttp_mock_response(status=429, json_data={"message": "You have used today's fair usage allowance of 333 calls on your personal API keys."})
        response.headers = {}
        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session_class.return_value = create_aiohttp_mock_session(response)
            try:
                await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
            except GECloudRateLimited:
                pass
        if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS:
            print("ERROR: Expected a {}s backoff just after the reset, got {}s".format(RATE_LIMIT_INITIAL_SECONDS, ge_cloud.rate_limit_seconds))
            return 1
        # After an allowance hold, a refusal just after the reset starts the backoff afresh rather than doubling the day's hold
        ge_cloud.end_rate_limit_hold()
        ge_cloud.rate_limit_since = datetime(2026, 12, 1, 9, 15, tzinfo=timezone.utc)
        ge_cloud.rate_limit_seconds = 2700
        ge_cloud.rate_limit_allowance = True
        ge_cloud.rate_limit_until = ge_cloud._now_utc_exact - timedelta(seconds=1)
        ge_cloud.start_rate_limit_hold("x", None, "You have used today's fair usage allowance of 333 calls")
        if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS:
            print("ERROR: Expected a fresh {}s backoff after the allowance hold, got {}s".format(RATE_LIMIT_INITIAL_SECONDS, ge_cloud.rate_limit_seconds))
            return 1
        # The clock-change days: 00:30 UK is within the first hour after the reset on the 23 and 25-hour days too
        for when in (datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc), datetime(2026, 10, 24, 23, 30, tzinfo=timezone.utc)):
            if allowance_hold_until(when, "fair usage allowance") is not None:
                print("ERROR: at {} (00:30 UK) an allowance refusal should back off, not hold to the next midnight".format(when))
                return 1
        if next_allowance_reset(datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc)) != datetime(2026, 3, 29, 23, 0, tzinfo=timezone.utc):
            print("ERROR: the reset after midday on the spring-forward day is 23:00 UTC")
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_write_logged(my_predbat):
    """A write stopped by a running 429 hold makes no request but says in the log what was not written (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.rate_limit_since = ge_cloud._now_utc_exact
        ge_cloud.rate_limit_until = ge_cloud._now_utc_exact + timedelta(hours=1)
        with patch("aiohttp.ClientSession") as mock_session_class:
            result = await ge_cloud.async_write_inverter_setting("inv001", 64, "00:30")
            if mock_session_class.called:
                print("ERROR: a held-off write made a request")
                return 1
        if result is not None:
            print("ERROR: Expected None from a held-off write, got {}".format(result))
            return 1
        if not any("not writing setting id 64" in m and "held off" in m for m in ge_cloud.log_messages):
            print("ERROR: Expected the lost write to be logged, got {}".format(ge_cloud.log_messages))
            return 1
        return 0

    return run_async(test())


def _test_status_time_carried_and_charger_tick(my_predbat):
    """Between status polls the inverter clock is carried forward (so the poll's age is not read as clock skew),
    and charger control is ticked every CHARGER_TICK_MINUTES by the clock, not only with the status poll (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        # Polled less often than the plan runs, where the clock is carried (the 5-minute default is checked at the end)
        ge_cloud.status_poll_seconds = 15 * 60
        ticks = []

        async def tick(now):
            ticks.append(now.strftime("%H:%M"))

        async def nothing(*args, **kwargs):
            return None

        ge_cloud.charger_control_tick = tick
        ge_cloud.async_get_account = nothing
        ge_cloud.update_site = nothing
        ge_cloud.async_get_inverter_settings = nothing
        ge_cloud.check_control_reread_triggers = lambda first: None
        hour = datetime(2026, 12, 1, 10, 0, 5, tzinfo=timezone.utc)
        # Last polled at 10:14, the inverter clock then reading 10:13:40
        ge_cloud.last_status_poll = hour + timedelta(minutes=14)
        await ge_cloud.publish_status("inv001", {"time": "2026-12-01T10:13:40Z"})
        ge_cloud._now_utc_exact = hour + timedelta(minutes=14)
        ge_cloud.status_time_seen["inv001"] = ("2026-12-01T10:13:40Z", ge_cloud._now_utc_exact)

        for minute in (20, 21):
            ge_cloud._now_utc_exact = hour + timedelta(minutes=minute)
            await ge_cloud.run(seconds=minute * 60, first=False)
        time_entity = "sensor.predbat_gecloud_inv001_time"
        state = ge_cloud.dashboard_items.get(time_entity, {}).get("state")
        if state != "2026-12-01T10:20:40Z":
            print("ERROR: at 10:21 the clock read at 10:14 as 10:13:40 should be published as 10:20:40, got {}".format(state))
            return 1
        if ticks != ["10:20"]:
            print("ERROR: charger control should tick at 10:20 (a 5-minute mark) and not 10:21, got {}".format(ticks))
            return 1
        # The 10:25 tick missed (a run overran it): made at the next run, 10:26
        ge_cloud._now_utc_exact = hour + timedelta(minutes=26)
        await ge_cloud.run(seconds=26 * 60, first=False)
        if ticks != ["10:20", "10:26"]:
            print("ERROR: a missed 10:25 charger tick should be made at 10:26, got {}".format(ticks))
            return 1
        ge_cloud._now_utc_exact = hour + timedelta(minutes=21)

        # One missed poll is absorbed: carried in full 21 minutes on
        ge_cloud._now_utc_exact = hour + timedelta(minutes=14 + 21)
        ge_cloud.publish_status_time_carried()
        state = ge_cloud.dashboard_items[time_entity]["state"]
        if state != "2026-12-01T10:34:40Z":
            print("ERROR: a reading one missed poll old should be carried in full, got {}".format(state))
            return 1
        # An inverter that stops reporting: carried by at most two poll intervals (30 minutes here), so its age beyond
        # that shows as clock skew
        ge_cloud._now_utc_exact = hour + timedelta(minutes=14 + 31)
        ge_cloud.publish_status_time_carried()
        state = ge_cloud.dashboard_items[time_entity]["state"]
        if state != "2026-12-01T10:43:40Z":
            print("ERROR: a reading older than two poll intervals should be carried by that much only, got {}".format(state))
            return 1
        # ... unless GivEnergy is refusing calls, when the refusal is reported and the reading is carried for the hold
        ge_cloud.rate_limit_since = hour
        ge_cloud.rate_limit_until = ge_cloud._now_utc_exact + timedelta(hours=1)
        ge_cloud.publish_status_time_carried()
        if ge_cloud.dashboard_items[time_entity]["state"] == "2026-12-01T10:13:40Z":
            print("ERROR: during a 429 hold the reading should be carried forward")
            return 1
        # A held poll hands back the same status: publish_status carries it too rather than putting the old time back
        await ge_cloud.publish_status("inv001", {"time": "2026-12-01T10:13:40Z"})
        if ge_cloud.dashboard_items[time_entity]["state"] == "2026-12-01T10:13:40Z":
            print("ERROR: publish_status should carry an unchanged reading forward during a hold")
            return 1
        # At the 5-minute default nothing is carried, as before #6471, and an unchanged reading is not written again
        ge_cloud.rate_limit_since = None
        ge_cloud.rate_limit_until = None
        ge_cloud.status_poll_seconds = 5 * 60
        ge_cloud._now_utc_exact = hour + timedelta(minutes=17)
        ge_cloud.publish_status_time_carried()
        if ge_cloud.dashboard_items[time_entity]["state"] != "2026-12-01T10:13:40Z":
            print("ERROR: at a 5-minute poll the reading should not be carried, got {}".format(ge_cloud.dashboard_items[time_entity]["state"]))
            return 1
        ge_cloud.dashboard_items[time_entity]["state"] = "written elsewhere"
        ge_cloud._now_utc_exact = hour + timedelta(minutes=18)
        ge_cloud.publish_status_time_carried()
        if ge_cloud.dashboard_items[time_entity]["state"] != "written elsewhere":
            print("ERROR: an unchanged clock reading should not be republished every minute")
            return 1
        # A hold from 10:20 to 11:00, after the reading seen at 10:14 (as 10:13:40), ended by a call answered at 11:01
        # (a 5xx, or another call that succeeds) while the status poll fails: the hold stays carried rather than being
        # read as skew, from one 5-minute poll before its first refusal (10:15), not from when the reading was seen
        ge_cloud.rate_limit_since = hour + timedelta(minutes=20)
        ge_cloud.rate_limit_until = hour + timedelta(hours=1)
        ge_cloud._now_utc_exact = hour + timedelta(hours=1, minutes=1)
        ge_cloud.end_rate_limit_hold()
        if ge_cloud.rate_limit_until is not None:
            print("ERROR: an answered call should end the hold")
            return 1
        ge_cloud._now_utc_exact = hour + timedelta(hours=1, minutes=3)
        ge_cloud.publish_status_time_carried()
        if ge_cloud.dashboard_items[time_entity]["state"] != "2026-12-01T10:58:40Z":
            print("ERROR: after a hold the reading should stay carried by the hold's length, got {}".format(ge_cloud.dashboard_items[time_entity]["state"]))
            return 1
        # A new reading drops the banked hold
        await ge_cloud.publish_status("inv001", {"time": "2026-12-01T11:03:10Z"})
        if "inv001" in ge_cloud.status_time_held or ge_cloud.dashboard_items[time_entity]["state"] != "2026-12-01T11:03:10Z":
            print("ERROR: a new reading should be published as read and drop the banked hold, got {} {}".format(ge_cloud.status_time_held, ge_cloud.dashboard_items[time_entity]["state"]))
            return 1
        return 0

    return run_async(test())


def _test_note_load_reading(my_predbat):
    """Each complete status poll tells Predbat when the house load was last read, for the Octopus Intelligent low-load
    test (#6471): dated by the inverter's own clock within limits, only for a new status with a fresh meter, the oldest
    device still reporting, and not when the house load is taken from elsewhere or status is polled as often as the
    plan runs."""

    async def test():
        ge_cloud = MockGECloudDirect()
        # Polled less often than the plan runs, where the guard applies (the 5-minute default is checked at the end)
        ge_cloud.status_poll_seconds = 15 * 60
        ge_cloud.device_list = ["inv001", "inv002"]
        ge_cloud.config_args["load_today"] = ["sensor.predbat_gecloud_inv001_consumption_total"]
        hour = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        times = {"inv001": "2026-12-01T10:13:40Z", "inv002": "2026-12-01T10:13:50Z"}
        # {device: how its meter call answers}: a reading by default; "timeout" (no answer), "empty" (a 200 with no data
        # or a 4xx, both {}), "nulls" (a Gateway's new time with every reading null) and "no_total" (today's counters
        # but a null total, which consumption_total - load_today here - is published from) bring no new load reading
        meter_mode = {}

        async def get_status(device, previous):
            return {"time": times[device]}

        async def get_data(endpoint, serial="", *args, **kwargs):
            if endpoint != GE_API_INVERTER_METER:
                return None
            mode = meter_mode.get(serial)
            if mode == "timeout":
                return None
            if mode == "empty":
                return {}
            today = {"consumption": 12.5, "grid": {"import": 3.0, "export": 1.0}}
            if mode == "nulls":
                return {"time": times[serial], "today": {"consumption": None, "grid": {"import": None, "export": None}}, "total": {"consumption": None}}
            if mode == "no_total":
                return {"time": times[serial], "today": today, "total": None}
            return {"time": times[serial], "today": today, "total": {"consumption": 21566.6}}

        async def nothing(*args, **kwargs):
            return None

        ge_cloud.async_get_inverter_status = get_status
        ge_cloud.async_get_inverter_data_retry = get_data
        for name in ("publish_meter", "publish_info", "publish_site_export_limit", "async_get_device_info", "async_get_account", "update_site", "async_get_inverter_settings", "charger_control_tick"):
            setattr(ge_cloud, name, nothing)
        ge_cloud.device_info_due = lambda device: False
        ge_cloud.check_control_reread_triggers = lambda first: None

        async def no_settings(device, previous=None, **kwargs):
            return {}

        ge_cloud.async_get_inverter_settings = no_settings

        async def poll(minute):
            ge_cloud._now_utc_exact = hour + timedelta(minutes=minute)
            ge_cloud.last_status_poll = None
            await ge_cloud.run(seconds=minute * 60, first=False)
            return ge_cloud.base.load_reading_at.get("gecloud")

        max_age = 2 * ge_cloud.status_poll_seconds + STATUS_TIME_CARRY_MARGIN_SECONDS
        # Dated by the inverter's clock, the older of the two devices
        got = await poll(14)
        if got != (hour + timedelta(minutes=13, seconds=40), max_age):
            print("ERROR: the poll should be dated by the oldest device's reading, got {}".format(got))
            return 1
        # The same readings handed back (GivEnergy not yet updated, or a 429 hold) do not move the time
        got = await poll(29)
        if got != (hour + timedelta(minutes=13, seconds=40), max_age):
            print("ERROR: unchanged readings should not move the time, got {}".format(got))
            return 1
        # A new status whose meter call brought no new house load reading is not a complete reading
        times.update(inv002="2026-12-01T10:43:50Z")
        for second, mode in ((40, "timeout"), (41, "empty"), (42, "nulls"), (43, "no_total")):
            times["inv001"] = "2026-12-01T10:43:{}Z".format(second)
            meter_mode["inv001"] = mode
            got = await poll(44)
            if got != (hour + timedelta(minutes=13, seconds=40), max_age):
                print("ERROR: a new status with a meter call answered '{}' should not count, got {}".format(mode, got))
                return 1
        # Once inv001 has stopped reporting for longer than max_age it no longer holds the time back
        got = await poll(14 + max_age // 60 + 1)
        if got != (hour + timedelta(minutes=43, seconds=50), max_age):
            print("ERROR: a device that has stopped reporting should be left out, got {}".format(got))
            return 1
        # A slow inverter clock is trusted only STATUS_TIME_CARRY_MARGIN_SECONDS back; a fast one not past arrival
        meter_mode.clear()
        times.update(inv001="2026-12-01T09:00:00Z", inv002="2026-12-01T12:00:00Z")
        when = hour + timedelta(minutes=75)
        got = await poll(75)
        if got != (when - timedelta(seconds=STATUS_TIME_CARRY_MARGIN_SECONDS), max_age) or ge_cloud.load_read_at["inv002"] != when:
            print("ERROR: inverter clocks should be clamped, got {} and {}".format(got, ge_cloud.load_read_at))
            return 1
        # The house load from elsewhere: nothing recorded, and an old entry is dropped
        ge_cloud.config_args["load_today"] = "sensor.house_load_total"
        times.update(inv001="2026-12-01T11:29:40Z", inv002="2026-12-01T11:29:50Z")
        got = await poll(90)
        if got is not None:
            print("ERROR: nothing should be recorded when load_today is not from GE Cloud, got {}".format(got))
            return 1
        # Polled every 5 minutes, as the plan runs: each plan has a reading from its own window, so nothing is recorded
        # and an old entry is dropped
        ge_cloud.config_args["load_today"] = ["sensor.predbat_gecloud_inv001_consumption_total"]
        times.update(inv001="2026-12-01T11:44:40Z", inv002="2026-12-01T11:44:50Z")
        got = await poll(105)
        if got is None:
            print("ERROR: at 15 minutes a reading should be recorded again before the 5-minute check")
            return 1
        ge_cloud.status_poll_seconds = 5 * 60
        times.update(inv001="2026-12-01T11:49:40Z", inv002="2026-12-01T11:49:50Z")
        got = await poll(110)
        if got is not None:
            print("ERROR: nothing should be recorded when status is polled every 5 minutes, got {}".format(got))
            return 1
        return 0

    return run_async(test())


def _test_ems_meter_read_skipped(my_predbat):
    """Behind an EMS, with a personal API key, a battery or PV inverter's meter is read only while something uses its
    meter sensors (#6702): the EMS supplies the house load, import, export and solar, so each poll saves a call per
    device. Read as before with a partner (OAuth) connection, without an EMS, when apps.yaml names one of the
    device's meter sensors, and for a PV inverter under ge_cloud_automatic_split_pv. A device not read no longer
    holds back the house load reading time."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.status_poll_seconds = 30 * 60
        devices = {"gateway": None, "ems": "ems001", "battery": ["inv001", "inv002"], "battery_meters": {}, "pv": ["pv001"], "site_ids": {}}
        ge_cloud.devices_dict = devices
        ge_cloud.device_list, ge_cloud.ems_device, ge_cloud.gateway_device = ge_cloud.select_poll_devices(devices)
        # As ge_cloud_automatic binds them under an EMS: nothing names a battery or PV inverter's meter sensors
        ge_cloud.config_args["load_today"] = ["sensor.predbat_gecloud_ems001_consumption_derived_today"]
        ge_cloud.config_args["import_today"] = ["sensor.predbat_gecloud_ems001_grid_import_total"]
        ge_cloud.config_args["soc_percent"] = ["sensor.predbat_gecloud_inv001_battery_percent", "sensor.predbat_gecloud_inv002_battery_percent"]
        hour = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        status_times = {}
        meter_calls = []

        async def get_status(device, previous):
            return {"time": status_times[device]}

        async def get_data(endpoint, serial="", *args, **kwargs):
            if endpoint != GE_API_INVERTER_METER:
                return None
            meter_calls.append(serial)
            today = {"solar": 1.0, "consumption": 12.5, "grid": {"import": 3.0, "export": 1.0}, "battery": {"charge": 2.0, "discharge": 1.5}}
            return {"time": status_times[serial], "today": today, "total": {"consumption": 21566.6}}

        async def nothing(*args, **kwargs):
            return None

        async def no_settings(device, previous=None, **kwargs):
            return {}

        ge_cloud.async_get_inverter_status = get_status
        ge_cloud.async_get_inverter_data_retry = get_data
        for name in ("publish_meter", "publish_info", "publish_site_export_limit", "async_get_device_info", "async_get_account", "update_site", "charger_control_tick"):
            setattr(ge_cloud, name, nothing)
        ge_cloud.async_get_inverter_settings = no_settings
        ge_cloud.device_info_due = lambda device: False
        ge_cloud.check_control_reread_triggers = lambda first: None

        async def poll(minute):
            """One status poll at hour + minute, every device reporting a reading taken 20 s before it (the EMS 10 s before)"""
            meter_calls.clear()
            now = hour + timedelta(minutes=minute)
            for device in ge_cloud.device_list:
                status_times[device] = (now - timedelta(seconds=10 if device == "ems001" else 20)).strftime("%Y-%m-%dT%H:%M:%SZ")
            ge_cloud._now_utc_exact = now
            ge_cloud.last_status_poll = None
            await ge_cloud.run(seconds=minute * 60, first=False)
            return sorted(meter_calls)

        # A reading of inv001 from an earlier poll, when its meter was still read, would hold the load time back
        ge_cloud.load_read_at["inv001"] = hour - timedelta(minutes=5)
        calls = await poll(30)
        if calls != ["ems001"]:
            print("ERROR: behind an EMS with an API key only the EMS meter should be read, got {}".format(calls))
            return 1
        if "inv001" in ge_cloud.load_read_at or ge_cloud.meter_new.get("inv001") or ge_cloud.meter_new.get("pv001"):
            print("ERROR: a device not read should leave no load reading behind, got {} {}".format(ge_cloud.load_read_at, ge_cloud.meter_new))
            return 1
        got = ge_cloud.base.load_reading_at.get("gecloud")
        if got is None or got[0] != hour + timedelta(minutes=30, seconds=-10):
            print("ERROR: the house load should be dated by the EMS reading alone, got {}".format(got))
            return 1

        # A hand-written apps.yaml naming one of inv002's meter sensors (here behind an attribute) keeps that one read
        ge_cloud.config_args["battery_charge_today"] = {"entity": "sensor.predbat_gecloud_inv002_battery_charge_today$state"}
        calls = await poll(60)
        if calls != ["ems001", "inv002"]:
            print("ERROR: a device whose meter sensor apps.yaml names should be read, got {}".format(calls))
            return 1
        ge_cloud.config_args.pop("battery_charge_today")

        # ge_cloud_automatic_split_pv binds pv_today to each PV inverter's own solar total
        ge_cloud.config_args["ge_cloud_automatic_split_pv"] = True
        calls = await poll(90)
        if calls != ["ems001", "pv001"]:
            print("ERROR: under ge_cloud_automatic_split_pv the PV inverter's meter should be read, got {}".format(calls))
            return 1
        ge_cloud.config_args.pop("ge_cloud_automatic_split_pv")

        # A partner (OAuth) connection is not held to the personal key's daily allowance
        ge_cloud.auth_method = "oauth"
        calls = await poll(120)
        if calls != ["ems001", "inv001", "inv002", "pv001"]:
            print("ERROR: with OAuth every device's meter should be read, got {}".format(calls))
            return 1
        ge_cloud.auth_method = "api_key"

        # No EMS: every inverter's meter is read, as before
        devices = dict(devices, ems=None)
        ge_cloud.devices_dict = devices
        ge_cloud.device_list, ge_cloud.ems_device, ge_cloud.gateway_device = ge_cloud.select_poll_devices(devices)
        calls = await poll(150)
        if calls != ["inv001", "inv002", "pv001"]:
            print("ERROR: without an EMS every inverter's meter should be read, got {}".format(calls))
            return 1
        return 0

    return run_async(test())


def _test_meter_has_load_reading(my_predbat):
    """A meter response is a new house load reading only if it carries what load_today reads from that device: total
    consumption for an inverter, the daily balance counters for an EMS (#6471)."""
    ge_cloud = MockGECloudDirect()
    ge_cloud.ems_device = "ems001"
    today = {"solar": 1.7, "grid": {"import": 36.9, "export": 0.8}, "battery": {"charge": 10.2, "discharge": 5.4}, "consumption": 32.4}
    seen = {"today": today}
    no_pv_or_battery = {"today": {"solar": None, "grid": {"import": 1.0, "export": 0.0}, "battery": {"charge": None, "discharge": None}}}
    cases = [
        ("inverter reading", "inv001", {"today": today, "total": {"consumption": 21566.6}}, True),
        ("inverter, today null but total good", "inv001", {"today": None, "total": {"consumption": 21566.6}}, True),
        ("inverter, total null", "inv001", {"today": today, "total": None}, False),
        ("inverter, total consumption null", "inv001", {"today": today, "total": {"consumption": None, "solar": 6539.5}}, False),
        ("inverter, empty", "inv001", {}, False),
        ("inverter, not a dict", "inv001", None, False),
        ("EMS reading", "ems001", {"today": today, "total": None}, True),
        ("EMS without battery or solar", "ems001", {"today": {"grid": {"import": 1.0, "export": 0.0}}}, True),
        ("EMS, grid import null", "ems001", {"today": dict(today, grid={"import": None, "export": 0.8})}, False),
        ("EMS, solar null after a value", "ems001", {"today": dict(today, solar=None)}, False),
        ("EMS, battery charge null after a value", "ems001", {"today": dict(today, battery={"charge": None, "discharge": 5.4})}, False),
        ("EMS, battery section null after a value", "ems001", {"today": dict(today, battery=None)}, False),
        ("EMS, only total", "ems001", {"total": {"consumption": 21566.6}}, False),
        ("EMS, no panels or battery: always null", "ems001", no_pv_or_battery, True),
        ("EMS, battery section always null", "ems001", {"today": dict(no_pv_or_battery["today"], battery=None)}, True),
    ]
    failed = 0
    for name, serial, meter, expected in cases:
        # The previous meter held every counter, except at a site whose solar and battery have never had a value
        previous = no_pv_or_battery if "always null" in name else seen
        got = ge_cloud.meter_has_load_reading(serial, meter, previous)
        if got != expected:
            print("ERROR: {}: expected {}, got {}".format(name, expected, got))
            failed = 1
    return failed


def _test_download_rate_limited(my_predbat):
    """The ge_cloud_data history download stops at a 429 and is held off until after the midnight reset (#6471)."""

    async def test():
        with tempfile.TemporaryDirectory() as tmpdir:
            ge_data = MockGECloudData(config_root=tmpdir)
            ge_data.max_days_previous = 5
            complete = [{"last_updated": "2026-11-30T23:55:00Z", "consumption": 1.0, "import": 0.5, "export": 0.0, "pv": 0.0}]
            ge_data.mdata = list(complete)
            response = create_aiohttp_mock_response(status=429, json_data={"message": "You have used today's fair usage allowance of 333 calls on your personal API keys."})
            session = create_aiohttp_mock_session(response)
            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.return_value = session
                now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
                await ge_data.download_ge_data(now)
            if session.get.call_count != 1:
                print("ERROR: the download should stop at the first 429, made {} requests".format(session.get.call_count))
                return 1
            if ge_data.rate_limit_until is None or ge_data.rate_limit_until <= datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc):
                print("ERROR: the download should be held until after midnight UK time, got {}".format(ge_data.rate_limit_until))
                return 1
            if ge_data.mdata != complete:
                print("ERROR: a refused download should keep the last complete data, got {}".format(ge_data.mdata))
                return 1
            # Refused part way through a cold start (no earlier data): nothing is kept rather than the oldest days alone
            ge_data.rate_limit_until = None
            ge_data.mdata = []
            ge_data.ge_url_cache = {}
            first_day = create_aiohttp_mock_response(status=200, json_data={"data": [{"time": "2026-11-26T10:00:00Z", "total": {"consumption": 1.0, "grid": {"import": 0.5, "export": 0.0}, "solar": 1.5}}]})
            refused = create_aiohttp_mock_response(status=429, json_data={"message": "Too Many Attempts."})
            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.return_value = create_aiohttp_mock_session([first_day, refused])
                await ge_data.download_ge_data(now)
            if ge_data.mdata != []:
                print("ERROR: a cold-start download refused part way should keep nothing, got {}".format(ge_data.mdata))
                return 1
            # A 429 without the allowance message is a burst limit: no hold, the next cycle tries again
            ge_data.rate_limit_until = None
            response = create_aiohttp_mock_response(status=429, json_data={"message": "Too Many Attempts."})
            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.return_value = create_aiohttp_mock_session(response)
                await ge_data.download_ge_data(now)
            if ge_data.rate_limit_until is not None:
                print("ERROR: a burst-limit 429 should not hold the download, got {}".format(ge_data.rate_limit_until))
                return 1
        return 0

    return run_async(test())


def _test_evc_status_after_command(my_predbat):
    """A charger status polled before Predbat's last command says nothing about whether it took, so it is not
    read as drift (which would resend stop-charge every tick until the next poll) (#6471)."""
    ge_cloud = MockGECloudDirect()
    ge_cloud.evc_device["evc-1"] = {"serial_number": "EVC1", "status": "Charging"}
    t0 = ge_cloud._now_utc_exact
    ge_cloud.evc_status_polled_at["evc-1"] = t0
    if not ge_cloud.charger_control_drifted("evc-1", False):
        print("ERROR: a charger charging while held stopped, with no command since the poll, has drifted")
        return 1
    ge_cloud.evc_command_at["evc-1"] = t0 + timedelta(minutes=1)
    if ge_cloud.charger_control_drifted("evc-1", False):
        print("ERROR: a status polled before the stop command should not count as drift")
        return 1
    ge_cloud.evc_status_polled_at["evc-1"] = t0 + timedelta(minutes=15)
    if not ge_cloud.charger_control_drifted("evc-1", False):
        print("ERROR: a status polled after the stop command, still charging, has drifted")
        return 1
    return 0


def _test_evc_stop_no_status_read(my_predbat):
    """An out-of-date charger status is re-read only before a start, which depends on it: a stop is sent without the extra
    GivEnergy call (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.evc_device["evc-1"] = {"serial_number": "EVC1", "status": "Available"}
        t0 = ge_cloud._now_utc_exact
        ge_cloud.evc_status_polled_at["evc-1"] = t0
        ge_cloud.evc_command_at["evc-1"] = t0 + timedelta(minutes=1)
        reads = []
        sent = []

        async def get_evc_device(uuid, previous=None):
            reads.append(uuid)
            return {"serial_number": "EVC1", "status": "Available"}

        async def send(uuid, command, params):
            sent.append(command)
            return {}

        ge_cloud.async_get_evc_device = get_evc_device
        ge_cloud.async_send_evc_command = send
        await ge_cloud.charger_control_send("evc-1", False, 0)
        if reads or sent != [EVC_COMMAND_STOP]:
            print("ERROR: a stop should be sent without re-reading the status, got reads {} sent {}".format(reads, sent))
            return 1
        await ge_cloud.charger_control_send("evc-1", True, 0)
        if reads != ["evc-1"] or sent != [EVC_COMMAND_STOP, EVC_COMMAND_START]:
            print("ERROR: a start should re-read the out-of-date status first, got reads {} sent {}".format(reads, sent))
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_retry_after_floor(my_predbat):
    """Retry-After is the least GivEnergy asks for, not the hold: a short one (a per-minute window resetting in seconds)
    keeps the backoff, so a refused probe still doubles it, and a long one lengthens the hold."""

    async def test():
        ge_cloud = MockGECloudDirect()
        mock_session = _rate_limit_session([(429, {"Retry-After": "8"}), (429, {"Retry-After": "8"})])
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                got = []
                for _ in range(2):
                    try:
                        await ge_cloud.async_get_inverter_data(GE_API_DEVICES)
                    except GECloudRateLimited:
                        pass
                    got.append(ge_cloud.rate_limit_seconds)
                    ge_cloud._now_utc_exact = ge_cloud.rate_limit_until
        if got != [RATE_LIMIT_INITIAL_SECONDS, RATE_LIMIT_INITIAL_SECONDS * 2]:
            print("ERROR: Expected a short Retry-After to keep the backoff {}, got {}".format([RATE_LIMIT_INITIAL_SECONDS, RATE_LIMIT_INITIAL_SECONDS * 2], got))
            return 1

        ge_cloud = MockGECloudDirect()
        ge_cloud.start_rate_limit_hold("x", "300")
        if ge_cloud.rate_limit_seconds != 300:
            print("ERROR: Expected a 300s Retry-After to lengthen the hold to 300s, got {}".format(ge_cloud.rate_limit_seconds))
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_cooldown_continues_backoff(my_predbat):
    """One answered call between refusals does not reset the backoff: a 429 within RATE_LIMIT_COOLDOWN_SECONDS of the
    last hold ending doubles that hold, so a site refused on and off backs off instead of retrying every minute. Once the
    cooldown has passed with no refusal, the next 429 starts again at RATE_LIMIT_INITIAL_SECONDS."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.start_rate_limit_hold("a", None)
        ge_cloud._now_utc_exact = ge_cloud.rate_limit_until
        ge_cloud.end_rate_limit_hold()
        ge_cloud._now_utc_exact += timedelta(minutes=2)
        ge_cloud.start_rate_limit_hold("b", "8")
        if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS * 2:
            print("ERROR: Expected a 429 soon after the hold ended to double it to {}s, got {}s".format(RATE_LIMIT_INITIAL_SECONDS * 2, ge_cloud.rate_limit_seconds))
            return 1

        ge_cloud._now_utc_exact = ge_cloud.rate_limit_until
        ge_cloud.end_rate_limit_hold()
        ge_cloud._now_utc_exact += timedelta(seconds=RATE_LIMIT_COOLDOWN_SECONDS + 1)
        ge_cloud.start_rate_limit_hold("c", None)
        if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS:
            print("ERROR: Expected a 429 after the cooldown to start again at {}s, got {}s".format(RATE_LIMIT_INITIAL_SECONDS, ge_cloud.rate_limit_seconds))
            return 1
        return 0

    return run_async(test())


def _test_refused_read_short_hold(my_predbat):
    """A register read GivEnergy refused (HTTP 429) says nothing about the register, even when the hold it started is so
    short (Retry-After: 1) that it is over by the time the results are stored (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        register_list, settings = _stale_read_registers()
        ge_cloud.register_list = {"inv1": register_list}
        ge_cloud.settings = {"inv1": settings}
        ge_cloud.pending_writes = {"inv1": []}

        async def refused(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            if setting_id == 71:
                # A refusal whose hold has already ended
                ge_cloud.rate_limit_refusals += 1
                return None
            return {"value": False if setting_id == 24 else 5}

        ge_cloud.async_get_inverter_data = refused
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            await ge_cloud.read_inverter_settings("inv1", previous=ge_cloud.settings["inv1"], keys={24, 71})
        if ge_cloud.rate_limit_active() or ge_cloud.unconfirmed_settings.get("inv1"):
            print("ERROR: a refused read should not mark the register unconfirmed, got {}".format(ge_cloud.unconfirmed_settings))
            return 1
        return 0

    return run_async(test())


def _test_rate_limit_concurrent(my_predbat):
    """Requests already in flight when a hold starts don't double it or log again (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.start_rate_limit_hold("a", None)
        logged = len(ge_cloud.log_messages)
        ge_cloud.start_rate_limit_hold("b", None)
        if ge_cloud.rate_limit_seconds != RATE_LIMIT_INITIAL_SECONDS or len(ge_cloud.log_messages) != logged:
            print("ERROR: a second 429 inside the hold changed it to {}s or logged again".format(ge_cloud.rate_limit_seconds))
            return 1
        return 0

    return run_async(test())


def _test_status_poll_due_drift(my_predbat):
    """Polls follow the clock marks even when run() drifts within the minute, and a skipped mark is made at the next run;
    the end of a 429 hold makes the next run poll at once (#6471)."""
    ge_cloud = MockGECloudDirect()
    ge_cloud.status_poll_seconds = 15 * 60
    hour = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    ge_cloud.last_status_poll = hour - timedelta(seconds=0.5)  # the :59 poll, made at 09:59:59.5
    for when, due in ((hour + timedelta(minutes=13, seconds=59.9), False), (hour + timedelta(minutes=15, seconds=0.3), True)):
        ge_cloud._now_utc_exact = when
        if ge_cloud.status_poll_due() != due:
            print("ERROR: at {} with :14 skipped, status_poll_due should be {}".format(when, due))
            return 1
    ge_cloud.last_status_poll = hour + timedelta(minutes=15, seconds=0.3)
    ge_cloud._now_utc_exact = hour + timedelta(minutes=16)
    if ge_cloud.status_poll_due():
        print("ERROR: the catch-up poll should not repeat")
        return 1
    # While a 429 hold runs no poll is due, even at a mark
    ge_cloud.rate_limit_since = hour
    ge_cloud.rate_limit_until = hour + timedelta(hours=14)
    ge_cloud._now_utc_exact = hour + timedelta(minutes=29)
    if ge_cloud.status_poll_due():
        print("ERROR: no poll is due while the hold runs")
        return 1
    # ... even when the start-up poll was refused and nothing has been polled yet
    ge_cloud.last_status_poll = None
    if ge_cloud.status_poll_due():
        print("ERROR: no poll is due while the hold runs, even with no poll made yet")
        return 1
    return 0


def _test_poll_after_hold(my_predbat):
    """A poll GivEnergy refused does not count as made, so the first run after the hold polls - even when another call
    (here the deferred device refresh) ends the hold first in that run - and the inverter clock is fresh (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        calls = []

        async def nothing(*args, **kwargs):
            return None

        refuse = [False]

        async def status(device, previous=None):
            calls.append("status")
            if refuse[0]:
                # GivEnergy refuses this call: the hold starts here
                refuse[0] = False
                ge_cloud.rate_limit_refusals += 1
                ge_cloud.rate_limit_since = ge_cloud._now_utc_exact
                ge_cloud.rate_limit_until = ge_cloud._now_utc_exact + timedelta(hours=15)
                return previous
            return {"time": ge_cloud._now_utc_exact.strftime("%Y-%m-%dT%H:%M:%SZ")}

        async def empty(*args, **kwargs):
            return {}

        async def refresh():
            calls.append("refresh")
            ge_cloud.end_rate_limit_hold()
            return None

        ge_cloud.async_get_account = nothing
        ge_cloud.update_site = nothing
        ge_cloud.async_get_inverter_settings = nothing
        ge_cloud.async_get_inverter_status = status
        ge_cloud.async_get_inverter_meter = empty
        ge_cloud.async_get_device_info = empty
        ge_cloud.refresh_devices = refresh
        ge_cloud.charger_control_tick = nothing
        ge_cloud.check_control_reread_triggers = lambda first: None
        ge_cloud.device_list = ["inv001"]
        hour = datetime(2026, 12, 1, 9, 0, 5, tzinfo=timezone.utc)
        ge_cloud.last_status_poll = hour
        ge_cloud.status_time_seen["inv001"] = ("2026-12-01T09:00:00Z", hour)
        # The 09:14 poll is refused (the hold starts) - the poll does not count
        refuse[0] = True
        ge_cloud._now_utc_exact = hour + timedelta(minutes=14)
        await ge_cloud.run(seconds=14 * 60, first=False)
        if calls != ["status"] or ge_cloud.last_status_poll != hour:
            print("ERROR: a refused poll should not count as made, last poll {}".format(ge_cloud.last_status_poll))
            return 1
        # A long hold, with a device refresh falling due inside it
        calls.clear()
        ge_cloud._now_utc_exact = hour + timedelta(hours=9)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if not ge_cloud.device_refresh_pending or calls:
            print("ERROR: a device refresh due during the hold should be deferred, pending {} calls {}".format(ge_cloud.device_refresh_pending, calls))
            return 1
        # The first run after the hold: the refresh ends it, and the status is still polled in the same run
        calls.clear()
        ge_cloud._now_utc_exact = hour + timedelta(hours=15, minutes=15)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS + 60, first=False)
        if calls != ["refresh", "status"]:
            print("ERROR: expected the deferred refresh then a status poll in the first run after the hold, got {}".format(calls))
            return 1
        state = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_inv001_time", {}).get("state")
        if state != ge_cloud._now_utc_exact.strftime("%Y-%m-%dT%H:%M:%SZ"):
            print("ERROR: the inverter clock should be the fresh reading after the hold, got {}".format(state))
            return 1
        return 0

    return run_async(test())


def _test_device_refresh_failed_read_retried(my_predbat):
    """A device refresh whose read failed for a reason other than HTTP 429 (a timeout, a 5xx) stays pending and is tried
    again DEVICE_REFRESH_RETRY_SECONDS later, rather than at the next 6-hour mark; a successful one is not repeated (#6471)."""

    async def test():
        ge_cloud = MockGECloudDirect()
        reads = []
        fail = [True]

        async def nothing(*args, **kwargs):
            return None

        async def empty(*args, **kwargs):
            return {}

        async def get_data(endpoint, *args, **kwargs):
            if endpoint in (GE_API_DEVICES, GE_API_EVC_DEVICES):
                reads.append(endpoint)
                # A failed read hands back None, as async_get_inverter_data() does for a timeout or a 5xx
                return None if fail[0] else []
            return {}

        ge_cloud.async_get_account = nothing
        ge_cloud.update_site = nothing
        ge_cloud.async_get_inverter_settings = empty
        ge_cloud.async_get_inverter_status = empty
        ge_cloud.async_get_inverter_meter = empty
        ge_cloud.async_get_device_info = empty
        ge_cloud.charger_control_tick = nothing
        ge_cloud.check_control_reread_triggers = lambda first: None
        ge_cloud.async_get_inverter_data = get_data
        ge_cloud.device_list = ["inv001"]
        ge_cloud.devices_dict = {"gateway": None, "ems": None, "battery": ["inv001"], "battery_meters": {}, "pv": [], "site_ids": {}}
        mark = datetime(2026, 12, 1, 6, 0, 5, tzinfo=timezone.utc)

        async def run_at(minutes):
            ge_cloud._now_utc_exact = mark + timedelta(minutes=minutes)
            with patch("gecloud.asyncio.sleep", new=AsyncMock()):
                await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS + minutes * 60, first=False)

        # The 6-hour refresh: every read fails after its retries
        await run_at(0)
        if not reads or not ge_cloud.device_refresh_pending:
            print("ERROR: a refresh whose read failed should stay pending, reads {} pending {}".format(reads, ge_cloud.device_refresh_pending))
            return 1
        # Not tried again on every run (once a minute) - that would spend the daily allowance during an outage
        reads.clear()
        await run_at(30)
        if reads:
            print("ERROR: a failed refresh should not be retried before DEVICE_REFRESH_RETRY_SECONDS, got reads {}".format(reads))
            return 1
        # An hour on it is tried again, and once it succeeds it is no longer pending
        fail[0] = False
        await run_at(DEVICE_REFRESH_RETRY_SECONDS // 60)
        if not reads or ge_cloud.device_refresh_pending:
            print("ERROR: the failed refresh should be retried after an hour and then clear, reads {} pending {}".format(reads, ge_cloud.device_refresh_pending))
            return 1
        reads.clear()
        await run_at(DEVICE_REFRESH_RETRY_SECONDS // 60 + 60)
        if reads:
            print("ERROR: a successful refresh should not be repeated before the next 6-hour mark, got reads {}".format(reads))
            return 1
        # An endpoint that keeps failing is retried once per 6-hour mark, not every hour, so it cannot spend the allowance
        fail[0] = True
        await run_at(6 * 60)
        await run_at(7 * 60)
        if ge_cloud.device_refresh_retry_at is not None or ge_cloud.device_refresh_pending:
            print("ERROR: a retry that also failed should wait for the next 6-hour mark, pending {} retry at {}".format(ge_cloud.device_refresh_pending, ge_cloud.device_refresh_retry_at))
            return 1
        reads.clear()
        await run_at(8 * 60)
        if reads:
            print("ERROR: a failed retry should not be retried again before the next mark, got reads {}".format(reads))
            return 1
        return 0

    return run_async(test())


def _test_status_poll_due_drift_tail(my_predbat):
    """Clock mark arithmetic across midnight."""
    if last_clock_mark(datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc), 30, 29) != datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc):
        print("ERROR: the 30-minute poll mark at 00:05 is 23:59 the day before")
        return 1
    return 0


def _test_status_poll_minutes(my_predbat):
    """ge_cloud_status_poll_minutes sets the status poll interval (default 5) to one that divides a 30-minute slot; another number logs and takes the next allowed interval up (30 at most), anything else the default."""
    logs = []
    cases = [
        (None, 300, False),
        (5, 300, False),
        (15, 900, False),
        ("10", 600, False),
        (30, 1800, False),
        (20, 1800, True),
        (60, 1800, True),
        (5.5, 600, True),
        (float("inf"), 1800, True),
        (float("nan"), STATUS_POLL_SECONDS, True),
        (0, STATUS_POLL_SECONDS, True),
        (2.5, STATUS_POLL_SECONDS, True),
        ("x", STATUS_POLL_SECONDS, True),
    ]
    for minutes, expected, warned in cases:
        logs.clear()
        got = status_poll_seconds_from(minutes, logs.append)
        if got != expected or bool(logs) != warned:
            print("ERROR: ge_cloud_status_poll_minutes {!r}: expected {}s (warning {}), got {}s, logs {}".format(minutes, expected, warned, got, logs))
            return 1
    return 0


def _test_async_get_inverter_data_timeout(my_predbat):
    """Test timeout error"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Mock session that raises timeout
        mock_session = MagicMock()
        mock_session.get.side_effect = asyncio.TimeoutError("Timeout")

        async def session_aenter(self):
            return mock_session

        async def session_aexit(self, *args):
            pass

        mock_session.__aenter__ = session_aenter
        mock_session.__aexit__ = session_aexit

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                if result is not None:
                    print("ERROR: Expected None for timeout, got {}".format(result))
                    return 1
                if ge_cloud.failures_total != 1:
                    print("ERROR: Expected failures_total=1, got {}".format(ge_cloud.failures_total))
                    return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_json_error(my_predbat):
    """Test JSON decode error

    Note: Potential bug found in gecloud.py lines 1323-1341:
    When JSONDecodeError occurs, data is set to None (line 1325), but then at
    line 1339-1341, if status_code is 200 and data is None, it returns {} instead
    of None. This means JSON errors are silently ignored and treated as successful
    empty responses. Should JSONDecodeError return None or raise an error?
    """

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("Invalid JSON", "", 0))
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

                # BUG: Currently returns {} instead of None for JSON errors
                if result != {}:
                    print("ERROR: Expected {{}} for JSON error (current behavior), got {}".format(result))
                    return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_retry(my_predbat):
    """Test retry logic"""

    async def test():
        ge_cloud = MockGECloudDirect()

        call_count = [0]

        async def mock_get_data(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] < 3:
                return None  # Fail first 2 times
            return {"serial": "test123"}

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            ge_cloud.async_get_inverter_data = mock_get_data

            result = await ge_cloud.async_get_inverter_data_retry(GE_API_DEVICES)

            if result != {"serial": "test123"}:
                print("ERROR: Expected data after retry, got {}".format(result))
                return 1
            if call_count[0] != 3:
                print("ERROR: Expected 3 calls (2 retries), got {}".format(call_count[0]))
                return 1
            if mock_sleep.call_count != 2:
                print("ERROR: Expected 2 sleep calls, got {}".format(mock_sleep.call_count))
                return 1
        return 0

    return run_async(test())


# =============================================================================
# Device Discovery Tests
# =============================================================================


def _test_async_get_inverter_data_post(my_predbat):
    """Test POST requests with and without datain parameter"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Scenario 1: POST request with datain (JSON payload)
        test_data_in = {"command": "start-charging", "params": {"target_soc": 80}}
        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"success": True, "result": "command_sent"}})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_EVC_SEND_COMMAND, uuid="evc-001", command="start-charging", post=True, datain=test_data_in)

                # Verify POST was called with json parameter
                if not mock_session.post.called:
                    print("ERROR: Expected session.post to be called")
                    return 1

                # Check that json parameter was passed
                call_kwargs = mock_session.post.call_args[1]
                if "json" not in call_kwargs:
                    print("ERROR: Expected json parameter in POST call")
                    return 1
                if call_kwargs["json"] != test_data_in:
                    print(f"ERROR: Expected json={test_data_in}, got {call_kwargs['json']}")
                    return 1

                # Verify response
                if result != {"success": True, "result": "command_sent"}:
                    print(f"ERROR: Expected success response, got {result}")
                    return 1

        # Scenario 2: POST request without datain (no JSON payload)
        mock_response2 = create_aiohttp_mock_response(status=201, json_data={"data": {"status": "accepted"}})
        mock_session2 = create_aiohttp_mock_session(mock_response2)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session2

                result = await ge_cloud.async_get_inverter_data(GE_API_EVC_SEND_COMMAND, uuid="evc-002", command="stop-charging", post=True, datain=None)

                # Verify POST was called without json parameter
                if not mock_session2.post.called:
                    print("ERROR: Expected session.post to be called")
                    return 1

                # Check that json parameter was NOT passed
                call_kwargs = mock_session2.post.call_args[1]
                if "json" in call_kwargs:
                    print("ERROR: Expected no json parameter in POST call without datain")
                    return 1

                # Verify response
                if result != {"status": "accepted"}:
                    print(f"ERROR: Expected status response, got {result}")
                    return 1

        # Scenario 3: POST request with JSON decode error and datain
        mock_response3 = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("test", "doc", 0))
        mock_session3 = create_aiohttp_mock_session(mock_response3)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session3

                result = await ge_cloud.async_get_inverter_data(GE_API_EVC_SEND_COMMAND, uuid="evc-003", command="test", post=True, datain={"test": "data"})

                # Verify returns empty dict for successful status with JSON error
                if result != {}:
                    print(f"ERROR: Expected empty dict for JSON decode error with 200, got {result}")
                    return 1

        # Scenario 4: POST request with JSON decode error but WITHOUT datain
        mock_response4 = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("test", "doc", 0))
        mock_session4 = create_aiohttp_mock_session(mock_response4)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session4

                result = await ge_cloud.async_get_inverter_data(GE_API_EVC_SEND_COMMAND, uuid="evc-004", command="test", post=True, datain=None)

                # Verify returns empty dict for successful status with JSON error (no datain)
                if result != {}:
                    print(f"ERROR: Expected empty dict for JSON decode error with 200 (no datain), got {result}")
                    return 1

                # Verify POST was called without json parameter
                call_kwargs = mock_session4.post.call_args[1]
                if "json" in call_kwargs:
                    print("ERROR: Expected no json parameter in POST call without datain")
                    return 1

        # Scenario 5: Verify GET method still works (not POST)
        mock_response5 = create_aiohttp_mock_response(status=200, json_data={"data": [{"serial": "test456"}]})
        mock_session5 = create_aiohttp_mock_session(mock_response5)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session5

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES, post=False)

                # Verify GET was called, not POST
                if not mock_session5.get.called:
                    print("ERROR: Expected session.get to be called")
                    return 1
                if mock_session5.post.called:
                    print("ERROR: Did not expect session.post to be called")
                    return 1

                # Verify response
                if result != [{"serial": "test456"}]:
                    print(f"ERROR: Expected device list, got {result}")
                    return 1

        return 0

    return run_async(test())


def _test_async_get_account(my_predbat):
    """Test fetching the customer account details and recording the account timezone"""

    async def test():
        ge_cloud = MockGECloudDirect()

        account_data = {
            "id": 2,
            "name": "francesca.holmes.285",
            "email": "joshua94@martin.com",
            "country": "GREECE",
            "timezone": "GMT",
            "standard_timezone": "Europe/Athens",
        }
        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": account_data})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_account()

                if result != account_data:
                    print("ERROR: Expected account data returned, got {}".format(result))
                    return 1
                if ge_cloud.account != account_data:
                    print("ERROR: Expected account stored, got {}".format(ge_cloud.account))
                    return 1
                if ge_cloud.account_timezone_name != "Europe/Athens":
                    print("ERROR: Expected account timezone Europe/Athens, got {}".format(ge_cloud.account_timezone_name))
                    return 1
                # Athens is always 2 hours ahead of London as both follow the same DST rules
                if ge_cloud.get_timezone_offset_minutes() != 120:
                    print("ERROR: Expected offset of 120 minutes, got {}".format(ge_cloud.get_timezone_offset_minutes()))
                    return 1

                # Verify the account endpoint was used
                call_url = mock_session.get.call_args[0][0]
                if not call_url.endswith(GE_API_ACCOUNT):
                    print("ERROR: Expected account endpoint to be called, got {}".format(call_url))
                    return 1

        return 0

    return run_async(test())


def _test_async_get_account_failure(my_predbat):
    """Test that a failed account fetch leaves the previously known account details alone"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.account = {"standard_timezone": "Europe/Athens"}
        ge_cloud.account_timezone = pytz.timezone("Europe/Athens")
        ge_cloud.account_timezone_name = "Europe/Athens"

        mock_response = create_aiohttp_mock_response(status=404, json_data={"error": "Not found"})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_account()

                if result != {"standard_timezone": "Europe/Athens"}:
                    print("ERROR: Expected previous account to be returned, got {}".format(result))
                    return 1
                if ge_cloud.account_timezone_name != "Europe/Athens":
                    print("ERROR: Expected timezone to be retained, got {}".format(ge_cloud.account_timezone_name))
                    return 1

        return 0

    return run_async(test())


def _test_publish_account(my_predbat):
    """Test publishing the account and timezone sensors"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.account_timezone = pytz.timezone("Europe/Athens")
        ge_cloud.account_timezone_name = "Europe/Athens"

        account_data = {
            "id": 2,
            "name": "francesca.holmes.285",
            "email": "joshua94@martin.com",
            "country": "GREECE",
            "timezone": "EET",
            "standard_timezone": "Europe/Athens",
        }
        await ge_cloud.publish_account(account_data)

        entity_id = "sensor.predbat_gecloud_account"
        if entity_id not in ge_cloud.dashboard_items:
            print("ERROR: Expected account sensor to be published")
            return 1
        item = ge_cloud.dashboard_items[entity_id]
        if item["state"] != "francesca.holmes.285":
            print("ERROR: Expected account state to be the account name, got {}".format(item["state"]))
            return 1
        data = item["attributes"].get("data", None)
        if data is None:
            print("ERROR: Expected a data attribute on the account sensor")
            return 1
        if "name" in data:
            print("ERROR: Expected name to be excluded from the account data attribute, got {}".format(data))
            return 1
        if data.get("email") != "joshua94@martin.com" or data.get("country") != "GREECE" or data.get("id") != 2:
            print("ERROR: Expected the remaining account values in the data attribute, got {}".format(data))
            return 1

        entity_id = "sensor.predbat_gecloud_timezone"
        if entity_id not in ge_cloud.dashboard_items:
            print("ERROR: Expected timezone sensor to be published")
            return 1
        item = ge_cloud.dashboard_items[entity_id]
        if item["state"] != "Europe/Athens":
            print("ERROR: Expected timezone state Europe/Athens, got {}".format(item["state"]))
            return 1
        data = item["attributes"].get("data", None)
        if data is None:
            print("ERROR: Expected a data attribute on the timezone sensor")
            return 1
        if data.get("timezone") != "EET" or data.get("standard_timezone") != "Europe/Athens":
            print("ERROR: Expected the timezone values in the data attribute, got {}".format(data))
            return 1
        if data.get("predbat_timezone") != "Europe/London":
            print("ERROR: Expected the Predbat timezone in the data attribute, got {}".format(data))
            return 1
        if data.get("offset_minutes") != 120:
            print("ERROR: Expected an offset of 120 minutes in the data attribute, got {}".format(data))
            return 1

        return 0

    return run_async(test())


def _test_publish_account_empty(my_predbat):
    """Test that no sensors are published when the account details are unavailable"""

    async def test():
        ge_cloud = MockGECloudDirect()
        await ge_cloud.publish_account({})

        if ge_cloud.dashboard_items:
            print("ERROR: Expected no entities published for an empty account, got {}".format(list(ge_cloud.dashboard_items)))
            return 1

        # An account with no timezone still publishes, falling back to an unknown timezone
        await ge_cloud.publish_account({"name": "someone"})
        if ge_cloud.dashboard_items.get("sensor.predbat_gecloud_timezone", {}).get("state", None) != "unknown":
            print("ERROR: Expected unknown timezone state, got {}".format(ge_cloud.dashboard_items.get("sensor.predbat_gecloud_timezone", None)))
            return 1
        if ge_cloud.dashboard_items.get("sensor.predbat_gecloud_account", {}).get("state", None) != "someone":
            print("ERROR: Expected account name state, got {}".format(ge_cloud.dashboard_items.get("sensor.predbat_gecloud_account", None)))
            return 1

        return 0

    return run_async(test())


def _test_account_saved_to_storage(my_predbat):
    """Account details fetched from the API are saved to storage"""

    async def test():
        storage = _make_async_storage_mock()
        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage

        account_data = {"name": "someone", "standard_timezone": "Europe/Athens"}

        async def mock_get_account():
            ge_cloud.account = account_data
            ge_cloud.set_account_timezone(account_data)
            return account_data

        ge_cloud.async_get_account = mock_get_account

        await ge_cloud.update_account(first=True)

        account_saves = [call for call in storage.save_calls if call["filename"] == "account"]
        if len(account_saves) != 1:
            print("ERROR: Expected the account to be saved once, got {}".format(storage.save_calls))
            return 1
        if account_saves[0]["module"] != "gecloud" or account_saves[0]["data"] != account_data:
            print("ERROR: Unexpected account save {}".format(account_saves[0]))
            return 1
        if "sensor.predbat_gecloud_account" not in ge_cloud.dashboard_items:
            print("ERROR: Expected the account sensor to be published")
            return 1

        return 0

    return run_async(test())


def _test_account_restored_from_cache(my_predbat):
    """A fresh cached account is restored on restart without hitting the API"""

    async def test():
        storage = _make_async_storage_mock()
        account_data = {"name": "someone", "standard_timezone": "Europe/Athens", "timezone": "EET"}
        await storage.save("gecloud", "account", account_data, format="json")
        storage.age_overrides[("gecloud", "account")] = 60

        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage

        fetch_calls = []

        async def mock_get_account():
            fetch_calls.append(True)
            return {}

        ge_cloud.async_get_account = mock_get_account

        await ge_cloud.update_account(first=True)

        if fetch_calls:
            print("ERROR: Expected no API fetch when the cached account is fresh")
            return 1
        if ge_cloud.account != account_data:
            print("ERROR: Expected the cached account to be restored, got {}".format(ge_cloud.account))
            return 1
        if ge_cloud.account_timezone_name != "Europe/Athens":
            print("ERROR: Expected the cached timezone to be restored, got {}".format(ge_cloud.account_timezone_name))
            return 1
        if ge_cloud.dashboard_items.get("sensor.predbat_gecloud_timezone", {}).get("state", None) != "Europe/Athens":
            print("ERROR: Expected the timezone sensor to be published from the cache")
            return 1

        # A subsequent run should not fetch either, as the details are still within their lifetime
        await ge_cloud.update_account(first=False)
        if fetch_calls:
            print("ERROR: Expected no API fetch on a later run within the cache lifetime")
            return 1

        return 0

    return run_async(test())


def _test_account_stale_cache_refetch(my_predbat):
    """A stale cached account is used as a fallback but re-fetched from the API"""

    async def test():
        storage = _make_async_storage_mock()
        cached_account = {"name": "old-name", "standard_timezone": "Europe/Athens"}
        await storage.save("gecloud", "account", cached_account, format="json")
        storage.age_overrides[("gecloud", "account")] = 48 * 60

        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage

        fresh_account = {"name": "new-name", "standard_timezone": "Europe/Paris"}
        fetch_calls = []

        async def mock_get_account():
            fetch_calls.append(True)
            ge_cloud.account = fresh_account
            ge_cloud.set_account_timezone(fresh_account)
            return fresh_account

        ge_cloud.async_get_account = mock_get_account

        await ge_cloud.update_account(first=True)

        if len(fetch_calls) != 1:
            print("ERROR: Expected the stale cache to trigger one API fetch, got {}".format(len(fetch_calls)))
            return 1
        if ge_cloud.account != fresh_account:
            print("ERROR: Expected the freshly fetched account to be used, got {}".format(ge_cloud.account))
            return 1
        account_saves = [call for call in storage.save_calls if call["filename"] == "account" and call["data"] == fresh_account]
        if not account_saves:
            print("ERROR: Expected the freshly fetched account to be saved to storage")
            return 1

        return 0

    return run_async(test())


def _test_account_no_cache_fetches(my_predbat):
    """With no cached account the details are fetched from the API"""

    async def test():
        storage = _make_async_storage_mock()
        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage

        fetch_calls = []

        async def mock_get_account():
            fetch_calls.append(True)
            return {}

        ge_cloud.async_get_account = mock_get_account

        await ge_cloud.update_account(first=True)

        if len(fetch_calls) != 1:
            print("ERROR: Expected one API fetch with no cached account, got {}".format(len(fetch_calls)))
            return 1
        if not any("No valid account details found" in message for message in ge_cloud.log_messages):
            print("ERROR: Expected a log message about the missing account cache")
            return 1
        # Nothing to save or publish when the fetch returns nothing
        if [call for call in storage.save_calls if call["filename"] == "account"]:
            print("ERROR: Expected no account save when the fetch returned nothing")
            return 1
        if ge_cloud.dashboard_items:
            print("ERROR: Expected no entities published for an empty account, got {}".format(list(ge_cloud.dashboard_items)))
            return 1

        return 0

    return run_async(test())


def _test_account_failed_fetch_retries(my_predbat):
    """A failed account fetch retries after the retry interval rather than waiting a full day"""

    async def test():
        ge_cloud = MockGECloudDirect()
        start = ge_cloud._now_utc_exact

        fetch_calls = []
        account_data = {"name": "someone", "standard_timezone": "Europe/Athens"}
        fail = True

        async def mock_get_account():
            fetch_calls.append(True)
            if fail:
                return {}
            ge_cloud.account = account_data
            ge_cloud.set_account_timezone(account_data)
            return account_data

        ge_cloud.async_get_account = mock_get_account

        # First attempt fails, so the details must not be marked fresh
        await ge_cloud.update_account(first=True)
        if len(fetch_calls) != 1:
            print("ERROR: Expected 1 fetch attempt, got {}".format(len(fetch_calls)))
            return 1
        if ge_cloud.account_stamp is not None:
            print("ERROR: Expected account_stamp to stay None after a failed fetch, got {}".format(ge_cloud.account_stamp))
            return 1

        # A run within the retry interval must not hammer the API
        ge_cloud._now_utc_exact = start + timedelta(minutes=5)
        await ge_cloud.update_account(first=False)
        if len(fetch_calls) != 1:
            print("ERROR: Expected no retry within the retry interval, got {} fetches".format(len(fetch_calls)))
            return 1

        # Once the retry interval has passed it tries again, well before the 24 hour lifetime
        fail = False
        ge_cloud._now_utc_exact = start + timedelta(minutes=31)
        await ge_cloud.update_account(first=False)
        if len(fetch_calls) != 2:
            print("ERROR: Expected a retry after the retry interval, got {} fetches".format(len(fetch_calls)))
            return 1
        if ge_cloud.account_stamp != ge_cloud._now_utc_exact:
            print("ERROR: Expected account_stamp to be set after a successful fetch, got {}".format(ge_cloud.account_stamp))
            return 1
        if ge_cloud.dashboard_items.get("sensor.predbat_gecloud_timezone", {}).get("state", None) != "Europe/Athens":
            print("ERROR: Expected the timezone sensor to be published after the successful retry")
            return 1

        # Now that it succeeded there should be no further fetches until the details expire
        ge_cloud._now_utc_exact = start + timedelta(hours=12)
        await ge_cloud.update_account(first=False)
        if len(fetch_calls) != 2:
            print("ERROR: Expected no fetch while the details are fresh, got {} fetches".format(len(fetch_calls)))
            return 1

        ge_cloud._now_utc_exact = start + timedelta(hours=25)
        await ge_cloud.update_account(first=False)
        if len(fetch_calls) != 3:
            print("ERROR: Expected a fetch once the details expired, got {} fetches".format(len(fetch_calls)))
            return 1

        return 0

    return run_async(test())


def _test_set_account_timezone(my_predbat):
    """Test recording the account timezone including bad and missing values"""

    ge_cloud = MockGECloudDirect()

    # Falls back to the non-standard timezone name when standard_timezone is absent
    ge_cloud.set_account_timezone({"timezone": "Europe/Athens"})
    if ge_cloud.account_timezone_name != "Europe/Athens":
        print("ERROR: Expected fallback to timezone field, got {}".format(ge_cloud.account_timezone_name))
        return 1

    # An unknown timezone is ignored and the previous value retained
    ge_cloud.set_account_timezone({"standard_timezone": "Mars/Olympus_Mons"})
    if ge_cloud.account_timezone_name != "Europe/Athens":
        print("ERROR: Expected unknown timezone to be ignored, got {}".format(ge_cloud.account_timezone_name))
        return 1
    if not any("Unknown account timezone" in message for message in ge_cloud.log_messages):
        print("ERROR: Expected a warning to be logged for an unknown timezone")
        return 1

    # No timezone at all leaves things unchanged and warns
    ge_cloud.log_messages = []
    ge_cloud.set_account_timezone({"name": "someone"})
    if ge_cloud.account_timezone_name != "Europe/Athens":
        print("ERROR: Expected missing timezone to be ignored, got {}".format(ge_cloud.account_timezone_name))
        return 1
    if not any("No timezone found" in message for message in ge_cloud.log_messages):
        print("ERROR: Expected a warning to be logged for a missing timezone")
        return 1

    # No account timezone at all means no shift is applied
    ge_cloud = MockGECloudDirect()
    if ge_cloud.get_timezone_offset_minutes() != 0:
        print("ERROR: Expected zero offset with no account timezone, got {}".format(ge_cloud.get_timezone_offset_minutes()))
        return 1

    return 0


def _test_shift_time_string(my_predbat):
    """Test shifting register time strings across the midnight boundary"""

    ge_cloud = MockGECloudDirect()

    cases = [
        ("02:00:00", -120, "00:00:00"),
        ("23:30", 120, "01:30"),
        ("01:00:00", -120, "23:00:00"),
        ("00:15:00", -30, "23:45:00"),
        ("24:00", -60, "23:00"),
        ("12:00:00", 0, "12:00:00"),
        ("bad", 60, "bad"),
        ("aa:bb", 60, "aa:bb"),
        (None, 60, None),
        (45, 60, 45),
    ]
    for value, offset, expected in cases:
        result = ge_cloud.shift_time_string(value, offset)
        if result != expected:
            print("ERROR: shift_time_string({}, {}) expected {}, got {}".format(value, offset, expected, result))
            return 1

    return 0


def _test_register_time_timezone(my_predbat):
    """Test that time registers are published and written using the customer account timezone"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.account_timezone = pytz.timezone("Europe/Athens")
        ge_cloud.account_timezone_name = "Europe/Athens"

        # Register value is in the account timezone (Athens, 2 hours ahead of the Predbat timezone)
        registers = {77: {"name": "AC Charge 1 Start Time", "validation_rules": ["date_format:H:i"], "validation": "", "value": "02:00"}}
        ge_cloud.settings["test123"] = registers
        await ge_cloud.publish_registers("test123", registers)

        entity_id = "select.predbat_gecloud_test123_ac_charge_1_start_time"
        if entity_id not in ge_cloud.dashboard_items:
            print("ERROR: Expected time select entity to be published")
            return 1
        state = ge_cloud.dashboard_items[entity_id]["state"]
        if state != "00:00:00":
            print("ERROR: Expected published state 00:00:00 in the Predbat timezone, got {}".format(state))
            return 1

        # Writing back a Predbat local time should be converted into the account timezone
        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        await ge_cloud.select_event(entity_id, "23:30:00")

        if len(write_calls) != 1:
            print("ERROR: Expected 1 write call, got {}".format(len(write_calls)))
            return 1
        if write_calls[0]["value"] != "01:30":
            print("ERROR: Expected 01:30 written in the account timezone, got {}".format(write_calls[0]["value"]))
            return 1

        return 0

    return run_async(test())


def _test_register_time_no_timezone(my_predbat):
    """Test that time registers are left untouched when the account timezone is unknown"""

    async def test():
        ge_cloud = MockGECloudDirect()

        registers = {77: {"name": "AC Charge 1 Start Time", "validation_rules": ["date_format:H:i"], "validation": "", "value": "02:00"}}
        ge_cloud.settings["test123"] = registers
        await ge_cloud.publish_registers("test123", registers)

        entity_id = "select.predbat_gecloud_test123_ac_charge_1_start_time"
        state = ge_cloud.dashboard_items[entity_id]["state"]
        if state != "02:00:00":
            print("ERROR: Expected unshifted state 02:00:00, got {}".format(state))
            return 1

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        await ge_cloud.select_event(entity_id, "23:30:00")

        if write_calls[0]["value"] != "23:30":
            print("ERROR: Expected unshifted write of 23:30, got {}".format(write_calls[0]["value"]))
            return 1

        return 0

    return run_async(test())


def _test_async_get_devices_with_ems(my_predbat):
    """Test device discovery with EMS device"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_devices = [{"inverter": {"serial": "ems001", "info": {"model": "Plant EMS"}, "connections": {"batteries": []}}}]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result["ems"] != "ems001":
                print("ERROR: Expected ems='ems001', got {}".format(result))
                return 1
            if result["battery"] != []:
                print("ERROR: Expected empty battery list, got {}".format(result))
                return 1
        return 0

    return run_async(test())


def _test_async_get_devices_with_gateway(my_predbat):
    """Test device discovery with Gateway device"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_devices = [{"inverter": {"serial": "gw001", "info": {"model": "Gateway"}, "connections": {"batteries": [{"serial": "bat1"}]}}}]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result["gateway"] != "gw001":
                print("ERROR: Expected gateway='gw001', got {}".format(result))
                return 1
        return 0

    return run_async(test())


def _test_async_get_devices_with_batteries(my_predbat):
    """Test device discovery with battery inverters"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_devices = [
            {"inverter": {"serial": "inv001", "info": {"model": "All-In-One"}, "connections": {"batteries": [{"serial": "bat1"}], "meters": []}}},
            {"inverter": {"serial": "inv002", "info": {"model": "Hybrid"}, "connections": {"batteries": [{"serial": "bat2"}], "meters": [{"serial_number": 12345}]}}},
        ]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result["battery"] != ["inv001", "inv002"]:
                print("ERROR: Expected battery=['inv001', 'inv002'], got {}".format(result))
                return 1
            # Verify battery_meters: inv001 has no meters, inv002 has meter serial 12345
            if result["battery_meters"].get("inv001") != []:
                print("ERROR: Expected battery_meters['inv001']=[], got {}".format(result["battery_meters"]))
                return 1
            if result["battery_meters"].get("inv002") != [12345]:
                print("ERROR: Expected battery_meters['inv002']=[12345], got {}".format(result["battery_meters"]))
                return 1
        return 0

    return run_async(test())


def _test_async_get_devices_legacy_battery(my_predbat):
    """Test device discovery with legacy inverter that has empty connections.batteries but has info.battery set (e.g. GIV-HY3.6)"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Mirrors the real GIV-HY3.6 device structure seen in production
        mock_devices = [
            {
                "serial_number": "WE1913G005",
                "inverter": {
                    "serial": "SA1919G001",
                    "info": {
                        "battery_type": "LITHIUM",
                        "battery": {"nominal_capacity": 204, "nominal_voltage": 51.2, "depth_of_discharge": 1},
                        "model": "GIV-HY3.6",
                        "max_charge_rate": 2600,
                        "max_discharge_rate": 2600,
                    },
                    "connections": {"batteries": [], "meters": []},
                },
            }
        ]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result["battery"] != ["sa1919g001"]:
                print("ERROR: Expected battery=['sa1919g001'] for legacy device, got {}".format(result))
                return 1
            if result["ems"] is not None:
                print("ERROR: Expected ems=None, got {}".format(result["ems"]))
                return 1
            if result["gateway"] is not None:
                print("ERROR: Expected gateway=None, got {}".format(result["gateway"]))
                return 1
        return 0

    return run_async(test())


def _test_async_get_devices_empty(my_predbat):
    """Test device discovery with no devices"""

    async def test():
        ge_cloud = MockGECloudDirect()

        async def mock_retry(*args, **kwargs):
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result != {"gateway": None, "ems": None, "battery": [], "battery_meters": {}, "pv": [], "site_ids": {}}:
                print("ERROR: Expected empty result dict, got {}".format(result))
                return 1
        return 0

    return run_async(test())


def _test_async_get_devices_stale_last_updated(my_predbat):
    """Test that devices with last_updated older than 5 days are excluded from device discovery"""

    async def test():
        from datetime import datetime, timezone, timedelta

        ge_cloud = MockGECloudDirect()

        recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

        mock_devices = [
            # Recent battery — should be included
            {"inverter": {"serial": "fresh001", "last_updated": recent, "info": {"model": "All-In-One"}, "connections": {"batteries": [{"serial": "bat1"}], "meters": []}}},
            # Stale battery (10 days old) — should be skipped
            {"inverter": {"serial": "stale001", "last_updated": stale, "info": {"model": "All-In-One"}, "connections": {"batteries": [{"serial": "bat2"}], "meters": []}}},
            # Stale EMS — should be skipped
            {"inverter": {"serial": "stale_ems", "last_updated": stale, "info": {"model": "Plant EMS"}, "connections": {"batteries": [], "meters": []}}},
            # Recent gateway — should be included
            {"inverter": {"serial": "fresh_gw", "last_updated": recent, "info": {"model": "Gateway"}, "connections": {"batteries": [], "meters": []}}},
            # No last_updated field — should be included (age check skipped)
            {"inverter": {"serial": "nots001", "info": {"model": "Hybrid"}, "connections": {"batteries": [{"serial": "bat3"}], "meters": []}}},
        ]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_devices()

            if result["battery"] != ["fresh001", "nots001"]:
                print("ERROR: Expected battery=['fresh001', 'nots001'], got {}".format(result["battery"]))
                return 1
            if "stale001" in result["battery"]:
                print("ERROR: stale001 should have been excluded (last_updated 10 days ago)")
                return 1
            if result["ems"] is not None:
                print("ERROR: stale EMS should have been excluded, got ems={}".format(result["ems"]))
                return 1
            if result["gateway"] != "fresh_gw":
                print("ERROR: Expected gateway='fresh_gw', got {}".format(result["gateway"]))
                return 1
        return 0

    return run_async(test())


def _test_async_get_evc_devices(my_predbat):
    """Test getting EV charger devices"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test with successful device list
        mock_devices = [{"uuid": "evc-001", "alias": "Home Charger", "other_data": {"some_field": "value"}}, {"uuid": "evc-002", "alias": "Garage Charger", "other_data": {}}]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_evc_devices()

            if len(result) != 2:
                print("ERROR: Expected 2 devices, got {}".format(len(result)))
                return 1
            if result[0]["uuid"] != "evc-001" or result[0]["alias"] != "Home Charger":
                print("ERROR: Expected first device with uuid='evc-001', alias='Home Charger', got {}".format(result[0]))
                return 1
            if result[1]["uuid"] != "evc-002" or result[1]["alias"] != "Garage Charger":
                print("ERROR: Expected second device with uuid='evc-002', alias='Garage Charger', got {}".format(result[1]))
                return 1

        # Test with None response (API failure) - should return previous
        async def mock_retry_fail(*args, **kwargs):
            return None

        previous_devices = [{"uuid": "old-001", "alias": "Old Charger"}]

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_fail

            result = await ge_cloud.async_get_evc_devices(previous=previous_devices)

            if result != previous_devices:
                print("ERROR: Expected fallback to previous devices, got {}".format(result))
                return 1

        # Test with empty list
        async def mock_retry_empty(*args, **kwargs):
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_empty

            result = await ge_cloud.async_get_evc_devices()

            if result != []:
                print("ERROR: Expected empty list, got {}".format(result))
                return 1

        return 0

    return run_async(test())


def _test_async_get_smart_devices(my_predbat):
    """Test getting smart devices"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test with successful device list
        mock_devices = [
            {"uuid": "smart-001", "alias": "Smart Plug 1", "other_data": {"local_key": "abc123xyz"}},
            {"uuid": "smart-002", "alias": "Smart Plug 2", "other_data": {"local_key": "def456uvw"}},
            {"uuid": "smart-003", "alias": "Smart Switch", "other_data": {}},  # No local_key
        ]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_smart_devices()

            if len(result) != 3:
                print("ERROR: Expected 3 devices, got {}".format(len(result)))
                return 1
            if result[0]["uuid"] != "smart-001" or result[0]["alias"] != "Smart Plug 1" or result[0]["local_key"] != "abc123xyz":
                print("ERROR: Expected first device with uuid='smart-001', alias='Smart Plug 1', local_key='abc123xyz', got {}".format(result[0]))
                return 1
            if result[1]["uuid"] != "smart-002" or result[1]["alias"] != "Smart Plug 2" or result[1]["local_key"] != "def456uvw":
                print("ERROR: Expected second device with uuid='smart-002', alias='Smart Plug 2', local_key='def456uvw', got {}".format(result[1]))
                return 1
            if result[2]["uuid"] != "smart-003" or result[2]["alias"] != "Smart Switch" or result[2]["local_key"] is not None:
                print("ERROR: Expected third device with uuid='smart-003', alias='Smart Switch', local_key=None, got {}".format(result[2]))
                return 1

        # Test with None response (API failure) - should return previous
        async def mock_retry_fail(*args, **kwargs):
            return None

        previous_devices = [{"uuid": "old-001", "alias": "Old Device", "local_key": "old123"}]

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_fail

            result = await ge_cloud.async_get_smart_devices(previous=previous_devices)

            if result != previous_devices:
                print("ERROR: Expected fallback to previous devices, got {}".format(result))
                return 1

        # Test with empty list
        async def mock_retry_empty(*args, **kwargs):
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_empty

            result = await ge_cloud.async_get_smart_devices()

            if result != []:
                print("ERROR: Expected empty list, got {}".format(result))
                return 1

        return 0

    return run_async(test())


def _test_async_get_evc_commands(my_predbat):
    """Test getting EV charger commands"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test with successful command retrieval and blacklist filtering
        test_uuid = "evc-001"
        mock_commands = ["start-charging", "stop-charging", "set-charge-limit", "perform-factory-reset", "installation-mode"]
        mock_command_data = {"start-charging": {"type": "button", "description": "Start charging"}, "stop-charging": {"type": "button", "description": "Stop charging"}, "set-charge-limit": {"type": "number", "min": 0, "max": 100}}

        call_count = [0]

        async def mock_retry(*args, **kwargs):
            call_count[0] += 1
            # First call is for getting commands list
            if call_count[0] == 1:
                return mock_commands.copy()  # Return a copy since function modifies it
            # Subsequent calls are for command data
            command = kwargs.get("command")
            if command in mock_command_data:
                return mock_command_data[command]
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_evc_commands(test_uuid)

            # Check that blacklisted commands were removed
            if "perform-factory-reset" in result:
                print("ERROR: Blacklisted command 'perform-factory-reset' should be removed, got {}".format(result))
                return 1
            if "installation-mode" in result:
                print("ERROR: Blacklisted command 'installation-mode' should be removed, got {}".format(result))
                return 1

            # Check that valid commands are present
            if "start-charging" not in result:
                print("ERROR: Expected 'start-charging' in result, got {}".format(result))
                return 1
            if result["start-charging"] != mock_command_data["start-charging"]:
                print("ERROR: Expected start-charging data {}, got {}".format(mock_command_data["start-charging"], result["start-charging"]))
                return 1
            if "stop-charging" not in result:
                print("ERROR: Expected 'stop-charging' in result, got {}".format(result))
                return 1
            if "set-charge-limit" not in result:
                print("ERROR: Expected 'set-charge-limit' in result, got {}".format(result))
                return 1

        # Test with empty commands list
        async def mock_retry_empty(*args, **kwargs):
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_empty

            result = await ge_cloud.async_get_evc_commands(test_uuid)

            if result != {}:
                print("ERROR: Expected empty dict for empty commands, got {}".format(result))
                return 1

        # Test with only blacklisted commands
        async def mock_retry_blacklist_only(*args, **kwargs):
            return ["installation-mode", "perform-factory-reset", "delete-id-tags"]

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_blacklist_only

            result = await ge_cloud.async_get_evc_commands(test_uuid)

            if result != {}:
                print("ERROR: Expected empty dict when all commands blacklisted, got {}".format(result))
                return 1

        return 0

    return run_async(test())


def _test_async_send_evc_command(my_predbat):
    """Test sending EV charger commands"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test successful command send
        test_uuid = "evc-001"
        test_command = "start-charging"
        test_params = {"target_soc": 80}

        mock_success_response = {"success": True, "data": {"status": "accepted"}}

        async def mock_get_inverter_data(*args, **kwargs):
            return mock_success_response

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_inverter_data

            result = await ge_cloud.async_send_evc_command(test_uuid, test_command, test_params)

            if result != mock_success_response:
                print("ERROR: Expected success response {}, got {}".format(mock_success_response, result))
                return 1
            if result["success"] is not True:
                print("ERROR: Expected success=True in response")
                return 1

        # Test command with success=False in response
        mock_failed_response = {"success": False, "error": "Invalid command"}

        async def mock_get_inverter_data_failed(*args, **kwargs):
            return mock_failed_response

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_inverter_data_failed

            result = await ge_cloud.async_send_evc_command(test_uuid, test_command, test_params)

            if result is not None:
                print("ERROR: Expected None for failed command, got {}".format(result))
                return 1

        # Test command with no response
        async def mock_get_inverter_data_none(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_inverter_data_none

            result = await ge_cloud.async_send_evc_command(test_uuid, test_command, test_params)

            if result is not None:
                print("ERROR: Expected None for no response, got {}".format(result))
                return 1

        # Test command with retry logic
        call_count = [0]

        async def mock_get_inverter_data_retry(*args, **kwargs):
            call_count[0] += 1
            # Fail first 2 attempts, succeed on 3rd
            if call_count[0] < 3:
                return None
            return mock_success_response

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_inverter_data_retry

            result = await ge_cloud.async_send_evc_command(test_uuid, test_command, test_params)

            if call_count[0] != 3:
                print("ERROR: Expected 3 retry attempts, got {}".format(call_count[0]))
                return 1
            if result != mock_success_response:
                print("ERROR: Expected success after retries, got {}".format(result))
                return 1

        # Test command with all retries failing
        async def mock_get_inverter_data_all_fail(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_inverter_data_all_fail

            result = await ge_cloud.async_send_evc_command(test_uuid, test_command, test_params)

            if result is not None:
                print("ERROR: Expected None after all retries failed, got {}".format(result))
                return 1

            # Check that error was logged
            error_logged = any("Failed to send EVC command" in msg for msg in ge_cloud.log_messages)
            if not error_logged:
                print("ERROR: Expected error log message after failed retries")
                return 1

        return 0

    return run_async(test())


def _test_async_get_evc_device_data(my_predbat):
    """Test getting EV charger device data"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Scenario 1: Successful device data retrieval with valid measurements
        test_uuid = "evc-001"
        mock_data = {
            "data": [
                {
                    "meter_id": 0,  # EVC_METER_CHARGER
                    "timestamp": "2025-12-24T12:00:00Z",
                    "measurements": [
                        {"measurand": 1, "value": 32.5, "unit": "A"},  # Current.Import
                        {"measurand": 13, "value": 7360, "unit": "W"},  # Power.Active.Import
                        {"measurand": 19, "value": 75, "unit": "%"},  # SoC
                        {"measurand": 21, "value": 230, "unit": "V"},  # Voltage
                    ],
                },
                {
                    "meter_id": 0,
                    "timestamp": "2025-12-24T12:05:00Z",
                    "measurements": [
                        {"measurand": 1, "value": 30.0, "unit": "A"},
                        {"measurand": 13, "value": 6900, "unit": "W"},
                        {"measurand": 19, "value": 80, "unit": "%"},
                        {"measurand": 21, "value": 230, "unit": "V"},
                    ],
                },
            ]
        }

        async def mock_get_data_success(*args, **kwargs):
            return mock_data

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_success

            result = await ge_cloud.async_get_evc_device_data(test_uuid, {})

            # Check that we got the latest measurements (from second data point)
            if result.get(1) != 30.0:  # Current.Import
                print(f"ERROR: Expected Current.Import 30.0, got {result.get(1)}")
                return 1
            if result.get(13) != 6900:  # Power.Active.Import
                print(f"ERROR: Expected Power.Active.Import 6900, got {result.get(13)}")
                return 1
            if result.get(19) != 80:  # SoC
                print(f"ERROR: Expected SoC 80, got {result.get(19)}")
                return 1
            if result.get(21) != 230:  # Voltage
                print(f"ERROR: Expected Voltage 230, got {result.get(21)}")
                return 1
            # A fresh data point is remembered by its own timestamp (the latest point's), so the reading ages out
            # 20 minutes after the charger last sent data, not after the poll that happened to see it
            expected_fresh = datetime(2025, 12, 24, 12, 5, tzinfo=timezone.utc)
            if ge_cloud.evc_data_fresh.get(test_uuid) != expected_fresh:
                print(f"ERROR: Expected a fresh data point at {expected_fresh}, got {ge_cloud.evc_data_fresh.get(test_uuid)}")
                return 1
            fresh_at = ge_cloud.evc_data_fresh[test_uuid]

        # Scenario 2: No data returned (network issue) - should return previous data
        previous_data = {1: 25.0, 13: 5750, 19: 70}

        async def mock_get_data_none(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_none

            result = await ge_cloud.async_get_evc_device_data(test_uuid, previous_data)

            # Should return previous data when API fails
            if result != previous_data:
                print(f"ERROR: Expected previous data to be returned, got {result}")
                return 1
            # ...and it is not a fresh data point
            if ge_cloud.evc_data_fresh.get(test_uuid) != fresh_at:
                print(f"ERROR: A failed read should leave the last fresh time alone, got {ge_cloud.evc_data_fresh.get(test_uuid)}")
                return 1

        # Scenario 3: Empty data array - should return previous data (bug fix)
        async def mock_get_data_empty(*args, **kwargs):
            return {"data": []}

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_empty

            result = await ge_cloud.async_get_evc_device_data(test_uuid, previous_data)

            # Should return previous data when data array is empty (bug fix)
            if result != previous_data:
                print(f"ERROR: Expected previous data with empty data array, got {result}")
                return 1

        # Scenario 4: Wrong meter_id (not EVC_METER_CHARGER) - should return empty result
        mock_data_wrong_meter = {
            "data": [
                {
                    "meter_id": 1,  # Grid Meter, not EVC
                    "timestamp": "2025-12-24T12:00:00Z",
                    "measurements": [
                        {"measurand": 1, "value": 10.0, "unit": "A"},
                    ],
                }
            ]
        }

        async def mock_get_data_wrong_meter(*args, **kwargs):
            return mock_data_wrong_meter

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_wrong_meter

            result = await ge_cloud.async_get_evc_device_data(test_uuid, {})

            # Should return empty result when meter_id doesn't match
            if result != {}:
                print(f"ERROR: Expected empty result for wrong meter_id, got {result}")
                return 1

        # Scenario 5: Measurements with invalid measurand (not in EVC_DATA_POINTS) - should be filtered out
        mock_data_invalid_measurand = {
            "data": [
                {
                    "meter_id": 0,
                    "timestamp": "2025-12-24T12:00:00Z",
                    "measurements": [
                        {"measurand": 1, "value": 32.5, "unit": "A"},  # Valid
                        {"measurand": 99, "value": 999, "unit": "X"},  # Invalid measurand
                        {"measurand": 19, "value": 75, "unit": "%"},  # Valid
                    ],
                }
            ]
        }

        async def mock_get_data_invalid_measurand(*args, **kwargs):
            return mock_data_invalid_measurand

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_invalid_measurand

            result = await ge_cloud.async_get_evc_device_data(test_uuid, {})

            # Should only include valid measurands
            if 99 in result:
                print(f"ERROR: Invalid measurand 99 should not be in result")
                return 1
            if result.get(1) != 32.5:
                print(f"ERROR: Expected measurand 1 to be 32.5, got {result.get(1)}")
                return 1
            if result.get(19) != 75:
                print(f"ERROR: Expected measurand 19 to be 75, got {result.get(19)}")
                return 1
            if len(result) != 2:
                print(f"ERROR: Expected 2 valid measurands, got {len(result)}")
                return 1

        # Scenario 6: BST timezone - verify UTC times are sent to API
        # After clocks move to BST (UTC+1), now_utc_exact returns BST time.
        # The API expects UTC times (EVC always works on GMT), so we must convert.
        bst_tz = timezone(timedelta(hours=1))
        bst_time = datetime(2026, 3, 29, 10, 37, 15, tzinfo=bst_tz)  # 10:37:15 BST = 09:37:15 UTC
        ge_cloud._now_utc_exact = bst_time
        captured_kwargs = {}

        async def mock_get_data_capture(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return {"data": []}

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_data_capture

            await ge_cloud.async_get_evc_device_data(test_uuid, previous_data)

            # API must receive UTC times, not BST times
            expected_end_utc = "2026-03-29T09:37:15Z"
            expected_start_utc = "2026-03-29T09:27:15Z"
            if captured_kwargs.get("end_time") != expected_end_utc:
                print(f"ERROR: BST test: Expected end_time {expected_end_utc}, got {captured_kwargs.get('end_time')}")
                return 1
            if captured_kwargs.get("start_time") != expected_start_utc:
                print(f"ERROR: BST test: Expected start_time {expected_start_utc}, got {captured_kwargs.get('start_time')}")
                return 1

        return 0

    return run_async(test())


def _test_async_get_evc_device(my_predbat):
    """Test getting a single EV charger device"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Scenario 1: Successful device retrieval
        test_uuid = "evc-001"
        mock_device = {
            "uuid": "evc-001",
            "alias": "Home EV Charger",
            "serial_number": "EVC123456",
            "online": True,
            "went_offline_at": None,
            "status": "charging",
            "type": "ev_charger",
        }

        async def mock_get_device_success(*args, **kwargs):
            return mock_device

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_device_success

            result = await ge_cloud.async_get_evc_device(test_uuid, {})

            # Check all fields are correctly extracted
            if result["uuid"] != "evc-001":
                print(f"ERROR: Expected uuid evc-001, got {result['uuid']}")
                return 1
            if result["alias"] != "Home EV Charger":
                print(f"ERROR: Expected alias 'Home EV Charger', got {result['alias']}")
                return 1
            if result["serial_number"] != "EVC123456":
                print(f"ERROR: Expected serial_number EVC123456, got {result['serial_number']}")
                return 1
            if result["online"] is not True:
                print(f"ERROR: Expected online True, got {result['online']}")
                return 1
            if result["status"] != "charging":
                print(f"ERROR: Expected status 'charging', got {result['status']}")
                return 1
            if result["type"] != "ev_charger":
                print(f"ERROR: Expected type 'ev_charger', got {result['type']}")
                return 1

        # Scenario 2: Device offline with went_offline_at timestamp
        mock_device_offline = {
            "uuid": "evc-002",
            "alias": "Garage Charger",
            "serial_number": "EVC789012",
            "online": False,
            "went_offline_at": "2025-12-24T10:30:00Z",
            "status": "offline",
            "type": "ev_charger",
        }

        async def mock_get_device_offline(*args, **kwargs):
            return mock_device_offline

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_device_offline

            result = await ge_cloud.async_get_evc_device(test_uuid, {})

            if result["online"] is not False:
                print(f"ERROR: Expected online False, got {result['online']}")
                return 1
            if result["went_offline_at"] != "2025-12-24T10:30:00Z":
                print(f"ERROR: Expected went_offline_at timestamp, got {result['went_offline_at']}")
                return 1

        # Scenario 3: No device returned (API failure) - should return previous data
        previous_device = {
            "uuid": "evc-003",
            "alias": "Previous Charger",
            "serial_number": "PREV123",
            "online": True,
            "went_offline_at": None,
            "status": "idle",
            "type": "ev_charger",
        }

        async def mock_get_device_none(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_get_device_none

            result = await ge_cloud.async_get_evc_device(test_uuid, previous_device)

            # Should return previous data when API fails
            if result != previous_device:
                print(f"ERROR: Expected previous device data, got {result}")
                return 1

        return 0

    return run_async(test())


def _test_async_get_smart_device(my_predbat):
    """Test getting a single smart device"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test with successful device retrieval
        test_uuid = "smart-001"
        mock_device = {"uuid": "smart-001", "alias": "Living Room Smart Plug", "other_data": {"local_key": "abc123xyz", "asset_id": "asset-456", "hardware_id": "hw-789"}}

        async def mock_retry(*args, **kwargs):
            return mock_device

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_smart_device(test_uuid)

            if result["uuid"] != "smart-001":
                print("ERROR: Expected uuid='smart-001', got {}".format(result))
                return 1
            if result["alias"] != "Living Room Smart Plug":
                print("ERROR: Expected alias='Living Room Smart Plug', got {}".format(result))
                return 1
            if result["local_key"] != "abc123xyz":
                print("ERROR: Expected local_key='abc123xyz', got {}".format(result))
                return 1
            if result["asset_id"] != "asset-456":
                print("ERROR: Expected asset_id='asset-456', got {}".format(result))
                return 1
            if result["hardware_id"] != "hw-789":
                print("ERROR: Expected hardware_id='hw-789', got {}".format(result))
                return 1

        # Test with device missing some optional fields
        mock_device_partial = {
            "uuid": "smart-002",
            "alias": "Bedroom Switch",
            "other_data": {
                "local_key": "def456uvw"
                # No asset_id or hardware_id
            },
        }

        async def mock_retry_partial(*args, **kwargs):
            return mock_device_partial

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_partial

            result = await ge_cloud.async_get_smart_device(test_uuid)

            if result["uuid"] != "smart-002":
                print("ERROR: Expected uuid='smart-002', got {}".format(result))
                return 1
            if result["alias"] != "Bedroom Switch":
                print("ERROR: Expected alias='Bedroom Switch', got {}".format(result))
                return 1
            if result["local_key"] != "def456uvw":
                print("ERROR: Expected local_key='def456uvw', got {}".format(result))
                return 1
            if result["asset_id"] is not None:
                print("ERROR: Expected asset_id=None, got {}".format(result))
                return 1
            if result["hardware_id"] is not None:
                print("ERROR: Expected hardware_id=None, got {}".format(result))
                return 1

        # Test with None response (API failure) - should return empty dict
        async def mock_retry_none(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_none

            result = await ge_cloud.async_get_smart_device(test_uuid)

            if result != {}:
                print("ERROR: Expected empty dict for None response, got {}".format(result))
                return 1

        return 0

    return run_async(test())


def _test_async_get_evc_sessions(my_predbat):
    """Test getting EV charger sessions"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test with successful session list retrieval
        test_uuid = "evc-001"
        mock_sessions = [
            {"session_id": "session-1", "start_time": "2025-12-17T10:00:00Z", "end_time": "2025-12-17T12:00:00Z", "energy_kwh": 25.5, "cost": 5.10},
            {"session_id": "session-2", "start_time": "2025-12-18T06:00:00Z", "end_time": "2025-12-18T07:30:00Z", "energy_kwh": 18.2, "cost": 3.64},
        ]

        async def mock_retry(*args, **kwargs):
            return mock_sessions

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry

            result = await ge_cloud.async_get_evc_sessions(test_uuid)

            if not isinstance(result, list):
                print("ERROR: Expected list, got {}".format(type(result)))
                return 1
            if len(result) != 2:
                print("ERROR: Expected 2 sessions, got {}".format(len(result)))
                return 1
            if result[0]["session_id"] != "session-1":
                print("ERROR: Expected session_id='session-1', got {}".format(result[0]))
                return 1
            if result[0]["energy_kwh"] != 25.5:
                print("ERROR: Expected energy_kwh=25.5, got {}".format(result[0]))
                return 1
            if result[1]["session_id"] != "session-2":
                print("ERROR: Expected session_id='session-2', got {}".format(result[1]))
                return 1

        # Test with empty session list
        async def mock_retry_empty(*args, **kwargs):
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_empty

            result = await ge_cloud.async_get_evc_sessions(test_uuid)

            if result != []:
                print("ERROR: Expected empty list, got {}".format(result))
                return 1

        # Test with non-list response (API failure) - should return previous
        async def mock_retry_dict(*args, **kwargs):
            return {"error": "Invalid request"}

        previous_sessions = [{"session_id": "old-session", "energy_kwh": 10.0}]

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_dict

            result = await ge_cloud.async_get_evc_sessions(test_uuid, previous=previous_sessions)

            if result != previous_sessions:
                print("ERROR: Expected fallback to previous sessions, got {}".format(result))
                return 1

        # Test with None response - should return previous
        async def mock_retry_none(*args, **kwargs):
            return None

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_none

            result = await ge_cloud.async_get_evc_sessions(test_uuid, previous=previous_sessions)

            if result != previous_sessions:
                print("ERROR: Expected fallback to previous when None, got {}".format(result))
                return 1

        # Test BST timezone - verify UTC times are sent to API
        # After clocks move to BST (UTC+1), now_utc_exact returns BST time.
        # The EVC always works on GMT so the API expects UTC times.
        bst_tz = timezone(timedelta(hours=1))
        bst_time = datetime(2026, 3, 29, 10, 37, 15, tzinfo=bst_tz)  # 10:37:15 BST = 09:37:15 UTC
        ge_cloud._now_utc_exact = bst_time
        captured_kwargs = {}

        async def mock_retry_bst_capture(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data_retry = mock_retry_bst_capture

            await ge_cloud.async_get_evc_sessions(test_uuid)

            # API must receive UTC times, not BST times
            expected_end_utc = "2026-03-29T09:37:15Z"
            expected_start_utc = "2026-03-28T09:37:15Z"  # 24 hours earlier
            if captured_kwargs.get("end_time") != expected_end_utc:
                print("ERROR: BST test: Expected end_time {}, got {}".format(expected_end_utc, captured_kwargs.get("end_time")))
                return 1
            if captured_kwargs.get("start_time") != expected_start_utc:
                print("ERROR: BST test: Expected start_time {}, got {}".format(expected_start_utc, captured_kwargs.get("start_time")))
                return 1

        return 0

    return run_async(test())


def _make_async_storage_mock():
    """Create an in-memory mock storage that tracks save/load calls without filesystem I/O."""

    class _AsyncStorageMock:
        def __init__(self):
            self._data = {}
            self.save_calls = []
            # Ages in minutes keyed by (module, filename), overriding the default of 0 (fresh)
            self.age_overrides = {}

        async def load(self, module, filename, format="json"):
            import copy

            return copy.deepcopy(self._data.get((module, filename)))

        async def save(self, module, filename, data, format="json", expiry=None):
            import copy

            self._data[(module, filename)] = copy.deepcopy(data)
            self.save_calls.append({"module": module, "filename": filename, "data": copy.deepcopy(data), "format": format})
            return True

        async def age(self, module, filename):
            # Return 0 (fresh) for any stored key unless overridden, None for missing keys
            if (module, filename) not in self._data:
                return None
            return self.age_overrides.get((module, filename), 0)

    return _AsyncStorageMock()


def _test_settings_saved_to_storage(my_predbat):
    """Settings are saved to storage after a successful poll."""

    async def test():
        storage = _make_async_storage_mock()
        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage
        ge_cloud.automatic = False

        expected_settings = {"sid-1": {"name": "Battery Reserve", "value": 4, "validation_rules": ["between:0,100"], "validation": ""}}

        async def mock_get_devices():
            return {"battery": ["inv001"], "ems": None, "gateway": None, "pv": [], "battery_meters": {}}

        async def mock_get_evc_devices():
            return []

        async def mock_get_inverter_status(device, previous):
            return {}

        async def mock_publish_status(device, status):
            pass

        async def mock_get_inverter_meter(device, previous):
            return {}

        async def mock_publish_meter(device, meter):
            pass

        async def mock_get_device_info(device, previous):
            return {}

        async def mock_publish_info(device, info):
            pass

        async def mock_get_inverter_settings(device, first, previous):
            return expected_settings

        async def mock_publish_registers(device, settings):
            pass

        async def mock_enable_default_options(device, settings):
            pass

        ge_cloud.async_get_devices = mock_get_devices
        ge_cloud.async_get_evc_devices = mock_get_evc_devices
        ge_cloud.async_get_inverter_status = mock_get_inverter_status
        ge_cloud.publish_status = mock_publish_status
        ge_cloud.async_get_inverter_meter = mock_get_inverter_meter
        ge_cloud.publish_meter = mock_publish_meter
        ge_cloud.async_get_device_info = mock_get_device_info
        ge_cloud.publish_info = mock_publish_info
        ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
        ge_cloud.publish_registers = mock_publish_registers
        ge_cloud.enable_default_options = mock_enable_default_options

        async def mock_get_account():
            return {}

        # Account details are not under test; without a stub, run() fetches them from the live API with fake credentials
        ge_cloud.async_get_account = mock_get_account

        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True")
            return 1

        # Verify storage.save was called with the right arguments
        if not storage.save_calls:
            print("ERROR: Expected storage.save to be called, got no calls")
            return 1
        saved = storage.save_calls[0]
        if saved["module"] != "gecloud" or saved["filename"] != "settings":
            print("ERROR: Expected save for gecloud/settings, got {}/{}".format(saved["module"], saved["filename"]))
            return 1
        if saved["data"].get("inv001") != expected_settings:
            print("ERROR: Saved settings mismatch: {}".format(saved["data"]))
            return 1
        return 0

    return run_async(test())


def _test_settings_restored_from_fresh_cache(my_predbat):
    """The full settings read is skipped on first run when storage holds a full read under 7 days old."""

    async def test():
        storage = _make_async_storage_mock()

        # Pre-populate storage with settings whose last full read is recent
        cached_settings = {"inv001": {"sid-1": {"name": "Battery Reserve", "value": 4, "validation_rules": ["between:0,100"], "validation": ""}}}
        await storage.save("gecloud", "settings", cached_settings)
        stamp = datetime.now(timezone.utc).isoformat()
        await storage.save("gecloud", "settings_read", {"inv001": {"full": stamp, "control": stamp}})

        ge_cloud = MockGECloudDirect()
        ge_cloud._mock_storage = storage
        ge_cloud.automatic = False

        poll_calls = []

        async def mock_get_devices():
            return {"battery": ["inv001"], "ems": None, "gateway": None, "pv": [], "battery_meters": {}}

        async def mock_get_evc_devices():
            return []

        async def mock_get_inverter_status(device, previous):
            return {}

        async def mock_publish_status(device, status):
            pass

        async def mock_get_inverter_meter(device, previous):
            return {}

        async def mock_publish_meter(device, meter):
            pass

        async def mock_get_device_info(device, previous):
            return {}

        async def mock_publish_info(device, info):
            pass

        async def mock_get_inverter_settings(device, first, previous):
            poll_calls.append(device)
            return {}

        async def mock_publish_registers(device, settings):
            pass

        async def mock_enable_default_options(device, settings):
            pass

        ge_cloud.async_get_devices = mock_get_devices
        ge_cloud.async_get_evc_devices = mock_get_evc_devices
        ge_cloud.async_get_inverter_status = mock_get_inverter_status
        ge_cloud.publish_status = mock_publish_status
        ge_cloud.async_get_inverter_meter = mock_get_inverter_meter
        ge_cloud.publish_meter = mock_publish_meter
        ge_cloud.async_get_device_info = mock_get_device_info
        ge_cloud.publish_info = mock_publish_info
        ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
        ge_cloud.publish_registers = mock_publish_registers
        ge_cloud.enable_default_options = mock_enable_default_options

        async def mock_get_account():
            return {}

        # Account details are not under test; without a stub, run() fetches them from the live API with fake credentials
        ge_cloud.async_get_account = mock_get_account

        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True")
            return 1

        if poll_calls:
            print("ERROR: Expected settings poll to be skipped (fresh cache), but got calls: {}".format(poll_calls))
            return 1

        if ge_cloud.settings.get("inv001") != cached_settings["inv001"]:
            print("ERROR: Expected settings to be restored from cache, got: {}".format(ge_cloud.settings))
            return 1

        if not ge_cloud.settings_from_cache:
            print("ERROR: Expected settings_from_cache to be True")
            return 1
        return 0

    return run_async(test())


def _test_run_method(my_predbat):
    """Test GECloudDirect run method calls functions in correct order"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = True

        # Track function calls
        call_order = []

        # Mock all the async functions called by run()
        async def mock_get_account():
            call_order.append("async_get_account")
            return {"standard_timezone": "Europe/London"}

        async def mock_publish_account(account):
            call_order.append("publish_account")

        async def mock_get_devices():
            call_order.append("async_get_devices")
            return {"battery": ["inv001"], "ems": None, "gateway": None, "pv": [], "battery_meters": {}}

        async def mock_get_evc_devices():
            call_order.append("async_get_evc_devices")
            return [{"uuid": "evc-001", "alias": "Charger"}]

        async def mock_get_inverter_status(device, previous):
            call_order.append(f"async_get_inverter_status:{device}")
            return {"power": 1000}

        async def mock_publish_status(device, status):
            call_order.append(f"publish_status:{device}")

        async def mock_get_inverter_meter(device, previous):
            call_order.append(f"async_get_inverter_meter:{device}")
            return {"today": {"solar": 10}}

        async def mock_publish_meter(device, meter):
            call_order.append(f"publish_meter:{device}")

        async def mock_get_device_info(device, previous):
            call_order.append(f"async_get_device_info:{device}")
            return {"serial": device}

        async def mock_publish_info(device, info):
            call_order.append(f"publish_info:{device}")

        async def mock_get_evc_device(uuid, previous):
            call_order.append(f"async_get_evc_device:{uuid}")
            return {"serial_number": "evc-serial-001"}

        async def mock_get_evc_device_data(uuid, previous):
            call_order.append(f"async_get_evc_device_data:{uuid}")
            return {"power": 5000}

        async def mock_get_evc_sessions(uuid, previous):
            call_order.append(f"async_get_evc_sessions:{uuid}")
            return []

        async def mock_publish_evc_data(serial, data, stale=False):
            call_order.append(f"publish_evc_data:{serial}")
            stale_flags.append((serial, stale))

        async def mock_publish_evc_device(serial, device):
            call_order.append(f"publish_evc_device:{serial}")

        async def mock_get_inverter_settings(device, first, previous):
            call_order.append(f"async_get_inverter_settings:{device}")
            return {}

        async def mock_publish_registers(device, settings):
            call_order.append(f"publish_registers:{device}")

        async def mock_automatic_config(devices_dict):
            call_order.append("async_automatic_config")

        async def mock_automatic_config_evc():
            call_order.append("async_automatic_config_evc")

        async def mock_enable_default_options(device, settings):
            call_order.append(f"enable_default_options:{device}")

        # Assign all mocks
        ge_cloud.async_get_account = mock_get_account
        ge_cloud.publish_account = mock_publish_account
        ge_cloud.async_get_devices = mock_get_devices
        ge_cloud.async_get_evc_devices = mock_get_evc_devices
        ge_cloud.async_get_inverter_status = mock_get_inverter_status
        ge_cloud.publish_status = mock_publish_status
        ge_cloud.async_get_inverter_meter = mock_get_inverter_meter
        ge_cloud.publish_meter = mock_publish_meter
        ge_cloud.async_get_device_info = mock_get_device_info
        ge_cloud.publish_info = mock_publish_info
        ge_cloud.async_get_evc_device = mock_get_evc_device
        ge_cloud.async_get_evc_device_data = mock_get_evc_device_data
        ge_cloud.async_get_evc_sessions = mock_get_evc_sessions
        ge_cloud.publish_evc_data = mock_publish_evc_data
        ge_cloud.publish_evc_device = mock_publish_evc_device
        ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
        ge_cloud.publish_registers = mock_publish_registers
        ge_cloud.async_automatic_config = mock_automatic_config
        ge_cloud.async_automatic_config_evc = mock_automatic_config_evc
        ge_cloud.enable_default_options = mock_enable_default_options

        # Test first run (first=True, seconds=0)
        call_order = []
        stale_flags = []
        result = await ge_cloud.run(seconds=0, first=True)

        if not result:
            print("ERROR: run() should return True on success")
            return 1

        # Verify expected call order for first run
        expected_order = [
            "async_get_account",
            "publish_account",
            "async_get_devices",
            "async_get_evc_devices",
            # Device polling (every 60 seconds, also on first)
            "async_get_inverter_status:inv001",
            "publish_status:inv001",
            "async_get_inverter_meter:inv001",
            "publish_meter:inv001",
            "async_get_device_info:inv001",
            "publish_info:inv001",
            # EVC device polling
            "async_get_evc_device:evc-001",
            "async_get_evc_device_data:evc-001",
            "async_get_evc_sessions:evc-001",
            "publish_evc_data:evc-serial-001",
            "publish_evc_device:evc-serial-001",
            # Settings (every 10 minutes, also on first)
            "async_get_inverter_settings:inv001",
            "publish_registers:inv001",
            # One-shot tasks (only on first)
            "async_automatic_config",
            "enable_default_options:inv001",
        ]

        if call_order != expected_order:
            print("ERROR: Call order mismatch on first run")
            print("Expected: {}".format(expected_order))
            print("Got:      {}".format(call_order))
            return 1

        # The run loop tells publish_evc_data whether the charger's data is stale: with no fresh data point yet it is,
        # so the import power (car_charging_now) is published unknown rather than as a reading nobody sent
        if stale_flags != [("evc-serial-001", True)]:
            print("ERROR: publish_evc_data should be told the data is stale with no fresh data point, got {}".format(stale_flags))
            return 1
        ge_cloud.evc_data_fresh["evc-001"] = ge_cloud.now_utc_exact
        stale_flags = []
        # Polls are made by the clock, which this mock holds still, so let this run poll as a later minute would
        ge_cloud.last_status_poll = None
        await ge_cloud.run(seconds=300, first=False)
        if stale_flags != [("evc-serial-001", False)]:
            print("ERROR: publish_evc_data should be told the data is fresh after a fresh data point, got {}".format(stale_flags))
            return 1
        ge_cloud.evc_data_fresh.pop("evc-001", None)

        # The EVC wiring is off unless asked for - it registers a car and moves num_cars,
        # so an existing ge_cloud_automatic user must not get it from an upgrade alone
        if "async_automatic_config_evc" in call_order:
            print("ERROR: EVC automatic config ran with ge_cloud_automatic_evc off")
            return 1

        # ... and runs on the first cycle once it is enabled
        ge_cloud.automatic_evc = True
        call_order = []
        result = await ge_cloud.run(seconds=0, first=True)

        if "async_automatic_config_evc" not in call_order:
            print("ERROR: EVC automatic config did not run with ge_cloud_automatic_evc on, got {}".format(call_order))
            return 1
        ge_cloud.automatic_evc = False

        # Test a subsequent run at :14, one minute before a 15-minute boundary, so due a status poll (not first);
        # device info is daily, so not read again
        call_order = []
        hour = ge_cloud._now_utc_exact.replace(minute=0, second=5, microsecond=0) + timedelta(hours=1)
        ge_cloud._now_utc_exact = hour + timedelta(minutes=14)
        result = await ge_cloud.run(seconds=300, first=False)

        if not result:
            print("ERROR: run() should return True on success")
            return 1

        # Should only do device polling, not device discovery or one-shot tasks
        expected_order_120 = [
            "async_get_inverter_status:inv001",
            "publish_status:inv001",
            "async_get_inverter_meter:inv001",
            "publish_meter:inv001",
            "publish_info:inv001",
            "async_get_evc_device:evc-001",
            "async_get_evc_device_data:evc-001",
            "async_get_evc_sessions:evc-001",
            "publish_evc_data:evc-serial-001",
            "publish_evc_device:evc-serial-001",
        ]

        if call_order != expected_order_120:
            print("ERROR: Call order mismatch at seconds=300")
            print("Expected: {}".format(expected_order_120))
            print("Got:      {}".format(call_order))
            return 1

        # Test the next poll, at :29: the registers were read in full at start-up, so none is read again
        call_order = []
        ge_cloud._now_utc_exact = hour + timedelta(minutes=29)
        result = await ge_cloud.run(seconds=600, first=False)

        expected_order_600 = [
            "async_get_inverter_status:inv001",
            "publish_status:inv001",
            "async_get_inverter_meter:inv001",
            "publish_meter:inv001",
            "publish_info:inv001",
            "async_get_evc_device:evc-001",
            "async_get_evc_device_data:evc-001",
            "async_get_evc_sessions:evc-001",
            "publish_evc_data:evc-serial-001",
            "publish_evc_device:evc-serial-001",
        ]

        if call_order != expected_order_600:
            print("ERROR: Call order mismatch at seconds=600")
            print("Expected: {}".format(expected_order_600))
            print("Got:      {}".format(call_order))
            return 1

        # Test run at seconds=30 (not divisible by 60) and at :30, which is not a poll minute: should do nothing
        call_order = []
        ge_cloud._now_utc_exact = hour + timedelta(minutes=30)
        result = await ge_cloud.run(seconds=30, first=False)

        if call_order != []:
            print("ERROR: At seconds=30, no functions should be called, got {}".format(call_order))
            return 1

        # A poll whose minute was missed (run() drifting past :44) is made at the next run, :45
        ge_cloud._now_utc_exact = hour + timedelta(minutes=45)
        call_order = []
        await ge_cloud.run(seconds=1800, first=False)
        if "async_get_inverter_status:inv001" not in call_order:
            print("ERROR: a missed :44 poll should be made at the next run, :45, got {}".format(call_order))
            return 1
        # ... and not again at :46
        call_order = []
        ge_cloud._now_utc_exact = hour + timedelta(minutes=46)
        await ge_cloud.run(seconds=1860, first=False)
        if "async_get_inverter_status:inv001" in call_order:
            print("ERROR: the :45 catch-up poll should not repeat at :46, got {}".format(call_order))
            return 1

        return 0

    return run_async(test())


# =============================================================================
# Data Fetching Tests
# =============================================================================


def _ems_time_register(name, value):
    """Build a settings register entry for a time-typed register"""
    return {"name": name, "value": value, "validation_rules": ["date_format:H:i"], "validation": "Value should be a time"}


def _test_ems_slot_overrides(my_predbat):
    """find_ems_slot_overrides must name exactly the slot 1 windows that do not span the whole day"""

    # A compliant inverter: slot 1 spans the day, higher slots are zeroed as the EMS setup asks
    compliant = {
        "17": _ems_time_register("AC Charge 1 Start Time", "00:00"),
        "18": _ems_time_register("AC Charge 1 End Time", "23:59"),
        "53": _ems_time_register("DC Discharge 1 Start Time", "00:00"),
        "54": _ems_time_register("DC Discharge 1 End Time", "23:59"),
        "55": _ems_time_register("DC Discharge 2 Start Time", "00:00"),
        "56": _ems_time_register("DC Discharge 2 End Time", "00:00"),
        "77": {"name": "Battery Charge Power", "value": 3000, "validation_rules": ["between:0,6000"]},
    }
    if find_ems_slot_overrides(compliant):
        print("ERROR: a compliant inverter should report no slot overrides, got {}".format(find_ems_slot_overrides(compliant)))
        return 1

    # The reported failure: one inverter's DC discharge slot 1 ends at 19:00, so the battery stops
    # discharging then no matter what the EMS asks for
    broken = dict(compliant)
    broken["54"] = _ems_time_register("DC Discharge 1 End Time", "19:00")
    overrides = find_ems_slot_overrides(broken)
    if overrides != {"dc_discharge_1_end_time": "19:00"}:
        print("ERROR: expected only the DC discharge 1 end time to be reported, got {}".format(overrides))
        return 1

    # A zeroed slot 1 is an override too - Predbat enables the per-inverter discharge switch under
    # EMS control, so a 00:00-00:00 window bars discharge entirely
    zeroed = dict(compliant)
    zeroed["54"] = _ems_time_register("DC Discharge 1 End Time", "00:00")
    if find_ems_slot_overrides(zeroed) != {"dc_discharge_1_end_time": "00:00"}:
        print("ERROR: a zeroed slot 1 end time should be reported, got {}".format(find_ems_slot_overrides(zeroed)))
        return 1

    # Seconds and unpadded hours are the same window, not an override
    tolerant = {
        "17": _ems_time_register("AC Charge 1 Start Time", "0:00"),
        "18": _ems_time_register("AC Charge 1 End Time", "23:59:00"),
    }
    if find_ems_slot_overrides(tolerant):
        print("ERROR: HH:MM:SS and unpadded times should normalise, got {}".format(find_ems_slot_overrides(tolerant)))
        return 1

    # Non-time values must never be reported - a null register, or a name Predbat cannot parse
    junk = {
        "17": _ems_time_register("AC Charge 1 Start Time", None),
        "18": _ems_time_register("AC Charge 1 End Time", "unknown"),
        "19": {"name": None, "value": "19:00", "validation_rules": []},
        "20": "not-a-dict",
    }
    if find_ems_slot_overrides(junk):
        print("ERROR: unparsable register values should be ignored, got {}".format(find_ems_slot_overrides(junk)))
        return 1

    if normalise_register_time("7:5") != "07:05":
        print("ERROR: normalise_register_time should zero pad, got {}".format(normalise_register_time("7:5")))
        return 1
    for bad in (None, True, 1900, "1900", "ab:cd", ""):
        if normalise_register_time(bad) is not None:
            print("ERROR: normalise_register_time({!r}) should be None, got {}".format(bad, normalise_register_time(bad)))
            return 1

    return 0


def _test_run_ems_rereads_inverter_settings(my_predbat):
    """Under EMS control the battery inverters' watched slot 1 windows are read with the control registers
    every 12 hours, and a slot 1 window that would override the EMS must be reported once per episode (#5103).
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.ems_device = "ems001"
        ge_cloud.polling_mode = False
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": "ems001", "gateway": None, "pv": []}
        ge_cloud.device_list = ["inv001", "ems001"]
        ge_cloud.pending_writes = {"inv001": [], "ems001": []}
        # Already run once today, so the 24h enable_default_options pass stays out of the way
        ge_cloud.default_options_stamp = ge_cloud.now_utc_exact

        inverter_registers = {
            "17": _ems_time_register("AC Charge 1 Start Time", "00:00"),
            "18": _ems_time_register("AC Charge 1 End Time", "23:59"),
            "53": _ems_time_register("DC Discharge 1 Start Time", "00:00"),
            "54": _ems_time_register("DC Discharge 1 End Time", "23:59"),
        }
        ge_cloud.settings = {"inv001": dict(inverter_registers), "ems001": {}}
        now = ge_cloud.now_utc_exact
        # Both devices were read in full and for control just now
        ge_cloud.settings_read_stamps = {device: {"full": now, "control": now} for device in ge_cloud.device_list}

        settings_reads = []
        status_messages = []

        def capture_status(message, had_errors=False, **kwargs):
            status_messages.append(message)

        ge_cloud.base.record_status = capture_status

        async def benign(*args, **kwargs):
            return {}

        async def mock_get_inverter_settings(device, first, previous):
            settings_reads.append((device, "all"))
            return dict(inverter_registers) if device == "inv001" else {}

        async def mock_read_inverter_settings(device, previous=None, keys=None, first=False):
            settings_reads.append((device, sorted(keys)))
            return dict(inverter_registers) if device == "inv001" else {}

        async def control_cycle(seconds):
            """Run a settings cycle once the control registers are 12 hours old."""
            for device in ge_cloud.device_list:
                ge_cloud.settings_read_stamps[device]["control"] = now - timedelta(seconds=CONTROL_SETTINGS_REFRESH_SECONDS)
            await ge_cloud.run(seconds=seconds, first=False)

        async def mock_publish_registers(device, settings, select_key=None):
            return None

        # The inverter refuses the slot 1 repair writes in this test, so an override stands until it is
        # put back by hand; _test_ems_slot_repair covers a repair that lands
        repair_writes = []

        async def mock_write_inverter_setting(device, key, value):
            repair_writes.append((device, key, value))
            return None

        ge_cloud.async_write_inverter_setting = mock_write_inverter_setting
        ge_cloud.update_account = benign
        ge_cloud.update_site = benign
        ge_cloud.async_get_inverter_status = benign
        ge_cloud.publish_status = benign
        ge_cloud.async_get_inverter_meter = benign
        ge_cloud.publish_meter = benign
        ge_cloud.async_get_device_info = benign
        ge_cloud.publish_info = benign
        ge_cloud.publish_site_export_limit = benign
        ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
        ge_cloud.read_inverter_settings = mock_read_inverter_settings
        ge_cloud.publish_registers = mock_publish_registers

        # The hourly cadence is also when the device list is re-read (#5294); the plant is unchanged
        async def mock_get_devices():
            return copy.deepcopy(ge_cloud.devices_dict)

        async def mock_get_evc_devices(previous=None):
            return previous if previous is not None else []

        ge_cloud.async_get_devices = mock_get_devices
        ge_cloud.async_get_evc_devices = mock_get_evc_devices

        # A 10-minute settings cycle reads nothing: the EMS follows the same rules as any device
        settings_reads.clear()
        await ge_cloud.run(seconds=600, first=False)
        if settings_reads:
            print("ERROR: at seconds=600 nothing should be re-read, got {}".format(settings_reads))
            return 1

        # ... but on the 12 hour control cadence the battery inverter's slot 1 windows are read, so a slot
        # changed behind Predbat's back becomes visible without a restart. Nothing names an EMS register in
        # apps.yaml here, so the EMS has no control registers to read.
        settings_reads.clear()
        await control_cycle(1200)
        if settings_reads != [("inv001", ["17", "18", "53", "54"])]:
            print("ERROR: the control read should cover the battery inverter's slot 1 windows, got {}".format(settings_reads))
            return 1

        # Nothing to warn about while slot 1 spans the whole day
        if status_messages:
            print("ERROR: a compliant inverter should not raise a status, got {}".format(status_messages))
            return 1

        # Now the reported failure arrives: slot 1 discharge ends at 19:00
        inverter_registers["54"] = _ems_time_register("DC Discharge 1 End Time", "19:00")
        ge_cloud.log_messages.clear()
        await control_cycle(1800)

        if len(status_messages) != 1:
            print("ERROR: the slot override should raise exactly one status, got {}".format(status_messages))
            return 1
        for expected in ("inv001", "dc_discharge_1_end_time", "19:00", "23:59"):
            if expected not in status_messages[0]:
                print("ERROR: status should name {}, got {}".format(expected, status_messages[0]))
                return 1
        if not any("dc_discharge_1_end_time is 19:00" in message for message in ge_cloud.log_messages):
            print("ERROR: the slot override should be logged, got {}".format(ge_cloud.log_messages))
            return 1
        if ("inv001", "54", "23:59") not in repair_writes:
            print("ERROR: the override should be put back to 23:59, got {}".format(repair_writes))
            return 1

        # A standing misconfiguration must not re-raise the status every hour
        await control_cycle(2400)
        if len(status_messages) != 1:
            print("ERROR: a standing slot override should be reported once per episode, got {}".format(status_messages))
            return 1

        # Once it is put back the state is re-armed, so a later recurrence is reported again
        inverter_registers["54"] = _ems_time_register("DC Discharge 1 End Time", "23:59")
        await control_cycle(3000)
        inverter_registers["54"] = _ems_time_register("DC Discharge 1 End Time", "19:00")
        await control_cycle(4200)
        if len(status_messages) != 2:
            print("ERROR: a recurrence after a clean read should be reported again, got {}".format(status_messages))
            return 1

        # The EMS device drives its own slot 1 registers, so it is never a subject of this check
        ge_cloud.ems_slot_warned = set()
        ge_cloud.check_ems_inverter_slots("ems001", {"1": _ems_time_register("DC Discharge 1 End Time", "19:00")})
        if ge_cloud.ems_slot_warned:
            print("ERROR: the EMS device itself should not be checked, got {}".format(ge_cloud.ems_slot_warned))
            return 1

        # Neither is a plant with no EMS - Predbat writes those slot 1 windows itself
        ge_cloud.ems_device = None
        ge_cloud.check_ems_inverter_slots("inv001", {"1": _ems_time_register("DC Discharge 1 End Time", "19:00")})
        if ge_cloud.ems_slot_warned:
            print("ERROR: a non-EMS plant should not be checked, got {}".format(ge_cloud.ems_slot_warned))
            return 1

        return 0

    return run_async(test())


def _test_ems_slot_repair(my_predbat):
    """Under an EMS, a battery inverter's own slot 1 window is put back to 00:00-23:59, and nothing else is written"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.ems_device = "ems001"
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": "ems001", "gateway": None, "pv": []}

        writes = []

        async def mock_write_inverter_setting(device, key, value):
            writes.append((device, key, value))
            return {"value": value}

        async def mock_publish_registers(device, settings, select_key=None):
            return None

        ge_cloud.async_write_inverter_setting = mock_write_inverter_setting
        ge_cloud.publish_registers = mock_publish_registers

        def registers():
            # The incident: DC discharge slot 1 zeroed and AC charge slot 1 ending at 05:30, slot 2 cleared as asked
            return {
                "17": _ems_time_register("AC Charge 1 Start Time", "00:00"),
                "18": _ems_time_register("AC Charge 1 End Time", "05:30"),
                "53": _ems_time_register("DC Discharge 1 Start Time", "00:00"),
                "54": _ems_time_register("DC Discharge 1 End Time", "00:00"),
                "55": _ems_time_register("DC Discharge 2 Start Time", "00:00"),
                "56": _ems_time_register("DC Discharge 2 End Time", "00:00"),
                "77": {"name": "Battery Charge Power", "value": 3000, "validation_rules": ["between:0,6000"]},
            }

        regs = registers()
        changed = await ge_cloud.repair_ems_baseline("inv001", regs)
        if not changed or sorted(writes) != [("inv001", "18", "23:59"), ("inv001", "54", "23:59")]:
            print("ERROR: only the two slot 1 end times should be put back to 23:59, got changed={} writes={}".format(changed, writes))
            return 1
        if regs["18"]["value"] != "23:59" or regs["54"]["value"] != "23:59":
            print("ERROR: the settings should hold the written values, got {} / {}".format(regs["18"]["value"], regs["54"]["value"]))
            return 1

        # Already the whole day: nothing to write
        writes.clear()
        if await ge_cloud.repair_ems_baseline("inv001", regs) or writes:
            print("ERROR: a compliant inverter should not be written, got {}".format(writes))
            return 1

        # The EMS's own discharge slot 1 is put back to the whole day too (older versions wrote it as an idle
        # window), and nothing else on the EMS is touched: its charge and export slots are Predbat's controls
        ems_regs = {
            "1": _ems_time_register("Charge Start Time Slot 1", "02:30"),
            "2": _ems_time_register("Charge End Time Slot 1", "05:30"),
            "3": _ems_time_register("Discharge Start Time Slot 1", "00:00"),
            "4": _ems_time_register("Discharge End Time Slot 1", "00:00"),
            "5": _ems_time_register("Export Start Time Slot 1", "16:00"),
            "6": _ems_time_register("Export End Time Slot 1", "19:00"),
            "7": _ems_time_register("Discharge End Time Slot 2", "00:00"),
        }
        writes.clear()
        if not await ge_cloud.repair_ems_baseline("ems001", ems_regs) or writes != [("ems001", "4", "23:59")]:
            print("ERROR: only the EMS discharge slot 1 end should be put back to 23:59, got {}".format(writes))
            return 1

        # A device that is neither the EMS nor a battery inverter is not ours to touch, and a plant with no
        # EMS has Predbat writing those windows itself
        for device, ems in (("gw001", "ems001"), ("inv001", None), ("ems001", None)):
            ge_cloud.ems_device = ems
            writes.clear()
            if await ge_cloud.repair_ems_baseline(device, registers()) or writes:
                print("ERROR: {} (ems {}) should not be written, got {}".format(device, ems, writes))
                return 1
        ge_cloud.ems_device = "ems001"

        # A refused write is logged and left for the next cycle, not reported as a change
        async def refuse(device, key, value):
            writes.append((device, key, value))
            return None

        ge_cloud.async_write_inverter_setting = refuse
        writes.clear()
        ge_cloud.log_messages.clear()
        regs = registers()
        if await ge_cloud.repair_ems_baseline("inv001", regs):
            print("ERROR: a refused write should not count as a change")
            return 1
        if regs["54"]["value"] != "00:00" or not any("Failed to set dc_discharge_1_end_time" in m for m in ge_cloud.log_messages):
            print("ERROR: a refused write should keep the value and log it, got {} {}".format(regs["54"]["value"], ge_cloud.log_messages))
            return 1

        # A register GivEnergy keeps refusing is not written again on the next settings cycle: each attempt
        # can cost RETRIES API calls, so it backs off for an hour, doubling to a day
        start = ge_cloud._now_utc_exact
        writes.clear()
        if await ge_cloud.repair_ems_baseline("inv001", regs) or writes:
            print("ERROR: a refused repair should back off rather than retry on the next cycle, got {}".format(writes))
            return 1
        if ge_cloud.ems_repair_backoff["inv001"]["54"]["seconds"] != 3600:
            print("ERROR: the first refusal should back off for an hour, got {}".format(ge_cloud.ems_repair_backoff))
            return 1
        ge_cloud._now_utc_exact = start + timedelta(minutes=61)
        await ge_cloud.repair_ems_baseline("inv001", regs)
        if sorted(writes) != [("inv001", "18", "23:59"), ("inv001", "54", "23:59")]:
            print("ERROR: once the backoff has passed the repair should be tried again, got {}".format(writes))
            return 1
        if ge_cloud.ems_repair_backoff["inv001"]["54"]["seconds"] != 7200:
            print("ERROR: a second refusal should double the backoff, got {}".format(ge_cloud.ems_repair_backoff))
            return 1
        ge_cloud.ems_repair_backoff["inv001"]["54"] = {"until": start, "seconds": 24 * 3600}
        await ge_cloud.repair_ems_baseline("inv001", regs)
        if ge_cloud.ems_repair_backoff["inv001"]["54"]["seconds"] != 24 * 3600:
            print("ERROR: the backoff should stop growing at a day, got {}".format(ge_cloud.ems_repair_backoff))
            return 1

        # Nothing is attempted while GivEnergy holds the device off, and the hold does not grow the backoff
        ge_cloud._now_utc_exact = start + timedelta(days=3)
        ge_cloud.device_hold["inv001"] = {"until": ge_cloud._now_utc_exact + timedelta(minutes=5), "seconds": 300, "code": -2}
        writes.clear()
        if await ge_cloud.repair_ems_baseline("inv001", regs) or writes:
            print("ERROR: a held device should not be written, got {}".format(writes))
            return 1
        ge_cloud.device_hold = {}

        # A write that lands clears the backoff, and a register put back by hand drops its entry
        ge_cloud.async_write_inverter_setting = mock_write_inverter_setting
        writes.clear()
        if not await ge_cloud.repair_ems_baseline("inv001", regs) or "inv001" in ge_cloud.ems_repair_backoff:
            print("ERROR: a repair that lands should clear the backoff, got {} {}".format(writes, ge_cloud.ems_repair_backoff))
            return 1
        ge_cloud.ems_repair_backoff = {"inv001": {"54": {"until": ge_cloud._now_utc_exact + timedelta(hours=1), "seconds": 3600}}}
        await ge_cloud.repair_ems_baseline("inv001", regs)
        if "inv001" in ge_cloud.ems_repair_backoff:
            print("ERROR: a register that now spans the day should drop its backoff, got {}".format(ge_cloud.ems_repair_backoff))
            return 1
        ge_cloud._now_utc_exact = start

        # The rest of a battery inverter's baseline: eco off, AC charge upper limit 100% and switched off. Its rates
        # and reserve are not baseline settings and are never touched here.
        ge_cloud.async_write_inverter_setting = mock_write_inverter_setting
        writes.clear()
        leaf = {
            "17": _ems_time_register("AC Charge 1 Start Time", "00:00"),
            "18": _ems_time_register("AC Charge 1 End Time", "23:59"),
            "60": {"name": "Enable Eco Mode", "value": True, "validation_rules": ["boolean"]},
            "61": {"name": "AC Charge Upper % Limit", "value": 80, "validation_rules": ["between:0,100"]},
            "62": {"name": "Enable AC Charge Upper % Limit", "value": True, "validation_rules": ["boolean"]},
            "63": {"name": "Battery Reserve % Limit", "value": 20, "validation_rules": ["between:4,100"]},
            "64": {"name": "Battery Discharge Power", "value": 1500, "validation_rules": ["between:0,3000"]},
        }
        if not await ge_cloud.repair_ems_baseline("inv001", leaf) or sorted(writes) != [("inv001", "60", False), ("inv001", "61", 100), ("inv001", "62", False)]:
            print("ERROR: eco should go off and the upper limit to 100% and off, and nothing else, got {}".format(writes))
            return 1
        writes.clear()
        if await ge_cloud.repair_ems_baseline("inv001", leaf) or writes:
            print("ERROR: a battery inverter at its baseline should not be written, got {}".format(writes))
            return 1
        # The EMS's own eco and limits are not a battery inverter's baseline
        writes.clear()
        if await ge_cloud.repair_ems_baseline("ems001", {"60": {"name": "Enable Eco Mode", "value": True, "validation_rules": ["boolean"]}}) or writes:
            print("ERROR: the EMS's own settings are not held at a battery inverter's baseline, got {}".format(writes))
            return 1

        # Never on an EMS's discharge slot 1: GEE has no idle window, so Predbat does not write it
        from config import INVERTER_DEF

        if INVERTER_DEF["GEE"]["has_idle_time"]:
            print("ERROR: GEE must not have an idle window - it is the EMS's discharge slot 1, which stays 00:00-23:59")
            return 1
        return 0

    return run_async(test())


def _test_ems_spare_slots(my_predbat):
    """The EMS's charge, discharge and export slots 2-4 are turned off, as the EMS would run them whatever Predbat's plan"""

    def registers(windows, slot1=("00:00", "23:59")):
        """The EMS's slot registers: windows is {(kind, slot): (start, end)}; a register's key is its HA name."""
        regs = {}
        for (kind, slot), window in {("Discharge", 1): slot1, ("Charge", 1): ("02:30", "05:30"), ("Export", 1): ("16:00", "19:00"), **windows}.items():
            for end, value in zip(("Start", "End"), window):
                regs["{}_{}_{}".format(kind, slot, end).lower()] = _ems_time_register("{} {} Time Slot {}".format(kind, end, slot), value)
        return regs

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.ems_device = "ems001"
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": "ems001", "gateway": None, "pv": []}

        def mode(charge, export):
            """Predbat in control of the charge and/or export window."""
            ge_cloud.base.set_read_only, ge_cloud.base.set_charge_window, ge_cloud.base.set_export_window = False, charge, export

        failed = 0
        noon = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        ge_cloud._now_utc_exact = noon
        writes = []
        refused = set()

        async def mock_write(device, key, value):
            writes.append((key, value))
            return None if key in refused else {"value": value}

        async def mock_publish(device, regs, select_key=None):
            return None

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        async def repair(regs):
            """One settings cycle's writes to the EMS."""
            writes.clear()
            await ge_cloud.repair_ems_baseline("ems001", regs)
            return list(writes)

        def expect(name, got, expected):
            """Report a result that is not as expected; whether it failed."""
            if got != expected:
                print("ERROR: {}: expected {}, got {}".format(name, expected, got))
            return got != expected

        # Nothing until Predbat has read its settings
        failed += expect("mode not known yet", await repair(registers({("Charge", 2): ("13:00", "15:00")})), [])
        mode(True, True)
        # Slots 2-4 of every kind go to 00:00-00:00 and stay there; slot 1 is Predbat's. The start and end are two
        # writes, so the one that keeps noon outside the half-written window goes first, whichever side of it the slot is
        regs = registers({("Charge", 2): ("13:00", "15:00"), ("Charge", 3): ("00:00", "00:00"), ("Discharge", 2): ("07:00", "09:00"), ("Export", 4): ("22:00", "00:00")})
        expected = [("charge_2_end", "00:00"), ("charge_2_start", "00:00"), ("discharge_2_start", "00:00"), ("discharge_2_end", "00:00"), ("export_4_start", "00:00")]
        failed += expect("slots 2-4 turned off", await repair(regs), expected)
        failed += expect("the previous window is logged", len([m for m in ge_cloud.log_messages if "charge slot 2" in m and "13:00-15:00" in m]), 1)
        failed += expect("slots already off", await repair(regs), [])

        # Discharge slot 1 must span the day first, or turning the others off would leave the plant no slot to discharge in
        refused = {"discharge_1_end"}
        regs = registers({("Discharge", 2): ("16:00", "21:59"), ("Charge", 2): ("13:00", "00:00")}, slot1=("00:00", "12:59"))
        failed += expect("discharge slot 1 refused", await repair(regs), [("discharge_1_end", "23:59"), ("charge_2_start", "00:00")])
        refused = set()
        ge_cloud.ems_repair_backoff = {}
        failed += expect("discharge slot 1 put right", await repair(regs), [("discharge_1_end", "23:59"), ("discharge_2_end", "00:00"), ("discharge_2_start", "00:00")])
        regs = {key: register for key, register in registers({("Discharge", 2): ("16:00", "21:59")}).items() if not key.startswith("discharge_1")}
        failed += expect("discharge slot 1 not reported", await repair(regs), [])

        # A second write that is refused would leave a longer window than the owner's, so the first is put back; the slot
        # is then held off for an hour, doubling to a day
        refused = {"charge_2_start"}
        regs = registers({("Charge", 2): ("13:00", "15:00")})
        failed += expect("half refused", await repair(regs), [("charge_2_end", "00:00"), ("charge_2_start", "00:00"), ("charge_2_end", "15:00")])
        failed += expect("window as it was", (regs["charge_2_start"]["value"], regs["charge_2_end"]["value"]), ("13:00", "15:00"))
        refused = {"charge_2_end", "charge_2_start"}
        elapsed = timedelta(0)
        for hours in (1, 2, 4, 8, 16, 24, 24):
            ge_cloud._now_utc_exact = noon + elapsed + timedelta(hours=hours) - timedelta(minutes=1)
            failed += expect("held off for {} hours".format(hours), await repair(regs), [])
            elapsed += timedelta(hours=hours)
            ge_cloud._now_utc_exact = noon + elapsed
            failed += expect("tried again after {} hours".format(hours), len(await repair(regs)), 1)
        # Turned off by hand, the hold is forgotten
        failed += expect("off by hand", await repair(registers({("Charge", 2): ("00:00", "00:00")})), [])
        failed += expect("no hold left", ge_cloud.ems_spare_slot_hold, {})
        ge_cloud._now_utc_exact = noon
        refused = set()

        # Only the kinds Predbat controls: in Control charge mode the export slots are the owner's, and in Monitor or Control
        # SoC only mode the EMS's own schedule is what runs. The discharge slots go with either, as the reserve does
        windows = {("Charge", 2): ("13:00", "00:00"), ("Discharge", 2): ("16:00", "00:00"), ("Export", 2): ("17:00", "00:00")}
        for charge, export, expected in ((True, False, ["charge", "discharge"]), (False, True, ["discharge", "export"]), (False, False, [])):
            mode(charge, export)
            failed += expect("charge {} export {}".format(charge, export), await repair(registers(windows)), [(kind + "_2_start", "00:00") for kind in expected])
        mode(True, True)
        failed += expect("a time not read", await repair(registers({("Charge", 2): ("13:00", None)})), [])

        # A slot already over has its start written first, though the other half-written window would be shorter. With now
        # inside the slot either one is running, so the shorter is left: 13:00-00:00, not 00:00-15:00, but 00:00-15:00, not 07:00-00:00
        end_first, start_first = [("charge_2_end", "00:00"), ("charge_2_start", "00:00")], [("charge_2_start", "00:00"), ("charge_2_end", "00:00")]
        for hour, window, expected in ((16, ("13:00", "15:00"), start_first), (14, ("13:00", "15:00"), end_first), (14, ("07:00", "15:00"), start_first)):
            ge_cloud._now_utc_exact = noon.replace(hour=hour)
            failed += expect("{}:00 with slot {}".format(hour, window), await repair(registers({("Charge", 2): window})), expected)
        # The registers are in the account's timezone: 10:30 here is 09:30 there, before the slot and not inside it
        ge_cloud._now_utc_exact = noon.replace(hour=10, minute=30)
        ge_cloud.get_timezone_offset_minutes = lambda: -60
        failed += expect("account an hour behind", await repair(registers({("Charge", 2): ("10:00", "12:00")})), end_first)
        ge_cloud.get_timezone_offset_minutes = lambda: 0
        ge_cloud._now_utc_exact = noon

        # A refusal that has the device held off stops there, as nothing more can be sent, not even to put a time back. The
        # slot is not held off as well: a half-written one is finished as soon as the device's own hold is over
        async def hold(device, key, value):
            writes.append((key, value))
            if key != "charge_2_start":
                return {"value": value}
            ge_cloud.device_hold[device] = {"until": noon + timedelta(minutes=5), "seconds": 300, "code": -2}
            return None

        ge_cloud.async_write_inverter_setting = hold
        ge_cloud.log_messages.clear()
        regs = registers({("Charge", 2): ("13:00", "15:00"), ("Charge", 3): ("00:00", "19:00")})
        failed += expect("held off part way", await repair(regs), [("charge_2_end", "00:00"), ("charge_2_start", "00:00")])
        failed += expect("half-written slot reported", len([m for m in ge_cloud.log_messages if "Warn" in m and "13:00-00:00" in m]), 1)
        failed += expect("device still held", await repair(regs), [])
        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud._now_utc_exact = noon + timedelta(minutes=5)
        failed += expect("finished after the device's hold", await repair(regs), [("charge_2_start", "00:00"), ("charge_3_end", "00:00")])
        return 1 if failed else 0

    return run_async(test())


def _test_ems_leaf_left_alone(my_predbat):
    """Under an EMS a battery inverter gets no reserve floor, no slot 2-10 or real-time control writes, and its eco is never turned on"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.ems_device = "ems001"
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": "ems001", "gateway": None, "pv": []}
        writes = []

        async def mock_write(device, key, value):
            writes.append((device, key, value))
            return {"value": value}

        async def mock_publish(device, registers, select_key=None):
            return None

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish
        leaf = {
            "1": {"name": "Battery Reserve % Limit", "value": 20, "validation_rules": ["between:4,100"]},
            "2": {"name": "Real Time Control", "value": False, "validation_rules": ["boolean"]},
            "3": _ems_time_register("DC Discharge 2 Start Time", "19:00"),
            "4": {"name": "Enable Eco Mode", "value": False, "validation_rules": ["boolean"]},
        }
        ge_cloud.settings = {"inv001": leaf}
        if await ge_cloud.enable_default_options("inv001", leaf) or writes:
            print("ERROR: the defaults pass should not write a battery inverter under an EMS, got {}".format(writes))
            return 1

        # Predbat still writes a battery inverter's rates in watts, so a percentage that would clamp them is raised to
        # 100% as on any inverter; its floors, AC charge gate and slots 2-10 stay the EMS's
        rates = {
            "10": {"name": "Battery Charge Power", "value": 3000, "validation_rules": ["between:0,6000"]},
            "11": {"name": "Charge Power Rate", "value": 50, "validation_rules": ["between:0,100"]},
            "12": {"name": "Battery Discharge Power", "value": 3000, "validation_rules": ["between:0,6000"]},
            "13": {"name": "Discharge Power Rate", "value": 50, "validation_rules": ["between:0,100"]},
            "14": {"name": "Charge Up To %", "value": 80, "validation_rules": ["between:0,100"]},
            "15": {"name": "Inverter Max Output Active Power %", "value": 60, "validation_rules": ["between:0,100"]},
            "16": {"name": "Discharge Down To %", "value": 30, "validation_rules": ["between:4,100"]},
            "17": {"name": "Export SOC % Limit", "value": 30, "validation_rules": ["between:4,100"]},
            "18": {"name": "Enable Force Charge", "value": False, "validation_rules": ["boolean"]},
            "19": {"name": "Enable AC Charge", "value": False, "validation_rules": ["boolean"]},
            "20": _ems_time_register("AC Charge 3 End Time", "05:00"),
        }
        ge_cloud.settings = {"inv001": rates}
        if not await ge_cloud.enable_default_options("inv001", rates) or sorted(writes) != [("inv001", "11", 100), ("inv001", "13", 100), ("inv001", "14", 100), ("inv001", "15", 100)]:
            print("ERROR: only the rate, charge up to and max output percentages should be raised to 100% on a battery inverter under an EMS, got {}".format(writes))
            return 1
        writes.clear()
        ge_cloud.settings = {"inv001": leaf}

        # Even when GE Cloud flags it as exporting at full power in eco, its eco is held off, never turned on
        ge_cloud.full_power_discharge_eco = lambda device: True
        if ge_cloud.full_power_eco_keys("inv001"):
            print("ERROR: a battery inverter under an EMS should have no full power eco keys, got {}".format(ge_cloud.full_power_eco_keys("inv001")))
            return 1
        ge_cloud.inverter_control = True
        if await ge_cloud.ensure_full_power_eco("inv001") or writes:
            print("ERROR: eco should never be turned on for a battery inverter under an EMS, got {}".format(writes))
            return 1

        # Its eco is watched, so a failed read never writes a cached "on" back
        if "4" not in ge_cloud.ems_watched_slot_keys("inv001"):
            print("ERROR: a battery inverter's eco should be a watched key under an EMS")
            return 1

        # Nothing in apps.yaml names the EMS's own discharge slot 1, so it is watched too: the control read refreshes it
        # (not only the 7 day full read) for repair_ems_baseline, and a failed read never writes it back from the cache.
        # Its charge slot is a Predbat control, not a watched key.
        ge_cloud.settings["ems001"] = {
            "1": _ems_time_register("Charge Start Time Slot 1", "02:30"),
            "3": _ems_time_register("Discharge Start Time Slot 1", "00:00"),
            "4": _ems_time_register("Discharge End Time Slot 1", "23:59"),
        }
        if ge_cloud.ems_watched_slot_keys("ems001") != {"3", "4"} or not {"3", "4"} <= ge_cloud.control_register_keys("ems001"):
            print("ERROR: the EMS's discharge slot 1 should be watched and read with the control registers, got {} / {}".format(ge_cloud.ems_watched_slot_keys("ems001"), ge_cloud.control_register_keys("ems001")))
            return 1

        # Without an EMS nothing changes: the same device gets the defaults pass as before
        ge_cloud.ems_device = None
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": None, "gateway": None, "pv": []}
        await ge_cloud.enable_default_options("inv001", leaf)
        if not writes:
            print("ERROR: without an EMS the defaults pass should still run")
            return 1
        return 0

    return run_async(test())


def _gec_devices(battery=None, ems=None, gateway=None, pv=None, meters=None):
    """An async_get_devices() result for the device rediscovery tests"""
    battery = list(battery or [])
    meters = meters or {}
    return {"gateway": gateway, "ems": ems, "battery": battery, "battery_meters": {serial: list(meters.get(serial, [])) for serial in battery}, "pv": list(pv or []), "site_ids": {}}


def _make_rediscovery_ge_cloud(devices, evc_devices=None):
    """A MockGECloudDirect with its API calls stubbed, for driving run() through a device list change (#5294).

    Returns (ge_cloud, api, calls). Set api["devices"] or api["evc"] to change what the next device
    read returns; api["evc"] = None makes the EV charger read fail. calls records what run() did.
    """
    ge_cloud = MockGECloudDirect()
    ge_cloud.automatic = True
    api = {"devices": devices, "evc": evc_devices or []}
    calls = {"get_devices": 0, "status": [], "settings": [], "evc_polled": [], "automatic": [], "automatic_evc": 0, "defaults": [], "site": 0}

    async def benign(*args, **kwargs):
        return {}

    async def get_devices():
        calls["get_devices"] += 1
        return copy.deepcopy(api["devices"])

    async def get_evc_devices(previous=None):
        # The real call hands back previous when the API fails
        if api["evc"] is None:
            return previous if previous is not None else []
        return copy.deepcopy(api["evc"])

    async def get_status(device, previous):
        calls["status"].append(device)
        return {"device": device}

    async def get_settings(device, first, previous):
        calls["settings"].append(device)
        return {}

    async def get_evc_device(uuid, previous):
        calls["evc_polled"].append(uuid)
        return {"uuid": uuid, "serial_number": uuid + "-sn"}

    async def get_evc_sessions(uuid, previous):
        return []

    async def automatic_config(devices_dict):
        calls["automatic"].append(sorted(devices_dict["battery"]))

    async def automatic_config_evc():
        calls["automatic_evc"] += 1
        # As the real method records an accepted opt-in
        ge_cloud.evc_opted_in = True

    async def enable_defaults(device, settings):
        calls["defaults"].append(device)

    async def update_site(first):
        calls["site"] += 1

    ge_cloud.update_account = benign
    ge_cloud.update_site = update_site
    ge_cloud.async_get_devices = get_devices
    ge_cloud.async_get_evc_devices = get_evc_devices
    ge_cloud.async_get_inverter_status = get_status
    ge_cloud.publish_status = benign
    ge_cloud.async_get_inverter_meter = benign
    ge_cloud.publish_meter = benign
    ge_cloud.async_get_device_info = benign
    ge_cloud.publish_info = benign
    ge_cloud.publish_site_export_limit = benign
    ge_cloud.async_get_inverter_settings = get_settings
    ge_cloud.publish_registers = benign
    ge_cloud.async_get_evc_device = get_evc_device
    ge_cloud.async_get_evc_device_data = benign
    ge_cloud.async_get_evc_sessions = get_evc_sessions
    ge_cloud.publish_evc_data = benign
    ge_cloud.publish_evc_device = benign
    ge_cloud.async_automatic_config = automatic_config
    ge_cloud.async_automatic_config_evc = automatic_config_evc
    ge_cloud.enable_default_options = enable_defaults
    return ge_cloud, api, calls


def _reset_rediscovery_calls(calls):
    """Clear what run() recorded, so the next assertions only see the next cycle"""
    for key, value in calls.items():
        calls[key] = 0 if isinstance(value, int) else []


def _test_run_rediscovers_added_inverter(my_predbat):
    """An inverter added to the account after startup is picked up by the periodic device check, without a restart (#5294)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]))
        await ge_cloud.run(seconds=0, first=True)
        if ge_cloud.device_list != ["inv001"]:
            print("ERROR: startup should find inv001, got {}".format(ge_cloud.device_list))
            return 1

        api["devices"] = _gec_devices(battery=["inv001", "inv002"])

        # Between checks the device list is not re-read, the API is not asked every minute
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS - 60, first=False)
        if calls["get_devices"] or ge_cloud.device_list != ["inv001"]:
            print("ERROR: the device list should only be re-read every {}s, got {} reads, device_list {}".format(DEVICE_REFRESH_SECONDS, calls["get_devices"], ge_cloud.device_list))
            return 1

        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if ge_cloud.device_list != ["inv001", "inv002"]:
            print("ERROR: the new inverter should be added to device_list, got {}".format(ge_cloud.device_list))
            return 1
        if "inv002" not in calls["status"]:
            print("ERROR: the new inverter should be polled in the cycle that found it, got {}".format(calls["status"]))
            return 1
        if "inv002" not in calls["settings"]:
            print("ERROR: the new inverter's settings should be read in the cycle that found it, got {}".format(calls["settings"]))
            return 1
        if ge_cloud.pending_writes.get("inv002") != []:
            print("ERROR: the new inverter should get a pending_writes list, got {}".format(ge_cloud.pending_writes))
            return 1
        if calls["automatic"] != [["inv001", "inv002"]]:
            print("ERROR: automatic config should re-run once with both inverters, got {}".format(calls["automatic"]))
            return 1
        # The 24 hour pass already ran for inv001 at startup, so only the newcomer is set up
        if calls["defaults"] != ["inv002"]:
            print("ERROR: default options should be enabled for the new inverter only, got {}".format(calls["defaults"]))
            return 1
        if not any("inv002" in message for message in ge_cloud.log_messages if "added" in message):
            print("ERROR: the added inverter should be logged, got {}".format(ge_cloud.log_messages[-10:]))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovers_removed_inverter(my_predbat):
    """An inverter removed from the account stops being polled and its stale readings are dropped (#5294)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001", "inv002"]))
        await ge_cloud.run(seconds=0, first=True)
        if ge_cloud.device_list != ["inv001", "inv002"]:
            print("ERROR: startup should find both inverters, got {}".format(ge_cloud.device_list))
            return 1

        # State the component builds up for a device over its life
        ge_cloud.register_list["inv002"] = [{"id": 1}]
        ge_cloud.register_list["inv001"] = [{"id": 1}]
        ge_cloud.register_entity_map["number.predbat_gecloud_inv002_x"] = {"device": "inv002", "key": "1"}
        ge_cloud.register_entity_map["number.predbat_gecloud_inv001_x"] = {"device": "inv001", "key": "1"}
        ge_cloud.ems_slot_warned.add("inv002")

        api["devices"] = _gec_devices(battery=["inv001"])
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)

        if ge_cloud.device_list != ["inv001"]:
            print("ERROR: the removed inverter should leave device_list, got {}".format(ge_cloud.device_list))
            return 1
        if "inv002" in calls["status"] or "inv002" in calls["settings"]:
            print("ERROR: the removed inverter should not be polled, got status {} settings {}".format(calls["status"], calls["settings"]))
            return 1
        # Anything kept for it would be republished or acted on as if it were live
        for name in ("status", "meter", "info", "settings", "pending_writes", "register_list", "unconfirmed_settings"):
            if "inv002" in getattr(ge_cloud, name):
                print("ERROR: {} should no longer hold the removed inverter, got {}".format(name, list(getattr(ge_cloud, name).keys())))
                return 1
        if "inv001" not in ge_cloud.status or "inv001" not in ge_cloud.register_list:
            print("ERROR: the remaining inverter's state should be kept")
            return 1
        if [entity for entity, entry in ge_cloud.register_entity_map.items() if entry["device"] == "inv002"]:
            print("ERROR: register_entity_map should drop the removed inverter's entities, got {}".format(ge_cloud.register_entity_map))
            return 1
        if "number.predbat_gecloud_inv001_x" not in ge_cloud.register_entity_map:
            print("ERROR: register_entity_map should keep the remaining inverter's entities")
            return 1
        if "inv002" in ge_cloud.ems_slot_warned:
            print("ERROR: ems_slot_warned should drop the removed inverter")
            return 1
        if calls["automatic"] != [["inv001"]]:
            print("ERROR: automatic config should re-run once with the remaining inverter, got {}".format(calls["automatic"]))
            return 1
        if not any("inv002" in message for message in ge_cloud.log_messages if "removed" in message):
            print("ERROR: the removed inverter should be logged, got {}".format(ge_cloud.log_messages[-10:]))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_unchanged_or_failed(my_predbat):
    """An unchanged device list, or a failed read of it, leaves the devices and configuration alone (#5294)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]), evc_devices=[{"uuid": "evc-1", "alias": "Charger"}])
        ge_cloud.automatic_evc = True
        await ge_cloud.run(seconds=0, first=True)

        # Same devices, possibly in a different order from the API: nothing to do
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if calls["get_devices"] != 1:
            print("ERROR: the device list should be re-read on the check, got {} reads".format(calls["get_devices"]))
            return 1
        if calls["automatic"] or calls["automatic_evc"]:
            print("ERROR: an unchanged device list should not re-run automatic config, got {} / {}".format(calls["automatic"], calls["automatic_evc"]))
            return 1

        # A failed read comes back empty (async_get_devices) or as the previous list (async_get_evc_devices).
        # Dropping every device on an API blip would take the whole system off the plan.
        api["devices"] = _gec_devices()
        api["evc"] = None
        _reset_rediscovery_calls(calls)
        # Polls are made by the clock, which this mock holds still, so let this run poll as a later minute would
        ge_cloud.last_status_poll = None
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS * 2, first=False)
        if ge_cloud.device_list != ["inv001"] or ge_cloud.evc_device_list != ["evc-1"]:
            print("ERROR: a failed device read should keep the current devices, got {} / {}".format(ge_cloud.device_list, ge_cloud.evc_device_list))
            return 1
        if "inv001" not in calls["status"]:
            print("ERROR: the kept inverter should still be polled, got {}".format(calls["status"]))
            return 1
        if calls["automatic"] or calls["automatic_evc"]:
            print("ERROR: a failed device read should not re-run automatic config, got {} / {}".format(calls["automatic"], calls["automatic_evc"]))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_topology_change(my_predbat):
    """A Gateway or EMS appearing after startup changes which device is polled and controlled (#5294)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]))
        await ge_cloud.run(seconds=0, first=True)
        # polling_mode (every register every 10 minutes) is now only on with ge_cloud_poll_settings
        if ge_cloud.device_list != ["inv001"] or ge_cloud.gateway_device or ge_cloud.ems_device or ge_cloud.polling_mode:
            print("ERROR: startup should poll inv001 directly without the 10-minute sweep, got {} gateway {} ems {} polling {}".format(ge_cloud.device_list, ge_cloud.gateway_device, ge_cloud.ems_device, ge_cloud.polling_mode))
            return 1

        # A second inverter behind a Gateway: the Gateway becomes the only polled device
        api["devices"] = _gec_devices(battery=["inv001", "inv002"], gateway="gw001")
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if ge_cloud.device_list != ["gw001"] or ge_cloud.gateway_device != "gw001":
            print("ERROR: a Gateway with two batteries should become the polled device, got {} gateway {}".format(ge_cloud.device_list, ge_cloud.gateway_device))
            return 1
        if "inv001" in ge_cloud.status:
            print("ERROR: inv001 is no longer polled, so its readings should be dropped")
            return 1
        if calls["automatic"] != [["inv001", "inv002"]]:
            print("ERROR: automatic config should re-run for the Gateway plant, got {}".format(calls["automatic"]))
            return 1

        # A third battery behind the same Gateway leaves device_list as it was, but num_inverters moves
        api["devices"] = _gec_devices(battery=["inv001", "inv002", "inv003"], gateway="gw001")
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS * 2, first=False)
        if ge_cloud.device_list != ["gw001"]:
            print("ERROR: the Gateway should stay the only polled device, got {}".format(ge_cloud.device_list))
            return 1
        if calls["automatic"] != [["inv001", "inv002", "inv003"]]:
            print("ERROR: a new battery behind the Gateway should re-run automatic config, got {}".format(calls["automatic"]))
            return 1

        # An EMS takes over control and switches off polling on the inverters
        api["devices"] = _gec_devices(battery=["inv001", "inv002"], ems="ems001")
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS * 3, first=False)
        if ge_cloud.device_list != ["inv001", "inv002", "ems001"] or ge_cloud.ems_device != "ems001" or ge_cloud.gateway_device or ge_cloud.polling_mode:
            print("ERROR: an EMS should become the control device, got {} ems {} gateway {} polling {}".format(ge_cloud.device_list, ge_cloud.ems_device, ge_cloud.gateway_device, ge_cloud.polling_mode))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_reads_new_device_settings(my_predbat):
    """A device found by the periodic check has its settings read in that cycle even when the slow settings refresh is not due (#5294).

    Under an EMS the battery inverters are otherwise only re-read on the slow cadence, and the default
    options pass for the new device needs its settings.
    """

    async def test():
        # 1860s is off both the 2 and 10 minute cycles, so only the device change can make this cycle poll and read settings
        with patch("gecloud.DEVICE_REFRESH_SECONDS", 1860):
            ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"], ems="ems001"))
            await ge_cloud.run(seconds=0, first=True)

            api["devices"] = _gec_devices(battery=["inv001", "inv002"], ems="ems001")
            _reset_rediscovery_calls(calls)
            await ge_cloud.run(seconds=1860, first=False)

        # The EMS follows the same register rules as any device now, so only the device just found is read in full
        if sorted(calls["settings"]) != ["inv002"]:
            print("ERROR: only the new inverter should be read in full, got {}".format(calls["settings"]))
            return 1
        if "inv002" not in ge_cloud.settings:
            print("ERROR: the new inverter's settings should be held, got {}".format(list(ge_cloud.settings.keys())))
            return 1
        if calls["defaults"] != ["inv002"]:
            print("ERROR: default options should be enabled for the new inverter, got {}".format(calls["defaults"]))
            return 1
        if "inv002" not in calls["status"]:
            print("ERROR: the new inverter should be polled in the cycle that found it, got {}".format(calls["status"]))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovers_evc_devices(my_predbat):
    """An EV charger added or removed after startup is picked up by the periodic device check (#5294)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]), evc_devices=[{"uuid": "evc-1", "alias": "Charger"}])
        ge_cloud.automatic_evc = True
        await ge_cloud.run(seconds=0, first=True)

        api["evc"] = [{"uuid": "evc-1", "alias": "Charger"}, {"uuid": "evc-2", "alias": "Second"}]
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if ge_cloud.evc_device_list != ["evc-1", "evc-2"]:
            print("ERROR: the new charger should be added, got {}".format(ge_cloud.evc_device_list))
            return 1
        if "evc-2" not in calls["evc_polled"]:
            print("ERROR: the new charger should be polled in the cycle that found it, got {}".format(calls["evc_polled"]))
            return 1
        if calls["automatic_evc"] != 1:
            print("ERROR: EVC automatic config should re-run once, got {}".format(calls["automatic_evc"]))
            return 1

        ge_cloud.charger_control_state["evc-1"] = True
        api["evc"] = [{"uuid": "evc-2", "alias": "Second"}]
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS * 2, first=False)
        if ge_cloud.evc_device_list != ["evc-2"]:
            print("ERROR: the removed charger should leave evc_device_list, got {}".format(ge_cloud.evc_device_list))
            return 1
        if "evc-1" in calls["evc_polled"]:
            print("ERROR: the removed charger should not be polled, got {}".format(calls["evc_polled"]))
            return 1
        for name in ("evc_device", "evc_data", "evc_sessions", "charger_control_state"):
            if "evc-1" in getattr(ge_cloud, name):
                print("ERROR: {} should no longer hold the removed charger".format(name))
                return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_meter_change(my_predbat):
    """A CT/meter rewiring re-runs automatic config, as its shared-CT detection reads battery_meters (#5295 review)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001", "inv002"], meters={"inv001": [2075078], "inv002": [2021106]}))
        await ge_cloud.run(seconds=0, first=True)

        # The same meters reported in a different order is not a change
        api["devices"] = _gec_devices(battery=["inv002", "inv001"], meters={"inv002": [2021106], "inv001": [2075078]})
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if calls["automatic"]:
            print("ERROR: reordered meters should not re-run automatic config, got {}".format(calls["automatic"]))
            return 1

        # Both inverters now on the one CT: the serials are unchanged but the shared-CT outcome flips
        api["devices"] = _gec_devices(battery=["inv001", "inv002"], meters={"inv001": [2075078], "inv002": [2075078]})
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS * 2, first=False)
        if calls["automatic"] != [["inv001", "inv002"]]:
            print("ERROR: a meter change should re-run automatic config, got {}".format(calls["automatic"]))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_keeps_batteries_when_none_reported(my_predbat):
    """A read with no battery inverters left is not adopted: automatic config cannot wire a plant with no batteries (#5295 review)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001", "inv002"], pv=["pv001"]))
        await ge_cloud.run(seconds=0, first=True)

        api["devices"] = _gec_devices(pv=["pv001"])
        _reset_rediscovery_calls(calls)
        ge_cloud.log_messages.clear()
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if ge_cloud.device_list != ["inv001", "inv002", "pv001"]:
            print("ERROR: a read with no batteries should keep the current devices, got {}".format(ge_cloud.device_list))
            return 1
        if calls["automatic"]:
            print("ERROR: automatic config should not re-run, got {}".format(calls["automatic"]))
            return 1
        if not any("restart" in message.lower() for message in ge_cloud.log_messages if "Warn" in message):
            print("ERROR: the warning should tell the user to restart if the hardware really was removed, got {}".format(ge_cloud.log_messages))
            return 1

        # A site with only an EV charger has no inverters to keep, so the hourly check must not warn about them
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(), evc_devices=[{"uuid": "evc-1", "alias": "Charger"}])
        await ge_cloud.run(seconds=0, first=True)
        ge_cloud.log_messages.clear()
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if any("Warn" in message for message in ge_cloud.log_messages):
            print("ERROR: a charger-only site should not warn on the device check, got {}".format(ge_cloud.log_messages))
            return 1

        return 0

    return run_async(test())


def _test_run_rediscovery_read_only_defers_defaults(my_predbat):
    """A device found while read only has its default options set once read only ends, not dropped until the 24 hour pass (#5295 review)"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]))
        await ge_cloud.run(seconds=0, first=True)

        ge_cloud._read_only = True
        api["devices"] = _gec_devices(battery=["inv001", "inv002"])
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if calls["defaults"]:
            print("ERROR: nothing should be written while read only, got {}".format(calls["defaults"]))
            return 1

        ge_cloud._read_only = False
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS + 600, first=False)
        if calls["defaults"] != ["inv002"]:
            print("ERROR: the deferred defaults should run once read only ends, got {}".format(calls["defaults"]))
            return 1

        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS + 1200, first=False)
        if calls["defaults"]:
            print("ERROR: the deferred defaults should only run once, got {}".format(calls["defaults"]))
            return 1

        return 0

    return run_async(test())


def _test_apply_devices_ems_change_rearms_slot_warning(my_predbat):
    """A different EMS is a new episode, so a standing slot override is reported again; the same EMS keeps the once-per-episode state (#5295 review)"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.apply_devices(_gec_devices(battery=["inv001"], ems="ems001"), [])
    ge_cloud.ems_slot_warned.add("inv001")

    ge_cloud.apply_devices(_gec_devices(battery=["inv001", "inv002"], ems="ems001"), [])
    if "inv001" not in ge_cloud.ems_slot_warned:
        print("ERROR: the same EMS should keep the warned state")
        return 1

    ge_cloud.apply_devices(_gec_devices(battery=["inv001", "inv002"], ems="ems002"), [])
    if ge_cloud.ems_slot_warned:
        print("ERROR: a new EMS should clear the warned state, got {}".format(ge_cloud.ems_slot_warned))
        return 1

    return 0


def _test_apply_devices_drops_unpolled_state(my_predbat):
    """State for a device that is not polled is dropped even if it never was polled, e.g. settings restored from the storage cache (#5295 review)"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.settings = {"inv001": {}, "gone999": {}}
    ge_cloud.status = {"gone999": {}}
    ge_cloud.apply_devices(_gec_devices(battery=["inv001"]), [])
    if "gone999" in ge_cloud.settings or "gone999" in ge_cloud.status:
        print("ERROR: state for a device that is not polled should be dropped, got settings {} status {}".format(list(ge_cloud.settings), list(ge_cloud.status)))
        return 1
    if "inv001" not in ge_cloud.settings:
        print("ERROR: the polled device's settings should be kept")
        return 1
    return 0


def _test_settings_cache_drops_departed_devices(my_predbat):
    """Settings restored from the storage cache only keep the devices found at startup, so departed hardware is not saved back forever (#5295 review)"""

    async def test():
        storage = _make_async_storage_mock()
        await storage.save("gecloud", "settings", {"inv001": {"sid-1": {"name": "Battery Reserve", "value": 4}}, "gone999": {"sid-1": {"name": "Battery Reserve", "value": 4}}})
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]))
        ge_cloud._mock_storage = storage
        await ge_cloud.run(seconds=0, first=True)
        if not ge_cloud.settings_from_cache:
            print("ERROR: the fresh cache should be used")
            return 1
        if "gone999" in ge_cloud.settings or "inv001" not in ge_cloud.settings:
            print("ERROR: the cache should keep only the devices found at startup, got {}".format(list(ge_cloud.settings)))
            return 1
        return 0

    return run_async(test())


def _test_automatic_config_full_power_discharge_eco(my_predbat):
    """An inverter GE Cloud flags as exporting at full power in eco mode gets no inverter_mode, so Predbat never turns eco off to export"""

    async def test():
        devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
        ge = MockGECloudDirect()
        eco = {"name": "Enable Eco Mode", "value": True, "validation_rules": ["boolean"]}
        ge.settings = {"battery001": {"1": dict(eco)}, "battery002": {"1": dict(eco)}}
        ge.info = {"battery001": {"flags": ["full-power-discharge-in-eco-mode"]}, "battery002": {"flags": []}}
        await ge.async_automatic_config(devices)
        _assert_no_binding_written(ge)
        bound = _legacy_args(ge, devices)
        if bound.get("inverter_mode") != [None, "switch.predbat_gecloud_battery002_enable_eco_mode"]:
            print("ERROR: the flagged inverter should have no inverter_mode and the other its eco switch, got {}".format(bound.get("inverter_mode")))
            return 1
        return 0

    return run_async(test())


def _test_default_options_restore_full_power_eco(my_predbat):
    """The default options pass turns eco back on for an inverter that exports at full power in eco mode, and leaves others alone"""

    async def test():
        failed = 0
        for flags, expect_write in ((["full-power-discharge-in-eco-mode"], True), ([], False)):
            ge = MockGECloudDirect()
            registers = {"1": {"name": "Enable Eco Mode", "value": False, "validation_rules": ["boolean"]}}
            ge.settings = {"inv001": registers}
            ge.info = {"inv001": {"flags": flags}}
            writes = []

            async def mock_write(serial, setting_id, value):
                writes.append((serial, setting_id, value))
                return {"value": value}

            async def mock_publish(*args, **kwargs):
                pass

            ge.async_write_inverter_setting = mock_write
            ge.publish_registers = mock_publish
            await ge.enable_default_options("inv001", registers)
            if (writes == [("inv001", "1", True)]) != expect_write or (not expect_write and writes):
                print("ERROR: flags {} should {}write eco on, got {}".format(flags, "" if expect_write else "not ", writes))
                failed = 1
        return failed

    return run_async(test())


def _test_automatic_config_leaves_ge_cloud_data_across_ems(my_predbat):
    """An EMS arriving, staying and leaving never changes the user's ge_cloud_data: GE Cloud Data declines behind the EMS itself (_test_cloud_data_ems_comes_and_goes)"""

    async def test():
        for before in (True, None):
            ge = MockGECloudDirect()
            ge.config_args = {} if before is None else {"ge_cloud_data": before}
            ge.settings = {"battery001": {}, "battery002": {}}

            await ge.async_automatic_config({"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}})
            if ge.config_args.get("ge_cloud_data") != before:
                print("ERROR: an EMS should leave ge_cloud_data at the user's {}, got {}".format(before, ge.config_args.get("ge_cloud_data")))
                return 1

            # Re-running with the EMS still there, then with it gone, leaves it alone too
            await ge.async_automatic_config({"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}})

            await ge.async_automatic_config({"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}})
            if ge.config_args.get("ge_cloud_data") != before:
                print("ERROR: with the EMS gone ge_cloud_data should still be the user's {}, got {}".format(before, ge.config_args.get("ge_cloud_data")))
                return 1
            if "ge_cloud_data" in ge.set_arg_names or "ge_cloud_serial" in ge.set_arg_names:
                print("ERROR: GE Cloud wrote {}".format(ge.set_arg_names))
                return 1
            _assert_no_binding_written(ge)

        # A plant that never had an EMS leaves the setting alone
        ge = MockGECloudDirect()
        ge.config_args = {"ge_cloud_data": True}
        ge.settings = {"battery001": {}}
        await ge.async_automatic_config({"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}})
        if ge.config_args.get("ge_cloud_data") is not True:
            print("ERROR: a plant without an EMS should not touch ge_cloud_data, got {}".format(ge.config_args.get("ge_cloud_data")))
            return 1
        _assert_no_binding_written(ge)

        return 0

    return run_async(test())


def _test_inverter_settings_refetch_after_failed_register_list(my_predbat):
    """A failed register list fetch is retried on the next settings read rather than breaking every later read for that device (#5295 review)"""

    async def test():
        ge_cloud = MockGECloudDirect()
        responses = [None, [{"id": 5, "name": "Restart Inverter", "validation_rules": ["writeonly"], "validation": ""}]]
        fetches = []

        async def mock_retry(endpoint, serial=None, *args, **kwargs):
            fetches.append(endpoint)
            return responses.pop(0)

        ge_cloud.async_get_inverter_data_retry = mock_retry

        previous = {"1": {"name": "Battery Reserve", "value": 4}}
        results = await ge_cloud.async_get_inverter_settings("inv001", previous=previous)
        if results != previous:
            print("ERROR: a failed register list fetch should return the previous settings, got {}".format(results))
            return 1

        results = await ge_cloud.async_get_inverter_settings("inv001", previous=previous)
        if len(fetches) != 2:
            print("ERROR: the register list should be fetched again after a failure, got {} fetches".format(len(fetches)))
            return 1
        if 5 not in results:
            print("ERROR: the retried register list should be read, got {}".format(results))
            return 1

        return 0

    return run_async(test())


def _test_async_get_inverter_status(my_predbat):
    """Test getting inverter status"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_status = {"power": 1500, "soc": 75, "temperature": 25}

        async def mock_retry(*args, **kwargs):
            return mock_status

        ge_cloud.async_get_inverter_data_retry = mock_retry

        result = await ge_cloud.async_get_inverter_status("test123")

        if result != mock_status:
            print("ERROR: Expected status dict, got {}".format(result))
            return 1

        # Test fallback to previous on failure
        async def mock_retry_fail(*args, **kwargs):
            return None

        ge_cloud.async_get_inverter_data_retry = mock_retry_fail
        result2 = await ge_cloud.async_get_inverter_status("test123", previous={"old": "data"})

        if result2 != {"old": "data"}:
            print("ERROR: Expected fallback to previous, got {}".format(result2))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_meter(my_predbat):
    """Test getting inverter meter data"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_meter = {"today": {"solar": 15.5, "grid": {"import": 5.2, "export": 10.3}}}

        async def mock_retry(*args, **kwargs):
            return mock_meter

        ge_cloud.async_get_inverter_data_retry = mock_retry

        result = await ge_cloud.async_get_inverter_meter("test123")

        if result != mock_meter:
            print("ERROR: Expected meter dict, got {}".format(result))
            return 1
        return 0

    return run_async(test())


def _test_inverter_status_null_leaves_retained(my_predbat):
    """Test null leaves in a Gateway status response retain the previous good reading"""

    async def test():
        ge_cloud = MockGECloudDirect()

        previous = {
            "time": "2026-08-22T18:21:41Z",
            "status": "Normal",
            "solar": {"power": 1310, "arrays": [{"array": 1, "voltage": 251.7, "current": 0.3, "power": 77}]},
            "grid": {"voltage": 237.1, "current": 4.2, "power": 151, "frequency": 50.05},
            "battery": {"percent": 41, "power": 902, "temperature": 12},
            "inverter": {"temperature": 27.2, "power": 1029, "output_voltage": 237.8, "output_frequency": 50.06},
            "consumption": 878,
        }

        # Gateway systems intermittently return HTTP 200 with every leaf explicitly null
        null_payload = {
            "time": "2026-08-22T18:26:41Z",
            "status": "Unknown",
            "solar": {"power": None, "arrays": []},
            "grid": {"voltage": None, "current": None, "power": None, "frequency": None},
            "battery": {"percent": None, "power": None, "temperature": None},
            "inverter": {"temperature": None, "power": None, "output_voltage": None, "output_frequency": None},
            "consumption": None,
        }

        async def mock_retry(*args, **kwargs):
            return null_payload

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_status("test123", previous=previous)

        # The fresh timestamp and status must come through
        if result.get("time") != "2026-08-22T18:26:41Z":
            print("ERROR: Expected fresh time to be kept, got {}".format(result.get("time")))
            return 1
        if result.get("status") != "Unknown":
            print("ERROR: Expected fresh status to be kept, got {}".format(result.get("status")))
            return 1

        # Every null leaf must fall back to the previous good reading, not None and not 0
        checks = [
            (["battery", "percent"], 41),
            (["battery", "power"], 902),
            (["battery", "temperature"], 12),
            (["grid", "power"], 151),
            (["grid", "voltage"], 237.1),
            (["grid", "frequency"], 50.05),
            (["solar", "power"], 1310),
            (["inverter", "power"], 1029),
            (["inverter", "temperature"], 27.2),
            (["consumption"], 878),
        ]
        for path, expected in checks:
            value = result
            for part in path:
                value = value.get(part) if isinstance(value, dict) else None
            if value != expected:
                print("ERROR: Expected {} to retain {}, got {}".format("/".join(path), expected, value))
                return 1

        # The previous dict must not be mutated in place
        if previous["battery"]["percent"] != 41 or previous["status"] != "Normal":
            print("ERROR: Previous status was mutated: {}".format(previous))
            return 1

        # A subsequent good poll must take the fresh values again
        good_payload = {
            "time": "2026-08-22T18:31:41Z",
            "status": "Normal",
            "battery": {"percent": 45, "power": 0, "temperature": 13},
            "grid": {"power": -200, "voltage": 238.0, "current": 1.0, "frequency": 50.01},
            "solar": {"power": 0, "arrays": []},
            "inverter": {"temperature": 26.0, "power": 100, "output_voltage": 238.0, "output_frequency": 50.01},
            "consumption": 300,
        }

        async def mock_retry_good(*args, **kwargs):
            return good_payload

        ge_cloud.async_get_inverter_data_retry = mock_retry_good
        result2 = await ge_cloud.async_get_inverter_status("test123", previous=result)

        # Zero is a legitimate reading and must not be treated as missing
        if result2["battery"]["power"] != 0 or result2["solar"]["power"] != 0:
            print("ERROR: Expected zero readings to be kept, got {}".format(result2))
            return 1
        if result2["battery"]["percent"] != 45:
            print("ERROR: Expected fresh percent 45, got {}".format(result2["battery"]["percent"]))
            return 1

        return 0

    return run_async(test())


def _test_inverter_status_null_leaves_first_poll(my_predbat):
    """Test null leaves with no previous reading stay None rather than becoming a fabricated zero"""

    async def test():
        ge_cloud = MockGECloudDirect()

        null_payload = {
            "time": "2026-08-22T18:26:41Z",
            "status": "Unknown",
            "grid": {"voltage": 242.3, "current": 0.7, "power": 0, "frequency": None},
            "battery": {"percent": None, "power": None, "temperature": None},
            "consumption": None,
        }

        async def mock_retry(*args, **kwargs):
            return null_payload

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_status("test123", previous={})

        # A field that has never had a reading must still report "no value". Dropping the key would
        # let the .get(field, 0) defaults in publish_status invent a reading that never happened.
        for section, field in [("grid", "frequency"), ("battery", "percent"), ("battery", "power"), ("battery", "temperature")]:
            if field not in result.get(section, {}):
                print("ERROR: Expected {}/{} to be kept as None, but the key was dropped".format(section, field))
                return 1
            if result[section][field] is not None:
                print("ERROR: Expected {}/{} to be None, got {}".format(section, field, result[section][field]))
                return 1

        if "consumption" not in result or result["consumption"] is not None:
            print("ERROR: Expected consumption to be kept as None, got {}".format(result.get("consumption", "<missing>")))
            return 1

        # Readings that did arrive must be unaffected, including a legitimate zero
        if result["grid"]["power"] != 0 or result["grid"]["voltage"] != 242.3:
            print("ERROR: Expected good grid readings to be kept, got {}".format(result["grid"]))
            return 1

        # Once a good value arrives it is retained through a later null
        good = {"grid": {"frequency": 50.01}, "battery": {"percent": 41}}

        async def mock_retry_good(*args, **kwargs):
            return good

        ge_cloud.async_get_inverter_data_retry = mock_retry_good
        result = await ge_cloud.async_get_inverter_status("test123", previous=result)

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_status("test123", previous=result)

        if result["grid"]["frequency"] != 50.01 or result["battery"]["percent"] != 41:
            print("ERROR: Expected previously good values to be retained, got {}".format(result))
            return 1

        return 0

    return run_async(test())


def _test_inverter_meter_null_leaves_retained(my_predbat):
    """Test null leaves in a meter response retain the previous good totals"""

    async def test():
        ge_cloud = MockGECloudDirect()

        previous = {
            "time": "2026-08-22T18:21:41Z",
            "today": {"solar": 15.5, "grid": {"import": 5.2, "export": 10.3}, "battery": {"charge": 8.0, "discharge": 6.5}, "consumption": 12.7},
            "total": {"solar": 6539.5, "grid": {"import": 19508.4, "export": 3230.3}, "battery": {"charge": 7290.95, "discharge": 7290.95}, "consumption": 21566.6},
        }

        null_payload = {
            "time": "2026-08-22T18:26:41Z",
            "today": {"solar": None, "grid": {"import": None, "export": None}, "battery": {"charge": None, "discharge": None}, "consumption": None},
            "total": None,
        }

        async def mock_retry(*args, **kwargs):
            return null_payload

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_meter("test123", previous=previous)

        if result["today"]["solar"] != 15.5:
            print("ERROR: Expected today solar to retain 15.5, got {}".format(result["today"]["solar"]))
            return 1
        if result["today"]["grid"]["import"] != 5.2:
            print("ERROR: Expected today grid import to retain 5.2, got {}".format(result["today"]["grid"]["import"]))
            return 1
        if result["today"]["consumption"] != 12.7:
            print("ERROR: Expected today consumption to retain 12.7, got {}".format(result["today"]["consumption"]))
            return 1
        if result["total"]["solar"] != 6539.5:
            print("ERROR: Expected total solar to retain 6539.5, got {}".format(result["total"]))
            return 1
        if result.get("time") != "2026-08-22T18:26:41Z":
            print("ERROR: Expected fresh meter time, got {}".format(result.get("time")))
            return 1

        return 0

    return run_async(test())


def _test_inverter_meter_null_section_first_poll(my_predbat):
    """Test a null today/total section with no previous data is dropped rather than crashing publish"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.config_args["prefix"] = "predbat"

        # today/total are objects rather than readings - a null section left in place would leave
        # publish_meter iterating None
        null_payload = {"time": "2026-08-22T18:26:41Z", "today": {"solar": 15.5, "grid": {"import": 5.2, "export": 10.3}}, "total": None}

        async def mock_retry(*args, **kwargs):
            return null_payload

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_meter("test123", previous={})

        if "total" in result:
            print("ERROR: Expected unusable total section to be dropped, got {}".format(result.get("total")))
            return 1

        # Publishing must not raise and the usable section must still come through
        await ge_cloud.publish_meter("test123", result)

        if ge_cloud.dashboard_items.get("sensor.predbat_gecloud_test123_solar_today", {}).get("state") != 15.5:
            print("ERROR: Expected solar_today 15.5 to publish, got {}".format(ge_cloud.dashboard_items.get("sensor.predbat_gecloud_test123_solar_today")))
            return 1

        # Once a good total arrives it is retained through a later null section
        good = {"time": "2026-08-22T18:31:41Z", "today": {"solar": 16.0}, "total": {"solar": 6539.5}}

        async def mock_retry_good(*args, **kwargs):
            return good

        ge_cloud.async_get_inverter_data_retry = mock_retry_good
        result = await ge_cloud.async_get_inverter_meter("test123", previous=result)

        ge_cloud.async_get_inverter_data_retry = mock_retry
        result = await ge_cloud.async_get_inverter_meter("test123", previous=result)

        if result.get("total", {}).get("solar") != 6539.5:
            print("ERROR: Expected previous total to be retained, got {}".format(result.get("total")))
            return 1

        return 0

    return run_async(test())


def _test_async_get_device_info(my_predbat):
    """Test getting device info"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_devices = [{"inverter": {"serial": "test123", "info": {"battery": {"nominal_capacity": 52}, "max_charge_rate": 6000}}}]

        async def mock_retry(*args, **kwargs):
            return mock_devices

        ge_cloud.async_get_inverter_data_retry = mock_retry

        result = await ge_cloud.async_get_device_info("test123")

        # Result should be the inverter dict with serial and info
        if "info" not in result or "battery" not in result["info"] or result["info"]["battery"]["nominal_capacity"] != 52:
            print("ERROR: Expected device info with battery data, got {}".format(result))
            return 1
        if result["serial"] != "test123":
            print("ERROR: Expected serial test123, got {}".format(result.get("serial")))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_settings_success(my_predbat):
    """Test getting inverter settings with parallel fetch"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Mock register list
        ge_cloud.register_list["test123"] = [
            {"id": 1, "name": "battery_soc", "validation": {}, "validation_rules": {}},
            {"id": 2, "name": "charge_power", "validation": {}, "validation_rules": {}},
        ]

        # Mock read setting responses
        read_count = [0]

        async def mock_read_setting(serial, setting_id):
            read_count[0] += 1
            if setting_id == 1:
                return {"value": "75"}
            elif setting_id == 2:
                return {"value": "3000"}
            return None

        ge_cloud.async_read_inverter_setting = mock_read_setting

        # async_get_inverter_settings paces itself with a 0.2s sleep per setting so a large
        # register list does not burst the GE Cloud rate limit. The reads here are local mocks
        # with no rate limit to respect, so the pacing is skipped - as the retry/backoff tests
        # in this file already do.
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            result = await ge_cloud.async_get_inverter_settings("test123")

        # Result structure: {sid: {"name": ..., "value": ..., "validation_rules": ..., "validation": ...}}
        if 1 not in result or result[1]["value"] != "75":
            print("ERROR: Expected setting 1 value='75', got {}".format(result.get(1)))
            return 1
        if 2 not in result or result[2]["value"] != "3000":
            print("ERROR: Expected setting 2 value='3000', got {}".format(result.get(2)))
            return 1
        if read_count[0] != 2:
            print("ERROR: Expected 2 read calls, got {}".format(read_count[0]))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_settings_partial_failure(my_predbat):
    """Test getting inverter settings with some failures"""

    async def test():
        ge_cloud = MockGECloudDirect()

        ge_cloud.register_list["test123"] = [
            {"id": 1, "name": "battery_soc", "validation": {}, "validation_rules": {}},
            {"id": 2, "name": "charge_power", "validation": {}, "validation_rules": {}},
        ]

        async def mock_read_setting(serial, setting_id):
            if setting_id == 1:
                return {"value": "75"}
            return None  # Fail setting 2

        ge_cloud.async_read_inverter_setting = mock_read_setting

        # Provide previous data - previous dict structure matches result structure
        previous = {2: {"name": "charge_power", "value": "2500", "validation": {}, "validation_rules": {}}}
        # Local mocks, so skip the rate-limit pacing - see the success case above.
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            result = await ge_cloud.async_get_inverter_settings("test123", previous=previous)

        if result[1]["value"] != "75":
            print("ERROR: Expected setting 1 value='75', got {}".format(result.get(1)))
            return 1
        if result[2]["value"] != "2500":
            print("ERROR: Expected setting 2 value='2500' (from previous), got {}".format(result.get(2)))
            return 1
        return 0

    return run_async(test())


# =============================================================================
# Write Operation Tests
# =============================================================================


def _test_async_read_inverter_setting_success(my_predbat):
    """Test reading inverter setting successfully"""

    async def test():
        ge_cloud = MockGECloudDirect()

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            mock_response = {"value": "100"}

            async def mock_get_data(*args, **kwargs):
                return mock_response

            ge_cloud.async_get_inverter_data = mock_get_data

            result = await ge_cloud.async_read_inverter_setting("test123", 77)

            if result != mock_response:
                print("ERROR: Expected response dict, got {}".format(result))
                return 1
            return 0

    return run_async(test())


def _test_async_read_inverter_setting_error_codes(my_predbat):
    """Test error code handling in read inverter setting

    async_get_inverter_data unwraps the outer "data" envelope, so the handler sees the result
    body directly. GivEnergy documents -3/-4/-7 as never succeeding on a repeat attempt, so
    those must give up on the first response while -1/-2/-5/-6 keep the full retry budget.
    """

    async def test():
        for code in [-3, -4, -7]:
            ge_cloud = MockGECloudDirect()
            call_count = [0]

            async def mock_get_data_fatal(*args, **kwargs):
                call_count[0] += 1
                raise GECloudTerminalError(code, "Inverter Locked", "inverter_locked")

            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
                ge_cloud.async_get_inverter_data = mock_get_data_fatal

                result = await ge_cloud.async_read_inverter_setting("test123", 77)

                if result is not None:
                    print("ERROR: Expected None for fatal code {}, got {}".format(code, result))
                    return 1
                if call_count[0] != 1:
                    print("ERROR: Expected code {} to give up after 1 attempt, got {}".format(code, call_count[0]))
                    return 1
                if mock_sleep.call_count != 0:
                    print("ERROR: Expected no backoff for terminal code {}, slept {} times".format(code, mock_sleep.call_count))
                    return 1

        # A retryable code still uses the whole retry budget
        ge_cloud = MockGECloudDirect()
        retry_count = [0]

        async def mock_get_data_retryable(*args, **kwargs):
            retry_count[0] += 1
            return {"value": -5, "success": False, "message": "There was a server error"}

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_get_inverter_data = mock_get_data_retryable

            result = await ge_cloud.async_read_inverter_setting("test123", 77)

            if result is not None:
                print("ERROR: Expected None for retryable code -5, got {}".format(result))
                return 1
            if retry_count[0] != 10:
                print("ERROR: Expected 10 attempts for retryable code -5, got {}".format(retry_count[0]))
                return 1

        return 0

    return run_async(test())


def _test_async_write_inverter_setting_success(my_predbat):
    """Test writing inverter setting successfully"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.pending_writes["test123"] = []  # Initialise pending writes for serial

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):

            async def mock_get_data(*args, **kwargs):
                # Include a valid value (not an error code) so the write succeeds
                return {"success": True, "value": 100}

            ge_cloud.async_get_inverter_data = mock_get_data

            result = await ge_cloud.async_write_inverter_setting("test123", 77, "100")

            if result != {"success": True, "value": 100}:
                print("ERROR: Expected success response, got {}".format(result))
                return 1

            # Check pending_writes was updated
            if "test123" not in ge_cloud.pending_writes:
                print("ERROR: Expected pending_writes to be updated")
                return 1
            if len(ge_cloud.pending_writes["test123"]) == 0:
                print("ERROR: Expected entry in pending_writes")
                return 1
            if ge_cloud.pending_writes["test123"][0]["setting_id"] != 77:
                print("ERROR: Expected setting_id 77, got {}".format(ge_cloud.pending_writes["test123"][0].get("setting_id")))
                return 1
            if ge_cloud.pending_writes["test123"][0]["value"] != 100:
                print("ERROR: Expected value 100, got {}".format(ge_cloud.pending_writes["test123"][0].get("value")))
                return 1

        # Test that a response with an error value code (-1) causes a retry and ultimately fails
        ge_cloud2 = MockGECloudDirect()
        ge_cloud2.pending_writes["test123"] = []

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            call_count = [0]

            async def mock_get_data_timeout(*args, **kwargs):
                call_count[0] += 1
                return {"success": True, "value": -1}  # Inverter timeout code

            ge_cloud2.async_get_inverter_data = mock_get_data_timeout

            result2 = await ge_cloud2.async_write_inverter_setting("test123", 77, "100")

            if result2 is not None:
                print("ERROR: Expected None when value is error code, got {}".format(result2))
                return 1

            # A device timeout keeps its retries, but only DEVICE_TIMEOUT_ATTEMPTS of them
            if call_count[0] != DEVICE_TIMEOUT_ATTEMPTS:
                print("ERROR: Expected {} attempts for a device timeout, got {}".format(DEVICE_TIMEOUT_ATTEMPTS, call_count[0]))
                return 1

            return 0

    return run_async(test())


def _test_async_write_inverter_setting_failure(my_predbat):
    """Test writing inverter setting failure

    Note: Potential bug found in gecloud.py lines 938-939:
    When response has no 'success' key, data is not set to None, so function returns
    the error response instead of None and doesn't retry. Should missing 'success' key
    trigger retries like {"success": False} does?
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.pending_writes["test123"] = []  # Initialise pending writes for serial

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            call_count = [0]

            async def mock_get_data(*args, **kwargs):
                call_count[0] += 1
                return {"success": False}  # Return explicit failure to trigger retry

            ge_cloud.async_get_inverter_data = mock_get_data

            result = await ge_cloud.async_write_inverter_setting("test123", 77, "100")

            if result is not None:
                print("ERROR: Expected None after all retries, got {}".format(result))
                return 1

            # Should have retried 10 times
            if call_count[0] != 10:
                print("ERROR: Expected 10 retry attempts, got {}".format(call_count[0]))
                return 1

            return 0

    return run_async(test())


def _test_async_get_inverter_data_inverter_locked(my_predbat):
    """A 200 response carrying success:false must be counted as a failure, not a success

    GivEnergy answers a write to a locked inverter with HTTP 200 and a body of
    {"value": -7, "success": false, "message": "Inverter Locked"}. Taking the 200 at face
    value refreshed the component health timestamp and recorded a successful API call for a
    write that never reached the inverter (issue #4896).
    """

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"value": -7, "success": False, "message": "Inverter Locked"}})
        mock_session = create_aiohttp_mock_session(mock_response)

        recorded = []

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                with patch("gecloud.record_api_call", side_effect=lambda *args, **kwargs: recorded.append(args)):
                    mock_session_class.return_value = mock_session

                    try:
                        result = await ge_cloud.async_get_inverter_data(GE_API_INVERTER_WRITE_SETTING, "test123", 72, post=True, datain={"value": "10"})
                        print("ERROR: Expected GECloudTerminalError for a locked inverter, got {}".format(result))
                        return 1
                    except GECloudTerminalError as exc:
                        if exc.code != -7:
                            print("ERROR: Expected code -7, got {}".format(exc.code))
                            return 1
                        if exc.reason != "inverter_locked":
                            print("ERROR: Expected reason 'inverter_locked', got {}".format(exc.reason))
                            return 1
                        if "Inverter Locked" not in str(exc):
                            print("ERROR: Expected the GivEnergy message in the exception, got {}".format(exc))
                            return 1

        if ge_cloud.last_success_timestamp is not None:
            print("ERROR: Expected last_success_timestamp to stay unset for a rejected write")
            return 1
        if ge_cloud.failures_total != 1:
            print("ERROR: Expected failures_total=1, got {}".format(ge_cloud.failures_total))
            return 1
        if recorded != [("givenergy", False, "inverter_locked")]:
            print("ERROR: Expected the failure recorded as inverter_locked, got {}".format(recorded))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_retryable_body_failure(my_predbat):
    """A retryable success:false body returns None so the caller's retry loop still runs"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"value": -5, "success": False, "message": "There was a server error"}})
        mock_session = create_aiohttp_mock_session(mock_response)

        recorded = []

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                with patch("gecloud.record_api_call", side_effect=lambda *args, **kwargs: recorded.append(args)):
                    mock_session_class.return_value = mock_session

                    result = await ge_cloud.async_get_inverter_data(GE_API_INVERTER_WRITE_SETTING, "test123", 72, post=True, datain={"value": "10"})

        if result != {"value": -5, "success": False, "message": "There was a server error"}:
            print("ERROR: Expected the body returned so the caller can retry on the code, got {}".format(result))
            return 1
        if ge_cloud.last_success_timestamp is not None:
            print("ERROR: Expected last_success_timestamp to stay unset for a failed call")
            return 1
        if recorded != [("givenergy", False, "server_error")]:
            print("ERROR: Expected the failure recorded as server_error, got {}".format(recorded))
            return 1
        return 0

    return run_async(test())


def _test_async_write_inverter_setting_locked(my_predbat):
    """A terminal failure aborts the write on the first response instead of retrying 10 times"""

    async def test():
        for code in [-3, -4, -7]:
            ge_cloud = MockGECloudDirect()
            ge_cloud.pending_writes["test123"] = []
            call_count = [0]

            async def mock_get_data(*args, **kwargs):
                call_count[0] += 1
                raise GECloudTerminalError(code, "Inverter Locked", "inverter_locked")

            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
                ge_cloud.async_get_inverter_data = mock_get_data

                result = await ge_cloud.async_write_inverter_setting("test123", 72, "10")

                if result is not None:
                    print("ERROR: Expected None for a rejected write, got {}".format(result))
                    return 1
                if call_count[0] != 1:
                    print("ERROR: Expected code {} to abort the write after 1 attempt, got {}".format(code, call_count[0]))
                    return 1
                if mock_sleep.call_count != 0:
                    print("ERROR: Expected no retry backoff for code {}, slept {} times".format(code, mock_sleep.call_count))
                    return 1

            if ge_cloud.pending_writes["test123"]:
                print("ERROR: Expected no pending write to be recorded for a rejected write")
                return 1
            if not any("Inverter Locked" in message and str(code) in message for message in ge_cloud.log_messages):
                print("ERROR: Expected the GivEnergy message and code {} to be logged, got {}".format(code, ge_cloud.log_messages))
                return 1
        return 0

    return run_async(test())


def _test_device_hold_on_device_level_codes(my_predbat):
    """
    Offline (-2), no response (-6) and locked (-7) hold off the device's setting reads and writes.

    A retry seconds later almost never clears these, so each costs one call, not RETRIES of them; while
    the hold lasts, reads and writes to that device fail without a call and other devices are unaffected.
    """

    async def test():
        for code in [-2, -6, -7]:
            for op in ["read", "write"]:
                ge_cloud = MockGECloudDirect()
                ge_cloud.pending_writes["inv1"] = []
                ge_cloud.pending_writes["inv2"] = []
                calls = []

                async def mock_get_data(endpoint, serial, setting_id, *args, **kwargs):
                    calls.append(serial)
                    if serial == "inv2":
                        return {"value": 50}
                    if code == -7:
                        raise GECloudTerminalError(-7, "Inverter Locked", "inverter_locked")
                    return {"value": code, "success": False, "message": "device problem"}

                ge_cloud.async_get_inverter_data = mock_get_data
                action = ge_cloud.async_read_inverter_setting if op == "read" else (lambda serial, sid: ge_cloud.async_write_inverter_setting(serial, sid, "10"))

                with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                    result = await action("inv1", 77)
                    if result is not None:
                        print("ERROR: code {} {}: expected None, got {}".format(code, op, result))
                        return 1
                    if len(calls) != 1:
                        print("ERROR: code {} {}: expected 1 call, not a retry burst, got {}".format(code, op, len(calls)))
                        return 1
                    hold = ge_cloud.device_hold.get("inv1")
                    if not hold or hold["seconds"] != DEVICE_HOLD_INITIAL_SECONDS or hold["code"] != code:
                        print("ERROR: code {} {}: expected a {}s hold, got {}".format(code, op, DEVICE_HOLD_INITIAL_SECONDS, hold))
                        return 1

                    # Held: no calls for this device, whether read or write
                    await ge_cloud.async_read_inverter_setting("inv1", 78)
                    await ge_cloud.async_write_inverter_setting("inv1", 78, "1")
                    if len(calls) != 1:
                        print("ERROR: code {} {}: expected no calls while held, got {}".format(code, op, calls))
                        return 1

                    # Another device is not held
                    result = await ge_cloud.async_read_inverter_setting("inv2", 77)
                    if result != {"value": 50} or calls[-1] != "inv2":
                        print("ERROR: code {} {}: expected another device to be read normally, got {}".format(code, op, result))
                        return 1
        return 0

    return run_async(test())


def _test_device_hold_probe_escalates_and_clears(my_predbat):
    """The first request after a hold is the probe: a repeat failure doubles the hold up to the cap, a success clears it"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.pending_writes["inv1"] = []
        responses = []
        calls = [0]

        async def mock_get_data(*args, **kwargs):
            calls[0] += 1
            return responses.pop(0)

        ge_cloud.async_get_inverter_data = mock_get_data
        start = ge_cloud._now_utc_exact

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            expected = DEVICE_HOLD_INITIAL_SECONDS
            for attempt in range(6):
                responses.append({"value": -2, "success": False})
                await ge_cloud.async_write_inverter_setting("inv1", 72, "10")
                hold = ge_cloud.device_hold["inv1"]
                if hold["seconds"] != expected:
                    print("ERROR: probe {}: expected a {}s hold, got {}".format(attempt, expected, hold["seconds"]))
                    return 1
                # Just after the hold expires the next write is sent as the probe
                ge_cloud._now_utc_exact = hold["until"] + timedelta(seconds=1)
                expected = min(expected * 2, DEVICE_HOLD_MAX_SECONDS)
            if calls[0] != 6:
                print("ERROR: expected one call per probe, got {}".format(calls[0]))
                return 1

            # A successful probe clears the hold, and the next write goes straight through
            responses.append({"value": 10})
            result = await ge_cloud.async_write_inverter_setting("inv1", 72, "10")
            if result != {"value": 10} or "inv1" in ge_cloud.device_hold:
                print("ERROR: expected a successful probe to clear the hold, got {} / {}".format(result, ge_cloud.device_hold))
                return 1
            if not any("hold off cleared" in message for message in ge_cloud.log_messages):
                print("ERROR: expected the cleared hold to be logged")
                return 1

            # A failure long after the last hold ended starts from the initial hold again
            ge_cloud.device_hold["inv1"] = {"until": start, "seconds": DEVICE_HOLD_MAX_SECONDS, "code": -2}
            ge_cloud._now_utc_exact = start + timedelta(seconds=DEVICE_HOLD_MAX_SECONDS + 60)
            responses.append({"value": -6, "success": False})
            # Not 72, whose write above is answered from pending_writes without a call
            await ge_cloud.async_read_inverter_setting("inv1", 73)
            if ge_cloud.device_hold["inv1"]["seconds"] != DEVICE_HOLD_INITIAL_SECONDS:
                print("ERROR: expected a stale hold to restart at {}s, got {}".format(DEVICE_HOLD_INITIAL_SECONDS, ge_cloud.device_hold["inv1"]))
                return 1

            # A second failure while already held (two reads run side by side) does not escalate it
            ge_cloud.hold_device("inv1", -6)
            if ge_cloud.device_hold["inv1"]["seconds"] != DEVICE_HOLD_INITIAL_SECONDS:
                print("ERROR: expected a failure during a hold to leave it at {}s, got {}".format(DEVICE_HOLD_INITIAL_SECONDS, ge_cloud.device_hold["inv1"]))
                return 1
        return 0

    return run_async(test())


def _test_device_timeout_retries_capped(my_predbat):
    """A device timeout (-1) clears on a retry, so it is retried - but only DEVICE_TIMEOUT_ATTEMPTS times - and never holds the device"""

    async def test():
        # Recovers on the second attempt
        ge_cloud = MockGECloudDirect()
        responses = [{"value": -1, "success": False}, {"value": 42}]

        async def mock_recover(*args, **kwargs):
            return responses.pop(0)

        ge_cloud.async_get_inverter_data = mock_recover
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            result = await ge_cloud.async_read_inverter_setting("inv1", 77)
        if result != {"value": 42}:
            print("ERROR: expected the retry after a timeout to succeed, got {}".format(result))
            return 1

        # Times out every time: gives up after DEVICE_TIMEOUT_ATTEMPTS, no hold
        ge_cloud = MockGECloudDirect()
        calls = [0]

        async def mock_timeout(*args, **kwargs):
            calls[0] += 1
            return {"value": -1, "success": False}

        ge_cloud.async_get_inverter_data = mock_timeout
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            result = await ge_cloud.async_read_inverter_setting("inv1", 77)
        if result is not None or calls[0] != DEVICE_TIMEOUT_ATTEMPTS:
            print("ERROR: expected {} timed out attempts then None, got {} attempts / {}".format(DEVICE_TIMEOUT_ATTEMPTS, calls[0], result))
            return 1
        if ge_cloud.device_hold:
            print("ERROR: expected a timeout not to hold the device, got {}".format(ge_cloud.device_hold))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_terminal_code_without_success_flag(my_predbat):
    """A terminal result code is a failure even when the body omits the success flag

    Some setting read/write responses carry the negative code without also setting
    success=false. Keying the classification on that flag alone let those bodies refresh the
    component health timestamp and count as a successful API call (PR #4902 review).
    """

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"value": -7, "message": "Inverter Locked"}})
        mock_session = create_aiohttp_mock_session(mock_response)

        recorded = []

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                with patch("gecloud.record_api_call", side_effect=lambda *args, **kwargs: recorded.append(args)):
                    mock_session_class.return_value = mock_session

                    try:
                        result = await ge_cloud.async_get_inverter_data(GE_API_INVERTER_WRITE_SETTING, "test123", 72, post=True, datain={"value": "10"})
                        print("ERROR: Expected GECloudTerminalError for a bare terminal code, got {}".format(result))
                        return 1
                    except GECloudTerminalError as exc:
                        if exc.code != -7 or exc.reason != "inverter_locked":
                            print("ERROR: Expected code -7 / inverter_locked, got {} / {}".format(exc.code, exc.reason))
                            return 1

        if ge_cloud.last_success_timestamp is not None:
            print("ERROR: Expected last_success_timestamp to stay unset for a rejected write")
            return 1
        if recorded != [("givenergy", False, "inverter_locked")]:
            print("ERROR: Expected the failure recorded as inverter_locked, got {}".format(recorded))
            return 1
        return 0

    return run_async(test())


def _test_async_get_inverter_data_negative_value_other_endpoint(my_predbat):
    """Outside the setting endpoints a negative "value" is data, not a result code"""

    async def test():
        ge_cloud = MockGECloudDirect()

        mock_response = create_aiohttp_mock_response(status=200, json_data={"data": {"value": -7}})
        mock_session = create_aiohttp_mock_session(mock_response)

        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session

                result = await ge_cloud.async_get_inverter_data(GE_API_DEVICES)

        if result != {"value": -7}:
            print("ERROR: Expected the body returned unchanged, got {}".format(result))
            return 1
        if ge_cloud.last_success_timestamp is None:
            print("ERROR: Expected a successful call to update last_success_timestamp")
            return 1
        return 0

    return run_async(test())


# =============================================================================
# Event Handler Tests
# =============================================================================


def _reread_trigger_setup(start):
    """A GE Cloud mock with a real control monitor, Predbat not in read only, its clock at start"""
    ge_cloud = MockGECloudDirect()
    monitor = ControlMonitor()
    ge_cloud.base.control_monitor = monitor
    ge_cloud.base.set_read_only = False
    ge_cloud._now_utc_exact = start
    return ge_cloud, monitor


def _reread_check_at(ge_cloud, when, first=False):
    """Run the re-read triggers at when and return the reason they set, clearing it as the control read does"""
    ge_cloud._now_utc_exact = when
    ge_cloud.check_control_reread_triggers(first)
    reason = ge_cloud.control_reread_reason
    ge_cloud.control_reread_reason = None
    return reason


def _confirm_export_failure(monitor, start):
    """Fail an Exporting slot for inverter 0 from start (epoch seconds) and return when it was confirmed"""
    monitor.set_expectation(0, MODE_EXPORTING, start, start + 3 * 60 * 60, 15.0, start)
    confirmed = None
    for reading in range(CONFIRM_READINGS):
        confirmed = start + GRACE_S + reading * 60
        monitor.observe(0, 0, 60.0, 0, 2525, confirmed)
    return confirmed


def _test_control_reread_restored_total_is_not_a_failure(my_predbat):
    """
    The lifetime failure total read back after a restart is not a new control failure.

    GE Cloud takes its baseline on its first run, which comes before the plan cycle restores the
    total. Counting the jump to the restored total as a failure started the 4 hour hold-off at
    start-up, so a real failure 2.5 hours later was never re-read and a reverted reserve stayed wrong
    for hours.
    """
    start = datetime(2026, 11, 27, 13, 55, tzinfo=timezone.utc)
    ge_cloud, monitor = _reread_trigger_setup(start)
    if _reread_check_at(ge_cloud, start, first=True) is not None:
        print("ERROR: start-up asked for a control re-read")
        return 1
    monitor.restore([], 36)
    reason = _reread_check_at(ge_cloud, start + timedelta(minutes=1))
    if reason is not None or ge_cloud.control_failure_reread_stamp is not None:
        print("ERROR: the restored total was taken as a control failure: reason {} stamp {}".format(reason, ge_cloud.control_failure_reread_stamp))
        return 1
    # A real failure that afternoon is re-read straight away
    monitor.total += 1
    reason = _reread_check_at(ge_cloud, start + timedelta(hours=2, minutes=33))
    if reason != "control failure":
        print("ERROR: a control failure after the restore was not re-read, reason {}".format(reason))
        return 1
    return 0


def _test_control_reread_unrestored_total_still_a_failure(my_predbat):
    """
    A first failure on a fresh install is re-read, though the publish then marks the monitor restored.

    publish_control_failures() sets restored when it first writes a total it never read back, so
    restored flipping is not a sign of a restore; only what restore() added is.
    """
    start = datetime(2026, 11, 27, 13, 55, tzinfo=timezone.utc)
    ge_cloud, monitor = _reread_trigger_setup(start)
    _reread_check_at(ge_cloud, start, first=True)
    # The total entity read unknown, so nothing was restored, and a real failure is counted
    monitor.restore([], None)
    monitor.total += 1
    # As publish_control_failures() does once it writes a total above zero
    monitor.restored = True
    reason = _reread_check_at(ge_cloud, start + timedelta(minutes=10))
    if reason != "control failure" or ge_cloud.control_failure_follow_up_at is None:
        print("ERROR: a first failure on a fresh install was not re-read: reason {} follow-up {}".format(reason, ge_cloud.control_failure_follow_up_at))
        return 1
    return 0


def _test_control_reread_follow_up_not_pushed_back(my_predbat):
    """Failures counted while a follow-up is pending do not push it back - a stream of new slots must not postpone it forever."""
    start = datetime(2026, 11, 27, 16, 20, tzinfo=timezone.utc)
    ge_cloud, monitor = _reread_trigger_setup(start)
    _reread_check_at(ge_cloud, start, first=True)
    confirmed = _confirm_export_failure(monitor, start.timestamp())
    seen = datetime.fromtimestamp(confirmed, timezone.utc)
    _reread_check_at(ge_cloud, seen)
    # New failures every 10 minutes, as a mode flip between Exporting and Freeze exporting makes
    for minutes in (10, 20):
        monitor.total += 1
        _reread_check_at(ge_cloud, seen + timedelta(minutes=minutes))
    monitor.observe(0, 0, 60.0, 0, 2525, confirmed + 25 * 60)
    reason = _reread_check_at(ge_cloud, seen + timedelta(minutes=30))
    if reason != "control failure follow-up":
        print("ERROR: later failures pushed the follow-up back: reason at 30 minutes {}".format(reason))
        return 1
    return 0


def _test_control_reread_reason_kept_on_leaving_read_only(my_predbat):
    """A control failure seen as Predbat leaves read only keeps its reason in the log, and the eco check still runs."""
    start = datetime(2026, 11, 27, 13, 55, tzinfo=timezone.utc)
    ge_cloud, monitor = _reread_trigger_setup(start)
    ge_cloud.base.set_read_only = True
    _reread_check_at(ge_cloud, start, first=True)
    _reread_check_at(ge_cloud, start + timedelta(minutes=1))
    monitor.total += 1
    ge_cloud.base.set_read_only = False
    ge_cloud._now_utc_exact = start + timedelta(minutes=2)
    ge_cloud.check_control_reread_triggers(False)
    if ge_cloud.control_reread_reason != "control failure, left read only" or not ge_cloud.control_reread_left_read_only:
        print("ERROR: leaving read only replaced the control failure reason: reason {} left read only {}".format(ge_cloud.control_reread_reason, ge_cloud.control_reread_left_read_only))
        return 1
    return 0


def _test_control_reread_follow_up(my_predbat):
    """A control failure still failing 30 minutes after it was first seen is re-read once more; one that cleared is not."""
    for cleared in (False, True):
        start = datetime(2026, 11, 27, 16, 20, tzinfo=timezone.utc)
        ge_cloud, monitor = _reread_trigger_setup(start)
        _reread_check_at(ge_cloud, start, first=True)
        confirmed = _confirm_export_failure(monitor, start.timestamp())
        seen = datetime.fromtimestamp(confirmed, timezone.utc)
        if _reread_check_at(ge_cloud, seen) != "control failure":
            print("ERROR: the control failure was not re-read")
            return 1
        # Clears, or goes on failing, before the follow-up is due
        monitor.observe(0, 2525 if cleared else 0, 60.0, 0, 2525, confirmed + 10 * 60)
        if _reread_check_at(ge_cloud, seen + timedelta(minutes=29)) is not None:
            print("ERROR: a follow-up re-read came before 30 minutes (cleared {})".format(cleared))
            return 1
        reason = _reread_check_at(ge_cloud, seen + timedelta(minutes=30))
        expected = None if cleared else "control failure follow-up"
        if reason != expected:
            print("ERROR: 30 minutes after a failure that {} the re-read reason was {}, expected {}".format("cleared" if cleared else "kept failing", reason, expected))
            return 1
        # Once only - the 12 hour cadence and later failures take it from there
        monitor.observe(0, 0, 60.0, 0, 2525, confirmed + 60 * 60)
        reason = _reread_check_at(ge_cloud, seen + timedelta(hours=1, minutes=1))
        if reason is not None:
            print("ERROR: a second follow-up re-read, reason {} (cleared {})".format(reason, cleared))
            return 1
    return 0


def _test_control_reread_follow_up_ignores_hold_off(my_predbat):
    """A new failure inside the 4 hour hold-off is not re-read at once, but is followed up if still failing 30 minutes later."""
    start = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    ge_cloud, monitor = _reread_trigger_setup(start)
    _reread_check_at(ge_cloud, start, first=True)
    # An earlier failure, long cleared, started the hold-off
    monitor.total += 1
    if _reread_check_at(ge_cloud, start + timedelta(minutes=1)) != "control failure":
        print("ERROR: the first control failure was not re-read")
        return 1
    # Its follow-up falls due with nothing failing, so it reads nothing
    if _reread_check_at(ge_cloud, start + timedelta(minutes=31)) is not None:
        print("ERROR: a follow-up re-read with nothing failing")
        return 1
    # The real one, two hours later, inside the hold-off
    later = start + timedelta(hours=2)
    confirmed = _confirm_export_failure(monitor, later.timestamp())
    seen = datetime.fromtimestamp(confirmed, timezone.utc)
    if _reread_check_at(ge_cloud, seen) is not None:
        print("ERROR: a failure inside the hold-off was re-read at once")
        return 1
    monitor.observe(0, 0, 60.0, 0, 2525, confirmed + 20 * 60)
    reason = _reread_check_at(ge_cloud, seen + timedelta(minutes=30))
    if reason != "control failure follow-up":
        print("ERROR: a failure inside the hold-off still failing after 30 minutes was not followed up, reason {}".format(reason))
        return 1
    return 0


def _test_switch_event(my_predbat):
    """Test switch event handler"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Set up entity mapping and settings
        ge_cloud.register_entity_map["switch.predbat_gecloud_test123_ac_charge_enable"] = {"key": 56, "device": "test123"}
        ge_cloud.settings["test123"] = {56: {"value": False, "validation_rules": []}}

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_write_inverter_setting = mock_write
            ge_cloud.publish_registers = mock_publish

            # Test turn_on
            await ge_cloud.switch_event("switch.predbat_gecloud_test123_ac_charge_enable", "turn_on")

            if len(write_calls) != 1:
                print("ERROR: Expected 1 write call, got {}".format(len(write_calls)))
                return 1
            if write_calls[0]["value"] is not True:
                print("ERROR: Expected value=True for turn_on, got {}".format(write_calls[0]["value"]))
                return 1

            # Test turn_off
            await ge_cloud.switch_event("switch.predbat_gecloud_test123_ac_charge_enable", "turn_off")

            if len(write_calls) != 2:
                print("ERROR: Expected 2 write calls, got {}".format(len(write_calls)))
                return 1
            if write_calls[1]["value"] is not False:
                print("ERROR: Expected value=False for turn_off, got {}".format(write_calls[1]["value"]))
                return 1

        return 0

    return run_async(test())


def _test_switch_event_writeonly_action(my_predbat):
    """A write-only action register (Restart Inverter) writes its exact value on turn_on and nothing on turn_off"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # As GivEnergy lists it: {"id": 83, "name": "Restart Inverter", "validation": "Value can only be 100", "validation_rules": ["writeonly", "exact:100"]}
        restart_entity = "switch.predbat_gecloud_test123_restart_inverter"
        ge_cloud.register_entity_map[restart_entity] = {"key": 83, "device": "test123"}
        # A write-only register without an exact value, to check it still writes True
        action_entity = "switch.predbat_gecloud_test123_some_action"
        ge_cloud.register_entity_map[action_entity] = {"key": 99, "device": "test123"}
        ge_cloud.settings["test123"] = {
            83: {"name": "Restart Inverter", "value": None, "validation": "Value can only be 100", "validation_rules": ["writeonly", "exact:100"]},
            99: {"name": "Some Action", "value": None, "validation_rules": ["writeonly"]},
        }

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            # What the API answers for a successful write-only write
            return {"value": "Set"}

        async def mock_publish(*args, **kwargs):
            pass

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_write_inverter_setting = mock_write
            ge_cloud.publish_registers = mock_publish

            await ge_cloud.switch_event(restart_entity, "turn_on")
            if write_calls != [{"serial": "test123", "id": 83, "value": "100"}]:
                print("ERROR: Expected one write of '100' to setting 83 on turn_on, got {}".format(write_calls))
                return 1

            # A write-only register has no state to turn off, so nothing is written
            await ge_cloud.switch_event(restart_entity, "turn_off")
            if len(write_calls) != 1:
                print("ERROR: Expected no write on turn_off of a write-only register, got {}".format(write_calls))
                return 1

            # Toggle fires the action again, however the last write left the stored value
            await ge_cloud.switch_event(restart_entity, "toggle")
            if len(write_calls) != 2 or write_calls[1]["value"] != "100":
                print("ERROR: Expected toggle to write '100' to setting 83, got {}".format(write_calls))
                return 1

            await ge_cloud.switch_event(action_entity, "turn_on")
            if len(write_calls) != 3 or write_calls[2]["value"] is not True:
                print("ERROR: Expected a write-only register without an exact value to write True, got {}".format(write_calls))
                return 1

        return 0

    return run_async(test())


def _test_number_event(my_predbat):
    """Test number event handler with validation"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Set up entity mapping with validation
        ge_cloud.register_entity_map["number.predbat_gecloud_test123_battery_reserve"] = {"key": 66, "device": "test123"}
        ge_cloud.settings["test123"] = {66: {"value": "10", "validation_rules": ["between:0,100"]}}

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_write_inverter_setting = mock_write
            ge_cloud.publish_registers = mock_publish

            # Test valid value
            await ge_cloud.number_event("number.predbat_gecloud_test123_battery_reserve", 20)

            if len(write_calls) != 1:
                print("ERROR: Expected 1 write call, got {}".format(len(write_calls)))
                return 1
            if write_calls[0]["value"] != 20.0:
                print("ERROR: Expected value=20.0, got {}".format(write_calls[0]["value"]))
                return 1

        return 0

    return run_async(test())


def _test_select_event(my_predbat):
    """Test select event handler with options validation

    Note: Potential bug found in gecloud.py line 324:
    Code calls validation.startswith() without checking if validation is None first.
    Should check 'if validation and validation.startswith...' to avoid AttributeError.
    """

    async def test():
        ge_cloud = MockGECloudDirect()

        # Set up entity mapping with options
        ge_cloud.register_entity_map["select.predbat_gecloud_test123_charge_start_time"] = {"key": 56, "device": "test123"}
        ge_cloud.settings["test123"] = {56: {"value": "00:00", "validation": "Value must be one of: (00:00, 00:30, 01:00, 01:30)", "validation_rules": []}}

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_write_inverter_setting = mock_write
            ge_cloud.publish_registers = mock_publish

            # Test valid option
            await ge_cloud.select_event("select.predbat_gecloud_test123_charge_start_time", "01:30")

            if len(write_calls) != 1:
                print("ERROR: Expected 1 write call, got {}".format(len(write_calls)))
                return 1
            if write_calls[0]["value"] != "01:30":
                print("ERROR: Expected value='01:30', got {}".format(write_calls[0]["value"]))
                return 1

        return 0

    return run_async(test())


def _test_select_event_bracketed_options(my_predbat):
    """Test select event accepts option labels that contain brackets and falls back to 'in:' rules on unparseable validation (GH#5217)"""

    async def test():
        ge_cloud = MockGECloudDirect()
        entity_id = "select.predbat_gecloud_test123_ems_mode"
        ge_cloud.register_entity_map[entity_id] = {"key": 90, "device": "test123"}
        ge_cloud.settings["test123"] = {90: {"value": "Eco (Paused)", "validation": "Value must be one of: (Eco (Paused), Timed Demand, Export (AC3))", "validation_rules": []}}

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append(value)
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            ge_cloud.async_write_inverter_setting = mock_write
            ge_cloud.publish_registers = mock_publish

            await ge_cloud.select_event(entity_id, "Export (AC3)")
            if write_calls != ["Export (AC3)"]:
                print("ERROR: Expected bracketed option to be written, got {}".format(write_calls))
                return 1

            await ge_cloud.select_event(entity_id, "Bogus")
            if write_calls != ["Export (AC3)"]:
                print("ERROR: Expected invalid option to be rejected, got {}".format(write_calls))
                return 1

            # Validation text without any bracket cannot be parsed: fall back to the 'in:' rule rather than crash
            ge_cloud.settings["test123"][90] = {"value": "1", "validation": "Value must be one of:", "validation_rules": ["in:1,2"]}
            await ge_cloud.select_event(entity_id, "2")
            if write_calls != ["Export (AC3)", "2"]:
                print("ERROR: Expected 'in:' fallback to accept '2', got {}".format(write_calls))
                return 1
            await ge_cloud.select_event(entity_id, "3")
            if write_calls != ["Export (AC3)", "2"]:
                print("ERROR: Expected 'in:' fallback to reject '3', got {}".format(write_calls))
                return 1
            if not any("Unable to parse options" in message for message in ge_cloud.log_messages):
                print("ERROR: Expected a warning for unparseable validation, got {}".format(ge_cloud.log_messages))
                return 1

            # An empty option list must not parse as [""] and reject every value; it falls back to 'in:' too
            ge_cloud.settings["test123"][90] = {"value": "1", "validation": "Value must be one of: ()", "validation_rules": ["in:1,2"]}
            await ge_cloud.select_event(entity_id, "1")
            if write_calls != ["Export (AC3)", "2", "1"]:
                print("ERROR: Expected empty option list to fall back to 'in:' and accept '1', got {}".format(write_calls))
                return 1

            # A non-string validation value is ignored rather than raising AttributeError
            ge_cloud.settings["test123"][90] = {"value": "1", "validation": {"unexpected": True}, "validation_rules": ["in:1,2"]}
            await ge_cloud.select_event(entity_id, "2")
            if write_calls != ["Export (AC3)", "2", "1", "2"]:
                print("ERROR: Expected non-string validation to fall back to 'in:' and accept '2', got {}".format(write_calls))
                return 1

            # Unparseable validation with no 'in:' rule has nothing to check against, so the write goes through
            # and the GE Cloud API validates it server-side (the same as any select without option validation text)
            ge_cloud.settings["test123"][90] = {"value": "1", "validation": "Value must be one of:", "validation_rules": []}
            await ge_cloud.select_event(entity_id, "5")
            if write_calls != ["Export (AC3)", "2", "1", "2", "5"]:
                print("ERROR: Expected write without local validation when no options are known, got {}".format(write_calls))
                return 1

        return 0

    return run_async(test())


def _test_parse_validation_options(my_predbat):
    """Test parsing option labels out of GE Cloud 'Value must be one of:' validation strings (GH#5217)"""
    from gecloud import parse_validation_options

    cases = [
        ("Value must be one of: (00:00, 00:30, 01:00)", ["00:00", "00:30", "01:00"]),
        ("Value must be one of: (Eco (Paused), Timed Demand, Export (AC3))", ["Eco (Paused)", "Timed Demand", "Export (AC3)"]),
        # Commas inside a label's own brackets do not split it
        ("Value must be one of: (Eco, Pause (Battery, Grid), Export)", ["Eco", "Pause (Battery, Grid)", "Export"]),
        ("Value must be one of: (0,1,2)", ["0", "1", "2"]),
        # An empty option list is unparseable, not a single empty-string option
        ("Value must be one of: ()", None),
        ("Value must be one of: (", None),
        ("Value must be one of: ( )", None),
        ("Value must be one of:", None),
        ("Value must be between 0 and 100", None),
        ("", None),
        (None, None),
    ]
    for validation, expected in cases:
        result = parse_validation_options(validation)
        if result != expected:
            print("ERROR: parse_validation_options({!r}) expected {}, got {}".format(validation, expected, result))
            return 1
    return 0


# =============================================================================
# Publishing Tests
# =============================================================================


def _test_publish_status(my_predbat):
    """Test publishing status entities"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.config_args["prefix"] = "predbat"

    status_data = {"power": 1500, "battery": {"percent": 75}, "solar": {"power": 2000}, "grid": {"power": -500}}

    ge_cloud.status["test123"] = status_data
    run_async(ge_cloud.publish_status("test123", status_data))

    # Check dashboard_item was called for status entities
    expected_entities = ["sensor.predbat_gecloud_test123_battery_power", "sensor.predbat_gecloud_test123_battery_percent", "sensor.predbat_gecloud_test123_solar_power", "sensor.predbat_gecloud_test123_grid_power"]

    for entity in expected_entities:
        if entity not in ge_cloud.dashboard_items:
            print("ERROR: Expected entity {} to be published".format(entity))
            return 1

    return 0


def _test_publish_meter(my_predbat):
    """Test publishing meter entities"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.config_args["prefix"] = "predbat"

    meter_data = {
        "today": {"solar": 15.5, "grid": {"import": 5.2, "export": 10.3}, "battery": {"charge": 8.0, "discharge": 6.5}, "consumption": 12.7},
        "total": {"solar": 6539.5, "grid": {"import": 19508.4, "export": 3230.3}, "battery": {"charge": 7290.95, "discharge": 7290.95}, "consumption": 21566.6},
    }

    ge_cloud.meter["test123"] = meter_data
    run_async(ge_cloud.publish_meter("test123", meter_data))

    # Check 'today' entities were published
    if "sensor.predbat_gecloud_test123_solar_today" not in ge_cloud.dashboard_items:
        print("ERROR: Expected solar_today to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_solar_today"]["state"] != 15.5:
        print("ERROR: Expected solar_today=15.5")
        return 1
    if "sensor.predbat_gecloud_test123_grid_import_today" not in ge_cloud.dashboard_items:
        print("ERROR: Expected grid_import_today to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_grid_import_today"]["state"] != 5.2:
        print("ERROR: Expected grid_import_today=5.2")
        return 1
    if "sensor.predbat_gecloud_test123_battery_charge_today" not in ge_cloud.dashboard_items:
        print("ERROR: Expected battery_charge_today to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_battery_charge_today"]["state"] != 8.0:
        print("ERROR: Expected battery_charge_today=8.0")
        return 1

    # Check 'total' entities were published
    if "sensor.predbat_gecloud_test123_solar_total" not in ge_cloud.dashboard_items:
        print("ERROR: Expected solar_total to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_solar_total"]["state"] != 6539.5:
        print("ERROR: Expected solar_total=6539.5")
        return 1
    if "sensor.predbat_gecloud_test123_grid_import_total" not in ge_cloud.dashboard_items:
        print("ERROR: Expected grid_import_total to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_grid_import_total"]["state"] != 19508.4:
        print("ERROR: Expected grid_import_total=19508.4")
        return 1
    if "sensor.predbat_gecloud_test123_battery_charge_total" not in ge_cloud.dashboard_items:
        print("ERROR: Expected battery_charge_total to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_battery_charge_total"]["state"] != 7290.95:
        print("ERROR: Expected battery_charge_total=7290.95")
        return 1
    if "sensor.predbat_gecloud_test123_consumption_total" not in ge_cloud.dashboard_items:
        print("ERROR: Expected consumption_total to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_consumption_total"]["state"] != 21566.6:
        print("ERROR: Expected consumption_total=21566.6")
        return 1

    return 0


def _ems_today(grid_import, grid_export, solar, discharge, charge):
    """An EMS meter 'today' section with the given daily counters."""
    return {"solar": solar, "grid": {"import": grid_import, "export": grid_export}, "battery": {"charge": charge, "discharge": discharge}, "consumption": 0}


def _test_ems_load_today(my_predbat):
    """
    The EMS's load_today is the energy balance of its daily counters, held steady when GivEnergy resets those
    counters at different moments around midnight.
    """
    entity = "sensor.predbat_gecloud_ems001_consumption_derived_today"
    tz = pytz.timezone("Europe/London")

    def at(day, hour, minute):
        """A local time on November <day>."""
        return tz.localize(datetime(2026, 11, day, hour, minute))

    def fresh():
        """A component whose EMS is ems001."""
        ge_cloud = MockGECloudDirect()
        ge_cloud.ems_device = "ems001"
        return ge_cloud

    def load(ge_cloud):
        """The published energy-balance load."""
        return ge_cloud.dashboard_items[entity]["state"]

    # The balance itself: import - export + solar + discharge - charge, never below 0
    assert ems_load_balance(ems_today_counters(_ems_today(47.0, 30.1, 9.2, 32.8, 40.5))) == 47.0 - 30.1 + 9.2 + 32.8 - 40.5
    assert ems_load_balance(ems_today_counters(_ems_today(0, 0, 0, 22.6, 23.4))) == 0.0, "a negative balance is clamped to 0"
    assert ems_today_counters({"solar": 1.0}) is None, "no grid counters, nothing to balance"
    assert ems_today_counters({"grid": {"import": "bad"}}) is None, "an unreadable counter gives no balance"
    assert ems_today_counters({"grid": {"import": 2.0}}) == {"import": 2.0, "export": 0.0, "solar": 0.0, "discharge": 0.0, "charge": 0.0}, "a counter left out counts as 0"

    # Published from publish_meter for the EMS only: a day that came to 18.4kWh, against 47kWh of grid import that was mostly battery charging
    ge_cloud = fresh()
    # Midday: publish_meter() reads the component's clock, and a first read in the hour after midnight holds the load
    # at 0 (ems_load_step()), so the mock's wall-clock default would fail this between 00:00 and 01:00 UTC
    ge_cloud._now_utc_exact = at(13, 12, 0)
    meter = {"today": _ems_today(47.0, 30.1, 9.2, 32.8, 40.5), "total": {"consumption": 21566.6}}
    run_async(ge_cloud.publish_meter("ems001", meter))
    assert load(ge_cloud) == 18.4, "expected 18.4 got {}".format(load(ge_cloud))
    run_async(ge_cloud.publish_meter("battery001", meter))
    assert "sensor.predbat_gecloud_battery001_consumption_derived_today" not in ge_cloud.dashboard_items, "only the EMS publishes the energy-balance load"
    run_async(ge_cloud.publish_meter("ems001", {"today": {"solar": 1.0}}))
    assert load(ge_cloud) == 18.4, "a section with no grid counters leaves the sensor alone"

    # Grid and solar reset five minutes before the battery counters: the balance never runs away, and the new day starts from 0
    ge_cloud = fresh()
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 22.3, 23.3), now=at(13, 23, 50)))
    assert load(ge_cloud) == 82.8
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(0, 0, 0, 22.6, 23.4), now=at(13, 23, 55)))
    assert load(ge_cloud) == 0.0, "partly reset: reads 0 until every counter has reset"
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(0.5, 0, 0, 0.2, 0.3), now=at(14, 0, 0)))
    assert load(ge_cloud) == 0.4, "expected the new day's 0.4 got {}".format(load(ge_cloud))
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(3.3, 0, 0, 0.2, 1.7), now=at(14, 0, 20)))
    assert load(ge_cloud) == 1.8

    # The other way round: the battery counters reset first. A plain balance would jump to 83.8kWh here
    ge_cloud = fresh()
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 22.3, 23.3), now=at(13, 23, 50)))
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 0.0, 0.1), now=at(13, 23, 55)))
    assert load(ge_cloud) == 0.0, "battery counters reset first: must not jump to {}".format(ems_load_balance(ems_today_counters(_ems_today(68.5, 1.3, 16.6, 0.0, 0.1))))
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(0.4, 0, 0, 0.0, 0.2), now=at(14, 0, 0)))
    assert load(ge_cloud) == 0.2

    # A counter that falls during the day is a glitch, not a reset: each counter keeps its high point
    ge_cloud = fresh()
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(30.0, 2.0, 5.0, 4.0, 20.0), now=at(14, 12, 0)))
    assert load(ge_cloud) == 17.0
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(28.5, 2.0, 5.0, 4.0, 20.0), now=at(14, 12, 5)))
    assert load(ge_cloud) == 17.0, "a midday fall in import must not lower the load"
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(31.0, 2.0, 5.0, 4.0, 20.0), now=at(14, 12, 10)))
    assert load(ge_cloud) == 18.0

    # A counter that never resets: after the window the new readings are taken as they are
    ge_cloud = fresh()
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(40.0, 2.0, 5.0, 4.0, 20.0), now=at(13, 23, 50)))
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(0.1, 0.0, 0.0, 0.0, 20.0), now=at(14, 0, 0)))
    assert load(ge_cloud) == 0.0
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(1.5, 0.0, 0.0, 0.0, 20.0), now=at(14, 0, 30)))
    assert load(ge_cloud) == 0.0, "still inside the window"
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(3.0, 0.0, 0.0, 0.0, 20.5), now=at(14, 1, 0)))
    assert load(ge_cloud) == 0.0, "a stuck counter gives a 0 balance until it moves, never a jump"
    assert ge_cloud.ems_load_state["ems001"]["reset_from"] is None, "the reset ends once the window has passed"

    # A restart part-way through a reset: the hold is kept in storage, so the new process carries on at 0 rather
    # than publishing the partly reset counters' balance (83.7kWh here), which history would count as a second day's load
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = StorageLocalFiles(tmpdir, print)
        ge_cloud = fresh()
        ge_cloud._mock_storage = storage
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 22.3, 23.3), now=at(13, 23, 50)))
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 0.0, 0.1), now=at(13, 23, 55)))
        assert load(ge_cloud) == 0.0
        assert "ems001" in run_async(storage.load("gecloud", "ems_load_reset")), "a reset in progress is kept in storage"
        ge_cloud = fresh()
        ge_cloud._mock_storage = storage
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(68.5, 1.3, 16.6, 0.0, 0.1), now=at(13, 23, 57)))
        assert load(ge_cloud) == 0.0, "after a restart mid-reset the sensor must not rise to {}".format(ems_load_balance(ems_today_counters(_ems_today(68.5, 1.3, 16.6, 0.0, 0.1))))
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(0.4, 0, 0, 0.0, 0.2), now=at(14, 0, 0)))
        assert load(ge_cloud) == 0.2, "the restored reset completes as it would have"
        assert run_async(storage.load("gecloud", "ems_load_reset")) == {}, "a completed reset is cleared from storage"

        # A reset kept from long ago has run its window: a restart takes the counters as they are
        run_async(storage.save("gecloud", "ems_load_reset", {"ems001": {"reset_from": {"import": 68.5, "export": 1.3, "solar": 16.6, "discharge": 22.3, "charge": 23.3}, "reset_since": at(13, 23, 55).isoformat()}}, format="json"))
        ge_cloud = fresh()
        ge_cloud._mock_storage = storage
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(3.0, 0.0, 0.0, 1.0, 1.5), now=at(14, 9, 0)))
        assert load(ge_cloud) == 2.5, "a stale reset in storage is ignored, got {}".format(load(ge_cloud))

        # Nothing usable in storage: the counters are taken as they are
        run_async(storage.save("gecloud", "ems_load_reset", {"ems001": {"reset_from": "bad", "reset_since": "bad"}}, format="json"))
        ge_cloud = fresh()
        ge_cloud._mock_storage = storage
        run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(3.0, 0.0, 0.0, 1.0, 1.5), now=at(13, 23, 57)))
        assert load(ge_cloud) == 2.5

    # Polling stalled across midnight: the first reading of the new day is mid-morning, still taken as the reset
    ge_cloud = fresh()
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(40.0, 2.0, 5.0, 4.0, 20.0), now=at(13, 22, 0)))
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(4.0, 0.0, 0.0, 1.0, 3.0), now=at(14, 9, 0)))
    assert load(ge_cloud) == 2.0, "expected 2.0 got {}".format(load(ge_cloud))
    # ...but a later fall that day is still a glitch
    run_async(ge_cloud.publish_ems_load_today("ems001", _ems_today(2.5, 0.0, 0.0, 1.0, 3.0), now=at(14, 10, 0)))
    assert load(ge_cloud) == 2.0

    return 0


def _test_publish_info(my_predbat):
    """Test publishing info entities"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.config_args["prefix"] = "predbat"

    info_data = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.9}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {"batteries": [{"capacity": {"full": 184.82, "design": 186}}]},
    }

    ge_cloud.info["test123"] = info_data
    run_async(ge_cloud.publish_info("test123", info_data))

    # Check battery size entity (capacity is calculated as nominal_capacity * nominal_voltage / 1000)
    # 186 * 51.2 / 1000 = 9.5232 rounded to 9.52
    if "sensor.predbat_gecloud_test123_battery_size" not in ge_cloud.dashboard_items:
        print("ERROR: Expected battery_size to be published")
        return 1
    if ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_battery_size"]["state"] != 9.52:
        print("ERROR: Expected battery size=9.52, got {}".format(ge_cloud.dashboard_items["sensor.predbat_gecloud_test123_battery_size"]["state"]))
        return 1

    # Check battery_soh entity is published (184.82 / 186 ≈ 0.9936)
    soh_entity = "sensor.predbat_gecloud_test123_battery_soh"
    if soh_entity not in ge_cloud.dashboard_items:
        print("ERROR: Expected battery_soh to be published")
        return 1
    expected_soh = dp4(184.82 / 186)
    actual_soh = ge_cloud.dashboard_items[soh_entity]["state"]
    if abs(actual_soh - expected_soh) > 1e-9:
        print("ERROR: Expected battery_soh={}, got {}".format(expected_soh, actual_soh))
        return 1

    # Check battery_dod_soh entity is published (dod * soh = 0.9 * (184.82/186))
    dod_soh_entity = "sensor.predbat_gecloud_test123_battery_dod_soh"
    if dod_soh_entity not in ge_cloud.dashboard_items:
        print("ERROR: Expected battery_dod_soh to be published")
        return 1
    expected_dod_soh = dp4(0.9 * expected_soh)
    actual_dod_soh = ge_cloud.dashboard_items[dod_soh_entity]["state"]
    if abs(actual_dod_soh - expected_dod_soh) > 1e-9:
        print("ERROR: Expected battery_dod_soh={}, got {}".format(expected_dod_soh, actual_dod_soh))
        return 1

    # Check model entity is published with the model name and device_info as details attribute
    model_entity = "sensor.predbat_gecloud_test123_model"
    if model_entity not in ge_cloud.dashboard_items:
        print("ERROR: Expected model entity to be published")
        return 1
    if ge_cloud.dashboard_items[model_entity]["state"] != "GIV-HY3.6":
        print("ERROR: Expected model=GIV-HY3.6, got {}".format(ge_cloud.dashboard_items[model_entity]["state"]))
        return 1
    if ge_cloud.dashboard_items[model_entity]["attributes"].get("details") != info_data:
        print("ERROR: Expected model details attribute to contain the full device_info")
        return 1

    # Check model entity uses unknown fallback when model key is absent
    ge_cloud.dashboard_items.clear()
    info_no_model = {"info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2}, "max_charge_rate": 6000}}
    run_async(ge_cloud.publish_info("test123", info_no_model))
    if ge_cloud.dashboard_items.get(model_entity, {}).get("state") != "Unknown":
        print("ERROR: Expected model='Unknown' when model key absent, got {}".format(ge_cloud.dashboard_items.get(model_entity, {}).get("state")))
        return 1

    return 0


def _test_publish_registers(my_predbat):
    """Test publishing register entities"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.config_args["prefix"] = "predbat"

    # Mock register dict (keyed by register ID) with different types
    registers = {
        56: {"name": "Enable AC Charge", "validation_rules": ["boolean"], "validation": "", "value": "1"},
        66: {"name": "Battery Reserve Percent Limit", "validation_rules": ["between:0,100"], "validation": "", "value": "20"},
        77: {"name": "AC Charge 1 Start Time", "validation_rules": ["date_format:H:i"], "validation": "", "value": "23:30:00"},
        88: {"name": "Charge Power Rate", "validation_rules": ["between:0,100"], "validation": "", "value": "50"},
    }

    ge_cloud.register_list["test123"] = registers

    ge_cloud.settings["test123"] = {56: "1", 66: "20", 77: "23:30:00", 88: "50"}

    run_async(ge_cloud.publish_registers("test123", registers))

    # Check switch entity
    if "switch.predbat_gecloud_test123_enable_ac_charge" not in ge_cloud.dashboard_items:
        print("ERROR: Expected switch entity to be published")
        return 1

    # Check number entity
    if "number.predbat_gecloud_test123_battery_reserve_percent_limit" not in ge_cloud.dashboard_items:
        print("ERROR: Expected number entity to be published")
        return 1

    # Check select entity
    if "select.predbat_gecloud_test123_ac_charge_1_start_time" not in ge_cloud.dashboard_items:
        print("ERROR: Expected select entity to be published")
        return 1

    # Check power rate number entity has percent attributes
    entity_id = "number.predbat_gecloud_test123_charge_power_rate"
    if entity_id not in ge_cloud.dashboard_items:
        print("ERROR: Expected charge power rate number entity to be published")
        return 1
    attrs = ge_cloud.dashboard_items[entity_id]["attributes"]
    if attrs.get("unit_of_measurement") != "%":
        print("ERROR: Expected charge power rate unit '%', got '{}'".format(attrs.get("unit_of_measurement")))
        return 1
    if attrs.get("device_class") != "power_factor":
        print("ERROR: Expected charge power rate device_class 'power_factor', got '{}'".format(attrs.get("device_class")))
        return 1

    return 0


def _test_publish_registers_bracketed_options(my_predbat):
    """Test publishing registers whose validation text has bracketed labels or no brackets at all does not abort the device (GH#5217)"""
    ge_cloud = MockGECloudDirect()
    ge_cloud.config_args["prefix"] = "predbat"

    registers = {
        90: {"name": "EMS Mode", "validation_rules": ["in:0,1,2"], "validation": "Value must be one of: (Eco (Paused), Timed Demand, Export (AC3))", "value": "Timed Demand"},
        91: {"name": "AC3 Mode", "validation_rules": ["in:0,1"], "validation": "Value must be one of:", "value": "0"},
        92: {"name": "Enable AC Charge", "validation_rules": ["boolean"], "validation": "", "value": "1"},
    }
    ge_cloud.register_list["test123"] = registers

    run_async(ge_cloud.publish_registers("test123", registers))

    ems_entity = "select.predbat_gecloud_test123_ems_mode"
    if ems_entity not in ge_cloud.dashboard_items:
        print("ERROR: Expected {} to be published".format(ems_entity))
        return 1
    options = ge_cloud.dashboard_items[ems_entity]["attributes"]["options"]
    if options != ["Eco (Paused)", "Timed Demand", "Export (AC3)"]:
        print("ERROR: Expected bracketed labels to survive intact, got {}".format(options))
        return 1

    ac3_entity = "select.predbat_gecloud_test123_ac3_mode"
    if ac3_entity not in ge_cloud.dashboard_items:
        print("ERROR: Expected {} to be published".format(ac3_entity))
        return 1
    options = ge_cloud.dashboard_items[ac3_entity]["attributes"]["options"]
    if options != ["0", "1"]:
        print("ERROR: Expected unparseable validation to fall back to 'in:' options, got {}".format(options))
        return 1
    if not any("Unable to parse options" in message for message in ge_cloud.log_messages):
        print("ERROR: Expected a warning for unparseable validation, got {}".format(ge_cloud.log_messages))
        return 1

    # Registers after the problem ones must still be published
    if "switch.predbat_gecloud_test123_enable_ac_charge" not in ge_cloud.dashboard_items:
        print("ERROR: Expected later registers to still be published")
        return 1

    # A permanently unparseable register warns once, not on every settings refresh
    run_async(ge_cloud.publish_registers("test123", registers))
    run_async(ge_cloud.publish_registers("test123", registers))
    warnings = [message for message in ge_cloud.log_messages if "Unable to parse options" in message]
    if len(warnings) != 1:
        print("ERROR: Expected exactly one unparseable-validation warning across three refreshes, got {}".format(warnings))
        return 1

    return 0


def _test_evc_data_stale(my_predbat):
    """
    A charger that stops returning data points (offline mid-charge) must not keep its last import power.

    async_get_evc_device_data() returns the previous reading when GE Cloud has no data point, and the import power is
    car_charging_now: left as it was, a charger that dropped off Wi-Fi at 7 kW held the house battery until it came back.
    """

    async def test():
        ge = MockGECloudDirect()
        uuid = "evc-001"
        start = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

        ge._now_utc_exact = start
        if not ge.evc_data_stale(uuid):
            print("ERROR: A charger with no fresh data point yet should read as stale")
            return 1

        ge.evc_data_fresh[uuid] = start
        ge._now_utc_exact = start + timedelta(minutes=19)
        if ge.evc_data_stale(uuid):
            print("ERROR: A data point 19 minutes old should not be stale")
            return 1
        ge._now_utc_exact = start + timedelta(minutes=21)
        if not ge.evc_data_stale(uuid):
            print("ERROR: A data point 21 minutes old should be stale")
            return 1

        # A data point stamped ahead of the clock (clock skew) is taken as now, never as fresh into the future
        async def future_point(*args, **kwargs):
            return {"data": [{"meter_id": 0, "timestamp": "2099-01-01T00:00:00Z", "measurements": [{"measurand": 13, "value": 7.2}]}]}

        ge.async_get_inverter_data_retry = future_point
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            await ge.async_get_evc_device_data(uuid, {})
        if ge.evc_data_fresh.get(uuid) != ge.now_utc_exact:
            print("ERROR: A future-stamped data point should be capped at now, got {}".format(ge.evc_data_fresh.get(uuid)))
            return 1

        # Stale: the import power is published unknown (no evidence - the charger has not said), the other readings are left as they were
        await ge.publish_evc_data("EVC-001", {4: 150500, 13: 7.2}, stale=True)
        power = ge.dashboard_items.get("sensor.predbat_gecloud_evc-001_evc_power_active_import", {}).get("state")
        if power != "unknown":
            print("ERROR: Stale import power should be unknown, got {}".format(power))
            return 1
        energy = ge.dashboard_items.get("sensor.predbat_gecloud_evc-001_evc_energy_active_import_register", {}).get("state")
        if energy != 150.5:
            print("ERROR: The energy register should still publish when stale, got {}".format(energy))
            return 1

        # Stale, and the last data point carried no import power at all: the entity is still cleared to unknown
        ge.dashboard_items.pop("sensor.predbat_gecloud_evc-001_evc_power_active_import", None)
        await ge.publish_evc_data("EVC-001", {4: 150500}, stale=True)
        power = ge.dashboard_items.get("sensor.predbat_gecloud_evc-001_evc_power_active_import", {}).get("state")
        if power != "unknown":
            print("ERROR: Stale with no import measurand, the import power should still be unknown, got {}".format(power))
            return 1

        # Fresh again: the reading is back
        await ge.publish_evc_data("EVC-001", {13: 7.2}, stale=False)
        power = ge.dashboard_items.get("sensor.predbat_gecloud_evc-001_evc_power_active_import", {}).get("state")
        if power != 7200:
            print("ERROR: Fresh import power should be 7200, got {}".format(power))
            return 1
        return 0

    return run_async(test())


def _test_publish_evc_data(my_predbat):
    """Test publishing EV charger data"""

    async def test():
        ge_cloud = MockGECloudDirect()

        # Test data with various measurand types
        evc_data = {
            1: 16.5,  # Current.Import
            2: 32.0,  # Current.Offered
            4: 150500,  # Energy.Active.Import.Register - updated test to scale result to watts which is what the EVC returns, GEcloud component returns kW
            11: 50.0,  # Frequency
            13: 7.2,  # Power.Active.Import - updated test to scale result to kW from the EVC, component returns W
            14: 0.95,  # Power.Factor
            15: 7.4,  # Power.Offered - scale result to kW from the EVC, component returns W
            19: 75,  # SoC
            20: 28.5,  # Temperature
            21: 230,  # Voltage
        }

        serial = "EVC-001"

        await ge_cloud.publish_evc_data(serial, evc_data)

        # Verify entities were created with correct names and attributes
        expected_entities = {
            "sensor.predbat_gecloud_evc-001_evc_current_import": {"state": 16.5, "friendly_name": "EV Charger Current Import", "unit": "A", "device_class": "current"},
            "sensor.predbat_gecloud_evc-001_evc_current_offered": {"state": 32.0, "friendly_name": "EV Charger Current Offered", "unit": "A", "device_class": "current"},
            "sensor.predbat_gecloud_evc-001_evc_energy_active_import_register": {"state": 150.5, "friendly_name": "EV Charger Total Import", "unit": "kWh", "device_class": "energy"},
            "sensor.predbat_gecloud_evc-001_evc_frequency": {"state": 50.0, "friendly_name": "EV Charger Frequency", "unit": "Hz", "device_class": "frequency"},
            "sensor.predbat_gecloud_evc-001_evc_power_active_import": {"state": 7200, "friendly_name": "EV Charger Import Power", "unit": "W", "device_class": "power"},
            "sensor.predbat_gecloud_evc-001_evc_power_factor": {"state": 0.95, "friendly_name": "EV Charger Power Factor", "unit": "*", "device_class": "power_factor"},
            "sensor.predbat_gecloud_evc-001_evc_power_offered": {"state": 7400, "friendly_name": "EV Charger Power Offered", "unit": "W", "device_class": "power"},
            "sensor.predbat_gecloud_evc-001_evc_soc": {"state": 75, "friendly_name": "EV Charger State of Charge", "unit": "%", "device_class": "battery"},
            "sensor.predbat_gecloud_evc-001_evc_temperature": {"state": 28.5, "friendly_name": "EV Charger Temperature", "unit": "°C", "device_class": "temperature"},
            "sensor.predbat_gecloud_evc-001_evc_voltage": {"state": 230, "friendly_name": "EV Charger Voltage", "unit": "V", "device_class": "voltage"},
        }

        for entity_id, expected in expected_entities.items():
            if entity_id not in ge_cloud.dashboard_items:
                print("ERROR: Entity {} not created".format(entity_id))
                return 1

            item = ge_cloud.dashboard_items[entity_id]
            if item["state"] != expected["state"]:
                print("ERROR: Entity {} has state {}, expected {}".format(entity_id, item["state"], expected["state"]))
                return 1

            attrs = item["attributes"]
            if attrs["friendly_name"] != expected["friendly_name"]:
                print("ERROR: Entity {} has friendly_name '{}', expected '{}'".format(entity_id, attrs["friendly_name"], expected["friendly_name"]))
                return 1

            if attrs["unit_of_measurement"] != expected["unit"]:
                print("ERROR: Entity {} has unit '{}', expected '{}'".format(entity_id, attrs["unit_of_measurement"], expected["unit"]))
                return 1

            if attrs["device_class"] != expected["device_class"]:
                print("ERROR: Entity {} has device_class '{}', expected '{}'".format(entity_id, attrs["device_class"], expected["device_class"]))
                return 1

        # Test with empty data
        ge_cloud.dashboard_items.clear()
        await ge_cloud.publish_evc_data(serial, {})

        if len(ge_cloud.dashboard_items) != 0:
            print("ERROR: Expected no entities for empty data, got {}".format(len(ge_cloud.dashboard_items)))
            return 1

        # Test with unknown measurand (should be ignored)
        ge_cloud.dashboard_items.clear()
        await ge_cloud.publish_evc_data(serial, {999: 123.45})

        if len(ge_cloud.dashboard_items) != 0:
            print("ERROR: Unknown measurand should be ignored, got {} entities".format(len(ge_cloud.dashboard_items)))
            return 1

        return 0

    return run_async(test())


def _test_async_automatic_config(my_predbat):
    """What the previous automatic configuration binds for each GE Cloud layout (the plan check_automatic_config() compares against), and the live settings async_automatic_config() still writes itself"""

    async def test():
        ge = MockGECloudDirect()
        ge.config_args = {}

        # Test 1: Single battery with all features
        ge.settings = {
            "battery001": {
                "reg1": {"name": "Inverter_Charge_Power_Percentage"},
                "reg2": {"name": "Pause_Battery"},
                "reg3": {"name": "Pause_Battery_Start_Time"},
                "reg4": {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit"},
                "reg5": {"name": "Enable_Eco_Mode"},
                "reg6": {"name": "Battery_Charge_Power"},
                "reg7": {"name": "Battery_Discharge_Power"},
                "reg8": {"name": "Battery_Reserve_Percent_Limit"},
                "reg9": {"name": "AC_Charge_Upper_Percent_Limit"},
                "reg10": {"name": "Inverter_Discharge_Power_Percentage"},
            }
        }

        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        # Verify basic configuration
        assert bound.get("inverter_type") == ["GEC"], "inverter_type should be set to GEC"
        assert bound.get("num_inverters") == 1, "num_inverters should be 1"
        assert "ge_cloud_serial" not in ge.config_args, "ge_cloud_serial is not written: GE Cloud Data takes its serial from discovery"
        assert bound.get("givtcp_rest") is None, "givtcp_rest should be None"

        # Verify eco mode toggle is configured as inverter_mode
        assert bound.get("inverter_mode") == ["switch.predbat_gecloud_battery001_enable_eco_mode"], "inverter_mode should point to eco toggle switch"

        # Verify sensor entities
        assert bound.get("load_today") == ["sensor.predbat_gecloud_battery001_consumption_total"]
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total"]
        assert bound.get("export_today") == ["sensor.predbat_gecloud_battery001_grid_export_total"]
        assert bound.get("pv_today") == ["sensor.predbat_gecloud_battery001_solar_total"]
        assert bound.get("battery_power") == ["sensor.predbat_gecloud_battery001_battery_power"]
        assert bound.get("pv_power") == ["sensor.predbat_gecloud_battery001_solar_power"]
        assert bound.get("load_power") == ["sensor.predbat_gecloud_battery001_consumption_power"]
        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power"]
        assert bound.get("soc_percent") == ["sensor.predbat_gecloud_battery001_battery_percent"]

        # Verify control entities
        assert bound.get("charge_rate") == ["number.predbat_gecloud_battery001_battery_charge_power"]
        assert bound.get("discharge_rate") == ["number.predbat_gecloud_battery001_battery_discharge_power"]
        assert bound.get("reserve") == ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"]
        assert bound.get("charge_limit") == ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"]
        assert bound.get("charge_limit_enable") is None, "charge_limit_enable should be None when enable register is absent"

        # Verify time controls
        assert bound.get("charge_start_time") == ["select.predbat_gecloud_battery001_ac_charge_1_start_time"]
        assert bound.get("charge_end_time") == ["select.predbat_gecloud_battery001_ac_charge_1_end_time"]
        assert bound.get("discharge_start_time") == ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"]
        assert bound.get("discharge_end_time") == ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"]

        # Verify feature flags
        assert bound.get("pause_mode") == ["select.predbat_gecloud_battery001_pause_battery"], "pause_mode should be set"
        assert bound.get("pause_start_time") == ["select.predbat_gecloud_battery001_pause_battery_start_time"], "pause_start_time should be set"
        assert bound.get("pause_end_time") == ["select.predbat_gecloud_battery001_pause_battery_end_time"], "pause_end_time should be set"
        assert bound.get("discharge_target_soc") == ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"], "discharge_target_soc should be set"
        # When both the direct power register and the percentage register exist, the power register
        # is the control and the percentage must not be configured (it would clamp the power setting).
        assert bound.get("charge_rate_percent") is None, "charge_rate_percent should be None when battery_charge_power is present"
        assert bound.get("discharge_rate_percent") is None, "discharge_rate_percent should be None when battery_discharge_power is present"

        # Test 2: Battery without optional features
        ge.config_args = {}
        ge.settings = {"battery002": {}}

        devices = {"ems": None, "gateway": None, "battery": ["battery002"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("pause_mode") is None, "pause_mode should be None when feature not detected"
        assert bound.get("pause_start_time") is None, "pause_start_time should be None"
        assert bound.get("pause_end_time") is None, "pause_end_time should be None"
        assert bound.get("discharge_target_soc") is None, "discharge_target_soc should be None"
        assert bound.get("charge_rate_percent") is None, "charge_rate_percent should be None"
        assert bound.get("discharge_rate_percent") is None, "discharge_rate_percent should be None"
        assert bound.get("inverter_mode") is None, "inverter_mode should be None when eco toggle switch is not available"

        # Test 3: Multiple batteries with no battery_meters (default: split CT — no duplicate serials detected)
        # When battery_meters is absent, there are no duplicate serials, so has_shared_ct stays False
        # and all inverters' grid/load readings are used independently.
        ge.config_args = {}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("num_inverters") == 2, "num_inverters should be 2"
        assert bound.get("inverter_type") == ["GEC", "GEC"], "inverter_type should have 2 entries"
        # Split CT: all batteries used for grid and load sensors
        assert bound.get("load_today") == ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"], "load_today should use all batteries (split CT)"
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"], "import_today should use all batteries (split CT)"
        assert bound.get("export_today") == ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"], "export_today should use all batteries (split CT)"
        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"], "grid_power should use all batteries (split CT)"
        assert bound.get("load_power") == ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"], "load_power should use all batteries (split CT)"
        # Per-inverter sensors should also use all batteries
        assert bound.get("pv_today") == ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"], "pv_today should use all batteries"
        assert bound.get("battery_power") == ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"], "battery_power should use all batteries"
        assert bound.get("inverter_mode") == ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"], "inverter_mode should have 2 eco toggle entries"

        # Test 3b: Multiple batteries with unique dedicated meters (independent CT clamps)
        # When each battery has a distinct dedicated meter serial, per-inverter readings are used.
        ge.config_args = {}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {
            "ems": None,
            "gateway": None,
            "battery": ["battery001", "battery002"],
            "battery_meters": {"battery001": [1001], "battery002": [1002]},
        }

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("num_inverters") == 2, "num_inverters should be 2 with unique meters"
        # Unique meters: all sensors use both batteries (no shared-CT fixup applied)
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"], "import_today should use both batteries when meters are unique"
        assert bound.get("export_today") == ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"], "export_today should use both batteries when meters are unique"
        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"], "grid_power should use both batteries when meters are unique"

        # Test 3c: Multiple batteries with shared/duplicate meter serial (same CT clamp explicitly detected)
        ge.config_args = {}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {
            "ems": None,
            "gateway": None,
            "battery": ["battery001", "battery002"],
            "battery_meters": {"battery001": [9999], "battery002": [9999]},  # same serial = shared meter
        }

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", 0], "grid_power should use first battery + zero when meter serial is shared"
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total"], "import_today should use first battery only when meter serial is shared"

        # Test 3e: ge_cloud_automatic_shared_ct=True forces shared CT even with no duplicate meter serials
        ge.config_args = {"ge_cloud_automatic_shared_ct": True}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {
            "ems": None,
            "gateway": None,
            "battery": ["battery001", "battery002"],
            "battery_meters": {"battery001": [1001], "battery002": [1002]},  # unique serials — would normally be split CT
        }

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", 0], "grid_power should use first battery + zero when ge_cloud_automatic_shared_ct overrides"
        assert bound.get("load_power") == ["sensor.predbat_gecloud_battery001_consumption_power", 0], "load_power should use first battery + zero when ge_cloud_automatic_shared_ct overrides"
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total"], "import_today should use first battery only when ge_cloud_automatic_shared_ct overrides"
        assert bound.get("export_today") == ["sensor.predbat_gecloud_battery001_grid_export_total"], "export_today should use first battery only when ge_cloud_automatic_shared_ct overrides"
        assert bound.get("load_today") == ["sensor.predbat_gecloud_battery001_consumption_total"], "load_today should use first battery only when ge_cloud_automatic_shared_ct overrides"

        # Test 3f: ge_cloud_automatic_split_ct=True forces split CT even with duplicate meter serials
        ge.config_args = {"ge_cloud_automatic_split_ct": True}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {
            "ems": None,
            "gateway": None,
            "battery": ["battery001", "battery002"],
            "battery_meters": {"battery001": [9999], "battery002": [9999]},  # duplicate serials — would normally be shared CT
        }

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"], "grid_power should use all batteries when ge_cloud_automatic_split_ct overrides"
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"], "import_today should use all batteries when ge_cloud_automatic_split_ct overrides"
        assert bound.get("export_today") == ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"], "export_today should use all batteries when ge_cloud_automatic_split_ct overrides"
        assert bound.get("load_today") == ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"], "load_today should use all batteries when ge_cloud_automatic_split_ct overrides"

        # Test 3g: both override flags set — ge_cloud_automatic_split_ct takes priority
        ge.config_args = {"ge_cloud_automatic_shared_ct": True, "ge_cloud_automatic_split_ct": True}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}, "battery002": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {
            "ems": None,
            "gateway": None,
            "battery": ["battery001", "battery002"],
            "battery_meters": {"battery001": [1001], "battery002": [1002]},
        }

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("grid_power") == ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"], "split CT should win when both overrides are set"
        assert bound.get("import_today") == ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"], "import_today should use all batteries when split CT wins"

        # Test 3h: standalone PV inverter present, ge_cloud_automatic_split_pv unset (default False) — PV inverter excluded
        ge.config_args = {}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": ["pv001"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("pv_today") == ["sensor.predbat_gecloud_battery001_solar_total"], "pv_today should exclude standalone PV inverters by default"
        assert bound.get("pv_power") == ["sensor.predbat_gecloud_battery001_solar_power"], "pv_power should exclude standalone PV inverters by default"

        # Test 3i: standalone PV inverter present, ge_cloud_automatic_split_pv=True — PV inverter included
        ge.config_args = {"ge_cloud_automatic_split_pv": True}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_Eco_Mode"}}}

        devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": ["pv001"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("pv_today") == ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_pv001_solar_total"], "pv_today should include standalone PV inverters when ge_cloud_automatic_split_pv is set"
        assert bound.get("pv_power") == ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_pv001_solar_power"], "pv_power should include standalone PV inverters when ge_cloud_automatic_split_pv is set"

        # Test 3j: Three-phase alternative names should be auto-selected when default names do not exist
        ge.config_args = {}
        ge.settings = {
            "battery003": {
                "reg1": {"name": "Charge_Power_Rate"},
                "reg2": {"name": "Discharge_Power_Rate"},
                "reg3": {"name": "Battery_Reserve_Percent"},
                "reg4": {"name": "AC_Charge_1_Upper_SOC_Percent_Limit"},
                "reg5": {"name": "Enable_AC_Charge"},
                "reg6": {"name": "Enable_Force_Discharge"},
            }
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery003"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("charge_rate") is None
        assert bound.get("discharge_rate") is None
        assert bound.get("charge_rate_percent") == ["number.predbat_gecloud_battery003_charge_power_rate"]
        assert bound.get("discharge_rate_percent") == ["number.predbat_gecloud_battery003_discharge_power_rate"]
        assert bound.get("reserve") == ["number.predbat_gecloud_battery003_battery_reserve_percent"]
        assert bound.get("charge_limit") == ["number.predbat_gecloud_battery003_ac_charge_1_upper_soc_percent_limit"]
        assert bound.get("charge_limit_enable") is None, "charge_limit_enable should be None when enable register is absent"
        assert bound.get("scheduled_charge_enable") == ["switch.predbat_gecloud_battery003_enable_ac_charge"]
        assert bound.get("scheduled_discharge_enable") == ["switch.predbat_gecloud_battery003_enable_force_discharge"]
        assert bound.get("inverter_mode") is None, "inverter_mode should be None when eco toggle is not available"

        # Test 4: EMS configuration
        ge.config_args = {}
        ge.settings = {"ems001": {}, "battery001": {}}

        devices = {"ems": "ems001", "gateway": None, "battery": ["battery001"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("inverter_type") == ["GEE"], "inverter_type should be GEE for EMS"
        assert "ge_cloud_serial" not in ge.config_args and "ge_cloud_data" not in ge.config_args, "neither is written for an EMS: GE Cloud Data declines behind it from discovery"
        assert "GECloud: EMS detected, using EMS for control" in ge.log_messages, "the EMS is still logged"

        # EMS-specific controls
        assert bound.get("charge_start_time") == ["select.predbat_gecloud_ems001_charge_start_time_slot_1"]
        assert bound.get("charge_end_time") == ["select.predbat_gecloud_ems001_charge_end_time_slot_1"]
        # No idle window on an EMS: its discharge slot 1 stays 00:00-23:59 (GEE has_idle_time is False)
        assert "idle_start_time" not in bound and "idle_end_time" not in bound, "an EMS's discharge slot 1 is never bound as the idle window"
        assert bound.get("charge_limit") == ["number.predbat_gecloud_ems001_charge_soc_percent_limit_1"]
        assert bound.get("discharge_start_time") == ["select.predbat_gecloud_ems001_export_start_time_slot_1"]
        assert bound.get("discharge_end_time") == ["select.predbat_gecloud_ems001_export_end_time_slot_1"]

        # EMS-specific sensors
        assert bound.get("load_today") == ["sensor.predbat_gecloud_ems001_consumption_derived_today"], "EMS load_today is the energy balance, not consumption_total which counts battery grid charging as load"
        assert bound.get("pv_today") == ["sensor.predbat_gecloud_ems001_solar_total"]
        assert bound.get("import_today") == ["sensor.predbat_gecloud_ems001_grid_import_total"]
        assert bound.get("export_today") == ["sensor.predbat_gecloud_ems001_grid_export_total"]
        assert bound.get("battery_power") == ["sensor.predbat_gecloud_ems001_battery_power"]
        assert bound.get("pv_power") == ["sensor.predbat_gecloud_ems001_solar_power"]
        assert bound.get("load_power") == ["sensor.predbat_gecloud_ems001_consumption_power"]
        assert bound.get("grid_power") == ["sensor.predbat_gecloud_ems001_grid_power"]

        # Test 5: Multiple batteries with gateway (should use gateway as control)
        ge.config_args = {}
        ge.settings = {"gateway001": {}, "battery001": {}, "battery002": {}}

        devices = {"ems": None, "gateway": "gateway001", "battery": ["battery001", "battery002"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("num_inverters") == 1, "num_inverters should be 1 when using gateway"
        assert bound.get("load_today") == ["sensor.predbat_gecloud_gateway001_consumption_total"], "Should use gateway for control"

        # Test 6: No battery devices (should log error and return)
        ge.config_args = {}
        devices = {"ems": None, "gateway": None, "battery": []}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert len(ge.config_args) == 0, "config_args should be empty when no batteries"

        # Test 7: None devices (should log error and return)
        ge.config_args = {}
        await ge.async_automatic_config(None)

        assert len(ge.config_args) == 0, "config_args should be empty when devices is None"

        # GE Cloud configures only through discovery: with no coordinator here it bound nothing itself, and said so once
        _assert_no_binding_written(ge)
        assert ge.log_messages.count(NO_COORDINATOR_WARNING) == 1, ge.log_messages

        # Test 8: EMS with multiple inverters
        ge.config_args = {}
        ge.settings = {"ems001": {}, "battery001": {}, "battery002": {}}

        devices = {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"]}

        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        assert bound.get("num_inverters") == 2, "num_inverters should be 2 for EMS with multiple batteries"
        assert bound.get("inverter_type") == ["GEE", "GEE"], "inverter_type should have 2 GEE entries"
        # EMS produces data for all inverters, so additional inverters get 0
        assert bound.get("battery_power") == ["sensor.predbat_gecloud_ems001_battery_power", 0], "Second inverter should get 0 for battery_power"
        assert bound.get("pv_power") == ["sensor.predbat_gecloud_ems001_solar_power", 0], "Second inverter should get 0 for pv_power"

        # Test 9: charge_limit_enable entity configuration
        # Test 9a: battery with Enable_AC_Charge_Upper_Percent_Limit register -> primary switch entity
        ge.config_args = {}
        ge.settings = {
            "battery001": {
                "reg1": {"name": "AC_Charge_Upper_Percent_Limit"},
                "reg2": {"name": "Enable_AC_Charge_Upper_Percent_Limit"},
            }
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)
        assert bound.get("charge_limit") == ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"], "charge_limit should use primary register"
        assert bound.get("charge_limit_enable") == ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"], "charge_limit_enable should use primary enable switch"

        # Test 9b: battery with Enable_AC_Charge_1_Upper_SOC_Percent_Limit (alternative) -> fallback entity
        ge.config_args = {}
        ge.settings = {
            "battery002": {
                "reg1": {"name": "AC_Charge_1_Upper_SOC_Percent_Limit"},
                "reg2": {"name": "Enable_AC_Charge_1_Upper_SOC_Percent_Limit"},
            }
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery002"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)
        assert bound.get("charge_limit") == ["number.predbat_gecloud_battery002_ac_charge_1_upper_soc_percent_limit"], "charge_limit should use alternative register"
        assert bound.get("charge_limit_enable") == ["switch.predbat_gecloud_battery002_enable_ac_charge_1_upper_soc_percent_limit"], "charge_limit_enable should use alternative enable switch"

        # Test 9c: multi-battery system where each battery uses the primary enable switch
        ge.config_args = {}
        ge.settings = {
            "battery001": {
                "reg1": {"name": "AC_Charge_Upper_Percent_Limit"},
                "reg2": {"name": "Enable_AC_Charge_Upper_Percent_Limit"},
            },
            "battery002": {
                "reg1": {"name": "AC_Charge_Upper_Percent_Limit"},
                "reg2": {"name": "Enable_AC_Charge_Upper_Percent_Limit"},
            },
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)
        assert bound.get("charge_limit_enable") == [
            "switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit",
            "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit",
        ], "charge_limit_enable should have one entry per battery"

        # Test 9d: battery with charge limit register but no enable register -> charge_limit_enable is None
        ge.config_args = {}
        ge.settings = {
            "battery001": {
                "reg1": {"name": "AC_Charge_Upper_Percent_Limit"},
            }
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)
        assert bound.get("charge_limit") == ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"]
        assert bound.get("charge_limit_enable") is None, "charge_limit_enable should be None when enable register is absent"

        # Test 10: a manually-configured inverter_mode in apps.yaml must survive auto-config when no
        # eco-mode register exists to auto-discover (GH#5056). inverter_mode is bound via
        # set_arg_auto(..., overwrite=False), the same precedent as export_limit (GH#4494/#4978), so a
        # real apps.yaml value must win rather than being deleted by set_arg(None). Populating
        # args_from_apps_yaml (not just config_args) is what actually exercises the overwrite=False
        # branch - without it set_arg_auto sees no user-configured value and behaves like plain set_arg.
        manual_inverter_mode = "switch.my_manual_inverter_mode"
        ge.config_args = {"inverter_mode": manual_inverter_mode}
        ge.base.args_from_apps_yaml = {"inverter_mode": manual_inverter_mode}
        ge.settings = {"battery001": {}}
        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)
        assert bound.get("inverter_mode") == manual_inverter_mode, "manually configured inverter_mode should survive auto-config when no eco toggle switch is discovered"
        _assert_no_binding_written(ge)

        return 0

    return run_async(test())


def _discovery_component(devices, settings=None, info=None, automatic=True):
    """
    A MockGECloudDirect wired so a real `run(seconds=0, first=True)` cycle exercises the real
    build_discovery()/report_discovery() call inside run()'s one-shot block, without touching the
    network - mirroring `_test_run_method`'s mocking of every API-facing call. This drives an
    actual run() cycle rather than calling build_discovery() directly, since exercising only the
    ordering between self.settings/self.info being populated and the discovery report firing is
    exactly what a direct call would sidestep (the ordering bug the GivTCP reporter hit).

    Callers run the cycle themselves (`run_async(component.run(seconds=0, first=True))`) so a
    test can install further overrides - a failing build_discovery(), say - before it runs.
    """
    settings = settings or {}
    info = info or {}
    ge = MockGECloudDirect()
    ge.automatic = automatic

    async def mock_get_account():
        """Stand in for the account fetch - the discovery report does not depend on it."""
        return {}

    async def mock_publish_account(account):
        """No-op account publish."""
        return None

    async def mock_get_devices():
        """Return the fixture's devices dict, standing in for the real GE Cloud device scan."""
        return devices

    async def mock_get_evc_devices():
        """No EV chargers in these fixtures."""
        return []

    async def mock_get_inverter_status(device, previous):
        """No live status needed for the discovery report."""
        return {}

    async def mock_publish_status(device, status):
        """No-op status publish."""
        return None

    async def mock_get_inverter_meter(device, previous):
        """No live meter reading needed for the discovery report."""
        return {}

    async def mock_publish_meter(device, meter):
        """No-op meter publish."""
        return None

    async def mock_get_device_info(device, previous):
        """Return this device's fixture info blob, the same shape self.info[device] holds for real."""
        return info.get(device, {})

    async def mock_publish_info(device, device_info):
        """No-op info publish."""
        return None

    async def mock_get_inverter_settings(device, first=False, previous=None):
        """Return this device's fixture register settings, the same shape self.settings[device] holds for real."""
        return settings.get(device, {})

    async def mock_publish_registers(device, registers):
        """No-op register publish."""
        return None

    async def mock_automatic_config(devices_dict):
        """No-op automatic_config - out of scope for a discovery-reporting test."""
        return None

    async def mock_enable_default_options(device, registers):
        """No-op default-options reset - out of scope for a discovery-reporting test."""
        return False

    ge.async_get_account = mock_get_account
    ge.publish_account = mock_publish_account
    ge.async_get_devices = mock_get_devices
    ge.async_get_evc_devices = mock_get_evc_devices
    ge.async_get_inverter_status = mock_get_inverter_status
    ge.publish_status = mock_publish_status
    ge.async_get_inverter_meter = mock_get_inverter_meter
    ge.publish_meter = mock_publish_meter
    ge.async_get_device_info = mock_get_device_info
    ge.publish_info = mock_publish_info
    ge.async_get_inverter_settings = mock_get_inverter_settings
    ge.publish_registers = mock_publish_registers
    ge.async_automatic_config = mock_automatic_config
    ge.enable_default_options = mock_enable_default_options
    return ge


# What a 3-phase GIV-3HY lists (#5082): percentage rates, no battery charge power and no Battery Pause
GRID_CHARGE_ONLY_REGISTERS = {
    1: {"name": "Charge Power Rate", "validation_rules": ["between:1,100"], "validation": "", "value": 100},
    2: {"name": "Discharge Power Rate", "validation_rules": ["between:1,100"], "validation": "", "value": 100},
    3: {"name": "Enable Force Discharge", "validation_rules": ["boolean"], "validation": "", "value": False},
}


def _test_grid_charge_only(my_predbat):
    """The percentage charge rate entity is marked grid_charge_only only when the device has neither Battery Pause nor a battery charge power register (#5082)."""
    from gecloud import charge_rate_grid_only

    for names, expect in (
        (["charge_power_rate", "discharge_power_rate"], True),
        (["inverter_charge_power_percentage"], True),
        # "discharge_power_rate" contains "charge_power_rate" and is not a charge rate
        (["discharge_power_rate"], False),
        (["charge_power_rate", "battery_charge_power"], False),
        (["charge_power_rate", "pause_battery"], False),
        (["battery_charge_power", "pause_battery"], False),
        ([], False),
    ):
        if charge_rate_grid_only(names) is not expect:
            print("ERROR: charge_rate_grid_only({}) expected {}".format(names, expect))
            return 1

    async def test():
        ge_cloud = MockGECloudDirect()
        registers = copy.deepcopy(GRID_CHARGE_ONLY_REGISTERS)
        ge_cloud.settings["test123"] = registers
        await ge_cloud.publish_registers("test123", registers)
        charge = ge_cloud.dashboard_items["number.predbat_gecloud_test123_charge_power_rate"]["attributes"]
        discharge = ge_cloud.dashboard_items["number.predbat_gecloud_test123_discharge_power_rate"]["attributes"]
        if charge.get("grid_charge_only") is not True or charge.get("unit_of_measurement") != "%":
            print("ERROR: expected the percentage charge rate to be marked grid_charge_only, got {}".format(charge))
            return 1
        if "grid_charge_only" in discharge:
            print("ERROR: the discharge rate must not be marked grid_charge_only, got {}".format(discharge))
            return 1

        # A single register refresh still sees the whole device, so the mark survives it
        ge_cloud.dashboard_items.clear()
        await ge_cloud.publish_registers("test123", registers, select_key=1)
        charge = ge_cloud.dashboard_items["number.predbat_gecloud_test123_charge_power_rate"]["attributes"]
        if charge.get("grid_charge_only") is not True:
            print("ERROR: expected the mark to survive a single register refresh, got {}".format(charge))
            return 1

        # With Battery Pause the freeze is carried by the pause, so the rate is not marked
        ge_cloud = MockGECloudDirect()
        registers = copy.deepcopy(GRID_CHARGE_ONLY_REGISTERS)
        registers[4] = {"name": "Pause Battery", "validation_rules": ["in:0,1,2,3"], "validation": "", "value": 0}
        ge_cloud.settings["test123"] = registers
        await ge_cloud.publish_registers("test123", registers)
        charge = ge_cloud.dashboard_items["number.predbat_gecloud_test123_charge_power_rate"]["attributes"]
        if "grid_charge_only" in charge:
            print("ERROR: a device with Battery Pause must not be marked grid_charge_only, got {}".format(charge))
            return 1
        return 0

    return run_async(test())


def _test_build_discovery_grid_charge_only(my_predbat):
    """The discovery record drops support_discharge_freeze for a device whose registers cannot hold a Freeze Export, and keeps it once Battery Pause is there (#5082)."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    info = {"battery001": {"info": {"model": "GIV-3HY-11", "max_charge_rate": 11000, "battery": {"nominal_capacity": 100, "nominal_voltage": 51.2}}, "firmware_version": {"ARM": 616, "DSP": 616}}}
    for extra, expect in (({}, False), ({4: {"name": "Pause Battery"}}, True)):
        settings = {"battery001": copy.deepcopy(GRID_CHARGE_ONLY_REGISTERS)}
        settings["battery001"].update(extra)
        ge = _discovery_component(devices, settings=settings, info=info)
        reports = []
        ge.report_discovery = lambda report: reports.append(report)

        result = run_async(ge.run(seconds=0, first=True))

        assert result is True, "run() should succeed"
        capabilities = reports[0]["inverters"][0]["capabilities"]
        assert len(capabilities) == 7 and capabilities["support_discharge_freeze"] is expect, (extra, capabilities)
        assert capabilities["support_charge_freeze"] is True, capabilities
    # The override is on a copy of the type's row
    from gecloud import GE_CLOUD_CAPABILITIES

    assert GE_CLOUD_CAPABILITIES["GEC"]["support_discharge_freeze"] is True
    return 0


def _test_build_discovery_battery_only_direct(my_predbat):
    """A single battery with no gateway or EMS yields one direct-composition inverter record."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    settings = {"battery001": {"reg1": {"name": "Battery_Charge_Power"}, "reg2": {"name": "Battery_Discharge_Power"}}}
    info = {"battery001": {"info": {"model": "GIV-HY5.0", "max_charge_rate": 3600, "battery": {"nominal_capacity": 100, "nominal_voltage": 51.2}}, "firmware_version": {"ARM": 616, "DSP": 616}}}
    ge = _discovery_component(devices, settings=settings, info=info)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True, "run() should succeed"
    assert len(reports) == 1, "Expected exactly one discovery report from the first run() cycle, got {}".format(len(reports))
    report = reports[0]
    assert report["automatic"] is True
    assert len(report["inverters"]) == 1, "Expected exactly one inverter record"
    record = report["inverters"][0]
    assert record["device_id"] == "gecloud:battery001"
    assert record["composition"] == "direct"
    assert record["inverter_type"] == "GEC"
    assert set(record["functions"]) == {"solar", "battery"}, "functions should be solar and battery"
    assert record["hardware_ids"] == {"serial": "battery001"}
    assert len(record["capabilities"]) == 7 and record["capabilities"]["support_discharge_freeze"] is True, record["capabilities"]
    assert record["entities"]["charge_rate"] == {"entity_id": "number.predbat_gecloud_battery001_battery_charge_power", "access": "rw", "unit": "W"}, "the direct power register should be the charge_rate control"
    assert record["info"]["model"] == "GIV-HY5.0"
    assert record["ratings"]["battery_rate_max"] == 3600
    assert "measures_meter" not in record, "no meter serial was reported for this device"
    print("PASS: battery-only fixture yields one direct-composition inverter record")
    return 0


def _test_build_discovery_gateway_composition(my_predbat):
    """A gateway fronting two batteries collapses to one gateway record, with both battery serials in `serials`."""
    devices = {"ems": None, "gateway": "gateway001", "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    settings = {"gateway001": {"reg1": {"name": "Pause_Battery"}}}
    ge = _discovery_component(devices, settings=settings)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    assert len(reports) == 1
    inverters = reports[0]["inverters"]
    assert len(inverters) == 1, "The gateway should collapse both batteries into one record, got {}".format(inverters)
    record = inverters[0]
    assert record["device_id"] == "gecloud:gateway001"
    assert record["composition"] == "gateway"
    assert record["serials"] == ["battery001", "battery002"], "the fronted battery serials should be recorded structurally"
    assert record["entities"]["pause_mode"]["entity_id"] == "select.predbat_gecloud_gateway001_pause_battery", "entities should be chosen from the gateway's own settings"
    print("PASS: a gateway fronting multiple batteries yields one gateway-composition record")
    return 0


def _test_build_discovery_ems_composition(my_predbat):
    """An EMS device yields one record per original battery, each carrying composition 'ems' and inverter_type 'GEE'."""
    devices = {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    settings = {"battery001": {}, "battery002": {}}
    ge = _discovery_component(devices, settings=settings)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    inverters = reports[0]["inverters"]
    assert len(inverters) == 2, "EMS composition does not collapse the per-battery records"
    for record in inverters:
        assert record["composition"] == "ems"
        assert record["inverter_type"] == "GEE"
        assert "serials" not in record, "EMS composition does not front other serials the way gateway does"
    print("PASS: an EMS device yields one 'ems'-composition record per original battery")
    return 0


def _test_build_discovery_pv_only_devices(my_predbat):
    """A sensor-only PV device yields a record with functions == ['solar'] and no inverter_type."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": ["pv001"], "battery_meters": {}}
    settings = {"battery001": {}}
    info = {"pv001": {"info": {"model": "GIV-PV"}}}
    ge = _discovery_component(devices, settings=settings, info=info, automatic=False)
    # ge_cloud_automatic_split_pv only changes whether async_automatic_config() wires the PV
    # device's entities into apps.yaml - build_discovery() reports it regardless, since the
    # catalogue describes hardware that is physically there, not how apps.yaml happens to be
    # wired. Set here purely to match the real-world scenario the brief describes.
    ge.config_args["ge_cloud_automatic_split_pv"] = True
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    inverters = reports[0]["inverters"]
    assert len(inverters) == 2, "Expected one battery record and one PV-only record"
    pv_record = next(record for record in inverters if record["device_id"] == "gecloud:pv001")
    assert pv_record["functions"] == ["solar"], "a PV-only device should carry only the solar function"
    assert "inverter_type" not in pv_record, "a PV-only device has no inverter_type"
    assert pv_record["composition"] == "direct"
    assert pv_record["info"]["model"] == "GIV-PV"
    # The coordinator's duplicate_serial observation reads hardware_ids, so a PV-only device that
    # lost its serial would silently drop out of that check.
    assert pv_record["hardware_ids"] == {"serial": "pv001"}, "a PV-only device must carry its own serial: {}".format(pv_record.get("hardware_ids"))
    battery_record = next(record for record in inverters if record["device_id"] == "gecloud:battery001")
    assert battery_record["functions"] == ["solar", "battery"]
    print("PASS: a PV-only device yields a solar-only record with no inverter_type")
    return 0


def _test_build_discovery_shared_meter(my_predbat):
    """
    Two devices sharing a meter serial both carry the same measures_meter cross-link.

    `meters` stays empty: a CT clamp is not a utility supply point (no direction, no MPAN, no
    tariff), so build_discovery() never fabricates a meters-section record for it - see
    _meter_cross_link. The cross-link is real, useful information on its own even with
    nothing (yet) on the other end of it.
    """
    devices = {
        "ems": None,
        "gateway": None,
        "battery": ["battery001", "battery002"],
        "pv": [],
        "battery_meters": {"battery001": [9999], "battery002": [9999]},
    }
    settings = {"battery001": {}, "battery002": {}}
    ge = _discovery_component(devices, settings=settings)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    report = reports[0]
    inverters = report["inverters"]
    assert len(inverters) == 2
    measures = {record["device_id"]: record.get("measures_meter") for record in inverters}
    assert measures["gecloud:battery001"] == measures["gecloud:battery002"], "shared-CT devices should report the same meter"
    assert measures["gecloud:battery001"] == "gecloud:meter:9999"
    assert report["meters"] == [], "a CT clamp is not a utility supply point - no meters record should be fabricated for it"
    print("PASS: two devices sharing a meter serial carry the same measures_meter; meters stays empty")
    return 0


def _test_build_discovery_unique_meters(my_predbat):
    """Two devices with distinct dedicated meter serials get distinct measures_meter cross-links, and meters stays empty."""
    devices = {
        "ems": None,
        "gateway": None,
        "battery": ["battery001", "battery002"],
        "pv": [],
        "battery_meters": {"battery001": [1001], "battery002": [1002]},
    }
    settings = {"battery001": {}, "battery002": {}}
    ge = _discovery_component(devices, settings=settings)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    report = reports[0]
    measures = {record["device_id"]: record.get("measures_meter") for record in report["inverters"]}
    assert measures["gecloud:battery001"] == "gecloud:meter:1001"
    assert measures["gecloud:battery002"] == "gecloud:meter:1002"
    assert report["meters"] == [], "a CT clamp is not a utility supply point - no meters record should be fabricated for it"
    print("PASS: distinct meter serials yield distinct measures_meter cross-links; meters stays empty")
    return 0


def _test_build_discovery_reports_regardless_of_automatic(my_predbat):
    """The discovery report fires whether or not self.automatic is set, and records the flag either way."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    settings = {"battery001": {}}
    automatic_calls = []

    ge = _discovery_component(devices, settings=settings, automatic=False)

    async def mock_automatic_config(devices_dict):
        """Track whether async_automatic_config() actually ran."""
        automatic_calls.append(devices_dict)

    ge.async_automatic_config = mock_automatic_config
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True
    assert automatic_calls == [], "async_automatic_config() must not run when self.automatic is False"
    assert len(reports) == 1, "the discovery report must still fire when self.automatic is False"
    assert reports[0]["automatic"] is False
    assert len(reports[0]["inverters"]) == 1
    print("PASS: build_discovery() reports regardless of self.automatic, recording the flag")
    return 0


def _test_build_discovery_round_trips_through_the_coordinator(my_predbat):
    """
    Feeding build_discovery()'s real run()-cycle output through the real Coordinator keeps every
    field it was meant to carry - nothing intended for a typed container is silently dropped by
    validation.
    """
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {"battery001": [9999]}}
    settings = {
        "battery001": {
            "reg1": {"name": "Battery_Charge_Power"},
            "reg2": {"name": "Battery_Discharge_Power"},
            "reg3": {"name": "Pause_Battery"},
            "reg4": {"name": "Pause_Battery_Start_Time"},
            "reg5": {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit"},
        }
    }
    info = {"battery001": {"info": {"model": "GIV-HY5.0", "max_charge_rate": 3600, "battery": {"nominal_capacity": 100, "nominal_voltage": 51.2}}, "firmware_version": {"ARM": 616, "DSP": 616}}}
    ge = _discovery_component(devices, settings=settings, info=info)
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))
    assert result is True
    report = reports[0]
    original = report["inverters"][0]

    coordinator = Coordinator(SharedMockBase())
    coordinator.report("gecloud", report)
    cleaned = coordinator.reports["gecloud"]
    record = cleaned["inverters"][0]

    # Nothing intended for a typed container was silently dropped by validation.
    assert record["device_id"] == original["device_id"] == "gecloud:battery001"
    assert record["inverter_type"] == "GEC"
    assert record["composition"] == "direct"
    assert set(record["functions"]) == {"solar", "battery"}
    assert record["capabilities"] == original["capabilities"] and len(record["capabilities"]) == 7
    assert record["entities"] == original["entities"], "every entity descriptor should survive validation"
    assert {"charge_rate", "pause_mode", "pause_start_time", "discharge_target_soc"} <= set(record["entities"])
    assert record["hardware_ids"] == {"serial": "battery001"}
    assert record["info"]["model"] == "GIV-HY5.0"
    assert record["info"]["firmware"] == "ARM 616 DSP 616"
    assert record["ratings"]["soc_max"] == original["ratings"]["soc_max"]
    assert record["ratings"]["battery_rate_max"] == 3600
    assert record["measures_meter"] == "gecloud:meter:9999"
    # A dangling cross-link, not a fabricated supply-point record - see _meter_cross_link.
    # The coordinator only ever keys "meters" in when there is at least one record for it.
    assert cleaned.get("meters", []) == []
    print("PASS: build_discovery() round-trips through the real Coordinator with nothing dropped")
    return 0


def _test_report_discovery_failure_does_not_degrade_component_health(my_predbat):
    """
    A bug in build_discovery() must not propagate out of run() or withhold the success timestamp.

    An observer must never be able to degrade the health of the thing it observes: without the
    guard in run(), an exception here would skip update_success_timestamp() below it and leave
    self.api_started False for the whole cycle, pushing an otherwise-healthy component towards
    unhealthy over a bug in a side-channel report. It also must never reach base.had_errors: that
    flag makes update_pred() skip record_status() and suppress the run notification, so a bug in
    this purely observational side channel must be visible only in the log.
    """
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    settings = {"battery001": {}}
    ge = _discovery_component(devices, settings=settings)
    ge.build_discovery = MagicMock(side_effect=Exception("boom"))

    result = run_async(ge.run(seconds=0, first=True))

    assert result is True, "a discovery-reporting bug must not fail the whole run() call"
    assert ge.last_success_timestamp is not None, "the success timestamp must still be recorded"
    assert any("failed to report discovery" in message for message in ge.log_messages), "the failure should be logged"
    assert getattr(ge.base, "had_errors", False) is False, "a discovery-reporting bug must not degrade Predbat's own status - see update_pred()'s had_errors branch"
    assert ge._discovery_report is None, "a failed report must not be marked as reported"
    print("PASS: a build_discovery() failure is contained, not left to degrade the component")
    return 0


def _test_discovery_report_retries_after_a_failure(my_predbat):
    """
    A discovery-report failure is retried on a later cycle, not lost for the life of the process.

    async_automatic_config() is unguarded, so an exception there propagates out of run(), is
    caught by ComponentBase.start()'s outer handler, and crucially skips "first = False" - which
    is what gives IT a genuine retry. The discovery report does the opposite by design: the guard
    swallows the exception so run() still returns True. But "first" is a start()-local that flips
    to False forever the moment run() returns True, and "if first:" is the only place
    async_automatic_config() (and, before this fix, the discovery report) was ever called from -
    so without a marker compared outside that gate, a report that fails exactly once would be
    lost for the life of the process even once the underlying bug or data problem clears up.

    refresh_discovery() rebuilds the report and compares it against the last one filed on every
    pass through the settings block (not gated on "first"), and leaves the marker unmoved on the
    failure path, so a failed attempt is retried on the very next such cycle - simulated here by
    calling run() a second time with first=False, exactly as ComponentBase would once run() has
    ever returned True.
    """
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    settings = {"battery001": {}}
    ge = _discovery_component(devices, settings=settings)
    real_build_discovery = ge.build_discovery
    ge.build_discovery = MagicMock(side_effect=Exception("boom"))
    reports = []
    ge.report_discovery = lambda report: reports.append(report)

    result = run_async(ge.run(seconds=0, first=True))
    assert result is True, "a discovery-reporting bug must not fail the whole run() call"
    assert reports == [], "no report should have been recorded on the failing cycle"
    assert ge._discovery_report is None, "a failed report must not be marked as reported"

    # The bug is fixed; the next cycle - first=False, matching every call after run() has ever
    # returned True - retries and succeeds, even though "if first:" itself never runs again.
    ge.build_discovery = real_build_discovery
    result = run_async(ge.run(seconds=600, first=False))

    assert result is True
    assert len(reports) == 1, "the retried report should now succeed"
    assert ge._discovery_report == reports[0], "the marker should hold the report that was actually filed"
    print("PASS: a build_discovery() failure is retried on a later, non-first cycle - not lost forever")
    return 0


# ---------------------------------------------------------------------------------------------
# Discovery record vocabulary (schema 2): entities, capabilities and ratings
# ---------------------------------------------------------------------------------------------

# Every control register async_automatic_config() looks for on a GivEnergy inverter
GEC_FULL_REGISTERS = {
    "reg1": {"name": "Enable_Eco_Mode"},
    "reg2": {"name": "Battery_Charge_Power"},
    "reg3": {"name": "Battery_Discharge_Power"},
    "reg4": {"name": "Battery_Reserve_Percent_Limit"},
    "reg5": {"name": "AC_Charge_Upper_Percent_Limit"},
    "reg6": {"name": "Enable_AC_Charge_Upper_Percent_Limit"},
    "reg7": {"name": "Enable_Force_Charge"},
    "reg8": {"name": "AC_Charge_Enable"},
    "reg9": {"name": "Enable_DC_Discharge"},
    "reg10": {"name": "Pause_Battery"},
    "reg11": {"name": "Pause_Battery_Start_Time"},
    "reg12": {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit"},
}

GEC_INFO = {"info": {"model": "GIV-HY5.0", "max_charge_rate": 3600, "battery": {"nominal_capacity": 186, "nominal_voltage": 51.2}}, "firmware_version": {"ARM": 616, "DSP": 616}}

# Spec D13: the record gives inverter_time the ISO format the sensor really publishes, while the GEC/GEE
# rows keep "%H:%M:%S" for installs that do not use this component
CLOCK_EXCEPTION = ("clock_time_format",)

# async_automatic_config() binds these for every device when ANY device reports the register; the
# record lists them only for a device that reports them itself (spec D10)
FLEET_GATED = ("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc", "charge_rate_percent", "discharge_rate_percent")


def _record_component(devices, settings, info=None, config=None):
    """A test-local GE Cloud component holding a discovered install, ready for build_discovery() and _capture_legacy()."""
    ge = MockGECloudDirect()
    ge.devices_dict = devices
    ge.settings = settings
    ge.info = info or {}
    ge.config_args = dict(config or {})
    return ge


def _agree_at(record, captured, index, missing=(), allowed_extra=()):
    """
    assert_record_agrees() and assert_record_binds_nothing_extra() for logical inverter `index` of a multi-device install.

    Some lists async_automatic_config() binds are shorter than the fleet (import_today on a shared
    CT or behind an EMS), and a None in a list means nothing is bound for that device: the record
    for this device must not carry either. `missing` names settings automatic_config() binds for
    this device that the record deliberately leaves out, because the device does not report them
    (spec D10); each must be absent. `allowed_extra` is passed to the reverse check.
    """
    entities = record.get("entities") or {}
    per_device = {}
    for setting, value in captured.items():
        if isinstance(value, list) and index >= len(value):
            assert setting not in entities, "{} is bound for {} devices only, so device {} must not carry it: {}".format(setting, len(value), index, entities[setting])
        elif isinstance(value, list) and value[index] is None:
            assert setting not in entities, "{} is bound to nothing for device {}, so the record must not carry it: {}".format(setting, index, entities[setting])
        elif setting in missing:
            assert setting not in entities, "device {} does not report {}, so its record must not carry it: {}".format(index, setting, entities[setting])
        else:
            per_device[setting] = value
    assert_record_agrees(record, per_device, index=index)
    assert_record_binds_nothing_extra(record, captured, index=index, allowed_extra=allowed_extra)


def _entity_ids(record):
    """Every entity id a record binds."""
    return {descriptor["entity_id"] for descriptor in (record.get("entities") or {}).values() if "entity_id" in descriptor}


def _test_discovery_ge_rows_soc_units(my_predbat):
    """GE Cloud binds soc_percent, so the GEC and GEE rows say "%" (spec D13); the GivTCP row is unchanged."""
    from config import INVERTER_DEF

    assert INVERTER_DEF["GEC"]["soc_units"] == "%" and INVERTER_DEF["GEE"]["soc_units"] == "%"
    assert INVERTER_DEF["GE"]["soc_units"] == "kWh"
    assert INVERTER_DEF["GEC"]["clock_time_format"] == INVERTER_DEF["GEE"]["clock_time_format"] == "%H:%M:%S", "clock_time_format rows stay as they are"
    print("PASS: GEC and GEE rows give soc_units %")
    return 0


def _test_discovery_record_complete_gec(my_predbat):
    """A single fully-featured GivEnergy inverter's record rebuilds the GEC row with no row to lean on."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {"battery001": [1001]}}
    ge = _record_component(devices, {"battery001": dict(GEC_FULL_REGISTERS)}, info={"battery001": GEC_INFO})
    records = validated_inverters(ge.build_discovery())
    assert len(records) == 1, records
    for record in records:
        if record.get("inverter_type"):
            assert_definition_complete(record, GECloudDirect.WRITE_AND_POLL_SLEEP, except_fields=CLOCK_EXCEPTION)
    record = records[0]
    assert record["capabilities"] == {
        "support_charge_freeze": True,
        "support_discharge_freeze": True,
        "support_feedin_first": False,
        "can_span_midnight": True,
        "charge_discharge_with_rate": False,
        "charge_control_immediate": False,
        "target_soc_used_for_discharge": False,
    }, record["capabilities"]
    assert record["entities"]["inverter_mode"] == {"entity_id": "switch.predbat_gecloud_battery001_enable_eco_mode", "access": "rw", "domain": "switch"}
    assert record["ratings"]["battery_rate_max"] == 3600 and record["ratings"]["soc_max"] == 9.52, record["ratings"]
    assert "max_charge_w" not in record["ratings"] and "battery_kwh" not in record["ratings"]
    print("PASS: GEC record rebuilds its row")
    return 0


def _test_discovery_record_clock_format_is_true(my_predbat):
    """inverter_time's format parses the timestamp the GE Cloud time sensor actually publishes."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    ge = _record_component(devices, {"battery001": {}})
    record = validated_inverters(ge.build_discovery())[0]
    run_async(ge.publish_status("battery001", {"time": "2026-08-22T18:21:41Z"}))
    published = ge.dashboard_items[record["entities"]["inverter_time"]["entity_id"]]["state"]
    parsed = datetime.strptime(published, record["entities"]["inverter_time"]["format"])
    assert parsed == datetime(2026, 8, 22, 18, 21, 41, tzinfo=timezone.utc), parsed
    print("PASS: inverter_time format parses the published sensor")
    return 0


def _test_discovery_record_agrees_gec(my_predbat):
    """Every setting async_automatic_config() binds for a single inverter is in its record, and nothing more - with a real upper-case serial."""
    serial = "SA2243G277"
    devices = {"ems": None, "gateway": None, "battery": [serial], "pv": [], "battery_meters": {serial: [1001]}}
    ge = _record_component(devices, {serial: dict(GEC_FULL_REGISTERS)}, info={serial: GEC_INFO})
    record = validated_inverters(ge.build_discovery())[0]
    captured = _capture_legacy(ge)
    assert captured["scheduled_charge_enable"] == ["switch.predbat_gecloud_SA2243G277_enable_force_charge"], "fixture should exercise the multi-candidate choice"
    assert_record_agrees(record, captured, index=0)
    assert_record_binds_nothing_extra(record, captured, index=0)
    assert record["entities"]["scheduled_charge_enable"]["entity_id"] == "switch.predbat_gecloud_SA2243G277_enable_force_charge"
    assert_definition_complete(record, GECloudDirect.WRITE_AND_POLL_SLEEP, except_fields=CLOCK_EXCEPTION)
    print("PASS: GEC record agrees with async_automatic_config()")
    return 0


def _test_discovery_record_two_devices(my_predbat):
    """
    Two inverters give two records whose entity ids differ by device, each describing its own device
    (spec D10). automatic_config()'s "any device has it" gate binds the pause and discharge-target
    entities on the second device although it has no such registers; the record does not. The
    percentage rate controls are bound per device by both: the second device has no power register,
    so it gets its percentage rate while the first keeps its power register (#5359).
    """
    devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {"battery001": [1001], "battery002": [1002]}}
    settings = {
        "battery001": dict(GEC_FULL_REGISTERS),
        "battery002": {
            "reg1": {"name": "Inverter_Charge_Power_Percentage"},
            "reg2": {"name": "Inverter_Discharge_Power_Percentage"},
            "reg3": {"name": "Battery_Reserve_Percent"},
            "reg4": {"name": "AC_Charge_1_Upper_SOC_Percent_Limit"},
            "reg5": {"name": "Enable_AC_Charge"},
        },
    }
    ge = _record_component(devices, settings, info={"battery001": GEC_INFO, "battery002": GEC_INFO})
    records = validated_inverters(ge.build_discovery())
    assert [record["device_id"] for record in records] == ["gecloud:battery001", "gecloud:battery002"]
    assert not (_entity_ids(records[0]) & _entity_ids(records[1])), "the two records must not share an entity"
    captured = _capture_legacy(ge)
    _agree_at(records[0], captured, 0)
    _agree_at(records[1], captured, 1, missing=("pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"))
    assert captured["pause_mode"][1] == "select.predbat_gecloud_battery002_pause_battery", "automatic_config's fleet gate binds pause on the second device"
    assert captured["charge_rate_percent"] == [None, "number.predbat_gecloud_battery002_inverter_charge_power_percentage"], "the percentage charge rate is bound for the device with no power register only"
    assert captured["discharge_rate_percent"] == [None, "number.predbat_gecloud_battery002_inverter_discharge_power_percentage"], "the percentage discharge rate likewise"
    assert captured["charge_rate"][1] is None and captured["charge_rate"][0] is not None, "the power register is bound for the device that has it only"
    second = records[1]["entities"]
    assert second["reserve"]["entity_id"] == "number.predbat_gecloud_battery002_battery_reserve_percent", "the per-device candidate choice"
    assert second["scheduled_charge_enable"]["entity_id"] == "switch.predbat_gecloud_battery002_enable_ac_charge"
    assert second["charge_rate_percent"]["entity_id"] == "number.predbat_gecloud_battery002_inverter_charge_power_percentage"
    assert "inverter_mode" not in second and "pause_mode" not in second and "charge_rate" not in second
    assert "battery_temperature_history" in records[0]["entities"] and "battery_temperature_history" not in second
    definition, _, _ = inverter_definition(records[1], GECloudDirect.WRITE_AND_POLL_SLEEP)
    assert definition["has_timed_pause"] is False and definition["output_charge_control"] == "power", definition
    print("PASS: two devices give two per-device records with distinct entity ids")
    return 0


def _test_discovery_record_shared_ct(my_predbat):
    """On a shared CT the second inverter reads grid and load as a fixed 0 and carries no import/export totals."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {"battery001": [9999], "battery002": [9999]}}
    settings = {"battery001": dict(GEC_FULL_REGISTERS), "battery002": dict(GEC_FULL_REGISTERS)}
    ge = _record_component(devices, settings)
    records = validated_inverters(ge.build_discovery())
    captured = _capture_legacy(ge)
    for index, record in enumerate(records):
        _agree_at(record, captured, index)
    second = records[1]["entities"]
    assert second["grid_power"] == {"value": 0, "access": "r"} and second["load_power"] == {"value": 0, "access": "r"}, second
    assert "import_today" not in second and "export_today" not in second and "load_today" not in second
    ge.config_args["ge_cloud_automatic_split_ct"] = True
    split = validated_inverters(ge.build_discovery())[1]["entities"]
    assert split["grid_power"]["entity_id"] == "sensor.predbat_gecloud_battery002_grid_power", "the split-CT override keeps per-device readings"
    print("PASS: shared CT records mirror automatic_config's single-source binding")
    return 0


def _test_discovery_record_ems(my_predbat):
    """Behind an EMS every record is GEE, rebuilds the GEE row, and binds the EMS's own schedule entities."""
    devices = {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    settings = {"battery001": dict(GEC_FULL_REGISTERS), "battery002": dict(GEC_FULL_REGISTERS)}
    ge = _record_component(devices, settings)
    records = validated_inverters(ge.build_discovery())
    for record in records:
        assert record["inverter_type"] == "GEE"
        assert_definition_complete(record, GECloudDirect.WRITE_AND_POLL_SLEEP, except_fields=CLOCK_EXCEPTION)
    captured = _capture_legacy(ge)
    for index, record in enumerate(records):
        _agree_at(record, captured, index)
    first, second = records[0]["entities"], records[1]["entities"]
    assert "idle_start_time" not in first and "idle_end_time" not in first, "an EMS's discharge slot 1 is never bound as the idle window"
    assert second["charge_limit"]["entity_id"] == "number.predbat_gecloud_ems001_charge_soc_percent_limit_1"
    # Bound by the EMS's own setting names as the GE Cloud API reports them ("%" published as "percent"): a name
    # that misses the "%" binds an entity that is never published, so the reserve reads None and every write fails
    for setting, ge_name in (("reserve", "Discharge SOC % Limit 1"), ("discharge_target_soc", "Export SOC % Limit 1")):
        for entities in (first, second):
            assert entities[setting]["entity_id"] == "number.predbat_gecloud_ems001_" + regname_to_ha(ge_name), "{} bound to {}".format(setting, entities[setting]["entity_id"])
    assert first["battery_power"]["entity_id"] == "sensor.predbat_gecloud_ems001_battery_power"
    assert second["battery_power"] == {"value": 0, "access": "r"}
    for dummied in ("scheduled_charge_enable", "scheduled_discharge_enable", "pause_mode", "inverter_mode"):
        assert dummied not in first, "{} is dummied by the GEE row".format(dummied)
    assert records[0]["capabilities"]["charge_control_immediate"] is True and records[0]["capabilities"]["can_span_midnight"] is False
    print("PASS: EMS records rebuild GEE and agree with automatic_config")
    return 0


def _test_discovery_record_gateway(my_predbat):
    """A gateway fronting two batteries is one record, bound to the gateway's own registers."""
    devices = {"ems": None, "gateway": "gateway001", "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    ge = _record_component(devices, {"gateway001": dict(GEC_FULL_REGISTERS)})
    records = validated_inverters(ge.build_discovery())
    assert len(records) == 1
    assert_definition_complete(records[0], GECloudDirect.WRITE_AND_POLL_SLEEP, except_fields=CLOCK_EXCEPTION)
    captured = _capture_legacy(ge)
    assert_record_agrees(records[0], captured, index=0)
    assert_record_binds_nothing_extra(records[0], captured, index=0)
    assert records[0]["entities"]["charge_limit"]["entity_id"] == "number.predbat_gecloud_gateway001_ac_charge_upper_percent_limit"
    print("PASS: gateway record rebuilds GEC and agrees")
    return 0


def _test_discovery_record_percentage_rate(my_predbat):
    """A model with only percentage rate registers records charge_rate_percent, not a W charge_rate, and still rebuilds the GEC row."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    registers = {key: register for key, register in GEC_FULL_REGISTERS.items() if register["name"] not in ("Battery_Charge_Power", "Battery_Discharge_Power")}
    registers["reg13"] = {"name": "Inverter_Charge_Power_Percentage"}
    registers["reg14"] = {"name": "Inverter_Discharge_Power_Percentage"}
    ge = _record_component(devices, {"battery001": registers})
    record = validated_inverters(ge.build_discovery())[0]
    captured = _capture_legacy(ge)
    assert_record_agrees(record, captured, index=0)
    assert_record_binds_nothing_extra(record, captured, index=0)
    entities = record["entities"]
    assert "charge_rate" not in entities and "discharge_rate" not in entities
    assert entities["charge_rate_percent"] == {"entity_id": "number.predbat_gecloud_battery001_inverter_charge_power_percentage", "access": "rw", "unit": "%"}
    assert entities["discharge_rate_percent"]["entity_id"] == "number.predbat_gecloud_battery001_inverter_discharge_power_percentage"
    assert_definition_complete(record, GECloudDirect.WRITE_AND_POLL_SLEEP, except_fields=CLOCK_EXCEPTION)
    print("PASS: percentage-rate model records charge_rate_percent and rebuilds GEC")
    return 0


def _test_discovery_record_export_limit_share(my_predbat):
    """The site export limit is each logical inverter's equal share, the value publish_site_export_limit() publishes."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    ge = _record_component(devices, {"battery001": {}, "battery002": {}})
    records = validated_inverters(ge.build_discovery())
    assert all("export_limit" not in record.get("ratings", {}) and "export_limit" not in record["entities"] for record in records), "no site limit, no export_limit"
    ge.site_export_limit = 5000
    ge.site_inverters = ["battery001", "battery002"]
    records = validated_inverters(ge.build_discovery())
    run_async(ge.publish_site_export_limit("battery001"))
    published = ge.dashboard_items["sensor.predbat_gecloud_battery001_export_limit"]["state"]
    assert records[0]["ratings"]["export_limit"] == published == 2500, (records[0]["ratings"], published)
    assert records[1]["ratings"]["export_limit"] == 2500
    assert records[0]["entities"]["export_limit"] == {"entity_id": "sensor.predbat_gecloud_battery001_export_limit", "access": "r"}
    captured = _capture_legacy(ge)
    assert_record_agrees(records[0], captured, index=0)
    assert_record_binds_nothing_extra(records[0], captured, index=0)
    print("PASS: export_limit rating is the published per-inverter share")
    return 0


def _test_discovery_record_load_today_ignored(my_predbat):
    """ge_cloud_load_today_ignore is a user opt-out: automatic_config binds no load_today, but the record still carries it (spec D11)."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {}}
    ge = _record_component(devices, {"battery001": {}}, config={"ge_cloud_load_today_ignore": True})
    record = validated_inverters(ge.build_discovery())[0]
    assert record["entities"]["load_today"] == {"entity_id": "sensor.predbat_gecloud_battery001_consumption_total", "access": "r"}
    captured = _capture_legacy(ge)
    assert "load_today" not in captured
    assert_record_agrees(record, captured, index=0)
    assert_record_binds_nothing_extra(record, captured, index=0, allowed_extra=("load_today",))
    print("PASS: load_today stays in the record despite ge_cloud_load_today_ignore")
    return 0


def _test_discovery_record_pv_only_carries_generation(my_predbat):
    """
    A sensor-only PV device carries its pv_power and pv_today as read-only entities - the ids
    automatic_config() binds for it under ge_cloud_automatic_split_pv - and no inverter_type or
    capabilities (spec D12). Without the split-PV setting the record still carries them (D11).
    """
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": ["pv001"], "battery_meters": {}}
    for split_pv in (True, False):
        ge = _record_component(devices, {"battery001": {}}, info={"pv001": {"info": {"model": "GIV-PV"}}}, config={"ge_cloud_automatic_split_pv": split_pv})
        records = validated_inverters(ge.build_discovery())
        pv_record = next(record for record in records if record["device_id"] == "gecloud:pv001")
        assert "inverter_type" not in pv_record and "capabilities" not in pv_record, pv_record
        assert pv_record["entities"] == {
            "pv_power": {"entity_id": "sensor.predbat_gecloud_pv001_solar_power", "access": "r"},
            "pv_today": {"entity_id": "sensor.predbat_gecloud_pv001_solar_total", "access": "r"},
        }, pv_record["entities"]
        captured = _capture_legacy(ge)
        if split_pv:
            assert captured["pv_power"][1] == pv_record["entities"]["pv_power"]["entity_id"]
            assert captured["pv_today"][1] == pv_record["entities"]["pv_today"]["entity_id"]
        else:
            assert len(captured["pv_power"]) == 1, "without split PV automatic_config binds the battery inverter only"
    print("PASS: PV-only record carries pv_power and pv_today, no inverter_type or capabilities")
    return 0


# ---------------------------------------------------------------------------------------------
# The automatic configuration, pinned before it was split into _legacy_bindings() and the live
# remainder: the golden values now pin that plan, the live writes and the log order
# ---------------------------------------------------------------------------------------------

# A battery without the power-rate, pause and discharge-target registers: it has only the percentage rates
GEC_MIXED_REGISTERS = dict(
    {key: register for key, register in GEC_FULL_REGISTERS.items() if register["name"] not in ("Battery_Charge_Power", "Battery_Discharge_Power", "Pause_Battery", "Pause_Battery_Start_Time", "DC_Discharge_1_Lower_SOC_Percent_Limit")},
    reg13={"name": "Inverter_Charge_Power_Percentage"},
    reg14={"name": "Inverter_Discharge_Power_Percentage"},
)

GEC_AC_INFO = {"info": {"model": "GIV-AC3.0", "max_charge_rate": 3000}}


def _automatic_config_layouts():
    """{name: (devices, settings, info, config, apps_yaml, site)}: the device layouts the automatic configuration golden test pins."""
    full = dict(GEC_FULL_REGISTERS)

    def two(meters, b1=None, b2=None, serials=("battery001", "battery002")):
        """Two batteries with the given meter serial lists."""
        first, second = serials
        devices = {"ems": None, "gateway": None, "battery": [first, second], "pv": [], "battery_meters": {first: meters[0], second: meters[1]} if meters is not None else {}}
        return devices, {first: dict(b1 or full), second: dict(b2 or full)}, {first: GEC_INFO, second: GEC_INFO}

    single = ({"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {"battery001": [1001]}}, {"battery001": dict(full)}, {"battery001": GEC_INFO})
    pv_only = ({"ems": None, "gateway": None, "battery": ["battery001"], "pv": ["pv001"], "battery_meters": {"battery001": [1001]}}, {"battery001": dict(full)}, {"battery001": GEC_INFO, "pv001": {"info": {"model": "GIV-PV"}}})
    gateway = ({"ems": None, "gateway": "gateway001", "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}, {"gateway001": dict(full)}, {"battery001": GEC_AC_INFO, "battery002": GEC_AC_INFO})
    ems = ({"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}, {"battery001": dict(full), "battery002": dict(full)}, {"battery001": GEC_INFO, "battery002": GEC_INFO})
    full_power_eco = (single[0], single[1], {"battery001": dict(GEC_INFO, flags=["full-power-discharge-in-eco-mode"])})
    site = (5000, ["battery001", "battery002"])
    kept = {"inverter_mode": "switch.my_inverter_mode", "export_limit": 3600}
    return {
        "single": single + ({}, {}, None),
        "two_meters": two(([1001], [1002])) + ({}, {}, None),
        "mixed_registers": two(([1001], [1002]), b2=GEC_MIXED_REGISTERS) + ({}, {}, None),
        "pv_only_split_off": pv_only + ({"ge_cloud_automatic_split_pv": False}, {}, None),
        "pv_only_split_on": pv_only + ({"ge_cloud_automatic_split_pv": True}, {}, None),
        "shared_meter": two(([9999], [9999])) + ({}, {}, None),
        "different_serials": two(([1001], [1002]), serials=("SA2243G277", "SA2243G278")) + ({}, {}, None),
        "no_meter_data": two(None) + ({}, {}, None),
        "shared_ct_override": two(([1001], [1002])) + ({"ge_cloud_automatic_shared_ct": True}, {}, None),
        "split_ct_override": two(([9999], [9999])) + ({"ge_cloud_automatic_split_ct": True}, {}, None),
        "both_ct_overrides": two(([9999], [9999])) + ({"ge_cloud_automatic_split_ct": True, "ge_cloud_automatic_shared_ct": True}, {}, None),
        "gateway": gateway + ({}, {}, None),
        "ems": ems + ({}, {}, None),
        "load_today_ignore": single + ({"ge_cloud_load_today_ignore": True}, {}, None),
        "load_today_ignore_shared_ct": two(([9999], [9999])) + ({"ge_cloud_load_today_ignore": True}, {}, None),
        "load_today_ignore_ems": ems + ({"ge_cloud_load_today_ignore": True}, {}, None),
        "site_export_limit": two(([1001], [1002])) + ({}, {}, site),
        "full_power_eco": full_power_eco + ({}, {}, None),
        "apps_yaml_kept": single + (dict(kept), dict(kept), (5000, ["battery001"])),
    }


def _layout_component(layout):
    """A test-local GE Cloud component holding one of _automatic_config_layouts()'s installs, with args and get_arg one dict as in Predbat."""
    devices, settings, info, config, apps_yaml, site = layout
    ge = _record_component(copy.deepcopy(devices), copy.deepcopy(settings), info=copy.deepcopy(info), config=copy.deepcopy(config))
    ge.args = ge.config_args
    ge.base.args_from_apps_yaml = copy.deepcopy(apps_yaml)
    if site is not None:
        ge.site_id = "site001"
        ge.site_export_limit, ge.site_inverters = site[0], list(site[1])
    return ge


def _automatic_config_outcome(layout):
    """
    What the automatic configuration does with one layout, on a base with no discovery coordinator.

    "captured": the previous automatic configuration's {setting: value} (_legacy_bindings(), which this
    golden test now pins) with any setting the run still writes itself at the value it was left at - none now:
    the golden's ge_cloud_serial and ge_cloud_data are no longer GE Cloud's to write (GOLDEN_RETIRED_SETTINGS). "auto": {setting: False} for each bound setting the old rules gave the
    user's apps.yaml value priority over (GE_CLOUD_KEEP_USER_SETTINGS, set_arg_auto(..., overwrite=False)).
    "kept": each arg that differs from the captured value once the bindings are applied by those rules to
    what the live run left (apply_legacy_bindings()), including the user's own kept ones and the config the
    layout started with. "logs" are the live run's. "hybrid" is the inverter_hybrid value the report's records
    decide (_records_hybrid()), which the golden switch value pins now that discovery, not GE Cloud, writes the
    switch. The run must write no inverter binding and no switch itself.
    """
    ge = _layout_component(layout)
    run_async(ge.async_automatic_config(ge.devices_dict))
    _assert_no_binding_written(ge)
    assert ge.base.ha_interface.external_states == {}, "GE Cloud wrote {} itself".format(ge.base.ha_interface.external_states)
    retired = [name for name in ge.set_arg_names if name in GOLDEN_RETIRED_SETTINGS]
    assert not retired, "GE Cloud Data reads these from discovery; GE Cloud wrote {}".format(retired)
    bound = ge._legacy_bindings(ge.devices_dict)
    captured = dict(bound)
    captured.update({name: ge.config_args.get(name) for name in ge.set_arg_names})
    auto = {setting: False for setting in bound if setting in GE_CLOUD_KEEP_USER_SETTINGS}
    final = apply_legacy_bindings(bound, ge.config_args, ge.base.args_from_apps_yaml)
    kept = {key: value for key, value in final.items() if key not in captured or captured[key] != value}
    return {"captured": captured, "auto": auto, "kept": kept, "logs": list(ge.log_messages), "hybrid": _records_hybrid(ge)}


def _records_hybrid(ge):
    """
    The inverter_hybrid value GE Cloud's records decide, through the real Coordinator's rule (hybrid_decision()).

    The report is filed as automatic on a thin coordinator (a log only, so it configures and writes nothing): the
    value is what discovery would set the switch to from these records, None when they leave it alone.
    """

    class _ThinBase:
        """A base with a log, no apps.yaml settings and no HA interface yet: the coordinator stores reports and writes nothing."""

        ha_interface = None

        def log(self, message):
            """Discard the coordinator's log."""

        def get_arg(self, name, default=None, **kwargs):
            """No apps.yaml settings: every read gives its default."""
            return default

    coordinator = Coordinator(_ThinBase())
    coordinator.report("GECloud", dict(ge.build_discovery(), automatic=True))
    return coordinator.hybrid_decision()[0]


# The golden logs' first line, and the line async_automatic_config() logs in its place now that discovery configures the inverters
GOLDEN_HEADER_BEFORE = "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control"
GOLDEN_HEADER_NOW = "GECloud: Discovery configures the inverters from this component's report; apps.yaml inverter entries are replaced"

# set_arg_auto's note that the user's own apps.yaml value is kept
KEPT_NOTE_PREFIX = "Info: apps.yaml sets '"

# The golden logs' line for GE Cloud's own inverter_hybrid write, which discovery now makes instead
GOLDEN_HYBRID_LOG_PREFIX = "GECloud: Detected inverter model "

# The settings the golden "captured" holds that are not bindings and that GE Cloud no longer writes: GE Cloud Data
# takes its serial, and whether the site is behind an EMS, from GE Cloud's discovery records
GOLDEN_RETIRED_SETTINGS = ("ge_cloud_serial", "ge_cloud_data")


def _live_captured(golden_captured):
    """The golden "captured" as the live run gives it now: without GOLDEN_RETIRED_SETTINGS, which GE Cloud no longer writes; every binding is the golden one."""
    return {key: value for key, value in golden_captured.items() if key not in GOLDEN_RETIRED_SETTINGS}


def _live_logs(golden_logs):
    """
    The golden log lines as the live run on a base with no coordinator gives them now.

    Exactly four changes, each following from GE Cloud configuring only through discovery (maintainer's
    decision, 14 Nov 2026): the first line is reworded, the no-coordinator warning follows the detected-features
    line, set_arg_auto's "keeping your apps.yaml setting" notes are left out - with no coordinator nothing
    is configured, so nothing is kept - and the "Detected inverter model" line is gone, since discovery sets the
    inverter_hybrid switch from the records and logs that itself. The kept notes are still pinned, word for word,
    on a coordinator run (_test_automatic_config_golden). Every other line, and the order, is the golden one.
    """
    lines = []
    for line in golden_logs:
        if line.startswith(KEPT_NOTE_PREFIX) or line.startswith(GOLDEN_HYBRID_LOG_PREFIX):
            continue
        lines.append(GOLDEN_HEADER_NOW if line == GOLDEN_HEADER_BEFORE else line)
        if line.startswith("GECloud: detected features - "):
            lines.append(NO_COORDINATOR_WARNING)
    return lines


def _test_automatic_config_golden(my_predbat):
    """The previous automatic configuration's bindings, log order and (from its records) switch value are unchanged for every layout; GE Cloud itself writes no binding, nor ge_cloud_serial or ge_cloud_data."""
    failed = 0
    layouts = _automatic_config_layouts()
    assert sorted(layouts) == sorted(AUTOMATIC_CONFIG_GOLDEN), "every layout has a golden outcome"
    for name, layout in layouts.items():
        outcome = _automatic_config_outcome(layout)
        expected = dict(AUTOMATIC_CONFIG_GOLDEN[name], captured=_live_captured(AUTOMATIC_CONFIG_GOLDEN[name]["captured"]), logs=_live_logs(AUTOMATIC_CONFIG_GOLDEN[name]["logs"]))
        for part in ("captured", "auto", "kept", "logs", "hybrid"):
            if outcome[part] != expected[part]:
                print("ERROR: layout {} {} differs:\n  got      {}\n  expected {}".format(name, part, outcome[part], expected[part]))
                failed = 1
        # The golden "keeping your apps.yaml setting" notes, none included, are logged as they were once the coordinator keeps the value
        notes = [line for line in AUTOMATIC_CONFIG_GOLDEN[name]["logs"] if line.startswith(KEPT_NOTE_PREFIX)]
        ge, _ = _switch_on_component(layout)
        run_async(ge.async_automatic_config(ge.devices_dict))
        logged = [line for line in ge.log_messages if line.startswith(KEPT_NOTE_PREFIX)]
        if logged != notes:
            print("ERROR: layout {} with a coordinator logged kept notes {}, expected {}".format(name, logged, notes))
            failed = 1
    if not failed:
        print("PASS: the automatic configuration is unchanged for {} layouts".format(len(layouts)))
    return failed


# Generated from the unmodified async_automatic_config() for each layout, before the split, when it still wrote its own bindings;
# "logs" is compared through _live_logs()
AUTOMATIC_CONFIG_GOLDEN = {
    "single": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "two_meters": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (meters are not duplicated)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "mixed_registers": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", None],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", None],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": [None, "number.predbat_gecloud_battery002_inverter_charge_power_percentage"],
            "discharge_rate_percent": [None, "number.predbat_gecloud_battery002_inverter_discharge_power_percentage"],
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: True, discharge power percent: True, pause battery: True, pause start time: True, discharge target soc: True, force charge: " "True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (meters are not duplicated)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "pv_only_split_off": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_automatic_split_pv": False},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "pv_only_split_on": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_pv001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_pv001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_automatic_split_pv": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "shared_meter": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", 0],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", 0],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: " "True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters sharing a single CT clamp detected (duplicate meter serials) — using first inverter only for grid and load measurements",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "different_serials": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_SA2243G277_enable_eco_mode", "switch.predbat_gecloud_SA2243G278_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_SA2243G277_consumption_total", "sensor.predbat_gecloud_SA2243G278_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_SA2243G277_grid_import_total", "sensor.predbat_gecloud_SA2243G278_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_SA2243G277_grid_export_total", "sensor.predbat_gecloud_SA2243G278_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_SA2243G277_battery_charge_power", "number.predbat_gecloud_SA2243G278_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_SA2243G277_max_charge_rate", "sensor.predbat_gecloud_SA2243G278_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_SA2243G277_battery_discharge_power", "number.predbat_gecloud_SA2243G278_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_SA2243G277_battery_power", "sensor.predbat_gecloud_SA2243G278_battery_power"],
            "load_power": ["sensor.predbat_gecloud_SA2243G277_consumption_power", "sensor.predbat_gecloud_SA2243G278_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_SA2243G277_grid_power", "sensor.predbat_gecloud_SA2243G278_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_SA2243G277_battery_percent", "sensor.predbat_gecloud_SA2243G278_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_SA2243G277_battery_size", "sensor.predbat_gecloud_SA2243G278_battery_size"],
            "reserve": ["number.predbat_gecloud_SA2243G277_battery_reserve_percent_limit", "number.predbat_gecloud_SA2243G278_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_SA2243G277_time", "sensor.predbat_gecloud_SA2243G278_time"],
            "charge_start_time": ["select.predbat_gecloud_SA2243G277_ac_charge_1_start_time", "select.predbat_gecloud_SA2243G278_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_SA2243G277_ac_charge_1_end_time", "select.predbat_gecloud_SA2243G278_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_SA2243G277_ac_charge_upper_percent_limit", "number.predbat_gecloud_SA2243G278_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_SA2243G277_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_SA2243G278_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_SA2243G277_dc_discharge_1_start_time", "select.predbat_gecloud_SA2243G278_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_SA2243G277_dc_discharge_1_end_time", "select.predbat_gecloud_SA2243G278_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_SA2243G277_enable_force_charge", "switch.predbat_gecloud_SA2243G278_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_SA2243G277_enable_dc_discharge", "switch.predbat_gecloud_SA2243G278_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_SA2243G277_battery_temperature", "sensor.predbat_gecloud_SA2243G278_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_SA2243G277_battery_dod_soh", "sensor.predbat_gecloud_SA2243G278_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_SA2243G277_max_inverter_rate", "sensor.predbat_gecloud_SA2243G278_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_SA2243G277_solar_total", "sensor.predbat_gecloud_SA2243G278_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_SA2243G277_solar_power", "sensor.predbat_gecloud_SA2243G278_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_SA2243G277_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_SA2243G277_pause_battery", "select.predbat_gecloud_SA2243G278_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_SA2243G277_pause_battery_start_time", "select.predbat_gecloud_SA2243G278_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_SA2243G277_pause_battery_end_time", "select.predbat_gecloud_SA2243G278_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_SA2243G277_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_SA2243G278_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "SA2243G277",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (meters are not duplicated)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "no_meter_data": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: " "True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (meters are not duplicated)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "shared_ct_override": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", 0],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", 0],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_automatic_shared_ct": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters sharing a single CT clamp detected (shared CT override) — using first inverter only for grid and load measurements",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "split_ct_override": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_automatic_split_ct": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (split CT override)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "both_ct_overrides": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_automatic_split_ct": True, "ge_cloud_automatic_shared_ct": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (split CT override)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "gateway": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_gateway001_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_gateway001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_gateway001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_gateway001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_gateway001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_gateway001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_gateway001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_gateway001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_gateway001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_gateway001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_gateway001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_gateway001_battery_size"],
            "reserve": ["number.predbat_gecloud_gateway001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_gateway001_time"],
            "charge_start_time": ["select.predbat_gecloud_gateway001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_gateway001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_gateway001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_gateway001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_gateway001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_gateway001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_gateway001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_gateway001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_gateway001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_gateway001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_gateway001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_gateway001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_gateway001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_gateway001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_gateway001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_gateway001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_gateway001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_gateway001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-AC3.0 indicates ac_coupled=True, setting switch.predbat_inverter_hybrid to off",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": False,
    },
    "ems": {
        "captured": {
            "inverter_type": ["GEE", "GEE"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_ems001_consumption_derived_today"],
            "import_today": ["sensor.predbat_gecloud_ems001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_ems001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_ems001_battery_power", 0],
            "load_power": ["sensor.predbat_gecloud_ems001_consumption_power", 0],
            "grid_power": ["sensor.predbat_gecloud_ems001_grid_power", 0],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_ems001_discharge_soc_percent_limit_1", "number.predbat_gecloud_ems001_discharge_soc_percent_limit_1"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_ems001_charge_start_time_slot_1", "select.predbat_gecloud_ems001_charge_start_time_slot_1"],
            "charge_end_time": ["select.predbat_gecloud_ems001_charge_end_time_slot_1", "select.predbat_gecloud_ems001_charge_end_time_slot_1"],
            "charge_limit": ["number.predbat_gecloud_ems001_charge_soc_percent_limit_1", "number.predbat_gecloud_ems001_charge_soc_percent_limit_1"],
            "charge_limit_enable": None,
            "discharge_start_time": ["select.predbat_gecloud_ems001_export_start_time_slot_1", "select.predbat_gecloud_ems001_export_start_time_slot_1"],
            "discharge_end_time": ["select.predbat_gecloud_ems001_export_end_time_slot_1", "select.predbat_gecloud_ems001_export_end_time_slot_1"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_ems001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_ems001_solar_power", 0],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_ems001_export_soc_percent_limit_1", "number.predbat_gecloud_ems001_export_soc_percent_limit_1"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "ems001",
            "ge_cloud_data": False,
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: EMS detected, using EMS for control",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        # Deliberately changed from the generated True: an EMS record is never hybrid (an EMS fronts AC-coupled
        # inverters), whatever the models behind it say - this layout puts hybrid models behind the EMS
        "hybrid": False,
    },
    "load_today_ignore": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_load_today_ignore": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "load_today_ignore_shared_ct": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", 0],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", 0],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_load_today_ignore": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, " "force charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Multiple inverters sharing a single CT clamp detected (duplicate meter serials) — using first inverter only for grid and load measurements",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "load_today_ignore_ems": {
        "captured": {
            "inverter_type": ["GEE", "GEE"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "import_today": ["sensor.predbat_gecloud_ems001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_ems001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_ems001_battery_power", 0],
            "load_power": ["sensor.predbat_gecloud_ems001_consumption_power", 0],
            "grid_power": ["sensor.predbat_gecloud_ems001_grid_power", 0],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_ems001_discharge_soc_percent_limit_1", "number.predbat_gecloud_ems001_discharge_soc_percent_limit_1"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_ems001_charge_start_time_slot_1", "select.predbat_gecloud_ems001_charge_start_time_slot_1"],
            "charge_end_time": ["select.predbat_gecloud_ems001_charge_end_time_slot_1", "select.predbat_gecloud_ems001_charge_end_time_slot_1"],
            "charge_limit": ["number.predbat_gecloud_ems001_charge_soc_percent_limit_1", "number.predbat_gecloud_ems001_charge_soc_percent_limit_1"],
            "charge_limit_enable": None,
            "discharge_start_time": ["select.predbat_gecloud_ems001_export_start_time_slot_1", "select.predbat_gecloud_ems001_export_start_time_slot_1"],
            "discharge_end_time": ["select.predbat_gecloud_ems001_export_end_time_slot_1", "select.predbat_gecloud_ems001_export_end_time_slot_1"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_ems001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_ems001_solar_power", 0],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_ems001_export_soc_percent_limit_1", "number.predbat_gecloud_ems001_export_soc_percent_limit_1"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "ems001",
            "ge_cloud_data": False,
        },
        "auto": {"inverter_mode": False},
        "kept": {"ge_cloud_load_today_ignore": True},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: EMS detected, using EMS for control",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        # Deliberately changed from the generated True: an EMS record is never hybrid (an EMS fronts AC-coupled
        # inverters), whatever the models behind it say - this layout puts hybrid models behind the EMS
        "hybrid": False,
    },
    "site_export_limit": {
        "captured": {
            "inverter_type": ["GEC", "GEC"],
            "num_inverters": 2,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total", "sensor.predbat_gecloud_battery002_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total", "sensor.predbat_gecloud_battery002_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total", "sensor.predbat_gecloud_battery002_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power", "number.predbat_gecloud_battery002_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate", "sensor.predbat_gecloud_battery002_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power", "number.predbat_gecloud_battery002_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power", "sensor.predbat_gecloud_battery002_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power", "sensor.predbat_gecloud_battery002_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power", "sensor.predbat_gecloud_battery002_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent", "sensor.predbat_gecloud_battery002_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size", "sensor.predbat_gecloud_battery002_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit", "number.predbat_gecloud_battery002_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time", "sensor.predbat_gecloud_battery002_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time", "select.predbat_gecloud_battery002_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time", "select.predbat_gecloud_battery002_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit", "number.predbat_gecloud_battery002_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit", "switch.predbat_gecloud_battery002_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time", "select.predbat_gecloud_battery002_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time", "select.predbat_gecloud_battery002_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge", "switch.predbat_gecloud_battery002_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature", "sensor.predbat_gecloud_battery002_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh", "sensor.predbat_gecloud_battery002_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate", "sensor.predbat_gecloud_battery002_max_inverter_rate"],
            "export_limit": ["sensor.predbat_gecloud_battery001_export_limit", "sensor.predbat_gecloud_battery002_export_limit"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total", "sensor.predbat_gecloud_battery002_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power", "sensor.predbat_gecloud_battery002_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery", "select.predbat_gecloud_battery002_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time", "select.predbat_gecloud_battery002_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time", "select.predbat_gecloud_battery002_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit", "number.predbat_gecloud_battery002_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False, "export_limit": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force " "charge: True",
            "GECloud: Auto-configured export_limit from site site001: 5000W shared across 2 logical inverter(s)",
            "GECloud: Multiple inverters detected, using all inverters for grid and load measurements (meters are not duplicated)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "full_power_eco": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": [None],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False},
        "kept": {},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: " "True",
            "GECloud: No site grid export limit found and none configured; set export_limit explicitly if your grid connection is capped below the inverter rating",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
    "apps_yaml_kept": {
        "captured": {
            "inverter_type": ["GEC"],
            "num_inverters": 1,
            "inverter_mode": ["switch.predbat_gecloud_battery001_enable_eco_mode"],
            "load_today": ["sensor.predbat_gecloud_battery001_consumption_total"],
            "import_today": ["sensor.predbat_gecloud_battery001_grid_import_total"],
            "export_today": ["sensor.predbat_gecloud_battery001_grid_export_total"],
            "charge_rate": ["number.predbat_gecloud_battery001_battery_charge_power"],
            "battery_rate_max": ["sensor.predbat_gecloud_battery001_max_charge_rate"],
            "discharge_rate": ["number.predbat_gecloud_battery001_battery_discharge_power"],
            "battery_power": ["sensor.predbat_gecloud_battery001_battery_power"],
            "load_power": ["sensor.predbat_gecloud_battery001_consumption_power"],
            "grid_power": ["sensor.predbat_gecloud_battery001_grid_power"],
            "soc_percent": ["sensor.predbat_gecloud_battery001_battery_percent"],
            "soc_max": ["sensor.predbat_gecloud_battery001_battery_size"],
            "reserve": ["number.predbat_gecloud_battery001_battery_reserve_percent_limit"],
            "inverter_time": ["sensor.predbat_gecloud_battery001_time"],
            "charge_start_time": ["select.predbat_gecloud_battery001_ac_charge_1_start_time"],
            "charge_end_time": ["select.predbat_gecloud_battery001_ac_charge_1_end_time"],
            "charge_limit": ["number.predbat_gecloud_battery001_ac_charge_upper_percent_limit"],
            "charge_limit_enable": ["switch.predbat_gecloud_battery001_enable_ac_charge_upper_percent_limit"],
            "discharge_start_time": ["select.predbat_gecloud_battery001_dc_discharge_1_start_time"],
            "discharge_end_time": ["select.predbat_gecloud_battery001_dc_discharge_1_end_time"],
            "scheduled_charge_enable": ["switch.predbat_gecloud_battery001_enable_force_charge"],
            "scheduled_discharge_enable": ["switch.predbat_gecloud_battery001_enable_dc_discharge"],
            "battery_temperature": ["sensor.predbat_gecloud_battery001_battery_temperature"],
            "battery_scaling": ["sensor.predbat_gecloud_battery001_battery_dod_soh"],
            "inverter_limit": ["sensor.predbat_gecloud_battery001_max_inverter_rate"],
            "export_limit": ["sensor.predbat_gecloud_battery001_export_limit"],
            "pv_today": ["sensor.predbat_gecloud_battery001_solar_total"],
            "pv_power": ["sensor.predbat_gecloud_battery001_solar_power"],
            "battery_temperature_history": "sensor.predbat_gecloud_battery001_battery_temperature",
            "pause_mode": ["select.predbat_gecloud_battery001_pause_battery"],
            "pause_start_time": ["select.predbat_gecloud_battery001_pause_battery_start_time"],
            "pause_end_time": ["select.predbat_gecloud_battery001_pause_battery_end_time"],
            "discharge_target_soc": ["number.predbat_gecloud_battery001_dc_discharge_1_lower_soc_percent_limit"],
            "charge_rate_percent": None,
            "discharge_rate_percent": None,
            "givtcp_rest": None,
            "ge_cloud_serial": "battery001",
        },
        "auto": {"inverter_mode": False, "export_limit": False},
        "kept": {"inverter_mode": "switch.my_inverter_mode", "export_limit": 3600},
        "logs": [
            "GECloud: Auto-configuring Predbat and not using apps.yaml entries for control",
            "GECloud: detected features - charge rate: True, discharge rate: True, charge power percent: False, discharge power percent: False, pause battery: True, pause start time: True, discharge target soc: True, force charge: " "True",
            "Info: apps.yaml sets 'inverter_mode: switch.my_inverter_mode' - keeping your apps.yaml setting rather than auto-discovering '['switch.predbat_gecloud_battery001_enable_eco_mode']'",
            "Info: apps.yaml sets 'export_limit: 3600' - keeping your apps.yaml setting rather than auto-discovering '['sensor.predbat_gecloud_battery001_export_limit']'",
            "GECloud: Auto-configured export_limit from site site001: 5000W shared across 1 logical inverter(s)",
            "GECloud: Detected inverter model GIV-HY5.0 indicates ac_coupled=False, setting switch.predbat_inverter_hybrid to on",
            "GECloud: Automatic configuration complete",
        ],
        "hybrid": True,
    },
}


# ---------------------------------------------------------------------------------------------
# GE Cloud opts in, the coordinator configures, check_automatic_config() compares
# ---------------------------------------------------------------------------------------------


def _switch_on_component(layout, apps_yaml=None):
    """
    (ge, base) for one layout through a real coordinator: the component on a stub base carrying the real
    Coordinator, registered as "GECloud", with args, get_arg and the component's own set_arg one dict.
    apps_yaml, when given, is the snapshot and the starting args; otherwise both start as the layout's config.
    """
    ge = _layout_component(layout)
    start = dict(ge.config_args)
    start.update(apps_yaml or layout[4] or {})
    return ge, _attach_coordinator(ge, start)


def _attach_coordinator(ge, start):
    """Move a MockGECloudDirect onto a stub base holding the real Coordinator, with args and the apps.yaml snapshot both `start`; returns the base."""
    from tests.test_discovery_automatic import _Base, _Components

    ha_interface = ge.base.ha_interface
    base = _Base(args=start, apps_yaml=dict(start))
    base.ha_interface = ha_interface
    ge.base = base
    ge.config_args = base.args
    ge.args = base.args
    ge.component_name = "GECloud"
    _Components(base, {"GECloud": ge})
    return base


def _map_register_entities(ge):
    """Fill register_entity_map as publish_registers() would, for every domain a register's entity could have."""
    for device, registers in ge.settings.items():
        for key, register in registers.items():
            for domain in ("number", "switch", "select"):
                ge.register_entity_map["{}.{}_gecloud_{}_{}".format(domain, ge.prefix, device, regname_to_ha(register["name"])).lower()] = {"device": device, "key": key}


def _apply_legacy(ge, bound, manual=None):
    """
    Write _legacy_bindings() output into args as the coordinator would place it behind `manual` slots.

    manual: {setting: value} for one manual slot 0 ahead of this component, or None for none. Per-slot
    lists are shifted one slot along; summed lists get the manual entry first; scalars are written as they are.
    """
    from bindings import SUMMED_SETTINGS

    for setting, value in bound.items():
        if setting == "num_inverters":
            continue
        if manual is not None and isinstance(value, list):
            value = [manual.get(setting)] + value if setting not in SUMMED_SETTINGS else ([manual[setting]] if setting in manual else []) + value
        if value is None:
            ge.config_args.pop(setting, None)
        else:
            ge.config_args[setting] = value


def _checker_lines(ge, level):
    """The checker's log lines at one level ("Warn" or "Info")."""
    return [line for line in ge.log_messages if line.startswith("{}: GECloud: discovery".format(level))]


def _test_legacy_bindings_is_pure(my_predbat):
    """_legacy_bindings() returns what the automatic configuration binds, less the live settings, and writes, logs and switches nothing."""
    failed = 0
    for name, layout in _automatic_config_layouts().items():
        ge = _layout_component(layout)
        # The golden capture of the previous automatic configuration's writes, less the settings that are not bindings
        expected = _live_captured(AUTOMATIC_CONFIG_GOLDEN[name]["captured"])
        ge = _layout_component(layout)
        before = copy.deepcopy(ge.config_args)

        def refuse(*args, **kwargs):
            """A pure function must not write."""
            raise AssertionError("_legacy_bindings() wrote {}".format(args))

        ge.set_arg = refuse
        ge.set_arg_auto = refuse
        bound = ge._legacy_bindings(ge.devices_dict)
        if bound != expected:
            print("ERROR: layout {} _legacy_bindings() differs:\n  got      {}\n  expected {}".format(name, bound, expected))
            failed = 1
        if ge.config_args != before or ge.log_messages or ge.base.ha_interface.external_states:
            print("ERROR: layout {} _legacy_bindings() changed args, logged or switched: {} {} {}".format(name, ge.config_args, ge.log_messages, ge.base.ha_interface.external_states))
            failed = 1
    if _layout_component(_automatic_config_layouts()["single"])._legacy_bindings(None) != {}:
        print("ERROR: no devices binds nothing")
        failed = 1
    if not failed:
        print("PASS: _legacy_bindings() is pure and matches the automatic configuration")
    return failed


def _switch_on_stubbed(layout):
    """
    Run async_automatic_config() with allow_automatic_config() stubbed to opt in.

    Returns (ge, written, calls): written is each setting set through set_arg or set_arg_auto, calls the
    order of the allow_automatic_config / refresh_discovery calls with the options passed.
    """
    ge = _layout_component(layout)
    written = []
    calls = []
    real_set_arg = ge.set_arg

    def recording_set_arg(arg, value, *args, **kwargs):
        """Note the setting, then apply it."""
        written.append(arg)
        return real_set_arg(arg, value)

    def allow(**kwargs):
        """Opt in, recording the options."""
        calls.append(("allow", kwargs))
        return True

    def refresh():
        """Record the report being filed."""
        calls.append(("refresh", None))

    ge.set_arg = recording_set_arg
    ge.set_arg_auto = recording_set_arg
    ge.allow_automatic_config = allow
    ge.refresh_discovery = refresh
    run_async(ge.async_automatic_config(ge.devices_dict))
    return ge, written, calls


def _test_switch_on_opts_in_and_writes_no_binding(my_predbat):
    """GE Cloud opts in, files its report at once and writes no binding, nor ge_cloud_serial or ge_cloud_data, but still logs."""
    from bindings import BINDING_SETTINGS

    failed = 0
    layouts = _automatic_config_layouts()
    ge, written, calls = _switch_on_stubbed(layouts["single"])
    bindings_written = [arg for arg in written if arg in BINDING_SETTINGS or arg in ("inverter_type", "num_inverters", "battery_temperature_history")]
    if bindings_written:
        print("ERROR: the opt-in path wrote bindings {}".format(bindings_written))
        failed = 1
    if "ge_cloud_serial" in ge.config_args or "ge_cloud_serial" in written:
        print("ERROR: GE Cloud Data takes its serial from discovery, so ge_cloud_serial should not be written, got {}".format(ge.config_args.get("ge_cloud_serial")))
        failed = 1
    if calls != [("allow", {"skip_settings": (), "keep_user_settings": ("inverter_mode", "export_limit"), "include_pv_only": False, "reset_settings": GE_CLOUD_RESET_SETTINGS}), ("refresh", None)]:
        print("ERROR: expected an opt-in with the default options and then the report filed, got {}".format(calls))
        failed = 1
    if ge.base.ha_interface.external_states or "GECloud: Automatic configuration complete" not in ge.log_messages:
        print("ERROR: the log lines are live and GE Cloud writes no inverter_hybrid switch (discovery does): {} {}".format(ge.base.ha_interface.external_states, ge.log_messages))
        failed = 1

    ge, written, calls = _switch_on_stubbed(layouts["ems"])
    if [arg for arg in written if arg in BINDING_SETTINGS or arg in ("inverter_type", "num_inverters")]:
        print("ERROR: the opt-in EMS path wrote bindings {}".format(written))
        failed = 1
    if [arg for arg in written if arg in ("ge_cloud_serial", "ge_cloud_data")] or "ge_cloud_serial" in ge.config_args or "ge_cloud_data" in ge.config_args:
        print("ERROR: behind an EMS GE Cloud Data declines from discovery, so neither ge_cloud_serial nor ge_cloud_data should be written, got {} {}".format(written, ge.config_args))
        failed = 1
    if "GECloud: EMS detected, using EMS for control" not in ge.log_messages:
        print("ERROR: the EMS should still be logged, got {}".format(ge.log_messages))
        failed = 1
    if not failed:
        print("PASS: GE Cloud opts in, files its report and writes no binding")
    return failed


def _test_no_coordinator_configures_nothing(my_predbat):
    """With no coordinator to opt in to, GE Cloud warns once, binds nothing itself, writes neither ge_cloud_serial nor ge_cloud_data and still logs."""
    layouts = _automatic_config_layouts()
    ge = _layout_component(layouts["ems"])
    assert ge.allow_automatic_config() is False, "a bare mock base has no coordinator"
    run_async(ge.async_automatic_config(ge.devices_dict))
    run_async(ge.async_automatic_config(ge.devices_dict))
    _assert_no_binding_written(ge)
    assert ge.log_messages.count(NO_COORDINATOR_WARNING) == 1, ge.log_messages
    assert "ge_cloud_serial" not in ge.config_args and "ge_cloud_data" not in ge.config_args, ge.config_args
    assert ge.log_messages.count("GECloud: EMS detected, using EMS for control") == 2, ge.log_messages
    assert ge.base.ha_interface.external_states == {}, "the inverter_hybrid switch is discovery's to write: {}".format(ge.base.ha_interface.external_states)
    assert not [line for line in ge.log_messages if line.startswith(KEPT_NOTE_PREFIX)], ge.log_messages
    print("PASS: with no coordinator GE Cloud warns once and configures nothing")
    return 0


def _test_discovery_review_lines(my_predbat):
    """
    The command-line review of a dummy two-inverter install configured through a real coordinator on the shared
    MockBase and CoordinatorHarness, as gecloud.py's harness runs it: the slot lines, the configuration lines and
    an expected difference, plus MockBase.set_arg's per-slot writes.
    """
    from gecloud import GE_CLOUD_INVERT_UNSET, GE_CLOUD_KNOWN_DIFFERENCES
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    # MockBase.set_arg follows Fetch.set_arg: an index pads with None, None deletes the whole key even with an index
    base = SharedMockBase()
    base.set_arg("charge_rate", "number.b", index=1)
    assert base.args["charge_rate"] == [None, "number.b"], base.args
    base.set_arg("charge_rate", "number.a", index=0)
    assert base.args["charge_rate"] == ["number.a", "number.b"], base.args
    base.set_arg("charge_rate", None, index=1)
    assert "charge_rate" not in base.args, base.args
    assert base.components is None and base.args_from_apps_yaml == {} and base.apps_yaml_override_warned == set()

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    start = copy.deepcopy(base.args)
    ge = GECloudDirect(base, ge_cloud_direct=True, api_key="test_api_key", automatic=True)
    ge.component_name = "gecloud"
    harness.register("gecloud", ge)
    devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {"battery001": [1001], "battery002": [1002]}}
    ge.devices_dict = devices
    ge.settings = {"battery001": dict(GEC_FULL_REGISTERS), "battery002": dict(GEC_MIXED_REGISTERS)}
    ge.info = {"battery001": GEC_INFO, "battery002": GEC_INFO}
    run_async(ge.async_automatic_config(devices))

    legacy_args = apply_legacy_bindings(ge._legacy_bindings(devices), start, base.args_from_apps_yaml)
    checker = [line for line in harness.log_lines if line.startswith(("Info: GECloud: discovery", "Warn: GECloud: discovery"))]
    lines = discovery_review_lines(ge._discovery_report, harness.coordinator.bindings, base.args, legacy_args, checker, harness.coordinator.hybrid_decision())

    headers = ["GE Cloud inverter records:", "Bindings:", "Inverter configuration:", "Site settings:", "Old against new:", "Checker:"]
    assert [line for line in lines if not line.startswith(" ")] == headers, lines
    # Both GIV-HY5.0 records are hybrid, so the site setting is on, naming the records that decide it
    assert lines[lines.index("Site settings:") + 1] == "  inverter_hybrid: on (gecloud:battery001, gecloud:battery002)", lines
    assert "  gecloud:battery001 inverter_type=GEC composition=direct serials=battery001" in lines, lines
    assert "    charge_rate_percent: number.predbat_gecloud_battery002_inverter_charge_power_percentage" in lines, lines
    assert "  slot 0 origin=discovered source=gecloud device_id=gecloud:battery001 inverter_type=GEC" in lines, lines
    assert "  slot 1 origin=discovered source=gecloud device_id=gecloud:battery002 inverter_type=GEC" in lines, lines
    assert "  num_inverters: 2" in lines and "  inverter_type: ['GEC', 'GEC']" in lines, lines
    assert "  charge_rate_percent: [None, 'number.predbat_gecloud_battery002_inverter_charge_power_percentage']" in lines, lines
    assert "  battery_temperature_history: sensor.predbat_gecloud_battery001_battery_temperature" in lines, lines
    pause = "  pause_mode: old ['select.predbat_gecloud_battery001_pause_battery', 'select.predbat_gecloud_battery002_pause_battery'] new ['select.predbat_gecloud_battery001_pause_battery'] (expected: {})".format(GE_CLOUD_KNOWN_DIFFERENCES["pause_mode"])
    assert pause in lines, lines
    assert not [line for line in lines if "UNEXPECTED" in line], lines
    # GE Cloud marks nothing inverted: each invert setting is written False per slot where the old configuration left it unset
    for setting in ("battery_power_invert", "grid_power_invert", "load_power_invert"):
        assert "  {}: [False, False]".format(setting) in lines, lines
        assert "  {}: old None new [False, False] (expected: {})".format(setting, GE_CLOUD_INVERT_UNSET) in lines, lines
    assert "  Info: GECloud: discovery configuration matches the previous automatic configuration apart from 4 known difference(s)" in lines, lines
    # battery002 binds no charge_rate: the list still has an entry for each slot, so inverter 1 reads None, not past its end
    assert base.args["charge_rate"] == ["number.predbat_gecloud_battery001_battery_charge_power", None], base.args.get("charge_rate")

    # A setting the inverter type dummies is expected, any other difference is not; and the empty cases say so
    lines = discovery_review_lines({}, None, {"inverter_type": ["GEE"], "soc_percent": ["sensor.new"]}, {"inverter_type": ["GEE"], "soc_percent": ["sensor.old"], "scheduled_charge_enable": ["switch.x"]}, [])
    assert "  scheduled_charge_enable: old ['switch.x'] new None (expected: inverter.py replaces it with a dummy for GEE)" in lines, lines
    assert "  soc_percent: old ['sensor.old'] new ['sensor.new'] (UNEXPECTED)" in lines, lines
    # Only unset against all-False is expected for an invert setting: a True, or a False that was True, is not
    lines = discovery_review_lines({}, None, {"grid_power_invert": [True], "load_power_invert": [False]}, {"load_power_invert": [True]}, [])
    assert "  grid_power_invert: old None new [True] (UNEXPECTED)" in lines and "  load_power_invert: old [True] new [False] (UNEXPECTED)" in lines, lines
    assert lines.count("  (none)") == 2 and "  (no line logged)" in lines, lines
    assert "  no difference" in discovery_review_lines(None, None, {"num_inverters": 1}, {"num_inverters": 1}), "equal configurations differ in nothing"
    # The site setting: off names the records that are not hybrid, and with no decision (or none passed) it is unchanged
    unchanged = "  inverter_hybrid: unchanged (no automatic inverter record says whether it is hybrid)"
    assert "  inverter_hybrid: off (gecloud:fd2445g166)" in discovery_review_lines({}, None, {}, {}, [], (False, ["gecloud:fd2445g166"])), "a record that is not hybrid turns it off"
    assert unchanged in discovery_review_lines({}, None, {}, {}, [], (None, [])) and unchanged in lines, "nothing known leaves it unchanged"
    print("PASS: the discovery review prints the records, slots, configuration, site settings, differences and checker lines")
    return 0


def _test_opt_in_options_follow_config(my_predbat):
    """ge_cloud_load_today_ignore skips load_today, and ge_cloud_automatic_split_pv lets the PV-only devices contribute."""
    failed = 0
    layouts = _automatic_config_layouts()
    _, _, calls = _switch_on_stubbed(layouts["load_today_ignore"])
    if calls[0][1]["skip_settings"] != ("load_today",) or calls[0][1]["include_pv_only"] is not False:
        print("ERROR: ge_cloud_load_today_ignore should skip load_today only, got {}".format(calls[0][1]))
        failed = 1
    _, _, calls = _switch_on_stubbed(layouts["pv_only_split_on"])
    if calls[0][1]["include_pv_only"] is not True or calls[0][1]["skip_settings"] != ():
        print("ERROR: ge_cloud_automatic_split_pv should include the PV-only devices, got {}".format(calls[0][1]))
        failed = 1
    if not failed:
        print("PASS: the opt-in options follow ge_cloud_load_today_ignore and ge_cloud_automatic_split_pv")
    return failed


def _test_switch_on_configures_before_control_registers(my_predbat):
    """
    With a real Coordinator, async_automatic_config() leaves args configured, so control_register_keys() -
    read later in the same run() cycle - finds the same registers as in args the previous automatic
    configuration would have left, and the checker the coordinator calls logs no warning.
    """
    failed = 0
    layout = _automatic_config_layouts()["single"]
    ge_off = _layout_component(layout)
    _map_register_entities(ge_off)
    ge_off.config_args = ge_off.args = _legacy_args(ge_off, ge_off.devices_dict)
    keys_off = ge_off.control_register_keys("battery001")

    ge_on, base = _switch_on_component(layout)
    _map_register_entities(ge_on)
    run_async(ge_on.async_automatic_config(ge_on.devices_dict))
    if base.args.get("charge_rate") != ["number.predbat_gecloud_battery001_battery_charge_power"] or base.args.get("inverter_type") != ["GEC"] or base.args.get("num_inverters") != 1:
        print("ERROR: the coordinator should have configured args by the end of async_automatic_config(), got {}".format(base.args))
        failed = 1
    keys_on = ge_on.control_register_keys("battery001")
    if not keys_off or keys_on != keys_off:
        print("ERROR: control registers differ: previous configuration {} discovery {}".format(sorted(keys_off), sorted(keys_on)))
        failed = 1
    if _checker_lines(ge_on, "Warn") or not any(line.startswith("Info: GECloud: discovery configuration matches") for line in ge_on.log_messages):
        print("ERROR: the coordinator's check should match with no warning: {}".format(ge_on.log_messages))
        failed = 1
    if not failed:
        print("PASS: the report is filed on opting in, so the control registers are read from configured args")
    return failed


def _test_status_fresh(my_predbat):
    """status_fresh(): a status time within ONLINE_MAX_AGE of now is fresh; older, missing or unparsable is not."""
    from gecloud import status_fresh

    now = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
    assert status_fresh({"time": "2026-12-04T08:55:00Z"}, now) is True
    assert status_fresh({"time": "2026-12-04T08:49:00Z"}, now) is False
    assert status_fresh({"time": "garbage"}, now) is False and status_fresh({}, now) is False and status_fresh(None, now) is False
    print("PASS: status_fresh follows the status time")
    return 0


def _test_discovery_online(my_predbat):
    """A record's online follows its device's status time."""
    devices = {"ems": None, "gateway": None, "battery": ["battery001"], "pv": [], "battery_meters": {"battery001": [1001]}}
    ge = _record_component(devices, {"battery001": dict(GEC_FULL_REGISTERS)}, info={"battery001": GEC_INFO})
    ge.status = {"battery001": {"time": (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")}}
    assert ge.build_discovery()["inverters"][0]["online"] is True
    ge.status = {"battery001": {"time": (datetime.now(timezone.utc) - timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%SZ")}}
    assert ge.build_discovery()["inverters"][0]["online"] is False
    print("PASS: GE Cloud record online follows the status time")
    return 0


def _test_checker_standby_is_info(my_predbat):
    """An inverter another source configures (standby) is one Info line, not the no-slot warning, and nothing is compared."""
    ge = _layout_component(_automatic_config_layouts()["single"])
    ge.discovery_standby = lambda: [{"source": "gecloud", "device_id": "gecloud:battery001", "active_source": "givtcp"}]
    result = ge.check_automatic_config([None])
    assert result == [], result
    assert "Info: GECloud: inverter 0 (battery001) is configured from givtcp, which reports the same inverter" in ge.log_messages, ge.log_messages
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    print("PASS: the checker accepts a standby inverter")
    return 0


def _test_checker_clean(my_predbat):
    """Args exactly as _legacy_bindings() gives them: no difference, and one Info line saying so."""
    ge = _layout_component(_automatic_config_layouts()["two_meters"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    result = ge.check_automatic_config([0, 1])
    assert result == [], result
    assert len([line for line in ge.log_messages if line.startswith("Info: GECloud: discovery configuration matches")]) == 1, ge.log_messages
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    print("PASS: the checker finds nothing to report on matching args")
    return 0


def _test_checker_reports_difference(my_predbat):
    """A slot value that differs from the old configuration is one Warn line, returned and logged."""
    ge = _layout_component(_automatic_config_layouts()["single"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.config_args["soc_percent"] = ["sensor.wrong"]
    line = "Warn: GECloud: discovery set soc_percent[0] to sensor.wrong, the previous automatic configuration would set sensor.predbat_gecloud_battery001_battery_percent"
    result = ge.check_automatic_config([0])
    assert result == [line], result
    assert _checker_lines(ge, "Warn") == [line], ge.log_messages
    print("PASS: the checker reports a differing slot value")
    return 0


def _test_checker_slot_offset(my_predbat):
    """The old configuration's inverter 0 is compared with the slot the coordinator gave it, behind a manual slot 0."""
    ge = _layout_component(_automatic_config_layouts()["single"])
    manual = {"inverter_type": "GE", "soc_percent": "sensor.givtcp_soc", "load_today": "sensor.givtcp_load_energy_today_kwh", "pv_power": "sensor.givtcp_pv_power"}
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict), manual=manual)
    result = ge.check_automatic_config([1])
    assert result == [], result
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    ge.config_args["soc_percent"][1] = "sensor.wrong"
    assert ge.check_automatic_config([1]) == ["Warn: GECloud: discovery set soc_percent[1] to sensor.wrong, the previous automatic configuration would set sensor.predbat_gecloud_battery001_battery_percent"]
    print("PASS: the checker compares at the coordinator's slot")
    return 0


def _test_checker_known_difference_is_info(my_predbat):
    """A known difference - pause bound only where the device has the register - is Info with its reason, not a warning."""
    from gecloud import GE_CLOUD_KNOWN_DIFFERENCES

    ge = _layout_component(_automatic_config_layouts()["mixed_registers"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.config_args["pause_mode"] = ["select.predbat_gecloud_battery001_pause_battery", None]
    result = ge.check_automatic_config([0, 1])
    assert result == [], result
    info = [line for line in ge.log_messages if line.startswith("Info: GECloud: discovery differs on pause_mode (")]
    assert len(info) == 1 and GE_CLOUD_KNOWN_DIFFERENCES["pause_mode"] in info[0], ge.log_messages
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    print("PASS: a known difference is logged at Info with its reason")
    return 0


def _test_checker_kept_and_skipped_are_info(my_predbat):
    """A kept setting is Info only where the user's apps.yaml gives it a value at that slot; with none there, the same difference is a warning. A skipped one is never compared."""
    ge = _layout_component(_automatic_config_layouts()["site_export_limit"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.base.args_from_apps_yaml = {"inverter_mode": "switch.my_inverter_mode", "export_limit": [3600]}
    ge.config_args["inverter_mode"] = ["switch.my_inverter_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"]
    ge.config_args["export_limit"] = [3600, "sensor.predbat_gecloud_battery002_export_limit"]
    assert ge.check_automatic_config([0, 1]) == [], ge.log_messages
    for setting in ("inverter_mode", "export_limit"):
        assert any(line.startswith("Info: GECloud: discovery differs on {} (".format(setting)) for line in ge.log_messages), ge.log_messages
    assert not _checker_lines(ge, "Warn"), ge.log_messages

    # A single apps.yaml value is kept for every inverter, so slot 1 differing is Info too, not a warning
    ge = _layout_component(_automatic_config_layouts()["site_export_limit"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.base.args_from_apps_yaml = {"inverter_mode": "switch.my_inverter_mode", "export_limit": 3000}
    ge.config_args["inverter_mode"] = "switch.my_inverter_mode"
    ge.config_args["export_limit"] = 3000
    assert ge.check_automatic_config([0, 1]) == [], ge.log_messages
    for where in ("inverter_mode[1]", "export_limit[1]"):
        assert any(line.startswith("Info: GECloud: discovery differs on ") and ": {} is None".format(where) in line for line in ge.log_messages), (where, ge.log_messages)
    assert not _checker_lines(ge, "Warn"), ge.log_messages

    # The same differences with no apps.yaml value at the slot are real findings: a Warn line each, returned
    ge = _layout_component(_automatic_config_layouts()["site_export_limit"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.base.args_from_apps_yaml = {"export_limit": [None, 5000]}
    ge.config_args["inverter_mode"] = ["switch.my_inverter_mode", "switch.predbat_gecloud_battery002_enable_eco_mode"]
    ge.config_args["export_limit"] = [3600, "sensor.predbat_gecloud_battery002_export_limit"]
    expected = [
        "Warn: GECloud: discovery set inverter_mode[0] to switch.my_inverter_mode, the previous automatic configuration would set switch.predbat_gecloud_battery001_enable_eco_mode",
        "Warn: GECloud: discovery set export_limit[0] to 3600, the previous automatic configuration would set sensor.predbat_gecloud_battery001_export_limit",
    ]
    result = ge.check_automatic_config([0, 1])
    assert result == expected, result
    assert _checker_lines(ge, "Warn") == expected, ge.log_messages
    assert not [line for line in ge.log_messages if line.startswith("Info: GECloud: discovery differs")], ge.log_messages

    # Under ge_cloud_load_today_ignore the old configuration leaves load_today out of its plan altogether, so the
    # checker has nothing to compare it with: whatever args hold there gives no line at all, Info or Warn
    ge = _layout_component(_automatic_config_layouts()["load_today_ignore"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    assert "load_today" not in ge._legacy_bindings(ge.devices_dict)
    ge.config_args["load_today"] = ["sensor.my_load_today"]
    assert ge.check_automatic_config([0]) == [], ge.log_messages
    assert not [line for line in ge.log_messages if "load_today" in line], ge.log_messages
    assert any(line.startswith("Info: GECloud: discovery configuration matches") for line in ge.log_messages), ge.log_messages
    print("PASS: kept and skipped settings are Info")
    return 0


def _test_checker_warns_once(my_predbat):
    """The same difference checked twice is returned both times but logged once."""
    ge = _layout_component(_automatic_config_layouts()["single"])
    _apply_legacy(ge, ge._legacy_bindings(ge.devices_dict))
    ge.config_args["soc_percent"] = ["sensor.wrong"]
    first = ge.check_automatic_config([0])
    second = ge.check_automatic_config([0])
    assert first == second and len(first) == 1, (first, second)
    assert len(_checker_lines(ge, "Warn")) == 1, ge.log_messages
    print("PASS: a repeated difference is logged once")
    return 0


def _test_checker_never_raises(my_predbat):
    """No devices gives nothing to compare; devices, settings or slots it cannot read each take the exception path to one Info line. No warning and no exception."""
    could_not = "Info: GECloud: could not compare the discovery configuration with the previous automatic configuration: "

    def failures(ge):
        """The checker's could-not-compare lines so far."""
        return [line for line in ge.log_messages if line.startswith(could_not)]

    ge = _layout_component(_automatic_config_layouts()["single"])
    ge.devices_dict = None
    assert ge.check_automatic_config([0]) == [] and failures(ge) == [], ge.log_messages  # nothing to compare is not a failure
    for case in ("devices", "settings", "slots"):
        ge = _layout_component(_automatic_config_layouts()["single"])
        slots = [0]
        if case == "devices":
            ge.devices_dict = ["battery001"]
        elif case == "settings":
            ge.settings = None
        else:
            slots = None
        assert ge.check_automatic_config(slots) == [], (case, ge.log_messages)
        assert len(failures(ge)) == 1, (case, ge.log_messages)
        assert not [line for line in ge.log_messages if line.startswith("Warn")], (case, ge.log_messages)
    print("PASS: the checker never raises")
    return 0


def _test_checker_inverter_without_slot(my_predbat):
    """Three manual slots and two GE Cloud batteries: the second gets no slot, and the checker says so once, for inverter 1 only, instead of "matches"."""
    apps_yaml = {"num_inverters": 3, "inverter_type": ["MINE", "MINE", "MINE"], "charge_rate": ["number.a_charge_rate", "number.b_charge_rate", "number.c_charge_rate"]}
    ge, base = _switch_on_component(_automatic_config_layouts()["two_meters"], apps_yaml=apps_yaml)
    run_async(ge.async_automatic_config(ge.devices_dict))
    assert base.components.coordinator.slot_map == {"gecloud:battery001": 3}, base.components.coordinator.slot_map
    line = "Warn: GECloud: discovery gave inverter 1 (battery002) no slot, the previous automatic configuration would configure it"
    no_slot = [entry for entry in ge.log_messages if "no slot, the previous automatic configuration would configure it" in entry]
    assert no_slot == [line], ge.log_messages
    assert not any(entry.startswith("Info: GECloud: discovery configuration matches") for entry in ge.log_messages), ge.log_messages
    # Returned on every check, logged once; a slots list shorter than the legacy inverters counts the same
    assert line in ge.check_automatic_config([3, None]) and line in ge.check_automatic_config([3])
    assert ge.log_messages.count(line) == 1, ge.log_messages
    print("PASS: the checker warns about an inverter given no slot")
    return 0


def _slot_differences(ge, base, slots):
    """{setting} where a per-slot list _legacy_bindings() gives differs from live args at the record's slot."""
    from bindings import SUMMED_SETTINGS, slot_value

    differing = set()
    for setting, value in ge._legacy_bindings(ge.devices_dict).items():
        if setting in SUMMED_SETTINGS or setting == "num_inverters" or not isinstance(value, list):
            continue
        for index, slot in enumerate(slots):
            if slot_value(value, index) != slot_value(base.args.get(setting), slot):
                differing.add(setting)
    return differing


def _test_known_differences_are_real(my_predbat):
    """
    Every GE_CLOUD_KNOWN_DIFFERENCES entry is a difference a real coordinator run shows: the pause and discharge
    target settings on a fleet where one device lacks them, givtcp_rest on a manual slot the old code deletes.
    The percentage rates are bound per device by both, so they are not differences.
    """
    from gecloud import GE_CLOUD_KNOWN_DIFFERENCES

    layouts = _automatic_config_layouts()
    ge, base = _switch_on_component(layouts["mixed_registers"])
    run_async(ge.async_automatic_config(ge.devices_dict))
    differing = _slot_differences(ge, base, [0, 1])
    assert differing == {"pause_mode", "pause_start_time", "pause_end_time", "discharge_target_soc"}, differing
    assert "charge_rate_percent" not in differing and "discharge_rate_percent" not in differing
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    for setting in sorted(differing):
        assert any(line.startswith("Info: GECloud: discovery differs on {} ({}".format(setting, GE_CLOUD_KNOWN_DIFFERENCES[setting])) for line in ge.log_messages), (setting, ge.log_messages)

    # A manual GivTCP inverter in slot 0: the old code deletes givtcp_rest outright, the coordinator keeps it for slot 0
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "givtcp_rest": ["http://192.168.1.10:6345"]}
    ge, base = _switch_on_component(layouts["single"], apps_yaml=apps_yaml)
    run_async(ge.async_automatic_config(ge.devices_dict))
    assert ge._legacy_bindings(ge.devices_dict)["givtcp_rest"] is None
    assert base.args.get("givtcp_rest") in (["http://192.168.1.10:6345"], ["http://192.168.1.10:6345", None]), base.args.get("givtcp_rest")
    assert base.args.get("inverter_type") == ["GE", "GEC"], base.args.get("inverter_type")
    assert not _checker_lines(ge, "Warn"), ge.log_messages
    assert any(line.startswith("Info: GECloud: discovery differs on givtcp_rest ({}".format(GE_CLOUD_KNOWN_DIFFERENCES["givtcp_rest"])) for line in ge.log_messages), ge.log_messages
    assert sorted(GE_CLOUD_KNOWN_DIFFERENCES) == ["discharge_target_soc", "givtcp_rest", "pause_end_time", "pause_mode", "pause_start_time"], sorted(GE_CLOUD_KNOWN_DIFFERENCES)
    print("PASS: every known difference is one a coordinator run really shows")
    return 0


def _test_checker_no_warnings_on_layouts(my_predbat):
    """For every layout, a real coordinator run configures args the checker finds no unexpected difference in."""
    failed = 0
    for name, layout in _automatic_config_layouts().items():
        ge, base = _switch_on_component(layout)
        run_async(ge.async_automatic_config(ge.devices_dict))
        warnings = [line for line in ge.log_messages + base.log_messages if line.startswith("Warn")]
        checked = any(line.startswith("Info: GECloud: discovery configuration matches") for line in ge.log_messages)
        if warnings or not checked:
            print("ERROR: layout {} checked={} warnings {}".format(name, checked, warnings))
            failed = 1
    if not failed:
        print("PASS: the checker finds no unexpected difference on any layout")
    return failed


def _test_discovery_write_and_poll_sleep(my_predbat):
    """GE Cloud waits 10 seconds between a write and its read-back, as the GEC and GEE rows say."""
    assert GECloudDirect.WRITE_AND_POLL_SLEEP == 10
    print("PASS: GE Cloud write_and_poll_sleep is 10")
    return 0


def _test_publish_evc_device(my_predbat):
    """Test publishing the EVC status and the derived car connected binary sensor"""

    async def test():
        ge = MockGECloudDirect()

        # Test 1: a charging session publishes the raw status and reads as connected
        await ge.publish_evc_device("EVC123456", {"serial_number": "EVC123456", "status": "charging"})
        status_entity = "sensor.predbat_gecloud_evc123456_evc_status"
        connected_entity = "binary_sensor.predbat_gecloud_evc123456_evc_car_connected"
        plugged_entity = "binary_sensor.predbat_gecloud_evc123456_evc_car_plugged"
        assert ge.dashboard_items.get(status_entity, {}).get("state") == "charging", "EVC status should be published raw"
        assert ge.dashboard_items.get(connected_entity, {}).get("state") == "on", "A charging EVC should read as a car connected"
        assert ge.dashboard_items.get(plugged_entity, {}).get("state") == "on", "A charging EVC should read as a car plugged in"

        # Test 2: idle means nothing is plugged in
        await ge.publish_evc_device("EVC123456", {"status": "idle"})
        assert ge.dashboard_items[connected_entity]["state"] == "off", "An idle EVC should read as no car connected"
        assert ge.dashboard_items[plugged_entity]["state"] == "off", "An idle EVC should read as no car plugged in"

        # Test 3: the OCPP session stages count as connected, whatever their casing
        for status in ["Preparing", "SuspendedEV", "SuspendedEVSE", "Finishing", "Charging"]:
            await ge.publish_evc_device("EVC123456", {"status": status})
            assert ge.dashboard_items[connected_entity]["state"] == "on", "{} should read as a car connected".format(status)
            assert ge.dashboard_items[plugged_entity]["state"] == "on", "{} should read as a car plugged in".format(status)

        # Test 4: the disconnected statuses, including a charger that has gone offline
        for status in ["Available", "offline", "Unavailable", "Faulted", "Reserved"]:
            await ge.publish_evc_device("EVC123456", {"status": status})
            assert ge.dashboard_items[connected_entity]["state"] == "off", "{} should read as no car connected".format(status)
            # Only Available positively says nothing is plugged in - an offline or faulted charger is no reading, not an unplug
            expected = "off" if status == "Available" else "unavailable"
            assert ge.dashboard_items[plugged_entity]["state"] == expected, "{} should read {} for the plug, got {}".format(status, expected, ge.dashboard_items[plugged_entity]["state"])

        # Test 5: an unrecognised status is safe (no car) but says so once, not every poll
        ge.log_messages = []
        await ge.publish_evc_device("EVC123456", {"status": "not_a_real_status"})
        assert ge.dashboard_items[connected_entity]["state"] == "off", "An unknown status should read as no car connected"
        assert ge.dashboard_items[plugged_entity]["state"] == "unavailable", "An unknown status is no reading for the plug"
        warnings = [message for message in ge.log_messages if "not_a_real_status" in message]
        assert len(warnings) == 1, "An unknown EVC status should be reported once, got {}".format(len(warnings))
        await ge.publish_evc_device("EVC123456", {"status": "not_a_real_status"})
        warnings = [message for message in ge.log_messages if "not_a_real_status" in message]
        assert len(warnings) == 1, "An unknown EVC status should not be reported again on the next poll"

        # Test 6: no status at all publishes nothing rather than inventing a state
        ge.dashboard_items = {}
        await ge.publish_evc_device("EVC999999", {"serial_number": "EVC999999"})
        assert not ge.dashboard_items, "A device with no status should publish nothing, got {}".format(ge.dashboard_items)

        return 0

    return run_async(test())


def _real_evc_component(evc_devices=None, args=None, **overrides):
    """A real GECloudDirect on the shared MockBase with a real discovery Coordinator, holding these EV chargers (uuid -> evc_device entry).

    args are the user's apps.yaml.
    """
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase(**(args or {}))
    # Charger control reads the plan's window times in a pytz zone, as in Predbat
    base.local_tz = pytz.timezone("Europe/London")
    harness = CoordinatorHarness(base)
    settings = {"ge_cloud_direct": False, "api_key": "key", "automatic": False, "automatic_evc": True, "evc_direct": True}
    settings.update(overrides)
    ge = GECloudDirect(base, **settings)
    ge.component_name = "gecloud"
    harness.register("gecloud", ge)
    ge.log_messages = []
    ge.log = ge.log_messages.append
    ge.evc_device_list = list(evc_devices or {})
    ge.evc_device = copy.deepcopy(evc_devices or {})
    return ge


def _stub_run(ge, devices, evc_devices):
    """Stub every API call run() makes: the inverters in `devices` and the EV chargers in evc_devices (uuid -> evc_device entry, read afresh each poll).

    Returns (settings writes, EV charger commands).
    """
    writes, commands = [], []

    async def benign(*args, **kwargs):
        return {}

    async def get_devices():
        return copy.deepcopy(devices)

    async def get_evc_devices(previous=None):
        return [{"uuid": uuid} for uuid in evc_devices]

    async def get_evc_device(uuid, previous):
        return copy.deepcopy(evc_devices[uuid])

    async def get_evc_sessions(uuid, previous):
        return []

    async def get_settings(device, first=False, previous=None):
        return {}

    async def get_settings_for(serial, previous=None, keys=None, first=False):
        return previous or {}

    async def enable_defaults(device, settings):
        writes.append(device)

    async def send(uuid, command, params):
        commands.append((uuid, command))
        return {"success": True}

    for name in ("update_account", "update_site", "publish_status", "async_get_inverter_meter", "publish_meter", "publish_info", "publish_site_export_limit", "publish_registers", "async_get_evc_device_data", "publish_evc_data", "publish_evc_device"):
        setattr(ge, name, benign)
    ge.async_get_inverter_status = benign
    ge.async_get_device_info = benign
    ge.async_get_devices = get_devices
    ge.async_get_evc_devices = get_evc_devices
    ge.async_get_evc_device = get_evc_device
    ge.async_get_evc_sessions = get_evc_sessions
    ge.async_get_inverter_settings = get_settings
    ge.read_inverter_settings = get_settings_for
    ge.enable_default_options = enable_defaults
    ge.async_send_evc_command = send
    return writes, commands


def _test_evc_without_inverter_automatic(my_predbat):
    """ge_cloud_automatic off and ge_cloud_automatic_evc on: the charger is configured and no inverter setting is written"""

    async def test():
        ge = _real_evc_component(ge_cloud_direct=True, automatic=False)
        _stub_run(ge, _gec_devices(battery=["inv001"]), {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "idle"}})
        before = set(ge.base.args)
        assert await ge.run(0, True) is True
        assert ge.base.args.get("car_charging_planned") == ["binary_sensor.predbat_gecloud_evc100_evc_car_connected"], ge.base.args
        assert ge.base.args.get("num_cars") == 1, ge.base.args
        assert set(ge.base.args) - before == {"car_charging_planned", "car_charging_plugged", "car_charging_now", "car_charging_energy", "car_charging_power", "num_cars"}, ge.base.args
        return 0

    return run_async(test())


def _publish_evc_plan_now(ge):
    """Publish a car 0 plan that holds the present time, newer than any car number given up to now."""
    now = datetime.now(ge.local_tz)
    window = {"start": (now - timedelta(hours=1)).strftime("%m-%d %H:%M:%S"), "end": (now + timedelta(hours=1)).strftime("%m-%d %H:%M:%S")}
    ge.base.set_state_wrapper(EVC_PLAN_SENSOR, "off", {"planned": [window]})
    ge.base.car_plan_published = ge.base.now_utc + timedelta(minutes=1)


def _test_evc_late_serial(my_predbat):
    """A charger whose serial arrives after start up is configured by the next settings pass, without a restart"""

    async def test():
        ge = _real_evc_component(evc_control=True)
        chargers = {"evc-1": {"uuid": "evc-1", "status": "SuspendedEVSE"}}
        _, commands = _stub_run(ge, {}, chargers)
        assert await ge.run(0, True) is True
        assert any("no serial number yet" in message for message in ge.log_messages), ge.log_messages
        assert "car_charging_planned" not in ge.base.args, ge.base.args

        chargers["evc-1"]["serial_number"] = "EVC100"
        ge.last_status_poll = None
        assert await ge.run(600, False) is True
        assert ge.base.args.get("car_charging_planned") == ["binary_sensor.predbat_gecloud_evc100_evc_car_connected"], ge.base.args
        assert ge.charger_control_told("evc-1", "evc-1")[0] == 0
        assert commands == []
        return 0

    return run_async(test())


def _test_evc_tick_before_register_reads(my_predbat):
    """Charger control runs before the inverter registers are read, on the first cycle and on a later settings pass"""

    async def test():
        ge = _real_evc_component(ge_cloud_direct=True, evc_control=True)
        _stub_run(ge, _gec_devices(battery=["inv001"]), {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})
        order = []

        async def get_settings(device, first=False, previous=None):
            """Record a register read."""
            order.append("read")
            return copy.deepcopy(GEC_FULL_REGISTERS)

        async def tick(now):
            """Record a control tick."""
            order.append("tick")

        ge.async_get_inverter_settings = get_settings
        ge.charger_control_tick = tick
        assert await ge.run(0, True) is True
        assert order == ["tick", "read"], order
        # A later settings pass that reads every register again
        order.clear()
        ge.settings_read_stamps = {}
        ge.last_charger_tick = None
        assert await ge.run(600, False) is True
        assert order == ["tick", "read"], order
        return 0

    return run_async(test())


def _test_evc_first_tick_waits_for_opt_in(my_predbat):
    """The first control tick runs before the chargers are opted in, and sends nothing by their place in the list"""

    async def test():
        ge = _real_evc_component(evc_control=True, args={"num_cars": 1})
        # As Predbat holds it, which charger control counts cars by until the coordinator numbers them
        ge.base.num_cars = 1
        _, commands = _stub_run(ge, {}, {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})
        _publish_evc_plan_now(ge)
        assert await ge.run(0, True) is True
        assert commands == [], commands
        # Once a plan newer than the car number is out, the charger is started
        _publish_evc_plan_now(ge)
        ge.base.car_plan_published = ge.base.now_utc + timedelta(minutes=2)
        ge.last_charger_tick = None
        assert await ge.run(60, False) is True
        assert commands == [("evc-1", "start-charge")], commands
        return 0

    return run_async(test())


def _test_evc_read_only_release_when_settings_pass_raises(my_predbat):
    """A charger an earlier session stopped is released in read only mode on the first tick, though the settings pass then raises"""

    async def test():
        ge = _real_evc_component(ge_cloud_direct=True, evc_control=True)
        _, commands = _stub_run(ge, _gec_devices(battery=["inv001"]), {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})
        saved = {("gecloud", "evc_control_state"): {"evc_control_enabled": True, "held": {"evc-1": False}}}

        class _Storage:
            """In-memory stand-in for the Storage component."""

            async def save(self, module, key, value, **kwargs):
                """Record a save."""
                saved[(module, key)] = value

            async def load(self, module, key):
                """Return what was saved."""
                return saved.get((module, key))

        async def get_settings(device, first=False, previous=None):
            """Fail the settings pass."""
            raise RuntimeError("settings read failed")

        ge.base.components.register("storage", _Storage())
        ge.base.args["set_read_only"] = True
        ge.async_get_inverter_settings = get_settings
        try:
            await ge.run(0, True)
            raise AssertionError("the settings pass should have raised")
        except RuntimeError:
            pass
        assert commands == [("evc-1", "start-charge")], commands
        return 0

    return run_async(test())


def _test_evc_control_off_release_on_first_tick(my_predbat):
    """With control turned off, a charger an earlier session stopped is released on the first tick, whether or not the settings pass raises"""

    async def test():
        for raises in (False, True):
            ge = _real_evc_component(ge_cloud_direct=True, evc_control=False)
            _, commands = _stub_run(ge, _gec_devices(battery=["inv001"]), {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})
            saved = {("gecloud", "evc_control_state"): {"evc_control_enabled": True, "held": {"evc-1": False}}}

            class _Storage:
                """In-memory stand-in for the Storage component."""

                async def save(self, module, key, value, **kwargs):
                    """Record a save."""
                    saved[(module, key)] = value

                async def load(self, module, key):
                    """Return what was saved."""
                    return saved.get((module, key))

            async def get_settings(device, first=False, previous=None):
                """Fail the settings pass."""
                raise RuntimeError("settings read failed")

            ge.base.components.register("storage", _Storage())
            if raises:
                ge.async_get_inverter_settings = get_settings
            try:
                await ge.run(0, True)
            except RuntimeError:
                assert raises
            assert commands == [("evc-1", "start-charge")], (raises, commands)
        return 0

    return run_async(test())


def _evc_missed_opt_in(skip):
    """A charger added on a cycle whose settings pass skip(ge) stops is opted in by the next one, with nothing sent in between"""

    async def test():
        ge = _real_evc_component(ge_cloud_direct=True, evc_control=True, args={"num_cars": 1})
        # As Predbat holds it, which charger control counts cars by until the coordinator numbers them
        ge.base.num_cars = 1
        chargers = {}
        _, commands = _stub_run(ge, _gec_devices(battery=["inv001"]), chargers)
        _publish_evc_plan_now(ge)
        assert await ge.run(0, True) is True

        chargers["evc-1"] = {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}
        restore = skip(ge)
        try:
            await ge.run(DEVICE_REFRESH_SECONDS, False)
        except RuntimeError:
            pass
        assert "car_charging_planned" not in ge.base.args, ge.base.args
        assert commands == [], commands

        restore()
        ge.last_charger_tick = None
        assert await ge.run(DEVICE_REFRESH_SECONDS + 600, False) is True
        assert ge.base.args.get("car_charging_planned") == ["binary_sensor.predbat_gecloud_evc100_evc_car_connected"], ge.base.args
        assert commands == [], commands
        return 0

    return run_async(test())


def _test_evc_opt_in_after_rate_limited_pass(my_predbat):
    """The settings pass of the cycle that finds a new charger is skipped by an HTTP 429"""

    def skip(ge):
        """A 429 hold that starts in the status poll."""
        original = ge.async_get_inverter_status

        async def status(device, previous):
            """Start the hold."""
            ge.rate_limit_until = ge.now_utc_exact + timedelta(hours=1)
            return {}

        def restore():
            """End the hold."""
            ge.async_get_inverter_status = original
            ge.rate_limit_until = None

        ge.async_get_inverter_status = status
        return restore

    return _evc_missed_opt_in(skip)


def _test_evc_opt_in_after_raising_pass(my_predbat):
    """The settings pass of the cycle that finds a new charger raises before it reaches the chargers"""

    def skip(ge):
        """An inverter automatic configuration that raises."""

        async def fail(devices):
            """Raise."""
            raise RuntimeError("automatic configuration failed")

        async def succeed(devices):
            """Do nothing."""

        def restore():
            """Stop raising."""
            ge.async_automatic_config = succeed

        ge.automatic = True
        ge.async_automatic_config = fail
        return restore

    return _evc_missed_opt_in(skip)


def _test_evc_new_inverter_waits_for_its_registers(my_predbat):
    """A new inverter found on a cycle that then hits an HTTP 429 is not configured until its registers have been read"""

    async def test():
        ge = _real_evc_component(ge_cloud_direct=True, automatic=True, evc_control=True)
        devices = _gec_devices(battery=["inv001"])
        _stub_run(ge, devices, {"evc-1": {"uuid": "evc-1", "serial_number": "EVC100", "status": "SuspendedEVSE"}})

        async def get_settings(device, first=False, previous=None):
            """Every register of the device."""
            return copy.deepcopy(GEC_FULL_REGISTERS)

        async def status(device, previous):
            """Start a 429 hold in the status poll once the second inverter is there."""
            if len(devices["battery"]) > 1 and limit:
                ge.rate_limit_until = ge.now_utc_exact + timedelta(hours=1)
            return {}

        limit = [True]
        ge.async_get_inverter_settings = get_settings
        ge.async_get_inverter_status = status
        assert await ge.run(0, True) is True
        assert ge.base.args.get("num_inverters") == 1, ge.base.args

        devices.update(_gec_devices(battery=["inv001", "inv002"]))
        assert await ge.run(DEVICE_REFRESH_SECONDS, False) is True
        assert ge.base.args.get("num_inverters") == 1, ge.base.args

        limit.clear()
        ge.rate_limit_until = None
        ge.last_charger_tick = None
        assert await ge.run(DEVICE_REFRESH_SECONDS + 600, False) is True
        assert ge.base.args.get("num_inverters") == 2, ge.base.args
        for setting in ("charge_rate", "scheduled_charge_enable", "reserve", "charge_limit"):
            assert None not in ge.base.args[setting], (setting, ge.base.args[setting])
        return 0

    return run_async(test())


def _test_evc_control_ids_are_reported(my_predbat):
    """Every id control asks the coordinator about is one the report holds"""
    ge = _evc_discovery_ge({"evc-1": {"uuid": "evc-1", "serial_number": "EV2244G123"}, "evc-2": {"uuid": "evc-2", "serial_number": "EV1100"}, "evc-3": {"uuid": "evc-3"}}, publish=False)
    ge.evc_device["evc-3"] = {"uuid": "evc-3"}
    report = ge.build_discovery()
    assert [ge.charger_control_device_id(key, handle) for key, handle in ge.charger_control_chargers()] == [charger["device_id"] for charger in report["chargers"]], report
    assert ge.charger_control_device_id("evc-3", "evc-3") is None
    assert [charger["connection"] for charger in report["chargers"]] == ["cloud", "cloud"], report
    return 0


def _test_evc_no_coordinator(my_predbat):
    """With no discovery coordinator no car setting is written and one warning is logged, not counted as an error"""

    async def test():
        ge = _real_evc_component({"evc-1": {"uuid": "evc-1", "serial_number": "EVC100"}})
        ge.base.components = None
        await ge.async_automatic_config_evc()
        await ge.async_automatic_config_evc()
        warning = "Warn: GECloud: automatic configuration needs the discovery coordinator, which is not available - no charger is configured"
        assert ge.log_messages.count(warning) == 1, ge.log_messages
        assert ge.charger_control_discovery is False and not ge.base.had_errors
        assert not [key for key in ge.base.args if key.startswith("car_") or key == "num_cars"], ge.base.args
        return 0

    return run_async(test())


def _test_async_automatic_config_evc(my_predbat):
    """Test automatic configuration of Predbat car charging inputs from GE Cloud EV chargers"""

    async def test():
        # Test 1: two chargers wire both car keys, ordered by serial so charger N is car N
        two = {
            "evc-002": {"serial_number": "EVC100", "status": "idle"},
            "evc-001": {"serial_number": "EVC200", "status": "charging"},
        }
        ge = _real_evc_component(two)

        await ge.async_automatic_config_evc()

        assert ge.base.args.get("car_charging_energy") == [
            "sensor.predbat_gecloud_evc100_evc_energy_active_import_register",
            "sensor.predbat_gecloud_evc200_evc_energy_active_import_register",
        ], "car_charging_energy should list both chargers in serial order, got {}".format(ge.base.args.get("car_charging_energy"))
        assert ge.base.args.get("car_charging_planned") == [
            "binary_sensor.predbat_gecloud_evc100_evc_car_connected",
            "binary_sensor.predbat_gecloud_evc200_evc_car_connected",
        ], "car_charging_planned should list both chargers in serial order, got {}".format(ge.base.args.get("car_charging_planned"))
        assert ge.base.args.get("car_charging_plugged") == [
            "binary_sensor.predbat_gecloud_evc100_evc_car_plugged",
            "binary_sensor.predbat_gecloud_evc200_evc_car_plugged",
        ], "car_charging_plugged should list both chargers in serial order, got {}".format(ge.base.args.get("car_charging_plugged"))
        # Display-only live power, wired in the same serial order so it describes the same chargers
        assert ge.base.args.get("car_charging_power") == [
            "sensor.predbat_gecloud_evc100_evc_power_active_import",
            "sensor.predbat_gecloud_evc200_evc_power_active_import",
        ], "car_charging_power should list both chargers in serial order, got {}".format(ge.base.args.get("car_charging_power"))
        # The charger's import power is the car_charging_now evidence, as for Ohme, Zappi, Wallbox and Hypervolt,
        # so a car seen charging holds the battery even when Predbat does not plan or start the charger
        assert ge.base.args.get("car_charging_now") == [
            "sensor.predbat_gecloud_evc100_evc_power_active_import",
            "sensor.predbat_gecloud_evc200_evc_power_active_import",
        ], "car_charging_now should list both chargers' import power in serial order, got {}".format(ge.base.args.get("car_charging_now"))
        assert ge.base.args.get("num_cars") == 2, "num_cars should be raised to the number of chargers"

        # Test 1b: a car_charging_now the user wrote in apps.yaml is kept
        ge = _real_evc_component(two, args={"car_charging_now": ["binary_sensor.my_car_charging"]})
        await ge.async_automatic_config_evc()
        assert ge.base.args.get("car_charging_now") == ["binary_sensor.my_car_charging"], "an apps.yaml car_charging_now should win, got {}".format(ge.base.args.get("car_charging_now"))
        # Test 2: an existing larger num_cars is left alone - another component may own those cars
        ge = _real_evc_component(two, args={"num_cars": 3})
        await ge.async_automatic_config_evc()
        assert ge.base.args.get("num_cars") == 3, "num_cars should not be reduced to the charger count"

        # Test 3: no chargers configures nothing at all
        ge = _real_evc_component()
        await ge.async_automatic_config_evc()
        assert ge.base.args.get("car_charging_energy") is None, "car_charging_energy should be left alone with no chargers"
        assert ge.base.args.get("car_charging_planned") is None, "car_charging_planned should be left alone with no chargers"
        assert ge.base.args.get("car_charging_power") is None, "car_charging_power should be left alone with no chargers"
        assert ge.base.args.get("car_charging_now") is None, "car_charging_now should be left alone with no chargers"
        assert ge.base.args.get("num_cars") is None, "num_cars should be left alone with no chargers"

        # Test 4: a charger whose serial has not been read yet is skipped rather than
        # publishing an entity name with a hole in it
        ge = _real_evc_component({"evc-001": {"serial_number": "EVC100"}, "evc-003": {"serial_number": None}})
        await ge.async_automatic_config_evc()
        assert ge.base.args.get("car_charging_energy") == ["sensor.predbat_gecloud_evc100_evc_energy_active_import_register"], "A charger with no serial should be skipped"
        assert ge.base.args.get("num_cars") == 1, "num_cars should count only the chargers actually wired"

        return 0

    return run_async(test())


EVC_PLAN_SENSOR = "binary_sensor.predbat_car_charging_slot"
EVC_PLAN_SENSOR_CAR_1 = "binary_sensor.predbat_car_charging_slot_1"


def _evc_control_component(commands, num_cars=1):
    """Build a mock component with EVC control live and its commands recorded."""
    ge = MockGECloudDirect()
    ge.evc_control = True
    ge.automatic_evc = True
    ge.evc_control_enable()
    ge.base.num_cars = num_cars

    async def mock_send(uuid, command, params):
        commands.append((uuid, command))
        return {"success": True}

    ge.async_send_evc_command = mock_send
    return ge


def _test_evc_control(my_predbat):
    """Test Predbat-led start/stop control of GivEnergy EV chargers from the car plan"""

    async def test():
        tz = pytz.timezone("Europe/London")
        inside = tz.localize(datetime(2026, 8, 22, 23, 30))
        outside = tz.localize(datetime(2026, 8, 23, 6, 0))
        plan = {EVC_PLAN_SENSOR: {"planned": [{"start": "08-22 23:00:00", "end": "08-23 05:00:00"}]}}

        # Test 1: control is off by default, and ge_cloud_automatic_evc alone does not turn it on
        ge = MockGECloudDirect()
        ge.automatic_evc = True
        ge.evc_control_enable()
        assert ge.charger_control_active is False, "ge_cloud_automatic_evc alone must not turn charger control on"
        assert not any("Warn" in message for message in ge.log_messages), "Control that was never asked for is not warned about"
        ge = MockGECloudDirect()
        ge.automatic_evc = True
        ge.evc_control = True
        ge.evc_control_enable()
        assert ge.charger_control_active is True, "ge_cloud_evc_control: true with ge_cloud_automatic_evc turns control on"

        # Test 2: an explicit request refuses to run without the auto-config that maps chargers to cars
        ge = MockGECloudDirect()
        ge.evc_control = True
        ge.evc_control_enable()
        assert ge.charger_control_active is False, "Control needs ge_cloud_automatic_evc to know which charger is which car"
        assert any("ge_cloud_automatic_evc" in message for message in ge.log_messages), "The reason control is off should be logged"

        # Test 3: a planned window starts the charger, and is not re-sent every poll
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "preparing"}}
        ge.entity_attributes = plan

        await ge.charger_control_apply(inside)
        assert commands == [("evc-001", "start-charge")], "A planned window should start the charge, got {}".format(commands)

        commands.clear()
        await ge.charger_control_apply(inside)
        assert commands == [], "The same state should not be re-sent, got {}".format(commands)

        # Test 4: outside the window the charger is stopped
        commands.clear()
        await ge.charger_control_apply(outside)
        assert commands == [("evc-001", "stop-charge")], "Outside a window the charge should stop, got {}".format(commands)

        # Test 5: read only mode hands the charger back, once
        commands.clear()
        ge._read_only = True
        await ge.charger_control_tick(outside)
        assert commands == [("evc-001", "start-charge")], "Releasing should hand a stopped charger back, got {}".format(commands)
        assert ge.charger_control_released is not None, "The release should be remembered"

        commands.clear()
        await ge.charger_control_tick(outside)
        assert commands == [], "A release should happen once, not every cycle"

        # Test 6: turning the control switch off releases in the same way
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "charging"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(outside)
        commands.clear()
        await ge.switch_event("switch.predbat_gecloud_evc_control", "turn_off")
        assert ge.charger_control_enabled is False, "The switch should turn control off"
        await ge.charger_control_tick(outside)
        assert commands == [("evc-001", "start-charge")], "Switching control off should release the charger, got {}".format(commands)

        # Test 6b: the guest charging switch releases in the same way, and ends when the guest unplugs -
        # but not when the owner's car, on the charger when it went on, is unplugged to make way
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "charging"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(outside)
        commands.clear()
        await ge.switch_event("switch.predbat_gecloud_guest_charging", "turn_on")
        assert ge.charger_control_guest is True, "The guest switch should turn guest charging on"
        await ge.charger_control_tick(outside)
        assert commands == [("evc-001", "start-charge")], "Guest charging should release the charger, got {}".format(commands)
        ge.evc_device["evc-001"]["status"] = "idle"
        await ge.charger_control_tick(outside)
        assert ge.charger_control_guest is True, "The owner's car being unplugged should not end guest charging"
        ge.evc_device["evc-001"]["status"] = "charging"
        await ge.charger_control_tick(outside)
        # A comms blip is not an unplug
        ge.evc_device["evc-001"]["status"] = "Unavailable"
        await ge.charger_control_tick(outside)
        assert ge.charger_control_guest is True, "An unavailable status should not end guest charging"
        ge.evc_device["evc-001"]["status"] = "charging"
        await ge.charger_control_tick(outside)
        ge.evc_device["evc-001"]["status"] = "idle"
        await ge.charger_control_tick(outside)
        assert ge.charger_control_guest is False, "Unplugging the guest's car should end guest charging"

        # Test 7: nothing is commanded while no car is plugged in
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "idle"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [], "An empty charger should not be commanded, got {}".format(commands)

        # Test 8: nothing is commanded before Predbat has published a plan, so a restart
        # cannot stop a charge that is already running
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "charging"}}
        await ge.charger_control_apply(inside)
        assert commands == [], "With no plan published nothing should be commanded, got {}".format(commands)

        # Test 9: charger N is car N by serial order, matching the automatic configuration
        commands = []
        ge = _evc_control_component(commands, num_cars=2)
        ge.evc_device_list = ["evc-second", "evc-first"]
        ge.evc_device = {
            "evc-first": {"serial_number": "EVC200", "status": "charging"},
            "evc-second": {"serial_number": "EVC100", "status": "preparing"},
        }
        ge.entity_attributes = {EVC_PLAN_SENSOR: plan[EVC_PLAN_SENSOR], EVC_PLAN_SENSOR_CAR_1: {"planned": []}}

        await ge.charger_control_apply(inside)
        assert sorted(commands) == sorted([("evc-second", "start-charge"), ("evc-first", "stop-charge")]), "The lower serial should be car 0, got {}".format(commands)

        # Test 10: a charger with no car index yet is left alone rather than stopped.
        # num_cars is raised by async_automatic_config_evc, but that lands on the base
        # object a cycle later, so briefly there can be more chargers than cars.
        commands = []
        ge = _evc_control_component(commands, num_cars=1)
        ge.evc_device_list = ["evc-first", "evc-second"]
        ge.evc_device = {
            "evc-first": {"serial_number": "EVC100", "status": "preparing"},
            "evc-second": {"serial_number": "EVC200", "status": "charging"},
        }
        ge.entity_attributes = {EVC_PLAN_SENSOR: plan[EVC_PLAN_SENSOR]}

        await ge.charger_control_apply(inside)
        assert commands == [("evc-first", "start-charge")], "Only the charger with a car should be commanded, got {}".format(commands)

        # Test 11: a stop GE Cloud refuses is held as stopped (it may still have landed) but sent again until it confirms
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "charging"}}
        ge.entity_attributes = plan
        refused = []

        async def refuse(uuid, command, params):
            """Refuse the command, as async_send_evc_command reports it: None."""
            refused.append((uuid, command))
            return None

        real_send = ge.async_send_evc_command
        ge.async_send_evc_command = refuse
        try:
            await ge.charger_control_apply(outside)
            assert False, "A refused command should raise"
        except EVCCommandFailed:
            pass
        assert ge.charger_control_state == {"evc-001": False} and "evc-001" in ge.charger_control_unconfirmed, "A refused stop is held but unconfirmed, got {}".format(ge.charger_control_state)

        ge.async_send_evc_command = real_send
        await ge.charger_control_apply(outside)
        assert commands == [("evc-001", "stop-charge")], "The stop should be retried, got {}".format(commands)

        # Test 12: a refused release leaves the charger held, so it is retried and the stopped charger is not stranded
        commands.clear()
        ge._read_only = True
        ge.async_send_evc_command = refuse
        try:
            await ge.charger_control_tick(outside)
            assert False, "A refused release should raise"
        except EVCCommandFailed:
            pass
        assert ge.charger_control_state == {"evc-001": False}, "Predbat still holds the stopped charger"

        ge.async_send_evc_command = real_send
        await ge.charger_control_tick(outside)
        assert commands == [("evc-001", "start-charge")], "The release should be retried, got {}".format(commands)
        assert ge.charger_control_released is not None

        # Test 13: a charger that is already charging inside a window is not sent start-charge, which
        # GE Cloud rejects, but is held as charging so the stop at the end of the window is still sent
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "Charging"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [], "An already charging charger needs no start-charge, got {}".format(commands)
        assert ge.charger_control_state == {"evc-001": True}, "It should be held as charging, got {}".format(ge.charger_control_state)
        await ge.charger_control_apply(outside)
        assert commands == [("evc-001", "stop-charge")], "The end of the window should stop it, got {}".format(commands)

        # Test 14: a charger Predbat stopped that starts itself (its own schedule, plug and go) is
        # stopped again - before the window and after it - rather than left charging all night
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "Preparing"}}
        ge.entity_attributes = plan
        before = tz.localize(datetime(2026, 8, 22, 22, 0))
        await ge.charger_control_apply(before)
        assert commands == [("evc-001", "stop-charge")], "Before the window the charger is stopped, got {}".format(commands)

        commands.clear()
        ge.evc_device["evc-001"]["status"] = "Charging"
        await ge.charger_control_apply(before)
        assert commands == [("evc-001", "stop-charge")], "A charger that started itself should be stopped again, got {}".format(commands)
        assert any("re-applying" in message for message in ge.log_messages), "The drift should be logged"

        # The charger starts itself again before the window, and the window opens on a running charge
        commands.clear()
        await ge.charger_control_apply(inside)
        assert commands == [], "A running charge inside the window needs no command, got {}".format(commands)
        await ge.charger_control_apply(outside)
        assert commands == [("evc-001", "stop-charge")], "The stop at the end of the window must be sent, got {}".format(commands)

        # Test 15: a car that stops drawing inside a window is not sent start-charge over and over
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "Preparing"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [("evc-001", "start-charge")]
        commands.clear()
        ge.evc_device["evc-001"]["status"] = "SuspendedEV"
        await ge.charger_control_apply(inside)
        assert commands == [], "A full or paused car is not drift, got {}".format(commands)

        # Test 16: a start skipped on a stale Charging status is retried once the charger reports Preparing
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "Charging"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [], "Already charging should get no start-charge, got {}".format(commands)
        ge.evc_device["evc-001"]["status"] = "Preparing"
        await ge.charger_control_apply(inside)
        assert commands == [("evc-001", "start-charge")], "A charge that ended before the window should be started, got {}".format(commands)

        # Test 17: a window that opens on SuspendedEV (the car has paused the session - full, or its own
        # timer) sends no start-charge, which GE Cloud rejects every cycle, but is held as charging so the
        # stop at the end of the window is still sent
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "SuspendedEV"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        await ge.charger_control_apply(inside)
        assert commands == [], "A car that has paused the session needs no start-charge, got {}".format(commands)
        assert ge.charger_control_state == {"evc-001": True}, "It should be held as charging, got {}".format(ge.charger_control_state)
        assert any("paused by the car" in message for message in ge.log_messages), "The skip should be logged"
        await ge.charger_control_apply(outside)
        assert commands == [("evc-001", "stop-charge")], "The end of the window should stop it, got {}".format(commands)

        # The session ends inside the window (Preparing: plugged, no session), so the start is sent after all
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "SuspendedEV"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [], "The window should open with the start skipped, got {}".format(commands)
        ge.evc_device["evc-001"]["status"] = "Preparing"
        await ge.charger_control_apply(inside)
        assert commands == [("evc-001", "start-charge")], "A charger back at Preparing should be started, got {}".format(commands)

        # Test 18: SuspendedEVSE is the session suspended at the charger end, which start-charge is for, so it is still
        # sent - skipping it could leave a charger Predbat (or its own schedule) paused held as charging all window
        commands = []
        ge = _evc_control_component(commands)
        ge.evc_device_list = ["evc-001"]
        ge.evc_device = {"evc-001": {"serial_number": "EVC100", "status": "SuspendedEVSE"}}
        ge.entity_attributes = plan
        await ge.charger_control_apply(inside)
        assert commands == [("evc-001", "start-charge")], "A charger that paused the session should be started, got {}".format(commands)

        return 0

    return run_async(test())


def _test_givenergy_model_is_hybrid(my_predbat):
    """utils.givenergy_model_is_hybrid(): True for a model that names a hybrid (including an AIO Hybrid), False for an AC, AIO or All-in-One model, None otherwise."""
    cases = [
        ("GIV-HY5.0", True),
        ("GIV-HY3.6", True),
        ("Hybrid HV Gen3", True),
        # GE Cloud device models seen in the field
        ("GIV-HY-8.0-G3-HV", True),
        ("GIV-HY-10.0-G3-HV", True),
        ("GIV-3HY-11", True),
        ("ALPS HY-6.0-GL", True),
        ("GIV-AIO-AC-13.5-12.0", False),
        ("GIV-AIO-GW2", False),
        ("All-In-One", False),
        # Gateway hub model classes
        ("Hybrid Gen1", True),
        ("Hybrid Gen3+", True),
        ("Hybrid Gen4", True),
        ("Hybrid 3ph", True),
        ("Polar", None),
        ("AC Gen2+", False),
        ("AIO Commercial", False),
        ("AIO Hybrid", True),
        # Every model string the Gateway hub's network scanner writes into inv.model (network_scanner.cpp): the
        # GivEnergy ones are scan names, never a model class, and the other brands' only state a range
        ("Solis Hybrid", True),
        ("Solis AC-Coupled", False),
        ("GivEnergy", None),
        ("GivEnergy (no serial)", None),
        ("GivEnergy EMS WE2208G123", None),
        ("GivEnergy Gateway WK2316G484", None),
        ("Sofar G3", None),
        ("Growatt SPH", None),
        ("Deye/Sunsynk", None),
        ("Unknown Inverter", None),
        ("Modbus Device", None),
        # Names that say nothing about the coupling: unknown, so the user's switch is left alone
        ("GivEnergy WJ2330G027", None),
        ("Unknown", None),
        ("PV", None),
        ("GIV-PV-3.6-G3", None),
        ("GIV-AC3.0", False),
        ("GIV-AC3.0-RACK", False),
        ("AC 3ph", False),
        ("GIV-AIO", False),
        ("GIV-AIO3.6", False),
        ("All-in-One", False),
        ("All in One", False),
        ("all_in_one", False),
        ("AllInOne", False),
        # A coordinator's own model says nothing about the inverters it fronts: unknown
        ("Gateway", None),
        ("GIV-GATEWAY", None),
        ("Plant EMS", None),
        ("EMS", None),
        # "ems" only as a whole word
        ("Home Systems Hybrid", True),
        ("", None),
        (None, None),
        (5, None),
    ]
    for model, expected in cases:
        got = givenergy_model_is_hybrid(model)
        assert got is expected, "givenergy_model_is_hybrid({!r}) should be {}, got {}".format(model, expected, got)
    print("PASS: givenergy_model_is_hybrid")
    return 0


def _test_hybrid_detection(my_predbat):
    """Each driven record reports hybrid from its own device's model, and async_automatic_config() no longer writes the inverter_hybrid switch itself."""

    def records_for(batteries_info, gateway=None, pv=None):
        """(ge, {device_id: hybrid or "absent"}) for an install of batteries {serial: model}, optionally behind a gateway, with PV-only devices {serial: model}."""
        info = {serial: {"info": {"model": model}} for serial, model in dict(batteries_info, **(pv or {})).items()}
        devices = {"ems": None, "gateway": gateway, "battery": list(batteries_info), "pv": list(pv or {}), "battery_meters": {}}
        settings = {serial: {} for serial in batteries_info}
        if gateway:
            settings[gateway] = {}
        ge = _record_component(devices, settings, info=info)
        records = validated_inverters(ge.build_discovery())
        return ge, {record["device_id"]: record.get("hybrid", "absent") for record in records}

    # Each device's own model decides its own record
    assert records_for({"INV001": "GIV-HY3.6"})[1] == {"gecloud:INV001": True}
    assert records_for({"INV001": "GIV-AC3.0"})[1] == {"gecloud:INV001": False}
    assert records_for({"INV001": "GIV-AIO3.6"})[1] == {"gecloud:INV001": False}
    assert records_for({"INV001": "GIV-AC3.0-RACK"})[1] == {"gecloud:INV001": False}
    assert records_for({"INV001": "GIV-HY3.6", "INV002": "GIV-AC3.0"})[1] == {"gecloud:INV001": True, "gecloud:INV002": False}
    # No model: unknown, so the record leaves hybrid out
    assert records_for({"INV001": ""})[1] == {"gecloud:INV001": "absent"}
    # A PV-only record carries no hybrid, whatever its model
    assert records_for({"INV001": "GIV-HY3.6"}, pv={"PV001": "GIV-PV"})[1] == {"gecloud:INV001": True, "gecloud:PV001": "absent"}
    # A gateway record is never hybrid - a GivEnergy Gateway fronts All-in-Ones or AC3s - whatever the fronted models say
    for models in ({"INV001": "GIV-AIO", "INV002": "GIV-AIO"}, {"INV001": "GIV-HY5.0", "INV002": "GIV-AC3.0"}, {"INV001": "GIV-HY5.0", "INV002": "GIV-HY5.0"}, {"INV001": "", "INV002": ""}):
        assert records_for(models, gateway="GW001")[1] == {"gecloud:GW001": False}, models

    # async_automatic_config() writes no inverter_hybrid switch and logs no model detection: discovery owns the switch
    for model in ("GIV-HY3.6", "GIV-AC3.0", ""):
        ge, _ = records_for({"INV001": model})
        run_async(ge.async_automatic_config(ge.devices_dict))
        _assert_no_binding_written(ge)
        assert ge.base.ha_interface.external_states == {}, "GE Cloud wrote {} itself".format(ge.base.ha_interface.external_states)
        assert not [line for line in ge.log_messages if "Detected inverter model" in line], ge.log_messages
    print("PASS: records report hybrid from the device model and GE Cloud writes no inverter_hybrid switch")
    return 0


def _test_force_charge_control(my_predbat):
    """GH#5040: on devices exposing both charge switches, Force Charge is the scheduled charge control and AC Charge is held on"""

    async def test():
        # --- Part A: the previous automatic configuration binds the right switch as scheduled_charge_enable ---

        ge = MockGECloudDirect()

        # A device exposing both charge switches (the 3-phase GEC register family) must bind
        # enable_force_charge, as that is the switch that actually gates the timed grid charge.
        ge.config_args = {}
        ge.settings = {"battery001": {"reg1": {"name": "Enable_AC_Charge"}, "reg2": {"name": "Enable_Force_Charge"}, "reg3": {"name": "Enable_Force_Discharge"}}}
        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        expect = ["switch.predbat_gecloud_battery001_enable_force_charge"]
        if bound.get("scheduled_charge_enable") != expect:
            print("ERROR: Both switches present should bind enable_force_charge, got {}".format(bound.get("scheduled_charge_enable")))
            return 1
        if not any("force charge: True" in message for message in ge.log_messages):
            print("ERROR: Expected the detected-features log to report force charge: True")
            return 1

        # The detected-features flag is a substring match, so a suffixed spelling still reports it.
        ge.config_args = {}
        ge.log_messages = []
        ge.settings = {"battery001": {"reg1": {"name": "Enable_AC_Charge"}, "reg2": {"name": "Enable_Force_Charge_2"}}}
        devices = {"ems": None, "gateway": None, "battery": ["battery001"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        if not any("force charge: True" in message for message in ge.log_messages):
            print("ERROR: A suffixed force charge register should still report force charge: True")
            return 1

        # A standard device with only enable_ac_charge is unchanged by the new precedence.
        ge.config_args = {}
        ge.settings = {"battery002": {"reg1": {"name": "Enable_AC_Charge"}}}
        devices = {"ems": None, "gateway": None, "battery": ["battery002"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        expect = ["switch.predbat_gecloud_battery002_enable_ac_charge"]
        if bound.get("scheduled_charge_enable") != expect:
            print("ERROR: enable_ac_charge alone should still bind enable_ac_charge, got {}".format(bound.get("scheduled_charge_enable")))
            return 1

        # ac_charge_enable still wins over enable_ac_charge when there is no force charge register.
        ge.config_args = {}
        ge.settings = {"battery003": {"reg1": {"name": "AC_Charge_Enable"}, "reg2": {"name": "Enable_AC_Charge"}}}
        devices = {"ems": None, "gateway": None, "battery": ["battery003"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        expect = ["switch.predbat_gecloud_battery003_ac_charge_enable"]
        if bound.get("scheduled_charge_enable") != expect:
            print("ERROR: ac_charge_enable should still take precedence over enable_ac_charge, got {}".format(bound.get("scheduled_charge_enable")))
            return 1

        # Register sets can differ between inverters on one site, so the choice is made per device.
        ge.config_args = {}
        ge.settings = {
            "battery001": {"reg1": {"name": "Enable_AC_Charge"}, "reg2": {"name": "Enable_Force_Charge"}},
            "battery002": {"reg1": {"name": "Enable_AC_Charge"}},
        }
        devices = {"ems": None, "gateway": None, "battery": ["battery001", "battery002"]}
        await ge.async_automatic_config(devices)
        bound = _legacy_args(ge, devices)

        expect = ["switch.predbat_gecloud_battery001_enable_force_charge", "switch.predbat_gecloud_battery002_enable_ac_charge"]
        if bound.get("scheduled_charge_enable") != expect:
            print("ERROR: Mixed register sets should bind per device, got {}".format(bound.get("scheduled_charge_enable")))
            return 1

        _assert_no_binding_written(ge)

        # --- Part B: enable_default_options holds enable_ac_charge on as the static enable ---

        ge_cloud = MockGECloudDirect()
        ge_cloud.settings = {"test123": {}}

        write_calls = []

        async def mock_write(device, key, value):
            write_calls.append({"device": device, "key": key, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        # Force charge present and AC charge off — AC charge must be turned on and left on.
        registers = {
            200: {"name": "Enable_AC_Charge", "value": False, "validation_rules": []},
            201: {"name": "Enable_Force_Charge", "value": False, "validation_rules": []},
        }
        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 1 or write_calls[0]["key"] != 200 or write_calls[0]["value"] is not True:
            print("ERROR: Expected a single write enabling Enable_AC_Charge, got {}".format(write_calls))
            return 1
        if not result:
            print("ERROR: enable_default_options should report a change when enabling AC charge")
            return 1
        if registers[200]["value"] is not True:
            print("ERROR: Enable_AC_Charge register should be updated to True, got {}".format(registers[200]["value"]))
            return 1
        # The scheduled charge control itself is Predbat's to drive per slot, so it is never written here.
        if registers[201]["value"] is not False:
            print("ERROR: Enable_Force_Charge must be left for Predbat to drive, got {}".format(registers[201]["value"]))
            return 1

        # Already on — nothing to write.
        write_calls.clear()
        registers = {
            200: {"name": "Enable_AC_Charge", "value": True, "validation_rules": []},
            201: {"name": "Enable_Force_Charge", "value": True, "validation_rules": []},
        }
        result = await ge_cloud.enable_default_options("test123", registers)

        if write_calls:
            print("ERROR: Should not write when Enable_AC_Charge is already on, got {}".format(write_calls))
            return 1
        if result:
            print("ERROR: enable_default_options should report no change when Enable_AC_Charge is already on")
            return 1

        # No force charge register — enable_ac_charge is itself the scheduled charge control on this
        # device, so Predbat must not force it on.
        write_calls.clear()
        registers = {200: {"name": "Enable_AC_Charge", "value": False, "validation_rules": []}}
        result = await ge_cloud.enable_default_options("test123", registers)

        if write_calls:
            print("ERROR: Should not touch Enable_AC_Charge without a force charge register, got {}".format(write_calls))
            return 1
        if result:
            print("ERROR: enable_default_options should report no change on a standard device")
            return 1
        if registers[200]["value"] is not False:
            print("ERROR: Enable_AC_Charge should be untouched on a standard device, got {}".format(registers[200]["value"]))
            return 1

        # The AC charge upper limit switch shares the enable_ac_charge prefix and is a different
        # control, so none of its known spellings may be force-enabled. Enable_AC_Charge_Upper_Limit
        # is the one the pre-existing "enable_" guard above does not catch, so it pins the exclusion.
        for limit_name in ("Enable_AC_Charge_Upper_Percent_Limit", "Enable_AC_Charge_1_Upper_SOC_Percent_Limit", "Enable_AC_Charge_Upper_Limit"):
            write_calls.clear()
            registers = {
                202: {"name": limit_name, "value": False, "validation_rules": []},
                201: {"name": "Enable_Force_Charge", "value": False, "validation_rules": []},
            }
            result = await ge_cloud.enable_default_options("test123", registers)

            if write_calls:
                print("ERROR: {} should not be force-enabled, got {}".format(limit_name, write_calls))
                return 1
            if registers[202]["value"] is not False:
                print("ERROR: {} should be left untouched, got {}".format(limit_name, registers[202]["value"]))
                return 1
            if result:
                print("ERROR: enable_default_options should report no change for {}".format(limit_name))
                return 1

        # A firmware that names the switch with a suffix is still matched, as the register family is
        # spelled inconsistently across GE devices.
        write_calls.clear()
        registers = {
            203: {"name": "Enable_AC_Charge_2", "value": False, "validation_rules": []},
            201: {"name": "Enable_Force_Charge", "value": False, "validation_rules": []},
        }
        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 1 or write_calls[0]["key"] != 203 or write_calls[0]["value"] is not True:
            print("ERROR: A suffixed Enable_AC_Charge register should still be enabled, got {}".format(write_calls))
            return 1
        if not result:
            print("ERROR: enable_default_options should report a change when a suffixed register is enabled")
            return 1

        # A rejected write is reported and does not count as a change.
        async def mock_write_fail(device, key, value):
            write_calls.append({"device": device, "key": key, "value": value})
            return None

        write_calls.clear()
        ge_cloud.log_messages = []
        ge_cloud.async_write_inverter_setting = mock_write_fail
        registers = {
            200: {"name": "Enable_AC_Charge", "value": False, "validation_rules": []},
            201: {"name": "Enable_Force_Charge", "value": False, "validation_rules": []},
        }
        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 1:
            print("ERROR: Expected one attempted write on the failure path, got {}".format(write_calls))
            return 1
        if result:
            print("ERROR: A failed write should not report a change")
            return 1
        if not any("Failed to enable AC charge" in message for message in ge_cloud.log_messages):
            print("ERROR: Expected a warning when the AC charge write fails, got {}".format(ge_cloud.log_messages))
            return 1

        return 0

    return asyncio.run(test())


def _test_enable_default_options_skips_discharge_target(my_predbat):
    """enable_default_options must not reset the register Predbat drives as discharge_target_soc"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.settings = {"test123": {}, "other456": {}}

        write_calls = []

        async def mock_write(device, key, value):
            write_calls.append({"device": device, "key": key, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        # Predbat drives the DC discharge 1 lower SoC limit on test123 as the export target
        ge_cloud.config_args["discharge_target_soc"] = ["number.predbat_gecloud_test123_dc_discharge_1_lower_soc_percent_limit"]

        # The configured export target register must be left alone
        registers = {100: {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit", "value": 50, "validation_rules": []}}
        result = await ge_cloud.enable_default_options("test123", registers)
        if write_calls:
            print("ERROR: Expected no write to the configured discharge target register, got {}".format(write_calls))
            return 1
        if result:
            print("ERROR: enable_default_options should report no change when only the discharge target matched")
            return 1
        if registers[100]["value"] != 50:
            print("ERROR: Discharge target register value should be untouched, got {}".format(registers[100]["value"]))
            return 1

        # Other lower SoC registers on the same device are still reset to 4%
        write_calls.clear()
        registers = {101: {"name": "Export_SOC_Percent_Limit", "value": 50, "validation_rules": []}}
        result = await ge_cloud.enable_default_options("test123", registers)
        if len(write_calls) != 1 or write_calls[0]["value"] != 4:
            print("ERROR: Expected Export_SOC_Percent_Limit to still be reset to 4, got {}".format(write_calls))
            return 1

        # The same register on a device Predbat is not driving is still reset to 4%
        write_calls.clear()
        registers = {100: {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit", "value": 50, "validation_rules": []}}
        result = await ge_cloud.enable_default_options("other456", registers)
        if len(write_calls) != 1 or write_calls[0]["value"] != 4:
            print("ERROR: Expected the register on other456 to still be reset to 4, got {}".format(write_calls))
            return 1

        # With no discharge target configured (inverter lacks the feature) the reset still applies
        ge_cloud.config_args["discharge_target_soc"] = None
        write_calls.clear()
        registers = {100: {"name": "DC_Discharge_1_Lower_SOC_Percent_Limit", "value": 50, "validation_rules": []}}
        result = await ge_cloud.enable_default_options("test123", registers)
        if len(write_calls) != 1 or write_calls[0]["value"] != 4:
            print("ERROR: Expected the reset to apply when no discharge target is configured, got {}".format(write_calls))
            return 1

        return 0

    return asyncio.run(test())


def _test_enable_default_options(my_predbat):
    """Test enabling default options for inverter settings"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.settings = {"test123": {}}

        # Test 1: Export SOC percent limit that needs fixing (value > 4)
        registers = {100: {"name": "Export_SOC_Percent_Limit", "value": 10, "validation_rules": []}}

        write_calls = []

        async def mock_write(device, key, value):
            write_calls.append({"device": device, "key": key, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting export SOC limit")
            return 1
        if len(write_calls) != 1:
            print("ERROR: Expected 1 write call, got {}".format(len(write_calls)))
            return 1
        if write_calls[0]["value"] != 4:
            print("ERROR: Expected value=4 for export SOC limit, got {}".format(write_calls[0]["value"]))
            return 1
        if registers[100]["value"] != 4:
            print("ERROR: Register value should be updated to 4, got {}".format(registers[100]["value"]))
            return 1

        # Test 2: Export SOC percent limit already at correct value (4)
        write_calls = []
        registers = {100: {"name": "Export_SOC_Percent_Limit", "value": 4, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should return False when no changes needed")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Expected 0 write calls when value already correct, got {}".format(len(write_calls)))
            return 1

        # Test 3: Discharge SOC percent limit that needs fixing (None value)
        write_calls = []
        registers = {101: {"name": "DC_Discharge_SOC_Percent_Limit", "value": None, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting discharge SOC limit")
            return 1
        if write_calls[0]["value"] != 4:
            print("ERROR: Expected value=4 for discharge SOC limit, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 4: AC charge upper percent limit that needs fixing (value < 100)
        write_calls = []
        registers = {102: {"name": "AC_Charge_Upper_Percent_Limit", "value": 95, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting AC charge limit")
            return 1
        if write_calls[0]["value"] != 100:
            print("ERROR: Expected value=100 for AC charge limit, got {}".format(write_calls[0]["value"]))
            return 1
        if registers[102]["value"] != 100:
            print("ERROR: Register value should be updated to 100, got {}".format(registers[102]["value"]))
            return 1

        # Test 5: Inverter max output active power percent that needs fixing
        write_calls = []
        registers = {103: {"name": "Inverter_Max_Output_Active_Power_Percent", "value": 80, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting max output power")
            return 1
        if write_calls[0]["value"] != 100:
            print("ERROR: Expected value=100 for max output power, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 6: Skip enable_ settings (like enable_ac_charge_upper_percent_limit)
        write_calls = []
        registers = {104: {"name": "Enable_AC_Charge_Upper_Percent_Limit", "value": 50, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should skip enable_ settings")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write to enable_ settings, got {} calls".format(len(write_calls)))
            return 1

        # Test 7: Real-time control needs enabling (value is False/None)
        write_calls = []
        registers = {105: {"name": "Real_Time_Control", "value": False, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when enabling real-time control")
            return 1
        if write_calls[0]["value"] is not True:
            print("ERROR: Expected value=True for real-time control, got {}".format(write_calls[0]["value"]))
            return 1
        if registers[105]["value"] is not True:
            print("ERROR: Register value should be updated to True, got {}".format(registers[105]["value"]))
            return 1

        # Test 8: Real-time control already enabled
        write_calls = []
        registers = {105: {"name": "Real_Time_Control", "value": True, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when real-time control already enabled")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write when real-time control already enabled, got {} calls".format(len(write_calls)))
            return 1

        # Test 9: EMS present — real-time control must be skipped (not attempted on inverters)
        write_calls = []
        ge_cloud.ems_device = "ems001"
        registers = {105: {"name": "Real_Time_Control", "value": False, "validation_rules": []}}
        ge_cloud.async_write_inverter_setting = mock_write

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should not enable RTC when EMS device is present")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write RTC when EMS present, got {} calls".format(len(write_calls)))
            return 1

        ge_cloud.ems_device = None

        # Test 10: Write failure should return False
        write_calls = []
        registers = {100: {"name": "Export_SOC_Percent_Limit", "value": 10, "validation_rules": []}}

        async def mock_write_fail(device, key, value):
            write_calls.append({"device": device, "key": key, "value": value})
            return None  # Simulate write failure

        ge_cloud.async_write_inverter_setting = mock_write_fail

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should return False when write fails")
            return 1

        # Test 11: Multiple settings - should process all matching settings
        write_calls = []
        registers = {100: {"name": "Export_SOC_Percent_Limit", "value": 10, "validation_rules": []}, 102: {"name": "AC_Charge_Upper_Percent_Limit", "value": 80, "validation_rules": []}}

        ge_cloud.async_write_inverter_setting = mock_write

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True after processing all matches")
            return 1
        # Should process all matching settings
        if len(write_calls) != 2:
            print("ERROR: Should process all matching settings, got {} calls".format(len(write_calls)))
            return 1

        # Test 12: AC charge slot 2 start time needs resetting
        write_calls = []
        registers = {200: {"name": "AC_Charge_2_Start_Time", "value": "05:30", "validation_rules": []}}
        ge_cloud.async_write_inverter_setting = mock_write

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting AC charge 2 start time")
            return 1
        if len(write_calls) != 1:
            print("ERROR: Expected 1 write call for AC charge 2 start time, got {}".format(len(write_calls)))
            return 1
        if write_calls[0]["value"] != "00:00":
            print("ERROR: Expected value='00:00' for AC charge 2 start time, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 13: AC charge slot 5 end time needs resetting
        write_calls = []
        registers = {201: {"name": "AC_Charge_5_End_Time", "value": "08:00", "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting AC charge 5 end time")
            return 1
        if write_calls[0]["value"] != "00:00":
            print("ERROR: Expected value='00:00' for AC charge 5 end time, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 14: DC discharge slot 3 start time needs resetting
        write_calls = []
        registers = {202: {"name": "DC_Discharge_3_Start_Time", "value": "14:00", "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting DC discharge 3 start time")
            return 1
        if write_calls[0]["value"] != "00:00":
            print("ERROR: Expected value='00:00' for DC discharge 3 start time, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 15: DC discharge slot 10 end time needs resetting
        write_calls = []
        registers = {203: {"name": "DC_Discharge_10_End_Time", "value": "22:30", "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting DC discharge 10 end time")
            return 1
        if write_calls[0]["value"] != "00:00":
            print("ERROR: Expected value='00:00' for DC discharge 10 end time, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 16: AC charge slot 2 start time already at 00:00 - should not write
        write_calls = []
        registers = {200: {"name": "AC_Charge_2_Start_Time", "value": "00:00", "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should return False when AC charge 2 start time already 00:00")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write when time already 00:00, got {} calls".format(len(write_calls)))
            return 1

        # Test 17: AC charge slot 2 start time is None - should not write
        write_calls = []
        registers = {200: {"name": "AC_Charge_2_Start_Time", "value": None, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should return False when AC charge 2 start time is None")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write when time is None, got {} calls".format(len(write_calls)))
            return 1

        # Test 18: AC charge slot 1 should NOT be reset (slots 2-10 only)
        write_calls = []
        registers = {210: {"name": "AC_Charge_1_Start_Time", "value": "05:30", "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should return False for AC charge 1 (not in range 2-10)")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Should not write to AC charge 1 slot, got {} calls".format(len(write_calls)))
            return 1

        # Test 19: Lower SOC percent limit needs fixing
        write_calls = []
        registers = {220: {"name": "Lower_SOC_Percent_Limit", "value": 10, "validation_rules": []}}
        ge_cloud.async_write_inverter_setting = mock_write

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting lower SOC limit")
            return 1
        if write_calls[0]["value"] != 4:
            print("ERROR: Expected value=4 for lower SOC limit, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 20: Upper SOC percent limit needs fixing
        write_calls = []
        registers = {221: {"name": "DC_Discharge_Upper_SOC_Percent_Limit", "value": 95, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting upper SOC limit")
            return 1
        if write_calls[0]["value"] != 100:
            print("ERROR: Expected value=100 for upper SOC limit, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 21: Charge Up To Percent needs fixing
        write_calls = []
        registers = {222: {"name": "Charge_Up_To_Percent", "value": 80, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting charge up to percent")
            return 1
        if write_calls[0]["value"] != 100:
            print("ERROR: Expected value=100 for charge up to percent, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 22: Discharge Down To Percent needs fixing
        write_calls = []
        registers = {223: {"name": "Discharge_Down_To_Percent", "value": 15, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when setting discharge down to percent")
            return 1
        if write_calls[0]["value"] != 4:
            print("ERROR: Expected value=4 for discharge down to percent, got {}".format(write_calls[0]["value"]))
            return 1

        # Test 22a: an inverter whose Discharge Down To % accepts no less than 5 (a 3-phase, between:5,100) already at 5
        # is left alone: writing 4 is accepted but the inverter keeps 5, so every pass would write it again
        write_calls = []
        registers = {223: {"name": "Discharge_Down_To_Percent", "value": 5, "validation_rules": ["between:5,100"]}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result or write_calls:
            print("ERROR: Expected no write for discharge down to percent already at its 5% minimum, got {}".format(write_calls))
            return 1

        # Test 22b: the same inverter above its minimum is brought down to the minimum, not to 4
        write_calls = []
        registers = {223: {"name": "Discharge_Down_To_Percent", "value": 15, "validation_rules": ["between:5,100"]}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result or len(write_calls) != 1 or write_calls[0]["value"] != 5:
            print("ERROR: Expected discharge down to percent set to its 5% minimum, got {}".format(write_calls))
            return 1

        # Test 23: Charge power percentage reset to 100 when the direct power register is present
        write_calls = []
        registers = {
            300: {"name": "Battery_Charge_Power", "value": 3000, "validation_rules": []},
            301: {"name": "Inverter_Charge_Power_Percentage", "value": 50, "validation_rules": []},
        }

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting charge power percentage")
            return 1
        if len(write_calls) != 1:
            print("ERROR: Expected 1 write call for charge power percentage, got {}".format(len(write_calls)))
            return 1
        if write_calls[0]["key"] != 301 or write_calls[0]["value"] != 100:
            print("ERROR: Expected charge power percentage (301) reset to 100, got {}".format(write_calls[0]))
            return 1

        # Test 24: Charge power percentage NOT touched when there is no direct power register
        write_calls = []
        registers = {301: {"name": "Inverter_Charge_Power_Percentage", "value": 50, "validation_rules": []}}

        result = await ge_cloud.enable_default_options("test123", registers)

        if result:
            print("ERROR: enable_default_options should not change charge percentage when power register absent")
            return 1
        if len(write_calls) != 0:
            print("ERROR: Expected 0 write calls when power register absent, got {}".format(len(write_calls)))
            return 1

        # Test 25: Discharge power percentage reset to 100 when the direct power register is present
        write_calls = []
        registers = {
            302: {"name": "Battery_Discharge_Power", "value": 3000, "validation_rules": []},
            303: {"name": "Inverter_Discharge_Power_Percentage", "value": 80, "validation_rules": []},
        }

        result = await ge_cloud.enable_default_options("test123", registers)

        if not result:
            print("ERROR: enable_default_options should return True when resetting discharge power percentage")
            return 1
        if len(write_calls) != 1 or write_calls[0]["key"] != 303 or write_calls[0]["value"] != 100:
            print("ERROR: Expected discharge power percentage (303) reset to 100, got {}".format(write_calls))
            return 1

        # Test 26: Alternative three-phase register names (charge_power_rate) are also reset
        write_calls = []
        registers = {
            304: {"name": "Battery_Charge_Power", "value": 3000, "validation_rules": []},
            305: {"name": "Charge_Power_Rate", "value": 40, "validation_rules": []},
        }

        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 1 or write_calls[0]["key"] != 305 or write_calls[0]["value"] != 100:
            print("ERROR: Expected charge_power_rate (305) reset to 100, got {}".format(write_calls))
            return 1

        # Test 27: discharge_power_rate must be treated as discharge only (it contains the
        # "charge_power_rate" substring) — with only the discharge power register present it should
        # be reset, and no spurious charge reset should occur.
        write_calls = []
        registers = {
            306: {"name": "Battery_Discharge_Power", "value": 3000, "validation_rules": []},
            307: {"name": "Discharge_Power_Rate", "value": 40, "validation_rules": []},
        }

        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 1 or write_calls[0]["key"] != 307 or write_calls[0]["value"] != 100:
            print("ERROR: Expected discharge_power_rate (307) reset to 100 only, got {}".format(write_calls))
            return 1

        # Test 28: Percentage already at 100 — no write needed even when power register present
        write_calls = []
        registers = {
            308: {"name": "Battery_Charge_Power", "value": 3000, "validation_rules": []},
            309: {"name": "Inverter_Charge_Power_Percentage", "value": 100, "validation_rules": []},
        }

        result = await ge_cloud.enable_default_options("test123", registers)

        if len(write_calls) != 0:
            print("ERROR: Expected 0 write calls when percentage already 100, got {}".format(len(write_calls)))
            return 1

        return 0

    return run_async(test())


def _make_run_mocks(ge_cloud, enable_default_calls=None):
    """Attach minimal async mocks to ge_cloud so run() can execute without real I/O."""

    async def mock_get_account():
        return {"standard_timezone": "Europe/London"}

    async def mock_publish_account(_account):
        pass

    async def mock_get_devices():
        return {"battery": ["inv001"], "ems": None, "gateway": None, "pv": [], "battery_meters": {}}

    async def mock_get_evc_devices():
        return []

    async def mock_get_inverter_status(_device, _previous):
        return {}

    async def mock_publish_status(_device, _status):
        pass

    async def mock_get_inverter_meter(_device, _previous):
        return {}

    async def mock_publish_meter(_device, _meter):
        pass

    async def mock_get_device_info(_device, _previous):
        return {}

    async def mock_publish_info(_device, _info):
        pass

    async def mock_get_inverter_settings(_device, **_kwargs):
        return {}

    async def mock_publish_registers(_device, _settings):
        pass

    async def mock_automatic_config(_devices_dict):
        pass

    async def mock_enable_default_options(device, _settings):
        if enable_default_calls is not None:
            enable_default_calls.append(device)

    ge_cloud.async_get_account = mock_get_account
    ge_cloud.publish_account = mock_publish_account
    ge_cloud.async_get_devices = mock_get_devices
    ge_cloud.async_get_evc_devices = mock_get_evc_devices
    ge_cloud.async_get_inverter_status = mock_get_inverter_status
    ge_cloud.publish_status = mock_publish_status
    ge_cloud.async_get_inverter_meter = mock_get_inverter_meter
    ge_cloud.publish_meter = mock_publish_meter
    ge_cloud.async_get_device_info = mock_get_device_info
    ge_cloud.publish_info = mock_publish_info
    ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
    ge_cloud.publish_registers = mock_publish_registers
    ge_cloud.async_automatic_config = mock_automatic_config
    ge_cloud.enable_default_options = mock_enable_default_options


def _ac_charge_gate_registers(force_charge, ac_charge):
    """Registers for a device that gates grid charging behind both Enable AC Charge and Enable Force Charge."""
    return {
        200: {"name": "Enable_AC_Charge", "value": ac_charge, "validation_rules": ["boolean"]},
        201: {"name": "Enable_Force_Charge", "value": force_charge, "validation_rules": ["boolean"]},
        202: {"name": "Enable_AC_Charge_Upper_%_Limit", "value": False, "validation_rules": ["boolean"]},
    }


def _test_ac_charge_gate_on_force_charge(my_predbat):
    """GH#5269: turning enable_force_charge on also turns the enable_ac_charge gate back on if something cleared it"""

    async def test():
        ge_cloud = MockGECloudDirect()
        force_entity = "switch.predbat_gecloud_test123_enable_force_charge"
        ge_cloud.register_entity_map[force_entity] = {"key": 201, "device": "test123"}
        # What async_automatic_config binds on a two-switch device (GH#5040)
        ge_cloud.config_args["scheduled_charge_enable"] = [force_entity]

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        # The gate was cleared (e.g. by an Axle event), so starting the charge must re-enable it
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge=False)}
        await ge_cloud.switch_event(force_entity, "turn_on")
        expect = [{"serial": "test123", "id": 201, "value": True}, {"serial": "test123", "id": 200, "value": True}]
        if write_calls != expect:
            print("ERROR: Expected force charge then AC charge gate written on, got {}".format(write_calls))
            return 1
        if ge_cloud.settings["test123"][200]["value"] is not True:
            print("ERROR: The cached AC charge gate should be updated to on, got {}".format(ge_cloud.settings["test123"][200]["value"]))
            return 1
        if not any("enable_ac_charge is off for test123" in message for message in ge_cloud.log_messages):
            print("ERROR: Expected a warning that the AC charge gate was found off, got {}".format(ge_cloud.log_messages))
            return 1

        # Normal case: the gate is already on, so only the force charge write is made
        write_calls.clear()
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge=True)}
        await ge_cloud.switch_event(force_entity, "turn_on")
        if write_calls != [{"serial": "test123", "id": 201, "value": True}]:
            print("ERROR: Expected only the force charge write when the gate is already on, got {}".format(write_calls))
            return 1

        # A string value read back as "on" counts as on, the same as the published switch state
        write_calls.clear()
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge="on")}
        await ge_cloud.switch_event(force_entity, "turn_on")
        if write_calls != [{"serial": "test123", "id": 201, "value": True}]:
            print("ERROR: A gate reading 'on' should not be rewritten, got {}".format(write_calls))
            return 1

        # Turning force charge off never touches the gate
        write_calls.clear()
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=True, ac_charge=False)}
        await ge_cloud.switch_event(force_entity, "turn_off")
        if write_calls != [{"serial": "test123", "id": 201, "value": False}]:
            print("ERROR: Turning force charge off should not write the gate, got {}".format(write_calls))
            return 1

        # Read only - the gate is never written
        write_calls.clear()
        ge_cloud._read_only = True
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge=False)}
        await ge_cloud.switch_event(force_entity, "turn_on")
        ge_cloud._read_only = False
        if any(call["id"] == 200 for call in write_calls):
            print("ERROR: The gate must not be written in read only mode, got {}".format(write_calls))
            return 1

        # scheduled_charge_enable bound to enable_ac_charge by hand - Predbat drives that switch, so it is never forced on
        write_calls.clear()
        ge_cloud.config_args["scheduled_charge_enable"] = ["switch.predbat_gecloud_test123_enable_ac_charge"]
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge=False)}
        await ge_cloud.switch_event(force_entity, "turn_on")
        ge_cloud.config_args["scheduled_charge_enable"] = [force_entity]
        if write_calls != [{"serial": "test123", "id": 201, "value": True}]:
            print("ERROR: The gate must not be written when enable_ac_charge is the scheduled charge control, got {}".format(write_calls))
            return 1

        # A write-only gate is cached as off on every read, so its state cannot be checked and it is not written
        write_calls.clear()
        registers = _ac_charge_gate_registers(force_charge=False, ac_charge=False)
        registers[200]["validation_rules"] = ["writeonly"]
        ge_cloud.settings = {"test123": registers}
        await ge_cloud.switch_event(force_entity, "turn_on")
        if write_calls != [{"serial": "test123", "id": 201, "value": True}]:
            print("ERROR: A write-only gate should not be written, got {}".format(write_calls))
            return 1

        # Single-switch device: enable_ac_charge is itself the scheduled charge control, so turning it on is one write
        write_calls.clear()
        ac_entity = "switch.predbat_gecloud_test456_enable_ac_charge"
        ge_cloud.register_entity_map[ac_entity] = {"key": 300, "device": "test456"}
        ge_cloud.settings = {"test456": {300: {"name": "Enable_AC_Charge", "value": False, "validation_rules": ["boolean"]}}}
        await ge_cloud.switch_event(ac_entity, "turn_on")
        if write_calls != [{"serial": "test456", "id": 300, "value": True}]:
            print("ERROR: A single-switch device should get only the one write, got {}".format(write_calls))
            return 1
        if ge_cloud.ac_charge_gate_keys("test456") != []:
            print("ERROR: A device without enable_force_charge has no AC charge gate, got {}".format(ge_cloud.ac_charge_gate_keys("test456")))
            return 1

        return 0

    return run_async(test())


def _test_gateway_not_swept_every_cycle(my_predbat):
    """A Gateway follows the same register rules as any device: no read on a 10 minute cycle once it has been read"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.gateway_device = "gw001"
        ge_cloud.device_list = ["gw001"]
        ge_cloud.devices_dict = {"battery": [], "ems": None, "gateway": "gw001", "pv": []}
        ge_cloud.pending_writes = {"gw001": []}
        ge_cloud.settings = {"gw001": {"1": {"name": "Battery Reserve % Limit", "value": 4, "validation_rules": ["between:0,100"]}}}
        ge_cloud.default_options_stamp = ge_cloud.now_utc_exact
        ge_cloud.settings_read_stamps = {"gw001": {"full": ge_cloud.now_utc_exact, "control": ge_cloud.now_utc_exact}}
        reads = []

        async def benign(*args, **kwargs):
            """Stand in for the polling and publishing this test does not look at."""
            return {}

        async def mock_read(device, *args, **kwargs):
            reads.append(device)
            return {}

        for name in ("update_account", "update_site", "async_get_inverter_status", "publish_status", "async_get_inverter_meter", "publish_meter", "async_get_device_info", "publish_info", "publish_site_export_limit", "publish_registers"):
            setattr(ge_cloud, name, benign)
        ge_cloud.async_get_inverter_settings = mock_read
        ge_cloud.read_inverter_settings = mock_read
        await ge_cloud.run(seconds=600, first=False)
        if reads:
            print("ERROR: a Gateway read in the last 12 hours should not be re-read on a 10 minute cycle, got {}".format(reads))
            return 1
        return 0

    return run_async(test())


def _test_control_registers_include_ac_charge_gate(my_predbat):
    """The registers read on the 12 hour control cadence are the ones apps.yaml names plus the AC charge gate Predbat re-asserts (GH#5269)"""
    ge_cloud = MockGECloudDirect()
    force_entity = "switch.predbat_gecloud_inv001_enable_force_charge"
    gate_entity = "switch.predbat_gecloud_inv001_enable_ac_charge"
    ge_cloud.register_entity_map[force_entity] = {"key": 201, "device": "inv001"}
    ge_cloud.register_entity_map[gate_entity] = {"key": 200, "device": "inv001"}
    ge_cloud.register_entity_map["switch.predbat_gecloud_inv001_enable_ac_charge_upper_percent_limit"] = {"key": 202, "device": "inv001"}
    ge_cloud.config_args["scheduled_charge_enable"] = [force_entity]
    ge_cloud.settings = {"inv001": _ac_charge_gate_registers(force_charge=False, ac_charge=True)}
    keys = ge_cloud.control_register_keys("inv001")
    if keys != {200, 201}:
        print("ERROR: control registers should be the bound force charge switch and the AC charge gate, got {}".format(keys))
        return 1
    return 0


def _test_ac_charge_gate_on_settings_refresh(my_predbat):
    """GH#5269: a settings refresh re-enables a cleared AC charge gate only while force charging (here the ge_cloud_poll_settings 10 minute sweep)"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud.poll_settings = True
        ge_cloud.config_args["scheduled_charge_enable"] = ["switch.predbat_gecloud_inv001_enable_force_charge"]
        enable_default_calls = []
        _make_run_mocks(ge_cloud, enable_default_calls)

        # What the next settings re-read returns, standing in for whatever the inverter now holds
        inverter_registers = {"registers": _ac_charge_gate_registers(force_charge=False, ac_charge=True)}

        async def mock_get_inverter_settings(_device, **_kwargs):
            return copy.deepcopy(inverter_registers["registers"])

        write_calls = []

        async def mock_write(serial, setting_id, value):
            write_calls.append({"serial": serial, "id": setting_id, "value": value})
            return {"value": value}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_get_inverter_settings = mock_get_inverter_settings
        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish

        await ge_cloud.run(seconds=0, first=True)
        if write_calls:
            print("ERROR: Nothing should be written while the gate is on, got {}".format(write_calls))
            return 1

        # Mid-charge something clears the gate - well inside the 24 hour enable_default_options window
        inverter_registers["registers"] = _ac_charge_gate_registers(force_charge=True, ac_charge=False)
        await ge_cloud.run(seconds=600, first=False)
        if write_calls != [{"serial": "inv001", "id": 200, "value": True}]:
            print("ERROR: Expected the refresh to turn the AC charge gate back on, got {}".format(write_calls))
            return 1

        # Not force charging - leave the switch to whoever turned it off (e.g. an Axle event)
        write_calls.clear()
        inverter_registers["registers"] = _ac_charge_gate_registers(force_charge=False, ac_charge=False)
        await ge_cloud.run(seconds=1200, first=False)
        if write_calls:
            print("ERROR: The gate must not be written while not force charging, got {}".format(write_calls))
            return 1

        # scheduled_charge_enable bound to enable_ac_charge by hand - Predbat turned it off to end a charge, so leave it
        ge_cloud.config_args["scheduled_charge_enable"] = ["switch.predbat_gecloud_inv001_enable_ac_charge"]
        inverter_registers["registers"] = _ac_charge_gate_registers(force_charge=True, ac_charge=False)
        await ge_cloud.run(seconds=1500, first=False)
        ge_cloud.config_args["scheduled_charge_enable"] = ["switch.predbat_gecloud_inv001_enable_force_charge"]
        if write_calls:
            print("ERROR: The gate must not be written when enable_ac_charge is the scheduled charge control, got {}".format(write_calls))
            return 1

        # An active Axle VPP event forces read only through the attribute alone, with the switch still off.
        # Neither the gate nor the 24 hour enable_default_options pass may write, even once that pass is due.
        ge_cloud.base.set_read_only = True
        enable_default_calls.clear()
        ge_cloud._now_utc_exact = ge_cloud.default_options_stamp + timedelta(hours=25)
        await ge_cloud.run(seconds=1800, first=False)
        if write_calls:
            print("ERROR: The gate must not be written while an Axle event forces read only, got {}".format(write_calls))
            return 1
        if enable_default_calls:
            print("ERROR: The 24 hour enable_default_options pass must wait while an Axle event forces read only, got {}".format(enable_default_calls))
            return 1
        del ge_cloud.base.set_read_only

        # Read only switch - never written
        ge_cloud._read_only = True
        await ge_cloud.run(seconds=2400, first=False)
        if write_calls:
            print("ERROR: The gate must not be written in read only mode, got {}".format(write_calls))
            return 1

        return 0

    return run_async(test())


def _test_run_read_only_skips_reset(my_predbat):
    """enable_default_options is NOT called when predbat is in read-only mode"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud._read_only = True

        enable_default_calls = []
        _make_run_mocks(ge_cloud, enable_default_calls)

        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True")
            return 1

        if enable_default_calls:
            print("ERROR: enable_default_options should NOT be called in read-only mode, got calls for: {}".format(enable_default_calls))
            return 1

        if ge_cloud.default_options_stamp is not None:
            print("ERROR: default_options_stamp should remain None when skipped due to read-only mode")
            return 1

        return 0

    return run_async(test())


def _test_run_enables_reset_after_read_only(my_predbat):
    """enable_default_options IS called on the first run after read-only mode is disabled"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud._read_only = True

        enable_default_calls = []
        _make_run_mocks(ge_cloud, enable_default_calls)

        # First run in read-only mode — reset should be skipped
        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True on first run")
            return 1

        if enable_default_calls:
            print("ERROR: enable_default_options should NOT be called in read-only mode, got: {}".format(enable_default_calls))
            return 1
        if ge_cloud.default_options_stamp is not None:
            print("ERROR: default_options_stamp should be None after read-only first run")
            return 1

        # Disable read-only — next 10-minute settings tick should trigger the reset
        ge_cloud._read_only = False
        result = await ge_cloud.run(seconds=600, first=False)
        if not result:
            print("ERROR: run() should return True on second run")
            return 1

        if not enable_default_calls:
            print("ERROR: enable_default_options should be called once read-only is disabled")
            return 1
        if enable_default_calls != ["inv001"]:
            print("ERROR: Expected enable_default_options called for inv001, got: {}".format(enable_default_calls))
            return 1
        if ge_cloud.default_options_stamp is None:
            print("ERROR: default_options_stamp should be set after reset ran")
            return 1

        # Verify the reset does not run again on subsequent ticks within 24 hours
        enable_default_calls.clear()
        await ge_cloud.run(seconds=1200, first=False)
        if enable_default_calls:
            print("ERROR: enable_default_options should not be called again within 24 hours")
            return 1

        return 0

    return run_async(test())


def _test_run_enables_reset_after_24h(my_predbat):
    """enable_default_options re-runs after 24 hours have elapsed"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        ge_cloud._read_only = False

        enable_default_calls = []
        _make_run_mocks(ge_cloud, enable_default_calls)

        # First run — should call enable_default_options
        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True on first run")
            return 1
        if not enable_default_calls:
            print("ERROR: enable_default_options should be called on first run")
            return 1

        # Subsequent run within 24 hours — should NOT call again
        enable_default_calls.clear()
        ge_cloud._now_utc_exact = ge_cloud.default_options_stamp + timedelta(hours=23, minutes=59)
        await ge_cloud.run(seconds=600, first=False)
        if enable_default_calls:
            print("ERROR: enable_default_options should not be called again within 24 hours")
            return 1

        # Run after 24 hours have elapsed — should call again
        enable_default_calls.clear()
        ge_cloud._now_utc_exact = ge_cloud.default_options_stamp + timedelta(hours=24)
        result = await ge_cloud.run(seconds=1200, first=False)
        if not result:
            print("ERROR: run() should return True on 24h run")
            return 1
        if not enable_default_calls:
            print("ERROR: enable_default_options should be called again after 24 hours")
            return 1
        if enable_default_calls != ["inv001"]:
            print("ERROR: Expected enable_default_options called for inv001, got: {}".format(enable_default_calls))
            return 1

        return 0

    return run_async(test())


# =============================================================================
# GECloudData serial from discovery and the EMS
# =============================================================================

# What GECloudData logs, once per EMS episode, while GE Cloud's records say the site is behind an EMS
CLOUD_DATA_EMS_SKIP = "GECloud: GE Cloud Data is not used behind a GivEnergy EMS - skipping the history download"
# What GECloudData logs when it has no serial from apps.yaml and GE Cloud has reported nothing
CLOUD_DATA_NO_SERIAL = "Error: GECloud: GE Cloud Data has no serial to download history for - set ge_cloud_serial, or enable GivEnergy Cloud Direct so it can report one"


class _CloudDataBase:
    """A base holding only a real Coordinator under components, the way GECloudData reads discovery in Predbat."""

    class _Components:
        """The components registry, holding the coordinator only."""

        def __init__(self, coordinator):
            """Hold the coordinator."""
            self.coordinator = coordinator

    def __init__(self):
        """A coordinator on this base, logging nowhere, with no HA interface yet: it stores reports and writes nothing."""
        self.ha_interface = None
        self.components = self._Components(Coordinator(self))

    def log(self, message):
        """Discard the coordinator's log."""


def _report_gecloud(ge_data, devices):
    """File GE Cloud's discovery report for `devices` with ge_data's coordinator, as GECloudDirect's run() does; None files an empty report."""
    ge = _record_component(devices or {}, {serial: dict(GEC_FULL_REGISTERS) for serial in (devices or {}).get("battery", []) + [(devices or {}).get("gateway")] if serial})
    ge_data.base.components.coordinator.report("gecloud", dict(ge.build_discovery(), automatic=True))


def _cloud_data(devices=None, config=None):
    """A MockGECloudData with no serial of its own, on a base whose coordinator holds GE Cloud's report for `devices` (None: GE Cloud has not reported)."""
    ge_data = MockGECloudData()
    ge_data.ge_cloud_serial = None
    ge_data.config_args = dict(config or {})
    ge_data.base = _CloudDataBase()
    if devices is not None:
        _report_gecloud(ge_data, devices)
    return ge_data


def _record_downloads(ge_data):
    """Replace ge_data.download_ge_data with a recorder: returns the list of serials each download was asked for."""
    downloads = []

    async def download(now_utc):
        """Note the serial this download would fetch."""
        downloads.append(ge_data.ge_cloud_serial)
        return True

    ge_data.download_ge_data = download
    return downloads


def _direct_devices(*batteries):
    """A GE Cloud device list of directly driven batteries, no gateway or EMS."""
    return {"ems": None, "gateway": None, "battery": list(batteries), "pv": [], "battery_meters": {}}


def _test_cloud_data_serial_from_apps_yaml(my_predbat):
    """The user's ge_cloud_serial wins over what discovery reports, and is the serial downloaded."""
    ge_data = _cloud_data(_direct_devices("ce1111g111"), config={"ge_cloud_serial": "user001"})
    downloads = _record_downloads(ge_data)
    assert ge_data.resolve_serial() == "user001", ge_data.resolve_serial()
    assert run_async(ge_data.run(0, True)) is True
    assert downloads == ["user001"], downloads
    print("PASS: ge_cloud_serial from apps.yaml wins")
    return 0


def _test_cloud_data_serial_from_record(my_predbat):
    """With no ge_cloud_serial the serial is a direct GE Cloud record's own hardware serial."""
    ge_data = _cloud_data(_direct_devices("ce1111g111"))
    records = ge_data.discovery_inverter_records("gecloud")
    assert [record["device_id"] for record in records] == ["gecloud:ce1111g111"], records
    assert ge_data.resolve_serial() == "ce1111g111", ge_data.resolve_serial()
    # No GE Cloud report and no apps.yaml value: no serial
    assert _cloud_data().resolve_serial() is None
    print("PASS: serial from a direct GE Cloud record")
    return 0


def _test_cloud_data_serial_from_gateway(my_predbat):
    """A gateway record gives the first battery it fronts, as the old ge_cloud_serial write did."""
    ge_data = _cloud_data({"ems": None, "gateway": "gw001", "battery": ["b1", "b2"], "pv": [], "battery_meters": {}})
    records = ge_data.discovery_inverter_records("gecloud")
    assert [(record["device_id"], record.get("serials")) for record in records] == [("gecloud:gw001", ["b1", "b2"])], records
    assert ge_data.resolve_serial() == "b1", ge_data.resolve_serial()
    print("PASS: serial from a gateway record's first fronted battery")
    return 0


def _test_cloud_data_serial_lowest_slot(my_predbat):
    """Of several GE Cloud records the one in the lowest slot gives the serial; with no slots, the first reported."""
    ge_data = _cloud_data(_direct_devices("a1", "b1"))
    assert ge_data.resolve_serial() == "a1", "no slots yet: report order, got {}".format(ge_data.resolve_serial())
    ge_data.base.components.coordinator.slot_map = {"gecloud:b1": 0, "gecloud:a1": 1}
    assert ge_data.resolve_serial() == "b1", ge_data.resolve_serial()
    # A record the coordinator gave no slot comes after every slotted one
    ge_data.base.components.coordinator.slot_map = {"gecloud:b1": 1}
    assert ge_data.resolve_serial() == "b1", ge_data.resolve_serial()
    print("PASS: serial from the GE Cloud record in the lowest slot")
    return 0


def _test_cloud_data_serial_arrives_late(my_predbat):
    """A GE Cloud report that lands after GE Cloud Data starts is picked up; until then nothing is downloaded and the error is not logged every cycle."""
    ge_data = _cloud_data()
    downloads = _record_downloads(ge_data)

    # The first run, before GE Cloud has reported: no download, no error, and the run still succeeds
    assert run_async(ge_data.run(0, True)) is True
    assert downloads == [], downloads
    assert CLOUD_DATA_NO_SERIAL not in ge_data.log_messages, ge_data.log_messages
    # Still nothing after the first 10 minutes: the error is logged, once, however many cycles pass
    for seconds in (600, 1200, 1800):
        assert run_async(ge_data.run(seconds, False)) is True
    assert downloads == [], downloads
    assert ge_data.log_messages.count(CLOUD_DATA_NO_SERIAL) == 1, ge_data.log_messages

    # GE Cloud reports: the next download cycle fetches that serial
    _report_gecloud(ge_data, _direct_devices("battery001"))
    assert run_async(ge_data.run(2400, False)) is True
    assert downloads == ["battery001"], downloads
    assert ge_data.log_messages.count(CLOUD_DATA_NO_SERIAL) == 1, ge_data.log_messages

    # A report filed within the first 10 minutes: no error at all
    ge_data = _cloud_data()
    downloads = _record_downloads(ge_data)
    run_async(ge_data.run(0, True))
    _report_gecloud(ge_data, _direct_devices("battery002"))
    run_async(ge_data.run(600, False))
    assert downloads == ["battery002"], downloads
    assert CLOUD_DATA_NO_SERIAL not in ge_data.log_messages, ge_data.log_messages

    # GE Cloud reports, but only a PV-only device, which gives no serial: the error is still logged, once
    ge_data = _cloud_data({"ems": None, "gateway": None, "battery": [], "pv": ["pv001"], "battery_meters": {}})
    downloads = _record_downloads(ge_data)
    assert ge_data.discovery_inverter_records("gecloud") and ge_data.resolve_serial() is None
    for seconds in (0, 600, 1200):
        run_async(ge_data.run(seconds, seconds == 0))
    assert downloads == [], downloads
    assert ge_data.log_messages.count(CLOUD_DATA_NO_SERIAL) == 1, ge_data.log_messages

    # Found, then lost: the error is re-armed
    _report_gecloud(ge_data, _direct_devices("battery003"))
    run_async(ge_data.run(1800, False))
    _report_gecloud(ge_data, {"ems": None, "gateway": None, "battery": [], "pv": ["pv001"], "battery_meters": {}})
    run_async(ge_data.run(2400, False))
    run_async(ge_data.run(3000, False))
    assert downloads == ["battery003"], downloads
    assert ge_data.log_messages.count(CLOUD_DATA_NO_SERIAL) == 2, ge_data.log_messages
    print("PASS: a serial that arrives late is picked up")
    return 0


def _test_cloud_data_ems_comes_and_goes(my_predbat):
    """Behind an EMS GE Cloud Data skips the download and says so once; it resumes by itself when the EMS goes; ge_cloud_data is never written."""
    ems = {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}
    for config in ({"ge_cloud_data": True}, {}):
        ge_data = _cloud_data(ems, config=config)
        downloads = _record_downloads(ge_data)
        assert ge_data.behind_ems() is True and ge_data.active() is False
        # History downloaded before the EMS appeared is dropped when the episode begins, so it is never served
        ge_data.mdata = [{"last_updated": "2024-12-17T10:00:00Z", "consumption": 1.5, "import": 0.5, "export": 0.0, "pv": 2.0}]
        ge_data.oldest_data_time = datetime(2024, 12, 17, 10, 0, 0, tzinfo=timezone.utc)
        # A partner authorisation failure from before the EMS no longer stands once no download is attempted
        ge_data.history_auth_error = "needs_reauth"

        for seconds in (0, 600, 1200):
            assert run_async(ge_data.run(seconds, seconds == 0)) is True
        assert downloads == [], downloads
        assert ge_data.history_auth_error is None, ge_data.history_auth_error
        assert ge_data.log_messages.count(CLOUD_DATA_EMS_SKIP) == 1, ge_data.log_messages
        assert ge_data.get_data() == ([], None), ge_data.get_data()

        # The EMS leaves the account: downloads resume with the first battery
        _report_gecloud(ge_data, _direct_devices("battery001", "battery002"))
        assert ge_data.behind_ems() is False and ge_data.active() is True
        run_async(ge_data.run(1800, False))
        assert downloads == ["battery001"], downloads

        # It comes back: a new episode, logged once more
        _report_gecloud(ge_data, ems)
        run_async(ge_data.run(2400, False))
        run_async(ge_data.run(3000, False))
        assert downloads == ["battery001"], downloads
        assert ge_data.log_messages.count(CLOUD_DATA_EMS_SKIP) == 2, ge_data.log_messages
        assert ge_data.config_args == config, "ge_cloud_data is the user's, never written: {}".format(ge_data.config_args)

    # No GE Cloud report is not an EMS
    assert _cloud_data().behind_ems() is False and _cloud_data().active() is True
    print("PASS: GE Cloud Data declines behind an EMS and resumes when it goes")
    return 0


def _test_gecloud_sets_neither(my_predbat):
    """GE Cloud's automatic configuration writes neither ge_cloud_serial nor ge_cloud_data, with or without an EMS; the EMS log line stays."""
    for devices in (_direct_devices("battery001"), {"ems": "ems001", "gateway": None, "battery": ["battery001", "battery002"], "pv": [], "battery_meters": {}}):
        for config in ({}, {"ge_cloud_data": True}):
            ge = MockGECloudDirect()
            ge.config_args.update(config)
            ge.settings = {serial: {} for serial in devices["battery"]}
            run_async(ge.async_automatic_config(devices))
            written = [name for name in ge.set_arg_names if name in ("ge_cloud_serial", "ge_cloud_data")]
            assert not written, "GE Cloud wrote {}".format(written)
            assert ge.config_args.get("ge_cloud_data") == config.get("ge_cloud_data") and "ge_cloud_serial" not in ge.config_args, ge.config_args
            assert ("GECloud: EMS detected, using EMS for control" in ge.log_messages) == bool(devices["ems"]), ge.log_messages
            assert not hasattr(ge, "ems_disabled_ge_cloud_data") and not hasattr(ge, "ge_cloud_data_before_ems"), "the EMS ge_cloud_data state is gone"
    print("PASS: GE Cloud sets neither ge_cloud_serial nor ge_cloud_data")
    return 0


# =============================================================================
# GECloudData Download and Caching Tests
# =============================================================================


def _test_download_ge_data_single_day(my_predbat):
    """Test downloading data for a single day"""

    async def test():
        with tempfile.TemporaryDirectory() as tmpdir:
            ge_data = MockGECloudData(config_root=tmpdir)
            ge_data.max_days_previous = 0

            # Mock API response
            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_response = create_aiohttp_mock_response(status=200, json_data={"data": [{"time": "2024-12-17T10:00:00Z", "total": {"consumption": 1.5, "grid": {"import": 0.5, "export": 0.0}, "solar": 2.0}}]})
                mock_session = create_aiohttp_mock_session(mock_response)
                mock_session_class.return_value = mock_session

                now = datetime(2024, 12, 17, 12, 0, 0)
                result = await ge_data.download_ge_data(now)

                if not result:
                    print("ERROR: Expected download to succeed")
                    return 1
                if len(ge_data.mdata) == 0:
                    print("ERROR: Expected data to be parsed")
                    return 1
                if ge_data.mdata[0]["consumption"] != 1.5:
                    print("ERROR: Expected consumption=1.5, got {}".format(ge_data.mdata[0]["consumption"]))
                    return 1

                return 0

    return run_async(test())


def _test_download_ge_data_multi_day(my_predbat):
    """Test downloading data for multiple days"""

    async def test():
        with tempfile.TemporaryDirectory() as tmpdir:
            ge_data = MockGECloudData(config_root=tmpdir)
            ge_data.max_days_previous = 2

            call_count = [0]

            def mock_response_fn(*args, **kwargs):
                call_count[0] += 1
                mock_response = create_aiohttp_mock_response(
                    status=200, json_data={"data": [{"time": "2024-12-{:02d}T10:00:00Z".format(15 + call_count[0]), "total": {"consumption": 1.0 * call_count[0], "grid": {"import": 0.5, "export": 0.0}, "solar": 1.5}}]}
                )
                mock_session = create_aiohttp_mock_session(mock_response)
                return mock_session

            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.side_effect = mock_response_fn

                now = datetime(2024, 12, 17, 12, 0, 0)
                result = await ge_data.download_ge_data(now)

                if not result:
                    print("ERROR: Expected download to succeed")
                    return 1

                # Should fetch 3 days (today + 2 previous)
                if call_count[0] < 3:
                    print("ERROR: Expected at least 3 API calls, got {}".format(call_count[0]))
                    return 1

                return 0

    return run_async(test())


def _test_download_ge_data_pagination(my_predbat):
    """Test downloading data with pagination"""

    async def test():
        with tempfile.TemporaryDirectory() as tmpdir:
            ge_data = MockGECloudData(config_root=tmpdir)
            ge_data.max_days_previous = 0

            call_count = [0]

            def mock_response_fn(*args, **kwargs):
                call_count[0] += 1

                if call_count[0] == 1:
                    # First page with next link
                    mock_response = create_aiohttp_mock_response(
                        status=200,
                        json_data={
                            "data": [{"time": "2024-12-17T10:00:00Z", "total": {"consumption": 1.0, "grid": {"import": 0.5, "export": 0.0}, "solar": 1.5}}],
                            "links": {"next": "https://api.givenergy.cloud/v1/inverter/test123/data-points/2024-12-17?page=2"},
                        },
                    )
                else:
                    # Second page without next link
                    mock_response = create_aiohttp_mock_response(status=200, json_data={"data": [{"time": "2024-12-17T11:00:00Z", "total": {"consumption": 2.0, "grid": {"import": 0.5, "export": 0.0}, "solar": 2.5}}]})
                mock_session = create_aiohttp_mock_session(mock_response)
                return mock_session

            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.side_effect = mock_response_fn

                now = datetime(2024, 12, 17, 12, 0, 0)
                result = await ge_data.download_ge_data(now)

                if not result:
                    print("ERROR: Expected download to succeed")
                    return 1
                if call_count[0] != 2:
                    print("ERROR: Expected 2 API calls for pagination, got {}".format(call_count[0]))
                    return 1
                if len(ge_data.mdata) != 2:
                    print("ERROR: Expected 2 data points, got {}".format(len(ge_data.mdata)))
                    return 1

                return 0

    return run_async(test())


_GOOD_HISTORY = [{"last_updated": "2024-12-14T10:00:00Z", "consumption": 1.0, "import": 0.5, "export": 0.0, "pv": 1.5}]
_GOOD_OLDEST = datetime(2024, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


def _history_point(day, consumption):
    """One GivEnergy data-points item for the given day of December 2024."""
    return {"time": "2024-12-{:02d}T10:00:00Z".format(day), "total": {"consumption": consumption, "grid": {"import": 0.5, "export": 0.0}, "solar": 1.5}}


def _partner_history_component(token, now):
    """A GECloudData mock on a partner (OAuth) connection holding the last good history, recording success timestamps."""
    ge_data = MockGECloudData()
    ge_data._init_oauth("oauth", token, (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(), "givenergy_cloud")
    ge_data.token_hash = "old-hash"
    ge_data.mdata = list(_GOOD_HISTORY)
    ge_data.oldest_data_time = _GOOD_OLDEST
    ge_data._now_utc_exact = now
    ge_data.success_stamps = []
    ge_data.update_success_timestamp = lambda: ge_data.success_stamps.append(True)
    return ge_data


def _test_history_oauth_preflight_failure(my_predbat):
    """A partner history download with no usable token fails visibly, makes no request and keeps the last good history.

    Only today is downloaded, so the "no GECloud data for today yet" leniency must not swallow it, and run() must neither
    report success on the download tick nor advance the health timestamp on the ticks between downloads.
    """

    async def test():
        now = datetime(2024, 12, 17, 12, 0, 0)
        ge_data = _partner_history_component(None, now)
        ge_data.oauth_failed = True
        ge_data.oauth_failed_reason = "needs_reauth"
        ge_data.max_days_previous = 0
        ge_data.api_started = True
        # run() downloads only for a serial resolve_serial() gives: the user's ge_cloud_serial, with no discovery coordinator
        ge_data.base = SimpleNamespace(components=None)
        ge_data.config_args["ge_cloud_serial"] = ge_data.ge_cloud_serial

        with patch("aiohttp.ClientSession") as session_class, patch("gecloud.record_api_call") as record:
            result = await ge_data.download_ge_data(now)
            download_tick = await ge_data.run(600, False)
            between_ticks = await ge_data.run(660, False)
            startup_retry = await ge_data.run(120, True)

        assert result is False, result
        assert not session_class.called, "no HTTP request may be made without a usable token"
        assert ge_data.mdata == _GOOD_HISTORY and ge_data.oldest_data_time == _GOOD_OLDEST, (ge_data.mdata, ge_data.oldest_data_time)
        assert download_tick is False and between_ticks is True, (download_tick, between_ticks)
        assert startup_retry is False, "startup retry must try a download even between scheduled ticks"
        assert not ge_data.is_alive(), "a failed history authorisation must be visible before the last success timestamp goes stale"
        assert ge_data.success_stamps == [], "an unauthorised download must not mark the component healthy"
        assert "reconnect" in (ge_data.history_auth_error or ""), ge_data.history_auth_error
        assert "reconnect GivEnergy" in (ge_data.health_message() or ""), ge_data.health_message()
        record.assert_any_call("givenergy", False, "auth_error")
        assert any("history read not authorised" in message for message in ge_data.log_messages), ge_data.log_messages
        assert not any("No GECloud data available for today" in message for message in ge_data.log_messages), ge_data.log_messages
        return 0

    return run_async(test())


def _test_history_oauth_terminal_after_good_pages(my_predbat):
    """A partner 401 that one refresh-and-retry cannot clear abandons the batch after cached and fetched pages.

    The good pages stay cached but the partial batch is not published: the last good history, its oldest
    timestamp and the health timestamp all stand. A later clean download, including a valid empty page for
    today, recovers as before.
    """

    async def test():
        now = datetime(2024, 12, 17, 12, 0, 0)
        ge_data = _partner_history_component("old-token", now)
        ge_data.max_days_previous = 2
        expiry = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        refresh = AsyncMock(return_value={"success": True, "access_token": "new-token", "expires_at": expiry, "token_hash": "new-hash"})
        ge_data.base = SimpleNamespace(args={"user_id": "test-site"}, oauth_refresh_provider=refresh)
        storage = _make_async_storage_mock()
        ge_data._mock_storage = storage
        url_base = "https://api.givenergy.cloud/v1/inverter/test123/data-points/2024-12-{}?pageSize=8000"
        cached_point = {"last_updated": "2024-12-15T10:00:00Z", "consumption": 9.0, "import": 0.5, "export": 0.0, "pv": 1.5}
        storage._data[("gecloud_data", "ge_url_cache")] = {url_base.format(15): {"stamp": now - timedelta(hours=1), "data": [cached_point], "next": None}}

        ok = create_aiohttp_mock_response(status=200, json_data={"data": [_history_point(16, 2.0)]})
        denied = create_aiohttp_mock_response(status=401, json_data={})
        session = create_aiohttp_mock_session([ok, denied, denied])
        with patch("aiohttp.ClientSession", return_value=session), patch("gecloud.record_api_call") as record:
            result = await ge_data.download_ge_data(now)

        assert result is False, result
        assert [request.kwargs["headers"]["Authorization"] for request in session.get.call_args_list] == ["Bearer old-token", "Bearer old-token", "Bearer new-token"], "one refresh and a single retry"
        refresh.assert_awaited_once()
        assert ge_data.mdata == _GOOD_HISTORY and ge_data.oldest_data_time == _GOOD_OLDEST, "a partial batch must not replace the last good history"
        assert ge_data.success_stamps == [], "pages read before the failure must not mark the component healthy"
        assert "HTTP 401, after a token refresh" in (ge_data.history_auth_error or ""), ge_data.history_auth_error
        record.assert_any_call("givenergy", False, "auth_error")
        saved = storage._data[("gecloud_data", "ge_url_cache")]
        assert url_base.format(15) in saved and url_base.format(16) in saved and url_base.format(17) not in saved, sorted(saved)
        assert not any("new-token" in message or "old-token" in message for message in ge_data.log_messages), "tokens must never be logged"

        # Recovery: today's page is a valid empty page, which is still a successful download
        empty = create_aiohttp_mock_response(status=200, json_data={"data": []})
        with patch("aiohttp.ClientSession", return_value=create_aiohttp_mock_session([empty])):
            result = await ge_data.download_ge_data(now)
        assert result is True, result
        assert ge_data.history_auth_error is None and ge_data.health_message() is None, ge_data.history_auth_error
        assert [item["consumption"] for item in ge_data.mdata] == [9.0, 2.0], ge_data.mdata
        assert ge_data.success_stamps == [True], ge_data.success_stamps
        return 0

    return run_async(test())


def _test_get_ge_url_cache_hit(my_predbat):
    """Test cache hit when data is fresh"""
    with tempfile.TemporaryDirectory() as tmpdir:
        ge_data = MockGECloudData(config_root=tmpdir)

        url = "https://api.givenergy.cloud/v1/test"
        now = datetime(2024, 12, 17, 12, 0, 0)

        # Pre-populate cache with fresh data
        ge_data.ge_url_cache[url] = {"stamp": now - timedelta(minutes=10), "data": [{"test": "cached"}], "next": None}  # 10 minutes old

        with patch("aiohttp.ClientSession") as mock_session_class:
            data, url_next = run_async(ge_data.get_ge_url(url, {}, now, max_age_minutes=30))

            if data != [{"test": "cached"}]:
                print("ERROR: Expected cached data, got {}".format(data))
                return 1
            if mock_session_class.called:
                print("ERROR: Should not have called API for cache hit")
                return 1

        return 0


def _test_get_ge_url_cache_miss(my_predbat):
    """Test cache miss when data is stale"""
    with tempfile.TemporaryDirectory() as tmpdir:
        ge_data = MockGECloudData(config_root=tmpdir)

        url = "https://api.givenergy.cloud/v1/test"
        now = datetime(2024, 12, 17, 12, 0, 0)

        # Pre-populate cache with stale data
        ge_data.ge_url_cache[url] = {"stamp": now - timedelta(minutes=40), "data": [{"test": "old"}], "next": None}  # 40 minutes old

        with patch("aiohttp.ClientSession") as mock_session_class:
            # Mock fresh API response
            mock_response = create_aiohttp_mock_response(status=200, json_data={"data": [{"time": "2024-12-17T12:00:00Z", "total": {"consumption": 1.5, "grid": {"import": 0.5, "export": 0.2}, "solar": 2.0}}]})
            mock_session = create_aiohttp_mock_session(mock_response)
            mock_session_class.return_value = mock_session

            data, url_next = run_async(ge_data.get_ge_url(url, {}, now, max_age_minutes=30))

            if not data or len(data) == 0:
                print("ERROR: Expected fresh data, got {}".format(data))
                return 1
            if data[0]["consumption"] != 1.5:
                print("ERROR: Expected consumption=1.5, got {}".format(data[0]))
                return 1
            if not mock_session_class.called:
                print("ERROR: Should have called API for cache miss")
                return 1

        return 0


def _test_clean_ge_url_cache(my_predbat):
    """Test cleaning old cache entries"""
    with tempfile.TemporaryDirectory() as tmpdir:
        ge_data = MockGECloudData(config_root=tmpdir)

        now = datetime(2024, 12, 17, 12, 0, 0)

        # Add mix of fresh and old entries
        ge_data.ge_url_cache["url1"] = {"stamp": now - timedelta(hours=1), "data": [{"test": "fresh"}], "next": None}  # Fresh
        ge_data.ge_url_cache["url2"] = {"stamp": now - timedelta(hours=25), "data": [{"test": "old"}], "next": None}  # Old (>24 hours)
        ge_data.ge_url_cache["url3"] = {"stamp": now - timedelta(hours=2), "data": [{"test": "fresh2"}], "next": None}  # Fresh

        ge_data.clean_ge_url_cache(now)

        if "url1" not in ge_data.ge_url_cache:
            print("ERROR: Fresh entry url1 should not be removed")
            return 1
        if "url2" in ge_data.ge_url_cache:
            print("ERROR: Old entry url2 should be removed")
            return 1
        if "url3" not in ge_data.ge_url_cache:
            print("ERROR: Fresh entry url3 should not be removed")
            return 1

        return 0


# =============================================================================
# Cache Persistence Tests
# =============================================================================


def _test_load_save_ge_cache(my_predbat):
    """Test saving and loading ge_url_cache via storage component"""
    with tempfile.TemporaryDirectory() as tmpdir:
        storage = StorageLocalFiles(tmpdir, print)
        ge_data = MockGECloudData(config_root=tmpdir)
        ge_data._mock_storage = storage

        now = datetime(2024, 12, 17, 12, 0, 0)
        test_cache = {"test_url": {"stamp": now.isoformat(), "data": [{"test": "data"}], "next": None}}

        # Save via storage
        result = run_async(storage.save("gecloud_data", "ge_url_cache", test_cache, format="yaml", expiry=None))
        if not result:
            print("ERROR: Storage save failed")
            return 1

        # Load via storage into a new instance
        loaded = run_async(storage.load("gecloud_data", "ge_url_cache"))
        if loaded is None:
            print("ERROR: Storage load returned None")
            return 1

        if "test_url" not in loaded:
            print("ERROR: Cache should be loaded from storage")
            return 1

        if loaded["test_url"]["data"] != [{"test": "data"}]:
            print("ERROR: Cached data mismatch: {}".format(loaded["test_url"]["data"]))
            return 1

        return 0


def _test_load_ge_cache_corrupt_file(my_predbat):
    """Test that missing/corrupt storage returns empty cache dict"""
    with tempfile.TemporaryDirectory() as tmpdir:
        # When storage.load returns None (missing file), download_ge_data sets ge_url_cache = {}
        storage = StorageLocalFiles(tmpdir, print)
        loaded = run_async(storage.load("gecloud_data", "ge_url_cache"))
        ge_url_cache = loaded or {}

        if ge_url_cache != {}:
            print("ERROR: Should initialise empty cache when storage returns None")
            return 1

        return 0


# =============================================================================
# Helper Function Tests
# =============================================================================


def _test_regname_to_ha(my_predbat):
    """Test register name to HA entity conversion"""
    # Note: Potential bug found - dots are NOT replaced with underscores
    # This could create invalid HA entity names if register names contain dots
    test_cases = [
        ("Battery SOC", "battery_soc"),
        ("AC Charge Enable", "ac_charge_enable"),
        ("Battery Reserve Percent Limit", "battery_reserve_percent_limit"),
        ("AC Charge 1 Start Time", "ac_charge_1_start_time"),
        ("Test-Name With_Mixed.Case", "test_name_with_mixed.case"),  # Dots NOT replaced (potential bug)
    ]

    for input_name, expected in test_cases:
        result = regname_to_ha(input_name)
        if result != expected:
            print("ERROR: regname_to_ha('{}') expected '{}', got '{}'".format(input_name, expected, result))
            return 1

    return 0


def _test_get_data(my_predbat):
    """Test GECloudData.get_data() method"""
    ge_data = MockGECloudData()

    test_time = datetime(2024, 12, 17, 10, 0, 0)
    ge_data.mdata = [{"consumption": 1.5}]
    ge_data.oldest_data_time = test_time

    mdata, oldest = ge_data.get_data()

    if mdata != [{"consumption": 1.5}]:
        print("ERROR: Expected mdata, got {}".format(mdata))
        return 1
    if oldest != test_time:
        print("ERROR: Expected oldest_data_time, got {}".format(oldest))
        return 1

    return 0


def _test_filter_data(my_predbat):
    """Test GECloudData.filter_data() method"""
    ge_data = MockGECloudData()

    # Test 1: Strictly increasing values — all kept
    mdata = [
        {"last_updated": "T1", "consumption": 100},
        {"last_updated": "T2", "consumption": 110},
        {"last_updated": "T3", "consumption": 120},
    ]
    result = ge_data.filter_data(mdata, "consumption")
    if len(result) != 3:
        print("ERROR test1: Expected 3 items, got {}".format(len(result)))
        return 1
    if [r["consumption"] for r in result] != [100, 110, 120]:
        print("ERROR test1: Expected [100, 110, 120], got {}".format([r["consumption"] for r in result]))
        return 1

    # Test 2: Flat/duplicate values — first kept, intermediates dropped, last always kept
    mdata = [
        {"last_updated": "T1", "consumption": 100},
        {"last_updated": "T2", "consumption": 100},
        {"last_updated": "T3", "consumption": 100},
    ]
    result = ge_data.filter_data(mdata, "consumption")
    if len(result) != 2:
        print("ERROR test2: Expected 2 items (first and last), got {}".format(len(result)))
        return 1
    if result[0]["last_updated"] != "T1" or result[-1]["last_updated"] != "T3":
        print("ERROR test2: Expected T1 and T3, got {} and {}".format(result[0]["last_updated"], result[-1]["last_updated"]))
        return 1

    # Test 3: Decrementing values — skipped unless last
    mdata = [
        {"last_updated": "T1", "consumption": 110},
        {"last_updated": "T2", "consumption": 100},
        {"last_updated": "T3", "consumption": 120},
    ]
    result = ge_data.filter_data(mdata, "consumption")
    # T1 kept (increase from -1), T2 skipped (decrease), T3 kept (increase from 110)
    if len(result) != 2:
        print("ERROR test3: Expected 2 items, got {}".format(len(result)))
        return 1
    if result[0]["last_updated"] != "T1" or result[1]["last_updated"] != "T3":
        print("ERROR test3: Expected T1 and T3, got {} and {}".format(result[0]["last_updated"], result[1]["last_updated"]))
        return 1

    # Test 4: Last item always kept even when it decrements (the bug-fix case)
    mdata = [
        {"last_updated": "T1", "consumption": 100},
        {"last_updated": "T2", "consumption": 99},
    ]
    result = ge_data.filter_data(mdata, "consumption")
    if len(result) != 2:
        print("ERROR test4: Expected 2 items (both kept), got {}".format(len(result)))
        return 1
    if result[0]["last_updated"] != "T1" or result[1]["last_updated"] != "T2":
        print("ERROR test4: Expected T1 and T2, got {} and {}".format(result[0]["last_updated"], result[1]["last_updated"]))
        return 1

    # Test 5: Empty input — returns empty list
    result = ge_data.filter_data([], "consumption")
    if result != []:
        print("ERROR test5: Expected [], got {}".format(result))
        return 1

    # Test 6: Items missing the measurement key — skipped
    mdata = [
        {"last_updated": "T1", "import": 50},
        {"last_updated": "T2", "consumption": 100},
    ]
    result = ge_data.filter_data(mdata, "consumption")
    if len(result) != 1 or result[0]["last_updated"] != "T2":
        print("ERROR test6: Expected only T2, got {}".format(result))
        return 1

    # Test 7: Different measurement key (e.g. import)
    mdata = [
        {"last_updated": "T1", "import": 10},
        {"last_updated": "T2", "import": 20},
        {"last_updated": "T3", "import": 15},
    ]
    result = ge_data.filter_data(mdata, "import")
    # T1 kept, T2 kept (increase), T3 kept (last, even though decrease)
    if len(result) != 3:
        print("ERROR test7: Expected 3 items, got {}".format(len(result)))
        return 1
    if result[-1]["last_updated"] != "T3":
        print("ERROR test7: Expected last item T3, got {}".format(result[-1]["last_updated"]))
        return 1

    return 0


def _test_publish_info_soh(my_predbat):
    """Test SOH calculation in publish_info with various connection/battery configurations"""
    ge_cloud = MockGECloudDirect()

    # --- Case 1: single battery, SOH < 1 ---
    info_data = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.9}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {"batteries": [{"capacity": {"full": 180.0, "design": 200.0}}]},
    }
    run_async(ge_cloud.publish_info("dev1", info_data))

    expected_soh = dp4(180.0 / 200.0)  # 0.9
    actual_soh = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev1_battery_soh", {}).get("state")
    if actual_soh is None or abs(actual_soh - expected_soh) > 1e-9:
        print("ERROR case1: expected soh={}, got {}".format(expected_soh, actual_soh))
        return 1

    expected_dod_soh = dp4(0.9 * expected_soh)  # 0.81
    actual_dod_soh = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev1_battery_dod_soh", {}).get("state")
    if actual_dod_soh is None or abs(actual_dod_soh - expected_dod_soh) > 1e-9:
        print("ERROR case1: expected dod_soh={}, got {}".format(expected_dod_soh, actual_dod_soh))
        return 1
    print("OK case1: single battery SOH={}, dod_soh={}".format(actual_soh, actual_dod_soh))

    # --- Case 2: multiple batteries, SOH is summed full / summed design ---
    ge_cloud.dashboard_items.clear()
    info_multi = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 1.0}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {
            "batteries": [
                {"capacity": {"full": 90.0, "design": 100.0}},
                {"capacity": {"full": 85.0, "design": 100.0}},
            ]
        },
    }
    run_async(ge_cloud.publish_info("dev2", info_multi))

    expected_soh_multi = (90.0 + 85.0) / (100.0 + 100.0)  # 0.875
    actual_soh_multi = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev2_battery_soh", {}).get("state")
    if actual_soh_multi is None or abs(actual_soh_multi - expected_soh_multi) > 1e-9:
        print("ERROR case2: expected soh={}, got {}".format(expected_soh_multi, actual_soh_multi))
        return 1
    expected_dod_soh_multi = 1.0 * expected_soh_multi
    actual_dod_soh_multi = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev2_battery_dod_soh", {}).get("state")
    if actual_dod_soh_multi is None or abs(actual_dod_soh_multi - expected_dod_soh_multi) > 1e-9:
        print("ERROR case2: expected dod_soh={}, got {}".format(expected_dod_soh_multi, actual_dod_soh_multi))
        return 1
    print("OK case2: multiple batteries SOH={}, dod_soh={}".format(actual_soh_multi, actual_dod_soh_multi))

    # --- Case 3: no connections section — SOH should default to 1.0 ---
    ge_cloud.dashboard_items.clear()
    info_no_conn = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.8}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
    }
    run_async(ge_cloud.publish_info("dev3", info_no_conn))

    actual_soh_no_conn = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev3_battery_soh", {}).get("state")
    if actual_soh_no_conn != 1.0:
        print("ERROR case3: expected soh=1.0 (no connections), got {}".format(actual_soh_no_conn))
        return 1
    expected_dod_soh_no_conn = 0.8 * 1.0
    actual_dod_soh_no_conn = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev3_battery_dod_soh", {}).get("state")
    if actual_dod_soh_no_conn is None or abs(actual_dod_soh_no_conn - expected_dod_soh_no_conn) > 1e-9:
        print("ERROR case3: expected dod_soh={}, got {}".format(expected_dod_soh_no_conn, actual_dod_soh_no_conn))
        return 1
    print("OK case3: no connections SOH=1.0, dod_soh={}".format(actual_dod_soh_no_conn))

    # --- Case 4: connections present but batteries list is empty — SOH should default to 1.0 ---
    ge_cloud.dashboard_items.clear()
    info_empty_batt = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.9}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {"batteries": []},
    }
    run_async(ge_cloud.publish_info("dev4", info_empty_batt))

    actual_soh_empty = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev4_battery_soh", {}).get("state")
    if actual_soh_empty != 1.0:
        print("ERROR case4: expected soh=1.0 (empty battery list), got {}".format(actual_soh_empty))
        return 1
    print("OK case4: empty battery list SOH=1.0")

    # --- Case 5: batteries with missing/None capacity fields are skipped, not counted as zero ---
    ge_cloud.dashboard_items.clear()
    info_missing_capacity = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.9}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {
            "batteries": [
                {"capacity": {"full": 90.0, "design": 100.0}},  # valid
                {"capacity": {"full": None, "design": 100.0}},  # missing full - skipped
                {"capacity": {"design": 100.0}},  # missing full key entirely - skipped
                {"capacity": {"full": 50.0}},  # missing design - skipped
                {"capacity": {}},  # missing both - skipped
            ]
        },
    }
    run_async(ge_cloud.publish_info("dev5", info_missing_capacity))

    expected_soh_missing = 90.0 / 100.0  # only the valid battery counts
    actual_soh_missing = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev5_battery_soh", {}).get("state")
    if actual_soh_missing is None or abs(actual_soh_missing - expected_soh_missing) > 1e-9:
        print("ERROR case5: expected soh={} (batteries with missing capacity skipped), got {}".format(expected_soh_missing, actual_soh_missing))
        return 1
    print("OK case5: batteries with missing/None capacity skipped, SOH={}".format(actual_soh_missing))

    # --- Case 6: SOH is clamped to 1.0 when reported full capacity exceeds design capacity ---
    ge_cloud.dashboard_items.clear()
    info_over_full = {
        "info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2, "depth_of_discharge": 0.9}, "model": "GIV-HY3.6", "max_charge_rate": 6000},
        "connections": {"batteries": [{"capacity": {"full": 210.0, "design": 200.0}}]},
    }
    run_async(ge_cloud.publish_info("dev6", info_over_full))

    actual_soh_over_full = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev6_battery_soh", {}).get("state")
    if actual_soh_over_full != 1.0:
        print("ERROR case6: expected soh clamped to 1.0 (full > design), got {}".format(actual_soh_over_full))
        return 1
    print("OK case6: SOH clamped to 1.0 when full capacity exceeds design capacity")

    # --- Case 7: the previous automatic configuration's battery_scaling uses the battery_dod_soh entity ---
    ge_cloud.dashboard_items.clear()
    ge_cloud.config_args = {}
    ge_cloud.settings = {"battery001": {}}
    devices = {"ems": None, "gateway": None, "battery": ["battery001"]}

    async def _check_battery_scaling():
        await ge_cloud.async_automatic_config(devices)

    run_async(_check_battery_scaling())
    _assert_no_binding_written(ge_cloud)
    battery_scaling = _legacy_args(ge_cloud, devices).get("battery_scaling", [])
    if not battery_scaling or "battery_dod_soh" not in battery_scaling[0]:
        print("ERROR case7: expected battery_scaling to use battery_dod_soh entity, got {}".format(battery_scaling))
        return 1
    print("OK case7: battery_scaling uses battery_dod_soh entity: {}".format(battery_scaling))

    return 0


def _test_get_max_inverter_rate_from_model(my_predbat):
    """Test get_max_inverter_rate_from_model with all docstring cases"""
    ge_cloud = MockGECloudDirect()

    test_cases = [
        # (model, max_charge_rate, expected, description)
        # Rating at end of string
        ("GIV-AC3.0", None, 3000, "GIV-AC3.0 => 3kW"),
        ("GIV-HY3.6", None, 3600, "GIV-HY3.6 => 3.6kW"),
        ("GIV-HY5.0", None, 5000, "GIV-HY5.0 => 5kW"),
        # Rating mid-string (suffix is non-numeric)
        ("GIV-HY-10.0-G3-HV", None, 10000, "GIV-HY-10.0-G3-HV => 10kW"),
        ("GIV-HY-8.0-G3-HV", None, 8000, "GIV-HY-8.0-G3-HV => 8kW"),
        # Multiple decimals - last one wins
        ("GIV-AIO-AC-13.5-12.0", None, 12000, "GIV-AIO-AC-13.5-12.0 => 12kW (last decimal wins)"),
        # All-In-One: no decimal extractable for inverter power, falls back to max_charge_rate
        ("All-In-One", 6000, 6000, "All-In-One => fallback to max_charge_rate"),
        # No number at all - returns None when no max_charge_rate provided
        ("Gateway", None, None, "Gateway => None (no number)"),
        ("Plant EMS", None, None, "Plant EMS => None (no number)"),
        # No number, but max_charge_rate provided as fallback
        ("Gateway", 2600, 2600, "Gateway => fallback to max_charge_rate"),
        # 3-phase hybrid carries an integer rating as its own segment after 3HY (GH#5136)
        ("GIV-3HY-11", 9984, 11000, "GIV-3HY-11 => 11kW, not the 9984W battery rate"),
        ("GIV-3HY-8", 7987, 8000, "GIV-3HY-8 => 8kW"),
        ("giv-3hy-5", 4000, 5000, "giv-3hy-5 => 5kW (case-insensitive)"),
        # Integer suffixes that are not ratings keep the fallback
        ("GIV-AIO-GW2", 2600, 2600, "GIV-AIO-GW2 => fallback, GW2 is not a rating"),
        ("GIV-3HY-G3", 9984, 9984, "GIV-3HY-G3 => fallback, G3 is not a rating"),
        ("GIV-3HY-110", 9984, 9984, "GIV-3HY-110 => fallback, three digits is not a plausible rating"),
        # Non-3HY hybrids still use the decimal pass
        ("ALPS HY-6.0-GL", 3600, 6000, "ALPS HY-6.0-GL => 6kW"),
        # The explicit 3HY segment wins over a later decimal segment
        ("GIV-3HY-11-9.5", 9984, 11000, "GIV-3HY-11-9.5 => 11kW, later decimal does not hide the 3HY rating"),
        # A 3HY decimal rating is not a whole integer segment and falls through to the decimal pass
        ("GIV-3HY-10.0", 9984, 10000, "GIV-3HY-10.0 => 10kW via the decimal pass"),
        # Trailing punctuation or whitespace does not defeat the segment anchors
        ("GIV-3HY-11.", 9984, 11000, "GIV-3HY-11. => 11kW (trailing period)"),
        ("GIV-3HY-11 ", 9984, 11000, "GIV-3HY-11<space> => 11kW (trailing space)"),
        ("GIV-HY-8.0-G3-HV.", None, 8000, "GIV-HY-8.0-G3-HV. => 8kW (trailing period)"),
        # An explicit null model from GE Cloud falls back rather than raising TypeError
        (None, 3600, 3600, "None model => fallback to max_charge_rate"),
    ]

    failed = 0
    for model, max_charge_rate, expected, description in test_cases:
        ge_cloud.log_messages = []
        result = ge_cloud.get_max_inverter_rate_from_model(model, max_charge_rate)
        if result != expected:
            print("ERROR {}: expected {}, got {}".format(description, expected, result))
            failed += 1
        else:
            print("OK {}: got {}".format(description, result))

    # A hybrid model that cannot be parsed warns once per model, non-hybrids stay silent
    ge_cloud.model_rate_warned = set()
    ge_cloud.log_messages = []
    ge_cloud.get_max_inverter_rate_from_model("GIV-HYX", 2600)
    ge_cloud.get_max_inverter_rate_from_model("GIV-HYX", 2600)
    ge_cloud.get_max_inverter_rate_from_model("Gateway", 2600)
    ge_cloud.get_max_inverter_rate_from_model("GIV-3HY-11", 9984)
    warnings = [message for message in ge_cloud.log_messages if "Unable to determine inverter rating" in message]
    if len(warnings) != 1 or "GIV-HYX" not in warnings[0]:
        print("ERROR expected exactly one fallback warning naming GIV-HYX, got {}".format(warnings))
        failed += 1
    else:
        print("OK unparsed hybrid model warns once")

    # With no max_charge_rate the warning must not print "NoneW"
    ge_cloud.model_rate_warned = set()
    ge_cloud.log_messages = []
    ge_cloud.get_max_inverter_rate_from_model("GIV-HYZ", None)
    warnings = [message for message in ge_cloud.log_messages if "Unable to determine inverter rating" in message]
    if len(warnings) != 1 or "NoneW" in warnings[0]:
        print("ERROR expected one fallback warning without 'NoneW', got {}".format(warnings))
        failed += 1
    else:
        print("OK fallback warning with no max_charge_rate is readable")

    # End to end through publish_info: the 3-phase hybrid publishes its 11kW rating, not the fluctuating battery rate (GH#5136)
    ge_cloud.config_args["prefix"] = "predbat"
    ge_cloud.dashboard_items.clear()
    info_3hy = {"info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2}, "model": "GIV-3HY-11", "max_charge_rate": 9984}}
    run_async(ge_cloud.publish_info("dev3hy", info_3hy))
    rate = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_dev3hy_max_inverter_rate", {}).get("state")
    if rate != 11000:
        print("ERROR publish_info GIV-3HY-11 expected max_inverter_rate 11000, got {}".format(rate))
        failed += 1
    else:
        print("OK publish_info GIV-3HY-11 publishes 11000")

    # An explicit null model in the payload publishes the fallback instead of crashing the refresh
    ge_cloud.dashboard_items.clear()
    info_null_model = {"info": {"battery": {"nominal_capacity": 186, "nominal_voltage": 51.2}, "model": None, "max_charge_rate": 3600}}
    run_async(ge_cloud.publish_info("devnull", info_null_model))
    rate = ge_cloud.dashboard_items.get("sensor.predbat_gecloud_devnull_max_inverter_rate", {}).get("state")
    if rate != 3600:
        print("ERROR publish_info null model expected max_inverter_rate 3600, got {}".format(rate))
        failed += 1
    else:
        print("OK publish_info null model publishes the fallback")

    return 1 if failed else 0


def _test_site_export_limit(my_predbat):
    """Site discovery, caching, publication and auto-configuration of the grid export limit."""

    def make_ge(sites, site_response, gateway=False, override=None, storage=None):
        """Build a mock component whose device list and site read return the given data."""
        ge = MockGECloudDirect()
        if storage is not None:
            ge._mock_storage = storage
        if override is not None:
            ge.config_args["export_limit"] = override
            ge.base.args_from_apps_yaml["export_limit"] = override

        devices = []
        for index, site in enumerate(sites):
            serial = "BAT{}".format(index)
            inverter = {"serial": serial, "info": {"model": "All-In-One", "battery": {"nominal_capacity": 52}}, "connections": {"batteries": [{}]}}
            devices.append({"site_id": site, "inverter": inverter})
            ge.info[serial.lower()] = inverter
        if gateway:
            devices.append({"site_id": sites[0], "inverter": {"serial": "GW", "info": {"model": "Gateway"}}})

        ge.site_calls = []

        async def fetch(endpoint, *args, **kwargs):
            """Answer the two endpoints this flow uses and nothing else."""
            if endpoint == GE_API_DEVICES:
                return devices
            if endpoint == GE_API_SITE:
                ge.site_calls.append(kwargs.get("uuid", None))
                return site_response
            return None

        ge.async_get_inverter_data_retry = fetch
        return ge

    async def configure(ge, first=True, coordinator=False):
        """
        Run the startup path: discover devices, read the site, publish, then auto-configure, through a real coordinator when asked.

        ge.legacy is what the previous automatic configuration would have left in the starting args; GE Cloud
        itself must write no binding.
        """
        start = copy.deepcopy(ge.config_args)
        snapshot = copy.deepcopy(ge.base.args_from_apps_yaml)
        if coordinator:
            _attach_coordinator(ge, start)
        ge.devices_dict = await ge.async_get_devices()
        await ge.update_site(first)
        inverters, _ = ge.logical_inverters(ge.devices_dict)
        for device in inverters + ge.devices_dict["pv"]:
            await ge.publish_site_export_limit(device)
        await ge.async_automatic_config(ge.devices_dict)
        _assert_no_binding_written(ge)
        ge.legacy = apply_legacy_bindings(ge._legacy_bindings(ge.devices_dict), start, snapshot)
        return ge

    def published(ge, device):
        """Return the published export limit state for one device, or None when there is no sensor."""
        item = ge.dashboard_items.get("sensor.predbat_gecloud_{}_export_limit".format(device), None)
        return item["state"] if item else None

    async def check():
        """Run the synthetic site scenarios without contacting GivEnergy."""
        # The published API schema records that a site carries import/export limits but not how an
        # enabled one is encoded, so every plausible shape has to resolve to the same limit.
        for limits in [
            {"export": {"enabled": True, "power": {"watts": 8000}}},
            {"export": {"enabled": True, "power": {"value": 8000}}},
            {"export": {"enabled": True, "watts": 8000}},
            {"export": {"enabled": True, "power": 8000}},
            {"export": {"enabled": "true", "value": "8000"}},
            {"export": {"power": {"watts": 8000}}},
            {"export": {"enabled": True, "limit": 8000.0}},
            {"export": 8000},
            {"export": " 8000 "},
        ]:
            assert parse_site_export_limit(limits) == (8000.0, ""), limits

        # The live payload from a 200A supply whose export really is curtailed to 4.5kW
        live = {"import": {"enabled": False, "power": {"watts": 46000, "amps": 200}}, "export": {"enabled": True, "power": {"watts": 4500, "amps": 19.565217391304348}}}
        assert parse_site_export_limit(live) == (4500.0, ""), parse_site_export_limit(live)

        # A site with no usable limit must say so rather than invent one
        for limits in [
            None,
            [],
            {},
            {"export": None},
            {"import": {"enabled": True, "power": {"watts": 8000}}},
            # A disabled limit states the connection's declared capacity, not a curtailment, so it
            # is no restriction on Predbat - this is the live payload from such a site
            {"import": {"enabled": False, "power": {"watts": 23000, "amps": 100}}, "export": {"enabled": False, "power": {"watts": 6000, "amps": 26.08695652173913}}},
            {"export": {"enabled": "false", "power": {"watts": 8000}}},
            {"export": {"enabled": 0, "power": {"watts": 8000}}},
            {"export": {"enabled": True}},
            {"export": {"enabled": True, "power": None}},
            {"export": {"enabled": True, "power": {"watts": -1}}},
            {"export": {"enabled": True, "power": {"watts": True}}},
            {"export": {"enabled": True, "power": {"watts": float("nan")}}},
            {"export": {"enabled": True, "power": {"watts": float("inf")}}},
            {"export": []},
            {"export": "eight thousand"},
        ]:
            watts, reason = parse_site_export_limit(limits)
            assert watts is None and reason, limits

        # An enforced zero is a real zero-export connection - a site with no limit reports a null export
        for limits in [{"export": {"enabled": True, "power": {"watts": 0}}}, {"export": 0}, {"export": {"power": {"watts": 0.0}}}]:
            assert parse_site_export_limit(limits) == (0.0, ""), limits

        enabled = {"limits": {"export": {"enabled": True, "power": {"watts": 8000}}}, "id": 42}

        # A single inverter takes the whole site budget
        ge = await configure(make_ge([42], enabled))
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_bat0_export_limit"], ge.legacy["export_limit"]
        assert published(ge, "bat0") == 8000, published(ge, "bat0")
        assert ge.site_calls == [42], ge.site_calls

        # Two inverters share it, so the sum Predbat forms is still the site limit
        ge = await configure(make_ge([42, 42], enabled))
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_bat0_export_limit", "sensor.predbat_gecloud_bat1_export_limit"]
        assert published(ge, "bat0") == 4000 and published(ge, "bat1") == 4000
        assert ge.legacy["num_inverters"] == 2

        # A Gateway in front of both batteries is one logical inverter, so it takes the whole budget
        ge = await configure(make_ge([42, 42], enabled, gateway=True))
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_gw_export_limit"], ge.legacy["export_limit"]
        assert published(ge, "gw") == 8000, published(ge, "gw")
        assert published(ge, "bat0") is None
        assert ge.legacy["num_inverters"] == 1

        # A site that blocks export entirely is applied as zero, not treated as unset
        ge = await configure(make_ge([42], {"limits": {"export": {"enabled": True, "power": {"watts": 0}}}}))
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_bat0_export_limit"]
        assert published(ge, "bat0") == 0

        # An explicit export_limit wins, including a zero one, but the site is still read and published
        for override in [3000, 0, [2000, 3000]]:
            ge = await configure(make_ge([42, 42], enabled, override=override), coordinator=True)
            assert ge.legacy["export_limit"] == override, (override, ge.legacy["export_limit"])
            # The coordinator keeps the user's whole value, a single one included, for every inverter
            assert ge.config_args["export_limit"] == override, (override, ge.config_args["export_limit"])
            assert not [line for line in ge.log_messages if line.startswith("Warn: GECloud: discovery")], (override, ge.log_messages)
            assert published(ge, "bat0") == 4000
            assert any("keeping your apps.yaml setting" in message for message in ge.log_messages), override

        # A configured limit with a site that reports none of its own is left alone quietly, rather
        # than the log telling the user to set the export_limit they have already set
        ge = await configure(make_ge([42], {"limits": {"export": None}}, override=5000))
        assert ge.legacy["export_limit"] == 5000
        assert not any("No site grid export limit" in message for message in ge.log_messages), ge.log_messages

        # Nothing is wired or published when the site reports no limit, or cannot be read at all
        for response in [
            None,
            {},
            {"limits": None},
            {"limits": {"export": None}},
            {"limits": {"export": {"enabled": True}}},
            {"limits": {"export": {"enabled": False, "power": {"watts": 8000, "amps": 34.8}}}},
        ]:
            ge = await configure(make_ge([42], response))
            assert "export_limit" not in ge.legacy, response
            assert published(ge, "bat0") is None, response
            assert ge.site_calls == [42], response

        # An unknown or split site mapping must not pick a site, so no read is made at all
        for sites in [[None], [42, None], [42, 43]]:
            ge = await configure(make_ge(sites, enabled))
            assert "export_limit" not in ge.legacy, sites
            assert ge.site_calls == [], sites

        # The site id also comes from the datalog when the device does not carry one directly
        ge = MockGECloudDirect()
        devices = [{"inverter": {"serial": "BAT0", "info": {"battery": {}}, "connections": {"batteries": [{}], "datalog": {"site_id": 42}}}}]
        ge.async_get_inverter_data_retry = AsyncMock(return_value=devices)
        discovered = await ge.async_get_devices()
        assert discovered["site_ids"] == {"bat0": 42}, discovered["site_ids"]

        return 0

    async def check_storage():
        """The site details are cached, restored on restart and re-read once they go stale."""
        enabled = {"limits": {"export": {"enabled": True, "power": {"watts": 8000}}}, "id": 42}

        # A successful read is written to the cache
        storage = _make_async_storage_mock()
        ge = await configure(make_ge([42], enabled, storage=storage))
        site_saves = [call for call in storage.save_calls if call["filename"] == "site"]
        assert len(site_saves) == 1 and site_saves[0]["data"] == enabled, storage.save_calls
        assert site_saves[0]["module"] == "gecloud"

        # A restart with a fresh cache applies the limit without an API call
        ge = await configure(make_ge([42], enabled, storage=storage))
        assert ge.site_calls == [], ge.site_calls
        assert ge.site_export_limit == 8000
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_bat0_export_limit"]

        # Once the cache passes its retention it is re-read, and a failed re-read keeps the cached limit
        storage.age_overrides[("gecloud", "site")] = SITE_MAX_AGE_MINUTES + 1
        ge = await configure(make_ge([42], None, storage=storage))
        assert ge.site_calls == [42], ge.site_calls
        assert ge.site_export_limit == 8000
        assert ge.legacy["export_limit"] == ["sensor.predbat_gecloud_bat0_export_limit"]

        # A cache belonging to a different site is not applied to this one
        storage.age_overrides.clear()
        ge = await configure(make_ge([43], None, storage=storage))
        assert ge.site_calls == [43], ge.site_calls
        assert "export_limit" not in ge.legacy
        assert ge.site_export_limit is None

        # Within the retry window a failed read is not repeated on every tick
        ge = make_ge([42], None, storage=None)
        ge.devices_dict = await ge.async_get_devices()
        await ge.update_site(True)
        await ge.update_site(False)
        assert ge.site_calls == [42], ge.site_calls

        return 0

    async def check_auth():
        """A denied site read must not disturb the authentication state of the inverter endpoints."""
        for original_auth in [False, True]:
            ge = MockGECloudDirect()
            ge.api_auth_failed = original_auth

            async def denied(*args, **kwargs):
                """Simulate the auth side effect of a site-read denial."""
                ge.api_auth_failed = not original_auth
                return None

            ge.async_get_inverter_data_retry = AsyncMock(side_effect=denied)
            ge.devices_dict = {"battery": ["bat"], "pv": [], "site_ids": {"bat": 42}}
            await ge.update_site(True)
            assert ge.api_auth_failed == original_auth
            assert ge.site_export_limit is None
        return 0

    async def run_all():
        """Run every part of the site export limit suite."""
        return await check() + await check_storage() + await check_auth()

    return run_async(run_all())


def _test_inverter_control_setting(my_predbat):
    """ge_cloud_inverter_control is a GE Cloud Direct arg that defaults to on, so existing installs keep their inverter control"""
    import inspect
    from components import COMPONENT_LIST

    arg = COMPONENT_LIST["gecloud"]["args"].get("inverter_control")
    if arg != {"required": False, "default": True, "config": "ge_cloud_inverter_control"}:
        print("ERROR: gecloud should take inverter_control from ge_cloud_inverter_control, default True, got {}".format(arg))
        return 1
    default = inspect.signature(GECloudDirect.initialize).parameters.get("inverter_control")
    if default is None or default.default is not True:
        print("ERROR: GECloudDirect.initialize should default inverter_control to True, got {}".format(default))
        return 1
    from config import APPS_SCHEMA
    from tests.test_apps_schema_descriptions import validation_spec

    if validation_spec("ge_cloud_inverter_control") != {"type": "boolean"}:
        print("ERROR: APPS_SCHEMA should validate ge_cloud_inverter_control as a boolean, got {}".format(APPS_SCHEMA.get("ge_cloud_inverter_control")))
        return 1
    return 0


def _test_evc_direct_setting(my_predbat):
    """ge_cloud_evc_direct starts GE Cloud Direct for the EV charger alone, so ge_cloud_direct is no longer the only switch that does"""
    import inspect
    from components import COMPONENT_LIST
    from config import APPS_SCHEMA
    from tests.test_apps_schema_descriptions import validation_spec

    entry = COMPONENT_LIST["gecloud"]
    if entry["args"].get("evc_direct") != {"required": False, "default": False, "config": "ge_cloud_evc_direct"}:
        print("ERROR: gecloud should take evc_direct from ge_cloud_evc_direct, default False, got {}".format(entry["args"].get("evc_direct")))
        return 1
    if entry["args"].get("ge_cloud_direct") != {"required": False, "default": False, "config": "ge_cloud_direct"}:
        print("ERROR: ge_cloud_direct should be optional now ge_cloud_evc_direct can start the component, got {}".format(entry["args"].get("ge_cloud_direct")))
        return 1
    if sorted(entry.get("required_or", [])) != ["evc_direct", "ge_cloud_direct"]:
        print("ERROR: gecloud should need ge_cloud_direct or ge_cloud_evc_direct, got {}".format(entry.get("required_or")))
        return 1
    default = inspect.signature(GECloudDirect.initialize).parameters.get("evc_direct")
    if default is None or default.default is not False:
        print("ERROR: GECloudDirect.initialize should default evc_direct to False, got {}".format(default))
        return 1
    if validation_spec("ge_cloud_evc_direct") != {"type": "boolean"}:
        print("ERROR: APPS_SCHEMA should validate ge_cloud_evc_direct as a boolean, got {}".format(APPS_SCHEMA.get("ge_cloud_evc_direct")))
        return 1
    return 0


def _test_inverter_roles_from_settings(my_predbat):
    """ge_cloud_direct decides whether the inverter is monitored, ge_cloud_inverter_control whether it is also controlled"""
    cases = [
        # (ge_cloud_direct, inverter_control, evc_direct) -> (monitored, controlled)
        ((True, True, False), (True, True)),
        ((True, False, False), (True, False)),
        ((True, True, True), (True, True)),
        ((False, True, True), (False, False)),
        ((False, False, True), (False, False)),
    ]
    for (direct, control, evc_direct), (monitored, controlled) in cases:
        ge_cloud = MockGECloudDirect()
        GECloudDirect.initialize(ge_cloud, direct, "key", False, inverter_control=control, evc_direct=evc_direct)
        got = (ge_cloud.inverter_monitor, ge_cloud.inverter_control, ge_cloud.inverter_source)
        if got != (monitored, controlled, monitored):
            print("ERROR: ge_cloud_direct={} ge_cloud_inverter_control={} ge_cloud_evc_direct={} should give monitor/control/source {}, got {}".format(direct, control, evc_direct, (monitored, controlled, monitored), got))
            return 1
    return 0


def _test_evc_control_off_releases_held(my_predbat):
    """#5788: with ge_cloud_evc_control turned off and a restart, an EV charger an earlier session stopped is started again"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]), evc_devices=[{"uuid": "evc-1"}])
        GECloudDirect.initialize(ge_cloud, False, "key", True, automatic_evc=True, evc_control=False, evc_direct=True)
        ge_cloud.log_messages = []
        saved = {("gecloud", "evc_control_state"): {"evc_control_enabled": True, "held": {"evc-1": False}}}

        class _Storage:
            """In-memory stand-in for the Storage component."""

            async def save(self, module, key, value, **kwargs):
                """Record a save."""
                saved[(module, key)] = value

            async def load(self, module, key):
                """Return what was saved."""
                return saved.get((module, key))

        ge_cloud._mock_storage = _Storage()
        commands = []

        async def mock_send(uuid, command, params):
            """Record each EV charger command."""
            commands.append((uuid, command))
            return {"success": True}

        ge_cloud.async_send_evc_command = mock_send
        await ge_cloud.run(seconds=0, first=True)
        if ge_cloud.charger_control_active:
            print("ERROR: control should be off with ge_cloud_evc_control false")
            return 1
        if commands != [("evc-1", "start-charge")]:
            print("ERROR: the charger an earlier session stopped should be started again, got {}".format(commands))
            return 1
        if saved[("gecloud", "evc_control_state")]["held"] != {}:
            print("ERROR: the release should be saved, got {}".format(saved))
            return 1
        await ge_cloud.run(seconds=60, first=False)
        if commands != [("evc-1", "start-charge")]:
            print("ERROR: a released charger should not be commanded again, got {}".format(commands))
            return 1
        return 0

    return run_async(test())


def _evc_discovery_ge(evc_devices, publish=True):
    """A charger-only MockGECloudDirect holding these EV chargers (uuid -> evc_device entry).

    With publish, every entity GE Cloud's EV charger automatic config binds is staged in the state
    store under the lowercased serial, exactly as publish_evc_device()/publish_evc_data() name them.
    """
    ge = MockGECloudDirect()
    ge.inverter_monitor = False
    ge.inverter_control = False
    ge.devices_dict = {}
    ge.evc_device_list = list(evc_devices)
    ge.evc_device = copy.deepcopy(evc_devices)
    ge.evc_devices_dict = [{"uuid": uuid, "alias": entry.get("alias")} for uuid, entry in evc_devices.items()]
    if publish:
        for entry in evc_devices.values():
            stem = "predbat_gecloud_{}".format(entry["serial_number"]).lower()
            for entity_id in ("binary_sensor." + stem + "_evc_car_connected", "binary_sensor." + stem + "_evc_car_plugged", "sensor." + stem + "_evc_energy_active_import_register", "sensor." + stem + "_evc_power_active_import"):
                ge.entity_states[entity_id] = "on"
    return ge


def _test_build_discovery_evc(my_predbat):
    """An EV charger is a chargers record keyed by its hardware serial, with a stub car; its alias is never reported"""
    ge = _evc_discovery_ge({"evc-1": {"uuid": "evc-1", "alias": "Garage", "serial_number": "EV2244G123"}})
    report = ge.build_discovery()
    assert report["inverters"] == []
    charger, car = report["chargers"][0], report["cars"][0]
    assert charger["device_id"] == "gecloud:EV2244G123", charger
    assert charger["hardware_ids"] == {"serial": "EV2244G123"}, charger
    assert charger["info"] == {"vendor": "GivEnergy"}, charger
    assert set(charger["entities"]) == {"car_charging_planned", "car_charging_plugged", "car_charging_energy", "car_charging_power"}, charger["entities"]
    assert charger["entities"]["car_charging_energy"]["entity_id"] == "sensor.predbat_gecloud_ev2244g123_evc_energy_active_import_register"
    assert car == {"device_id": "gecloud:EV2244G123:car", "charged_by": "gecloud:EV2244G123", "flags": ["stub"]}, car
    text = str(report)
    assert "Garage" not in text and "evc-1" not in text, "neither the alias nor the cloud uuid may be reported: {}".format(text)
    return 0


def _test_build_discovery_evc_round_trip(my_predbat):
    """An upper-case serial with lower-cased entity ids: all four entities survive validation and redaction, the serial stays readable"""
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    ge = _evc_discovery_ge({"evc-1": {"uuid": "evc-1", "serial_number": "EV2244G123"}})
    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("gecloud", ge.build_discovery())
    cleaned = coordinator.reports["gecloud"]
    assert len(cleaned["chargers"][0]["entities"]) == 4, cleaned
    assert cleaned["cars"][0]["flags"] == ["stub"], cleaned
    catalogue = coordinator.catalogue()
    redacted = catalogue["chargers"][0]
    assert len(redacted["entities"]) == 4, redacted
    assert redacted["entities"]["car_charging_power"]["entity_id"] == "sensor.predbat_gecloud_ev2244g123_evc_power_active_import", redacted["entities"]
    assert "EV2244G123" in str(catalogue), "the charger serial is hardware, and stays readable"
    assert not [line for line in logs if line.startswith("Warn")], logs
    return 0


def _test_build_discovery_evc_skips_unread_charger(my_predbat):
    """A charger that has not answered with a serial yet is not reported"""
    ge = _evc_discovery_ge({"evc-1": {"uuid": "evc-1", "serial_number": "EV2244G123"}, "evc-2": {"uuid": "evc-2"}}, publish=False)
    ge.evc_device["evc-2"] = {"uuid": "evc-2"}
    report = ge.build_discovery()
    assert [charger["device_id"] for charger in report["chargers"]] == ["gecloud:EV2244G123"], report["chargers"]
    assert "chargers" in report and len(report["cars"]) == 1
    # Never that GE Cloud writes the car settings itself: discovery does, whatever the switches say
    ge.inverter_control = True
    for switch in (True, False):
        ge.automatic = ge.automatic_evc = switch
        report = ge.build_discovery()
        assert report["automatic_chargers"] is False and report["automatic"] is switch, report
    return 0


def _test_evc_only_run(my_predbat):
    """With ge_cloud_evc_direct and no ge_cloud_direct, run() never reads, writes or reports an inverter, but still serves the EV charger"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]), evc_devices=[{"uuid": "evc-1"}])
        GECloudDirect.initialize(ge_cloud, False, "key", True, automatic_evc=True, evc_direct=True)
        ge_cloud.log_messages = []

        if not await ge_cloud.run(seconds=0, first=True):
            print("ERROR: run() should succeed with an EV charger and no inverter monitoring, got {}".format(ge_cloud.log_messages[-5:]))
            return 1
        if calls["get_devices"] or ge_cloud.device_list or calls["status"] or calls["settings"]:
            print("ERROR: the inverters must not be read, got get_devices {} device_list {} status {} settings {}".format(calls["get_devices"], ge_cloud.device_list, calls["status"], calls["settings"]))
            return 1
        if calls["defaults"] or calls["automatic"]:
            print("ERROR: the inverters must not be configured, got defaults {} automatic {}".format(calls["defaults"], calls["automatic"]))
            return 1
        if calls["evc_polled"] != ["evc-1"] or calls["automatic_evc"] != 1:
            print("ERROR: the EV charger should still be polled and configured, got polled {} automatic_evc {}".format(calls["evc_polled"], calls["automatic_evc"]))
            return 1
        report = ge_cloud.build_discovery()
        if report["inverters"] or report["automatic"] is not False:
            print("ERROR: no inverter should be reported, got {}".format(report))
            return 1
        if [charger["device_id"] for charger in report.get("chargers", [])] != ["gecloud:evc-1-sn"]:
            print("ERROR: the EV charger should be reported, got {}".format(report.get("chargers")))
            return 1
        if calls["site"]:
            print("ERROR: the inverter site should not be looked up, got {} update_site calls".format(calls["site"]))
            return 1

        # The periodic device check does not start reading the inverters either
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if calls["get_devices"] or ge_cloud.device_list or calls["status"]:
            print("ERROR: a later device check must not read the inverters, got get_devices {} device_list {} status {}".format(calls["get_devices"], ge_cloud.device_list, calls["status"]))
            return 1

        # No EV charger on the account is the fatal case here, and says so in charger terms
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]), evc_devices=[])
        GECloudDirect.initialize(ge_cloud, False, "key", False, evc_direct=True)
        ge_cloud.log_messages = []
        if await ge_cloud.run(seconds=0, first=True) or not ge_cloud.api_fatal:
            print("ERROR: no EV charger with only ge_cloud_evc_direct should be fatal")
            return 1
        if not any("No EV chargers found" in message for message in ge_cloud.log_messages):
            print("ERROR: the fatal error should be about EV chargers, got {}".format(ge_cloud.log_messages))
            return 1
        return 0

    return run_async(test())


def _test_evc_only_not_inverter_source(my_predbat):
    """A GE Cloud Direct that only serves the EV charger cannot make the engine wait for inverter readings it will never supply"""
    from components import Components

    ge_cloud = MockGECloudDirect()
    GECloudDirect.initialize(ge_cloud, False, "key", False, evc_direct=True)
    comps = Components.__new__(Components)
    comps.components = {"gecloud": ge_cloud}
    comps.load_error = lambda name: None
    comps.is_alive = lambda name: True
    if comps.inverter_source_active() or comps.inverter_source_names():
        print("ERROR: an EV charger only GE Cloud should not be an inverter source, got {} {}".format(comps.inverter_source_active(), comps.inverter_source_names()))
        return 1
    GECloudDirect.initialize(ge_cloud, True, "key", False)
    if not comps.inverter_source_active() or comps.inverter_source_names() != ["GivEnergy Cloud Direct"]:
        print("ERROR: GE Cloud with ge_cloud_direct should be an inverter source, got {} {}".format(comps.inverter_source_active(), comps.inverter_source_names()))
        return 1
    return 0


def _test_inverter_control_off_run(my_predbat):
    """With ge_cloud_inverter_control off, run() still reads the inverters and sets up the EV charger, but never configures or writes to an inverter"""

    async def test():
        ge_cloud, api, calls = _make_rediscovery_ge_cloud(_gec_devices(battery=["inv001"]))
        ge_cloud.inverter_control = False
        ge_cloud.automatic_evc = True

        await ge_cloud.run(seconds=0, first=True)
        if calls["status"] != ["inv001"] or calls["settings"] != ["inv001"]:
            print("ERROR: the inverter should still be read, got status {} settings {}".format(calls["status"], calls["settings"]))
            return 1
        if calls["defaults"]:
            print("ERROR: default options must not be written with inverter control off, got {}".format(calls["defaults"]))
            return 1
        if calls["automatic"]:
            print("ERROR: inverter automatic config must not run with inverter control off, got {}".format(calls["automatic"]))
            return 1
        if calls["automatic_evc"] != 1:
            print("ERROR: EV charger automatic config should still run, got {}".format(calls["automatic_evc"]))
            return 1
        if not any("ge_cloud_inverter_control" in message for message in ge_cloud.log_messages):
            print("ERROR: ge_cloud_automatic being ignored should be logged, got {}".format(ge_cloud.log_messages[-10:]))
            return 1
        if ge_cloud.build_discovery()["automatic"] is not False:
            print("ERROR: the discovery report should not claim automatic config with inverter control off")
            return 1

        # Nor does the 24 hour pass or a newly found inverter bring the writes back
        api["devices"] = _gec_devices(battery=["inv001", "inv002"])
        ge_cloud.default_options_stamp = None
        _reset_rediscovery_calls(calls)
        await ge_cloud.run(seconds=DEVICE_REFRESH_SECONDS, first=False)
        if calls["defaults"] or calls["automatic"]:
            print("ERROR: a later cycle must not configure the inverters either, got defaults {} automatic {}".format(calls["defaults"], calls["automatic"]))
            return 1
        return 0

    return run_async(test())


def _test_inverter_control_off_user_writes(my_predbat):
    """With ge_cloud_inverter_control off, a change the user makes to a _gecloud_ entity still reaches the inverter, but Predbat adds no write of its own"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.inverter_control = False
        written = []

        async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            written.append((serial, setting_id, datain.get("value") if datain else None))
            return {"value": True}

        async def mock_publish(*args, **kwargs):
            pass

        ge_cloud.async_get_inverter_data = mock_api
        ge_cloud.publish_registers = mock_publish
        ge_cloud.pending_writes = {"test123": []}
        force_entity = "switch.predbat_gecloud_test123_enable_force_charge"
        ge_cloud.register_entity_map[force_entity] = {"key": 201, "device": "test123"}
        ge_cloud.config_args["scheduled_charge_enable"] = [force_entity]
        # The AC charge gate is off, which with control on would be turned back on alongside the force charge
        ge_cloud.settings = {"test123": _ac_charge_gate_registers(force_charge=False, ac_charge=False)}

        await ge_cloud.switch_event(force_entity, "turn_on")
        if written != [("test123", 201, "True")]:
            print("ERROR: only the user's force charge write should be sent, got {}".format(written))
            return 1
        if any("enable_ac_charge is off" in message for message in ge_cloud.log_messages):
            print("ERROR: the AC charge gate should not be re-asserted with inverter control off, got {}".format(ge_cloud.log_messages))
            return 1
        return 0

    return run_async(test())


def _stale_read_registers():
    """A device's register list and cached settings for the stale read tests: eco mode (24) and the battery reserve (71)."""
    register_list = [
        {"id": 24, "name": "Enable Eco Mode", "validation_rules": ["boolean"], "validation": None},
        {"id": 71, "name": "Battery Reserve % Limit", "validation_rules": ["between:4,100"], "validation": None},
    ]
    settings = {
        24: {"name": "Enable Eco Mode", "value": False, "validation_rules": ["boolean"], "validation": None},
        71: {"name": "Battery Reserve % Limit", "value": 5, "validation_rules": ["between:4,100"], "validation": None},
    }
    return register_list, settings


def _test_read_keeps_write_made_during_read(my_predbat):
    """A register read that was sent before a write and answered after it must not rewind the cache to the value from before the write"""

    async def test():
        ge_cloud = MockGECloudDirect()
        register_list, settings = _stale_read_registers()
        ge_cloud.register_list = {"inv1": register_list}
        ge_cloud.settings = {"inv1": settings}
        ge_cloud.pending_writes = {"inv1": []}

        async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            if endpoint == GE_API_INVERTER_WRITE_SETTING:
                return {"value": datain["value"] == "True"}
            if setting_id == 24:
                # The plan thread turns eco on while this read is in flight, as switch_event does...
                result = await ge_cloud.async_write_inverter_setting("inv1", 24, True)
                ge_cloud.settings["inv1"][24]["value"] = result["value"]
                # ...and the read, sent before that write, still answers with the old value
                return {"value": False}
            return {"value": 5}

        ge_cloud.async_get_inverter_data = mock_api
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            results = await ge_cloud.read_inverter_settings("inv1", previous=ge_cloud.settings["inv1"], keys={24, 71})
        if results[24]["value"] is not True:
            print("ERROR: a read sent before the eco write must not rewind it, got {}".format(results[24]))
            return 1
        if results[71]["value"] != 5:
            print("ERROR: the reserve read should be kept, got {}".format(results[71]))
            return 1
        return 0

    return run_async(test())


def _test_pending_write_latest_wins(my_predbat):
    """With two writes to one setting in a cycle, a read answered from pending writes returns the newer one"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.pending_writes = {"inv1": [{"setting_id": 71, "value": 60}, {"setting_id": 71, "value": 5}]}

        async def mock_api(*args, **kwargs):
            raise AssertionError("a setting with a pending write should not be read from the API")

        ge_cloud.async_get_inverter_data = mock_api
        result = await ge_cloud.async_read_inverter_setting("inv1", 71)
        if not result or result.get("value") != 5:
            print("ERROR: expected the newest pending write (5), got {}".format(result))
            return 1
        return 0

    return run_async(test())


def _test_failed_read_marks_unconfirmed(my_predbat):
    """A failed read keeps the cached value but marks the setting unconfirmed; a good read or a good write confirms it again"""

    async def test():
        ge_cloud = MockGECloudDirect()
        register_list, settings = _stale_read_registers()
        ge_cloud.register_list = {"inv1": register_list}
        ge_cloud.settings = {"inv1": settings}
        ge_cloud.pending_writes = {"inv1": []}
        fail = {71}

        async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            if endpoint == GE_API_INVERTER_WRITE_SETTING:
                return {"value": int(datain["value"])}
            if setting_id in fail:
                return {"value": -1, "success": False}
            return {"value": False if setting_id == 24 else 5}

        ge_cloud.async_get_inverter_data = mock_api
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            # A failed read: the cached 5 is kept, but no longer trusted
            results = await ge_cloud.read_inverter_settings("inv1", previous=ge_cloud.settings["inv1"], keys={24, 71})
            if results[71]["value"] != 5:
                print("ERROR: a failed read should keep the cached value, got {}".format(results[71]))
                return 1
            if ge_cloud.unconfirmed_settings.get("inv1") != {71}:
                print("ERROR: only the failed setting should be unconfirmed, got {}".format(ge_cloud.unconfirmed_settings))
                return 1

            # A good read confirms it
            fail.clear()
            ge_cloud.settings["inv1"] = results
            results = await ge_cloud.read_inverter_settings("inv1", previous=ge_cloud.settings["inv1"], keys={24, 71})
            if ge_cloud.unconfirmed_settings.get("inv1"):
                print("ERROR: a good read should confirm the setting, got {}".format(ge_cloud.unconfirmed_settings))
                return 1

            # So does a good write
            ge_cloud.unconfirmed_settings["inv1"] = {71}
            await ge_cloud.async_write_inverter_setting("inv1", 71, 5)
            if ge_cloud.unconfirmed_settings.get("inv1"):
                print("ERROR: a good write should confirm the setting, got {}".format(ge_cloud.unconfirmed_settings))
                return 1

            # The startup pass that skips the reads (first=True) is not a failure
            ge_cloud.pending_writes = {"inv1": []}
            await ge_cloud.read_inverter_settings("inv1", previous=ge_cloud.settings["inv1"], keys={24, 71}, first=True)
            if ge_cloud.unconfirmed_settings.get("inv1"):
                print("ERROR: a read that was never sent should not mark a setting unconfirmed, got {}".format(ge_cloud.unconfirmed_settings))
                return 1
        return 0

    return run_async(test())


def _test_rewrite_unconfirmed_settings(my_predbat):
    """An unconfirmed control register is written back once with its cached value; one Predbat does not drive is left alone"""

    async def test():
        ge_cloud = MockGECloudDirect()
        _, settings = _stale_read_registers()
        settings[99] = {"name": "Some Other Setting", "value": 3, "validation_rules": [], "validation": None}
        ge_cloud.settings = {"inv1": settings}
        ge_cloud.pending_writes = {"inv1": []}
        ge_cloud.unconfirmed_settings = {"inv1": {71, 99}}
        ge_cloud.control_register_keys = lambda device: {24, 71}
        written = []
        published = []
        response = {"value": 5}

        async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            written.append((serial, setting_id, datain.get("value") if datain else None))
            return dict(response)

        async def mock_publish(device, registers, select_key=None):
            published.append(device)

        ge_cloud.async_get_inverter_data = mock_api
        ge_cloud.publish_registers = mock_publish
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            await ge_cloud.rewrite_unconfirmed_settings("inv1")
        if written != [("inv1", 71, "5")]:
            print("ERROR: only the unconfirmed control register should be rewritten, got {}".format(written))
            return 1
        if ge_cloud.unconfirmed_settings.get("inv1"):
            print("ERROR: nothing should be left unconfirmed after the rewrite, got {}".format(ge_cloud.unconfirmed_settings))
            return 1
        if published != ["inv1"]:
            print("ERROR: the rewritten registers should be published once, got {}".format(published))
            return 1
        if not any("Rewriting" in message and "71" in message for message in ge_cloud.log_messages):
            print("ERROR: the rewrite should be logged, got {}".format(ge_cloud.log_messages))
            return 1

        # A rewrite that fails is tried once only: the next failed read marks it again
        written.clear()
        response["value"] = -1
        ge_cloud.unconfirmed_settings = {"inv1": {71}}
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            await ge_cloud.rewrite_unconfirmed_settings("inv1")
            await ge_cloud.rewrite_unconfirmed_settings("inv1")
        if not written or any(item[1] != 71 for item in written):
            print("ERROR: the failed rewrite should have been sent for 71, got {}".format(written))
            return 1
        sent = len(written)
        if ge_cloud.unconfirmed_settings.get("inv1"):
            print("ERROR: a failed rewrite should not be retried every cycle, got {}".format(ge_cloud.unconfirmed_settings))
            return 1
        if sent > DEVICE_TIMEOUT_ATTEMPTS:
            print("ERROR: the second call should not rewrite again, got {} calls".format(sent))
            return 1
        return 0

    return run_async(test())


def _test_rewrite_skips_ems_watched_slots(my_predbat):
    """Under an EMS a battery inverter's slot 1 windows are watched, not driven: a failed read must not write the cached value back.

    The incident: Predbat cached DC Discharge 1 End 00:00, the owner set it back to 23:59, the next read failed, and the
    rewrite put the stale 00:00 back over the owner's fix on two of three inverters.
    """

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.ems_device = "ems001"
        ge_cloud.devices_dict = {"battery": ["inv001"], "ems": "ems001", "gateway": None, "pv": []}
        ge_cloud.settings = {
            "inv001": {
                "17": _ems_time_register("AC Charge 1 Start Time", "00:00"),
                "18": _ems_time_register("AC Charge 1 End Time", "23:59"),
                "53": _ems_time_register("DC Discharge 1 Start Time", "00:00"),
                "54": _ems_time_register("DC Discharge 1 End Time", "00:00"),
                "71": {"name": "Battery Discharge Power", "value": 3000, "validation_rules": ["between:0,3000"], "validation": None},
            }
        }
        ge_cloud.pending_writes = {"inv001": []}
        ge_cloud.unconfirmed_settings = {"inv001": {"54", "71"}}
        # Watched windows are still control registers, so they keep being read with the control registers
        if not {"17", "18", "53", "54"} <= ge_cloud.control_register_keys("inv001"):
            print("ERROR: the watched slot 1 windows should still be read with the control registers, got {}".format(ge_cloud.control_register_keys("inv001")))
            return 1

        written = []

        async def mock_write(device, key, value):
            written.append((device, key, value))
            return {"value": value}

        async def mock_publish(device, registers, select_key=None):
            return None

        ge_cloud.async_write_inverter_setting = mock_write
        ge_cloud.publish_registers = mock_publish
        # The discharge power is a register Predbat drives here, so it alone is written back
        real_keys = ge_cloud.control_register_keys
        ge_cloud.control_register_keys = lambda device: real_keys(device) | {"71"}
        await ge_cloud.rewrite_unconfirmed_settings("inv001")
        if written != [("inv001", "71", 3000)]:
            print("ERROR: only the driven register should be rewritten, never the watched DC discharge 1 end, got {}".format(written))
            return 1
        if ge_cloud.unconfirmed_settings.get("inv001"):
            print("ERROR: the watched window's mark should be dropped, not kept for a later rewrite, got {}".format(ge_cloud.unconfirmed_settings))
            return 1
        return 0

    return run_async(test())


def _test_rewrite_unconfirmed_concurrent_write(my_predbat):
    """A plan write that lands during the rewrite wins: a register it wrote first is skipped, and one it wrote mid-request keeps the newer value and is marked again"""

    async def test():
        def plan_write(ge_cloud, key, value):
            """What a successful number_event() leaves behind: a pending write, the mark cleared and the cache updated"""
            ge_cloud.pending_writes["inv1"].append({"setting_id": key, "value": value})
            ge_cloud.unconfirmed_settings["inv1"].discard(key)
            ge_cloud.settings["inv1"][key]["value"] = value

        for case in ("before", "in_flight"):
            ge_cloud = MockGECloudDirect()
            _, settings = _stale_read_registers()
            ge_cloud.settings = {"inv1": settings}
            ge_cloud.pending_writes = {"inv1": []}
            ge_cloud.unconfirmed_settings = {"inv1": {24, 71}}
            ge_cloud.control_register_keys = lambda device: {24, 71}
            written = []

            async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
                written.append(setting_id)
                # "before": the plan writes 71 while 24 is being rewritten, before the rewrite reaches 71.
                # "in_flight": the plan writes 71 while the rewrite's own request for 71 is in flight.
                if (case == "before" and setting_id == 24) or (case == "in_flight" and setting_id == 71):
                    plan_write(ge_cloud, 71, 81)
                return {"value": False if setting_id == 24 else 5}

            async def mock_publish(device, registers, select_key=None):
                pass

            ge_cloud.async_get_inverter_data = mock_api
            ge_cloud.publish_registers = mock_publish
            with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
                await ge_cloud.rewrite_unconfirmed_settings("inv1")

            if settings[71]["value"] != 81:
                print("ERROR: {}: the plan's newer write should be kept in the cache, got {}".format(case, settings[71]["value"]))
                return 1
            if case == "before":
                if written != [24]:
                    print("ERROR: before: a register the plan wrote should not be rewritten, got {}".format(written))
                    return 1
                if ge_cloud.unconfirmed_settings.get("inv1"):
                    print("ERROR: before: nothing should be left unconfirmed, got {}".format(ge_cloud.unconfirmed_settings))
                    return 1
            else:
                if written != [24, 71]:
                    print("ERROR: in_flight: both registers should have been sent, got {}".format(written))
                    return 1
                if ge_cloud.unconfirmed_settings.get("inv1") != {71}:
                    print("ERROR: in_flight: the register written mid-rewrite should be marked again, got {}".format(ge_cloud.unconfirmed_settings))
                    return 1
                if not any("during its rewrite" in message for message in ge_cloud.log_messages):
                    print("ERROR: in_flight: the clash should be logged, got {}".format(ge_cloud.log_messages))
                    return 1
        return 0

    return run_async(test())


def _test_rewrite_unconfirmed_respects_control(my_predbat):
    """Nothing is rewritten while read only, with inverter control off or while the device is held; the setting stays unconfirmed for later"""

    async def test():
        for case in ("read_only", "no_control", "held"):
            ge_cloud = MockGECloudDirect()
            _, settings = _stale_read_registers()
            ge_cloud.settings = {"inv1": settings}
            ge_cloud.pending_writes = {"inv1": []}
            ge_cloud.unconfirmed_settings = {"inv1": {71}}
            ge_cloud.control_register_keys = lambda device: {24, 71}
            if case == "read_only":
                ge_cloud._read_only = True
            elif case == "no_control":
                ge_cloud.inverter_control = False
            else:
                ge_cloud.device_hold["inv1"] = {"until": ge_cloud._now_utc_exact + timedelta(minutes=5), "seconds": 300, "code": -2}
            written = []

            async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
                written.append(setting_id)
                return {"value": 5}

            ge_cloud.async_get_inverter_data = mock_api
            await ge_cloud.rewrite_unconfirmed_settings("inv1")
            if written:
                print("ERROR: {}: nothing should be written, got {}".format(case, written))
                return 1
            if ge_cloud.unconfirmed_settings.get("inv1") != {71}:
                print("ERROR: {}: the setting should stay unconfirmed, got {}".format(case, ge_cloud.unconfirmed_settings))
                return 1
        return 0

    return run_async(test())


def _test_run_rewrites_unconfirmed(my_predbat):
    """The next settings cycle after a failed read writes the cached value back"""

    async def test():
        ge_cloud = MockGECloudDirect()
        ge_cloud.automatic = False
        _make_run_mocks(ge_cloud)
        result = await ge_cloud.run(seconds=0, first=True)
        if not result:
            print("ERROR: run() should return True")
            return 1

        _, settings = _stale_read_registers()
        ge_cloud.settings = {"inv001": settings}
        ge_cloud.pending_writes = {"inv001": []}
        ge_cloud.unconfirmed_settings = {"inv001": {71}}
        ge_cloud.control_register_keys = lambda device: {24, 71}
        written = []

        async def mock_api(endpoint, serial="", setting_id="", post=False, datain=None, **kwargs):
            if endpoint == GE_API_INVERTER_WRITE_SETTING:
                written.append((serial, setting_id, datain.get("value")))
                return {"value": 5}
            return {}

        ge_cloud.async_get_inverter_data = mock_api
        with patch("gecloud.asyncio.sleep", new_callable=AsyncMock):
            await ge_cloud.run(seconds=60, first=False)
        if written != [("inv001", 71, "5")]:
            print("ERROR: the next cycle should rewrite the unconfirmed reserve, got {}".format(written))
            return 1
        return 0

    return run_async(test())
