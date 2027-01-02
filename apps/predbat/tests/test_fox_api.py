# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test Fox API functions
# -----------------------------------------------------------------------------

from datetime import datetime
import asyncio
import copy
import time
import pytz
import aiohttp
import json
from unittest.mock import MagicMock, patch, AsyncMock
from fox import (
    validate_schedule,
    minutes_to_schedule_time,
    end_minute_inclusive_to_exclusive,
    FoxAPI,
    schedules_are_equal,
    FOX_CACHE_KEYS,
    FOX_REFRESH_SETTINGS,
    FOX_REFRESH_REALTIME,
    FOX_POLL_SECONDS_MIN,
    FOX_POLL_SECONDS_MAX,
    fox_poll_minutes,
    OPTIONS_WORK_MODE,
    FOX_SETTINGS_CACHE_VERSION,
    SCHEDULER_READ_STALE_SECONDS,
    merge_fox_credentials,
    FOX_CLI_CREDENTIAL_KEYS,
    FOX_CLI_OAUTH_KEYS,
    FOX_CAPABILITIES,
)
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, assert_summed_settings_agree, validated_inverters
from tests.test_infra import run_async, create_aiohttp_mock_response, create_aiohttp_mock_session


class MockBase:
    """Mock base object for ComponentBase properties in Fox API tests."""

    def __init__(self):
        """Initialise MockBase with default config."""
        self.now_utc = datetime.now(pytz.utc)
        self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.config = {}

    def get_arg(self, key, default=None, **kwargs):
        """Return config value or default."""
        return self.config.get(key, default)


class MockFoxAPI:
    """Mock FoxAPI class for testing compute_schedule"""

    def __init__(self):
        self.device_battery_charging_time = {}
        self.device_scheduler = {}
        self.local_schedule = {}
        self.device_settings = {}
        self.fdpwr_max = {}
        self.fdsoc_min = {}
        self.maxsoc_min = {}
        self.device_scheduler_count = {}
        self.inverter_sn_filter = []

    def getMinSocOnGrid(self, deviceSN):
        """Mock implementation of getMinSocOnGrid"""
        return self.device_settings.get(deviceSN, {}).get("MinSocOnGrid", {}).get("value", 10)


class MockFoxAPIWithRequests(FoxAPI):
    """
    Mock FoxAPI class that overrides request_get to return mock data.
    Used for testing API endpoint methods without making real HTTP requests.
    """

    def __init__(self):
        # Don't call parent __init__ since we're not using ComponentBase properly
        self.key = "test_api_key"
        self.automatic = False
        self.automatic_ignore_pv = False
        self.failures_total = 0
        self.prefix = "predbat"  # Add default prefix
        self.device_list = []
        self.device_detail = {}
        self.device_power_generation = {}
        self.available_variables = {}
        self.device_values = {}
        self.device_settings = {}
        self.device_settings_unavailable = {}
        # Default to "current" so existing tests aren't affected by the stale-cache-version
        # self-heal check; tests exercising that mechanism explicitly set an older value
        self.device_settings_version = FOX_SETTINGS_CACHE_VERSION
        self.last_unsupported = False
        self.device_production_month = {}
        self.device_production_year = {}
        self.device_battery_charging_time = {}
        self.device_scheduler = {}
        self.scheduler_written_groups = {}
        self.scheduler_write_time = {}
        self.scheduler_unapplied = {}
        self.scheduler_verify_read_time = {}
        self.api_started = True
        self.local_schedule = {}
        self.fdpwr_max = {}
        self.fdsoc_min = {}
        self.maxsoc_min = {}
        self.device_scheduler_count = {}
        self.data_age = {}
        self.realtime_refresh_minutes = FOX_REFRESH_REALTIME
        self.local_tz = pytz.timezone("Europe/London")
        self.inverter_sn_filter = []

        # Mock request responses - keyed by API path
        self.mock_responses = {}
        self.request_log = []  # Track all requests made
        self.log_messages = []  # Track all log lines

        # Mock HA state values - keyed by entity_id
        self.mock_ha_states = {}

        # Track dashboard_item calls - keyed by entity_id
        self.dashboard_items = {}

        # HTTP-level response simulation - keyed by API path
        # Format: {path: {"status_code": int, "json_data": dict, "timeout": bool, "connection_error": bool, "json_error": bool}}
        self.http_responses = {}

        # Track set_arg calls for automatic_config testing
        self.args_set = {}
        self.automatic_unavailable_warned = False
        self.automatic_check_logged = set()
        self.automatic_options = None

        # Track method calls for run() testing
        self.method_calls = []

        # Rate limiting attributes
        self.requests_today = 0
        self.rate_limit_errors_today = 0
        self.start_time_today = None
        self.last_midnight_utc = None

        # Mock base object for ComponentBase properties
        self.base = MockBase()

    def log(self, message):
        """Mock log method - captures messages"""
        self.log_messages.append(message)

    def dashboard_item(self, entity_id, state, attributes, app):
        """Mock dashboard_item method - tracks calls"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes, "app": app}

    def get_state_wrapper(self, entity_id, default=None):
        """Mock get_state_wrapper method - returns mock HA state or default"""
        return self.mock_ha_states.get(entity_id, default)

    def set_mock_ha_state(self, entity_id, value):
        """Set a mock HA state value for a specific entity_id"""
        self.mock_ha_states[entity_id] = value

    def update_success_timestamp(self):
        """Mock update_success_timestamp method"""
        pass

    def set_mock_response(self, path, response):
        """Set a mock response for a specific API path"""
        self.mock_responses[path] = response

    def set_http_response(self, path, status_code=200, json_data=None, timeout=False, connection_error=False, json_error=False, errno=0, msg=""):
        """
        Set an HTTP-level response simulation for a specific API path.
        Used to test request_get_func error handling.

        Args:
            path: API path to mock
            status_code: HTTP status code (200, 400, 401, 403, 429, etc.)
            json_data: JSON response data (will be wrapped in {"errno": 0, "result": data} if errno=0)
            timeout: If True, simulate a timeout exception
            connection_error: If True, simulate a connection error exception
            json_error: If True, simulate a JSON decode error
            errno: Fox API error code (0=success, 40400=rate limit, 40402=API limit, etc.)
            msg: Fox API error message
        """
        self.http_responses[path] = {
            "status_code": status_code,
            "json_data": json_data,
            "timeout": timeout,
            "connection_error": connection_error,
            "json_error": json_error,
            "errno": errno,
            "msg": msg,
        }

    def set_arg(self, key, value):
        """Mock set_arg method - tracks calls for automatic_config testing"""
        self.args_set[key] = value

    async def request_get(self, path, post=False, datain=None):
        """Override request_get to return mock data"""
        self.request_log.append({"path": path, "post": post, "datain": datain})
        return self.mock_responses.get(path, None)


def test_validate_schedule_empty(my_predbat):
    """
    Test validate_schedule with an empty schedule - should return a default SelfUse schedule
    """
    print("  - test_validate_schedule_empty")
    new_schedule = []
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return a single entry with SelfUse mode for the whole day
    assert len(result) == 1
    assert result[0]["enable"] == 1
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 23
    assert result[0]["endMinute"] == 59
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["fdSoc"] == reserve
    assert result[0]["maxSoc"] == 100
    assert result[0]["fdPwr"] == fdPwr_max
    assert result[0]["minSocOnGrid"] == reserve
    return False


def test_validate_schedule_single_charge_midnight(my_predbat):
    """
    Test validate_schedule with a single charge window starting at midnight
    """
    print("  - test_validate_schedule_single_charge_midnight")
    new_schedule = [
        {
            "enable": 1,
            "startHour": 0,
            "startMinute": 0,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return 2 entries: charge window + demand mode after
    assert len(result) == 2

    # First entry should be the charge window with adjusted end time (5:29 -> 5:28 inclusive)
    assert result[0]["enable"] == 1
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 5
    assert result[0]["endMinute"] == 29
    assert result[0]["workMode"] == "ForceCharge"

    # Second entry should be demand mode from 5:29 to 23:59
    assert result[1]["enable"] == 1
    assert result[1]["startHour"] == 5
    assert result[1]["startMinute"] == 30
    assert result[1]["endHour"] == 23
    assert result[1]["endMinute"] == 59
    assert result[1]["workMode"] == "SelfUse"
    assert result[1]["fdSoc"] == reserve
    assert result[1]["maxSoc"] == 100
    assert result[1]["fdPwr"] == fdPwr_max
    assert result[1]["minSocOnGrid"] == reserve
    return False


def test_validate_schedule_single_charge_midday(my_predbat):
    """
    Test validate_schedule with a single charge window in the middle of the day
    """
    print("  - test_validate_schedule_single_charge_midday")
    new_schedule = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return 3 entries: demand before + charge + demand after
    assert len(result) == 3

    # First entry: demand mode from 0:00 to 2:29
    assert result[0]["enable"] == 1
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 2
    assert result[0]["endMinute"] == 29
    assert result[0]["workMode"] == "SelfUse"

    # Second entry: charge window from 2:30 to 5:28 (5:30 -> 5:28 inclusive)
    assert result[1]["enable"] == 1
    assert result[1]["startHour"] == 2
    assert result[1]["startMinute"] == 30
    assert result[1]["endHour"] == 5
    assert result[1]["endMinute"] == 29
    assert result[1]["workMode"] == "ForceCharge"

    # Third entry: demand mode from 5:29 to 23:59
    assert result[2]["enable"] == 1
    assert result[2]["startHour"] == 5
    assert result[2]["startMinute"] == 30
    assert result[2]["endHour"] == 23
    assert result[2]["endMinute"] == 59
    assert result[2]["workMode"] == "SelfUse"
    return False


def test_validate_schedule_discharge_window(my_predbat):
    """
    Test validate_schedule with a discharge window
    """
    print("  - test_validate_schedule_discharge_window")
    new_schedule = [
        {
            "enable": 1,
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 90,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 12
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return 3 entries: demand before + discharge + demand after
    assert len(result) == 3

    # First entry: demand mode from 0:00 to 15:59
    assert result[0]["enable"] == 1
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 15
    assert result[0]["endMinute"] == 59
    assert result[0]["fdSoc"] == 12
    assert result[0]["fdPwr"] == fdPwr_max
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["maxSoc"] == 100

    # Second entry: discharge window from 16:00 to 18:59 (19:00 -> 18:59 inclusive)
    assert result[1]["enable"] == 1
    assert result[1]["startHour"] == 16
    assert result[1]["startMinute"] == 0
    assert result[1]["endHour"] == 18
    assert result[1]["endMinute"] == 59
    assert result[1]["workMode"] == "ForceDischarge"
    assert result[1]["fdSoc"] == 10
    assert result[1]["fdPwr"] == 5000
    assert result[1]["maxSoc"] == 90

    # Third entry: demand mode from 19:00 to 23:59
    assert result[2]["enable"] == 1
    assert result[2]["startHour"] == 19
    assert result[2]["startMinute"] == 0
    assert result[2]["endHour"] == 23
    assert result[2]["endMinute"] == 59
    assert result[2]["fdSoc"] == 12
    assert result[2]["fdPwr"] == fdPwr_max
    assert result[2]["workMode"] == "SelfUse"
    assert result[2]["maxSoc"] == 100
    return False


def test_validate_schedule_full_day(my_predbat):
    """
    Test validate_schedule with a schedule covering the full day
    """
    print("  - test_validate_schedule_full_day")
    new_schedule = [
        {
            "enable": 1,
            "startHour": 0,
            "startMinute": 0,
            "endHour": 23,
            "endMinute": 59,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return just the single entry adjusted to inclusive times
    assert len(result) == 1
    assert result[0]["enable"] == 1
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 23
    assert result[0]["endMinute"] == 59  # 23:59 -> 23:59 inclusive
    assert result[0]["workMode"] == "ForceCharge"
    return False


def test_validate_schedule_end_minute_zero(my_predbat):
    """
    Test validate_schedule with end minute of 0 (e.g., 5:00)
    """
    print("  - test_validate_schedule_end_minute_zero")
    new_schedule = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 0,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should return 3 entries
    assert len(result) == 3

    # Charge window should end at 4:59 (5:00 -> 4:59 inclusive)
    assert result[1]["endHour"] == 4
    assert result[1]["endMinute"] == 59

    # Demand after should start at 5:00
    assert result[2]["startHour"] == 5
    assert result[2]["startMinute"] == 0
    return False


def test_minutes_to_schedule_time(my_predbat):
    """
    Test the minutes_to_schedule_time helper function with start and end times
    """
    print("  - test_minutes_to_schedule_time")

    result = minutes_to_schedule_time(0, 0)
    assert result == 0

    result = minutes_to_schedule_time(0, 1)
    assert result == 1

    result = minutes_to_schedule_time(2, 30)
    assert result == 2 * 60 + 30

    result = minutes_to_schedule_time(14, 30)
    assert result == 14 * 60 + 30

    result = minutes_to_schedule_time(23, 59)
    assert result == 23 * 60 + 59

    return False


def test_validate_schedule_multiple_windows(my_predbat):
    """
    Test that validate_schedule only keeps the first (nearest from now) window
    """
    print("  - test_validate_schedule_multiple_windows")

    # Provide multiple windows
    new_schedule = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 1,
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # The function should sort by time from now (midnight assumed) and keep only the first one
    # The first chronologically from midnight should be the 2:30-5:30 charge window
    # So we should have 3 entries total (demand before, charge, demand after)

    print(result)
    assert len(result) == 5

    # First entry should be demand mode from
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 2
    assert result[0]["endMinute"] == 29

    # Second entry should be the discharge window
    assert result[1]["workMode"] == "ForceCharge"
    assert result[1]["startHour"] == 2
    assert result[1]["startMinute"] == 30
    assert result[1]["endHour"] == 5
    assert result[1]["endMinute"] == 29

    assert result[2]["workMode"] == "SelfUse"
    assert result[2]["startHour"] == 5
    assert result[2]["startMinute"] == 30
    assert result[2]["endHour"] == 15
    assert result[2]["endMinute"] == 59

    # Second entry should be the discharge window
    assert result[3]["workMode"] == "ForceDischarge"
    assert result[3]["startHour"] == 16
    assert result[3]["startMinute"] == 00
    assert result[3]["endHour"] == 18
    assert result[3]["endMinute"] == 59

    # Third entry should be demand mode
    assert result[4]["workMode"] == "SelfUse"
    assert result[4]["startHour"] == 19
    assert result[4]["startMinute"] == 00
    assert result[4]["endHour"] == 23
    assert result[4]["endMinute"] == 59

    return False


def test_validate_schedule_both_charge_and_discharge(my_predbat):
    """
    Test validate_schedule with both charge and discharge windows (same settings as test_compute_schedule_both_charge_and_discharge)
    """
    print("  - test_validate_schedule_both_charge_and_discharge")

    # Provide both charge and discharge windows with same settings as test_compute_schedule_both_charge_and_discharge
    new_schedule = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 2,
            "endMinute": 55,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 55,
            "endHour": 3,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 10,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # Should have 4 entries: demand, charge, discharge, demand
    assert len(result) == 4

    # First entry should be demand mode from midnight to charge start
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 2
    assert result[0]["endMinute"] == 29

    # Second entry should be the charge window
    assert result[1]["workMode"] == "ForceCharge"
    assert result[1]["startHour"] == 2
    assert result[1]["startMinute"] == 30
    assert result[1]["endHour"] == 2
    assert result[1]["endMinute"] == 54, f"Got {result[1]['endMinute']} expected 54"
    assert result[1]["fdSoc"] == 100
    assert result[1]["fdPwr"] == 8000
    assert result[1]["maxSoc"] == 100

    # Third entry should be the discharge window
    assert result[2]["workMode"] == "ForceDischarge"
    assert result[2]["startHour"] == 2
    assert result[2]["startMinute"] == 55
    assert result[2]["endHour"] == 2, f"Got {result[2]['endHour']} expected 2"
    assert result[2]["endMinute"] == 59, f"Got {result[2]['endMinute']} expected 59"
    assert result[2]["fdSoc"] == 10
    assert result[2]["fdPwr"] == 5000
    assert result[2]["maxSoc"] == 10

    # Demand until midnight
    assert result[3]["workMode"] == "SelfUse"
    assert result[3]["startHour"] == 3
    assert result[3]["startMinute"] == 0, f"Got {result[3]['startMinute']} expected 0"
    assert result[3]["endHour"] == 23
    assert result[3]["endMinute"] == 59

    return False


def test_validate_schedule_discharge_ending_at_midnight(my_predbat):
    """
    Test validate_schedule with discharge window that ends at midnight
    """
    print("  - test_validate_schedule_discharge_ending_at_midnight")

    # Discharge window from 20:00 to 00:00 (midnight)
    new_schedule = [
        {
            "enable": 1,
            "startHour": 20,
            "startMinute": 0,
            "endHour": 23,
            "endMinute": 59,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        }
    ]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    print(result)
    # Should have 2 entries: demand before discharge, then discharge window
    assert len(result) == 2

    # First entry should be demand mode from midnight to discharge start
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["startHour"] == 0
    assert result[0]["startMinute"] == 0
    assert result[0]["endHour"] == 19
    assert result[0]["endMinute"] == 59

    # Second entry should be the discharge window ending at 23:59
    assert result[1]["workMode"] == "ForceDischarge"
    assert result[1]["startHour"] == 20
    assert result[1]["startMinute"] == 0
    assert result[1]["endHour"] == 23
    assert result[1]["endMinute"] == 59
    assert result[1]["fdSoc"] == 10
    assert result[1]["fdPwr"] == 5000

    return False


def test_validate_schedule_padding_normal(my_predbat):
    """
    Test validate_schedule pads to target_count with disabled SelfUse entries when result is shorter
    """
    print("  - test_validate_schedule_padding_normal")

    # Single ForceCharge window 02:30 - 05:30 with target_count=8
    new_schedule = [{"enable": 1, "startHour": 2, "startMinute": 30, "endHour": 5, "endMinute": 30, "workMode": "ForceCharge", "fdSoc": 100, "maxSoc": 100, "fdPwr": 8000, "minSocOnGrid": 10}]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max, target_count=8)

    # Should be padded to 8 entries
    assert len(result) == 8, f"Expected 8 entries after padding, got {len(result)}"

    # All padding entries should be disabled SelfUse with zero start/end
    for entry in result[3:]:
        assert entry["enable"] == 0, f"Padding entry should be disabled: {entry}"
        assert entry["workMode"] == "SelfUse", f"Padding entry should be SelfUse: {entry}"
        assert entry["startHour"] == 0
        assert entry["startMinute"] == 0
        assert entry["endHour"] == 0
        assert entry["endMinute"] == 0

    return False


def test_validate_schedule_padding_empty(my_predbat):
    """
    Test validate_schedule pads even when input is empty (early-return path)
    """
    print("  - test_validate_schedule_padding_empty")

    reserve = 15
    fdPwr_max = 7000

    result = validate_schedule([], reserve, fdPwr_max, target_count=8)

    # Should be padded to 8 entries
    assert len(result) == 8, f"Expected 8 entries after padding, got {len(result)}"

    # First entry should be the default full-day SelfUse
    assert result[0]["enable"] == 1
    assert result[0]["workMode"] == "SelfUse"
    assert result[0]["startHour"] == 0
    assert result[0]["endHour"] == 23
    assert result[0]["endMinute"] == 59

    # Remaining entries should be disabled padding
    for entry in result[1:]:
        assert entry["enable"] == 0, f"Padding entry should be disabled: {entry}"
        assert entry["workMode"] == "SelfUse"
        assert entry["startHour"] == 0
        assert entry["startMinute"] == 0
        assert entry["endHour"] == 0
        assert entry["endMinute"] == 0

    return False


def test_validate_schedule_padding_no_target(my_predbat):
    """
    Test validate_schedule does not pad when target_count=0 (default)
    """
    print("  - test_validate_schedule_padding_no_target")

    new_schedule = [{"enable": 1, "startHour": 2, "startMinute": 0, "endHour": 5, "endMinute": 0, "workMode": "ForceCharge", "fdSoc": 100, "maxSoc": 100, "fdPwr": 8000, "minSocOnGrid": 10}]
    reserve = 10
    fdPwr_max = 8000

    result = validate_schedule(new_schedule, reserve, fdPwr_max)

    # No padding: all entries should be enabled (natural gap-fill entries)
    for entry in result:
        assert entry["enable"] == 1, f"Unexpected disabled entry without target_count: {entry}"

    return False


def test_compute_schedule_scheduler_enabled_charge(my_predbat):
    """
    Test compute_schedule with scheduler enabled and a charge window
    """
    print("  - test_compute_schedule_scheduler_enabled_charge")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with scheduler enabled
    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 2,
                "startMinute": 30,
                "endHour": 5,
                "endMinute": 29,
                "enable": 1,
                "fdPwr": 8000,
                "workMode": "ForceCharge",
                "fdSoc": 100,
                "maxSoc": 100,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    # Call compute_schedule (sync wrapper since it's now a regular method)
    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify charge schedule was extracted
    assert deviceSN in fox.local_schedule
    assert "charge" in fox.local_schedule[deviceSN]

    charge = fox.local_schedule[deviceSN]["charge"]
    assert charge["start_time"] == "02:30:00"
    assert charge["end_time"] == "05:30:00"  # 5:29 inclusive -> 5:30 exclusive
    assert charge["soc"] == 100
    assert charge["power"] == 8000
    assert charge["enable"] == 1

    return False


def test_compute_schedule_scheduler_enabled_discharge(my_predbat):
    """
    Test compute_schedule with scheduler enabled and a discharge window
    """
    print("  - test_compute_schedule_scheduler_enabled_discharge")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with scheduler enabled and discharge window
    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 16,
                "startMinute": 0,
                "endHour": 18,
                "endMinute": 59,
                "enable": 1,
                "fdPwr": 5000,
                "workMode": "ForceDischarge",
                "fdSoc": 10,
                "maxSoc": 90,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify discharge schedule was extracted
    assert deviceSN in fox.local_schedule
    assert "discharge" in fox.local_schedule[deviceSN]

    discharge = fox.local_schedule[deviceSN]["discharge"]
    assert discharge["start_time"] == "16:00:00"
    assert discharge["end_time"] == "19:00:00"
    assert discharge["soc"] == 10
    assert discharge["power"] == 5000
    assert discharge["enable"] == 1

    return False


def test_compute_schedule_scheduler_disabled_battery_times(my_predbat):
    """
    Test compute_schedule with scheduler disabled, using battery charging times
    """
    print("  - test_compute_schedule_scheduler_disabled_battery_times")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with scheduler disabled and battery charging times
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}
    fox.device_battery_charging_time[deviceSN] = {
        "enable1": True,
        "startTime1": {"hour": 2, "minute": 30},
        "endTime1": {"hour": 5, "minute": 30},
        "enable2": False,
        "startTime2": {"hour": 0, "minute": 0},
        "endTime2": {"hour": 0, "minute": 0},
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify charge schedule was created from battery times
    assert deviceSN in fox.local_schedule
    assert "charge" in fox.local_schedule[deviceSN]

    charge = fox.local_schedule[deviceSN]["charge"]
    assert charge["start_time"] == "02:30:00"
    assert charge["end_time"] == "05:31:00"  # 5:30 inclusive -> 5:31 exclusive
    assert charge["soc"] == 100  # maxSoc from battery slot
    assert charge["enable"] == 1

    return False


def test_compute_schedule_both_charge_and_discharge(my_predbat):
    """
    Test compute_schedule with both charge and discharge windows
    """
    print("  - test_compute_schedule_both_charge_and_discharge")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with both charge and discharge windows
    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 2,
                "startMinute": 30,
                "endHour": 2,
                "endMinute": 54,
                "enable": 1,
                "fdPwr": 8000,
                "workMode": "ForceCharge",
                "fdSoc": 100,
                "maxSoc": 100,
                "minSocOnGrid": 10,
            },
            {
                "startHour": 2,
                "startMinute": 55,
                "endHour": 2,
                "endMinute": 59,
                "enable": 1,
                "fdPwr": 5000,
                "workMode": "ForceDischarge",
                "fdSoc": 10,
                "maxSoc": 90,
                "minSocOnGrid": 10,
            },
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}
    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify both schedules were extracted
    assert "charge" in fox.local_schedule[deviceSN]
    assert "discharge" in fox.local_schedule[deviceSN]

    charge = fox.local_schedule[deviceSN]["charge"]
    assert charge["start_time"] == "02:30:00"
    assert charge["end_time"] == "02:55:00"  # 5:29 inclusive -> 5:30 exclusive
    assert charge["soc"] == 100
    assert charge["enable"] == 1

    discharge = fox.local_schedule[deviceSN]["discharge"]
    assert discharge["start_time"] == "02:55:00"
    assert discharge["end_time"] == "03:00:00", f'Got {discharge["end_time"]} expected 03:00:00'
    assert discharge["soc"] == 10
    assert discharge["enable"] == 1

    return False


def test_compute_schedule_no_enabled_windows(my_predbat):
    """
    Test compute_schedule with no enabled windows
    """
    print("  - test_compute_schedule_no_enabled_windows")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with disabled windows
    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 2,
                "startMinute": 30,
                "endHour": 5,
                "endMinute": 30,
                "enable": 0,  # Disabled
                "fdPwr": 8000,
                "workMode": "ForceCharge",
                "fdSoc": 100,
                "maxSoc": 100,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify no charge or discharge schedules were created
    assert "charge" not in fox.local_schedule[deviceSN]
    assert "discharge" not in fox.local_schedule[deviceSN]

    return False


def test_compute_schedule_end_time_midnight(my_predbat):
    """
    Test compute_schedule with end time at midnight (0:00)
    """
    print("  - test_compute_schedule_end_time_midnight")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    # Setup device with charge ending at midnight
    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 23,
                "startMinute": 30,
                "endHour": 23,
                "endMinute": 59,
                "enable": 1,
                "fdPwr": 8000,
                "workMode": "ForceCharge",
                "fdSoc": 100,
                "maxSoc": 100,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    # Verify charge schedule with midnight handling
    charge = fox.local_schedule[deviceSN]["charge"]
    assert charge["start_time"] == "23:30:00"
    # 0:00 inclusive should become 23:59 (previous day end)
    # But the function should handle the rollback to 23:59
    assert charge["end_time"] == "23:59:00"

    return False


def test_end_minute_inclusive_to_exclusive(my_predbat):
    """
    Test the end_minute_inclusive_to_exclusive helper function
    """
    print("  - test_end_minute_inclusive_to_exclusive")

    # Test normal case - add 1 minute
    hour, minute = end_minute_inclusive_to_exclusive(5, 30)
    assert hour == 5
    assert minute == 31

    # Test hour rollover at 59 minutes
    hour, minute = end_minute_inclusive_to_exclusive(5, 59)
    assert hour == 6
    assert minute == 0

    # Test end of day (23:59 stays 23:59)
    hour, minute = end_minute_inclusive_to_exclusive(23, 59)
    assert hour == 23
    assert minute == 59

    # Test minute 0 (no change)
    hour, minute = end_minute_inclusive_to_exclusive(5, 0)
    assert hour == 5
    assert minute == 0

    return False


def test_schedules_are_equal_identical(my_predbat):
    """
    Test schedules_are_equal with identical schedules
    """
    print("  - test_schedules_are_equal_identical")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is True, "Identical schedules should be equal"
    return False


def test_schedules_are_equal_different_length(my_predbat):
    """
    Test schedules_are_equal with different length schedules
    """
    print("  - test_schedules_are_equal_different_length")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 1,
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "Different length schedules should not be equal"
    return False


def test_schedules_are_equal_different_values(my_predbat):
    """
    Test schedules_are_equal with different values in schedules
    """
    print("  - test_schedules_are_equal_different_values")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 80,  # Different fdSoc
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "Schedules with different values should not be equal"
    return False


def test_schedules_are_equal_different_work_mode(my_predbat):
    """
    Test schedules_are_equal with different work modes
    """
    print("  - test_schedules_are_equal_different_work_mode")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "SelfUse",  # Different workMode
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "Schedules with different work modes should not be equal"
    return False


def test_schedules_are_equal_different_times(my_predbat):
    """
    Test schedules_are_equal with different times
    """
    print("  - test_schedules_are_equal_different_times")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 3,  # Different start time
            "startMinute": 0,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "Schedules with different times should not be equal"
    return False


def test_schedules_are_equal_both_empty(my_predbat):
    """
    Test schedules_are_equal with both empty schedules
    """
    print("  - test_schedules_are_equal_both_empty")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = []
    schedule2 = []

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is True, "Both empty schedules should be equal"
    return False


def test_schedules_are_equal_one_empty(my_predbat):
    """
    Test schedules_are_equal with one empty schedule
    """
    print("  - test_schedules_are_equal_one_empty")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    schedule2 = []

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "One empty schedule should not be equal to non-empty"
    return False


def test_schedules_are_equal_same_but_different_order(my_predbat):
    """
    Test schedules_are_equal with same entries but different order - should sort and be equal
    """
    print("  - test_schedules_are_equal_same_but_different_order")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 1,
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
    ]
    # Same entries but in reverse order
    schedule2 = [
        {
            "enable": 1,
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is True, "Same entries in different order should be equal after sorting"
    return False


def test_schedules_are_equal_missing_key(my_predbat):
    """
    Test schedules_are_equal when one schedule has a key the other doesn't
    """
    print("  - test_schedules_are_equal_missing_key")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            # Missing minSocOnGrid
        }
    ]
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is False, "Schedules with missing keys should not be equal"
    return False


def test_schedules_are_equal_disabled_entries_stripped(my_predbat):
    """
    Test schedules_are_equal strips disabled entries before comparison
    """
    print("  - test_schedules_are_equal_disabled_entries_stripped")
    local_tz = pytz.timezone("Europe/London")
    timenow = datetime.now(local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    # Schedule with one enabled entry
    schedule1 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]
    # Same schedule but with an additional disabled entry
    schedule2 = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 30,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 0,  # Disabled entry
            "startHour": 16,
            "startMinute": 0,
            "endHour": 19,
            "endMinute": 0,
            "workMode": "ForceDischarge",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 5000,
            "minSocOnGrid": 10,
        },
    ]

    result = schedules_are_equal(timenow, schedule1, schedule2)
    assert result is True, "Disabled entries should be stripped before comparison"
    return False


# ============================================================================
# API Endpoint Tests with Mocked request_get
# ============================================================================


def test_api_get_device_list(my_predbat):
    """
    Test get_device_list API endpoint
    """
    print("  - test_api_get_device_list")

    fox = MockFoxAPIWithRequests()
    fox.set_mock_response(
        "/op/v0/device/list", {"data": [{"deviceType": "KH8", "hasBattery": True, "hasPV": True, "stationName": "Test Home", "moduleSN": "609W6EUF46MB519", "deviceSN": "TEST123456", "productType": "KH", "stationID": "test-station-id", "status": 1}]}
    )

    result = asyncio.run(fox.get_device_list())

    assert len(result) == 1
    assert result[0]["deviceSN"] == "TEST123456"
    assert result[0]["deviceType"] == "KH8"
    assert result[0]["hasBattery"] is True
    assert fox.device_list == result

    # Verify request was made correctly
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v0/device/list"
    assert fox.request_log[0]["post"] is True

    return False


def test_api_get_device_detail(my_predbat):
    """
    Test get_device_detail API endpoint
    """
    print("  - test_api_get_device_detail")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response(
        "/op/v0/device/detail",
        {
            "deviceType": "KH8",
            "masterVersion": "1.34",
            "hasPV": True,
            "deviceSN": deviceSN,
            "capacity": 8,
            "hasBattery": True,
            "function": {"scheduler": True},
            "stationName": "Test Home",
            "batteryList": [
                {"batterySN": "BAT001", "model": "EP11", "type": "bcu", "version": "1.005"},
                {"batterySN": "BAT002", "model": "EP11", "type": "bmu", "version": "1.05", "capacity": 10360},
            ],
            "productType": "KH",
            "status": 1,
        },
    )

    asyncio.run(fox.get_device_detail(deviceSN))

    assert deviceSN in fox.device_detail
    assert fox.device_detail[deviceSN]["deviceType"] == "KH8"
    assert fox.device_detail[deviceSN]["capacity"] == 8
    assert fox.device_detail[deviceSN]["hasBattery"] is True
    assert fox.device_detail[deviceSN]["function"]["scheduler"] is True

    return False


def test_capacity_watts_fractional_kw_device_type(my_predbat):
    """
    Test capacity_watts() corrects the truncated 'capacity' field for fractional-kW models.

    Fox's device/detail 'capacity' field is an integer, so a 10.5kW KH10.5 inverter
    reports capacity=10 and a 3.7kW H1-3.7 reports capacity=3. A whole-kW capacity takes
    the decimal rating in deviceType whose whole part matches it; anything else passes
    through unchanged.
    """
    print("  - test_capacity_watts_fractional_kw_device_type")

    # Whole-kW model is untouched
    assert FoxAPI.capacity_watts({"capacity": 8, "deviceType": "KH8"}) == 8000
    # Half-kW model gets bumped from a truncated whole-kW capacity
    assert FoxAPI.capacity_watts({"capacity": 10, "deviceType": "KH10.5"}) == 10500
    # Missing/unknown deviceType is left alone
    assert FoxAPI.capacity_watts({"capacity": 10, "deviceType": "Unknown"}) == 10000
    assert FoxAPI.capacity_watts({"capacity": 10}) == 10000
    # Zero capacity is left alone even with a half-kW deviceType
    assert FoxAPI.capacity_watts({"capacity": 0, "deviceType": "KH10.5"}) == 0
    # A capacity that isn't a whole kW multiple is left alone (already carries a fraction)
    assert FoxAPI.capacity_watts({"capacity": 10.3, "deviceType": "KH10.5"}) == 10300
    # Any decimal kW rating in deviceType restores the truncated fraction, not only .5 (GH#5938: H1-3.7 reports capacity=3)
    assert FoxAPI.capacity_watts({"capacity": 3, "deviceType": "H1-3.7-E-G2-WL"}) == 3700
    # ...but only when the rating's whole part matches the reported capacity
    assert FoxAPI.capacity_watts({"capacity": 5, "deviceType": "H1-3.7-E-G2-WL"}) == 5000
    # A whole-kW rating written with a decimal leaves the capacity as it is
    assert FoxAPI.capacity_watts({"capacity": 10, "deviceType": "H3-10.0-E"}) == 10000

    return False


def test_api_get_device_history(my_predbat):
    """
    Test get_device_history API endpoint
    """
    print("  - test_api_get_device_history")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Mock response with history data - note the nested structure with 'datas' containing 'data' array
    fox.set_mock_response(
        "/op/v0/device/history/query",
        [
            {
                "datas": [
                    {
                        "unit": "kW",
                        "name": "PVPower",
                        "variable": "pvPower",
                        "data": [
                            {"time": "2025-12-03 10:00:00", "value": 1.5},
                            {"time": "2025-12-03 10:05:00", "value": 1.8},
                            {"time": "2025-12-03 10:10:00", "value": 2.1},
                        ],
                    },
                    {
                        "unit": "%",
                        "name": "SoC",
                        "variable": "SoC",
                        "data": [
                            {"time": "2025-12-03 10:00:00", "value": 45},
                            {"time": "2025-12-03 10:05:00", "value": 48},
                            {"time": "2025-12-03 10:10:00", "value": 51},
                        ],
                    },
                    {
                        "unit": "℃",
                        "name": "batTemperature",
                        "variable": "batTemperature",
                        "data": [
                            {"time": "2025-12-03 10:10:00", "value": 25.5},
                        ],
                    },
                ],
                "deviceSN": deviceSN,
            }
        ],
    )

    run_async(fox.get_device_history(deviceSN))

    # Verify device_values was populated with the latest data point from each variable
    assert deviceSN in fox.device_values
    assert "pvPower" in fox.device_values[deviceSN]
    assert fox.device_values[deviceSN]["pvPower"]["value"] == 2.1  # Last value in history
    assert fox.device_values[deviceSN]["pvPower"]["unit"] == "kW"
    assert fox.device_values[deviceSN]["pvPower"]["name"] == "PVPower"
    assert fox.device_values[deviceSN]["pvPower"]["timestamp"] == "2025-12-03 10:10:00"

    assert "SoC" in fox.device_values[deviceSN]
    assert fox.device_values[deviceSN]["SoC"]["value"] == 51
    assert fox.device_values[deviceSN]["SoC"]["unit"] == "%"

    # Verify temperature unit conversion (℃ -> °C)
    assert "batTemperature" in fox.device_values[deviceSN]
    assert fox.device_values[deviceSN]["batTemperature"]["unit"] == "°C"
    assert fox.device_values[deviceSN]["batTemperature"]["value"] == 25.5

    # Verify the request was made correctly
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v0/device/history/query"
    assert fox.request_log[0]["post"] is True
    assert fox.request_log[0]["datain"]["sn"] == deviceSN

    return False


def test_api_get_device_history_empty(my_predbat):
    """
    Test get_device_history with empty history data
    """
    print("  - test_api_get_device_history_empty")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Mock response with empty data array
    fox.set_mock_response(
        "/op/v0/device/history/query",
        [
            {
                "datas": [
                    {
                        "unit": "kW",
                        "name": "PVPower",
                        "variable": "pvPower",
                        "data": [],  # Empty history
                    },
                ],
                "deviceSN": deviceSN,
            }
        ],
    )

    run_async(fox.get_device_history(deviceSN))

    # With empty history, device_values should not have this variable
    assert deviceSN not in fox.device_values or "pvPower" not in fox.device_values.get(deviceSN, {})

    return False


def test_api_get_available_variables(my_predbat):
    """
    Test get_available_variables API endpoint
    """
    print("  - test_api_get_available_variables")

    fox = MockFoxAPIWithRequests()

    # Mock response with available variables list
    fox.set_mock_response(
        "/op/v0/device/variable/get",
        [
            {
                "pvPower": {
                    "unit": "kW",
                    "Grid-tied inverter": True,
                    "name": {"en": "PVPower", "zh-CN": "光伏功率"},
                    "Energy-storage inverter": True,
                }
            },
            {
                "SoC": {
                    "unit": "%",
                    "Grid-tied inverter": False,
                    "name": {"en": "SoC", "zh-CN": "电池电量"},
                    "Energy-storage inverter": True,
                }
            },
            {
                "batTemperature": {
                    "unit": "℃",
                    "Grid-tied inverter": False,
                    "name": {"en": "batTemperature", "zh-CN": "电池温度"},
                    "Energy-storage inverter": True,
                }
            },
            {
                "loadsPower": {
                    "unit": "kW",
                    "Grid-tied inverter": True,
                    "name": {"en": "Load Power", "zh-CN": "负载功率"},
                    "Energy-storage inverter": True,
                }
            },
        ],
    )

    run_async(fox.get_available_variables())

    # Verify available_variables was populated correctly
    assert "pvPower" in fox.available_variables
    assert fox.available_variables["pvPower"]["unit"] == "kW"
    assert fox.available_variables["pvPower"]["name"] == "PVPower"  # English name extracted
    assert fox.available_variables["pvPower"]["Grid-tied inverter"] is True
    assert fox.available_variables["pvPower"]["Energy-storage inverter"] is True

    assert "SoC" in fox.available_variables
    assert fox.available_variables["SoC"]["unit"] == "%"
    assert fox.available_variables["SoC"]["name"] == "SoC"
    assert fox.available_variables["SoC"]["Grid-tied inverter"] is False

    assert "batTemperature" in fox.available_variables
    assert fox.available_variables["batTemperature"]["unit"] == "℃"
    assert fox.available_variables["batTemperature"]["name"] == "batTemperature"

    assert "loadsPower" in fox.available_variables
    assert fox.available_variables["loadsPower"]["name"] == "Load Power"

    # Verify request was made correctly
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v0/device/variable/get"

    return False


def test_api_get_available_variables_empty(my_predbat):
    """
    Test get_available_variables with empty or None response
    """
    print("  - test_api_get_available_variables_empty")

    fox = MockFoxAPIWithRequests()

    # Mock empty response
    fox.set_mock_response("/op/v0/device/variable/get", None)

    run_async(fox.get_available_variables())

    # Verify available_variables is empty dict
    assert fox.available_variables == {}

    return False


def test_api_get_device_setting(my_predbat):
    """
    Test get_device_setting API endpoint
    """
    print("  - test_api_get_device_setting")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response("/op/v0/device/setting/get", {"enumList": ["PeakShaving", "Feedin", "SelfUse"], "unit": "", "precision": 1.0, "value": "SelfUse"})

    result = asyncio.run(fox.get_device_setting(deviceSN, "WorkMode"))

    assert result is not None
    assert result["value"] == "SelfUse"
    assert "SelfUse" in result["enumList"]
    assert deviceSN in fox.device_settings
    assert fox.device_settings[deviceSN]["WorkMode"]["value"] == "SelfUse"

    return False


def test_api_get_device_setting_unsupported_applies_default(my_predbat):
    """
    Test get_device_setting marks a setting unavailable and applies its default value when
    the API reports it unsupported (errno 42015/44096), then never polls it again
    """
    print("  - test_api_get_device_setting_unsupported_applies_default")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # No mock response registered so request_get returns None, simulating an unsupported
    # setting response; last_unsupported is what request_get_func would have set for errno 42015/44096
    fox.last_unsupported = True

    result = asyncio.run(fox.get_device_setting(deviceSN, "WorkMode"))

    assert result is None
    assert len(fox.request_log) == 1
    assert "workmode" in fox.device_settings_unavailable[deviceSN]
    assert fox.device_settings[deviceSN]["WorkMode"]["value"] == "SelfUse"
    # Must carry an enumList so it still publishes as a select entity - automatic_config wires
    # inverter_mode to a hardcoded select.*_setting_workmode entity id
    assert fox.device_settings[deviceSN]["WorkMode"]["enumList"] == OPTIONS_WORK_MODE

    # Second call must be served from the cached default without hitting the API again
    result2 = asyncio.run(fox.get_device_setting(deviceSN, "WorkMode"))
    assert result2 == {"value": "SelfUse", "enumList": OPTIONS_WORK_MODE}
    assert len(fox.request_log) == 1

    return False


def test_api_get_device_setting_unsupported_no_default_leaves_absent(my_predbat):
    """
    Test get_device_setting marks ExportLimit unavailable without inventing a stub entry, so
    existing "missing setting" fallback behaviour (unlimited export) keeps working unchanged
    """
    print("  - test_api_get_device_setting_unsupported_no_default_leaves_absent")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    fox.last_unsupported = True

    result = asyncio.run(fox.get_device_setting(deviceSN, "ExportLimit"))

    assert result is None
    assert "exportlimit" in fox.device_settings_unavailable[deviceSN]
    assert "ExportLimit" not in fox.device_settings.get(deviceSN, {})

    # Second call is still skipped (no further API traffic) despite there being no stub value
    result2 = asyncio.run(fox.get_device_setting(deviceSN, "ExportLimit"))
    assert result2 is None
    assert len(fox.request_log) == 1

    return False


def test_api_get_device_setting_already_marked_unavailable_skips_poll(my_predbat):
    """
    Test get_device_setting skips the API entirely when the setting was already marked
    unavailable (e.g. restored from a persisted cache) without needing last_unsupported set
    """
    print("  - test_api_get_device_setting_already_marked_unavailable_skips_poll")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    fox.device_settings_unavailable[deviceSN] = ["gridcode"]
    fox.set_mock_response("/op/v0/device/setting/get", {"value": "should not be used"})

    result = asyncio.run(fox.get_device_setting(deviceSN, "GridCode"))

    assert result is None
    assert len(fox.request_log) == 0

    return False


def test_api_set_device_setting(my_predbat):
    """
    Test set_device_setting API endpoint
    """
    print("  - test_api_set_device_setting")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Mock successful response (empty dict means success)
    fox.set_mock_response("/op/v0/device/setting/set", {})

    result = asyncio.run(fox.set_device_setting(deviceSN, "MinSoc", 20))

    assert result is True

    # Verify request was made with correct data
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v0/device/setting/set"
    assert fox.request_log[0]["post"] is True
    assert fox.request_log[0]["datain"]["sn"] == deviceSN
    assert fox.request_log[0]["datain"]["key"] == "MinSoc"
    assert fox.request_log[0]["datain"]["value"] == 20

    return False


def test_api_set_device_setting_unsupported_marks_unavailable(my_predbat):
    """
    Test set_device_setting marks a setting unavailable and applies its default when the
    write is rejected as unsupported, then never writes to it again
    """
    print("  - test_api_set_device_setting_unsupported_marks_unavailable")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    fox.last_unsupported = True

    result = asyncio.run(fox.set_device_setting(deviceSN, "MaxSoc", 90))

    assert result is True
    assert len(fox.request_log) == 1
    assert "maxsoc" in fox.device_settings_unavailable[deviceSN]
    assert fox.device_settings[deviceSN]["MaxSoc"]["value"] == 100

    # A later write attempt must be ignored entirely - no further API traffic
    fox.set_mock_response("/op/v0/device/setting/set", {})
    result2 = asyncio.run(fox.set_device_setting(deviceSN, "MaxSoc", 50))
    assert result2 is True
    assert len(fox.request_log) == 1
    assert fox.device_settings[deviceSN]["MaxSoc"]["value"] == 100
    # An expected unsupported setting must not read as a warning in the web log (#3880)
    assert any("Ignoring write to unsupported setting" in msg for msg in fox.log_messages), "Expected the ignored-write message, got {}".format(fox.log_messages)
    assert not any("warn" in msg.lower() for msg in fox.log_messages), "An ignored write to an unsupported setting should not log a warning: {}".format(fox.log_messages)

    return False


def test_api_get_device_settings(my_predbat):
    """
    Test get_device_settings (plural) - fetches all FOX_SETTINGS for a device
    Also tests initialize() method for coverage
    """
    print("  - test_api_get_device_settings")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Call initialize to cover that method
    fox.initialize(key="test_api_key", automatic=True)

    # Verify initialize set up the expected attributes
    assert fox.key == "test_api_key"
    assert fox.automatic is True
    assert fox.failures_total == 0
    assert fox.device_list == []
    assert fox.device_detail == {}
    assert fox.device_settings == {}

    # Setup device with battery (required for get_device_settings)
    fox.device_detail[deviceSN] = {"hasBattery": True}

    # FOX_SETTINGS = ["ExportLimit", "MaxSoc", "GridCode", "WorkMode", "ExportLimitPower", "MinSoc", "MinSocOnGrid"]
    # Mock response for each setting
    fox.set_mock_response("/op/v0/device/setting/get", {"value": "100", "unit": "%", "precision": 1.0})

    run_async(fox.get_device_settings(deviceSN))

    # Should have made requests for all 6 FOX_SETTINGS
    assert len(fox.request_log) == 6

    # Verify each setting was requested
    requested_keys = [req["datain"]["key"] for req in fox.request_log]
    expected_keys = ["ExportLimit", "MaxSoc", "GridCode", "WorkMode", "MinSoc", "MinSocOnGrid"]
    for key in expected_keys:
        assert key in requested_keys, f"Expected key {key} in requests"

    # Verify all settings were stored
    assert deviceSN in fox.device_settings
    for key in expected_keys:
        assert key in fox.device_settings[deviceSN], f"Expected key {key} in device_settings"

    return False


def test_api_get_device_settings_with_unsupported_setting(my_predbat):
    """
    Test get_device_settings applies the default and stops polling a setting reported as
    unsupported, while the other settings continue to be read normally each cycle
    """
    print("  - test_api_get_device_settings_with_unsupported_setting")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    fox.device_detail[deviceSN] = {"hasBattery": True}

    async def fake_request_get(path, post=False, datain=None):
        fox.request_log.append({"path": path, "post": post, "datain": datain})
        key = (datain or {}).get("key")
        if key == "WorkMode":
            fox.last_unsupported = True
            return None
        fox.last_unsupported = False
        return {"value": "100", "unit": "%", "precision": 1.0}

    fox.request_get = fake_request_get

    result = run_async(fox.get_device_settings(deviceSN))

    # get_device_settings should still report success since the other 5 settings succeeded
    assert result is not None

    # WorkMode was marked unavailable with its SelfUse default applied
    assert "workmode" in fox.device_settings_unavailable[deviceSN]
    assert fox.device_settings[deviceSN]["WorkMode"]["value"] == "SelfUse"

    # The other settings were read normally
    for key in ["ExportLimit", "MaxSoc", "GridCode", "MinSoc", "MinSocOnGrid"]:
        assert fox.device_settings[deviceSN][key]["value"] == "100"

    # A second poll must not query WorkMode again
    fox.request_log = []
    run_async(fox.get_device_settings(deviceSN))
    queried_keys = [req["datain"]["key"] for req in fox.request_log]
    assert "WorkMode" not in queried_keys
    assert len(queried_keys) == 5

    return False


def test_api_get_device_settings_all_unsupported_still_settles(my_predbat):
    """
    Test get_device_settings returns non-None immediately when every FOX_SETTINGS key is
    unsupported, so callers persist the cache age and stop re-polling every cycle. Regression
    guard: this used to leave the age-based refresh gate permanently open (age stays None
    forever), which also dragged the scheduler poll along since it shares the same gate.
    """
    print("  - test_api_get_device_settings_all_unsupported_still_settles")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.last_unsupported = True
    # No mock response registered so every setting/get call fails as unsupported

    result = run_async(fox.get_device_settings(deviceSN))

    assert result is not None
    assert len(fox.request_log) == 6
    for key in ["ExportLimit", "MaxSoc", "GridCode", "WorkMode", "MinSoc", "MinSocOnGrid"]:
        assert key.lower() in fox.device_settings_unavailable[deviceSN]

    # A second poll must not repeat any of the API calls
    fox.request_log = []
    result2 = run_async(fox.get_device_settings(deviceSN))
    assert result2 is not None
    assert len(fox.request_log) == 0

    return False


def test_api_get_device_settings_no_battery(my_predbat):
    """
    Test get_device_settings skips non-battery devices
    """
    print("  - test_api_get_device_settings_no_battery")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device WITHOUT battery
    fox.device_detail[deviceSN] = {"hasBattery": False}

    run_async(fox.get_device_settings(deviceSN))

    # Should not have made any requests (no battery)
    assert len(fox.request_log) == 0

    return False


def test_api_get_device_settings_missing_detail(my_predbat):
    """
    Test get_device_settings handles missing device detail
    """
    print("  - test_api_get_device_settings_missing_detail")

    fox = MockFoxAPIWithRequests()
    deviceSN = "UNKNOWN123"

    # No device_detail for this device (should return early)
    run_async(fox.get_device_settings(deviceSN))

    # Should not have made any requests
    assert len(fox.request_log) == 0

    return False


def test_api_get_battery_charging_time(my_predbat):
    """
    Test get_battery_charging_time API endpoint
    """
    print("  - test_api_get_battery_charging_time")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery
    fox.device_detail[deviceSN] = {"hasBattery": True}

    fox.set_mock_response(
        "/op/v0/device/battery/forceChargeTime/get",
        {
            "enable1": True,
            "startTime1": {"hour": 2, "minute": 30},
            "endTime1": {"hour": 5, "minute": 30},
            "enable2": False,
            "startTime2": {"hour": 0, "minute": 0},
            "endTime2": {"hour": 0, "minute": 0},
        },
    )

    result = asyncio.run(fox.get_battery_charging_time(deviceSN))

    assert result["enable1"] is True
    assert result["startTime1"]["hour"] == 2
    assert result["startTime1"]["minute"] == 30
    assert result["endTime1"]["hour"] == 5
    assert result["endTime1"]["minute"] == 30
    assert deviceSN in fox.device_battery_charging_time

    return False


def test_api_set_battery_charging_time(my_predbat):
    """
    Test set_battery_charging_time API endpoint
    """
    print("  - test_api_set_battery_charging_time")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response("/op/v0/device/battery/forceChargeTime/set", {})

    setting = {
        "enable1": True,
        "startTime1": {"hour": 1, "minute": 0},
        "endTime1": {"hour": 4, "minute": 0},
    }

    result = asyncio.run(fox.set_battery_charging_time(deviceSN, setting))

    assert result is True

    # Verify request data
    assert fox.request_log[0]["datain"]["sn"] == deviceSN
    assert fox.request_log[0]["datain"]["enable1"] is True

    return False


def test_api_get_scheduler(my_predbat):
    """
    Test get_scheduler API endpoint
    """
    print("  - test_api_get_scheduler")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 8}

    fox.set_mock_response(
        "/op/v1/device/scheduler/get",
        {
            "enable": 1,
            "groups": [
                {"endHour": 5, "fdPwr": 8000, "minSocOnGrid": 15, "workMode": "ForceCharge", "fdSoc": 100, "enable": 1, "startHour": 2, "maxSoc": 100, "startMinute": 30, "endMinute": 29},
                {"endHour": 0, "fdPwr": 0, "minSocOnGrid": 15, "workMode": "Invalid", "fdSoc": 10, "enable": 0, "startHour": 0, "maxSoc": 100, "startMinute": 0, "endMinute": 0},
            ],
            "properties": {
                "fdpwr": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 8000.0}},
                "fdsoc": {"unit": "%", "precision": 1.0, "range": {"min": 10.0, "max": 100.0}},
            },
        },
    )

    result = asyncio.run(fox.get_scheduler(deviceSN))

    assert result["enable"] == 1
    assert len(result["groups"]) == 2
    assert result["groups"][0]["workMode"] == "ForceCharge"
    assert result["groups"][0]["minSocOnGrid"] == 15
    assert result["groups"][0]["enable"] == 1
    assert result["groups"][0]["startHour"] == 2
    assert result["groups"][0]["startMinute"] == 30
    assert result["groups"][0]["endHour"] == 5
    assert result["groups"][0]["endMinute"] == 29
    assert result["groups"][1]["enable"] == 0
    assert result["groups"][1]["workMode"] == "Invalid"

    assert fox.fdpwr_max[deviceSN] == 8000
    assert fox.fdsoc_min[deviceSN] == 10
    assert fox.device_scheduler_count[deviceSN] == 2

    return False


def test_api_get_scheduler_half_kw_capacity(my_predbat):
    """
    Test get_scheduler doesn't clamp fdpwr_max below a genuine fractional-kW rating.

    Fox's device/detail 'capacity' field is an integer, so a 10.5kW KH10.5 inverter reports
    capacity=10 even though the scheduler API correctly reports a 10500W fdpwr max. The clamp
    uses capacity_watts(), which corrects the fractional-kW deviceType before capping, so it should
    still clamp to the true 10500W rather than the truncated 10000W. The same holds for a 3.7kW
    H1-3.7-E-G2-WL reporting capacity=3 (GH#5938): it clamps to 3700W, not 3000W.
    """
    print("  - test_api_get_scheduler_half_kw_capacity")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "deviceType": "KH10.5"}

    fox.set_mock_response(
        "/op/v1/device/scheduler/get",
        {
            "enable": 1,
            "groups": [],
            "properties": {
                "fdpwr": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 10500.0}},
                "fdsoc": {"unit": "%", "precision": 1.0, "range": {"min": 10.0, "max": 100.0}},
            },
        },
    )

    asyncio.run(fox.get_scheduler(deviceSN))

    assert fox.fdpwr_max[deviceSN] == 10500

    # GH#5938: a 3.7kW H1 reports capacity=3, and Fox's own fdpwr max is the usual inflated 8000
    fox = MockFoxAPIWithRequests()
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 3, "deviceType": "H1-3.7-E-G2-WL"}
    fox.set_mock_response(
        "/op/v1/device/scheduler/get",
        {
            "enable": 1,
            "groups": [],
            "properties": {
                "fdpwr": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 8000.0}},
                "fdsoc": {"unit": "%", "precision": 1.0, "range": {"min": 10.0, "max": 100.0}},
            },
        },
    )
    asyncio.run(fox.get_scheduler(deviceSN))
    assert fox.fdpwr_max[deviceSN] == 3700

    return False


def test_api_get_scheduler_still_clamps_bogus_fdpwr(my_predbat):
    """
    Test get_scheduler still clamps a genuinely bogus fdpwr max that exceeds the
    device's rated capacity.
    """
    print("  - test_api_get_scheduler_still_clamps_bogus_fdpwr")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 8}

    fox.set_mock_response(
        "/op/v1/device/scheduler/get",
        {
            "enable": 1,
            "groups": [],
            "properties": {
                "fdpwr": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 32000.0}},
                "fdsoc": {"unit": "%", "precision": 1.0, "range": {"min": 10.0, "max": 100.0}},
            },
        },
    )

    asyncio.run(fox.get_scheduler(deviceSN))

    assert fox.fdpwr_max[deviceSN] == 8000

    return False


def test_api_set_scheduler(my_predbat):
    """
    Test set_scheduler API endpoint
    """
    print("  - test_api_set_scheduler")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup existing scheduler state
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    fox.set_mock_response("/op/v1/device/scheduler/enable", {})

    groups = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 29,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    asyncio.run(fox.set_scheduler(deviceSN, groups))

    # Verify request was made
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v1/device/scheduler/enable"
    assert fox.request_log[0]["datain"]["deviceSN"] == deviceSN
    assert fox.request_log[0]["datain"]["groups"] == groups

    return False


def test_api_set_scheduler_enabled(my_predbat):
    """
    Test set_scheduler_enabled API endpoint
    """
    print("  - test_api_set_scheduler_enabled")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup scheduler as disabled
    fox.device_scheduler[deviceSN] = {"enable": False}

    fox.set_mock_response("/op/v1/device/scheduler/set/flag", {})

    asyncio.run(fox.set_scheduler_enabled(deviceSN, True))

    # Verify request was made
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v1/device/scheduler/set/flag"
    assert fox.request_log[0]["datain"]["deviceSN"] == deviceSN
    assert fox.request_log[0]["datain"]["enable"] == 1

    # Verify local state was updated
    assert fox.device_scheduler[deviceSN]["enable"] == 1

    return False


def test_api_get_scheduler_v2_evo(my_predbat):
    """
    Test get_scheduler uses the v2 API for EVO-series devices (productType 812)

    Fox's v1 scheduler endpoints return errno 41200 permanently for EVO-series
    inverters even though the devices support the scheduler. EVO is detected by
    productType, so the v1 endpoint is never polled. The v2 response nests SOC/power
    fields inside extraParam, which must be flattened back to the v1 group shape.
    """
    print("  - test_api_get_scheduler_v2_evo")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"

    # EVO device (productType 812), 10kW inverter
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "productType": "812"}

    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {
            "enable": 1,
            "groups": [
                {
                    "enable": 1,
                    "startHour": 0,
                    "startMinute": 0,
                    "endHour": 5,
                    "endMinute": 30,
                    "workMode": "ForceCharge",
                    "extraParam": {"fdPwr": 5000.0, "minSocOnGrid": 10.0, "fdSoc": 100.0, "maxSoc": 100.0, "pvLimit": 16000.0, "importLimit": 12000.0, "exportLimit": 12000.0, "reactivePower": 0.0},
                },
            ],
        },
    )

    result = asyncio.run(fox.get_scheduler(deviceSN))

    # EVO detected by productType: v2 used directly, v1 never polled
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v2/device/scheduler/get"

    # Result must be normalised to the flat v1 group shape
    assert result["enable"] == 1
    assert len(result["groups"]) == 1
    group = result["groups"][0]
    assert group["workMode"] == "ForceCharge"
    assert group["enable"] == 1
    assert group["startHour"] == 0
    assert group["endHour"] == 5
    assert group["endMinute"] == 30
    assert group["fdPwr"] == 5000.0
    assert group["fdSoc"] == 100.0
    assert group["minSocOnGrid"] == 10.0
    assert group["maxSoc"] == 100.0
    assert "extraParam" not in group

    # This mocked response has no properties block: fall back to defaults, capped at capacity
    assert fox.fdpwr_max[deviceSN] == 8000
    assert fox.fdsoc_min[deviceSN] == 10
    assert fox.device_scheduler_count[deviceSN] == 1

    return False


def test_api_get_scheduler_v2_uses_real_properties(my_predbat):
    """
    Test get_scheduler uses the real per-field ranges from a v2 response's properties block
    instead of the generic defaults, when the device actually returns one.

    Regression guard: get_scheduler_v2 used to discard the properties block entirely on the
    (incorrect) assumption that v2 never returns one - production responses do include it.
    """
    print("  - test_api_get_scheduler_v2_uses_real_properties")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 20, "productType": "812"}

    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {
            "enable": 1,
            "groups": [
                {"enable": 1, "startHour": 0, "endHour": 5, "workMode": "ForceCharge", "extraParam": {"fdPwr": 5000.0, "fdSoc": 100.0}},
            ],
            "properties": {
                "fdpwr": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 12000.0}},
                "fdsoc": {"unit": "%", "precision": 1.0, "range": {"min": 5.0, "max": 100.0}},
                "maxsoc": {"unit": "%", "precision": 1.0, "range": {"min": 10.0, "max": 100.0}},
                "exportlimit": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 100000.0}},
            },
        },
    )

    result = asyncio.run(fox.get_scheduler(deviceSN))

    # Real reported max (12000) must win over the generic 8000 default
    assert fox.fdpwr_max[deviceSN] == 12000
    # Real reported min (5) must win over the generic 10 default
    assert fox.fdsoc_min[deviceSN] == 5
    # maxSoc has its own range, above the fdSoc one on EVO, and must be kept separately (#6543)
    assert fox.maxsoc_min[deviceSN] == 10
    # The properties block itself must be preserved on the result, not discarded
    assert result["properties"]["exportlimit"]["range"] == {"min": 0.0, "max": 100000.0}

    return False


def test_api_get_scheduler_derives_settings_from_schedule(my_predbat):
    """
    Test get_scheduler derives ExportLimit/ImportLimit/MaxSoc/PvLimit (max) and MinSocOnGrid
    (min) from the schedule groups and stores them in device_settings, filling the gap left by
    a settings/get endpoint that doesn't support these (e.g. errno 42015), without clobbering a
    setting that already has a real register-backed entry
    """
    print("  - test_api_get_scheduler_derives_settings_from_schedule")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 20, "productType": "812"}

    # GridCode already has a real register-backed reading - must not be touched by this
    fox.device_settings[deviceSN] = {"GridCode": {"value": "50Hz", "enumList": ["50Hz", "60Hz"]}}

    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {
            "enable": 1,
            "groups": [
                {
                    "enable": 1,
                    "startHour": 0,
                    "endHour": 5,
                    "workMode": "ForceCharge",
                    "extraParam": {"fdPwr": 5000.0, "minSocOnGrid": 5.0, "fdSoc": 100.0, "maxSoc": 90.0, "pvLimit": 10000.0, "importLimit": 8000.0, "exportLimit": 9000.0, "reactivePower": 0.0},
                },
                {
                    "enable": 1,
                    "startHour": 5,
                    "endHour": 23,
                    "workMode": "SelfUse",
                    "extraParam": {"fdPwr": 5000.0, "minSocOnGrid": 10.0, "fdSoc": 10.0, "maxSoc": 100.0, "pvLimit": 16000.0, "importLimit": 12000.0, "exportLimit": 12000.0, "reactivePower": 0.0},
                },
            ],
        },
    )

    asyncio.run(fox.get_scheduler(deviceSN))

    settings = fox.device_settings[deviceSN]
    # max() across the two groups
    assert settings["ExportLimit"]["value"] == 12000.0
    assert settings["ImportLimit"]["value"] == 12000.0
    assert settings["MaxSoc"]["value"] == 100.0
    assert settings["PvLimit"]["value"] == 16000.0
    # min() across the two groups
    assert settings["MinSocOnGrid"]["value"] == 5.0
    # reactivePower is never derived/stored
    assert "ReactivePower" not in settings

    # A setting with a real register-backed entry is left untouched
    assert settings["GridCode"] == {"value": "50Hz", "enumList": ["50Hz", "60Hz"]}

    return False


def test_api_get_scheduler_derives_settings_with_range_from_properties(my_predbat):
    """
    Test update_settings_from_schedule attaches the real range/unit/precision from a v2
    response's properties block to a derived setting, not just a bare value.

    Regression guard: without this, ExportLimit derived purely as {"value": ...} publishes as
    a sensor (no range/enumList), but automatic_config wires export_limit to a hardcoded
    number.*_setting_exportlimit entity id - leaving that entity unresolvable (HA reports
    None) even though Predbat believes it configured a working export limit.
    """
    print("  - test_api_get_scheduler_derives_settings_with_range_from_properties")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 20, "productType": "812"}

    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {
            "enable": 1,
            "groups": [
                {"enable": 1, "startHour": 0, "endHour": 23, "workMode": "SelfUse", "extraParam": {"fdPwr": 5000.0, "fdSoc": 10.0, "exportLimit": 12000.0, "minSocOnGrid": 10.0, "maxSoc": 100.0}},
            ],
            "properties": {
                "exportlimit": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 100000.0}},
            },
        },
    )

    asyncio.run(fox.get_scheduler(deviceSN))

    export_limit_setting = fox.device_settings[deviceSN]["ExportLimit"]
    assert export_limit_setting["value"] == 12000.0
    assert export_limit_setting["range"] == {"min": 0.0, "max": 100000.0}
    assert export_limit_setting["unit"] == "W"
    assert export_limit_setting["precision"] == 1.0

    # A field with no matching properties entry (maxSoc here) still just gets a bare value
    assert fox.device_settings[deviceSN]["MaxSoc"] == {"value": 100.0}

    return False


def test_publish_data_derived_export_limit_publishes_as_number(my_predbat):
    """
    End-to-end regression guard: a schedule-derived ExportLimit with real range metadata must
    publish as a number entity, matching the hardcoded number.*_setting_exportlimit entity id
    automatic_config wires export_limit to - not a sensor, which would leave that entity
    unresolvable and fail apps.yaml validation (HA reports state None).
    """
    print("  - test_publish_data_derived_export_limit_publishes_as_number")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    # Simulate a schedule-derived ExportLimit, with range metadata from a real properties block
    fox.update_settings_from_schedule(
        deviceSN,
        [{"exportLimit": 12000.0}],
        {"exportlimit": {"unit": "W", "precision": 1.0, "range": {"min": 0.0, "max": 100000.0}}},
    )

    run_async(fox.publish_data())

    export_limit_entity = f"number.predbat_fox_{deviceSN.lower()}_setting_exportlimit"
    assert export_limit_entity in fox.dashboard_items
    assert fox.dashboard_items[export_limit_entity]["state"] == 12000.0
    assert fox.dashboard_items[export_limit_entity]["attributes"]["max"] == 100000.0

    # Must NOT have also published as a sensor
    assert f"sensor.predbat_fox_{deviceSN.lower()}_setting_exportlimit" not in fox.dashboard_items

    return False


def test_api_get_scheduler_v2_null_groups(my_predbat):
    """
    Test get_scheduler_v2 tolerates a present-but-null groups value and defaults enable
    """
    print("  - test_api_get_scheduler_v2_null_groups")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "productType": "812"}

    # groups is null (idle scheduler) and a group omits its enable flag
    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {"groups": None},
    )

    result = asyncio.run(fox.get_scheduler(deviceSN))
    assert result["groups"] == []
    assert result["enable"] == 1  # defaulted when the key is absent

    # A group without an explicit enable defaults to enabled
    fox.set_mock_response(
        "/op/v2/device/scheduler/get",
        {"enable": 1, "groups": [{"startHour": 0, "endHour": 5, "workMode": "ForceCharge", "extraParam": {"fdSoc": 100}}]},
    )
    result = asyncio.run(fox.get_scheduler(deviceSN))
    assert result["groups"][0]["enable"] == 1
    assert result["groups"][0]["fdSoc"] == 100

    return False


def test_api_get_scheduler_kh_stays_v1(my_predbat):
    """
    Test a non-EVO (KH) device stays on v1 and is NOT rerouted to v2 on failure

    Regression guard: errno 41200 doubles as a transient rate-limit code, so a v1
    failure must not switch a healthy KH device to the v2/v3 API.
    """
    print("  - test_api_get_scheduler_kh_stays_v1")

    fox = MockFoxAPIWithRequests()
    deviceSN = "KH1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 8, "productType": "KH"}

    # v1 is NOT mocked so it returns None (simulating a transient failure); v2 IS mocked
    fox.set_mock_response("/op/v2/device/scheduler/get", {"enable": 1, "groups": []})

    result = asyncio.run(fox.get_scheduler(deviceSN))

    # KH must only ever try v1 — never the v2 endpoint
    paths = [request["path"] for request in fox.request_log]
    assert paths == ["/op/v1/device/scheduler/get"]
    assert result is None

    return False


def test_api_get_scheduler_v2_evo_fails(my_predbat):
    """
    Test get_scheduler returns None (no crash) when an EVO device's v2 API also fails
    """
    print("  - test_api_get_scheduler_v2_evo_fails")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "productType": "812"}

    # Neither v1 nor v2 mocked: both return None
    result = asyncio.run(fox.get_scheduler(deviceSN))

    assert result is None
    paths = [request["path"] for request in fox.request_log]
    assert paths == ["/op/v2/device/scheduler/get"]

    return False


def test_api_set_scheduler_v3_evo(my_predbat):
    """
    Test set_scheduler uses the v3 enable API for EVO-series devices (productType 812)

    The v3 request nests SOC/power fields inside extraParam and only carries enabled
    groups; time fields and workMode stay flat (matching the shape the foxesscloud
    reference library sends). v1 is never polled.
    """
    print("  - test_api_set_scheduler_v3_evo")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"

    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "productType": "812"}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    fox.set_mock_response("/op/v3/device/scheduler/enable", {})

    groups = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 29,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
        {
            "enable": 0,
            "startHour": 0,
            "startMinute": 0,
            "endHour": 0,
            "endMinute": 0,
            "workMode": "Invalid",
            "fdSoc": 10,
            "maxSoc": 100,
            "fdPwr": 0,
            "minSocOnGrid": 10,
        },
    ]

    result = asyncio.run(fox.set_scheduler(deviceSN, groups))

    assert result is True

    # EVO detected by productType: v3 used directly, v1 never polled
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v3/device/scheduler/enable"

    # v3 request carries only the enabled group, with extraParam nesting
    sent_groups = fox.request_log[0]["datain"]["groups"]
    assert len(sent_groups) == 1
    sent = sent_groups[0]
    assert sent["workMode"] == "ForceCharge"
    assert sent["startHour"] == 2
    assert sent["startMinute"] == 30
    assert sent["endHour"] == 5
    assert sent["endMinute"] == 29
    assert sent["extraParam"]["fdSoc"] == 100
    assert sent["extraParam"]["fdPwr"] == 8000
    assert sent["extraParam"]["minSocOnGrid"] == 10
    assert sent["extraParam"]["maxSoc"] == 100
    assert "fdSoc" not in sent
    assert "fdPwr" not in sent
    assert "minSocOnGrid" not in sent
    assert "maxSoc" not in sent

    # Local state keeps the original flat groups
    assert fox.device_scheduler[deviceSN]["enable"] is True
    assert fox.device_scheduler[deviceSN]["groups"] == groups

    return False


def test_api_set_scheduler_v3_evo_carries_stored_limits(my_predbat):
    """
    Test set_scheduler carries exportLimit/importLimit/pvLimit from stored device settings into
    the v3 write's extraParam, since Predbat's own schedule groups never populate them and
    omitting them risks Fox resetting them to a default. maxSoc/minSocOnGrid must keep coming
    from the live plan group (not a stale stored value), and reactivePower must never be sent.
    """
    print("  - test_api_set_scheduler_v3_evo_carries_stored_limits")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"

    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 10, "productType": "812"}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}
    # A stale MaxSoc reading must not leak into the write - the live group's maxSoc must win
    fox.device_settings[deviceSN] = {
        "ExportLimit": {"value": 12000.0},
        "ImportLimit": {"value": 8000.0},
        "PvLimit": {"value": 16000.0},
        "MaxSoc": {"value": 55},
    }

    fox.set_mock_response("/op/v3/device/scheduler/enable", {})

    groups = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 29,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        },
    ]

    result = asyncio.run(fox.set_scheduler(deviceSN, groups))

    assert result is True
    sent_groups = fox.request_log[0]["datain"]["groups"]
    sent = sent_groups[0]

    # Stored limits are carried into extraParam
    assert sent["extraParam"]["exportLimit"] == 12000.0
    assert sent["extraParam"]["importLimit"] == 8000.0
    assert sent["extraParam"]["pvLimit"] == 16000.0

    # maxSoc/minSocOnGrid come from the live plan group, not the stale stored MaxSoc value
    assert sent["extraParam"]["maxSoc"] == 100
    assert sent["extraParam"]["minSocOnGrid"] == 10

    # reactivePower is never sent - there is no stored value to carry forward
    assert "reactivePower" not in sent["extraParam"]

    return False


def test_api_set_scheduler_kh_stays_v1(my_predbat):
    """
    Test a non-EVO (KH) device's writes stay on v1 and never fall back to v3

    Regression guard: a transient v1 write failure must not reroute a healthy KH
    device to the v3 endpoint.
    """
    print("  - test_api_set_scheduler_kh_stays_v1")

    fox = MockFoxAPIWithRequests()
    deviceSN = "KH1234567"
    fox.device_detail[deviceSN] = {"hasBattery": True, "capacity": 8, "productType": "KH"}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    # v1 enable NOT mocked (transient failure); v3 IS mocked
    fox.set_mock_response("/op/v3/device/scheduler/enable", {})

    groups = [{"enable": 1, "startHour": 2, "startMinute": 30, "endHour": 5, "endMinute": 29, "workMode": "ForceCharge", "fdSoc": 100, "maxSoc": 100, "fdPwr": 8000, "minSocOnGrid": 10}]
    result = asyncio.run(fox.set_scheduler(deviceSN, groups))

    # KH must only ever try v1 — never the v3 endpoint — and report failure
    assert result is False
    paths = [request["path"] for request in fox.request_log]
    assert paths == ["/op/v1/device/scheduler/enable"]

    return False


def test_api_get_real_time_data(my_predbat):
    """
    Test get_real_time_data API endpoint
    """
    print("  - test_api_get_real_time_data")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response(
        "/op/v1/device/real/query",
        [
            {
                "datas": [
                    {"unit": "kW", "name": "PVPower", "variable": "pvPower", "value": 3.5},
                    {"unit": "%", "name": "SoC", "variable": "SoC", "value": 75.0},
                    {"unit": "kW", "name": "Load Power", "variable": "loadsPower", "value": 2.1},
                    {"unit": "kW", "name": "Charge Power", "variable": "batChargePower", "value": 1.4},
                    {"unit": "kW", "name": "Feed-in Power", "variable": "feedinPower", "value": 0.0},
                ],
                "time": "2025-09-14 18:43:09 BST+0100",
                "deviceSN": deviceSN,
            }
        ],
    )

    asyncio.run(fox.get_real_time_data(deviceSN))

    assert deviceSN in fox.device_values
    assert fox.device_values[deviceSN]["pvPower"]["value"] == 3.5
    assert fox.device_values[deviceSN]["SoC"]["value"] == 75.0
    assert fox.device_values[deviceSN]["loadsPower"]["value"] == 2.1

    return False


def test_api_get_device_production_year(my_predbat):
    """
    Test get_device_production API endpoint with dimension 'year'
    """
    print("  - test_api_get_device_production_year")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response(
        "/op/v0/device/report/query",
        [
            {"unit": "kWh", "values": [0.0, 0.0, 0.0, 0.0, 151.6, 1079.1], "variable": "generation"},
            {"unit": "kWh", "values": [0.0, 0.0, 0.0, 0.0, 68.6, 685.2], "variable": "feedin"},
            {"unit": "kWh", "values": [0.0, 0.0, 0.0, 0.0, 52.7, 300.1], "variable": "gridConsumption"},
        ],
    )

    asyncio.run(fox.get_device_production_year(deviceSN))

    assert deviceSN in fox.device_production_year
    assert len(fox.device_production_year[deviceSN]) == 3

    return False


def test_api_get_device_production_month(my_predbat):
    """
    Test get_device_production API endpoint with dimension 'month'
    """
    print("  - test_api_get_device_production_month")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response(
        "/op/v0/device/report/query",
        [
            {
                "unit": "kWh",
                "values": [
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.1000000000003638,
                    0.3999999999996362,
                    0.5,
                    0.3999999999996362,
                    0.3999999999996362,
                    0.3000000000010914,
                    1.1000000000003638,
                    1.5,
                    1.2999999999992724,
                    0.7000000000007276,
                    0.5,
                    0.4000000000014552,
                    0.5,
                    2.600000000000364,
                    0.5,
                    0.7999999999992724,
                    0.7000000000007276,
                    0.5,
                    0.0,
                ],
                "variable": "generation",
            },
            {"unit": "kWh", "values": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.8999999999996362, 1.199999999999818, 0.6999999999998181, 0.3000000000001819, 0.0, 0.0, 0.0, 1.800000000000182, 0.0, 0.0, 0.0, 0.0, 0.0], "variable": "feedin"},
            {
                "unit": "kWh",
                "values": [
                    11.399999999999636,
                    1.3000000000010914,
                    5.100000000000364,
                    6.800000000001091,
                    6.799999999999272,
                    1.6000000000003638,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.09999999999854481,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    0.2000000000007276,
                ],
                "variable": "gridConsumption",
            },
        ],
    )

    asyncio.run(fox.get_device_production_year(deviceSN))

    assert deviceSN in fox.device_production_year
    assert len(fox.device_production_year[deviceSN]) == 3

    return False


def test_api_get_device_power_generation(my_predbat):
    """
    Test get_device_power_generation API endpoint
    """
    print("  - test_api_get_device_power_generation")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.set_mock_response("/op/v0/device/generation", {"month": 867.6, "today": 17.7, "cumulative": 5765.7})

    asyncio.run(fox.get_device_power_generation(deviceSN))

    assert deviceSN in fox.device_power_generation
    assert fox.device_power_generation[deviceSN]["today"] == 17.7
    assert fox.device_power_generation[deviceSN]["month"] == 867.6
    assert fox.device_power_generation[deviceSN]["cumulative"] == 5765.7

    return False


def test_api_request_failure(my_predbat):
    """
    Test API behavior when request_get returns None (failure)
    """
    print("  - test_api_request_failure")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Don't set any mock response - will return None

    result = asyncio.run(fox.get_device_setting(deviceSN, "MinSoc"))

    assert result is None

    return False


def test_api_set_device_setting_failure(my_predbat):
    """
    Test set_device_setting when API returns None (failure)
    """
    print("  - test_api_set_device_setting_failure")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup existing setting so failure is detected
    fox.device_settings[deviceSN] = {"MinSoc": {"value": 10}}

    # Don't set mock response - will return None (failure)

    result = asyncio.run(fox.set_device_setting(deviceSN, "MinSoc", 20))

    assert result is False

    return False


def test_api_get_battery_charging_time_no_battery(my_predbat):
    """
    Test get_battery_charging_time returns empty dict when device has no battery
    """
    print("  - test_api_get_battery_charging_time_no_battery")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device without battery
    fox.device_detail[deviceSN] = {"hasBattery": False}

    result = asyncio.run(fox.get_battery_charging_time(deviceSN))

    assert result == {}
    # Should not have made any API request
    assert len(fox.request_log) == 0

    return False


def test_api_set_scheduler_no_change(my_predbat):
    """
    Test set_scheduler doesn't make request when schedule hasn't changed
    """
    print("  - test_api_set_scheduler_no_change")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    groups = [
        {
            "enable": 1,
            "startHour": 2,
            "startMinute": 30,
            "endHour": 5,
            "endMinute": 29,
            "workMode": "ForceCharge",
            "fdSoc": 100,
            "maxSoc": 100,
            "fdPwr": 8000,
            "minSocOnGrid": 10,
        }
    ]

    # Setup existing scheduler with same groups
    fox.device_scheduler[deviceSN] = {"enable": True, "groups": groups.copy()}

    asyncio.run(fox.set_scheduler(deviceSN, groups))

    # Should not have made any API request since schedule is the same
    assert len(fox.request_log) == 0

    return False


def test_api_set_scheduler_disable_when_empty(my_predbat):
    """
    Test set_scheduler disables scheduler when empty groups provided
    """
    print("  - test_api_set_scheduler_disable_when_empty")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup scheduler as enabled
    fox.device_scheduler[deviceSN] = {"enable": True, "groups": []}

    fox.set_mock_response("/op/v1/device/scheduler/set/flag", {})

    # Call with empty groups
    asyncio.run(fox.set_scheduler(deviceSN, []))

    # Should have called set_scheduler_enabled to disable
    assert len(fox.request_log) == 1
    assert fox.request_log[0]["path"] == "/op/v1/device/scheduler/set/flag"
    assert fox.request_log[0]["datain"]["enable"] == 0

    return False


def test_api_get_schedule_settings_ha(my_predbat):
    """
    Test get_schedule_settings_ha reads schedule settings from HA entities
    """
    print("  - test_api_get_schedule_settings_ha")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings for minSocOnGrid
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10

    # Set mock HA states for schedule entities
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_reserve", 15)

    # Charge schedule settings
    fox.set_mock_ha_state("select.predbat_fox_test123456_battery_schedule_charge_start_time", "02:30:00")
    fox.set_mock_ha_state("select.predbat_fox_test123456_battery_schedule_charge_end_time", "05:30:00")
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_charge_soc", 100)
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_charge_power", 8000)
    fox.set_mock_ha_state("switch.predbat_fox_test123456_battery_schedule_charge_enable", "on")

    # Discharge schedule settings
    fox.set_mock_ha_state("select.predbat_fox_test123456_battery_schedule_discharge_start_time", "16:00:00")
    fox.set_mock_ha_state("select.predbat_fox_test123456_battery_schedule_discharge_end_time", "19:00:00")
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_discharge_soc", 20)
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_discharge_power", 5000)
    fox.set_mock_ha_state("switch.predbat_fox_test123456_battery_schedule_discharge_enable", "on")

    asyncio.run(fox.get_schedule_settings_ha(deviceSN))

    # Verify reserve was read at top level
    assert fox.local_schedule[deviceSN]["reserve"] == 15

    # Verify charge schedule structure and values
    assert "charge" in fox.local_schedule[deviceSN]
    assert fox.local_schedule[deviceSN]["charge"]["start_time"] == "02:30:00"
    assert fox.local_schedule[deviceSN]["charge"]["end_time"] == "05:30:00"
    assert fox.local_schedule[deviceSN]["charge"]["soc"] == 100
    assert fox.local_schedule[deviceSN]["charge"]["power"] == 8000
    assert fox.local_schedule[deviceSN]["charge"]["enable"] == 1

    # Verify discharge schedule structure and values
    assert "discharge" in fox.local_schedule[deviceSN]
    assert fox.local_schedule[deviceSN]["discharge"]["start_time"] == "16:00:00"
    assert fox.local_schedule[deviceSN]["discharge"]["end_time"] == "19:00:00"
    assert fox.local_schedule[deviceSN]["discharge"]["soc"] == 20
    assert fox.local_schedule[deviceSN]["discharge"]["power"] == 5000
    assert fox.local_schedule[deviceSN]["discharge"]["enable"] == 1

    return False


def test_api_get_schedule_settings_ha_defaults(my_predbat):
    """
    Test get_schedule_settings_ha uses defaults when HA entities don't exist
    """
    print("  - test_api_get_schedule_settings_ha_defaults")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings for minSocOnGrid
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10

    # Don't set any mock HA states - should use defaults

    asyncio.run(fox.get_schedule_settings_ha(deviceSN))

    # Reserve should default to minSocOnGrid (10) since 0 < 10
    assert fox.local_schedule[deviceSN]["reserve"] == 10

    # Verify charge schedule default values
    assert "charge" in fox.local_schedule[deviceSN]
    assert fox.local_schedule[deviceSN]["charge"]["start_time"] == "00:00:00"
    assert fox.local_schedule[deviceSN]["charge"]["end_time"] == "00:00:00"
    assert fox.local_schedule[deviceSN]["charge"]["soc"] == 100  # Charge soc defaults to 100
    assert fox.local_schedule[deviceSN]["charge"]["power"] == 8000  # Power defaults to fdpwr_max
    assert fox.local_schedule[deviceSN]["charge"]["enable"] == 0  # Enable defaults to 0 (off)

    # Verify discharge schedule default values
    assert "discharge" in fox.local_schedule[deviceSN]
    assert fox.local_schedule[deviceSN]["discharge"]["start_time"] == "00:00:00"
    assert fox.local_schedule[deviceSN]["discharge"]["end_time"] == "00:00:00"
    assert fox.local_schedule[deviceSN]["discharge"]["soc"] == 10  # Discharge soc defaults to fdsoc_min
    assert fox.local_schedule[deviceSN]["discharge"]["power"] == 8000  # Power defaults to fdpwr_max
    assert fox.local_schedule[deviceSN]["discharge"]["enable"] == 0  # Enable defaults to 0 (off)

    return False


def test_api_get_schedule_settings_ha_reserve_clamped(my_predbat):
    """
    Test get_schedule_settings_ha clamps reserve to minSocOnGrid
    """
    print("  - test_api_get_schedule_settings_ha_reserve_clamped")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with minSocOnGrid = 15
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 15}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 15

    # Set reserve to a value below minSocOnGrid
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_reserve", 5)

    asyncio.run(fox.get_schedule_settings_ha(deviceSN))

    # Reserve should be clamped to minSocOnGrid (15), not 5
    assert fox.local_schedule[deviceSN]["reserve"] == 15

    return False


def test_api_get_schedule_settings_ha_enable_off(my_predbat):
    """
    Test get_schedule_settings_ha correctly handles enable switch set to off
    """
    print("  - test_api_get_schedule_settings_ha_enable_off")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10

    # Set enable to "off"
    fox.set_mock_ha_state("switch.predbat_fox_test123456_battery_schedule_charge_enable", "off")
    fox.set_mock_ha_state("switch.predbat_fox_test123456_battery_schedule_discharge_enable", "off")

    asyncio.run(fox.get_schedule_settings_ha(deviceSN))

    # Enable should be 0 for both charge and discharge
    assert fox.local_schedule[deviceSN]["charge"]["enable"] == 0
    assert fox.local_schedule[deviceSN]["discharge"]["enable"] == 0

    return False


def test_api_get_schedule_settings_ha_invalid_values(my_predbat):
    """
    Test get_schedule_settings_ha handles invalid numeric values
    """
    print("  - test_api_get_schedule_settings_ha_invalid_values")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10

    # Set invalid numeric value for reserve
    fox.set_mock_ha_state("number.predbat_fox_test123456_battery_schedule_reserve", "invalid")

    asyncio.run(fox.get_schedule_settings_ha(deviceSN))

    # Reserve should fall back to minSocOnGrid (10) since invalid value becomes 0, then clamped to 10
    assert fox.local_schedule[deviceSN]["reserve"] == 10

    return False


def test_api_publish_schedule_settings_ha(my_predbat):
    """
    Test publish_schedule_settings_ha publishes all schedule entities to HA
    """
    print("  - test_api_publish_schedule_settings_ha")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000

    # Setup local schedule with values
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {
            "start_time": "02:30:00",
            "end_time": "05:30:00",
            "soc": 100,
            "power": 8000,
            "enable": 1,
        },
        "discharge": {
            "start_time": "16:00:00",
            "end_time": "19:00:00",
            "soc": 20,
            "power": 5000,
            "enable": 1,
        },
    }

    asyncio.run(fox.publish_schedule_settings_ha(deviceSN))

    # Verify reserve entity was published
    reserve_entity = "number.predbat_fox_test123456_battery_schedule_reserve"
    assert reserve_entity in fox.dashboard_items
    assert fox.dashboard_items[reserve_entity]["state"] == 15
    assert fox.dashboard_items[reserve_entity]["attributes"]["min"] == 10
    assert fox.dashboard_items[reserve_entity]["attributes"]["max"] == 100
    assert fox.dashboard_items[reserve_entity]["app"] == "fox"

    # Verify charge schedule entities were published
    charge_start = "select.predbat_fox_test123456_battery_schedule_charge_start_time"
    assert charge_start in fox.dashboard_items
    assert fox.dashboard_items[charge_start]["state"] == "02:30:00"

    charge_end = "select.predbat_fox_test123456_battery_schedule_charge_end_time"
    assert charge_end in fox.dashboard_items
    assert fox.dashboard_items[charge_end]["state"] == "05:30:00"

    charge_soc = "number.predbat_fox_test123456_battery_schedule_charge_soc"
    assert charge_soc in fox.dashboard_items
    assert fox.dashboard_items[charge_soc]["state"] == 100

    charge_power = "number.predbat_fox_test123456_battery_schedule_charge_power"
    assert charge_power in fox.dashboard_items
    assert fox.dashboard_items[charge_power]["state"] == 8000
    assert fox.dashboard_items[charge_power]["attributes"]["max"] == 8000

    charge_enable = "switch.predbat_fox_test123456_battery_schedule_charge_enable"
    assert charge_enable in fox.dashboard_items
    assert fox.dashboard_items[charge_enable]["state"] == "on"

    charge_write = "switch.predbat_fox_test123456_battery_schedule_charge_write"
    assert charge_write in fox.dashboard_items
    assert fox.dashboard_items[charge_write]["state"] == "off"  # Write always off

    # Verify discharge schedule entities were published
    discharge_start = "select.predbat_fox_test123456_battery_schedule_discharge_start_time"
    assert discharge_start in fox.dashboard_items
    assert fox.dashboard_items[discharge_start]["state"] == "16:00:00"

    discharge_end = "select.predbat_fox_test123456_battery_schedule_discharge_end_time"
    assert discharge_end in fox.dashboard_items
    assert fox.dashboard_items[discharge_end]["state"] == "19:00:00"

    discharge_soc = "number.predbat_fox_test123456_battery_schedule_discharge_soc"
    assert discharge_soc in fox.dashboard_items
    assert fox.dashboard_items[discharge_soc]["state"] == 20

    discharge_power = "number.predbat_fox_test123456_battery_schedule_discharge_power"
    assert discharge_power in fox.dashboard_items
    assert fox.dashboard_items[discharge_power]["state"] == 5000

    discharge_enable = "switch.predbat_fox_test123456_battery_schedule_discharge_enable"
    assert discharge_enable in fox.dashboard_items
    assert fox.dashboard_items[discharge_enable]["state"] == "on"

    discharge_write = "switch.predbat_fox_test123456_battery_schedule_discharge_write"
    assert discharge_write in fox.dashboard_items
    assert fox.dashboard_items[discharge_write]["state"] == "off"  # Write always off

    return False


def test_api_publish_schedule_settings_ha_no_battery(my_predbat):
    """
    Test publish_schedule_settings_ha does nothing when device has no battery
    """
    print("  - test_api_publish_schedule_settings_ha_no_battery")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device without battery
    fox.device_detail[deviceSN] = {"hasBattery": False}

    asyncio.run(fox.publish_schedule_settings_ha(deviceSN))

    # No dashboard items should have been published
    assert len(fox.dashboard_items) == 0

    return False


def test_api_publish_schedule_settings_ha_defaults(my_predbat):
    """
    Test publish_schedule_settings_ha uses defaults when local_schedule is empty
    """
    print("  - test_api_publish_schedule_settings_ha_defaults")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery but empty local_schedule
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {}

    asyncio.run(fox.publish_schedule_settings_ha(deviceSN))

    # Verify reserve defaults to 0
    reserve_entity = "number.predbat_fox_test123456_battery_schedule_reserve"
    assert reserve_entity in fox.dashboard_items
    assert fox.dashboard_items[reserve_entity]["state"] == 0

    # Verify charge start_time defaults to "00:00:00"
    charge_start = "select.predbat_fox_test123456_battery_schedule_charge_start_time"
    assert charge_start in fox.dashboard_items
    assert fox.dashboard_items[charge_start]["state"] == "00:00:00"

    # Verify charge enable defaults to "off" (0 becomes "off")
    charge_enable = "switch.predbat_fox_test123456_battery_schedule_charge_enable"
    assert charge_enable in fox.dashboard_items
    assert fox.dashboard_items[charge_enable]["state"] == "off"

    return False


def test_api_publish_schedule_settings_ha_enable_off(my_predbat):
    """
    Test publish_schedule_settings_ha correctly publishes enable=0 as "off"
    """
    print("  - test_api_publish_schedule_settings_ha_enable_off")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000

    # Setup local schedule with enable=0
    fox.local_schedule[deviceSN] = {
        "reserve": 10,
        "charge": {
            "start_time": "02:30:00",
            "end_time": "05:30:00",
            "soc": 100,
            "power": 8000,
            "enable": 0,
        },
        "discharge": {
            "start_time": "16:00:00",
            "end_time": "19:00:00",
            "soc": 20,
            "power": 5000,
            "enable": 0,
        },
    }

    asyncio.run(fox.publish_schedule_settings_ha(deviceSN))

    # Verify charge enable is "off"
    charge_enable = "switch.predbat_fox_test123456_battery_schedule_charge_enable"
    assert fox.dashboard_items[charge_enable]["state"] == "off"

    # Verify discharge enable is "off"
    discharge_enable = "switch.predbat_fox_test123456_battery_schedule_discharge_enable"
    assert fox.dashboard_items[discharge_enable]["state"] == "off"

    return False


def test_api_publish_schedule_settings_ha_invalid_time(my_predbat):
    """
    Test publish_schedule_settings_ha handles invalid time values
    """
    print("  - test_api_publish_schedule_settings_ha_invalid_time")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device with battery
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000

    # Setup local schedule with invalid time value
    fox.local_schedule[deviceSN] = {
        "reserve": 10,
        "charge": {
            "start_time": "invalid_time",
            "end_time": "05:30:00",
            "soc": 100,
            "power": 8000,
            "enable": 1,
        },
    }

    run_async(fox.publish_schedule_settings_ha(deviceSN))

    # Invalid time should be replaced with "00:00:00"
    charge_start = "select.predbat_fox_test123456_battery_schedule_charge_start_time"
    assert fox.dashboard_items[charge_start]["state"] == "00:00:00"

    return False


# ============================================================================
# HTTP-level request_get_func Tests
# ============================================================================


class MockFoxAPIWithHTTPSimulation(MockFoxAPIWithRequests):
    """
    Mock FoxAPI class that overrides request_get_func to simulate HTTP-level responses.
    Used for testing error handling without making real HTTP requests.
    """

    def __init__(self):
        super().__init__()
        # HTTP-level response simulation - keyed by API path
        # Format: {path: {"status_code": int, "json_data": dict, "timeout": bool, "connection_error": bool, "json_error": bool, "errno": int, "msg": str}}
        self.http_responses = {}
        self.request_get_func_calls = []

    async def request_get_func(self, path, post=False, datain=None):
        """Override request_get_func to simulate HTTP responses"""
        self.request_get_func_calls.append({"path": path, "post": post, "datain": datain})

        if path not in self.http_responses:
            # Default: return None, False (failure, no retry)
            return None, False

        response = self.http_responses[path]

        # Simulate timeout
        if response.get("timeout", False):
            return None, True

        # Simulate connection error
        if response.get("connection_error", False):
            return None, True

        # Simulate JSON decode error after successful HTTP request
        if response.get("json_error", False):
            return None, False

        status_code = response.get("status_code", 200)

        # Simulate auth errors (400, 401, 402, 403)
        if status_code in [400, 401, 402, 403]:
            self.failures_total += 1
            return None, False

        # Simulate rate limiting (429)
        if status_code == 429:
            self.failures_total += 1
            return None, True

        # Simulate successful response with potential Fox API errors
        if status_code in [200, 201]:
            errno = response.get("errno", 0)

            if errno != 0:
                self.failures_total += 1
                # Rate limiting errors (allow retry)
                if errno in [40400, 41200, 41201, 41202, 41203, 41935, 44098]:
                    return None, True
                # Out of API calls (no retry)
                elif errno in [40402]:
                    return None, False
                # Unsupported function (no retry)
                elif errno in [44096]:
                    return None, False
                # Invalid parameter (no retry)
                elif errno in [40257]:
                    return None, False
                else:
                    return None, False

            # Success - return the json_data
            json_data = response.get("json_data", {})
            self.update_success_timestamp()
            return json_data, False

        return None, False


def test_request_get_func_auth_error_401(my_predbat):
    """
    Test request_get_func handles 401 authentication error
    """
    print("  - test_request_get_func_auth_error_401")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 401}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False
    assert fox.failures_total == 1

    return False


def test_request_get_func_auth_error_403(my_predbat):
    """
    Test request_get_func handles 403 forbidden error
    """
    print("  - test_request_get_func_auth_error_403")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 403}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False
    assert fox.failures_total == 1

    return False


def test_request_get_func_rate_limit_429(my_predbat):
    """
    Test request_get_func handles 429 rate limit with retry
    """
    print("  - test_request_get_func_rate_limit_429")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 429}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Should allow retry for rate limiting
    assert fox.failures_total == 1

    return False


def test_request_get_func_timeout(my_predbat):
    """
    Test request_get_func handles timeout with retry
    """
    print("  - test_request_get_func_timeout")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"timeout": True}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Should allow retry for timeout

    return False


def test_request_get_func_connection_error(my_predbat):
    """
    Test request_get_func handles connection error with retry
    """
    print("  - test_request_get_func_connection_error")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"connection_error": True}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Should allow retry for connection error

    return False


def test_request_get_func_json_decode_error(my_predbat):
    """
    Test request_get_func handles JSON decode error
    """
    print("  - test_request_get_func_json_decode_error")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"json_error": True}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # No retry for JSON decode error

    return False


def test_request_get_func_fox_error_rate_limit(my_predbat):
    """
    Test request_get_func handles Fox API rate limit error (40400) with retry
    """
    print("  - test_request_get_func_fox_error_rate_limit")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 40400, "msg": "Rate limit exceeded"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Should allow retry for Fox rate limit
    assert fox.failures_total == 1

    return False


def test_request_get_func_fox_error_api_limit(my_predbat):
    """
    Test request_get_func handles Fox API limit error (40402) without retry
    """
    print("  - test_request_get_func_fox_error_api_limit")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 40402, "msg": "API calls exhausted"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # No retry for API limit exhausted
    assert fox.failures_total == 1

    return False


def test_request_get_func_fox_error_unsupported(my_predbat):
    """
    Test request_get_func handles Fox unsupported function error (44096)
    """
    print("  - test_request_get_func_fox_error_unsupported")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 44096, "msg": "Unsupported function"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # No retry for unsupported function
    assert fox.failures_total == 1

    return False


def test_request_get_func_fox_error_invalid_param(my_predbat):
    """
    Test request_get_func handles Fox invalid parameter error (40257)
    """
    print("  - test_request_get_func_fox_error_invalid_param")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 40257, "msg": "Invalid parameter"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # No retry for invalid parameter
    assert fox.failures_total == 1

    return False


def test_request_get_func_fox_error_comms_issue(my_predbat):
    """
    Test request_get_func handles Fox communication issue errors (41200, 41201, etc.) with retry
    """
    print("  - test_request_get_func_fox_error_comms_issue")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 41200, "msg": "Communication issue"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Should allow retry for comms issue
    assert fox.failures_total == 1

    return False


def test_request_get_func_success(my_predbat):
    """
    Test request_get_func handles successful response
    """
    print("  - test_request_get_func_success")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 0, "json_data": {"data": [{"deviceSN": "TEST123"}]}}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is not None
    assert result["data"][0]["deviceSN"] == "TEST123"
    assert allow_retry is False
    assert fox.failures_total == 0

    return False


def test_request_get_func_unknown_error(my_predbat):
    """
    Test request_get_func handles unknown Fox error code
    """
    print("  - test_request_get_func_unknown_error")

    fox = MockFoxAPIWithHTTPSimulation()
    fox.http_responses["/op/v0/device/list"] = {"status_code": 200, "errno": 99999, "msg": "Unknown error"}

    result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # Unknown errors don't retry
    assert fox.failures_total == 1

    return False


# ============================================================================
# request_get / request_get_func Tests (using MagicMock for requests library)
# ============================================================================


class MockFoxAPIForRequestTesting(FoxAPI):
    """
    Mock FoxAPI class for testing request_get/request_get_func with real implementation.
    Only mocks the ComponentBase parts, uses actual request_get/request_get_func logic.
    """

    def __init__(self):
        # Don't call parent __init__ since we're not using ComponentBase properly
        self.key = "test_api_key"
        self.automatic = False
        self.failures_total = 0
        self.device_list = []
        self.device_detail = {}
        self.local_tz = pytz.timezone("Europe/London")
        self.log_messages = []
        self.auth_method = "password"
        self.last_unsupported = False

        # Rate limiting attributes
        self.requests_today = 0
        self.rate_limit_errors_today = 0
        self.start_time_today = datetime.now(pytz.utc)
        self.last_midnight_utc = None

        # Mock base object for ComponentBase properties
        self.base = MockBase()

    def log(self, message):
        """Mock log method - captures messages"""
        self.log_messages.append(message)

    def update_success_timestamp(self):
        """Mock update_success_timestamp method"""
        pass


def test_request_get_func_real_success_get(my_predbat):
    """
    Test real request_get_func with mocked aiohttp - successful response
    """
    print("  - test_request_get_func_real_success_get")

    fox = MockFoxAPIForRequestTesting()

    # Create mock response
    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 0, "result": {"data": [{"deviceSN": "TEST123"}]}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list", post=False, datain={"pageSize": 100}))

    assert result is not None
    assert result["data"][0]["deviceSN"] == "TEST123"
    assert allow_retry is False
    assert fox.failures_total == 0

    return False


def test_request_get_func_real_success_post(my_predbat):
    """
    Test real request_get_func with mocked aiohttp - successful POST response
    """
    print("  - test_request_get_func_real_success_post")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 0, "result": {"success": True}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/setting", post=True, datain={"key": "value"}))

    assert result is not None
    assert result["success"] is True
    assert allow_retry is False

    return False


def test_request_get_func_real_auth_error_401(my_predbat):
    """
    Test real request_get_func with mocked aiohttp - 401 auth error
    """
    print("  - test_request_get_func_real_auth_error_401")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=401)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # Auth errors should not retry
    assert fox.failures_total == 1

    return False


def test_request_get_func_real_rate_limit_429(my_predbat):
    """
    Test real request_get_func with mocked aiohttp - 429 rate limit (with mocked sleep)
    """
    print("  - test_request_get_func_real_rate_limit_429")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=429)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        with patch("fox.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Rate limit should allow retry
    assert fox.failures_total == 1
    mock_sleep.assert_called_once()  # Should have called sleep for rate limiting

    return False


def test_request_get_func_real_fox_errno_rate_limit(my_predbat):
    """
    Test real request_get_func with Fox API errno rate limit (40400)
    """
    print("  - test_request_get_func_real_fox_errno_rate_limit")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 40400, "msg": "Rate limited"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        with patch("fox.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is True  # Rate limit errno should allow retry
    assert fox.failures_total == 1
    mock_sleep.assert_called_once()

    return False


def test_request_get_func_real_fox_errno_api_limit(my_predbat):
    """
    Test real request_get_func with Fox API errno API limit (40402)
    """
    print("  - test_request_get_func_real_fox_errno_api_limit")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 40402, "msg": "API calls exceeded"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        with patch("fox.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # API limit should NOT retry
    assert fox.failures_total == 1
    mock_sleep.assert_called_once()  # Should sleep for 5 minutes

    return False


def test_request_get_func_real_fox_errno_unsupported_42015(my_predbat):
    """
    Test real request_get_func flags errno 42015 (unsupported function) via last_unsupported
    """
    print("  - test_request_get_func_real_fox_errno_unsupported_42015")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 42015, "msg": "This device does not currently support this feature"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/setting/get"))

    assert result is None
    assert allow_retry is False
    assert fox.last_unsupported is True
    # A setting the model lacks is expected and cached by the caller, so it is not a warning (#3880)
    assert not any(msg.startswith("Warn:") for msg in fox.log_messages), "Unsupported function code should not log a warning: {}".format(fox.log_messages)

    return False


def test_request_get_func_real_fox_errno_unsupported_non_setting_warns(my_predbat):
    """
    Test real request_get_func still warns for an unsupported answer outside the setting endpoints,
    where nothing caches it (#3880)
    """
    print("  - test_request_get_func_real_fox_errno_unsupported_non_setting_warns")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 44096, "msg": "Unsupported function"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False
    assert any(msg.startswith("Warn: Fox: Unsupported function code") for msg in fox.log_messages), "Expected a warning for an unsupported non-setting call: {}".format(fox.log_messages)

    return False


def test_get_device_setting_unsupported_logs_no_warning(my_predbat):
    """
    Reading a setting the model lacks is expected: it is cached as unsupported, and nothing the user
    sees reads as a warning (the web log classes any line containing "warn" as one) (#3880)
    """
    print("  - test_get_device_setting_unsupported_logs_no_warning")

    fox = MockFoxAPIForRequestTesting()
    fox.device_settings = {}
    fox.device_settings_unavailable = {}

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 42015, "msg": "This device does not currently support this feature"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = run_async(fox.get_device_setting("SN123", "ExportLimit"))

    assert result is None
    assert fox.is_setting_unavailable("SN123", "ExportLimit"), "the setting should be cached as unsupported"
    assert any("not supported by device" in msg for msg in fox.log_messages), "Expected the not-supported message, got {}".format(fox.log_messages)
    assert not any("warn" in msg.lower() for msg in fox.log_messages), "An expected unsupported setting should not log a warning: {}".format(fox.log_messages)

    return False


def test_request_get_func_real_fox_errno_unsupported_44096(my_predbat):
    """
    Test real request_get_func flags errno 44096 (unsupported function) via last_unsupported
    """
    print("  - test_request_get_func_real_fox_errno_unsupported_44096")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 44096, "msg": "Unsupported function"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/setting/get"))

    assert result is None
    assert allow_retry is False
    assert fox.last_unsupported is True

    return False


def test_request_get_func_real_fox_errno_other_leaves_unsupported_false(my_predbat):
    """
    Test real request_get_func leaves last_unsupported False for an unrelated errno
    """
    print("  - test_request_get_func_real_fox_errno_other_leaves_unsupported_false")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 40257, "msg": "Invalid parameter"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/setting/get"))

    assert result is None
    assert allow_retry is False
    assert fox.last_unsupported is False

    return False


def test_request_get_func_real_connection_error(my_predbat):
    """
    Test real request_get_func with connection error exception
    """
    print("  - test_request_get_func_real_connection_error")

    fox = MockFoxAPIForRequestTesting()

    mock_session = create_aiohttp_mock_session(exception=aiohttp.ClientError("Connection refused"))

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # Connection errors should not retry
    assert fox.failures_total == 1

    return False


def test_request_get_func_real_timeout(my_predbat):
    """
    Test real request_get_func with timeout exception
    """
    print("  - test_request_get_func_real_timeout")

    fox = MockFoxAPIForRequestTesting()

    mock_session = create_aiohttp_mock_session(exception=asyncio.TimeoutError("Request timed out"))

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    assert result is None
    assert allow_retry is False  # Timeout should not retry
    assert fox.failures_total == 1

    return False


def test_request_get_func_real_json_decode_error(my_predbat):
    """
    Test real request_get_func with JSON decode error
    """
    print("  - test_request_get_func_real_json_decode_error")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("Invalid JSON", "", 0))
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, allow_retry = run_async(fox.request_get_func("/op/v0/device/list"))

    # JSON decode error with status 200 returns empty dict (data=None -> data={})
    assert result == {}
    assert allow_retry is False

    return False


def test_request_get_real_retry_on_rate_limit(my_predbat):
    """
    Test real request_get retries on rate limit and eventually succeeds
    """
    print("  - test_request_get_real_retry_on_rate_limit")

    fox = MockFoxAPIForRequestTesting()

    # First call returns rate limit, second call succeeds
    mock_response_rate_limit = create_aiohttp_mock_response(status=429)
    mock_response_success = create_aiohttp_mock_response(status=200, json_data={"errno": 0, "result": {"data": "success"}})

    call_count = [0]

    def session_side_effect(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] == 1:
            return create_aiohttp_mock_session(mock_response_rate_limit)
        return create_aiohttp_mock_session(mock_response_success)

    with patch("fox.aiohttp.ClientSession", side_effect=session_side_effect):
        with patch("fox.asyncio.sleep", new_callable=AsyncMock):
            with patch("fox.random.random", return_value=0.1):  # Make sleep short
                result = run_async(fox.request_get("/op/v0/device/list"))

    assert result is not None
    assert result["data"] == "success"
    assert call_count[0] == 2  # Should have made 2 calls

    return False


def test_request_get_real_no_retry_on_auth_error(my_predbat):
    """
    Test real request_get does NOT retry on auth error (401)
    """
    print("  - test_request_get_real_no_retry_on_auth_error")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=401)

    call_count = [0]

    def session_side_effect(*args, **kwargs):
        call_count[0] += 1
        return create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession", side_effect=session_side_effect):
        result = run_async(fox.request_get("/op/v0/device/list"))

    assert result is None
    assert call_count[0] == 1  # Should only make 1 call, no retry
    assert any("failed after 1 attempts" in msg for msg in fox.log_messages), "Expected the failure log to count 1 attempt: {}".format(fox.log_messages)

    return False


def test_request_get_real_max_retries(my_predbat):
    """
    Test real request_get stops after max retries (FOX_RETRIES=10)
    """
    print("  - test_request_get_real_max_retries")

    fox = MockFoxAPIForRequestTesting()

    # Always return rate limit to trigger max retries
    mock_response = create_aiohttp_mock_response(status=429)

    call_count = [0]

    def session_side_effect(*args, **kwargs):
        call_count[0] += 1
        return create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession", side_effect=session_side_effect):
        with patch("fox.asyncio.sleep", new_callable=AsyncMock):
            with patch("fox.random.random", return_value=0.01):  # Make sleep very short
                result = run_async(fox.request_get("/op/v0/device/list"))

    assert result is None
    assert call_count[0] == 10  # FOX_RETRIES = 10
    assert any("failed after 10 attempts" in msg for msg in fox.log_messages), "Expected the failure log to count 10 attempts: {}".format(fox.log_messages)

    return False


def test_request_get_real_post_with_data(my_predbat):
    """
    Test real request_get with POST and datain
    """
    print("  - test_request_get_real_post_with_data")

    fox = MockFoxAPIForRequestTesting()

    mock_response = create_aiohttp_mock_response(status=200, json_data={"errno": 0, "result": {"success": True}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("fox.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = run_async(fox.request_get("/op/v0/device/setting", post=True, datain={"sn": "TEST123", "key": "MinSocOnGrid", "value": 10}))

    assert result is not None
    assert result["success"] is True

    return False


def test_request_get_rate_limiting_prevents_retry(my_predbat):
    """
    Test request_get does NOT retry when rate limiting is active (>60 requests/hour)
    """
    print("  - test_request_get_rate_limiting_prevents_retry")

    from datetime import datetime, timezone, timedelta

    fox = MockFoxAPIForRequestTesting()

    # Set up rate limiting scenario: 35 requests in 30 minutes = 70/hour
    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    current_time = start_time + timedelta(minutes=30)

    fox.start_time_today = start_time
    fox.requests_today = 35

    # Mock response that triggers rate limit error (which normally retries)
    mock_response = MagicMock()
    mock_response.status_code = 429

    call_count = [0]

    def side_effect(*args, **kwargs):
        call_count[0] += 1
        return mock_response

    with patch("fox.datetime") as mock_datetime:
        # Mock datetime.now() to return our test time
        mock_datetime.now.return_value = current_time

        # Verify rate limiting is active with mocked time
        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        assert hourly_rate > 60, f"Test setup error: hourly_rate should be >60, got {hourly_rate}"
        assert not fox.should_allow_retry(), "Test setup error: should_allow_retry should be False"

        mock_response = create_aiohttp_mock_response(status=429)

        def session_side_effect(*args, **kwargs):
            call_count[0] += 1
            return create_aiohttp_mock_session(mock_response)

        with patch("fox.aiohttp.ClientSession", side_effect=session_side_effect):
            with patch("fox.asyncio.sleep", new_callable=AsyncMock):
                result = run_async(fox.request_get("/op/v0/device/list"))

    # Verify NO retry occurred due to rate limiting
    assert result is None
    assert call_count[0] == 1, f"Expected only 1 call (no retries), but got {call_count[0]} calls"

    # Verify log message was captured
    assert any("rate limiting" in msg.lower() for msg in fox.log_messages), "Expected rate limiting log message"

    return False


# ============================================================================
# run() Method Tests
# ============================================================================


class MockFoxAPIWithRunTracking(MockFoxAPIWithRequests):
    """
    Mock FoxAPI class that tracks method calls for testing run() behavior.
    """

    def __init__(self):
        super().__init__()
        self.method_calls = []
        self.automatic_config_called = False

    async def get_device_list(self):
        self.method_calls.append("get_device_list")
        return self.device_list

    async def get_device_detail(self, deviceSN):
        # Return a truthy result to mirror a successful poll (real method returns the data)
        self.method_calls.append(f"get_device_detail:{deviceSN}")
        return {"deviceSN": deviceSN}

    async def get_device_history(self, deviceSN):
        self.method_calls.append(f"get_device_history:{deviceSN}")

    async def get_battery_charging_time(self, deviceSN):
        self.method_calls.append(f"get_battery_charging_time:{deviceSN}")
        return {"enable1": True}

    async def get_device_settings(self, deviceSN):
        self.method_calls.append(f"get_device_settings:{deviceSN}")
        return {"WorkMode": {}}

    async def get_schedule_settings_ha(self, deviceSN):
        self.method_calls.append(f"get_schedule_settings_ha:{deviceSN}")

    async def get_scheduler(self, deviceSN):
        self.method_calls.append(f"get_scheduler:{deviceSN}")
        return {"enable": 0}

    async def compute_schedule(self, deviceSN):
        self.method_calls.append(f"compute_schedule:{deviceSN}")
        return {}

    async def get_device_production_month(self, deviceSN):
        self.method_calls.append(f"get_device_production_month:{deviceSN}")
        return [{"variable": "generation"}]

    async def get_real_time_data(self, deviceSN):
        self.method_calls.append(f"get_real_time_data:{deviceSN}")
        return [{"datas": []}]

    async def publish_data(self):
        self.method_calls.append("publish_data")

    async def automatic_config(self):
        self.method_calls.append("automatic_config")
        self.automatic_config_called = True


def test_run_first_call_with_devices(my_predbat):
    """
    Test run() with first=True initialises all device data
    """
    print("  - test_run_first_call_with_devices")

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}, {"deviceSN": "TEST456"}]

    result = run_async(fox.run(0, first=True))

    assert result is True
    assert "get_device_list" in fox.method_calls
    assert "get_device_detail:TEST123" in fox.method_calls
    assert "get_device_detail:TEST456" in fox.method_calls
    assert "get_device_history:TEST123" in fox.method_calls
    assert "get_battery_charging_time:TEST123" in fox.method_calls
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_scheduler:TEST123" in fox.method_calls
    assert "get_real_time_data:TEST123" in fox.method_calls
    assert "publish_data" in fox.method_calls

    return False


def test_run_first_call_no_devices(my_predbat):
    """
    Test run() with first=True returns False when no devices found
    """
    print("  - test_run_first_call_no_devices")

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = []  # No devices

    result = run_async(fox.run(0, first=True))

    assert result is False
    assert "get_device_list" in fox.method_calls

    return False


def test_run_subsequent_call(my_predbat):
    """
    Test run() only refreshes data that has aged out, leaving fresh data alone
    """
    print("  - test_run_subsequent_call")

    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]

    # Mark all cached data as freshly updated except the real-time values, which are absent
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now
    del fox.data_age["device_values"]  # Force a real-time refresh only

    result = run_async(fox.run(300, first=False))

    assert result is True
    # Fresh data should NOT be re-fetched
    assert "get_device_list" not in fox.method_calls
    assert "get_device_detail:TEST123" not in fox.method_calls
    assert "get_device_settings:TEST123" not in fox.method_calls
    # Aged-out real-time data should be refreshed and published
    assert "get_real_time_data:TEST123" in fox.method_calls
    assert "publish_data" in fox.method_calls

    return False


def test_run_settings_refresh_on_age(my_predbat):
    """
    Test run() refreshes settings and scheduler once that cached data has aged out
    """
    print("  - test_run_settings_refresh_on_age")

    from datetime import datetime, timedelta, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]

    # All data fresh except the device settings, which are older than FOX_REFRESH_SETTINGS
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now
    fox.data_age["device_settings"] = now - timedelta(minutes=FOX_REFRESH_SETTINGS + 1)

    result = run_async(fox.run(120, first=False))

    assert result is True
    # Should refresh settings and scheduler
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_schedule_settings_ha:TEST123" in fox.method_calls
    assert "get_scheduler:TEST123" in fox.method_calls
    assert "compute_schedule:TEST123" in fox.method_calls
    assert "publish_data" in fox.method_calls
    # Fresh real-time data should not be re-fetched
    assert "get_real_time_data:TEST123" not in fox.method_calls

    return False


def test_run_settings_refresh_forced_by_stale_cache_version(my_predbat):
    """
    Test run() forces a settings/scheduler refresh, regardless of cache age, when the
    persisted device_settings_version predates FOX_SETTINGS_CACHE_VERSION - a one-time
    self-heal so a customer isn't stuck reusing a stale-shaped cached setting (e.g. one
    missing range/unit/precision from before that shape existed) for up to FOX_REFRESH_SETTINGS
    after every restart. Also verifies the version is persisted afterwards so a subsequent,
    still-fresh run does NOT force another refresh.
    """
    print("  - test_run_settings_refresh_forced_by_stale_cache_version")

    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.device_settings_version = 0  # Simulates a cache persisted before this version existed

    # Everything else, including device_settings itself, is freshly updated
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    result = run_async(fox.run(0, first=False))

    assert result is True
    # Forced despite a fresh device_settings cache age, because the version is stale
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_scheduler:TEST123" in fox.method_calls
    # The version must be bumped to current so it stops forcing a refresh going forward
    assert fox.device_settings_version == FOX_SETTINGS_CACHE_VERSION

    # A second run, still with a fresh cache age, must NOT force another refresh now that the
    # version matches - otherwise every restart would keep hammering the API forever
    fox.method_calls = []
    fox.data_age["device_settings"] = now
    result2 = run_async(fox.run(0, first=False))
    assert result2 is True
    assert "get_device_settings:TEST123" not in fox.method_calls

    return False


def test_run_stale_cache_version_not_cleared_without_scheduler_success(my_predbat):
    """
    Regression guard: the stale cache version must only clear once get_scheduler() (via
    update_settings_from_schedule()) has actually had a chance to produce the upgraded shape -
    not merely because get_device_settings() succeeded. Otherwise a cycle where settings
    succeed but the scheduler read fails would wrongly mark the migration "done", permanently
    losing the retry and leaving the customer stuck with the stale-shaped cached value.
    """
    print("  - test_run_stale_cache_version_not_cleared_without_scheduler_success")

    from datetime import datetime, timezone

    class MockFoxAPISchedulerFails(MockFoxAPIWithRunTracking):
        async def get_scheduler(self, deviceSN):
            self.method_calls.append(f"get_scheduler:{deviceSN}")
            return None  # Simulates a failed scheduler read this cycle

    fox = MockFoxAPISchedulerFails()
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.device_settings_version = 0

    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    result = run_async(fox.run(0, first=False))

    assert result is True
    # Settings still succeeded and get attempted every cycle while the version stays stale
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_scheduler:TEST123" in fox.method_calls
    # Version must remain stale - the scheduler read (and any range upgrade it would apply)
    # never actually succeeded
    assert fox.device_settings_version == 0

    # A second run, still with a fresh device_settings cache age, must keep retrying rather
    # than silently giving up because the version never cleared
    fox.method_calls = []
    result2 = run_async(fox.run(0, first=False))
    assert result2 is True
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_scheduler:TEST123" in fox.method_calls

    return False


def test_run_realtime_refresh_after_cache_expires(my_predbat):
    """
    Test run() leaves fresh real-time data alone but re-fetches it once the cache expires,
    proving the age-based refresh actually fires after the staleness threshold is crossed
    """
    print("  - test_run_realtime_refresh_after_cache_expires")

    from datetime import datetime, timedelta, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]

    # All categories fresh, including real-time data updated just now
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    # First run while real-time data is fresh: it must NOT be re-fetched
    result = run_async(fox.run(60, first=False))
    assert result is True
    assert "get_real_time_data:TEST123" not in fox.method_calls

    # Age the real-time cache past its threshold and run again: it must be re-fetched
    fox.method_calls = []
    fox.data_age["device_values"] = now - timedelta(minutes=FOX_REFRESH_REALTIME + 1)

    result = run_async(fox.run(120, first=False))
    assert result is True
    assert "get_real_time_data:TEST123" in fox.method_calls
    assert "publish_data" in fox.method_calls

    # And after refreshing, the cache age is reset so a subsequent run does not re-fetch
    fox.method_calls = []
    result = run_async(fox.run(180, first=False))
    assert result is True
    assert "get_real_time_data:TEST123" not in fox.method_calls

    return False


def test_fox_poll_seconds_clamped(my_predbat):
    """
    Test fox_poll_seconds is rounded to whole minutes and clamped, defaults to the old fixed
    5 minutes, and is wired from apps.yaml through the component registry and schema
    """
    print("  - test_fox_poll_seconds_clamped")

    from components import COMPONENT_LIST
    from config import APPS_SCHEMA

    assert fox_poll_minutes(300) == 5
    assert fox_poll_minutes(120) == 2
    assert fox_poll_minutes("120") == 2
    assert fox_poll_minutes(90) == 2
    assert fox_poll_minutes(5) == FOX_POLL_SECONDS_MIN // 60
    assert fox_poll_minutes(99999) == FOX_POLL_SECONDS_MAX // 60
    assert fox_poll_minutes("junk") == FOX_REFRESH_REALTIME
    assert fox_poll_minutes(None) == FOX_REFRESH_REALTIME
    assert fox_poll_minutes(float("nan")) == FOX_REFRESH_REALTIME

    assert FoxAPI(my_predbat, key="test_key", automatic=False).realtime_refresh_minutes == FOX_REFRESH_REALTIME
    assert FoxAPI(my_predbat, key="test_key", automatic=False, poll_seconds=120).realtime_refresh_minutes == 2

    arg = COMPONENT_LIST["fox"]["args"]["poll_seconds"]
    assert arg["config"] == "fox_poll_seconds"
    assert arg["default"] == FOX_REFRESH_REALTIME * 60, "The registry default must keep the existing 5 minute refresh"
    assert APPS_SCHEMA["fox_poll_seconds"]["type"] == "integer"

    return False


def test_run_realtime_refresh_follows_poll_seconds(my_predbat):
    """
    Test the real time refresh fires at the fox_poll_seconds interval, while the settings,
    production and static data keep their own fixed intervals
    """
    print("  - test_run_realtime_refresh_follows_poll_seconds")

    from datetime import datetime, timedelta, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.realtime_refresh_minutes = fox_poll_minutes(120)

    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    # 90 seconds old: younger than the 2 minute interval, so it is left alone
    fox.data_age["device_values"] = now - timedelta(seconds=90)
    assert run_async(fox.run(60, first=False)) is True
    assert "get_real_time_data:TEST123" not in fox.method_calls

    # 150 seconds old: past the 2 minute interval but well inside the default 5 minutes
    fox.method_calls = []
    fox.data_age["device_values"] = now - timedelta(seconds=150)
    assert run_async(fox.run(120, first=False)) is True
    assert "get_real_time_data:TEST123" in fox.method_calls

    # Only the real time stream polls faster - nothing else is re-fetched
    assert "get_device_settings:TEST123" not in fox.method_calls
    assert "get_device_detail:TEST123" not in fox.method_calls
    assert not any(call.startswith("get_device_production_month") for call in fox.method_calls)

    return False


def test_run_device_list_failure_does_not_mark_cache_fresh(my_predbat):
    """
    Test that a failed device list poll does not reset the refresh timer, so the next run
    retries instead of being suppressed for 24h by a falsely-fresh cache entry
    """
    print("  - test_run_device_list_failure_does_not_mark_cache_fresh")

    fox = MockFoxAPIWithRequests()
    # No mock response set for the device list path, so request_get returns None (poll fails)

    # A failed poll must report None (not an empty list) and leave the device list untouched
    result = run_async(fox.get_device_list())
    assert result is None
    assert fox.device_list == []

    # After a failed refresh in run(), the cache age must remain unset so a retry can happen
    fox.device_list = [{"deviceSN": "TEST123"}]  # Pretend we still have a cached list
    run_async(fox.run(0, first=False))
    assert "device_list" not in fox.data_age, "Failed device list poll must not mark the cache fresh"

    return False


def test_run_first_refreshes_device_list_despite_fresh_cache(my_predbat):
    """
    Test run() always re-fetches the device list on first start, even when the cached data
    is still fresh, so a new inverter or changed serial number is picked up. Device detail
    and all other age-gated categories are skipped while the cache is fresh and the settings
    cache version is current.
    """
    print("  - test_run_first_refreshes_device_list_despite_fresh_cache")

    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.device_settings_version = FOX_SETTINGS_CACHE_VERSION

    # Mark every cache category as freshly updated
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    result = run_async(fox.run(0, first=True))

    assert result is True
    # Device list must always refresh on first start regardless of cache age
    assert "get_device_list" in fox.method_calls
    # Age-based categories with fresh data and a current settings cache version should NOT be
    # re-fetched on first start
    assert "get_device_detail:TEST123" not in fox.method_calls
    assert "get_real_time_data:TEST123" not in fox.method_calls
    assert "get_device_settings:TEST123" not in fox.method_calls

    return False


def test_run_new_device_invalidates_detail_cache(my_predbat):
    """
    Test that when the device list changes (new inverter added), the device_detail cache is
    invalidated so the new device's detail is fetched immediately rather than waiting 24 hours.
    """
    print("  - test_run_new_device_invalidates_detail_cache")

    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    # Start with one device and a fully fresh cache
    fox.device_list = [{"deviceSN": "TEST123"}]
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    # Simulate get_device_list returning a second, new device
    async def get_device_list_with_new_device():
        fox.method_calls.append("get_device_list")
        fox.device_list = [{"deviceSN": "TEST123"}, {"deviceSN": "NEW456"}]
        return fox.device_list

    fox.get_device_list = get_device_list_with_new_device

    result = run_async(fox.run(0, first=True))

    assert result is True
    assert "get_device_list" in fox.method_calls
    # All per-device caches must be re-fetched for both old and new devices
    assert "get_device_detail:TEST123" in fox.method_calls
    assert "get_device_detail:NEW456" in fox.method_calls
    assert "get_device_settings:TEST123" in fox.method_calls
    assert "get_device_settings:NEW456" in fox.method_calls
    assert "get_real_time_data:TEST123" in fox.method_calls
    assert "get_real_time_data:NEW456" in fox.method_calls

    return False


def test_run_unchanged_device_list_preserves_cache(my_predbat):
    """
    Test that when the device list is re-fetched but the set of serial numbers is unchanged,
    per-device caches are not invalidated and no redundant API calls are made.
    """
    print("  - test_run_unchanged_device_list_preserves_cache")

    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.device_settings_version = FOX_SETTINGS_CACHE_VERSION
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now

    # get_device_list returns the same device SN as before
    async def get_device_list_same():
        fox.method_calls.append("get_device_list")
        fox.device_list = [{"deviceSN": "TEST123"}]
        return fox.device_list

    fox.get_device_list = get_device_list_same

    result = run_async(fox.run(0, first=True))

    assert result is True
    assert "get_device_list" in fox.method_calls
    # Cache is still fresh and device set unchanged — no per-device fetches should happen
    assert "get_device_detail:TEST123" not in fox.method_calls
    assert "get_device_settings:TEST123" not in fox.method_calls
    assert "get_real_time_data:TEST123" not in fox.method_calls

    return False


def test_run_with_automatic_config(my_predbat):
    """
    Test run() with automatic=True calls automatic_config
    """
    print("  - test_run_with_automatic_config")

    fox = MockFoxAPIWithRunTracking()
    fox.automatic = True
    fox.device_list = [{"deviceSN": "TEST123"}]

    result = run_async(fox.run(0, first=True))

    assert result is True
    assert fox.automatic_config_called is True
    assert "automatic_config" in fox.method_calls

    return False


def test_run_without_automatic_config(my_predbat):
    """
    Test run() with automatic=False does not call automatic_config
    """
    print("  - test_run_without_automatic_config")

    fox = MockFoxAPIWithRunTracking()
    fox.automatic = False
    fox.device_list = [{"deviceSN": "TEST123"}]

    result = run_async(fox.run(0, first=True))

    assert result is True
    assert fox.automatic_config_called is False
    assert "automatic_config" not in fox.method_calls

    return False


def test_run_midnight_reset(my_predbat):
    """
    Test run() resets daily counters when midnight boundary is crossed
    """
    print("  - test_run_midnight_reset")

    from datetime import datetime, timedelta, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]

    saved_now_utc = my_predbat.now_utc
    saved_midnight_utc = my_predbat.midnight_utc

    # First run - initialise counters on day 1. now_utc has to move with midnight_utc:
    # ComponentBase.midnight_utc derives today's midnight from now_utc (GH#4804), so setting
    # midnight_utc alone no longer changes what the component sees.
    day1_midnight = datetime(2025, 12, 22, 0, 0, 0, tzinfo=timezone.utc)
    my_predbat.now_utc = day1_midnight + timedelta(hours=12)
    my_predbat.midnight_utc = day1_midnight
    fox.base.now_utc = day1_midnight + timedelta(hours=12)
    fox.base.midnight_utc = day1_midnight

    # Simulate some requests on day 1
    fox.requests_today = 45
    fox.rate_limit_errors_today = 3

    result = run_async(fox.run(0, first=True))
    assert result is True

    # Verify counters are initialised on first run
    initial_start_time = fox.start_time_today
    assert fox.last_midnight_utc == day1_midnight
    assert fox.requests_today == 45  # Unchanged from initial value
    assert fox.rate_limit_errors_today == 3  # Unchanged from initial value

    # Second run - same day, counters should NOT be reset
    result = run_async(fox.run(0, first=False))
    assert result is True
    assert fox.requests_today == 45  # Still unchanged
    assert fox.rate_limit_errors_today == 3  # Still unchanged
    assert fox.last_midnight_utc == day1_midnight

    # Third run - simulate midnight crossing to day 2
    day2_midnight = datetime(2025, 12, 23, 0, 0, 0, tzinfo=timezone.utc)
    my_predbat.now_utc = day2_midnight + timedelta(minutes=5)
    my_predbat.midnight_utc = day2_midnight
    fox.base.now_utc = day2_midnight + timedelta(minutes=5)
    fox.base.midnight_utc = day2_midnight

    result = run_async(fox.run(0, first=False))
    assert result is True

    # Verify counters are reset after midnight
    assert fox.requests_today == 0, f"Expected requests_today to be reset to 0, got {fox.requests_today}"
    assert fox.rate_limit_errors_today == 0, f"Expected rate_limit_errors_today to be reset to 0, got {fox.rate_limit_errors_today}"
    assert fox.last_midnight_utc == day2_midnight, "Expected last_midnight_utc to be updated to day 2"
    assert fox.start_time_today > initial_start_time, "Expected start_time_today to be reset to current time"

    my_predbat.now_utc = saved_now_utc
    my_predbat.midnight_utc = saved_midnight_utc

    return False


# ============================================================================
# Event Handler Tests
# ============================================================================


def test_apply_service_to_toggle_turn_on(my_predbat):
    """
    Test apply_service_to_toggle with turn_on service
    """
    print("  - test_apply_service_to_toggle_turn_on")

    fox = MockFoxAPIWithRequests()

    result = fox.apply_service_to_toggle(False, "turn_on")
    assert result is True

    result = fox.apply_service_to_toggle(True, "turn_on")
    assert result is True

    return False


def test_apply_service_to_toggle_turn_off(my_predbat):
    """
    Test apply_service_to_toggle with turn_off service
    """
    print("  - test_apply_service_to_toggle_turn_off")

    fox = MockFoxAPIWithRequests()

    result = fox.apply_service_to_toggle(True, "turn_off")
    assert result is False

    result = fox.apply_service_to_toggle(False, "turn_off")
    assert result is False

    return False


def test_apply_service_to_toggle_toggle(my_predbat):
    """
    Test apply_service_to_toggle with toggle service
    """
    print("  - test_apply_service_to_toggle_toggle")

    fox = MockFoxAPIWithRequests()

    result = fox.apply_service_to_toggle(False, "toggle")
    assert result is True

    result = fox.apply_service_to_toggle(True, "toggle")
    assert result is False

    return False


def test_time_string_to_hour_minute_valid(my_predbat):
    """
    Test time_string_to_hour_minute with valid time string
    """
    print("  - test_time_string_to_hour_minute_valid")

    fox = MockFoxAPIWithRequests()

    hour, minute = fox.time_string_to_hour_minute("14:30:00", 0, 0)
    assert hour == 14
    assert minute == 30

    hour, minute = fox.time_string_to_hour_minute("00:00:00", 5, 15)
    assert hour == 0
    assert minute == 0

    hour, minute = fox.time_string_to_hour_minute("23:59:00", 0, 0)
    assert hour == 23
    assert minute == 59

    return False


def test_time_string_to_hour_minute_invalid_format(my_predbat):
    """
    Test time_string_to_hour_minute with invalid format returns original values
    """
    print("  - test_time_string_to_hour_minute_invalid_format")

    fox = MockFoxAPIWithRequests()

    # Missing colon
    hour, minute = fox.time_string_to_hour_minute("1430", 5, 15)
    assert hour == 5
    assert minute == 15

    # Empty string
    hour, minute = fox.time_string_to_hour_minute("", 5, 15)
    assert hour == 5
    assert minute == 15

    return False


def test_time_string_to_hour_minute_invalid_values(my_predbat):
    """
    Test time_string_to_hour_minute with out-of-range values returns originals
    """
    print("  - test_time_string_to_hour_minute_invalid_values")

    fox = MockFoxAPIWithRequests()

    # Hour out of range
    hour, minute = fox.time_string_to_hour_minute("25:30:00", 5, 15)
    assert hour == 5
    assert minute == 30  # minute is still valid

    # Minute out of range
    hour, minute = fox.time_string_to_hour_minute("14:65:00", 5, 15)
    assert hour == 14  # hour is still valid
    assert minute == 15

    # Negative values (non-numeric will trigger ValueError)
    hour, minute = fox.time_string_to_hour_minute("ab:cd:00", 5, 15)
    assert hour == 5
    assert minute == 15

    return False


def test_write_setting_from_event_number(my_predbat):
    """
    Test write_setting_from_event for number entity type
    """
    print("  - test_write_setting_from_event_number")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"MinSoc": {"value": 10, "precision": 1}}
    fox.set_mock_response("/op/v0/device/setting/set", {})

    run_async(fox.write_setting_from_event("number.predbat_fox_test123456_setting_minsoc", "20", is_number=True))

    # Verify setting was updated
    assert fox.device_settings[deviceSN]["MinSoc"]["value"] == 20

    return False


def test_write_setting_from_event_select(my_predbat):
    """
    Test write_setting_from_event for select entity type
    """
    print("  - test_write_setting_from_event_select")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"WorkMode": {"value": "SelfUse", "enumList": ["SelfUse", "ForceCharge"]}}
    fox.set_mock_response("/op/v0/device/setting/set", {})

    run_async(fox.write_setting_from_event("select.predbat_fox_test123456_setting_workmode", "ForceCharge", is_number=False))

    # Verify setting was updated
    assert fox.device_settings[deviceSN]["WorkMode"]["value"] == "ForceCharge"

    return False


def test_write_battery_schedule_event_reserve(my_predbat):
    """
    Test write_battery_schedule_event for reserve changes
    """
    print("  - test_write_battery_schedule_event_reserve")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_reserve", "25"))

    # Verify reserve was updated
    assert fox.local_schedule[deviceSN]["reserve"] == 25

    return False


def test_write_battery_schedule_event_charge_enable(my_predbat):
    """
    Test write_battery_schedule_event for charge enable toggle
    """
    print("  - test_write_battery_schedule_event_charge_enable")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"enable": 0}}

    run_async(fox.write_battery_schedule_event("switch.predbat_fox_test123456_battery_schedule_charge_enable", "turn_on"))

    # Verify charge enable was toggled on
    assert fox.local_schedule[deviceSN]["charge"]["enable"] == 1

    return False


def test_write_battery_schedule_event_time_change(my_predbat):
    """
    Test write_battery_schedule_event for start/end time changes
    """
    print("  - test_write_battery_schedule_event_time_change")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"start_time": "00:00:00", "end_time": "00:00:00"}}

    run_async(fox.write_battery_schedule_event("select.predbat_fox_test123456_battery_schedule_charge_start_time", "02:30:00"))

    # Verify time was updated
    assert fox.local_schedule[deviceSN]["charge"]["start_time"] == "02:30:00"

    return False


def test_write_battery_schedule_event_soc_change(my_predbat):
    """
    Test write_battery_schedule_event for SOC changes
    """
    print("  - test_write_battery_schedule_event_soc_change")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "discharge": {"soc": 10}}

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_discharge_soc", "20"))

    # Verify SOC was updated
    assert fox.local_schedule[deviceSN]["discharge"]["soc"] == 20

    return False


def test_write_battery_schedule_event_power_change(my_predbat):
    """
    Test write_battery_schedule_event for power changes
    """
    print("  - test_write_battery_schedule_event_power_change")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "discharge": {"power": 8000}}

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_discharge_power", "5000"))

    # Verify power was updated
    assert fox.local_schedule[deviceSN]["discharge"]["power"] == 5000

    return False


def test_write_battery_schedule_event_unknown_serial(my_predbat):
    """
    Test write_battery_schedule_event with unknown serial number (not in device_detail)
    """
    print("  - test_write_battery_schedule_event_unknown_serial")

    fox = MockFoxAPIWithRequests()

    # device_detail is empty by default (no known devices)

    # Try to write with unknown serial
    run_async(fox.write_battery_schedule_event("number.predbat_fox_unknown123_battery_schedule_reserve", "20"))

    # Should log warning and return early, local_schedule should remain empty
    assert "unknown123" not in fox.local_schedule

    return False


def test_write_battery_schedule_event_reserve_invalid_value(my_predbat):
    """
    Test write_battery_schedule_event for reserve with invalid (non-numeric) value
    """
    print("  - test_write_battery_schedule_event_reserve_invalid_value")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 15
    fox.local_schedule[deviceSN] = {"reserve": 20}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    # Try to set reserve to invalid value
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_reserve", "invalid"))

    # Should fall back to fdsoc_min (15)
    assert fox.local_schedule[deviceSN]["reserve"] == 15

    return False


def test_write_battery_schedule_event_unknown_direction(my_predbat):
    """
    Test write_battery_schedule_event with entity that has no charge/discharge direction
    """
    print("  - test_write_battery_schedule_event_unknown_direction")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10}

    # Entity ID without _charge_ or _discharge_ in it (not reserve either)
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_unknown_attribute", "20"))

    # Should log warning and return early without updating
    # local_schedule should only have reserve
    assert "charge" not in fox.local_schedule[deviceSN]
    assert "discharge" not in fox.local_schedule[deviceSN]

    return False


def test_write_battery_schedule_event_initialize_direction_dict(my_predbat):
    """
    Test write_battery_schedule_event initializes direction dict when missing
    """
    print("  - test_write_battery_schedule_event_initialize_direction_dict")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    # local_schedule exists but no charge/discharge dict
    fox.local_schedule[deviceSN] = {"reserve": 10}

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_soc", "90"))

    # Should initialize charge dict and set SOC
    assert "charge" in fox.local_schedule[deviceSN]
    assert fox.local_schedule[deviceSN]["charge"]["soc"] == 90

    return False


def test_write_battery_schedule_event_soc_invalid_value(my_predbat):
    """
    Test write_battery_schedule_event for SOC with invalid (non-numeric) value
    """
    print("  - test_write_battery_schedule_event_soc_invalid_value")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"soc": 80}, "discharge": {"soc": 20}}

    # Test charge with invalid value - should default to 100
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_soc", "invalid"))
    assert fox.local_schedule[deviceSN]["charge"]["soc"] == 100

    # Test discharge with invalid value - should default to fdsoc_min (10)
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_discharge_soc", "invalid"))
    assert fox.local_schedule[deviceSN]["discharge"]["soc"] == 10

    return False


def test_write_battery_schedule_event_power_invalid_value(my_predbat):
    """
    Test write_battery_schedule_event for power with invalid (non-numeric) value
    """
    print("  - test_write_battery_schedule_event_power_invalid_value")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"power": 5000}}

    # Try to set power to invalid value - should default to fdpwr_max (8000)
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_power", "invalid"))
    assert fox.local_schedule[deviceSN]["charge"]["power"] == 8000

    return False


def test_write_battery_schedule_event_start_time_invalid(my_predbat):
    """
    Test write_battery_schedule_event for start_time with invalid value
    """
    print("  - test_write_battery_schedule_event_start_time_invalid")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"start_time": "02:30:00"}}

    # Try to set start_time to invalid value - should default to "00:00:00"
    run_async(fox.write_battery_schedule_event("select.predbat_fox_test123456_battery_schedule_charge_start_time", "99:99:99"))
    assert fox.local_schedule[deviceSN]["charge"]["start_time"] == "00:00:00"

    return False


def test_write_battery_schedule_event_end_time_invalid(my_predbat):
    """
    Test write_battery_schedule_event for end_time with invalid value
    """
    print("  - test_write_battery_schedule_event_end_time_invalid")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "discharge": {"end_time": "19:00:00"}}

    # Try to set end_time to invalid value - should default to "00:00:00"
    run_async(fox.write_battery_schedule_event("select.predbat_fox_test123456_battery_schedule_discharge_end_time", "invalid_time"))
    assert fox.local_schedule[deviceSN]["discharge"]["end_time"] == "00:00:00"

    return False


def test_write_battery_schedule_event_write_trigger(my_predbat):
    """
    Test write_battery_schedule_event with _write trigger calls apply_battery_schedule
    """
    print("  - test_write_battery_schedule_event_write_trigger")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 10,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    # Trigger write
    run_async(fox.write_battery_schedule_event("switch.predbat_fox_test123456_battery_schedule_charge_write", "turn_on"))

    # Verify set_scheduler was called (meaning apply_battery_schedule ran)
    assert len(fox.set_scheduler_calls) > 0

    # Verify the schedule values passed to set_scheduler are correct
    groups = fox.set_scheduler_calls[0]["groups"]
    charge_found = False
    for group in groups:
        if group.get("workMode") == "ForceCharge":
            charge_found = True
            assert group["startHour"] == 2, f"Expected startHour=2, got {group['startHour']}"
            assert group["startMinute"] == 30, f"Expected startMinute=30, got {group['startMinute']}"
            assert group["endHour"] == 5, f"Expected endHour=5, got {group['endHour']}"
            assert group["endMinute"] == 29, f"Expected endMinute=29 (end time adjusted by 1 min), got {group['endMinute']}"
            assert group["maxSoc"] == 100, f"Expected maxSoc=100, got {group['maxSoc']}"
            assert group["fdPwr"] == 8000, f"Expected fdPwr=8000, got {group['fdPwr']}"
            assert group["minSocOnGrid"] == 100, f"Expected minSocOnGrid=100 (same as maxSoc), got {group['minSocOnGrid']}"
    assert charge_found, "ForceCharge group not found in schedule"

    return False


def test_write_battery_schedule_event_unknown_attribute(my_predbat):
    """
    Test write_battery_schedule_event with unknown attribute (not soc, power, time, enable, write)
    """
    print("  - test_write_battery_schedule_event_unknown_attribute")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {}}

    # Try with unknown attribute
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_unknown_attr", "20"))

    # Should log warning and return early - charge dict should still be empty
    assert len(fox.local_schedule[deviceSN]["charge"]) == 0

    return False


def test_write_battery_schedule_event_initialize_local_schedule(my_predbat):
    """
    Test write_battery_schedule_event initializes local_schedule[serial] when missing
    """
    print("  - test_write_battery_schedule_event_initialize_local_schedule")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 15
    # local_schedule doesn't have deviceSN key
    fox.local_schedule = {}
    fox.device_scheduler[deviceSN] = {"enable": False, "groups": []}

    # Write reserve - should initialise local_schedule[deviceSN]
    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_reserve", "20"))

    # Should initialise the dict and set reserve
    assert deviceSN in fox.local_schedule
    assert fox.local_schedule[deviceSN]["reserve"] == 20

    return False


def test_select_event_setting(my_predbat):
    """
    Test select_event routes to write_setting_from_event for setting entities
    """
    print("  - test_select_event_setting")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"WorkMode": {"value": "SelfUse", "enumList": ["SelfUse", "ForceCharge"]}}
    fox.set_mock_response("/op/v0/device/setting/set", {})

    run_async(fox.select_event("select.predbat_fox_test123456_setting_workmode", "ForceCharge"))

    # Verify setting was updated
    assert fox.device_settings[deviceSN]["WorkMode"]["value"] == "ForceCharge"

    return False


def test_select_event_battery_schedule(my_predbat):
    """
    Test select_event routes to write_battery_schedule_event for schedule entities
    """
    print("  - test_select_event_battery_schedule")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"start_time": "00:00:00"}}

    run_async(fox.select_event("select.predbat_fox_test123456_battery_schedule_charge_start_time", "02:30:00"))

    # Verify time was updated
    assert fox.local_schedule[deviceSN]["charge"]["start_time"] == "02:30:00"

    return False


def test_number_event_setting(my_predbat):
    """
    Test number_event routes to write_setting_from_event with is_number=True
    """
    print("  - test_number_event_setting")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device settings
    fox.device_settings[deviceSN] = {"MinSoc": {"value": 10, "precision": 1}}
    fox.set_mock_response("/op/v0/device/setting/set", {})

    run_async(fox.number_event("number.predbat_fox_test123456_setting_minsoc", "20"))

    # Verify setting was updated (with int conversion due to precision=1)
    assert fox.device_settings[deviceSN]["MinSoc"]["value"] == 20

    return False


def test_number_event_battery_schedule(my_predbat):
    """
    Test number_event routes to write_battery_schedule_event for schedule entities
    """
    print("  - test_number_event_battery_schedule")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"soc": 80}}

    run_async(fox.number_event("number.predbat_fox_test123456_battery_schedule_charge_soc", "100"))

    # Verify SOC was updated
    assert fox.local_schedule[deviceSN]["charge"]["soc"] == 100

    return False


def test_switch_event_battery_schedule(my_predbat):
    """
    Test switch_event routes to write_battery_schedule_event for schedule switches
    """
    print("  - test_switch_event_battery_schedule")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "charge": {"enable": 0}}

    run_async(fox.switch_event("switch.predbat_fox_test123456_battery_schedule_charge_enable", "turn_on"))

    # Verify enable was toggled on
    assert fox.local_schedule[deviceSN]["charge"]["enable"] == 1

    return False


def test_switch_event_toggle(my_predbat):
    """
    Test switch_event with toggle service
    """
    print("  - test_switch_event_toggle")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {"reserve": 10, "discharge": {"enable": 1}}

    run_async(fox.switch_event("switch.predbat_fox_test123456_battery_schedule_discharge_enable", "turn_off"))

    # Verify enable was toggled off
    assert fox.local_schedule[deviceSN]["discharge"]["enable"] == 0

    return False


# ============================================================================
# publish_data Tests
# ============================================================================


def test_publish_data_device_info(my_predbat):
    """
    Test publish_data creates device info entities correctly
    """
    print("  - test_publish_data_device_info")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {
        "hasPV": True,
        "hasBattery": True,
        "capacity": 8,
        "function": {"scheduler": True},
        "deviceType": "KH8",
        "stationName": "Test Home",
        "batteryList": [{"capacity": 10360}],
    }
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    # Verify device info entity was created
    info_entity = f"sensor.predbat_fox_{deviceSN.lower()}_info"
    assert info_entity in fox.dashboard_items
    assert fox.dashboard_items[info_entity]["state"] == "Test Home"
    assert fox.dashboard_items[info_entity]["attributes"]["hasBattery"] is True
    assert fox.dashboard_items[info_entity]["attributes"]["hasScheduler"] is True

    # Verify capacity entities
    inverter_capacity_entity = f"sensor.predbat_fox_{deviceSN.lower()}_inverter_capacity"
    assert inverter_capacity_entity in fox.dashboard_items
    assert fox.dashboard_items[inverter_capacity_entity]["state"] == 8000  # 8 * 1000

    battery_capacity_entity = f"sensor.predbat_fox_{deviceSN.lower()}_battery_capacity"
    assert battery_capacity_entity in fox.dashboard_items
    assert fox.dashboard_items[battery_capacity_entity]["state"] == 10.36  # 10360 / 1000

    return False


def test_publish_data_device_info_half_kw_capacity(my_predbat):
    """
    Test publish_data corrects a half-kW model's truncated capacity.

    Fox reports the device/detail 'capacity' field as an integer, so a 10.5kW KH10.5
    inverter reports capacity=10. A deviceType carrying the decimal rating restores the
    fraction, so the reported watts end in 500 rather than 000.
    """
    print("  - test_publish_data_device_info_half_kw_capacity")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {
        "hasPV": True,
        "hasBattery": True,
        "capacity": 10,
        "function": {"scheduler": True},
        "deviceType": "KH10.5",
        "stationName": "Test Home",
        "batteryList": [{"capacity": 10360}],
    }
    fox.fdpwr_max[deviceSN] = 10500
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    info_entity = f"sensor.predbat_fox_{deviceSN.lower()}_info"
    assert fox.dashboard_items[info_entity]["attributes"]["inverterCapacity"] == 10500

    inverter_capacity_entity = f"sensor.predbat_fox_{deviceSN.lower()}_inverter_capacity"
    assert fox.dashboard_items[inverter_capacity_entity]["state"] == 10500

    return False


def test_publish_data_battery_capacity_duplicate_serials(my_predbat):
    """
    Test publish_data does not multiply one pack reported as several bmu entries (GH#4919).

    An AIO ESS with one 10.24 kWh pack reports four bmu entries, each claiming 10240 Wh and all
    carrying the same batterySN; summing them published 40.96 kWh as soc_max. A repeated serial
    must use batteryDesignCapacity when Fox provides it (as a number or a string), otherwise count
    each serial once. Lists without a repeated serial must still be summed as before.
    """
    print("  - test_publish_data_battery_capacity_duplicate_serials")

    deviceSN = "BATT001"
    entity = f"sensor.predbat_fox_{deviceSN.lower()}_battery_capacity"
    info_entity = f"sensor.predbat_fox_{deviceSN.lower()}_info"
    distinct_packs = [{"batterySN": "PACK000{}".format(index), "type": "bmu", "capacity": 10240} for index in range(4)]
    cases = [
        ("AIO, design capacity as string", FOX_AIO_BATTERY_LIST, "10.24", 10.24),
        ("AIO, design capacity as number", FOX_AIO_BATTERY_LIST, 10.24, 10.24),
        ("AIO, no design capacity", FOX_AIO_BATTERY_LIST, None, 10.24),
        ("AIO, unusable design capacity", FOX_AIO_BATTERY_LIST, "unknown", 10.24),
        ("single pack with bcu/ivu sharing serial", FOX_SINGLE_PACK_BATTERY_LIST, None, 10.36),
        ("four distinct packs ignore design capacity", distinct_packs, 10.24, 40.96),
        ("entries without serial still summed", [{"capacity": 5120}, {"capacity": 5120}], None, 10.24),
    ]
    for name, battery_list, design_capacity, expected_kwh in cases:
        fox = MockFoxAPIWithRequests()
        fox.device_list = [{"deviceSN": deviceSN}]
        detail = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}, "deviceType": "AIO-H3", "stationName": "Test Home", "batteryList": [dict(entry) for entry in battery_list]}
        if design_capacity is not None:
            detail["batteryDesignCapacity"] = design_capacity
        fox.device_detail[deviceSN] = detail
        fox.fdpwr_max[deviceSN] = 8000
        fox.fdsoc_min[deviceSN] = 10
        fox.device_values[deviceSN] = {}
        fox.device_settings[deviceSN] = {}
        fox.local_schedule[deviceSN] = {}

        run_async(fox.publish_data())

        state = fox.dashboard_items[entity]["state"]
        if abs(state - expected_kwh) > 0.001:
            print("ERROR: {}: battery capacity {} kWh, expected {} kWh".format(name, state, expected_kwh))
            return True
        battery_capacity_attr = fox.dashboard_items[info_entity]["attributes"]["batteryCapacity"]
        if abs(battery_capacity_attr - expected_kwh * 1000) > 1:
            print("ERROR: {}: info batteryCapacity {} Wh, expected {} Wh".format(name, battery_capacity_attr, expected_kwh * 1000))
            return True

    return False


def test_publish_data_battery_soh(my_predbat):
    """
    Test publish_data creates battery_soh sensor with correct value and attributes
    """
    print("  - test_publish_data_battery_soh")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}, "deviceType": "KH8", "stationName": "Test Home", "batteryList": [{"capacity": 10360}]}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {"SOH": {"value": 95.0, "name": "SOH", "unit": "%"}}
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    soh_entity = f"sensor.predbat_fox_{deviceSN.lower()}_battery_soh"
    assert soh_entity in fox.dashboard_items, f"battery_soh entity not found in {list(fox.dashboard_items.keys())}"
    assert fox.dashboard_items[soh_entity]["state"] == 0.95, f"Expected 0.95, got {fox.dashboard_items[soh_entity]['state']}"
    assert fox.dashboard_items[soh_entity]["attributes"]["unit_of_measurement"] == "*"
    assert "device_class" not in fox.dashboard_items[soh_entity]["attributes"]
    assert fox.dashboard_items[soh_entity]["attributes"]["state_class"] == "measurement"
    assert fox.dashboard_items[soh_entity]["attributes"]["icon"] == "mdi:battery-heart"

    # Test with SOH not yet available (no real-time data fetched)
    fox2 = MockFoxAPIWithRequests()
    fox2.device_list = [{"deviceSN": deviceSN}]
    fox2.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test Home", "batteryList": []}
    fox2.fdpwr_max[deviceSN] = 8000
    fox2.fdsoc_min[deviceSN] = 10
    fox2.device_values[deviceSN] = {}  # No SOH data yet
    fox2.device_settings[deviceSN] = {}
    fox2.local_schedule[deviceSN] = {}

    run_async(fox2.publish_data())

    soh_entity2 = f"sensor.predbat_fox_{deviceSN.lower()}_battery_soh"
    assert soh_entity2 in fox2.dashboard_items
    assert fox2.dashboard_items[soh_entity2]["state"] == 1.0

    return False


def test_publish_data_device_values(my_predbat):
    """
    Test publish_data creates value entities correctly
    """
    print("  - test_publish_data_device_values")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {
        "pvPower": {"value": 3.5, "name": "PV Power", "unit": "kW"},
        "SoC": {"value": 75.0, "name": "SoC", "unit": "%"},
        "generation": {"value": 1000.5, "name": "Generation", "unit": "kWh"},
    }
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    # Verify value entities were created
    pv_entity = f"sensor.predbat_fox_{deviceSN.lower()}_pvpower"
    assert pv_entity in fox.dashboard_items
    assert fox.dashboard_items[pv_entity]["state"] == 3.5
    assert fox.dashboard_items[pv_entity]["attributes"]["unit_of_measurement"] == "kW"

    soc_entity = f"sensor.predbat_fox_{deviceSN.lower()}_soc"
    assert soc_entity in fox.dashboard_items
    assert fox.dashboard_items[soc_entity]["state"] == 75.0

    # Verify energy entity has correct device_class and state_class
    gen_entity = f"sensor.predbat_fox_{deviceSN.lower()}_generation"
    assert gen_entity in fox.dashboard_items
    assert fox.dashboard_items[gen_entity]["attributes"]["device_class"] == "energy"
    assert fox.dashboard_items[gen_entity]["attributes"]["state_class"] == "total"

    return False


def test_publish_data_device_values_dual_soc(my_predbat):
    """
    Test publish_data creates value entities correctly
    """
    print("  - test_publish_data_device_values_dual_soc")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {
        "pvPower": {"value": 3.5, "name": "PV Power", "unit": "kW"},
        "SoC": {"value": 0.0, "name": "SoC", "unit": "%"},
        "SoC_1": {"value": 50.0, "name": "SoC", "unit": "%"},
        "SoC_2": {"value": 75.0, "name": "SoC", "unit": "%"},
        "generation": {"value": 1000.5, "name": "Generation", "unit": "kWh"},
    }
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    # Verify value entities were created
    pv_entity = f"sensor.predbat_fox_{deviceSN.lower()}_pvpower"
    assert pv_entity in fox.dashboard_items
    assert fox.dashboard_items[pv_entity]["state"] == 3.5
    assert fox.dashboard_items[pv_entity]["attributes"]["unit_of_measurement"] == "kW"

    soc_entity = f"sensor.predbat_fox_{deviceSN.lower()}_soc"
    assert soc_entity in fox.dashboard_items
    assert fox.dashboard_items[soc_entity]["state"] == 62, f"Expected 62 but got {fox.dashboard_items[soc_entity]['state']}"  # Zero DPs

    # Verify energy entity has correct device_class and state_class
    gen_entity = f"sensor.predbat_fox_{deviceSN.lower()}_generation"
    assert gen_entity in fox.dashboard_items
    assert fox.dashboard_items[gen_entity]["attributes"]["device_class"] == "energy"
    assert fox.dashboard_items[gen_entity]["attributes"]["state_class"] == "total"

    return False


def test_publish_data_production_today_and_month_rounded(my_predbat):
    """
    Test publish_data rounds the '_today' and '_month' production sensors to 2dp.

    Fox's daily history values carry floating-point summation artifacts (e.g.
    33.30000000000109), which without rounding leak through to the today total
    directly and compound further when summed for the month total.
    """
    print("  - test_publish_data_production_today_and_month_rounded")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.device_settings[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    # Every day carries the same artifact-laden value so the assertion doesn't depend on today's date
    daily_value = 33.30000000000109
    fox.device_production_month[deviceSN] = [{"unit": "kWh", "variable": "generation", "values": [daily_value] * 31}]

    run_async(fox.publish_data())

    today_entity = f"sensor.predbat_fox_{deviceSN.lower()}_generation_today"
    assert fox.dashboard_items[today_entity]["state"] == 33.3, f"Expected 33.3 but got {fox.dashboard_items[today_entity]['state']}"

    month_entity = f"sensor.predbat_fox_{deviceSN.lower()}_generation_month"
    assert fox.dashboard_items[month_entity]["state"] == round(31 * daily_value, 2), f"Got {fox.dashboard_items[month_entity]['state']}"

    return False


def test_publish_data_device_settings(my_predbat):
    """
    Test publish_data creates settings entities correctly
    """
    print("  - test_publish_data_device_settings")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.device_settings[deviceSN] = {
        "WorkMode": {"value": "SelfUse", "unit": "", "enumList": ["SelfUse", "ForceCharge", "ForceDischarge"]},
        "MinSoc": {"value": 10, "unit": "%", "range": {"min": 10, "max": 100}, "precision": 1},
    }
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    # Verify select entity for WorkMode
    workmode_entity = f"select.predbat_fox_{deviceSN.lower()}_setting_workmode"
    assert workmode_entity in fox.dashboard_items
    assert fox.dashboard_items[workmode_entity]["state"] == "SelfUse"
    assert "SelfUse" in fox.dashboard_items[workmode_entity]["attributes"]["options"]

    # Verify number entity for MinSoc
    minsoc_entity = f"number.predbat_fox_{deviceSN.lower()}_setting_minsoc"
    assert minsoc_entity in fox.dashboard_items
    assert fox.dashboard_items[minsoc_entity]["state"] == 10
    assert fox.dashboard_items[minsoc_entity]["attributes"]["min"] == 10
    assert fox.dashboard_items[minsoc_entity]["attributes"]["max"] == 100

    return False


def test_publish_data_workmode_default_publishes_as_select(my_predbat):
    """
    Regression guard: when WorkMode is unsupported (errno 42015/44096) its fallback default
    must still publish as a select entity, not a sensor. automatic_config wires inverter_mode
    to a hardcoded select.*_setting_workmode entity id - a sensor there would leave it
    unresolvable (get_arg returns None) and break force-export mode switching for Fox.
    """
    print("  - test_publish_data_workmode_default_publishes_as_select")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.device_values[deviceSN] = {}
    fox.local_schedule[deviceSN] = {}

    # Simulate WorkMode being reported unsupported by the device
    fox.mark_setting_unavailable(deviceSN, "WorkMode")

    run_async(fox.publish_data())

    workmode_entity = f"select.predbat_fox_{deviceSN.lower()}_setting_workmode"
    assert workmode_entity in fox.dashboard_items
    assert fox.dashboard_items[workmode_entity]["state"] == "SelfUse"
    assert fox.dashboard_items[workmode_entity]["attributes"]["options"] == OPTIONS_WORK_MODE

    # Must NOT have also published as a sensor
    assert f"sensor.predbat_fox_{deviceSN.lower()}_setting_workmode" not in fox.dashboard_items

    return False


def test_publish_data_no_battery_skips_settings(my_predbat):
    """
    Test publish_data skips settings entities for non-battery devices
    """
    print("  - test_publish_data_no_battery_skips_settings")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": False, "capacity": 0, "function": {}, "deviceType": "H3", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[deviceSN] = 0
    fox.fdsoc_min[deviceSN] = 0
    fox.device_values[deviceSN] = {}
    fox.device_settings[deviceSN] = {"WorkMode": {"value": "SelfUse", "unit": "", "enumList": ["SelfUse"]}}
    fox.local_schedule[deviceSN] = {}

    run_async(fox.publish_data())

    # Verify settings entity was NOT created (no battery)
    workmode_entity = f"select.predbat_fox_{deviceSN.lower()}_setting_workmode"
    assert workmode_entity not in fox.dashboard_items

    return False


# ============================================================================
# apply_battery_schedule Tests
# ============================================================================


class MockFoxAPIWithSchedulerTracking(MockFoxAPIWithRequests):
    """
    Mock FoxAPI class that tracks set_scheduler calls for testing apply_battery_schedule.
    """

    def __init__(self):
        super().__init__()
        self.set_scheduler_calls = []
        self.set_scheduler_enabled_calls = []

    async def set_scheduler(self, deviceSN, groups):
        self.set_scheduler_calls.append({"deviceSN": deviceSN, "groups": groups})

    async def set_scheduler_enabled(self, deviceSN, enabled):
        self.set_scheduler_enabled_calls.append({"deviceSN": deviceSN, "enabled": enabled})


def test_apply_battery_schedule_charge_only(my_predbat):
    """
    Test apply_battery_schedule with only charge window enabled
    """
    print("  - test_apply_battery_schedule_charge_only")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 90, "power": 8000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    # Verify set_scheduler was called
    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    # Should have charge window
    charge_found = False
    for group in groups:
        if group.get("workMode") == "ForceCharge":
            charge_found = True
            assert group["startHour"] == 2, f"Expected startHour=2, got {group['startHour']}"
            assert group["startMinute"] == 30, f"Expected startMinute=30, got {group['startMinute']}"
            # Fox Cloud charges towards fdSoc, so it must be the target rather than 100 (#3398)
            assert group["fdSoc"] == 90, f"Expected fdSoc=90, got {group['fdSoc']}"
            assert group["fdPwr"] == 8000, f"Expected fdPwr=8000, got {group['fdPwr']}"
            assert group["maxSoc"] == 90, f"Expected maxSoc=90, got {group['maxSoc']}"
            assert group["endHour"] == 5, f"Expected endHour=5, got {group['endHour']}"
            assert group["endMinute"] == 29, f"Expected endMinute=29, got {group['endMinute']}"
            assert group["minSocOnGrid"] == 90, f"Expected minSocOnGrid=90, got {group['minSocOnGrid']}"
    assert charge_found, "ForceCharge group not found in schedule"

    return False


def test_apply_battery_schedule_charge_target_below_reserve(my_predbat):
    """
    Test apply_battery_schedule raises a charge target below the reserve to the reserve in fdSoc as well as maxSoc
    """
    print("  - test_apply_battery_schedule_charge_target_below_reserve")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 20,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 12, "power": 6000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    assert len(fox.set_scheduler_calls) == 1
    charge_groups = [group for group in fox.set_scheduler_calls[0]["groups"] if group.get("workMode") == "ForceCharge"]
    assert len(charge_groups) == 1, f"Expected one ForceCharge group, got {charge_groups}"
    group = charge_groups[0]
    assert group["fdSoc"] == 20, f"Expected fdSoc=20, got {group['fdSoc']}"
    assert group["maxSoc"] == 20, f"Expected maxSoc=20, got {group['maxSoc']}"
    assert group["minSocOnGrid"] == 20, f"Expected minSocOnGrid=20, got {group['minSocOnGrid']}"
    assert group["fdPwr"] == 6000, f"Expected fdPwr=6000, got {group['fdPwr']}"

    return False


def test_apply_battery_schedule_discharge_only(my_predbat):
    """
    Test apply_battery_schedule with only discharge window enabled
    """
    print("  - test_apply_battery_schedule_discharge_only")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 12}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 1, "start_time": "16:00:00", "end_time": "19:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    # Verify set_scheduler was called
    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    # Should have discharge window
    discharge_found = False
    for group in groups:
        if group.get("workMode") == "ForceDischarge":
            discharge_found = True
            assert group["startHour"] == 16
            assert group["startMinute"] == 0
            assert group["endHour"] == 18
            assert group["endMinute"] == 59
            assert group["fdSoc"] == 15  # fdsoc_min is 10, reserve is 15, so fdSoc should be max(10,15)=15
            assert group["fdPwr"] == 5000
            assert group["maxSoc"] == 15, f"Expected maxSoc=15, got {group['maxSoc']}"
            assert group["minSocOnGrid"] == 15, f"Expected minSocOnGrid=15, got {group['minSocOnGrid']}"
    assert discharge_found

    return False


def test_apply_battery_schedule_maxsoc_floored_at_device_min(my_predbat):
    """
    Test apply_battery_schedule keeps maxSoc inside the device's own maxsoc range (#6543)

    EVO reports an fdsoc minimum of 5 but a maxsoc minimum of 10. With a 5% reserve the
    ForceDischarge group used to carry maxSoc 5 (and a ForceCharge group with a 5% target
    the same), which Fox accepts with errno 0 but the device then drops the whole schedule.
    fdSoc and minSocOnGrid have their own range and must still carry the 5% reserve.
    """
    print("  - test_apply_battery_schedule_maxsoc_floored_at_device_min")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "EVO1234567"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.fdpwr_max[deviceSN] = 5000
    fox.fdsoc_min[deviceSN] = 5
    fox.maxsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 5,
        "charge": {"enable": 1, "start_time": "02:00:00", "end_time": "03:00:00", "soc": 5, "power": 5000},
        "discharge": {"enable": 1, "start_time": "04:55:00", "end_time": "05:00:00", "soc": 5, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    for group in groups:
        assert group["maxSoc"] >= 10, f"maxSoc below the device's maxsoc minimum of 10 in {group}"

    discharge_groups = [group for group in groups if group.get("workMode") == "ForceDischarge"]
    assert len(discharge_groups) == 1, f"Expected one ForceDischarge group, got {discharge_groups}"
    group = discharge_groups[0]
    assert group["maxSoc"] == 10, f"Expected maxSoc=10, got {group['maxSoc']}"
    assert group["fdSoc"] == 5, f"Expected fdSoc=5 (fdsoc minimum is 5), got {group['fdSoc']}"
    assert group["minSocOnGrid"] == 5, f"Expected minSocOnGrid=5, got {group['minSocOnGrid']}"

    charge_groups = [group for group in groups if group.get("workMode") == "ForceCharge"]
    assert len(charge_groups) == 1, f"Expected one ForceCharge group, got {charge_groups}"
    group = charge_groups[0]
    assert group["maxSoc"] == 10, f"Expected maxSoc=10, got {group['maxSoc']}"
    assert group["fdSoc"] == 5, f"Expected fdSoc=5, got {group['fdSoc']}"
    assert group["minSocOnGrid"] == 5, f"Expected minSocOnGrid=5, got {group['minSocOnGrid']}"

    return False


def test_scheduler_state_keeps_maxsoc_min(my_predbat):
    """
    Test the cached scheduler state carries maxsoc_min, so a restart restores it with fdsoc_min (#6543)
    """
    print("  - test_scheduler_state_keeps_maxsoc_min")

    fox = MockFoxAPIWithRequests()
    deviceSN = "EVO1234567"
    fox.fdsoc_min[deviceSN] = 5
    fox.maxsoc_min[deviceSN] = 10
    state = fox._scheduler_state()
    assert state["maxsoc_min"] == {deviceSN: 10}, f"Expected maxsoc_min in scheduler state, got {state}"

    restarted = MockFoxAPIWithRequests()

    class _Components:
        """Report a storage component so load_cached_data does not return early."""

        def get_component(self, name):
            """Return a stand-in storage component."""
            return object()

    restarted.base.components = _Components()

    async def _load_cache(key):
        """Return the saved scheduler state and nothing else."""
        return state if key == "scheduler_state" else None

    restarted._load_cache = _load_cache
    run_async(restarted.load_cached_data())
    assert restarted.fdsoc_min == {deviceSN: 5}
    assert restarted.maxsoc_min == {deviceSN: 10}, f"Expected maxsoc_min restored, got {restarted.maxsoc_min}"

    return False


def test_apply_battery_schedule_both_enabled(my_predbat):
    """
    Test apply_battery_schedule with both charge and discharge enabled
    """
    print("  - test_apply_battery_schedule_both_enabled")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 1, "start_time": "16:00:00", "end_time": "19:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    # Verify set_scheduler was called with both windows
    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    # Note: validate_schedule only keeps the first window, so we check that at least one is present
    assert len(groups) >= 1

    return False


def test_apply_battery_schedule_neither_enabled(my_predbat):
    """
    Test apply_battery_schedule with neither charge nor discharge enabled
    """
    print("  - test_apply_battery_schedule_neither_enabled")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    # Setup device
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    # Verify set_scheduler was called with SelfUse default schedule
    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    # Should have SelfUse mode for the whole day
    assert len(groups) == 1
    assert groups[0]["workMode"] == "SelfUse"
    assert groups[0]["startHour"] == 0
    assert groups[0]["endHour"] == 23
    assert groups[0]["endMinute"] == 59
    assert groups[0]["minSocOnGrid"] == 15, f"Expected minSocOnGrid=15, got {groups[0]['minSocOnGrid']}"
    assert groups[0]["maxSoc"] == 100

    return False


def test_apply_battery_schedule_freeze_export_feedin_baseline(my_predbat):
    """
    Test apply_battery_schedule writes a Feedin baseline when Predbat signals a freeze export

    FoxCloud declares has_timed_pause False and charge_discharge_with_rate False, so the only
    lever execute.py has left for a freeze export is adjust_charge_rate(0) - which lands on the
    per-window battery_schedule_charge_power. With no charge window active that zero used to mean
    nothing at all and the schedule came out byte-identical to plain demand, so surplus PV charged
    the battery instead of being exported (#5022/#5015). A zero charge power alongside a live
    discharge power is Predbat saying "do not charge the battery, exporting is still allowed",
    which on Fox is the Feedin work mode.
    """
    print("  - test_apply_battery_schedule_freeze_export_feedin_baseline")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 0},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]
    assert len(groups) == 1
    assert groups[0]["workMode"] == "Feedin", f"Expected workMode=Feedin, got {groups[0]['workMode']}"
    assert groups[0]["startHour"] == 0
    assert groups[0]["endHour"] == 23
    assert groups[0]["endMinute"] == 59
    # The freeze bars charging, not serving the house - the battery keeps its reserve headroom
    assert groups[0]["minSocOnGrid"] == 15, f"Expected minSocOnGrid=15, got {groups[0]['minSocOnGrid']}"
    assert groups[0]["maxSoc"] == 100

    return False


def test_apply_battery_schedule_demand_keeps_selfuse_baseline(my_predbat):
    """
    Test apply_battery_schedule leaves the baseline as SelfUse in plain demand

    execute.py resets the charge rate to battery_rate_max_charge whenever it is not holding the
    battery (resetCharge), so a non-zero charge power is the signal that this is ordinary demand
    and not a freeze. Without this the freeze inference would swallow every idle slot.
    """
    print("  - test_apply_battery_schedule_demand_keeps_selfuse_baseline")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    groups = fox.set_scheduler_calls[0]["groups"]
    assert groups[0]["workMode"] == "SelfUse", f"Expected workMode=SelfUse, got {groups[0]['workMode']}"

    return False


def test_apply_battery_schedule_zero_rates_keep_selfuse_baseline(my_predbat):
    """
    Test apply_battery_schedule does not read an all-zero rate pair as a freeze export

    A system whose battery rates were never derived - both power entities still at their published
    0, or battery_rate_max unmappable - would otherwise sit in a permanent Feedin freeze. All-zero
    is an absence of a plan rather than a plan, so demand is the right fallback (the same guard
    sunsynk.py and deye.py carry).
    """
    print("  - test_apply_battery_schedule_zero_rates_keep_selfuse_baseline")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 0},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 0},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    groups = fox.set_scheduler_calls[0]["groups"]
    assert groups[0]["workMode"] == "SelfUse", f"Expected workMode=SelfUse, got {groups[0]['workMode']}"

    return False


def test_apply_battery_schedule_freeze_export_gaps_around_future_charge(my_predbat):
    """
    Test a freeze export sets Feedin on the gap slots while a future charge window still charges

    execute.py can leave the next charge window enabled while a freeze export runs now, so the
    freeze has to reach the gap slots around it rather than only the all-day case.

    The charge group keeps whatever rate Predbat wrote, zero included: a zero charge rate inside
    an enabled window is also how multi-inverter balancing holds one inverter back during a shared
    charge (execute.py balance_inverters), so it must not be second-guessed here. The freeze's own
    zero self-corrects before the window arrives - execute.py's resetCharge restores the full rate,
    and that restore now re-applies the schedule (see the power-change event tests).
    """
    print("  - test_apply_battery_schedule_freeze_export_gaps_around_future_charge")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 90, "power": 0},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    groups = fox.set_scheduler_calls[0]["groups"]
    baselines = [group for group in groups if group.get("workMode") not in ("ForceCharge", "ForceDischarge")]
    assert baselines, "No baseline groups found in schedule"
    for group in baselines:
        assert group["workMode"] == "Feedin", f"Expected baseline workMode=Feedin, got {group['workMode']}"

    charge_groups = [group for group in groups if group.get("workMode") == "ForceCharge"]
    assert len(charge_groups) == 1, f"Expected one ForceCharge group, got {len(charge_groups)}"
    assert charge_groups[0]["startHour"] == 2 and charge_groups[0]["startMinute"] == 30
    assert charge_groups[0]["fdPwr"] == 0, f"Expected the charge group to keep Predbat's rate verbatim, got {charge_groups[0]['fdPwr']}"

    return False


def test_write_battery_schedule_event_power_change_applies_schedule(my_predbat):
    """
    Test a charge power change re-applies the schedule so a freeze export reaches the inverter

    press_and_poll_button only fires from adjust_charge_window when the charge times or enable
    change, so during a freeze export - which changes neither - nothing used to trigger a write
    and the charge power sat in local_schedule unapplied. The same gap stranded the restore to
    full rate afterwards, leaving an enabled ForceCharge group at fdPwr 0. set_scheduler compares
    against the live schedule before writing, so a redundant re-apply costs no API call.
    """
    print("  - test_write_battery_schedule_event_power_change_applies_schedule")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "power": 8000},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_power", "0"))

    assert fox.local_schedule[deviceSN]["charge"]["power"] == 0
    assert len(fox.set_scheduler_calls) == 1, f"Expected the power change to re-apply the schedule, got {len(fox.set_scheduler_calls)} calls"
    assert fox.set_scheduler_calls[0]["groups"][0]["workMode"] == "Feedin"

    return False


def test_write_battery_schedule_event_charge_power_restore_reaches_charge_group(my_predbat):
    """
    Test the charge rate restored after a freeze export reaches an already-enabled charge window

    A freeze export writes charge power 0 while the next charge window can still be enabled, so
    the ForceCharge group is written with fdPwr 0. execute.py's resetCharge restores the full rate
    afterwards, and that restore is a power change with no accompanying time or enable change -
    the one thing that never used to trigger a write. Without it the group would keep fdPwr 0 into
    the charge window itself.
    """
    print("  - test_write_battery_schedule_event_charge_power_restore_reaches_charge_group")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 15,
        "charge": {"enable": 1, "start_time": "02:30:00", "end_time": "05:30:00", "soc": 90, "power": 0},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.write_battery_schedule_event("number.predbat_fox_test123456_battery_schedule_charge_power", "8000"))

    assert len(fox.set_scheduler_calls) == 1, f"Expected the restore to re-apply the schedule, got {len(fox.set_scheduler_calls)} calls"
    groups = fox.set_scheduler_calls[0]["groups"]
    charge_groups = [group for group in groups if group.get("workMode") == "ForceCharge"]
    assert len(charge_groups) == 1
    assert charge_groups[0]["fdPwr"] == 8000, f"Expected fdPwr=8000, got {charge_groups[0]['fdPwr']}"
    # The freeze is over, so the gaps must go back to SelfUse
    baselines = [group for group in groups if group.get("workMode") not in ("ForceCharge", "ForceDischarge")]
    for group in baselines:
        assert group["workMode"] == "SelfUse", f"Expected baseline workMode=SelfUse, got {group['workMode']}"

    return False


# ============================================================================
# automatic_config Tests
# ============================================================================


def test_automatic_config_single_battery(my_predbat):
    """
    Test automatic_config with single battery device
    """
    print("  - test_automatic_config_single_battery")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    _run_legacy(fox)

    # Verify num_inverters was set
    assert fox.args_set.get("num_inverters") == 1
    assert fox.args_set.get("inverter_type") == ["FoxCloud"]

    # Verify entity mappings use lowercase SN
    sn_lower = deviceSN.lower()
    assert fox.args_set.get("soc_percent") == [f"sensor.predbat_fox_{sn_lower}_soc"]
    assert fox.args_set.get("battery_power") == [f"sensor.predbat_fox_{sn_lower}_invbatpower"]
    assert fox.args_set.get("charge_start_time") == [f"select.predbat_fox_{sn_lower}_battery_schedule_charge_start_time"]
    assert fox.args_set.get("battery_scaling") == [f"sensor.predbat_fox_{sn_lower}_battery_soh"]

    return False


def test_automatic_config_multiple_batteries(my_predbat):
    """
    Test automatic_config with multiple battery devices
    """
    print("  - test_automatic_config_multiple_batteries")

    fox = MockFoxAPIWithRequests()
    deviceSN1 = "TEST111111"
    deviceSN2 = "TEST222222"

    fox.device_list = [{"deviceSN": deviceSN1}, {"deviceSN": deviceSN2}]
    fox.device_detail[deviceSN1] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    fox.device_detail[deviceSN2] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    _run_legacy(fox)

    # Verify num_inverters was set to 2
    assert fox.args_set.get("num_inverters") == 2
    assert len(fox.args_set.get("inverter_type")) == 2

    # Verify entity lists have two entries
    assert len(fox.args_set.get("soc_percent")) == 2
    assert f"sensor.predbat_fox_{deviceSN1.lower()}_soc" in fox.args_set.get("soc_percent")
    assert f"sensor.predbat_fox_{deviceSN2.lower()}_soc" in fox.args_set.get("soc_percent")

    return False


def test_automatic_config_battery_and_pv_inverter(my_predbat):
    """
    Test automatic_config with battery inverter + separate PV inverter
    """
    print("  - test_automatic_config_battery_and_pv_inverter")

    fox = MockFoxAPIWithRequests()
    batterySN = "BATTERY123"
    pvSN = "PV123456"

    fox.device_list = [{"deviceSN": batterySN}, {"deviceSN": pvSN}]
    # Battery inverter doesn't see PV (hasPV=False)
    fox.device_detail[batterySN] = {"hasPV": False, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    # Separate PV inverter
    fox.device_detail[pvSN] = {"hasPV": True, "hasBattery": False, "capacity": 0, "function": {}}

    _run_legacy(fox)

    # Verify only 1 battery inverter configured
    assert fox.args_set.get("num_inverters") == 1

    # Verify PV entities come from PV inverter
    pv_power = fox.args_set.get("pv_power", [])
    assert len(pv_power) == 1
    assert f"sensor.predbat_fox_{pvSN.lower()}_pvpower" in pv_power

    return False


def test_automatic_config_no_scheduler_error(my_predbat):
    """
    Test automatic_config raises error when no devices with scheduler found
    """
    print("  - test_automatic_config_no_scheduler_error")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    # Device has battery but NO scheduler support
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": False}}

    # The previous automatic configuration refused this site (it raised); its plan binds nothing
    assert fox._legacy_bindings() == {}, fox._legacy_bindings()

    return False


def test_automatic_config_custom_prefix(my_predbat):
    """
    Test automatic_config with custom prefix
    """
    print("  - test_automatic_config_custom_prefix")

    fox = MockFoxAPIWithRequests()
    fox.prefix = "custom_prefix"  # Set custom prefix
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    _run_legacy(fox)

    # Verify entity mappings use custom prefix
    sn_lower = deviceSN.lower()
    assert fox.args_set.get("soc_percent") == [f"sensor.custom_prefix_fox_{sn_lower}_soc"], f"Expected custom_prefix, got {fox.args_set.get('soc_percent')}"
    assert fox.args_set.get("battery_power") == [f"sensor.custom_prefix_fox_{sn_lower}_invbatpower"]
    assert fox.args_set.get("charge_start_time") == [f"select.custom_prefix_fox_{sn_lower}_battery_schedule_charge_start_time"]
    # The work mode is not a Predbat control on the Cloud path - see
    # test_automatic_config_does_not_wire_inverter_mode
    assert "inverter_mode" not in fox.args_set
    assert fox.args_set.get("battery_temperature_history") == f"sensor.custom_prefix_fox_{sn_lower}_battemperature"

    return False


def test_automatic_config_does_not_wire_inverter_mode(my_predbat):
    """
    Test automatic_config leaves the work-mode setting out of Predbat's controls

    On the Cloud path the work mode is set per-slot inside the scheduler this component writes
    itself (apply_battery_schedule), so wiring inverter_mode to the work-mode select gave two
    writers for one setting: adjust_inverter_mode pinned it to SelfUse every cycle while the
    scheduler was the thing actually in charge (#5022). The modbus path is unaffected - it selects
    the work mode through the service templates in templates/fox.yaml, which never set
    inverter_mode either.

    The select entity itself is still published, so it stays visible and manually settable.
    """
    print("  - test_automatic_config_does_not_wire_inverter_mode")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    _run_legacy(fox)

    assert "inverter_mode" not in fox.args_set, f"inverter_mode should not be wired, got {fox.args_set.get('inverter_mode')}"
    # The rest of the control surface is untouched
    assert fox.args_set.get("scheduled_charge_enable") == [f"switch.predbat_fox_{deviceSN.lower()}_battery_schedule_charge_enable"]

    return False


def test_automatic_config_export_limit_all_devices(my_predbat):
    """
    Test automatic_config sets export_limit for all devices when they all have exportlimit setting
    """
    print("  - test_automatic_config_export_limit_all_devices")

    fox = MockFoxAPIWithRequests()
    deviceSN1 = "TEST111111"
    deviceSN2 = "TEST222222"

    fox.device_list = [{"deviceSN": deviceSN1}, {"deviceSN": deviceSN2}]
    fox.device_detail[deviceSN1] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    fox.device_detail[deviceSN2] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    # Both devices have exportlimit setting
    fox.device_settings[deviceSN1] = {"exportLimit": {"value": 5000}}
    fox.device_settings[deviceSN2] = {"exportLimit": {"value": 3000}}

    _run_legacy(fox)

    # Verify export_limit includes both devices
    export_limit = fox.args_set.get("export_limit", [])
    assert len(export_limit) == 2, f"Expected 2 devices in export_limit, got {len(export_limit)}"
    assert f"number.predbat_fox_{deviceSN1.lower()}_setting_exportlimit" in export_limit
    assert f"number.predbat_fox_{deviceSN2.lower()}_setting_exportlimit" in export_limit

    return False


def test_automatic_config_export_limit_some_devices(my_predbat):
    """
    Test automatic_config sets export_limit with 99999 for devices without exportlimit setting
    """
    print("  - test_automatic_config_export_limit_some_devices")

    fox = MockFoxAPIWithRequests()
    deviceSN1 = "TEST111111"
    deviceSN2 = "TEST222222"

    fox.device_list = [{"deviceSN": deviceSN1}, {"deviceSN": deviceSN2}]
    fox.device_detail[deviceSN1] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    fox.device_detail[deviceSN2] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    # Only device 1 has exportlimit setting
    fox.device_settings[deviceSN1] = {"exportLimit": {"value": 5000}}
    fox.device_settings[deviceSN2] = {}  # No exportLimit

    _run_legacy(fox)

    # Verify export_limit includes both devices, with 99999 for device without setting
    export_limit = fox.args_set.get("export_limit", [])
    assert len(export_limit) == 2, f"Expected 2 devices in export_limit, got {len(export_limit)}"
    assert f"number.predbat_fox_{deviceSN1.lower()}_setting_exportlimit" in export_limit
    assert 99999 in export_limit

    return False


def test_automatic_config_export_limit_no_devices(my_predbat):
    """
    Test automatic_config sets export_limit with 99999 when no devices have exportlimit setting
    """
    print("  - test_automatic_config_export_limit_no_devices")

    fox = MockFoxAPIWithRequests()
    deviceSN1 = "TEST111111"
    deviceSN2 = "TEST222222"

    fox.device_list = [{"deviceSN": deviceSN1}, {"deviceSN": deviceSN2}]
    fox.device_detail[deviceSN1] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    fox.device_detail[deviceSN2] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    # Neither device has exportlimit setting
    fox.device_settings[deviceSN1] = {}
    fox.device_settings[deviceSN2] = {}

    _run_legacy(fox)

    # Verify export_limit includes both devices with 99999 for each
    export_limit = fox.args_set.get("export_limit", [])
    assert len(export_limit) == 2, f"Expected 2 devices in export_limit, got {len(export_limit)}"
    assert export_limit[0] == 99999, f"Expected 99999 for device 1, got {export_limit[0]}"
    assert export_limit[1] == 99999, f"Expected 99999 for device 2, got {export_limit[1]}"

    return False


def test_automatic_config_export_limit_case_insensitive(my_predbat):
    """
    Test automatic_config handles case-insensitive exportlimit key matching
    """
    print("  - test_automatic_config_export_limit_case_insensitive")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}

    # Setting key with different case - should be detected because code uses setting.lower()
    fox.device_settings[deviceSN] = {"ExportLimit": {"value": 5000}}

    _run_legacy(fox)

    # The code checks setting.lower() == "exportlimit", so it SHOULD match "ExportLimit"
    export_limit = fox.args_set.get("export_limit", [])
    assert len(export_limit) == 1, f"Expected 1 device in export_limit (case-insensitive match), got {len(export_limit)}"
    assert f"number.predbat_fox_{deviceSN.lower()}_setting_exportlimit" in export_limit

    return False


def test_automatic_config_pv_ignore_enabled(my_predbat):
    """
    Test automatic_config skips pv_today and pv_power when fox_pv_ignore=True
    """
    print("  - test_automatic_config_pv_ignore_enabled")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    fox.automatic_ignore_pv = True  # Enable PV ignoring
    _run_legacy(fox)

    # pv_today and pv_power must NOT be set when fox_pv_ignore is enabled
    assert fox.args_set.get("pv_today") is None, f"pv_today should not be set when fox_pv_ignore=True, got {fox.args_set.get('pv_today')}"
    assert fox.args_set.get("pv_power") is None, f"pv_power should not be set when fox_pv_ignore=True, got {fox.args_set.get('pv_power')}"
    # Other args should still be set
    assert fox.args_set.get("soc_percent") is not None
    assert fox.args_set.get("battery_power") is not None
    fox.automatic_ignore_pv = False

    return False


def test_automatic_config_pv_ignore_disabled(my_predbat):
    """
    Test automatic_config sets pv_today and pv_power when fox_pv_ignore=False (default)
    """
    print("  - test_automatic_config_pv_ignore_disabled")

    fox = MockFoxAPIWithRequests()
    deviceSN = "TEST123456"
    sn_lower = deviceSN.lower()

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {"scheduler": True}}
    # fox_pv_ignore defaults to False when not set

    _run_legacy(fox)

    # pv_today and pv_power MUST be set when fox_pv_ignore is False
    assert fox.args_set.get("pv_today") == [f"sensor.predbat_fox_{sn_lower}_pvenergytotal_today"], f"pv_today should be set, got {fox.args_set.get('pv_today')}"
    assert fox.args_set.get("pv_power") == [f"sensor.predbat_fox_{sn_lower}_pvpower"], f"pv_power should be set, got {fox.args_set.get('pv_power')}"

    return False


def test_automatic_config_third_party_gen(my_predbat):
    """
    Test automatic_config with thirdPartyGen=True and hasPV=False uses meterpower2/feedin2.
    This covers the case of a Fox AC-coupled battery inverter with a separate Solis PV inverter
    whose output is measured via CT2 (meterPower2/feedin2).
    """
    print("  - test_automatic_config_third_party_gen")

    fox = MockFoxAPIWithRequests()
    deviceSN = "60WC50205AYA038"
    sn_lower = deviceSN.lower()

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {
        "hasPV": False,
        "thirdPartyGen": True,
        "hasBattery": True,
        "capacity": 5,
        "function": {"scheduler": True},
    }

    _run_legacy(fox)

    assert fox.args_set.get("num_inverters") == 1

    pv_power = fox.args_set.get("pv_power", [])
    assert f"sensor.predbat_fox_{sn_lower}_meterpower2" in pv_power, f"Expected meterpower2 in pv_power, got {pv_power}"

    pv_today = fox.args_set.get("pv_today", [])
    assert f"sensor.predbat_fox_{sn_lower}_feedin2" in pv_today, f"Expected feedin2 in pv_today, got {pv_today}"

    # pvpower/pvenergytotal_today must NOT appear — there is no DC PV on the Fox inverter
    assert f"sensor.predbat_fox_{sn_lower}_pvpower" not in pv_power, f"pvpower should not be in pv_power, got {pv_power}"
    assert f"sensor.predbat_fox_{sn_lower}_pvenergytotal_today" not in pv_today, f"pvenergytotal_today should not be in pv_today, got {pv_today}"

    return False


def test_automatic_config_battery_only_no_third_party(my_predbat):
    """
    Test automatic_config with hasPV=False and thirdPartyGen=False sets no PV sensors.
    A battery-only system must not pick up meterpower2/feedin2 as phantom PV.
    """
    print("  - test_automatic_config_battery_only_no_third_party")

    fox = MockFoxAPIWithRequests()
    deviceSN = "BATT0000001"
    sn_lower = deviceSN.lower()

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {
        "hasPV": False,
        "thirdPartyGen": False,
        "hasBattery": True,
        "capacity": 5,
        "function": {"scheduler": True},
    }

    _run_legacy(fox)

    pv_power = fox.args_set.get("pv_power", [])
    pv_today = fox.args_set.get("pv_today", [])

    assert f"sensor.predbat_fox_{sn_lower}_meterpower2" not in pv_power, f"meterpower2 must not appear for battery-only, got {pv_power}"
    assert f"sensor.predbat_fox_{sn_lower}_feedin2" not in pv_today, f"feedin2 must not appear for battery-only, got {pv_today}"

    return False


def test_automatic_config_third_party_gen_with_own_pv(my_predbat):
    """
    Test automatic_config when hasPV=True AND thirdPartyGen=True.
    Both the Fox's own DC PV (pvpower/pvenergytotal_today) and the third-party
    AC-coupled generator (meterpower2/feedin2) must appear so neither source is lost.
    """
    print("  - test_automatic_config_third_party_gen_with_own_pv")

    fox = MockFoxAPIWithRequests()
    deviceSN = "HYBRID123456"
    sn_lower = deviceSN.lower()

    fox.device_list = [{"deviceSN": deviceSN}]
    fox.device_detail[deviceSN] = {
        "hasPV": True,
        "thirdPartyGen": True,
        "hasBattery": True,
        "capacity": 8,
        "function": {"scheduler": True},
    }

    _run_legacy(fox)

    pv_power = fox.args_set.get("pv_power", [])
    pv_today = fox.args_set.get("pv_today", [])

    assert f"sensor.predbat_fox_{sn_lower}_pvpower" in pv_power, f"pvpower must be in pv_power, got {pv_power}"
    assert f"sensor.predbat_fox_{sn_lower}_meterpower2" in pv_power, f"meterpower2 must be in pv_power, got {pv_power}"
    assert f"sensor.predbat_fox_{sn_lower}_pvenergytotal_today" in pv_today, f"pvenergytotal_today must be in pv_today, got {pv_today}"
    assert f"sensor.predbat_fox_{sn_lower}_feedin2" in pv_today, f"feedin2 must be in pv_today, got {pv_today}"

    return False


def test_fox_rate_limiting_normal_operation(my_predbat):
    """Test that normal operation under 60/hour allows retries"""
    print("  - test_fox_rate_limiting_normal_operation")

    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    # Create FoxAPI instance
    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    # Mock time - start at 12:00:00
    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    current_time = start_time

    with patch("fox.datetime") as mock_datetime:
        mock_datetime.now.return_value = current_time

        # Simulate 30 requests over 1 hour (well under 60/hour limit)
        fox.start_time_today = start_time

        for i in range(30):
            fox.requests_today += 1
            current_time = start_time + timedelta(minutes=i * 2)  # 2 minutes apart
            mock_datetime.now.return_value = current_time

        # After 1 hour, rate should be 30/hour
        elapsed_seconds = (current_time - start_time).total_seconds()
        hourly_rate = (fox.requests_today * 3600) / max(elapsed_seconds, 1800)

        retry_allowed = fox.should_allow_retry()

        assert fox.requests_today == 30, f"Expected 30 requests, got {fox.requests_today}"
        assert retry_allowed, "Retries should be allowed at 30/hour"
        assert hourly_rate <= 60, f"Hourly rate {hourly_rate} should be <= 60"

    return False


def test_fox_rate_limiting_exceeds_threshold(my_predbat):
    """Test that exceeding 60/hour disables retries"""
    print("  - test_fox_rate_limiting_exceeds_threshold")

    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    # Mock time - start at 12:00:00
    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    with patch("fox.datetime") as mock_datetime:
        # Set start time (30 minutes minimum)
        fox.start_time_today = start_time
        current_time = start_time + timedelta(minutes=30)
        mock_datetime.now.return_value = current_time

        # Simulate 35 requests in 30 minutes (70/hour rate)
        fox.requests_today = 35

        # Calculate rate
        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds

        # Check if retry is allowed
        retry_allowed = fox.should_allow_retry()

        assert fox.requests_today == 35, f"Expected 35 requests, got {fox.requests_today}"
        assert not retry_allowed, "Retries should not be allowed when exceeding 60/hour"
        assert hourly_rate > 60, f"Hourly rate {hourly_rate} should be > 60"

    return False


def test_fox_rate_limiting_re_enables(my_predbat):
    """Test that dropping below 60/hour re-enables retries immediately"""
    print("  - test_fox_rate_limiting_re_enables")

    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    # Mock time
    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    with patch("fox.datetime") as mock_datetime:
        # Start with high rate (35 requests in 30 minutes = 70/hour)
        fox.start_time_today = start_time
        current_time = start_time + timedelta(minutes=30)
        mock_datetime.now.return_value = current_time
        fox.requests_today = 35

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        retry_allowed = fox.should_allow_retry()

        assert not retry_allowed, "Should not allow retry with high rate"

        # Time passes - now 1 hour elapsed with same 35 requests
        current_time = start_time + timedelta(hours=1)
        mock_datetime.now.return_value = current_time

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        retry_allowed = fox.should_allow_retry()

        assert retry_allowed, "Retries should be allowed when rate drops below 60/hour"
        assert hourly_rate <= 60, f"Hourly rate {hourly_rate} should be <= 60"

    return False


def test_fox_rate_limiting_midnight_reset(my_predbat):
    """Test that midnight reset clears counters and timestamps"""
    print("  - test_fox_rate_limiting_midnight_reset")

    from datetime import datetime, timezone
    from unittest.mock import patch

    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    # Day 1 - accumulate requests
    day1_midnight = datetime(2025, 12, 22, 0, 0, 0, tzinfo=timezone.utc)
    day1_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    fox.start_time_today = day1_time
    fox.last_midnight_utc = day1_midnight
    fox.requests_today = 100
    fox.rate_limit_errors_today = 5

    # Day 2 - simulate midnight crossing
    day2_midnight = datetime(2025, 12, 23, 0, 0, 0, tzinfo=timezone.utc)
    day2_time = datetime(2025, 12, 23, 0, 5, 0, tzinfo=timezone.utc)

    # Move the base object's clock on to simulate the day change. now_utc has to move with
    # midnight_utc: ComponentBase.midnight_utc derives today's midnight from now_utc (GH#4804),
    # so rewriting midnight_utc alone no longer changes what the component sees.
    saved_now_utc = my_predbat.now_utc
    saved_midnight_utc = my_predbat.midnight_utc
    my_predbat.now_utc = day2_time
    my_predbat.midnight_utc = day2_midnight

    # Mark all cached data as fresh so the age-based refresh does not trigger any API polling
    fox.device_list = [{"deviceSN": "TEST"}]
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = day2_time

    with patch("fox.datetime") as mock_datetime, patch.object(fox, "log"), patch.object(fox, "should_allow_retry", return_value=True):
        # Mock datetime.now() to return day2_time
        mock_datetime.now.return_value = day2_time
        # Mock datetime.now(timezone.utc) calls inside run()
        mock_datetime.now.side_effect = lambda tz=None: day2_time if tz else day2_time

        # Call run() to trigger midnight reset logic
        run_async(fox.run(seconds=0, first=False))

    my_predbat.now_utc = saved_now_utc
    my_predbat.midnight_utc = saved_midnight_utc

    assert fox.requests_today == 0, f"Requests should be reset to 0, got {fox.requests_today}"
    assert fox.rate_limit_errors_today == 0, f"Rate limit errors should be reset to 0, got {fox.rate_limit_errors_today}"
    assert fox.last_midnight_utc == day2_midnight, "Last midnight should be updated"

    return False


def test_fox_rate_limiting_30min_floor(my_predbat):
    """Test that 30-minute floor prevents false positives during cold start"""
    print("  - test_fox_rate_limiting_30min_floor")

    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    with patch("fox.datetime") as mock_datetime:
        fox.start_time_today = start_time

        # Scenario 1: 20 requests in first 5 minutes (would be 240/hour without floor!)
        current_time = start_time + timedelta(minutes=5)
        mock_datetime.now.return_value = current_time
        fox.requests_today = 20

        # Calculate with 30-minute floor
        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds

        assert elapsed_seconds == 1800, f"Elapsed should be floored at 1800 seconds, got {elapsed_seconds}"
        assert hourly_rate == 40.0, f"Hourly rate should be 40/hour with floor, got {hourly_rate}"
        retry_allowed = fox.should_allow_retry()
        assert retry_allowed, "Retries should be allowed with 30-min floor protection"

        # Scenario 2: After 40 minutes, same 20 requests (now 30/hour)
        current_time = start_time + timedelta(minutes=40)
        mock_datetime.now.return_value = current_time

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds

        assert hourly_rate == 30.0, f"Hourly rate should be 30/hour, got {hourly_rate}"
        retry_allowed = fox.should_allow_retry()
        assert retry_allowed, "Retries should still be allowed"

    return False


def test_fox_rate_limiting_variable_pattern(my_predbat):
    """Test realistic variable request pattern over multiple hours"""
    print("  - test_fox_rate_limiting_variable_pattern")

    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch

    fox = FoxAPI(my_predbat, key="test_key", automatic=False)

    start_time = datetime(2025, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    with patch("fox.datetime") as mock_datetime:
        fox.start_time_today = start_time

        # Hour 1: 20 requests
        current_time = start_time + timedelta(hours=1)
        mock_datetime.now.return_value = current_time
        fox.requests_today = 20

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        assert hourly_rate <= 60

        # Hour 2: 100 more requests (120 total over 2 hours = 60/hour average)
        current_time = start_time + timedelta(hours=2)
        mock_datetime.now.return_value = current_time
        fox.requests_today = 120

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        assert hourly_rate == 60.0

        # Hour 3: 10 more requests (130 total over 3 hours = 43.3/hour average)
        current_time = start_time + timedelta(hours=3)
        mock_datetime.now.return_value = current_time
        fox.requests_today = 130

        elapsed_seconds = max((current_time - start_time).total_seconds(), 1800)
        hourly_rate = (fox.requests_today * 3600) / elapsed_seconds
        assert hourly_rate < 60

    return False


def test_compute_schedule_charge_power_reads_slot_fdpwr(my_predbat):
    """
    Regression test for #3610: compute_schedule must read fdPwr from the active charge slot,
    not always substitute fdPwr_max.  When inverter_limit_charge restricts charge power below
    the hardware maximum, that lower value should appear in local_schedule["charge"]["power"].
    """
    print("  - test_compute_schedule_charge_power_reads_slot_fdpwr")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    limited_power = 3000  # simulates inverter_limit_charge being set below fdPwr_max

    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 1,
                "startMinute": 0,
                "endHour": 4,
                "endMinute": 59,
                "enable": 1,
                "fdPwr": limited_power,  # slot has the limited power value
                "workMode": "ForceCharge",
                "fdSoc": 100,
                "maxSoc": 80,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000  # hardware maximum is higher than the limit
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    charge = fox.local_schedule[deviceSN]["charge"]
    assert charge["power"] == limited_power, f"charge power should be {limited_power} (from slot fdPwr), got {charge['power']} — " "fdPwr_max must not overwrite the slot value (issue #3610)"

    return False


def test_compute_schedule_discharge_missing_fdpwr_defaults_to_max(my_predbat):
    """
    Regression test for #3610: when a ForceDischarge slot has no fdPwr key,
    compute_schedule should default to fdPwr_max (not 0).
    """
    print("  - test_compute_schedule_discharge_missing_fdpwr_defaults_to_max")

    fox = MockFoxAPI()
    deviceSN = "TEST123"

    fox.device_scheduler[deviceSN] = {
        "enable": True,
        "groups": [
            {
                "startHour": 16,
                "startMinute": 0,
                "endHour": 18,
                "endMinute": 59,
                "enable": 1,
                # fdPwr intentionally omitted to test the default
                "workMode": "ForceDischarge",
                "fdSoc": 10,
                "maxSoc": 90,
                "minSocOnGrid": 10,
            }
        ],
    }
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.local_schedule[deviceSN] = {"reserve": 10}

    asyncio.run(FoxAPI.compute_schedule(fox, deviceSN))

    discharge = fox.local_schedule[deviceSN]["discharge"]
    assert discharge["power"] == 8000, f"discharge power should default to fdPwr_max (8000) when fdPwr is missing, got {discharge['power']}"

    return False


def test_apply_battery_schedule_limited_charge_power_sent_to_api(my_predbat):
    """
    Regression test for #3610: apply_battery_schedule must send the charge power stored in
    local_schedule (which reflects inverter_limit_charge) as fdPwr in the ForceCharge slot —
    not the hardware maximum fdPwr_max.
    """
    print("  - test_apply_battery_schedule_limited_charge_power_sent_to_api")

    fox = MockFoxAPIWithSchedulerTracking()
    deviceSN = "TEST123456"

    limited_power = 3000  # simulates inverter_limit_charge

    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_settings[deviceSN] = {"MinSocOnGrid": {"value": 10}}
    fox.fdpwr_max[deviceSN] = 8000
    fox.fdsoc_min[deviceSN] = 10
    fox.local_schedule[deviceSN] = {
        "reserve": 10,
        "charge": {"enable": 1, "start_time": "01:00:00", "end_time": "05:00:00", "soc": 100, "power": limited_power},
        "discharge": {"enable": 0, "start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "power": 5000},
    }

    run_async(fox.apply_battery_schedule(deviceSN))

    assert len(fox.set_scheduler_calls) == 1
    groups = fox.set_scheduler_calls[0]["groups"]

    charge_group = next((g for g in groups if g.get("workMode") == "ForceCharge"), None)
    assert charge_group is not None, "ForceCharge group not found in schedule sent to API"
    assert charge_group["fdPwr"] == limited_power, f"fdPwr sent to API should be {limited_power} (from local_schedule power), " f"got {charge_group['fdPwr']} — fdPwr_max must not override inverter_limit_charge (issue #3610)"

    return False


class MockFoxAPIStaleRead(MockFoxAPIWithRequests):
    """
    Mock FoxAPI whose scheduler read lags behind its writes, like the real Fox API does.

    Observed live on an EVO 10-5-H (2026-09-10 19:42): a Feedin write returned success, a read 3s
    later still returned the pre-write schedule, and a read 18s later returned Feedin.
    """

    def __init__(self):
        """Set up the mock with an empty write log and a settable read payload."""
        super().__init__()
        self.written_groups = []
        self.stale_groups = []
        self.read_returns_stale = True

    async def set_scheduler_write(self, deviceSN, groups):
        """Record a write the way the real endpoint would accept it."""
        self.written_groups.append([dict(group) for group in groups])
        return True

    async def get_scheduler(self, deviceSN, checkBattery=True):
        """Return the stale schedule while read_returns_stale is set, then the written one."""
        groups = self.stale_groups if self.read_returns_stale else (self.written_groups[-1] if self.written_groups else [])
        result = {"enable": 1, "groups": [dict(group) for group in groups], "properties": {}}
        self.apply_scheduler_read(deviceSN, result)
        return result


def _selfuse_groups():
    """The all-day Self Use baseline apply_battery_schedule produces when no window is active."""
    return validate_schedule([], 5, 5000, 0)


def _feedin_groups():
    """The all-day Feed-in First baseline apply_battery_schedule produces for a freeze export."""
    return validate_schedule([], 5, 5000, 0, baseline_work_mode="Feedin")


def test_stale_scheduler_read_does_not_overwrite_a_recent_write(my_predbat):
    """
    Test a scheduler read that lags behind our own write does not regress the cached schedule

    The Fox scheduler read is eventually consistent: a write returns success and a read seconds
    later can still return the pre-write schedule (confirmed live on an EVO 10-5-H, 2026-09-10).
    A read like that used to be written straight into device_scheduler, throwing away what we
    know we just set.
    """
    print("  - test_stale_scheduler_read_does_not_overwrite_a_recent_write")

    fox = MockFoxAPIStaleRead()
    deviceSN = "TEST123456"
    fox.device_detail[deviceSN] = {"hasBattery": True}

    feedin = _feedin_groups()
    fox.note_scheduler_write(deviceSN, feedin)
    fox.stale_groups = _selfuse_groups()

    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    cached = fox.device_scheduler.get(deviceSN, {}).get("groups", [])
    modes = [group.get("workMode") for group in cached if group.get("enable", 1)]
    assert modes == ["Feedin"], f"Expected the cache to keep the written Feedin schedule, got {modes}"

    return False


def test_stale_scheduler_read_does_not_skip_the_write_that_ends_a_freeze(my_predbat):
    """
    Test a freeze export can still be ended after a stale read

    This is what the stale read actually costs. set_scheduler skips a write whose schedule matches
    the cache, so a read that regressed the cache to Self Use while the inverter was really in
    Feedin made the next Self Use write look redundant - and the inverter stayed in Feed-in First
    for the rest of the day. Seen for real: the live test's restore reported "Restore write
    result: False" and left the inverter in Feedin (#5022).
    """
    print("  - test_stale_scheduler_read_does_not_skip_the_write_that_ends_a_freeze")

    fox = MockFoxAPIStaleRead()
    deviceSN = "TEST123456"
    fox.device_detail[deviceSN] = {"hasBattery": True}

    # A freeze export is written and lands on the inverter
    feedin = _feedin_groups()
    fox.note_scheduler_write(deviceSN, feedin)

    # A poll arrives inside the staleness window and still reports the pre-write Self Use
    fox.stale_groups = _selfuse_groups()
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    # The freeze ends, so Predbat asks for Self Use again - which must actually be written
    writes = []

    async def capture(path, datain=None, post=False, **kwargs):
        """Record the scheduler write instead of calling the API."""
        writes.append(datain)
        return {}

    fox.request_get = capture
    wrote = run_async(fox.set_scheduler(deviceSN, _selfuse_groups()))

    assert writes, "The write ending the freeze was skipped - the inverter would stay in Feedin"
    assert wrote is True, f"set_scheduler should report the write, got {wrote}"

    return False


def test_scheduler_read_is_trusted_once_the_write_window_has_passed(my_predbat):
    """
    Test a later read still wins, so a change made outside Predbat is not ignored forever

    The write is only preferred over a read for a short window. Beyond that a read is the truth -
    the user may have changed the schedule in the Fox app, and pinning the cache to our last write
    would hide that permanently.
    """
    print("  - test_scheduler_read_is_trusted_once_the_write_window_has_passed")

    fox = MockFoxAPIStaleRead()
    deviceSN = "TEST123456"
    fox.device_detail[deviceSN] = {"hasBattery": True}

    fox.note_scheduler_write(deviceSN, _feedin_groups())
    # Age the write past the staleness window
    fox.scheduler_write_time[deviceSN] = time.time() - (SCHEDULER_READ_STALE_SECONDS + 5)
    fox.stale_groups = _selfuse_groups()

    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    cached = fox.device_scheduler.get(deviceSN, {}).get("groups", [])
    modes = [group.get("workMode") for group in cached if group.get("enable", 1)]
    assert modes == ["SelfUse"], f"Expected a settled read to win, got {modes}"

    return False


def _group(start_hour, start_minute, end_hour, end_minute, work_mode, fd_soc=10, min_soc_on_grid=10):
    """One enabled scheduler group, shaped as Predbat writes it and Fox reads it back."""
    return {"enable": 1, "startHour": start_hour, "startMinute": start_minute, "endHour": end_hour, "endMinute": end_minute, "workMode": work_mode, "fdSoc": fd_soc, "maxSoc": 100, "fdPwr": 9000, "minSocOnGrid": min_soc_on_grid}


def _daytime_charge_write():
    """Predbat's write for a daytime car-slot charge, from a field report (December 2026)."""
    return [_group(0, 0, 7, 59, "SelfUse"), _group(8, 0, 9, 59, "ForceCharge", fd_soc=100, min_soc_on_grid=100), _group(10, 0, 23, 59, "SelfUse")]


def _frozen_overnight_read():
    """What the scheduler read back all that day instead: the previous night's schedule, frozen by a VPP lock."""
    return [_group(0, 0, 4, 59, "ForceCharge", fd_soc=100), _group(5, 0, 23, 59, "SelfUse")]


def _fox_with_device(fox, deviceSN):
    """Give a mock Fox one battery device, started and polling, so is_alive() reflects only the scheduler."""
    fox.device_detail[deviceSN] = {"hasBattery": True}
    fox.device_list = [{"deviceSN": deviceSN}]
    return fox


def test_scheduler_write_not_applied_marks_fox_unhealthy(my_predbat):
    """
    Test a scheduler write the device never applies puts the Fox component into error

    In a field report a third-party VPP lock held the Fox scheduler for 38 hours: every write returned
    errno 0, and every hourly read returned the schedule from before the lock. The read was simply
    cached and the write repeated, so the only trace was a Control failure warning in the log while
    the battery ran in Self Use and emptied into the car. A settled read that does not show our
    write has to surface as an unhealthy component, naming the inverter.
    """
    print("  - test_scheduler_write_not_applied_marks_fox_unhealthy")

    deviceSN = "TEST123456"
    fox = _fox_with_device(MockFoxAPIStaleRead(), deviceSN)

    fox.note_scheduler_write(deviceSN, _daytime_charge_write())
    fox.scheduler_write_time[deviceSN] = time.time() - (SCHEDULER_READ_STALE_SECONDS + 5)
    fox.stale_groups = _frozen_overnight_read()
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    assert not fox.is_alive(), "A write the device never applied must leave the Fox component unhealthy"
    message = fox.health_message()
    assert message and deviceSN in message, f"The health message should name the inverter, got {message}"

    return False


def test_scheduler_write_applied_with_normalised_fields_stays_healthy(my_predbat):
    """
    Test a write that landed is not flagged because Fox reports a field back differently

    Seen in the field (December 2026): a ForceCharge group written with minSocOnGrid 100 read back as 10,
    while the window and work mode matched. Judging the write on every field would put every
    charge window into error, so only the windows and work modes decide whether it applied.
    """
    print("  - test_scheduler_write_applied_with_normalised_fields_stays_healthy")

    deviceSN = "TEST123456"
    fox = _fox_with_device(MockFoxAPIStaleRead(), deviceSN)

    written = _daytime_charge_write()
    fox.note_scheduler_write(deviceSN, written)
    fox.scheduler_write_time[deviceSN] = time.time() - (SCHEDULER_READ_STALE_SECONDS + 5)
    fox.stale_groups = [dict(group, minSocOnGrid=10) for group in written]
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    assert fox.is_alive(), "A write that landed must not mark the Fox component unhealthy"
    assert fox.health_message() is None, f"Expected no health message, got {fox.health_message()}"

    return False


def test_scheduler_unapplied_clears_once_a_write_lands(my_predbat):
    """
    Test the error clears by itself once a later write is read back

    When the lock is released Predbat's next write lands, and the component must go back to healthy
    without a restart.
    """
    print("  - test_scheduler_unapplied_clears_once_a_write_lands")

    deviceSN = "TEST123456"
    fox = _fox_with_device(MockFoxAPIStaleRead(), deviceSN)

    fox.note_scheduler_write(deviceSN, _daytime_charge_write())
    fox.scheduler_write_time[deviceSN] = time.time() - (SCHEDULER_READ_STALE_SECONDS + 5)
    fox.stale_groups = _frozen_overnight_read()
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))
    assert not fox.is_alive(), "Precondition: the unapplied write should have been detected"

    # The lock is released; the next write lands and is read back
    rewrite = _daytime_charge_write()
    fox.note_scheduler_write(deviceSN, rewrite)
    fox.scheduler_write_time[deviceSN] = time.time() - (SCHEDULER_READ_STALE_SECONDS + 5)
    fox.stale_groups = rewrite
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    assert fox.is_alive(), "The Fox component should be healthy again once a write is read back"
    assert fox.health_message() is None, f"Expected no health message, got {fox.health_message()}"

    return False


def test_scheduler_read_inside_stale_window_is_not_judged(my_predbat):
    """
    Test a read that lags the write by seconds is not taken as the device refusing it

    The read is eventually consistent (SCHEDULER_READ_STALE_SECONDS), so a disagreeing read inside
    that window says nothing about whether the write applied.
    """
    print("  - test_scheduler_read_inside_stale_window_is_not_judged")

    deviceSN = "TEST123456"
    fox = _fox_with_device(MockFoxAPIStaleRead(), deviceSN)

    fox.note_scheduler_write(deviceSN, _daytime_charge_write())
    fox.stale_groups = _frozen_overnight_read()
    run_async(fox.get_scheduler(deviceSN, checkBattery=False))

    assert fox.is_alive(), "A read inside the stale window must not mark the component unhealthy"

    return False


def _run_tracking_fox_with_write(write_age_seconds, verify_read_age_seconds=None):
    """A run-tracking mock with fresh caches and one scheduler write of the given age."""
    from datetime import datetime, timezone

    fox = MockFoxAPIWithRunTracking()
    fox.device_list = [{"deviceSN": "TEST123"}]
    now = datetime.now(timezone.utc)
    for key in FOX_CACHE_KEYS:
        fox.data_age[key] = now
    fox.note_scheduler_write("TEST123", _daytime_charge_write())
    fox.scheduler_write_time["TEST123"] = time.time() - write_age_seconds
    if verify_read_age_seconds is not None:
        fox.scheduler_verify_read_time["TEST123"] = time.time() - verify_read_age_seconds
    return fox


def test_run_reads_scheduler_back_after_a_write(my_predbat):
    """
    Test run() reads the scheduler back on the first cycle after a write has settled

    Without this a write is only judged at the next hourly settings refresh, up to an hour later.
    """
    print("  - test_run_reads_scheduler_back_after_a_write")

    fox = _run_tracking_fox_with_write(SCHEDULER_READ_STALE_SECONDS + 1)
    assert run_async(fox.run(120, first=False)) is True
    assert "get_scheduler:TEST123" in fox.method_calls, f"Expected a read-back after the write, got {fox.method_calls}"

    return False


def test_run_does_not_read_scheduler_back_inside_stale_window(my_predbat):
    """
    Test run() waits for the write to settle before reading it back, as an earlier read proves nothing
    """
    print("  - test_run_does_not_read_scheduler_back_inside_stale_window")

    fox = _run_tracking_fox_with_write(5)
    assert run_async(fox.run(120, first=False)) is True
    assert "get_scheduler:TEST123" not in fox.method_calls, f"Did not expect a read-back yet, got {fox.method_calls}"

    return False


def test_run_reads_scheduler_back_at_most_once_an_hour(my_predbat):
    """
    Test the read-back is limited to once an hour per device

    Predbat can write several times an hour around charge windows; the Fox API allows about 1440
    calls a day, so the extra reads are capped rather than made after every write.
    """
    print("  - test_run_reads_scheduler_back_at_most_once_an_hour")

    fox = _run_tracking_fox_with_write(SCHEDULER_READ_STALE_SECONDS + 1, verify_read_age_seconds=10 * 60)
    assert run_async(fox.run(120, first=False)) is True
    assert "get_scheduler:TEST123" not in fox.method_calls, f"Did not expect a second read-back within the hour, got {fox.method_calls}"

    return False


def test_merge_fox_credentials_from_config(my_predbat):
    """
    Test fox credentials are taken from an apps.yaml-format config when not given on the command line
    """
    print("  - test_merge_fox_credentials_from_config")

    config = {"fox_key": "config-key", "fox_inverter_sn": "SN123456", "fox_automatic": True}
    merged = merge_fox_credentials({"api_key": None, "token_hash": None, "token_expires": None, "serial": None}, config)

    assert merged["api_key"] == "config-key", f"Expected the config key, got {merged['api_key']}"
    assert merged["serial"] == "SN123456", f"Expected the config serial, got {merged['serial']}"
    assert merged["token_hash"] is None

    return False


def test_merge_fox_credentials_command_line_wins(my_predbat):
    """
    Test an explicit command line value overrides the config file

    The config is the fallback, so a one-off run against a different key or inverter does not mean
    editing apps.yaml.
    """
    print("  - test_merge_fox_credentials_command_line_wins")

    config = {"fox_key": "config-key", "fox_inverter_sn": "SN123456"}
    merged = merge_fox_credentials({"api_key": "cli-key", "token_hash": None, "token_expires": None, "serial": "SN999999"}, config)

    assert merged["api_key"] == "cli-key", f"Expected the CLI key to win, got {merged['api_key']}"
    assert merged["serial"] == "SN999999", f"Expected the CLI serial to win, got {merged['serial']}"

    return False


def test_merge_fox_credentials_inverter_sn_list(my_predbat):
    """
    Test a list-valued fox_inverter_sn yields the first serial

    fox_inverter_sn is "string|string_list" in APPS_SCHEMA, but the CLI drives one device at a time.
    """
    print("  - test_merge_fox_credentials_inverter_sn_list")

    merged = merge_fox_credentials({"api_key": None, "token_hash": None, "token_expires": None, "serial": None}, {"fox_inverter_sn": ["SN111111", "SN222222"]})

    assert merged["serial"] == "SN111111", f"Expected the first serial, got {merged['serial']}"

    return False


def test_merge_fox_credentials_oauth(my_predbat):
    """
    Test an OAuth config supplies the token hash and expiry, and that auth_method breaks a tie

    A config carrying both a key and a token hash is ambiguous, so fox_auth_method decides - the
    same field the component itself uses to pick between them.
    """
    print("  - test_merge_fox_credentials_oauth")

    oauth = {"fox_auth_method": "oauth", "fox_token_hash": "hash-abc", "fox_token_expires_at": "2026-09-11T09:53:12.236+00:00"}
    merged = merge_fox_credentials({"api_key": None, "token_hash": None, "token_expires": None, "serial": None}, oauth)
    assert merged["token_hash"] == "hash-abc", f"Expected the token hash, got {merged['token_hash']}"
    assert merged["token_expires"] == "2026-09-11T09:53:12.236+00:00"

    # Both present, OAuth declared - the key must not be used
    both_oauth = dict(oauth, fox_key="config-key")
    merged = merge_fox_credentials({"api_key": None, "token_hash": None, "token_expires": None, "serial": None}, both_oauth)
    assert merged["api_key"] is None, f"Expected the key to be ignored under oauth, got {merged['api_key']}"
    assert merged["token_hash"] == "hash-abc"

    # Both present, api_key declared - the token hash must not be used
    both_api = {"fox_auth_method": "api_key", "fox_key": "config-key", "fox_token_hash": "hash-abc"}
    merged = merge_fox_credentials({"api_key": None, "token_hash": None, "token_expires": None, "serial": None}, both_api)
    assert merged["api_key"] == "config-key"
    assert merged["token_hash"] is None, f"Expected the token hash to be ignored under api_key, got {merged['token_hash']}"

    return False


def test_fox_cli_credential_keys_match_component(my_predbat):
    """
    Test the CLI's apps.yaml key names are the ones the Fox component actually declares

    The CLI maps its own argument names onto apps.yaml keys by hand, because importing
    components.py into fox.py would pull predbat in behind it. This is what keeps that copy honest
    if a config key is ever renamed in COMPONENT_LIST.
    """
    print("  - test_fox_cli_credential_keys_match_component")

    from components import COMPONENT_LIST

    declared = {spec.get("config") for spec in COMPONENT_LIST["fox"]["args"].values() if spec.get("config")}
    for cli_name, config_key in FOX_CLI_CREDENTIAL_KEYS.items():
        assert config_key in declared, f"{cli_name} maps to {config_key}, which the fox component does not declare: {sorted(declared)}"
    assert "fox_auth_method" in declared, "fox_auth_method is used to break the key/token tie but is not declared"

    return False


def test_merge_fox_credentials_supabase(my_predbat):
    """
    Test the OAuth refresh settings are picked up from the config too

    An OAuth run is useless without them: oauth_mixin reads SUPABASE_URL/SUPABASE_KEY from the
    environment and user_id from base.args, so a --config run carrying only a token hash refused
    to refresh with "OAuth refresh skipped - SUPABASE_URL or SUPABASE_KEY not set" and every
    request came back 401.

    These are not Fox component args - supabase_url/supabase_key are environment variables in
    production and user_id is a base arg - so they sit in their own mapping, away from the
    fox_-prefixed keys the component declares.
    """
    print("  - test_merge_fox_credentials_supabase")

    config = {
        "fox_auth_method": "oauth",
        "fox_token_hash": "hash-abc",
        "supabase_url": "https://project.supabase.co",
        "supabase_key": "anon-key-123",
        "user_id": "user-uuid-456",
    }
    blank = {key: None for key in list(FOX_CLI_CREDENTIAL_KEYS) + list(FOX_CLI_OAUTH_KEYS)}
    merged = merge_fox_credentials(blank, config)

    assert merged["supabase_url"] == "https://project.supabase.co", f"Expected the supabase url, got {merged['supabase_url']}"
    assert merged["supabase_key"] == "anon-key-123", f"Expected the supabase key, got {merged['supabase_key']}"
    assert merged["user_id"] == "user-uuid-456", f"Expected the user id, got {merged['user_id']}"
    assert merged["token_hash"] == "hash-abc"

    # An explicit command line value still wins
    merged = merge_fox_credentials(dict(blank, supabase_url="https://cli.supabase.co"), config)
    assert merged["supabase_url"] == "https://cli.supabase.co", f"Expected the CLI url to win, got {merged['supabase_url']}"

    return False


def test_merge_fox_credentials_reports_what_it_used(my_predbat):
    """
    Test the merge reports which config keys it took, so a mis-named key is visible

    The failure mode this guards against is silent: a key the CLI does not look for simply leaves
    the credential unset, and the only symptom is a 401 several lines later.
    """
    print("  - test_merge_fox_credentials_reports_what_it_used")

    blank = {key: None for key in list(FOX_CLI_CREDENTIAL_KEYS) + list(FOX_CLI_OAUTH_KEYS)}
    merged, used = merge_fox_credentials(blank, {"fox_key": "k", "user_id": "u"}, report=True)

    assert set(used) == {"fox_key", "user_id"}, f"Expected the keys actually used, got {used}"
    assert merged["api_key"] == "k"

    return False


# The single-pack batteryList from get_device_detail()'s own docstring sample: a bcu and an ivu
# that carry no capacity, and one bmu carrying the pack's capacity in Wh. len() is 3 for ONE pack.
FOX_SINGLE_PACK_BATTERY_LIST = [
    {"batterySN": "PACK0001", "model": "EP11", "type": "bcu", "version": "1.005"},
    {"batterySN": "PACK0001", "model": "EP11", "type": "bmu", "version": "1.05", "capacity": 10360},
    {"batterySN": "PACK0001", "model": "EP11", "type": "ivu", "version": "0.00"},
]

# GH#4919, read out of the reporter's own "Fox: Device detail" log line: an AIO ESS with ONE
# 10.24 kWh pack reports a bcu plus four bmu entries, each claiming the whole pack's 10240 Wh and
# all carrying the inverter's own serial as batterySN (here BATT001, the fixture inverter's).
FOX_AIO_BATTERY_LIST = [{"batterySN": "BATT001", "type": "bcu"}] + [{"batterySN": "BATT001", "type": "bmu", "capacity": 10240} for _ in range(4)]


def _fox_discovery_devices():
    """One battery inverter and one PV-only device as the Fox cloud reports them: (device_list, device_detail, device_settings).

    BATT001 is Fox's own samples, field for field, with the identifiers replaced: its device_list
    entry is get_device_list()'s docstring sample, and its detail is get_device_detail()'s. Both
    carry stationName, stationID and moduleSN, which the reporter must never copy out - the
    stationName here is address-shaped because get_device_list()'s real sample holds an address.
    The repo holds no real sample of a PV-only device's detail, so PVONLY1 carries only fields
    automatic_config() and publish_data() already read.
    """
    station = {"stationName": "2 Example Street", "stationID": "STATION-0001", "moduleSN": "MODULE0001"}
    device_list = [
        dict(station, deviceType="KH8", hasBattery=True, hasPV=True, deviceSN="BATT001", productType="KH", status=1),
        dict(station, deviceType="S1-5.0", hasBattery=False, hasPV=True, deviceSN="PVONLY1", status=1),
    ]
    device_detail = {
        "BATT001": dict(
            station,
            deviceType="KH8",
            masterVersion="1.34",
            afciVersion="",
            hasPV=True,
            deviceSN="BATT001",
            slaveVersion="1.01",
            capacity=8,
            hasBattery=True,
            function={"scheduler": True},
            hardwareVersion="--",
            managerVersion="1.28",
            batteryList=[dict(entry) for entry in FOX_SINGLE_PACK_BATTERY_LIST],
            productType="KH",
            status=1,
        ),
        "PVONLY1": {"hasPV": True, "hasBattery": False, "capacity": 5.0, "deviceType": "S1-5.0", "function": {}},
    }
    # {deviceSN: {SettingName: <what get_device_setting() stored>}}: WorkMode is get_device_setting()'s
    # own docstring sample; ExportLimit is the value update_settings_from_schedule() derives
    device_settings = {"BATT001": {"ExportLimit": {"value": 12000.0}, "WorkMode": {"enumList": ["PeakShaving", "Feedin", "SelfUse"], "unit": "", "precision": 1.0, "value": "SelfUse"}}, "PVONLY1": {}}
    return device_list, device_detail, device_settings


def _fox_discovery_api(my_predbat):
    """A FoxAPI carrying the _fox_discovery_devices() fleet."""
    fox = FoxAPI(my_predbat, key="test_key", automatic=False)
    fox.component_name = "fox"
    fox.device_list, fox.device_detail, fox.device_settings = _fox_discovery_devices()
    return fox


def test_fox_build_discovery_describes_each_device(my_predbat):
    """One record per discovered device, with the battery inverter and the PV-only device distinguished."""
    print("**** test_fox_build_discovery_describes_each_device ****")
    fox = _fox_discovery_api(my_predbat)

    report = fox.build_discovery()

    assert report["automatic"] is False, "the report carries the component's automatic flag, whatever it is"
    by_id = {record["device_id"]: record for record in report["inverters"]}
    assert set(by_id) == {"fox:BATT001", "fox:PVONLY1"}, by_id

    battery = by_id["fox:BATT001"]
    assert battery["inverter_type"] == "FoxCloud", "inverter_type is an INVERTER_DEF key - the one Fox's own automatic_config() writes"
    assert sorted(battery["functions"]) == ["battery", "solar"]
    assert battery["hardware_ids"] == {"serial": "BATT001"}
    assert battery["info"]["model"] == "KH8"
    assert battery["info"]["product_type"] == "KH"
    # Fox's per-board versions flattened into one string, board names sorted, as GE Cloud does;
    # the empty afciVersion and the placeholder hardwareVersion "--" are not firmware
    assert battery["info"]["firmware"] == "manager 1.28 master 1.34 slave 1.01", battery["info"]
    assert battery["ratings"]["inverter_limit"] == 8000.0
    assert battery["ratings"]["export_limit"] == 12000.0, "the configured ExportLimit, in W"
    assert battery["capabilities"] == FOX_CAPABILITIES, battery["capabilities"]
    assert "flags" not in battery, "thirdPartyGen is not set on this device"

    # The station name is user-authored free text - get_device_list()'s own sample holds a street
    # address - so neither it nor the station and module identifiers may reach a public dump.
    for private in ("2 Example Street", "STATION-0001", "MODULE0001"):
        assert private not in repr(report), f"{private} must never be reported"

    pv = by_id["fox:PVONLY1"]
    assert pv["functions"] == ["solar"], "a device with no battery is solar only"
    assert "inverter_type" not in pv, "a PV-only device is not an inverter Predbat controls"
    # The device's own rating, even though publish_data() publishes 0 on a PV-only device's
    # _inverter_capacity sensor - the catalogue and that sensor agree only for battery devices
    assert pv["ratings"]["inverter_limit"] == 5000.0
    assert "firmware" not in pv.get("info", {}), "no version fields, no firmware"

    # A third-party generator the inverter meters is topology, not something it can do: a flag
    fox.device_detail["BATT001"]["thirdPartyGen"] = True
    battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
    assert battery["flags"] == ["third_party_gen"], battery
    assert "third_party_gen" not in battery["capabilities"], battery["capabilities"]

    # A half-kW model: Fox reports a KH10.5's capacity truncated to 10. capacity_watts() restores
    # the 500 W, so for a battery inverter the catalogue agrees with the _inverter_capacity sensor.
    fox.device_detail["BATT001"].update({"deviceType": "KH10.5", "capacity": 10})
    battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
    assert battery["ratings"]["inverter_limit"] == 10500.0, "a half-kW model must go through capacity_watts(), not capacity * 1000"
    print("PASS: Fox build_discovery describes each discovered device")
    return 0


def test_fox_build_discovery_reports_hybrid_from_the_model(my_predbat):
    """hybrid is False for the AC-coupled AC1/AC3 range, True for the H1/H3/KH hybrids, absent for anything else.

    deviceType and productType are static device detail; each states its own verdict and the record carries the
    one they agree on. A disagreement, or a model neither names, leaves hybrid out - unknown is always safe.
    """
    print("**** test_fox_build_discovery_reports_hybrid_from_the_model ****")
    cases = [
        ("KH as captured", "KH8", "KH", True),
        ("KH half-kW model", "KH10.5", "KH", True),
        ("H1", "H1-3.7-E-G2-WL", None, True),
        ("H3", "H3-10.0-E", None, True),
        ("H3 Pro", "H3-Pro-15.0", None, True),
        ("H1 from productType alone", None, "H1", True),
        ("lower case", "h1-5.0-e", None, True),
        ("AC1", "AC1-5.0-E", None, False),
        ("AC3", "AC3-10.0", "AC3", False),
        ("AC1 from productType alone", None, "AC1", False),
        ("a PV-only string inverter", "S1-5.0", None, "absent"),
        ("an all-in-one names no prefix it knows", "AIO-H3-10.0", None, "absent"),
        ("H1 with a further digit is not H1", "H10-5.0", None, "absent"),
        ("AC1 with a further digit is not AC1", "AC10-5.0", None, "absent"),
        ("KH followed by a letter is not KH", "KHX8", None, "absent"),
        ("an unknown model", "P3-8.0", None, "absent"),
        ("deviceType and productType disagree", "KH8", "AC1", "absent"),
        ("neither field", None, None, "absent"),
    ]
    for label, device_type, product_type, expected in cases:
        fox = _fox_discovery_api(my_predbat)
        detail = fox.device_detail["BATT001"]
        for field, value in (("deviceType", device_type), ("productType", product_type)):
            if value is None:
                detail.pop(field, None)
            else:
                detail[field] = value
        record = {record["device_id"]: record for record in validated_inverters(fox.build_discovery())}["fox:BATT001"]
        actual = record.get("hybrid", "absent")
        assert actual == expected and type(actual) is type(expected), "{}: expected hybrid {!r}, got {!r}".format(label, expected, actual)
    print("PASS: Fox build_discovery reports hybrid from the model")
    return 0


def test_fox_build_discovery_round_trips_through_validate_report(my_predbat):
    """A realistic Fox report survives validate_report() with every field intact.

    validate_report() silently drops any value that does not fit its container - a string in
    ratings, a capital letter in a token, an info string over 64 characters - so a reporter whose
    values are quietly discarded passes its own tests and shows a thinner catalogue in production.
    Built from the fixture taken from Fox's own samples, with thirdPartyGen set so flags is carried
    too, and the GH#4919 AIO alongside it; the container checks at the end keep the equality from
    passing vacuously on a record that populates nothing.
    """
    print("**** test_fox_build_discovery_round_trips_through_validate_report ****")
    from coordinator import validate_report

    fox = _fox_discovery_api(my_predbat)
    fox.device_detail["BATT001"]["thirdPartyGen"] = True
    fox.device_list.append({"deviceSN": "AIO0001"})
    fox.device_detail["AIO0001"] = dict(fox.device_detail["BATT001"], deviceSN="AIO0001", batteryList=[dict(entry, batterySN="AIO0001") for entry in FOX_AIO_BATTERY_LIST], batteryDesignCapacity=10.24)
    report = fox.build_discovery()

    warnings = []
    cleaned = validate_report(report, "fox", warnings.append)

    assert warnings == [], f"validation dropped something: {warnings}"
    assert cleaned["automatic"] is False
    assert len(cleaned["inverters"]) == len(report["inverters"]) == 3, cleaned
    for record, cleaned_record in zip(report["inverters"], cleaned["inverters"]):
        assert cleaned_record == record, f"{record['device_id']} changed in validation:\n  built   {record}\n  cleaned {cleaned_record}"

    by_id = {record["device_id"]: record for record in cleaned["inverters"]}
    battery = by_id["fox:BATT001"]
    # The fixture sets thirdPartyGen beside the device's own PV, so the generator rides in extra_entities
    assert set(battery) == {"device_id", "inverter_type", "composition", "hybrid", "connection", "functions", "capabilities", "flags", "hardware_ids", "info", "ratings", "entities", "extra_entities"}, set(battery)
    assert battery["hybrid"] is True, "a KH is a hybrid"
    assert set(battery["info"]) == {"model", "product_type", "firmware"}, battery["info"]
    assert set(battery["ratings"]) == {"inverter_limit", "export_limit", "battery_capacity_entries", "battery_capacity_serials"}, battery["ratings"]
    assert battery["entities"]["pv_power"]["entity_id"] == "sensor.predbat_fox_batt001_pvpower" and battery["entities"]["export_limit"]["access"] == "r", battery["entities"]
    assert by_id["fox:AIO0001"]["entities"]["export_limit"] == {"value": 99999, "access": "r"}, "no ExportLimit setting: automatic_config()'s 99999 stand-in"
    assert by_id["fox:AIO0001"]["ratings"]["battery_capacity_entries"] == 4 and by_id["fox:AIO0001"]["ratings"]["battery_capacity_serials"] == 1
    print("PASS: Fox's report round-trips through validate_report() with nothing dropped")
    return 0


def _fox_battery_record(my_predbat, battery_list, **detail):
    """BATT001's discovery record with its batteryList (and any other detail fields) replaced."""
    fox = _fox_discovery_api(my_predbat)
    fox.device_detail["BATT001"].update(detail, batteryList=battery_list)
    return {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]


def _fox_battery_facts(record):
    """Every battery-derived rating in a record - whatever the reporter chose to name them."""
    return {name: value for name, value in record.get("ratings", {}).items() if name.startswith("battery")}


def test_fox_build_discovery_battery_ratings_tell_the_aio_bug_from_a_healthy_stack(my_predbat):
    """The battery ratings distinguish the GH#4919 AIO from a healthy system, and never report the known-wrong sum.

    Summing the capacity of every batteryList entry that carries one is wrong for GH#4919's AIO,
    which reports one 10.24 kWh pack as four bmu entries, each claiming 10240 Wh and all carrying
    the inverter's own serial, so that sum is 4x the truth (battery_capacity_wh() corrects for this
    when publish_data() publishes soc_max). Counting entries is no better evidence: the real list is
    a bcu plus the four bmu entries, five in all - exactly what a genuine four-module stack reports,
    whose bmu entries each carry their own serial. Only the serials tell the two apart, so the report
    carries both how many entries carry a capacity and how many distinct serials those entries hold:
    four against one is the GH#4919 signature.

    The healthy four-module stack is the AIO's own entries with a serial per module - the repo holds
    no captured multi-pack sample, so it changes only the one field the ratings claim to read.
    """
    print("**** test_fox_build_discovery_battery_ratings_tell_the_aio_bug_from_a_healthy_stack ****")
    four_module_list = [{"batterySN": "BATT001", "type": "bcu"}] + [{"batterySN": "MODULE{}".format(n), "type": "bmu", "capacity": 10240} for n in range(4)]

    single_pack = _fox_battery_facts(_fox_battery_record(my_predbat, [dict(entry) for entry in FOX_SINGLE_PACK_BATTERY_LIST]))
    aio = _fox_battery_facts(_fox_battery_record(my_predbat, [dict(entry) for entry in FOX_AIO_BATTERY_LIST], batteryDesignCapacity=10.24))
    four_module = _fox_battery_facts(_fox_battery_record(my_predbat, four_module_list))

    assert aio != four_module, f"the GH#4919 AIO must not look like a healthy four-module stack: both report {aio}"
    assert aio == {"battery_capacity_entries": 4, "battery_capacity_serials": 1}, aio
    assert four_module == {"battery_capacity_entries": 4, "battery_capacity_serials": 4}, four_module
    # The bcu and ivu carry no capacity, so one pack is one summed entry - not len(batteryList), 3
    assert single_pack == {"battery_capacity_entries": 1, "battery_capacity_serials": 1}, single_pack
    for facts in (single_pack, aio, four_module):
        assert "battery_kwh" not in facts, "the summed capacity is known to be wrong - do not report it"
        assert 40960 not in facts.values() and 40.96 not in facts.values(), "4 x 10240 Wh is the bug, not a rating"

    # Deliberately not gated on hasBattery: a battery list on a device that says it has no battery
    # is itself worth seeing
    stray = _fox_battery_record(my_predbat, [dict(entry) for entry in FOX_SINGLE_PACK_BATTERY_LIST], hasBattery=False)
    assert "battery" not in stray["functions"]
    assert _fox_battery_facts(stray) == {"battery_capacity_entries": 1, "battery_capacity_serials": 1}, stray
    print("PASS: Fox's battery ratings tell the GH#4919 AIO from a healthy stack")
    return 0


def test_fox_build_discovery_sets_inverter_type_only_where_automatic_config_would(my_predbat):
    """inverter_type is set exactly on the devices automatic_config() counts as inverters.

    automatic_config() configures a device only when hasBattery, function.scheduler and a positive
    capacity all hold, and raises when none does. build_discovery() duplicates that predicate
    rather than sharing it (sharing it would touch the control path), so this pins the copy to the
    source of truth by running the REAL automatic_config() on each case: a device it refuses must
    carry no inverter_type - while still showing its battery in functions, which is the evidence
    a user's dump needs.
    """
    print("**** test_fox_build_discovery_sets_inverter_type_only_where_automatic_config_would ****")
    _, device_detail, device_settings = _fox_discovery_devices()
    cases = {
        "healthy": {},
        "no scheduler": {"function": {"scheduler": False}},
        "no function block": {"function": None},
        "zero capacity": {"capacity": 0},
    }
    for name, change in cases.items():
        detail = dict(device_detail["BATT001"], **change)
        if detail["function"] is None:
            del detail["function"]
        fox = MockFoxAPIWithRequests()
        fox.device_list = [{"deviceSN": "BATT001"}]
        fox.device_detail = {"BATT001": detail}
        fox.device_settings = {"BATT001": device_settings["BATT001"]}

        record = fox.build_discovery()["inverters"][0]
        _run_legacy(fox)
        configured = bool(fox.args_set)

        assert ("inverter_type" in record) == configured, f"{name}: inverter_type {record.get('inverter_type')!r} but automatic_config() configured={configured}"
        assert "battery" in record["functions"], f"{name}: the battery is reported whether or not Predbat can drive it"
        if configured:
            assert record["inverter_type"] == "FoxCloud" and fox.args_set["inverter_type"] == ["FoxCloud"], name
    print("PASS: Fox sets inverter_type exactly where automatic_config() would configure the device")
    return 0


def test_fox_build_discovery_survives_a_capacity_that_is_not_a_number(my_predbat):
    """A capacity that is not a positive number drops the rating, not the whole report.

    capacity_watts() multiplies the raw field by 1000.0, so a non-empty string would raise inside
    build_discovery(); refresh_discovery() would catch that and file nothing for any Fox device.
    The rating is read under the same test drives_it applies: a positive int or float.
    """
    print("**** test_fox_build_discovery_survives_a_capacity_that_is_not_a_number ****")
    for capacity in ("8", "unknown", -8, None):
        fox = _fox_discovery_api(my_predbat)
        fox.device_detail["BATT001"]["capacity"] = capacity

        report = fox.build_discovery()

        by_id = {record["device_id"]: record for record in report["inverters"]}
        assert set(by_id) == {"fox:BATT001", "fox:PVONLY1"}, f"capacity {capacity!r}: every device is still reported"
        battery = by_id["fox:BATT001"]
        assert "inverter_limit" not in battery.get("ratings", {}), f"capacity {capacity!r} is not a rating: {battery.get('ratings')}"
        assert "inverter_type" not in battery, f"capacity {capacity!r}: automatic_config() would not drive this device"
        assert sorted(battery["functions"]) == ["battery", "solar"], "the rest of the record is unaffected"
        assert by_id["fox:PVONLY1"]["ratings"]["inverter_limit"] == 5000.0, "the other device keeps its rating"
    print("PASS: Fox reports every device when a capacity is not a number")
    return 0


def test_fox_build_discovery_matches_export_limit_as_automatic_config_does(my_predbat):
    """The export_limit binding and rating follow the same case-insensitive ExportLimit match automatic_config() uses."""
    print("**** test_fox_build_discovery_matches_export_limit_as_automatic_config_does ****")
    for name in ("ExportLimit", "exportlimit", "EXPORTLIMIT"):
        fox = _fox_discovery_api(my_predbat)
        fox.device_settings["BATT001"] = {name: {"value": 12000.0}}
        battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
        assert battery["entities"]["export_limit"] == {"entity_id": "number.predbat_fox_batt001_setting_exportlimit", "access": "r"}, f"setting {name!r}: {battery['entities'].get('export_limit')}"
        assert battery["ratings"]["export_limit"] == 12000.0, f"setting {name!r}: {battery['ratings']}"

    # The setting is present but carries no number (never read, or read as text): automatic_config()
    # still binds the entity, but there is no configured figure to report
    fox = _fox_discovery_api(my_predbat)
    fox.device_settings["BATT001"] = {"ExportLimit": {"unit": "W"}}
    battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
    assert "entity_id" in battery["entities"]["export_limit"] and "export_limit" not in battery["ratings"], battery

    fox = _fox_discovery_api(my_predbat)
    fox.device_settings["BATT001"] = {"WorkMode": {"value": "SelfUse"}}
    battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
    assert battery["entities"]["export_limit"] == {"value": 99999, "access": "r"}, "no ExportLimit setting: automatic_config()'s 99999 stand-in, not an entity"
    assert "export_limit" not in battery["ratings"], "no ExportLimit setting, no configured export cap"
    print("PASS: Fox matches ExportLimit as automatic_config() does")
    return 0


def test_fox_build_discovery_reports_the_configured_import_limit(my_predbat):
    """import_limit is the device's ImportLimit setting in W - a figure the device reports, so a rating only when it holds a number."""
    print("**** test_fox_build_discovery_reports_the_configured_import_limit ****")
    for name in ("ImportLimit", "importlimit"):
        fox = _fox_discovery_api(my_predbat)
        fox.device_settings["BATT001"][name] = {"value": 9000.0, "unit": "W"}
        battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
        assert battery["ratings"]["import_limit"] == 9000.0, f"setting {name!r}: {battery['ratings']}"
        assert "import_limit" not in battery["entities"], "automatic_config() binds no import_limit, so the record binds none"

    fox = _fox_discovery_api(my_predbat)
    fox.device_settings["BATT001"]["ImportLimit"] = {"value": "unlimited"}
    battery = {record["device_id"]: record for record in fox.build_discovery()["inverters"]}["fox:BATT001"]
    assert "import_limit" not in battery["ratings"], "a value that is not a number is not a rating"
    assert "import_limit" not in {record["device_id"]: record for record in _fox_discovery_api(my_predbat).build_discovery()["inverters"]}["fox:BATT001"]["ratings"], "no setting, no rating"
    print("PASS: Fox reports the configured import limit")
    return 0


def _fox_driven_api(my_predbat, settings=None, **detail):
    """A FoxAPI carrying only BATT001 from _fox_discovery_devices() - one driven inverter - with detail fields (and optionally its settings) replaced."""
    fox = _fox_discovery_api(my_predbat)
    fox.device_list = fox.device_list[:1]
    fox.device_detail = {"BATT001": dict(fox.device_detail["BATT001"], **detail)}
    fox.device_settings = {"BATT001": fox.device_settings["BATT001"] if settings is None else settings}
    return fox


def test_fox_build_discovery_record_rebuilds_the_foxcloud_row(my_predbat):
    """Completeness: the driven device's record alone rebuilds INVERTER_DEF["FoxCloud"] - no row as a base."""
    print("**** test_fox_build_discovery_record_rebuilds_the_foxcloud_row ****")
    records = validated_inverters(_fox_driven_api(my_predbat).build_discovery())
    driven = [record for record in records if record.get("inverter_type")]
    assert len(driven) == 1, records
    for record in driven:
        assert_definition_complete(record, FoxAPI.WRITE_AND_POLL_SLEEP)
    print("PASS: Fox's record rebuilds the FoxCloud row")
    return 0


def _run_legacy(fox):
    """Record the previous automatic configuration in fox.args_set, as automatic_config() wrote it with set_arg.

    automatic_config() now opts in to the discovery coordinator; the old plan's decisions live on in _legacy_bindings(),
    which check_automatic_config() compares against, so these tests check that.
    """
    for key, value in fox._legacy_bindings().items():
        fox.set_arg(key, value)


def _capture_legacy(fox):
    """The previous automatic configuration, {setting: value}, as capture_automatic_config() captured it from automatic_config()."""
    return dict(fox._legacy_bindings())


def test_fox_driven_serials_match_the_legacy_batteries(my_predbat):
    """_driven_serials() names the devices the previous automatic configuration drove, in its list order."""
    print("**** test_fox_driven_serials_match_the_legacy_batteries ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = _fox_discovery_api(my_predbat)
    fox.device_list = [device_list[1], device_list[0], {"deviceSN": "BATT002"}]
    fox.device_detail["BATT002"] = dict(device_detail["BATT001"], deviceSN="BATT002")
    fox.device_settings["BATT002"] = {}
    assert fox._driven_serials() == ["BATT001", "BATT002"], fox._driven_serials()
    legacy = fox._legacy_bindings()["soc_percent"]
    assert legacy == ["sensor.predbat_fox_{}_soc".format(serial.lower()) for serial in fox._driven_serials()], legacy
    fox.device_detail["BATT002"]["function"] = {"scheduler": False}
    assert fox._driven_serials() == ["BATT001"], fox._driven_serials()
    print("PASS: _driven_serials() matches the legacy battery list")
    return 0


def test_fox_build_discovery_record_agrees_with_automatic_config(my_predbat):
    """Agreement both ways: the record binds exactly what the real automatic_config() binds for the device.

    Run over each shape automatic_config() treats differently: an ExportLimit setting or the 99999
    stand-in, the device's own PV, no PV at all (the [0] stand-ins), a metered third-party generator
    with and without the device's own PV, and fox_automatic_ignore_pv. The summed settings are checked
    whole too (assert_summed_settings_agree), so a second entry - the metered generator beside the
    device's own PV - is held to the record's extra_entities. The last case is the user's opt-out,
    not a fact about the device (spec D11): automatic_config() binds no PV, while the record still
    carries it, so pv_power and pv_today are the only settings allowed beyond what was bound.
    """
    print("**** test_fox_build_discovery_record_agrees_with_automatic_config ****")
    cases = {
        "own pv and an export limit": ({}, None, False),
        "no ExportLimit setting": ({}, {"WorkMode": {"value": "SelfUse"}}, False),
        "no pv": ({"hasPV": False}, None, False),
        "third-party generator, no own pv": ({"hasPV": False, "thirdPartyGen": True}, None, False),
        "third-party generator and own pv": ({"thirdPartyGen": True}, None, False),
        "pv ignored": ({}, None, True),
    }
    for name, (detail, settings, ignore_pv) in cases.items():
        fox = _fox_driven_api(my_predbat, settings=settings, **detail)
        fox.automatic_ignore_pv = ignore_pv
        record = validated_inverters(fox.build_discovery())[0]
        captured = _capture_legacy(fox)
        try:
            assert_record_agrees(record, captured, index=0)
            assert_record_binds_nothing_extra(record, captured, index=0, allowed_extra=("pv_power", "pv_today") if ignore_pv else ())
            assert_summed_settings_agree(validated_inverters(fox.build_discovery()), captured)
        except AssertionError as error:
            raise AssertionError(f"{name}: {error}")
        entities = record["entities"]
        if name == "no pv":
            assert entities["pv_power"] == {"value": 0, "access": "r"} and entities["pv_today"] == {"value": 0, "access": "r"}, entities
        if name == "third-party generator, no own pv":
            assert entities["pv_power"]["entity_id"] == "sensor.predbat_fox_batt001_meterpower2", entities
        if name == "pv ignored":
            assert "pv_power" not in captured and "pv_today" not in captured, "automatic_config() binds no PV setting when told to ignore PV"
            assert entities["pv_power"]["entity_id"] == "sensor.predbat_fox_batt001_pvpower", "the record still describes the device's PV"
    print("PASS: Fox's record agrees with automatic_config()")
    return 0


def test_fox_build_discovery_reports_ct2_generation_as_extra_entities(my_predbat):
    """A driven device with its own PV and a metered third-party generator names the generator's entities as extra_entities."""
    print("**** test_fox_build_discovery_reports_ct2_generation_as_extra_entities ****")
    record = validated_inverters(_fox_driven_api(my_predbat, thirdPartyGen=True).build_discovery())[0]
    assert record["extra_entities"] == {
        "pv_today": [{"entity_id": "sensor.predbat_fox_batt001_feedin2", "access": "r"}],
        "pv_power": [{"entity_id": "sensor.predbat_fox_batt001_meterpower2", "access": "r"}],
    }, record.get("extra_entities")
    assert record["entities"]["pv_today"]["entity_id"] == "sensor.predbat_fox_batt001_pvenergytotal_today", record["entities"]["pv_today"]
    for detail in ({"thirdPartyGen": False}, {"hasPV": False, "thirdPartyGen": True}):
        record = validated_inverters(_fox_driven_api(my_predbat, **detail).build_discovery())[0]
        assert "extra_entities" not in record, (detail, record)
    fox = _fox_discovery_api(my_predbat)
    fox.device_detail["PVONLY1"] = dict(fox.device_detail["PVONLY1"], thirdPartyGen=True)
    pv_only = [record for record in validated_inverters(fox.build_discovery()) if not record.get("inverter_type")]
    assert pv_only and all("extra_entities" not in record for record in pv_only), pv_only
    print("PASS: Fox reports CT2 generation as extra_entities")
    return 0


def test_fox_build_discovery_two_inverters_get_their_own_entities(my_predbat):
    """Two driven inverters give two records whose entity ids differ, each at its own index in automatic_config()'s lists.

    automatic_config() builds its per-device lists over the devices it drives, not over device_list,
    so a PV-only device listed first must not shift the index. battery_temperature_history is the one
    site-wide setting: a single entity, the first driven device's sensor, so it sits on that record only
    (spec D15) - the shared agreement check expects it at index 0 only.
    """
    print("**** test_fox_build_discovery_two_inverters_get_their_own_entities ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = _fox_discovery_api(my_predbat)
    fox.device_list = [device_list[1], device_list[0], {"deviceSN": "BATT002"}]
    fox.device_detail["BATT002"] = dict(device_detail["BATT001"], deviceSN="BATT002")
    fox.device_settings["BATT002"] = {}

    records = validated_inverters(fox.build_discovery())
    driven = [record for record in records if record.get("inverter_type")]
    assert [record["device_id"] for record in driven] == ["fox:BATT001", "fox:BATT002"], records
    entity_ids = [{descriptor["entity_id"] for descriptor in record["entities"].values() if "entity_id" in descriptor} for record in driven]
    assert entity_ids[0] and entity_ids[1] and not entity_ids[0] & entity_ids[1], f"entity ids shared between inverters: {entity_ids[0] & entity_ids[1]}"

    captured = _capture_legacy(fox)
    for index, record in enumerate(driven):
        assert_record_agrees(record, captured, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index)
    assert "battery_temperature_history" in driven[0]["entities"] and "battery_temperature_history" not in driven[1]["entities"]
    print("PASS: two Fox inverters get their own entities")
    return 0


def test_fox_build_discovery_pv_only_device_carries_its_pv(my_predbat):
    """A PV-only device's record carries its pv_power and pv_today - the entities automatic_config() binds for it - and nothing else (spec D12).

    automatic_config() binds a PV-only device's sensors when the battery inverters do not see the PV
    themselves; here BATT001 has no PV of its own, so PVONLY1's sensors are the ones bound. The record
    is still not an inverter Predbat drives: no inverter_type, no capabilities.
    """
    print("**** test_fox_build_discovery_pv_only_device_carries_its_pv ****")
    fox = _fox_discovery_api(my_predbat)
    fox.device_detail["BATT001"]["hasPV"] = False
    pv = {record["device_id"]: record for record in validated_inverters(fox.build_discovery())}["fox:PVONLY1"]
    captured = _capture_legacy(fox)

    assert "inverter_type" not in pv and "capabilities" not in pv, pv
    assert pv["entities"] == {
        "pv_power": {"entity_id": "sensor.predbat_fox_pvonly1_pvpower", "access": "r"},
        "pv_today": {"entity_id": "sensor.predbat_fox_pvonly1_pvenergytotal_today", "access": "r"},
    }, pv["entities"]
    assert pv["entities"]["pv_power"]["entity_id"] in captured["pv_power"] and pv["entities"]["pv_today"]["entity_id"] in captured["pv_today"], captured
    print("PASS: a Fox PV-only device carries its PV")
    return 0


def test_fox_build_discovery_claims_no_controls_for_a_device_it_does_not_drive(my_predbat):
    """A device Fox does not drive claims no controls: no capabilities, and entities only for what automatic_config() can bind for it.

    A PV-only device carries just its PV (spec D12). A device whose detail has not been read yet, and a
    battery inverter automatic_config() refuses (no scheduler), carry no entities at all:
    automatic_config() binds nothing for either - a refused battery device is never a PV source to it,
    whatever its hasPV says.
    """
    print("**** test_fox_build_discovery_claims_no_controls_for_a_device_it_does_not_drive ****")
    _, device_detail, device_settings = _fox_discovery_devices()
    fox = _fox_discovery_api(my_predbat)
    fox.device_list += [{"deviceSN": "UNREAD1"}, {"deviceSN": "REFUSED1"}]
    fox.device_detail["REFUSED1"] = dict(device_detail["BATT001"], deviceSN="REFUSED1", function={"scheduler": False})
    fox.device_settings["REFUSED1"] = dict(device_settings["BATT001"])

    by_id = {record["device_id"]: record for record in validated_inverters(fox.build_discovery())}
    for device_id in ("fox:PVONLY1", "fox:UNREAD1", "fox:REFUSED1"):
        record = by_id[device_id]
        assert "inverter_type" not in record and "capabilities" not in record, f"{device_id} is not driven, so it claims no controls: {record}"
    assert set(by_id["fox:PVONLY1"]["entities"]) == {"pv_power", "pv_today"}, by_id["fox:PVONLY1"]
    assert "entities" not in by_id["fox:UNREAD1"] and "entities" not in by_id["fox:REFUSED1"], (by_id["fox:UNREAD1"], by_id["fox:REFUSED1"])
    assert by_id["fox:BATT001"]["capabilities"] == FOX_CAPABILITIES and by_id["fox:BATT001"]["entities"], by_id["fox:BATT001"]
    print("PASS: Fox claims no controls for a device it does not drive")
    return 0


def test_fox_build_discovery_returns_none_before_discovery(my_predbat):
    """With no devices found yet there is nothing to describe, so nothing is reported."""
    print("**** test_fox_build_discovery_returns_none_before_discovery ****")
    fox = FoxAPI(my_predbat, key="test_key", automatic=False)
    fox.device_list = []

    assert fox.build_discovery() is None, "an empty device list means 'ask me again later', not an empty report"
    print("PASS: Fox reports nothing before it has discovered anything")
    return 0


def test_fox_run_reports_discovery_and_survives_a_failure(my_predbat):
    """The real run() files a report on every cycle, and a broken build_discovery() cannot degrade Fox.

    Drives FoxAPI.run() itself rather than calling refresh_discovery() directly - the same reason
    the GE Cloud discovery tests call the real run() (see _discovery_component() in
    test_ge_cloud.py). A direct call passes whether or not run() ever makes it: a call placed
    inside `if first and self.automatic:` (automatic is False here), inside an `if first:` block,
    or after an early return would all go unnoticed. MockFoxAPIWithRunTracking stubs only the
    network-facing calls run() makes, exactly as the test_run_* tests above use it, and its stubs
    leave device_detail/device_settings alone, so the fixture seeded here is what run() reports.

    The second cycle is first=False with a device added, so a call confined to the first cycle
    fails it. The third cycle's build raises: run() must still succeed, had_errors must stay
    unset (it would suppress record_status() - see ComponentBase.refresh_discovery()), and the
    last filed report must stand.
    """
    print("**** test_fox_run_reports_discovery_and_survives_a_failure ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = MockFoxAPIWithRunTracking()
    fox.automatic = False
    fox.device_list = [device_list[0]]
    fox.device_detail = {"BATT001": device_detail["BATT001"]}
    fox.device_settings = {"BATT001": device_settings["BATT001"]}
    reports = []
    fox.report_discovery = lambda report: reports.append(report)

    assert run_async(fox.run(0, first=True)) is True
    assert len(reports) == 1, f"the first run() cycle should file a report, got {len(reports)}"
    assert [record["device_id"] for record in reports[0]["inverters"]] == ["fox:BATT001"], reports[0]

    # A second device appears; the next ordinary cycle must re-file the grown report
    fox.device_list.append(device_list[1])
    fox.device_detail["PVONLY1"] = device_detail["PVONLY1"]
    assert run_async(fox.run(60, first=False)) is True
    assert len(reports) == 2, f"a first=False cycle must re-file a report that has moved on, got {len(reports)}"
    assert {record["device_id"] for record in reports[1]["inverters"]} == {"fox:BATT001", "fox:PVONLY1"}, reports[1]

    fox.build_discovery = MagicMock(side_effect=Exception("boom"))
    assert run_async(fox.run(120, first=False)) is True, "a discovery failure must not fail run()"
    assert not getattr(fox.base, "had_errors", False), "a discovery failure must never set had_errors - that suppresses record_status()"
    assert len(reports) == 2 and fox._discovery_report == reports[1], "a failed build must leave the last filed report standing"
    print("PASS: Fox's run() reports on every cycle and contains a reporter failure")
    return 0


def test_fox_run_reports_discovery_when_nothing_qualifies(my_predbat):
    """A first cycle with no device Predbat can drive files its report, warns, and raises nothing.

    With fox_automatic: true and a battery inverter whose function.scheduler is False, the previous
    automatic_config() raised ValueError out of run() on every retry. Now Fox opts in to the coordinator and warns:
    the record still shows the battery it cannot drive, and Predbat itself stops only when no source configures any
    inverter. The REAL automatic_config() is bound here (MockFoxAPIWithRunTracking stubs it out).
    """
    print("**** test_fox_run_reports_discovery_when_nothing_qualifies ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = MockFoxAPIWithRunTracking()
    fox.automatic = True
    fox.automatic_config = FoxAPI.automatic_config.__get__(fox)
    fox.automatic_unavailable_warned = False
    fox.device_list = [device_list[0]]
    fox.device_detail = {"BATT001": dict(device_detail["BATT001"], function={"scheduler": False})}
    fox.device_settings = {"BATT001": device_settings["BATT001"]}
    reports = []
    fox.report_discovery = lambda report: reports.append(report)
    fox.allow_automatic_config = lambda **kwargs: True

    assert run_async(fox.run(0, first=True)) is True
    assert len(reports) == 1, f"the first cycle must file a report, got {len(reports)}"
    record = reports[0]["inverters"][0]
    assert record["device_id"] == "fox:BATT001" and "battery" in record["functions"] and "inverter_type" not in record, record
    warns = [line for line in fox.log_messages if line.startswith("Warn: Fox API: no device is a battery inverter Predbat can drive")]
    assert len(warns) == 1, fox.log_messages
    print("PASS: Fox files its report and warns when nothing qualifies")
    return 0


def _fox_opt_in_recorder(fox, answer=True):
    """Replace allow_automatic_config and refresh_discovery on fox with recorders: (opt-in calls, refresh count list)."""
    calls = []
    refreshes = []

    def allow(**kwargs):
        """Record the opt-in arguments and give the coordinator's answer."""
        calls.append(kwargs)
        return answer

    fox.allow_automatic_config = allow
    fox.refresh_discovery = lambda: refreshes.append(1)
    fox.automatic_unavailable_warned = False
    return calls, refreshes


def _fox_driven_mock(**detail):
    """A MockFoxAPIWithRequests driving one battery inverter (BATT001) with fox_automatic on, detail fields replaced."""
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = MockFoxAPIWithRequests()
    fox.automatic = True
    fox.device_list = [device_list[0]]
    fox.device_detail = {"BATT001": dict(device_detail["BATT001"], **detail)}
    fox.device_settings = {"BATT001": device_settings["BATT001"]}
    return fox


def test_fox_automatic_config_opts_in(my_predbat):
    """automatic_config() opts in with no skipped settings and export_limit kept, files the report, and writes no arg."""
    print("**** test_fox_automatic_config_opts_in ****")
    fox = _fox_driven_mock()
    calls, refreshes = _fox_opt_in_recorder(fox)
    run_async(fox.automatic_config())
    # BATT001 has PV of its own, so PV-only devices are left out, as #2943 left them out
    assert calls == [{"skip_settings": (), "keep_user_settings": ("export_limit",), "include_pv_only": False}], calls
    assert refreshes == [1], refreshes
    assert fox.args_set == {}, fox.args_set
    print("PASS: Fox opts in to the coordinator")
    return 0


def test_fox_automatic_config_ignore_pv_skips_pv(my_predbat):
    """fox_automatic_ignore_pv leaves pv_today and pv_power to apps.yaml."""
    print("**** test_fox_automatic_config_ignore_pv_skips_pv ****")
    fox = _fox_driven_mock()
    fox.automatic_ignore_pv = True
    calls, _ = _fox_opt_in_recorder(fox)
    run_async(fox.automatic_config())
    assert calls[0]["skip_settings"] == ("pv_today", "pv_power"), calls
    print("PASS: fox_automatic_ignore_pv skips the PV settings")
    return 0


def test_fox_automatic_config_nothing_qualifies_warns(my_predbat):
    """No device Predbat can drive: one Warn, no exception, and still opted in so a later report can configure it."""
    print("**** test_fox_automatic_config_nothing_qualifies_warns ****")
    fox = _fox_driven_mock(function={"scheduler": False})
    calls, refreshes = _fox_opt_in_recorder(fox)
    run_async(fox.automatic_config())
    warns = [line for line in fox.log_messages if line.startswith("Warn: Fox API: no device is a battery inverter Predbat can drive")]
    assert len(warns) == 1, fox.log_messages
    assert len(calls) == 1 and refreshes == [1], (calls, refreshes)
    print("PASS: nothing qualifies warns and still opts in")
    return 0


def test_fox_automatic_config_without_coordinator(my_predbat):
    """With no coordinator to opt in to, one Warn says nothing is configured - once, however often it runs."""
    print("**** test_fox_automatic_config_without_coordinator ****")
    fox = _fox_driven_mock()
    _, refreshes = _fox_opt_in_recorder(fox, answer=False)
    run_async(fox.automatic_config())
    run_async(fox.automatic_config())
    line = "Warn: Fox API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"
    assert fox.log_messages.count(line) == 1, fox.log_messages
    assert refreshes == [], refreshes
    print("PASS: no coordinator warns once")
    return 0


def test_fox_run_opts_in_before_first_report(my_predbat):
    """run() opts in before its first refresh_discovery(), so the coordinator configures from the first report."""
    print("**** test_fox_run_opts_in_before_first_report ****")
    fox = MockFoxAPIWithRunTracking()
    fox.automatic = True
    fox.device_list = [{"deviceSN": "TEST123"}]
    fox.refresh_discovery = lambda: fox.method_calls.append("refresh_discovery")
    assert run_async(fox.run(0, first=True)) is True
    assert fox.method_calls.index("automatic_config") < fox.method_calls.index("refresh_discovery"), fox.method_calls
    print("PASS: Fox opts in before its first report")
    return 0


def _fox_on_coordinator(my_predbat=None, automatic_ignore_pv=False):
    """A real FoxAPI with fox_automatic on, registered with a real discovery Coordinator (CoordinatorHarness): (base, harness, fox)."""
    from mock_base import CoordinatorHarness, MockBase

    base = MockBase()
    harness = CoordinatorHarness(base)
    fox = FoxAPI(base, key="test_key", automatic=True, automatic_ignore_pv=automatic_ignore_pv)
    fox.component_name = "fox"
    harness.register("fox", fox)
    return base, harness, fox


def test_fox_detail_arrives_after_first_run(my_predbat):
    """A first cycle that has the device list but no detail warns; when detail arrives the coordinator configures the inverter."""
    print("**** test_fox_detail_arrives_after_first_run ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    base, harness, fox = _fox_on_coordinator()
    fox.device_list = [device_list[0]]
    run_async(fox.automatic_config())
    assert any(line.startswith("Warn: Fox API: no device is a battery inverter Predbat can drive") for line in harness.log_lines), harness.log_lines
    assert not [line for line in harness.log_lines if "fox reported no inverter to configure" in line], "one transient, one warning: Fox's own"
    assert not base.args.get("inverter_type"), base.args.get("inverter_type")
    fox.device_detail = {"BATT001": device_detail["BATT001"]}
    fox.device_settings = {"BATT001": device_settings["BATT001"]}
    fox.refresh_discovery()
    assert base.args.get("inverter_type") == ["FoxCloud"], base.args.get("inverter_type")
    assert base.args.get("soc_percent") == ["sensor.predbat_fox_batt001_soc"], base.args.get("soc_percent")
    print("PASS: Fox is configured once its detail arrives")
    return 0


def _fox_configured_site(my_predbat, **detail):
    """A real FoxAPI configured through a real Coordinator from BATT001 (own PV and a metered generator unless detail says otherwise): (base, harness, fox)."""
    device_list, device_detail, device_settings = _fox_discovery_devices()
    base, harness, fox = _fox_on_coordinator(my_predbat)
    fox.device_list = [device_list[0]]
    fox.device_detail = {"BATT001": dict(device_detail["BATT001"], **dict({"thirdPartyGen": True}, **detail))}
    fox.device_settings = {"BATT001": device_settings["BATT001"]}
    run_async(fox.automatic_config())
    assert base.args.get("inverter_type") == ["FoxCloud"], base.args.get("inverter_type")
    return base, harness, fox


def _fox_checker_warns(harness):
    """The Warn lines Fox's checker logged."""
    return [line for line in harness.log_lines if line.startswith("Warn: Fox API: discovery")]


def test_fox_checker_quiet_on_a_matching_site(my_predbat):
    """A site configured through discovery matches the previous automatic configuration: no Warn, one matches line."""
    print("**** test_fox_checker_quiet_on_a_matching_site ****")
    base, harness, fox = _fox_configured_site(my_predbat)
    assert "sensor.predbat_fox_batt001_feedin2" in base.args["pv_today"], base.args["pv_today"]
    assert fox.check_automatic_config([]) == []
    assert _fox_checker_warns(harness) == [], _fox_checker_warns(harness)
    matches = [line for line in harness.log_lines if line.startswith("Fox API: discovery configuration matches the previous automatic configuration")]
    assert len(matches) == 1, harness.log_lines
    print("PASS: Fox checker quiet on a matching site")
    return 0


def test_fox_checker_warns_on_a_changed_slot_setting(my_predbat):
    """A per-inverter setting that differs at the inverter's slot is a Warn naming the slot and both values."""
    print("**** test_fox_checker_warns_on_a_changed_slot_setting ****")
    base, harness, fox = _fox_configured_site(my_predbat)
    base.args["soc_percent"] = ["sensor.other"]
    warnings = fox.check_automatic_config([])
    assert warnings == ["Warn: Fox API: discovery set soc_percent[0] to sensor.other, the previous automatic configuration would set sensor.predbat_fox_batt001_soc"], warnings
    print("PASS: Fox checker warns on a changed slot setting")
    return 0


def test_fox_checker_warns_on_missing_generation(my_predbat):
    """A summed entity the previous configuration counted and discovery does not is a Warn naming the setting and the entity."""
    print("**** test_fox_checker_warns_on_missing_generation ****")
    base, harness, fox = _fox_configured_site(my_predbat)
    base.args["pv_today"] = [entity for entity in base.args["pv_today"] if entity != "sensor.predbat_fox_batt001_feedin2"]
    warnings = fox.check_automatic_config([])
    assert len(warnings) == 1 and "pv_today" in warnings[0] and "sensor.predbat_fox_batt001_feedin2" in warnings[0], warnings
    print("PASS: Fox checker warns on missing generation")
    return 0


def test_fox_checker_warns_on_double_counting(my_predbat):
    """A summed entity discovery lists twice is a Warn: it is counted twice."""
    print("**** test_fox_checker_warns_on_double_counting ****")
    base, harness, fox = _fox_configured_site(my_predbat)
    base.args["pv_today"] = list(base.args["pv_today"]) + ["sensor.predbat_fox_batt001_pvenergytotal_today"]
    warnings = fox.check_automatic_config([])
    assert len(warnings) == 1 and "counted twice" in warnings[0] and "sensor.predbat_fox_batt001_pvenergytotal_today" in warnings[0], warnings
    print("PASS: Fox checker warns on double counting")
    return 0


def test_fox_checker_ignores_extra_pv_and_zero_stand_ins(my_predbat):
    """A PV-only device is counted exactly as the previous rule counted it (#2943), and zero stand-ins are not differences."""
    print("**** test_fox_checker_ignores_extra_pv_and_zero_stand_ins ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    base, harness, fox = _fox_on_coordinator(my_predbat)
    fox.device_list = list(device_list[:2])
    fox.device_detail = dict(device_detail)
    fox.device_settings = dict(device_settings)
    run_async(fox.automatic_config())
    assert not any("pvonly1" in entity for entity in base.args["pv_today"]), "every battery has PV: the PV-only device is left out, as #2943 leaves it out"
    assert fox.check_automatic_config([]) == [] and _fox_checker_warns(harness) == [], _fox_checker_warns(harness)
    base, harness, fox = _fox_configured_site(my_predbat, hasPV=False, thirdPartyGen=False)
    assert fox._legacy_bindings()["pv_today"] == [0], fox._legacy_bindings()["pv_today"]
    assert fox.check_automatic_config([]) == [] and _fox_checker_warns(harness) == [], _fox_checker_warns(harness)
    print("PASS: Fox checker ignores extra PV and zero stand-ins")
    return 0


def test_fox_checker_never_raises(my_predbat):
    """A failure inside the comparison is one Info line and no Warn."""
    print("**** test_fox_checker_never_raises ****")
    base, harness, fox = _fox_configured_site(my_predbat)

    def broken():
        """Stand in for a _legacy_bindings() that fails."""
        raise RuntimeError("boom")

    fox._legacy_bindings = broken
    assert fox.check_automatic_config([]) == []
    assert "Info: Fox API: could not compare the discovery configuration with the previous automatic configuration: boom" in harness.log_lines, harness.log_lines
    print("PASS: Fox checker never raises")
    return 0


def _fox_export_site(my_predbat, apps_yaml=None, serials=("BATT001",), has_setting=True):
    """A real FoxAPI configured through a real Coordinator with apps_yaml and one battery inverter per serial, each a copy of BATT001: (base, harness, fox)."""
    device_list, device_detail, device_settings = _fox_discovery_devices()
    base, harness, fox = _fox_on_coordinator(my_predbat)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    fox.device_list = [dict(device_list[0], deviceSN=serial) for serial in serials]
    fox.device_detail = {serial: dict(device_detail["BATT001"], deviceSN=serial) for serial in serials}
    fox.device_settings = {serial: dict(device_settings["BATT001"]) for serial in serials}
    if not has_setting:
        for settings in fox.device_settings.values():
            del settings["ExportLimit"]
    run_async(fox.automatic_config())
    assert base.args.get("inverter_type") == ["FoxCloud"] * len(serials), base.args.get("inverter_type")
    return base, harness, fox


def test_fox_export_limit_in_apps_yaml_wins(my_predbat):
    """An export_limit apps.yaml gives wins over Fox's own: a single value as written, a list per slot, a slot it gives no value taking the inverter's."""
    print("**** test_fox_export_limit_in_apps_yaml_wins ****")
    own = {serial: "number.predbat_fox_{}_setting_exportlimit".format(serial.lower()) for serial in ("BATT001", "BATT002")}
    one, two = ("BATT001",), ("BATT001", "BATT002")
    cases = [
        ("single value", one, {"export_limit": 3600}, 3600),
        ("zero", one, {"export_limit": 0}, 0),
        ("list", two, {"export_limit": [2000, 1600]}, [2000, 1600]),
        ("zero in a list", two, {"export_limit": [0, 0]}, [0, 0]),
        ("short list", two, {"export_limit": [2000]}, [2000, own["BATT002"]]),
        ("None entry", two, {"export_limit": [None, 1600]}, [own["BATT001"], 1600]),
        ("single value, two inverters", two, {"export_limit": 3600}, 3600),
        ("nothing set", two, {}, [own["BATT001"], own["BATT002"]]),
    ]
    for name, serials, apps_yaml, expected in cases:
        base, harness, fox = _fox_export_site(my_predbat, apps_yaml, serials=serials)
        assert base.args.get("export_limit") == expected, "{}: {}".format(name, base.args.get("export_limit"))
        harness.coordinator.configure()
        assert base.args.get("export_limit") == expected, "{}, second pass: {}".format(name, base.args.get("export_limit"))
    print("PASS: Fox keeps the user's export_limit")
    return 0


def test_fox_export_limit_without_the_setting(my_predbat):
    """A Fox inverter with no ExportLimit setting keeps the user's value rather than the 99999 stand-in, which it gets only with none."""
    print("**** test_fox_export_limit_without_the_setting ****")
    base, harness, fox = _fox_export_site(my_predbat, {"export_limit": 3600}, has_setting=False)
    assert base.args.get("export_limit") == 3600, base.args.get("export_limit")
    base, harness, fox = _fox_export_site(my_predbat, has_setting=False)
    assert base.args.get("export_limit") == [99999], base.args.get("export_limit")
    print("PASS: Fox keeps the user's export_limit over the stand-in")
    return 0


def test_fox_checker_reports_a_kept_export_limit_as_info(my_predbat):
    """A kept export_limit is one Info line per slot the user gave a value, never a Warn, and the options are not re-sent for it."""
    print("**** test_fox_checker_reports_a_kept_export_limit_as_info ****")
    two = ("BATT001", "BATT002")
    for apps_value, kept in ((3600, ["export_limit[0]", "export_limit[1]"]), ([None, 0], ["export_limit[1]"]), (None, [])):
        apps_yaml = {} if apps_value is None else {"export_limit": apps_value}
        base, harness, fox = _fox_export_site(my_predbat, apps_yaml, serials=two)
        assert fox.check_automatic_config([]) == [] and fox.check_automatic_config([]) == []
        assert _fox_checker_warns(harness) == [], (apps_value, _fox_checker_warns(harness))
        infos = [line for line in harness.log_lines if line.startswith("Info: Fox API: export_limit[")]
        assert [line.split()[3] for line in infos] == kept, (apps_value, infos)
        calls, _ = _fox_opt_in_recorder(fox)
        fox._sync_automatic_options()
        assert calls == [], calls
    print("PASS: Fox checker reports a kept export_limit as Info")
    return 0


def test_fox_checker_export_limit_beside_a_manual_inverter(my_predbat):
    """With a manual inverter in slot 0 the Fox one is slot 1: the checker reads apps.yaml at the slot, not at Fox's own index."""
    print("**** test_fox_checker_export_limit_beside_a_manual_inverter ****")
    manual = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.ge_charge_rate"]}
    own = "number.predbat_fox_batt001_setting_exportlimit"
    for given, live, lines in (([5000], [5000, own], []), ([5000, 3000], [5000, 3000], ["Info: Fox API: export_limit[1] keeps your apps.yaml value 3000"])):
        base, harness, fox = _fox_on_coordinator(my_predbat)
        apps_yaml = dict(manual, export_limit=given)
        base.args_from_apps_yaml = copy.deepcopy(apps_yaml)
        base.args.update(copy.deepcopy(apps_yaml))
        device_list, device_detail, device_settings = _fox_discovery_devices()
        fox.device_list = [device_list[0]]
        fox.device_detail = {"BATT001": device_detail["BATT001"]}
        fox.device_settings = {"BATT001": device_settings["BATT001"]}
        run_async(fox.automatic_config())
        assert base.args["inverter_type"] == ["GE", "FoxCloud"] and base.args["export_limit"] == live, (given, base.args["inverter_type"], base.args["export_limit"])
        fox.check_automatic_config([])
        assert [line for line in harness.log_lines if "export_limit" in line and line.startswith(("Info: Fox API", "Warn: Fox API"))] == lines, (given, harness.log_lines)
    print("PASS: Fox checker reads apps.yaml at the slot")
    return 0


def test_fox_checker_single_export_limit_equal_to_the_inverters_own(my_predbat):
    """A single value that equals an inverter's own reading still counts for every inverter: no Warn."""
    print("**** test_fox_checker_single_export_limit_equal_to_the_inverters_own ****")
    two = ("BATT001", "BATT002")
    for value, has_setting in ((99999, False), ("number.predbat_fox_batt002_setting_exportlimit", True), ("number.predbat_fox_batt001_setting_exportlimit", True)):
        base, harness, fox = _fox_export_site(my_predbat, {"export_limit": value}, serials=two, has_setting=has_setting)
        assert fox.check_automatic_config([]) == [] and _fox_checker_warns(harness) == [], (value, _fox_checker_warns(harness))
    print("PASS: Fox checker compares the value in force")
    return 0


def test_fox_checker_export_limit_logs_the_live_value(my_predbat):
    """The kept line gives what is in use, not the apps.yaml text; a kept slot with no live value is a Warn."""
    print("**** test_fox_checker_export_limit_logs_the_live_value ****")
    base, harness, fox = _fox_export_site(my_predbat, {"export_limit": "re:(sensor.my_cap)"})
    base.args["export_limit"] = "sensor.my_cap"
    assert fox.check_automatic_config([]) == []
    assert "Info: Fox API: export_limit[0] keeps your apps.yaml value sensor.my_cap" in harness.log_lines, harness.log_lines
    base.args["export_limit"] = [None]
    warnings = fox.check_automatic_config([])
    assert len(warnings) == 1 and warnings[0].startswith("Warn: Fox API: discovery set export_limit[0] to None"), warnings
    print("PASS: Fox checker logs the live export_limit")
    return 0


def test_fox_export_limit_list_outlives_a_late_or_returning_inverter(my_predbat):
    """A second Fox inverter that joins late, or drops out of a report and returns, gets its own apps.yaml list entry, with no Warn."""
    print("**** test_fox_export_limit_list_outlives_a_late_or_returning_inverter ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    two = ("BATT001", "BATT002")

    def report(fox, serials):
        """Give fox one battery inverter per serial, each a copy of BATT001, and file its report."""
        fox.device_list = [dict(device_list[0], deviceSN=serial) for serial in serials]
        fox.device_detail = {serial: dict(device_detail["BATT001"], deviceSN=serial) for serial in serials}
        fox.device_settings = {serial: dict(device_settings["BATT001"]) for serial in serials}
        fox.refresh_discovery()

    for start in (two[:1], two):
        base, harness, fox = _fox_export_site(my_predbat, {"export_limit": [2000, 1600]}, serials=start)
        for serials in (two[:1], two):
            report(fox, serials)
        assert base.args["export_limit"] == [2000, 1600], (start, base.args["export_limit"])
        assert fox.check_automatic_config([]) == [] and _fox_checker_warns(harness) == [], _fox_checker_warns(harness)
    base, harness, fox = _fox_export_site(my_predbat, {"export_limit": ["re:(sensor.no_such_cap)"]})
    base.args["export_limit"] = [None]
    harness.coordinator.configure()
    assert base.args.get("export_limit") is None, "every entry unset, so no key: {}".format(base.args.get("export_limit"))
    warnings = fox.check_automatic_config([])
    assert len(warnings) == 1 and warnings[0].startswith("Warn: Fox API: discovery set export_limit[0] to None"), warnings
    print("PASS: Fox keeps a late inverter's export_limit")
    return 0


def test_fox_include_pv_only_follows_the_previous_rule(my_predbat):
    """PV-only devices count only while some Fox battery inverter has no PV of its own (#2943), or when Fox drives no battery at all."""
    print("**** test_fox_include_pv_only_follows_the_previous_rule ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = _fox_discovery_api(my_predbat)
    assert fox._include_pv_only() is False, "BATT001 sees its own PV"
    fox.device_detail["BATT001"] = dict(device_detail["BATT001"], hasPV=False)
    assert fox._include_pv_only() is True, "the battery does not see the PV"
    fox.device_list = [device_list[1]]
    assert fox._include_pv_only() is True, "no Fox battery: the PV-only device is the site's Fox generation"
    print("PASS: Fox counts PV-only devices by the previous rule")
    return 0


def test_fox_pv_only_option_follows_the_devices(my_predbat):
    """When a later report changes whether PV-only devices count, Fox re-sends its options and the coordinator follows."""
    print("**** test_fox_pv_only_option_follows_the_devices ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    base, harness, fox = _fox_on_coordinator(my_predbat)
    fox.device_list = [device_list[1]]
    fox.device_detail = {"PVONLY1": device_detail["PVONLY1"]}
    run_async(fox.automatic_config())
    assert harness.coordinator.automatic["fox"]["include_pv_only"] is True
    fox.device_list = list(device_list[:2])
    fox.device_detail = dict(device_detail)
    fox.device_settings = dict(device_settings)
    fox._sync_automatic_options()
    assert harness.coordinator.automatic["fox"]["include_pv_only"] is False
    fox.refresh_discovery()
    assert not any("pvonly1" in entity for entity in base.args["pv_today"]), base.args["pv_today"]
    print("PASS: Fox's PV-only option follows the devices")
    return 0


def test_fox_run_syncs_options_after_the_first_cycle(my_predbat):
    """A later run() re-sends the opt-in options when they have changed, and not otherwise."""
    print("**** test_fox_run_syncs_options_after_the_first_cycle ****")
    fox = MockFoxAPIWithRunTracking()
    fox.automatic = True
    fox.device_list = [{"deviceSN": "TEST123"}]
    calls, _ = _fox_opt_in_recorder(fox)
    fox.refresh_discovery = lambda: None
    fox.automatic_options = {"skip_settings": (), "keep_user_settings": ("export_limit",), "include_pv_only": False}
    run_async(fox.run(120, first=False))
    assert calls == [{"skip_settings": (), "keep_user_settings": ("export_limit",), "include_pv_only": True}], calls
    run_async(fox.run(240, first=False))
    assert len(calls) == 1, calls
    print("PASS: run() re-sends changed options only")
    return 0


def test_fox_automatic_config_solar_only_is_info(my_predbat):
    """Fox with only PV-only devices (solar beside another make's battery) logs Info, not a Warn."""
    print("**** test_fox_automatic_config_solar_only_is_info ****")
    device_list, device_detail, device_settings = _fox_discovery_devices()
    fox = MockFoxAPIWithRequests()
    fox.automatic = True
    fox.device_list = [device_list[1]]
    fox.device_detail = {"PVONLY1": device_detail["PVONLY1"]}
    calls, _ = _fox_opt_in_recorder(fox)
    run_async(fox.automatic_config())
    assert not [line for line in fox.log_messages if line.startswith("Warn:")], fox.log_messages
    assert "Info: Fox API: Fox reports solar only (1 PV device, no battery inverter) - its PV is added to pv_today and pv_power beside your battery inverter" in fox.log_messages, fox.log_messages
    assert calls and calls[0]["include_pv_only"] is True, calls
    print("PASS: Fox solar only is Info")
    return 0


def test_fox_keeps_settings_its_record_never_binds(my_predbat):
    """Fox names no fallback or reset settings: what its record never binds (battery_charge_today, inverter_mode, ...) keeps the user's value by the coordinator's default."""
    print("**** test_fox_keeps_settings_its_record_never_binds ****")
    fox = _fox_driven_mock()
    options = fox._automatic_options()
    assert "fallback_user_settings" not in options and "reset_settings" not in options, options
    print("PASS: Fox leaves settings its record never binds to the coordinator's default")
    return 0


def test_fox_telemetry_observations(my_predbat):
    """Only fields in this response renew; aggregate SoC never hides held battery inputs."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from fox import _sample_time

    fox = MockFoxAPIWithRequests()
    events = []
    fox.base = SimpleNamespace(component_telemetry_observer=events.append)
    endpoint = "/op/v1/device/real/query"
    stamp = "2025-09-14 18:43:09 BST+0100"
    fox.set_mock_response(
        endpoint,
        [
            {
                "deviceSN": "TEST",
                "time": stamp,
                "datas": [
                    {"name": "Battery one", "variable": "soc_1", "value": 40},
                    {"name": "Battery two", "variable": "soc_2", "value": 60},
                ],
            }
        ],
    )
    asyncio.run(fox.get_real_time_data("TEST"))
    assert events[-1]["values"]["SoC"] == 50
    assert "SoC" in events[-1]["updated_fields"]
    assert events[-1]["sample_time"].astimezone(timezone.utc) == datetime(2025, 9, 14, 17, 43, 9, tzinfo=timezone.utc)
    asyncio.run(fox.get_real_time_data("TEST"))
    assert len(events) == 2 and events[0]["sample_time"] == events[1]["sample_time"]
    fox.set_mock_response(endpoint, [{"deviceSN": "TEST", "datas": [{"name": "Battery one", "variable": "soc_1", "value": 80}]}])
    asyncio.run(fox.get_real_time_data("TEST"))
    assert events[-1]["values"]["SoC"] == 70
    assert "SoC" in events[-1]["held_fields"]
    assert events[-1]["sample_time"] is None
    count = len(events)
    for response in (None, {"errno": 1}, [{"deviceSN": "OTHER", "datas": [{"name": "SOC", "variable": "SoC", "value": 50}]}], [{"datas": [{}, {"variable": "SoC", "value": None}]}]):
        fox.set_mock_response(endpoint, response)
        asyncio.run(fox.get_real_time_data("TEST"))
    assert len(events) == count
    for invalid in ("2025-09-14 18:43:09", "2025-09-14 18:43:09 BST+1460", "bad", "2025-09-14 18:43:09 BST+1401"):
        assert _sample_time(invalid) is None
    return False


def test_fox_publish_data_soc_without_observer(my_predbat):
    """publish_data's combined SoC is the rounded mean of the positive soc_* values, replacing any SoC key of another case."""
    print("  - test_fox_publish_data_soc_without_observer")
    fox = MockFoxAPIWithRequests()
    serial = "TEST123456"
    fox.device_list = [{"deviceSN": serial}]
    fox.device_detail[serial] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
    fox.fdpwr_max[serial] = 8000
    fox.fdsoc_min[serial] = 10
    fox.local_schedule[serial] = {}
    fox.device_values[serial] = {
        "soc_1": {"value": 40, "unit": "%", "name": "Battery one"},
        "soc_2": {"value": "60", "unit": "%", "name": "Battery two"},
        "soc_3": {"value": 0, "unit": "%", "name": "Battery three"},
        "SOC": {"value": 99, "unit": "%", "name": "Old"},
    }
    run_async(fox.publish_data())
    values = fox.device_values[serial]
    assert "SOC" not in values
    assert values["SoC"] == {"name": "State of Charge Total", "unit": "%", "value": 50.0}, values["SoC"]
    return False


def test_fox_observed_soc_matches_published_soc(my_predbat):
    """The SoC reported to an observer is the one publish_data publishes, for every kind of soc_* value."""
    from types import SimpleNamespace

    print("  - test_fox_observed_soc_matches_published_soc")
    endpoint = "/op/v1/device/real/query"
    serial = "TEST123456"
    cases = {
        "plain": ([40, "60"], 50.0),
        "zero_ignored": ([40, 60, 0], 50.0),
        "boolean_counts_as_one": ([True, 40], 20.0),
        "infinite_is_accepted": ([float("inf"), 40], float("inf")),
        "nan_ignored": ([float("nan"), 40], 40.0),
        "text_ignored": (["bad", 40], 40.0),
    }
    for label, (socs, expected) in cases.items():
        fox = MockFoxAPIWithRequests()
        events = []
        fox.base = SimpleNamespace(component_telemetry_observer=events.append)
        fox.device_list = [{"deviceSN": serial}]
        fox.device_detail[serial] = {"hasPV": True, "hasBattery": True, "capacity": 8, "function": {}, "deviceType": "KH8", "stationName": "Test", "batteryList": []}
        fox.fdpwr_max[serial] = 8000
        fox.fdsoc_min[serial] = 10
        fox.local_schedule[serial] = {}
        datas = [{"name": "Battery {}".format(index), "variable": "soc_{}".format(index), "value": soc} for index, soc in enumerate(socs, 1)]
        fox.set_mock_response(endpoint, [{"deviceSN": serial, "time": "2025-09-14 18:43:09 BST+0100", "datas": datas}])
        asyncio.run(fox.get_real_time_data(serial))
        assert events, label
        observed = events[-1]["values"]["SoC"]
        run_async(fox.publish_data())
        published = fox.device_values[serial]["SoC"]["value"]
        assert observed == published == expected, (label, observed, published, expected)
    return False


def test_fox_failing_observation_leaves_poll_unchanged(my_predbat):
    """An observation builder that raises is logged by type and cannot change the real-time poll."""
    from types import SimpleNamespace

    print("  - test_fox_failing_observation_leaves_poll_unchanged")
    response = [{"deviceSN": "TEST", "time": "2025-09-14 18:43:09 BST+0100", "datas": [{"name": "Battery one", "variable": "soc_1", "value": 40}]}]
    endpoint = "/op/v1/device/real/query"
    baseline = MockFoxAPIWithRequests()
    baseline.set_mock_response(endpoint, copy.deepcopy(response))
    expected = asyncio.run(baseline.get_real_time_data("TEST"))

    fox = MockFoxAPIWithRequests()
    fox.base = SimpleNamespace(component_telemetry_observer=lambda event: None)
    fox.set_mock_response(endpoint, copy.deepcopy(response))

    def explode(*args):
        raise KeyError("secret-token")

    fox._observe_real_time = explode
    result = asyncio.run(fox.get_real_time_data("TEST"))
    assert result == expected and fox.device_values == baseline.device_values
    logged = "\n".join(str(m) for m in getattr(fox, "log_messages", []))
    assert "telemetry observation failed (KeyError)" in logged and "secret-token" not in logged, logged
    return False


def run_fox_api_tests(my_predbat):
    """
    Run all Fox API tests
    """
    print("Fox API Tests:")

    failed = False
    try:
        # schedules_are_equal tests
        failed |= test_schedules_are_equal_identical(my_predbat)
        failed |= test_schedules_are_equal_different_length(my_predbat)
        failed |= test_schedules_are_equal_different_values(my_predbat)
        failed |= test_schedules_are_equal_different_work_mode(my_predbat)
        failed |= test_schedules_are_equal_different_times(my_predbat)
        failed |= test_schedules_are_equal_both_empty(my_predbat)
        failed |= test_schedules_are_equal_one_empty(my_predbat)
        failed |= test_schedules_are_equal_same_but_different_order(my_predbat)
        failed |= test_schedules_are_equal_missing_key(my_predbat)
        failed |= test_schedules_are_equal_disabled_entries_stripped(my_predbat)

        # validate_schedule tests
        failed |= test_validate_schedule_empty(my_predbat)
        failed |= test_validate_schedule_single_charge_midnight(my_predbat)
        failed |= test_validate_schedule_single_charge_midday(my_predbat)
        failed |= test_validate_schedule_discharge_window(my_predbat)
        failed |= test_validate_schedule_full_day(my_predbat)
        failed |= test_validate_schedule_end_minute_zero(my_predbat)
        failed |= test_minutes_to_schedule_time(my_predbat)
        failed |= test_validate_schedule_multiple_windows(my_predbat)
        failed |= test_validate_schedule_both_charge_and_discharge(my_predbat)
        failed |= test_validate_schedule_discharge_ending_at_midnight(my_predbat)
        failed |= test_validate_schedule_padding_normal(my_predbat)
        failed |= test_validate_schedule_padding_empty(my_predbat)
        failed |= test_validate_schedule_padding_no_target(my_predbat)
        if failed:
            return failed

        # compute_schedule tests
        failed |= test_compute_schedule_scheduler_enabled_charge(my_predbat)
        failed |= test_compute_schedule_scheduler_enabled_discharge(my_predbat)
        failed |= test_compute_schedule_scheduler_disabled_battery_times(my_predbat)
        failed |= test_compute_schedule_both_charge_and_discharge(my_predbat)
        failed |= test_compute_schedule_no_enabled_windows(my_predbat)
        failed |= test_compute_schedule_end_time_midnight(my_predbat)

        # Helper function tests
        failed |= test_end_minute_inclusive_to_exclusive(my_predbat)

        # API endpoint tests with mocked request_get
        failed |= test_api_get_device_list(my_predbat)
        failed |= test_api_get_device_detail(my_predbat)
        failed |= test_capacity_watts_fractional_kw_device_type(my_predbat)
        failed |= test_api_get_device_history(my_predbat)
        failed |= test_api_get_device_history_empty(my_predbat)
        failed |= test_api_get_available_variables(my_predbat)
        failed |= test_api_get_available_variables_empty(my_predbat)
        failed |= test_api_get_device_setting(my_predbat)
        failed |= test_api_get_device_setting_unsupported_applies_default(my_predbat)
        failed |= test_api_get_device_setting_unsupported_no_default_leaves_absent(my_predbat)
        failed |= test_api_get_device_setting_already_marked_unavailable_skips_poll(my_predbat)
        failed |= test_api_set_device_setting(my_predbat)
        failed |= test_api_set_device_setting_unsupported_marks_unavailable(my_predbat)
        failed |= test_api_get_device_settings(my_predbat)
        failed |= test_api_get_device_settings_with_unsupported_setting(my_predbat)
        failed |= test_api_get_device_settings_all_unsupported_still_settles(my_predbat)
        failed |= test_api_get_device_settings_no_battery(my_predbat)
        failed |= test_api_get_device_settings_missing_detail(my_predbat)
        failed |= test_api_get_battery_charging_time(my_predbat)
        failed |= test_api_set_battery_charging_time(my_predbat)
        failed |= test_api_get_scheduler(my_predbat)
        failed |= test_api_get_scheduler_half_kw_capacity(my_predbat)
        failed |= test_api_get_scheduler_still_clamps_bogus_fdpwr(my_predbat)
        failed |= test_api_get_scheduler_v2_evo(my_predbat)
        failed |= test_api_get_scheduler_v2_uses_real_properties(my_predbat)
        failed |= test_api_get_scheduler_derives_settings_from_schedule(my_predbat)
        failed |= test_api_get_scheduler_derives_settings_with_range_from_properties(my_predbat)
        failed |= test_api_get_scheduler_v2_null_groups(my_predbat)
        failed |= test_api_get_scheduler_kh_stays_v1(my_predbat)
        failed |= test_api_get_scheduler_v2_evo_fails(my_predbat)
        failed |= test_api_set_scheduler(my_predbat)
        failed |= test_api_set_scheduler_v3_evo(my_predbat)
        failed |= test_api_set_scheduler_v3_evo_carries_stored_limits(my_predbat)
        failed |= test_api_set_scheduler_kh_stays_v1(my_predbat)
        failed |= test_api_set_scheduler_enabled(my_predbat)
        failed |= test_api_get_real_time_data(my_predbat)
        failed |= test_api_get_device_production_year(my_predbat)
        failed |= test_api_get_device_production_month(my_predbat)
        failed |= test_api_get_device_power_generation(my_predbat)
        failed |= test_api_request_failure(my_predbat)
        failed |= test_api_set_device_setting_failure(my_predbat)
        failed |= test_api_get_battery_charging_time_no_battery(my_predbat)
        failed |= test_api_set_scheduler_no_change(my_predbat)
        failed |= test_api_set_scheduler_disable_when_empty(my_predbat)

        # get_schedule_settings_ha tests
        failed |= test_api_get_schedule_settings_ha(my_predbat)
        failed |= test_api_get_schedule_settings_ha_defaults(my_predbat)
        failed |= test_api_get_schedule_settings_ha_reserve_clamped(my_predbat)
        failed |= test_api_get_schedule_settings_ha_enable_off(my_predbat)
        failed |= test_api_get_schedule_settings_ha_invalid_values(my_predbat)

        # publish_schedule_settings_ha tests
        failed |= test_api_publish_schedule_settings_ha(my_predbat)
        failed |= test_api_publish_schedule_settings_ha_no_battery(my_predbat)
        failed |= test_api_publish_schedule_settings_ha_defaults(my_predbat)
        failed |= test_api_publish_schedule_settings_ha_enable_off(my_predbat)
        failed |= test_api_publish_schedule_settings_ha_invalid_time(my_predbat)

        # HTTP-level request_get_func tests
        failed |= test_request_get_func_auth_error_401(my_predbat)
        failed |= test_request_get_func_auth_error_403(my_predbat)
        failed |= test_request_get_func_rate_limit_429(my_predbat)
        failed |= test_request_get_func_timeout(my_predbat)
        failed |= test_request_get_func_connection_error(my_predbat)
        failed |= test_request_get_func_json_decode_error(my_predbat)
        failed |= test_request_get_func_fox_error_rate_limit(my_predbat)
        failed |= test_request_get_func_fox_error_api_limit(my_predbat)
        failed |= test_request_get_func_fox_error_unsupported(my_predbat)
        failed |= test_request_get_func_fox_error_invalid_param(my_predbat)
        failed |= test_request_get_func_fox_error_comms_issue(my_predbat)
        failed |= test_request_get_func_success(my_predbat)
        failed |= test_request_get_func_unknown_error(my_predbat)

        # request_get / request_get_func tests with MagicMock
        failed |= test_request_get_func_real_success_get(my_predbat)
        failed |= test_request_get_func_real_success_post(my_predbat)
        failed |= test_request_get_func_real_auth_error_401(my_predbat)
        failed |= test_request_get_func_real_rate_limit_429(my_predbat)
        failed |= test_request_get_func_real_fox_errno_rate_limit(my_predbat)
        failed |= test_request_get_func_real_fox_errno_api_limit(my_predbat)
        failed |= test_request_get_func_real_fox_errno_unsupported_42015(my_predbat)
        failed |= test_request_get_func_real_fox_errno_unsupported_non_setting_warns(my_predbat)
        failed |= test_get_device_setting_unsupported_logs_no_warning(my_predbat)
        failed |= test_request_get_func_real_fox_errno_unsupported_44096(my_predbat)
        failed |= test_request_get_func_real_fox_errno_other_leaves_unsupported_false(my_predbat)
        failed |= test_request_get_func_real_connection_error(my_predbat)
        failed |= test_request_get_func_real_timeout(my_predbat)
        failed |= test_request_get_func_real_json_decode_error(my_predbat)
        failed |= test_request_get_real_retry_on_rate_limit(my_predbat)
        failed |= test_request_get_real_no_retry_on_auth_error(my_predbat)
        failed |= test_request_get_real_max_retries(my_predbat)
        failed |= test_request_get_real_post_with_data(my_predbat)
        failed |= test_request_get_rate_limiting_prevents_retry(my_predbat)

        # run() method tests
        failed |= test_run_first_call_with_devices(my_predbat)
        failed |= test_run_first_call_no_devices(my_predbat)
        failed |= test_run_subsequent_call(my_predbat)
        failed |= test_run_settings_refresh_on_age(my_predbat)
        failed |= test_run_settings_refresh_forced_by_stale_cache_version(my_predbat)
        failed |= test_run_stale_cache_version_not_cleared_without_scheduler_success(my_predbat)
        failed |= test_run_realtime_refresh_after_cache_expires(my_predbat)
        failed |= test_fox_poll_seconds_clamped(my_predbat)
        failed |= test_run_realtime_refresh_follows_poll_seconds(my_predbat)
        failed |= test_run_device_list_failure_does_not_mark_cache_fresh(my_predbat)
        failed |= test_run_first_refreshes_device_list_despite_fresh_cache(my_predbat)
        failed |= test_run_new_device_invalidates_detail_cache(my_predbat)
        failed |= test_run_unchanged_device_list_preserves_cache(my_predbat)
        failed |= test_run_with_automatic_config(my_predbat)
        failed |= test_run_without_automatic_config(my_predbat)
        failed |= test_run_midnight_reset(my_predbat)

        # Event handler tests
        failed |= test_apply_service_to_toggle_turn_on(my_predbat)
        failed |= test_apply_service_to_toggle_turn_off(my_predbat)
        failed |= test_apply_service_to_toggle_toggle(my_predbat)
        failed |= test_time_string_to_hour_minute_valid(my_predbat)
        failed |= test_time_string_to_hour_minute_invalid_format(my_predbat)
        failed |= test_time_string_to_hour_minute_invalid_values(my_predbat)
        failed |= test_write_setting_from_event_number(my_predbat)
        failed |= test_write_setting_from_event_select(my_predbat)
        failed |= test_write_battery_schedule_event_reserve(my_predbat)
        failed |= test_write_battery_schedule_event_charge_enable(my_predbat)
        failed |= test_write_battery_schedule_event_time_change(my_predbat)
        failed |= test_write_battery_schedule_event_soc_change(my_predbat)
        failed |= test_write_battery_schedule_event_power_change(my_predbat)
        failed |= test_write_battery_schedule_event_unknown_serial(my_predbat)
        failed |= test_write_battery_schedule_event_reserve_invalid_value(my_predbat)
        failed |= test_write_battery_schedule_event_unknown_direction(my_predbat)
        failed |= test_write_battery_schedule_event_initialize_direction_dict(my_predbat)
        failed |= test_write_battery_schedule_event_soc_invalid_value(my_predbat)
        failed |= test_write_battery_schedule_event_power_invalid_value(my_predbat)
        failed |= test_write_battery_schedule_event_start_time_invalid(my_predbat)
        failed |= test_write_battery_schedule_event_end_time_invalid(my_predbat)
        failed |= test_write_battery_schedule_event_write_trigger(my_predbat)
        failed |= test_write_battery_schedule_event_unknown_attribute(my_predbat)
        failed |= test_write_battery_schedule_event_initialize_local_schedule(my_predbat)
        failed |= test_select_event_setting(my_predbat)
        failed |= test_select_event_battery_schedule(my_predbat)
        failed |= test_number_event_setting(my_predbat)
        failed |= test_number_event_battery_schedule(my_predbat)
        failed |= test_switch_event_battery_schedule(my_predbat)
        failed |= test_switch_event_toggle(my_predbat)

        # publish_data tests
        failed |= test_publish_data_device_info(my_predbat)
        failed |= test_publish_data_device_info_half_kw_capacity(my_predbat)
        failed |= test_publish_data_battery_capacity_duplicate_serials(my_predbat)
        failed |= test_publish_data_battery_soh(my_predbat)
        failed |= test_publish_data_device_values(my_predbat)
        failed |= test_publish_data_device_values_dual_soc(my_predbat)
        failed |= test_publish_data_production_today_and_month_rounded(my_predbat)
        failed |= test_publish_data_device_settings(my_predbat)
        failed |= test_publish_data_workmode_default_publishes_as_select(my_predbat)
        failed |= test_publish_data_derived_export_limit_publishes_as_number(my_predbat)
        failed |= test_publish_data_no_battery_skips_settings(my_predbat)

        # apply_battery_schedule tests
        failed |= test_apply_battery_schedule_charge_only(my_predbat)
        failed |= test_apply_battery_schedule_charge_target_below_reserve(my_predbat)
        failed |= test_apply_battery_schedule_discharge_only(my_predbat)
        failed |= test_apply_battery_schedule_maxsoc_floored_at_device_min(my_predbat)
        failed |= test_scheduler_state_keeps_maxsoc_min(my_predbat)
        failed |= test_apply_battery_schedule_both_enabled(my_predbat)
        failed |= test_apply_battery_schedule_neither_enabled(my_predbat)
        failed |= test_apply_battery_schedule_limited_charge_power_sent_to_api(my_predbat)

        # Freeze export (Feedin work mode) tests - #5022
        failed |= test_apply_battery_schedule_freeze_export_feedin_baseline(my_predbat)
        failed |= test_apply_battery_schedule_demand_keeps_selfuse_baseline(my_predbat)
        failed |= test_apply_battery_schedule_zero_rates_keep_selfuse_baseline(my_predbat)
        failed |= test_apply_battery_schedule_freeze_export_gaps_around_future_charge(my_predbat)
        failed |= test_write_battery_schedule_event_power_change_applies_schedule(my_predbat)
        failed |= test_write_battery_schedule_event_charge_power_restore_reaches_charge_group(my_predbat)
        failed |= test_stale_scheduler_read_does_not_overwrite_a_recent_write(my_predbat)
        failed |= test_stale_scheduler_read_does_not_skip_the_write_that_ends_a_freeze(my_predbat)
        failed |= test_scheduler_read_is_trusted_once_the_write_window_has_passed(my_predbat)
        failed |= test_scheduler_write_not_applied_marks_fox_unhealthy(my_predbat)
        failed |= test_scheduler_write_applied_with_normalised_fields_stays_healthy(my_predbat)
        failed |= test_scheduler_unapplied_clears_once_a_write_lands(my_predbat)
        failed |= test_scheduler_read_inside_stale_window_is_not_judged(my_predbat)
        failed |= test_run_reads_scheduler_back_after_a_write(my_predbat)
        failed |= test_run_does_not_read_scheduler_back_inside_stale_window(my_predbat)
        failed |= test_run_reads_scheduler_back_at_most_once_an_hour(my_predbat)

        # --config credential loading tests
        failed |= test_merge_fox_credentials_from_config(my_predbat)
        failed |= test_merge_fox_credentials_command_line_wins(my_predbat)
        failed |= test_merge_fox_credentials_inverter_sn_list(my_predbat)
        failed |= test_merge_fox_credentials_oauth(my_predbat)
        failed |= test_fox_cli_credential_keys_match_component(my_predbat)
        failed |= test_merge_fox_credentials_supabase(my_predbat)
        failed |= test_merge_fox_credentials_reports_what_it_used(my_predbat)

        # compute_schedule charge-rate power fix tests (issue #3610)
        failed |= test_compute_schedule_charge_power_reads_slot_fdpwr(my_predbat)
        failed |= test_compute_schedule_discharge_missing_fdpwr_defaults_to_max(my_predbat)

        # automatic_config tests
        failed |= test_automatic_config_single_battery(my_predbat)
        failed |= test_automatic_config_multiple_batteries(my_predbat)
        failed |= test_automatic_config_battery_and_pv_inverter(my_predbat)
        failed |= test_automatic_config_no_scheduler_error(my_predbat)
        failed |= test_automatic_config_custom_prefix(my_predbat)
        failed |= test_automatic_config_does_not_wire_inverter_mode(my_predbat)
        failed |= test_automatic_config_export_limit_all_devices(my_predbat)
        failed |= test_automatic_config_export_limit_some_devices(my_predbat)
        failed |= test_automatic_config_export_limit_no_devices(my_predbat)
        failed |= test_automatic_config_export_limit_case_insensitive(my_predbat)
        failed |= test_automatic_config_pv_ignore_enabled(my_predbat)
        failed |= test_automatic_config_pv_ignore_disabled(my_predbat)
        failed |= test_automatic_config_third_party_gen(my_predbat)
        failed |= test_automatic_config_battery_only_no_third_party(my_predbat)
        failed |= test_automatic_config_third_party_gen_with_own_pv(my_predbat)

        # Rate limiting tests
        failed |= test_fox_rate_limiting_normal_operation(my_predbat)
        failed |= test_fox_rate_limiting_exceeds_threshold(my_predbat)
        failed |= test_fox_rate_limiting_re_enables(my_predbat)
        failed |= test_fox_rate_limiting_midnight_reset(my_predbat)
        failed |= test_fox_rate_limiting_30min_floor(my_predbat)
        failed |= test_fox_rate_limiting_variable_pattern(my_predbat)

        # Discovery catalogue tests
        failed |= test_fox_build_discovery_describes_each_device(my_predbat)
        failed |= test_fox_build_discovery_reports_hybrid_from_the_model(my_predbat)
        failed |= test_fox_build_discovery_round_trips_through_validate_report(my_predbat)
        failed |= test_fox_build_discovery_battery_ratings_tell_the_aio_bug_from_a_healthy_stack(my_predbat)
        failed |= test_fox_build_discovery_sets_inverter_type_only_where_automatic_config_would(my_predbat)
        failed |= test_fox_build_discovery_survives_a_capacity_that_is_not_a_number(my_predbat)
        failed |= test_fox_build_discovery_matches_export_limit_as_automatic_config_does(my_predbat)
        failed |= test_fox_build_discovery_reports_the_configured_import_limit(my_predbat)
        failed |= test_fox_build_discovery_record_rebuilds_the_foxcloud_row(my_predbat)
        failed |= test_fox_build_discovery_record_agrees_with_automatic_config(my_predbat)
        failed |= test_fox_driven_serials_match_the_legacy_batteries(my_predbat)
        failed |= test_fox_build_discovery_reports_ct2_generation_as_extra_entities(my_predbat)
        failed |= test_fox_build_discovery_two_inverters_get_their_own_entities(my_predbat)
        failed |= test_fox_build_discovery_pv_only_device_carries_its_pv(my_predbat)
        failed |= test_fox_build_discovery_claims_no_controls_for_a_device_it_does_not_drive(my_predbat)
        failed |= test_fox_build_discovery_returns_none_before_discovery(my_predbat)
        failed |= test_fox_run_reports_discovery_and_survives_a_failure(my_predbat)
        failed |= test_fox_run_reports_discovery_when_nothing_qualifies(my_predbat)
        failed |= test_fox_automatic_config_opts_in(my_predbat)
        failed |= test_fox_automatic_config_ignore_pv_skips_pv(my_predbat)
        failed |= test_fox_automatic_config_nothing_qualifies_warns(my_predbat)
        failed |= test_fox_automatic_config_without_coordinator(my_predbat)
        failed |= test_fox_run_opts_in_before_first_report(my_predbat)
        failed |= test_fox_detail_arrives_after_first_run(my_predbat)
        failed |= test_fox_checker_quiet_on_a_matching_site(my_predbat)
        failed |= test_fox_checker_warns_on_a_changed_slot_setting(my_predbat)
        failed |= test_fox_checker_warns_on_missing_generation(my_predbat)
        failed |= test_fox_checker_warns_on_double_counting(my_predbat)
        failed |= test_fox_checker_ignores_extra_pv_and_zero_stand_ins(my_predbat)
        failed |= test_fox_checker_never_raises(my_predbat)
        failed |= test_fox_export_limit_in_apps_yaml_wins(my_predbat)
        failed |= test_fox_export_limit_without_the_setting(my_predbat)
        failed |= test_fox_checker_reports_a_kept_export_limit_as_info(my_predbat)
        failed |= test_fox_checker_export_limit_beside_a_manual_inverter(my_predbat)
        failed |= test_fox_checker_export_limit_logs_the_live_value(my_predbat)
        failed |= test_fox_checker_single_export_limit_equal_to_the_inverters_own(my_predbat)
        failed |= test_fox_export_limit_list_outlives_a_late_or_returning_inverter(my_predbat)
        failed |= test_fox_include_pv_only_follows_the_previous_rule(my_predbat)
        failed |= test_fox_pv_only_option_follows_the_devices(my_predbat)
        failed |= test_fox_run_syncs_options_after_the_first_cycle(my_predbat)
        failed |= test_fox_automatic_config_solar_only_is_info(my_predbat)
        failed |= test_fox_keeps_settings_its_record_never_binds(my_predbat)

        # Observation tests last, so a failure in them cannot hide the tests above
        failed |= test_fox_publish_data_soc_without_observer(my_predbat)
        failed |= test_fox_telemetry_observations(my_predbat)
        failed |= test_fox_observed_soc_matches_published_soc(my_predbat)
        failed |= test_fox_failing_observation_leaves_poll_unchanged(my_predbat)
    except Exception as e:
        print(f"ERROR: Fox API test failed with exception: {e}")
        import traceback

        traceback.print_exc()
        failed = True

    return failed
