# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init
# fmt: on

from carbon import CarbonAPI
import aiohttp
from unittest.mock import MagicMock, patch
import asyncio
from datetime import datetime, timezone, timedelta
from const import TIME_FORMAT_HA
from tests.test_infra import run_async, create_aiohttp_mock_response, create_aiohttp_mock_session


class MockCarbonAPI(CarbonAPI):
    """Mock CarbonAPI class for testing without ComponentBase dependencies"""

    def __init__(self):
        # Don't call parent __init__ to avoid ComponentBase
        self.postcode = "BS16 1AB"
        self.automatic = False
        self.last_fetch_error = None
        self.failing_since = None
        self.failure_streak = 0
        self.polls_to_skip = 0
        self.published_slot = None
        self.api_started = True
        self.failures_total = 0
        self.last_updated_timestamp = None
        self.carbon_data_points = []
        self.dashboard_items = {}
        self.log_messages = []
        self.config_args = {}
        self.prefix = "predbat"
        self.local_tz = timezone.utc
        self._now_utc = datetime.now(timezone.utc)
        self._last_updated_time = None

    @property
    def now_utc(self):
        return self._now_utc

    def log(self, message):
        self.log_messages.append(message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes, "app": app}

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        """Read back a published sensor's state, as Predbat's state cache would."""
        item = self.dashboard_items.get(entity_id)
        return item["state"] if item else default

    def update_success_timestamp(self):
        self._last_updated_time = datetime.now(timezone.utc)

    def last_updated_time(self):
        return self._last_updated_time

    def set_arg(self, arg, value):
        """Mock set_arg for automatic_config"""
        self.config_args[arg] = value


# Mock API response data (minimal structure from real API)
MOCK_CARBON_API_RESPONSE = {
    "data": {
        "regionid": 11,
        "dnoregion": "WPD South West",
        "shortname": "South West England",
        "postcode": "BS16",
        "data": [
            {"from": "2025-12-20T14:00Z", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 265, "index": "very high"}},
            {"from": "2025-12-20T14:30Z", "to": "2025-12-20T15:00Z", "intensity": {"forecast": 232, "index": "high"}},
            {"from": "2025-12-20T15:00Z", "to": "2025-12-20T15:30Z", "intensity": {"forecast": 292, "index": "very high"}},
        ],
    }
}

MOCK_CARBON_API_RESPONSE_EMPTY = {"data": {"regionid": 11, "dnoregion": "WPD South West", "shortname": "South West England", "postcode": "BS16", "data": []}}


def test_carbon(my_predbat=None):
    """
    Comprehensive test suite for Carbon Intensity API.

    Tests all major functionality including:
    - Initialisation and configuration
    - Data fetching (success, errors, timeouts)
    - Caching behavior
    - Data publishing
    - Time/date handling
    - Automatic configuration flow
    """

    # Registry of all sub-tests
    sub_tests = [
        ("initialisation", _test_carbon_initialization, "Carbon API initialisation"),
        ("fetch_success", _test_fetch_carbon_data_success, "Fetch carbon data success"),
        ("http_error", _test_fetch_carbon_data_http_error, "HTTP error handling (404, 500)"),
        ("failure_details", _test_failure_details, "DNS, body timeouts, HTTP and malformed response details"),
        ("refresh_health", _test_refresh_health, "Refresh failures, recovery and expiry"),
        ("startup_failure", _test_startup_failure_starts, "A failed first fetch still starts the component"),
        ("grace_heartbeat", _test_grace_heartbeat, "Liveness heartbeat follows is_alive() through the grace period"),
        ("malformed_points", _test_malformed_points_skipped, "Malformed points are skipped, not the whole response"),
        ("retry_backoff", _test_retry_backoff, "Failed refreshes back off 15, 30, 60, then 120 minutes, and reset on success"),
        ("publish_frequency", _test_publish_frequency, "The sensor is published on a fetch or a new half-hour slot, not every minute"),
        ("timeout", _test_fetch_carbon_data_timeout, "Timeout handling"),
        ("json_error", _test_fetch_carbon_data_json_error, "JSON parsing error"),
        ("empty_data", _test_fetch_carbon_data_empty, "Empty data response"),
        ("falsy_body", _test_fetch_carbon_data_falsy_body, "200 response with a falsy body counts as a failure"),
        ("unparseable_time", _test_fetch_carbon_data_unparseable_time, "Point with unparseable time strings is dropped"),
        ("cache_skip", _test_fetch_carbon_data_cache_skip, "Cache skip (<4 hours)"),
        ("cache_refresh", _test_fetch_carbon_data_cache_refresh, "Cache refresh (>4 hours)"),
        ("publish_current", _test_publish_carbon_data_current, "Publish current intensity"),
        ("publish_forecast", _test_publish_carbon_data_forecast, "Publish forecast data"),
        ("publish_unknown", _test_publish_carbon_data_unknown, "Publish unknown state"),
        ("postcode_strip", _test_postcode_stripping, "Postcode stripping"),
        ("single_fetch", _test_single_fw48h_fetch, "Single fw48h fetch in ISO8601 format"),
        ("time_format", _test_time_format_conversion, "Time format conversion"),
        ("timezone", _test_timezone_handling, "Timezone handling"),
        ("json_collection", _test_json_data_collection, "JSON data collection"),
        ("failure_counter", _test_failure_counter, "Failure counter"),
        ("run_first", _test_run_first_call, "run() first call"),
        ("run_interval", _test_run_15min_interval, "run() 15-minute interval"),
        ("auto_config", _test_automatic_config_flow, "Automatic config flow"),
        ("replicate_forward", _test_carbon_replicate_extends_forward, "Replicate forecast forward when data runs out"),
        ("replicate_no_data", _test_carbon_replicate_no_data, "Replicate with no data at all"),
        ("replicate_full", _test_carbon_replicate_full_coverage, "Replicate with full coverage"),
        ("replicate_gap", _test_carbon_replicate_gap, "Replicate fills a gap in the forecast"),
        ("fetch_short_warns", _test_fetch_short_forecast_warns, "Short API forecast warns once at fetch"),
        ("fetch_full_quiet", _test_fetch_full_forecast_quiet, "Full API forecast fetches without a warning"),
        ("intensity_warn_thin", _test_intensity_warn_only_when_thin, "Replication only warns once coverage is thin"),
        ("discovery_record", _test_carbon_discovery_record, "Carbon forecast record and its binding"),
        ("discovery_entity_only_when_published", _test_carbon_discovery_entity_only_when_published, "Binding claimed only once published"),
        ("discovery_none_without_postcode", _test_carbon_discovery_none_without_postcode, "No record without a postcode"),
        ("discovery_round_trip", _test_carbon_discovery_round_trip, "Record round-trips through the Coordinator"),
        ("discovery_run_files_report", _test_carbon_discovery_run_files_report, "run() files the report every cycle"),
    ]

    print("\n" + "=" * 70)
    print("CARBON INTENSITY API TEST SUITE")
    print("=" * 70)

    failed = 0
    passed = 0

    for test_name, test_func, test_desc in sub_tests:
        print(f"\n[{test_name}] {test_desc}")
        print("-" * 70)
        try:
            test_result = test_func(my_predbat)
            if test_result:
                print(f"✗ FAILED: {test_name}")
                failed += 1
            else:
                print(f"✓ PASSED: {test_name}")
                passed += 1
        except Exception as e:
            print(f"✗ EXCEPTION in {test_name}: {e}")
            import traceback

            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("=" * 70)

    return failed


# =============================================================================
# Phase 1: Core Functionality Tests (8 tests)
# =============================================================================


def _test_carbon_initialization(my_predbat=None):
    """Test CarbonAPI initialisation"""
    failed = 0

    api = MockCarbonAPI()
    # Exercise the real component initialise() contract the component registry uses at startup
    api.initialize("SW1A 1AA", True)

    if api.postcode != "SW1A 1AA":
        print("  ✗ ERROR: Postcode not set correctly")
        failed = 1

    if api.automatic is not True:
        print("  ✗ ERROR: Automatic flag not set correctly")
        failed = 1

    if api.failures_total != 0:
        print("  ✗ ERROR: failures_total should be 0")
        failed = 1

    if api.carbon_data_points != []:
        print("  ✗ ERROR: carbon_data_points should be empty list")
        failed = 1

    if not failed:
        print("  ✓ CarbonAPI initialised correctly")
    return failed


def _test_fetch_carbon_data_success(my_predbat=None):
    """Test successful carbon data fetch"""
    failed = 0

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Check data was collected (3 points from the single fw48h call)
        if len(api.carbon_data_points) != 3:
            print(f"ERROR: Expected 3 data points, got {len(api.carbon_data_points)}")
            return 1

        # Check data format
        first_point = api.carbon_data_points[0]
        if "from" not in first_point or "to" not in first_point or "intensity" not in first_point:
            print("ERROR: Data point missing required fields")
            return 1

        # Check time format conversion (should be TIME_FORMAT_HA: full datetime with timezone)
        if not first_point["from"].startswith("2025-12-20T14:00:00"):
            print(f"ERROR: Expected datetime format starting with '2025-12-20T14:00:00', got '{first_point['from']}'")
            return 1

        # Check intensity value
        if first_point["intensity"] != 265:
            print(f"ERROR: Expected intensity 265, got {first_point['intensity']}")
            return 1

    print("  ✓ Carbon data fetched successfully")
    return failed


def _test_fetch_carbon_data_http_error(my_predbat=None):
    """Test HTTP error handling (404, 500, etc.)"""
    print("Test: Carbon API HTTP error handling")

    api = MockCarbonAPI()
    api.postcode = "BS16"
    initial_failures = api.failures_total

    mock_response = create_aiohttp_mock_response(status=404)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Should increment failures_total once for the single API call
        if api.failures_total != initial_failures + 1:
            print(f"ERROR: Expected failures_total to increment by 1, got {api.failures_total}")
            return 1

        # Should not have collected any data
        if len(api.carbon_data_points) != 0:
            print(f"ERROR: Should not have collected data on HTTP error")
            return 1

    print("  ✓ HTTP error handled correctly")
    return 0


def _test_fetch_carbon_data_timeout(my_predbat=None):
    """Test request timeout handling"""
    print("Test: Carbon API timeout handling")

    api = MockCarbonAPI()
    api.postcode = "BS16"
    initial_failures = api.failures_total

    mock_session = create_aiohttp_mock_session(exception=aiohttp.ClientError("Connection timeout"))
    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Should increment failures_total once for the single API call
        if api.failures_total != initial_failures + 1:
            print(f"ERROR: Expected failures_total to increment by 1, got {api.failures_total}")
            return 1

        # Should not have collected any data
        if len(api.carbon_data_points) != 0:
            print(f"ERROR: Should not have collected data on timeout")
            return 1

    print("  ✓ Timeout handled correctly")
    return 0


def _test_fetch_carbon_data_json_error(my_predbat=None):
    """Test JSON parsing error handling"""
    print("Test: Carbon API JSON parsing error")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response = create_aiohttp_mock_response(status=200, json_exception=ValueError("Invalid JSON"))
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Should log warning about JSON parsing
        has_json_error_log = any("Failed to parse JSON" in msg for msg in api.log_messages)
        if not has_json_error_log:
            print("ERROR: Should log JSON parsing error")
            return 1

        # Should not have collected any data
        if len(api.carbon_data_points) != 0:
            print(f"ERROR: Should not have collected data on JSON error")
            return 1

    print("  ✓ JSON error handled correctly")
    return 0


def _test_fetch_carbon_data_empty(my_predbat=None):
    """Test empty data response handling"""
    print("Test: Carbon API empty data response")

    api = MockCarbonAPI()
    api.postcode = "BS16"
    initial_failures = api.failures_total

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE_EMPTY)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Should increment failures_total once for the single API call
        if api.failures_total != initial_failures + 1:
            print(f"ERROR: Expected failures_total to increment by 1, got {api.failures_total}")
            return 1

        # Should log warning about no data points
        has_empty_log = any("No data points found" in msg for msg in api.log_messages)
        if not has_empty_log:
            print("ERROR: Should log warning about empty data")
            return 1

    print("  ✓ Empty data handled correctly")
    return 0


def _test_fetch_carbon_data_falsy_body(my_predbat=None):
    """Test a 200 response whose body is falsy is counted as a failure, not silent success"""
    print("Test: Carbon API falsy body response")

    api = MockCarbonAPI()
    api.postcode = "BS16"
    initial_failures = api.failures_total

    # No json_data: the mock response's json() returns an empty dict, which is falsy
    mock_response = create_aiohttp_mock_response(status=200)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        if api.failures_total != initial_failures + 1:
            print(f"ERROR: Expected failures_total to increment by 1, got {api.failures_total}")
            return 1

        has_error_log = any("No carbon data returned" in msg for msg in api.log_messages)
        if not has_error_log:
            print("ERROR: Should log the no-carbon-data error")
            return 1

        if len(api.carbon_data_points) != 0:
            print("ERROR: Should not have collected data on a falsy body")
            return 1

    print("  ✓ Falsy body handled correctly")
    return 0


def _test_fetch_carbon_data_unparseable_time(my_predbat=None):
    """Test a point whose time strings cannot be parsed is dropped, the parseable points survive"""
    print("Test: Carbon API unparseable time strings")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    response = {
        "data": {
            "data": [
                {"from": "not-a-time", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 265}},
                {"from": "2025-12-20T14:00Z", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 232}},
            ]
        }
    }
    mock_response = create_aiohttp_mock_response(status=200, json_data=response)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        if len(api.carbon_data_points) != 1:
            print(f"ERROR: Expected only the parseable point, got {api.carbon_data_points}")
            return 1

        if api.carbon_data_points[0]["intensity"] != 232:
            print(f"ERROR: Expected the parseable point's intensity 232, got {api.carbon_data_points[0]['intensity']}")
            return 1

    print("  ✓ Unparseable time strings dropped correctly")
    return 0


def _test_fetch_carbon_data_cache_skip(my_predbat=None):
    """Test cache skip when data is less than 4 hours old"""
    print("Test: Carbon API cache skip (<4 hours)")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    # Set last updated to 2 hours ago
    api.last_updated_timestamp = datetime.now(timezone.utc) - timedelta(hours=2)
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc), 48)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        run_async(api.fetch_carbon_data())

        # Should NOT make any API calls
        if mock_session_class.call_count != 0:
            print(f"ERROR: Expected 0 API calls (cache), got {mock_session_class.call_count}")
            return 1

    # A recent fetch whose points have all ended is refetched rather than served from the cache
    api.last_updated_timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(hours=3), 2)
    response = create_aiohttp_mock_response(status=200, json_data=_carbon_api_response(datetime.now(timezone.utc) - timedelta(minutes=5), 48))
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(response)) as mock_session_class:
        run_async(api.fetch_carbon_data())
        if mock_session_class.call_count != 1:
            print(f"ERROR: Expected an API call for an expired forecast, got {mock_session_class.call_count}")
            return 1

    print("  ✓ Cache skip working correctly")
    return 0


def _test_fetch_carbon_data_cache_refresh(my_predbat=None):
    """Test cache refresh when data is more than 4 hours old"""
    print("Test: Carbon API cache refresh (>4 hours)")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    # Set last updated to 5 hours ago
    api.last_updated_timestamp = datetime.now(timezone.utc) - timedelta(hours=5)

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Should make the API call (cache expired)
        if mock_session.get.call_count != 1:
            print(f"ERROR: Expected 1 API call (cache expired), got {mock_session.get.call_count}")
            return 1

        # Should have collected data
        if len(api.carbon_data_points) == 0:
            print("ERROR: Should have collected data after cache refresh")
            return 1

    print("  ✓ Cache refresh working correctly")
    return 0


# =============================================================================
# Phase 2: Data Publishing Tests (3 tests)
# =============================================================================


def _test_publish_carbon_data_current(my_predbat=None):
    """Test publishing current carbon intensity"""
    print("Test: Carbon API publish current intensity")

    api = MockCarbonAPI()

    # Set current time to match one of the data points
    api._now_utc = datetime(2025, 12, 20, 14, 15, 0, tzinfo=timezone.utc)  # 14:15 UTC

    # Manually set carbon data points
    api.carbon_data_points = [{"from": "2025-12-20T14:00:00+0000", "to": "2025-12-20T14:30:00+0000", "intensity": 265}, {"from": "2025-12-20T14:30:00+0000", "to": "2025-12-20T15:00:00+0000", "intensity": 232}]

    # Mock datetime.now() in publish_carbon_data
    with patch("carbon.datetime") as mock_datetime:
        mock_datetime.now.return_value = api._now_utc
        mock_datetime.strptime = datetime.strptime

        api.publish_carbon_data()

        # Check dashboard item was created
        entity_id = "sensor.predbat_carbon_intensity"
        if entity_id not in api.dashboard_items:
            print(f"ERROR: Dashboard item '{entity_id}' not created")
            return 1

        item = api.dashboard_items[entity_id]

        # Check current value matches the time window
        if item["state"] != 265:
            print(f"ERROR: Expected state 265, got {item['state']}")
            return 1

        # Check attributes
        if "attributes" not in item:
            print("ERROR: Dashboard item missing attributes")
            return 1

        attrs = item["attributes"]
        if attrs.get("unit_of_measurement") != "gCO2/kWh":
            print(f"ERROR: Expected unit 'gCO2/kWh', got '{attrs.get('unit_of_measurement')}'")
            return 1

        if attrs.get("forecast") != api.carbon_data_points:
            print("ERROR: Forecast attribute doesn't match data points")
            return 1

    print("  ✓ Current intensity published correctly")
    return 0


def _test_publish_carbon_data_forecast(my_predbat=None):
    """Test forecast data in attributes"""
    print("Test: Carbon API publish forecast attribute")

    api = MockCarbonAPI()

    # Set carbon data points
    api.carbon_data_points = [
        {"from": "2025-12-20T14:00:00+0000", "to": "2025-12-20T14:30:00+0000", "intensity": 265},
        {"from": "2025-12-20T14:30:00+0000", "to": "2025-12-20T15:00:00+0000", "intensity": 232},
        {"from": "2025-12-20T15:00:00+0000", "to": "2025-12-20T15:30:00+0000", "intensity": 292},
    ]

    with patch("carbon.datetime") as mock_datetime:
        mock_datetime.now.return_value = datetime(2025, 12, 20, 14, 15, 0, tzinfo=timezone.utc)
        mock_datetime.strptime = datetime.strptime

        api.publish_carbon_data()

        entity_id = "sensor.predbat_carbon_intensity"
        item = api.dashboard_items[entity_id]

        # Check forecast is a list with correct structure
        forecast = item["attributes"]["forecast"]
        if not isinstance(forecast, list):
            print("ERROR: Forecast should be a list")
            return 1

        if len(forecast) != 3:
            print(f"ERROR: Expected 3 forecast items, got {len(forecast)}")
            return 1

        # Check first forecast item structure
        first_item = forecast[0]
        if "from" not in first_item or "to" not in first_item or "intensity" not in first_item:
            print("ERROR: Forecast item missing required fields")
            return 1

        if not first_item["from"].startswith("2025-12-20T14:00:00"):
            print(f"ERROR: Expected from to start with '2025-12-20T14:00:00', got '{first_item['from']}'")
            return 1

        if first_item["intensity"] != 265:
            print(f"ERROR: Expected intensity=265, got {first_item['intensity']}")
            return 1

    print("  ✓ Forecast attribute published correctly")
    return 0


def _test_publish_carbon_data_unknown(my_predbat=None):
    """Test unknown state when no current data matches"""
    print("Test: Carbon API publish unknown state")

    api = MockCarbonAPI()

    # Set current time outside any data point range
    api._now_utc = datetime(2025, 12, 20, 20, 0, 0, tzinfo=timezone.utc)  # 20:00 UTC

    # Set carbon data points that don't include current time
    api.carbon_data_points = [{"from": "2025-12-20T14:00:00+0000", "to": "2025-12-20T14:30:00+0000", "intensity": 265}, {"from": "2025-12-20T14:30:00+0000", "to": "2025-12-20T15:00:00+0000", "intensity": 232}]

    with patch("carbon.datetime") as mock_datetime:
        mock_datetime.now.return_value = api._now_utc
        mock_datetime.strptime = datetime.strptime

        api.publish_carbon_data()

        entity_id = "sensor.predbat_carbon_intensity"
        item = api.dashboard_items[entity_id]

        # State should be "unknown"
        if item["state"] != "unknown":
            print(f"ERROR: Expected state 'unknown', got '{item['state']}'")
            return 1

    print("  ✓ Unknown state handled correctly")
    return 0


# =============================================================================
# Phase 3: Edge Cases Tests (6 tests)
# =============================================================================


def _test_postcode_stripping(my_predbat=None):
    """Test postcode space stripping"""
    print("Test: Carbon API postcode stripping")

    api = MockCarbonAPI()
    api.postcode = "BS16 1AB"  # Full postcode with space

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # Check that API was called with stripped postcode
        calls = mock_session.get.call_args_list
        if len(calls) > 0:
            first_call_url = calls[0][0][0]
            if "BS16 1AB" in first_call_url:
                print("ERROR: Postcode should be stripped (no space)")
                return 1
            if "BS16" not in first_call_url:
                print("ERROR: Stripped postcode 'BS16' not found in URL")
                return 1

    print("  ✓ Postcode stripping working correctly")
    return 0


def _test_single_fw48h_fetch(my_predbat=None):
    """Test a single fw48h request is made from now in the ISO8601 format the API specifies"""
    print("Test: Carbon API single fw48h fetch")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        with patch("carbon.datetime") as mock_datetime:
            # Mock datetime.now() to return fixed time with timezone
            # Mid-slot, so the request has to round down to the start of the 14:00 half-hour
            fixed_now = datetime(2025, 12, 20, 14, 17, 42, tzinfo=timezone.utc)
            mock_datetime.now.return_value = fixed_now
            mock_datetime.strptime = datetime.strptime
            mock_datetime.side_effect = lambda *args, **kw: datetime(*args, **kw)

            run_async(api.fetch_carbon_data())

            # fw48h from now covers the whole published forecast horizon, so one call is enough
            if mock_session.get.call_count != 1:
                print(f"ERROR: Expected 1 API call, got {mock_session.get.call_count}")
                return 1

            url = mock_session.get.call_args_list[0][0][0]

            # The API specifies a YYYY-MM-DDThh:mmZ datetime, a bare date is not a documented input
            expected_url = "https://api.carbonintensity.org.uk/regional/intensity/2025-12-20T14:00Z/fw48h/postcode/BS16"
            if url != expected_url:
                print(f"ERROR: Expected URL '{expected_url}', got '{url}'")
                return 1

            # The request must be built in UTC, a local date is a day out around midnight under BST
            if mock_datetime.now.call_args[0] != (timezone.utc,):
                print(f"ERROR: Expected datetime.now(timezone.utc), got now{mock_datetime.now.call_args[0]}")
                return 1

    print("  ✓ Single fw48h fetch working correctly")
    return 0


def _test_time_format_conversion(my_predbat=None):
    """Test time format conversion from Carbon API to HA format"""
    print("Test: Carbon API time format conversion")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    # Response with specific time format
    mock_response_data = {"data": {"regionid": 11, "postcode": "BS16", "data": [{"from": "2025-12-20T14:00Z", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 265}}]}}  # TIME_FORMAT_CARBON

    mock_response = create_aiohttp_mock_response(status=200, json_data=mock_response_data)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        if len(api.carbon_data_points) == 0:
            print("ERROR: No data points collected")
            return 1

        # Check converted format (should be TIME_FORMAT_HA: full datetime with timezone)
        point = api.carbon_data_points[0]
        if not point["from"].startswith("2025-12-20T14:00:00"):
            print(f"ERROR: Expected from to start with '2025-12-20T14:00:00', got '{point['from']}'")
            return 1

        if not point["to"].startswith("2025-12-20T14:30:00"):
            print(f"ERROR: Expected to to start with '2025-12-20T14:30:00', got '{point['to']}'")
            return 1

    print("  ✓ Time format conversion working correctly")
    return 0


def _test_timezone_handling(my_predbat=None):
    """Test UTC timezone preservation"""
    print("Test: Carbon API timezone handling")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response_data = {"data": {"regionid": 11, "postcode": "BS16", "data": [{"from": "2025-12-20T14:00Z", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 265}}]}}

    mock_response = create_aiohttp_mock_response(status=200, json_data=mock_response_data)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        # The internal parsing should preserve UTC timezone
        # We can verify this by checking the stored data format is correct
        if len(api.carbon_data_points) == 0:
            print("ERROR: No data points collected")
            return 1

        point = api.carbon_data_points[0]

        # Parse back the stored time and verify it can be parsed with timezone
        try:
            parsed_time = datetime.strptime(point["from"], TIME_FORMAT_HA)
            if parsed_time.hour != 14 or parsed_time.minute != 0:
                print(f"ERROR: Time not preserved correctly: {parsed_time}")
                return 1
            # Check timezone is included
            if "+0000" not in point["from"] and "Z" not in point["from"]:
                print(f"ERROR: Timezone not preserved in stored time: {point['from']}")
                return 1
        except Exception as e:
            print(f"ERROR: Failed to parse stored time: {e}")
            return 1

    print("  ✓ Timezone handling working correctly")
    return 0


def _test_json_data_collection(my_predbat=None):
    """Test every data point in the API response is collected"""
    print("Test: Carbon API JSON data collection")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    response = {
        "data": {
            "regionid": 11,
            "postcode": "BS16",
            "data": [
                {"from": "2025-12-20T14:00Z", "to": "2025-12-20T14:30Z", "intensity": {"forecast": 265}},
                {"from": "2025-12-20T14:30Z", "to": "2025-12-20T15:00Z", "intensity": {"forecast": 232}},
                {"from": "2025-12-20T15:00Z", "to": "2025-12-20T15:30Z", "intensity": {"forecast": 300}},
            ],
        }
    }

    mock_response = create_aiohttp_mock_response(status=200, json_data=response)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())

        if len(api.carbon_data_points) != 3:
            print(f"ERROR: Expected 3 data points, got {len(api.carbon_data_points)}")
            return 1

        # Points must be kept in the order the API returned them
        intensities = [point["intensity"] for point in api.carbon_data_points]
        if intensities != [265, 232, 300]:
            print(f"ERROR: Expected intensities [265, 232, 300], got {intensities}")
            return 1

    print("  ✓ Data collection from the API response working correctly")
    return 0


def _test_failure_counter(my_predbat=None):
    """Test failures_total counter increments correctly"""
    print("Test: Carbon API failure counter")

    api = MockCarbonAPI()
    api.postcode = "BS16"
    api.failures_total = 0

    # Simulate multiple failure scenarios
    mock_response_404 = create_aiohttp_mock_response(status=404)
    mock_session = create_aiohttp_mock_session(mock_response_404)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())
        failures_after_404 = api.failures_total

        if failures_after_404 != 1:  # 1 API call, which fails
            print(f"ERROR: Expected failures_total=1 after HTTP errors, got {failures_after_404}")
            return 1

    # Test with timeout
    mock_session = create_aiohttp_mock_session(exception=aiohttp.ClientError("Timeout"))
    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())
        failures_after_timeout = api.failures_total

        if failures_after_timeout != 2:  # Previous 1 + new 1
            print(f"ERROR: Expected failures_total=2 after timeout, got {failures_after_timeout}")
            return 1

    print("  ✓ Failure counter working correctly")
    return 0


# =============================================================================
# Phase 4: Integration Tests (3 tests)
# =============================================================================


def _test_run_first_call(my_predbat=None):
    """Test run() calls fetch on first run"""
    print("Test: Carbon API run() first call")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        # Call run with first=True
        result = run_async(api.run(seconds=0, first=True))

        if result is not True:
            print(f"ERROR: run() should return True")
            return 1

        # Should have made API calls
        if mock_session.get.call_count != 1:
            print(f"ERROR: Expected 1 API call on first run, got {mock_session.get.call_count}")
            return 1

    print("  ✓ First run calling fetch correctly")
    return 0


def _test_run_15min_interval(my_predbat=None):
    """Test run() calls fetch every 15 minutes"""
    print("Test: Carbon API run() 15-minute interval")

    api = MockCarbonAPI()
    api.postcode = "BS16"

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        # Call at 15-minute interval (900 seconds)
        run_async(api.run(seconds=900, first=False))

        if mock_session.get.call_count != 1:
            print(f"ERROR: Expected 1 API call at 15-min interval, got {mock_session.get.call_count}")
            return 1

        mock_session.get.reset_mock()

        # Call at non-15-minute interval (300 seconds = 5 minutes)
        run_async(api.run(seconds=300, first=False))

        if mock_session.get.call_count != 0:
            print(f"ERROR: Expected 0 API calls at non-15-min interval, got {mock_session.get.call_count}")
            return 1

    print("  ✓ 15-minute interval working correctly")
    return 0


def _test_automatic_config_flow(my_predbat=None):
    """Test automatic_config flow"""
    print("Test: Carbon API automatic config flow")

    # Test with automatic=True and first=True
    api = MockCarbonAPI()
    api.postcode = "BS16"
    api.automatic = True

    mock_response = create_aiohttp_mock_response(status=200, json_data=MOCK_CARBON_API_RESPONSE)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.run(seconds=0, first=True))

        # Should have set carbon_intensity config
        if "carbon_intensity" not in api.config_args:
            print("ERROR: carbon_intensity config not set")
            return 1

        expected_entity = "sensor.predbat_carbon_intensity"
        if api.config_args["carbon_intensity"] != expected_entity:
            print(f"ERROR: Expected config '{expected_entity}', got '{api.config_args['carbon_intensity']}'")
            return 1

    # Test with automatic=False
    api2 = MockCarbonAPI()
    api2.postcode = "BS16"
    api2.automatic = False

    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api2.run(seconds=0, first=True))

        # Should NOT have set carbon_intensity config
        if "carbon_intensity" in api2.config_args:
            print("ERROR: carbon_intensity config should not be set when automatic=False")
            return 1

    print("  ✓ Automatic config flow working correctly")
    return 0


# =============================================================================
# Forward replication tests (carbon data running out before the plan horizon)
# =============================================================================


def _test_carbon_replicate_extends_forward(my_predbat=None):
    """Test carbon data is replicated forward when the forecast runs out"""
    print("Test: Carbon replicate extends forward")

    saved_forecast_minutes = my_predbat.forecast_minutes
    try:
        my_predbat.forecast_minutes = 48 * 60

        # Only 15 hours of real data, as happens when the API forecast is truncated
        real_minutes = 15 * 60
        carbon_data = {minute: 100 + (minute // 60) * 10 for minute in range(0, real_minutes)}
        expected_last = carbon_data[real_minutes - 1]
        expected_day1 = dict(carbon_data)

        carbon_data, replicated = my_predbat.carbon_replicate(carbon_data)

        # The whole plan horizon must now be covered
        missing = [minute for minute in range(0, 48 * 60) if minute not in carbon_data]
        if missing:
            print(f"ERROR: {len(missing)} minutes still missing, first is {missing[0]}")
            return 1

        # Real data must not be touched
        for minute, value in expected_day1.items():
            if carbon_data[minute] != value:
                print(f"ERROR: Real data at minute {minute} changed from {value} to {carbon_data[minute]}")
                return 1
            if minute in replicated:
                print(f"ERROR: Real minute {minute} was marked as replicated")
                return 1

        # Tail of the first day holds the last known value, there is no 24h-previous point yet
        for minute in (real_minutes, real_minutes + 100, 24 * 60 - 1):
            if carbon_data[minute] != expected_last:
                print(f"ERROR: Minute {minute} should hold last value {expected_last}, got {carbon_data[minute]}")
                return 1
            if minute not in replicated:
                print(f"ERROR: Minute {minute} should be marked as replicated")
                return 1

        # Second day repeats the same time of day 24 hours earlier
        for minute in (0, 500, real_minutes - 1):
            if carbon_data[minute + 24 * 60] != expected_day1[minute]:
                print(f"ERROR: Minute {minute + 24 * 60} should repeat minute {minute} ({expected_day1[minute]}), got {carbon_data[minute + 24 * 60]}")
                return 1
    finally:
        my_predbat.forecast_minutes = saved_forecast_minutes

    print("  ✓ Carbon data replicated forward correctly")
    return 0


def _test_carbon_replicate_no_data(my_predbat=None):
    """Test carbon replicate invents nothing when there is no data at all"""
    print("Test: Carbon replicate with no data")

    carbon_data, replicated = my_predbat.carbon_replicate({})

    if carbon_data:
        print(f"ERROR: Expected no data to be invented, got {len(carbon_data)} minutes")
        return 1

    if replicated:
        print(f"ERROR: Expected nothing to be marked replicated, got {len(replicated)} minutes")
        return 1

    print("  ✓ No data left alone correctly")
    return 0


def _test_carbon_replicate_full_coverage(my_predbat=None):
    """Test carbon replicate is a no-op when the forecast already covers the plan"""
    print("Test: Carbon replicate with full coverage")

    saved_forecast_minutes = my_predbat.forecast_minutes
    try:
        my_predbat.forecast_minutes = 48 * 60
        carbon_data = {minute: 200 for minute in range(0, 48 * 60)}

        carbon_data, replicated = my_predbat.carbon_replicate(carbon_data)

        if replicated:
            print(f"ERROR: Expected no replication when data is complete, got {len(replicated)} minutes")
            return 1

        if len(carbon_data) != 48 * 60:
            print(f"ERROR: Expected {48 * 60} minutes, got {len(carbon_data)}")
            return 1
    finally:
        my_predbat.forecast_minutes = saved_forecast_minutes

    print("  ✓ Complete forecast left unchanged correctly")
    return 0


def _test_carbon_replicate_gap(my_predbat=None):
    """Test carbon replicate fills a hole in the middle of the forecast"""
    print("Test: Carbon replicate fills gap")

    saved_forecast_minutes = my_predbat.forecast_minutes
    try:
        my_predbat.forecast_minutes = 24 * 60
        carbon_data = {minute: 150 for minute in range(0, 24 * 60)}
        for minute in range(100, 200):
            del carbon_data[minute]
        carbon_data[99] = 175

        carbon_data, replicated = my_predbat.carbon_replicate(carbon_data)

        for minute in range(100, 200):
            if minute not in carbon_data:
                print(f"ERROR: Gap minute {minute} not filled")
                return 1
            if carbon_data[minute] != 175:
                print(f"ERROR: Gap minute {minute} should hold last value 175, got {carbon_data[minute]}")
                return 1
            if minute not in replicated:
                print(f"ERROR: Gap minute {minute} should be marked as replicated")
                return 1

        if len(replicated) != 100:
            print(f"ERROR: Expected exactly 100 replicated minutes, got {len(replicated)}")
            return 1
    finally:
        my_predbat.forecast_minutes = saved_forecast_minutes

    print("  ✓ Gap filled correctly")
    return 0


def _carbon_forecast_points(start, hours):
    """Half hourly forecast points in the component's published format, from start for the given number of hours."""
    return [{"from": (start + timedelta(minutes=30 * slot)).strftime(TIME_FORMAT_HA), "to": (start + timedelta(minutes=30 * (slot + 1))).strftime(TIME_FORMAT_HA), "intensity": 100 + slot} for slot in range(int(hours * 2))]


def _carbon_api_response(start, hours):
    """A Carbon Intensity API response body holding hours of forecast from start."""
    points = [{"from": (start + timedelta(minutes=30 * slot)).strftime("%Y-%m-%dT%H:%MZ"), "to": (start + timedelta(minutes=30 * (slot + 1))).strftime("%Y-%m-%dT%H:%MZ"), "intensity": {"forecast": 100 + slot}} for slot in range(int(hours * 2))]
    return {"data": {"regionid": 11, "postcode": "BS16", "data": points}}


def _fetch_with_response(json_data):
    """Run one fetch_carbon_data() against a mocked API response, returning the API's log lines."""
    api = MockCarbonAPI()
    mock_session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data=json_data))
    with patch("carbon.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        run_async(api.fetch_carbon_data())
    return api.log_messages


def _test_fetch_short_forecast_warns(my_predbat=None):
    """A fetch the API answers well short of 48 hours warns once, naming how far it reaches"""
    now_utc = datetime.now(timezone.utc)
    slot_start = now_utc.replace(minute=(now_utc.minute // 30) * 30, second=0, microsecond=0)
    warns = [line for line in _fetch_with_response(_carbon_api_response(slot_start, 15)) if line.startswith("Warn")]
    if len(warns) != 1 or "only reaches" not in warns[0]:
        print(f"ERROR: Expected one short-forecast warning, got {warns}")
        return 1
    print("  ✓ Short API forecast warned at fetch time")
    return 0


def _test_fetch_full_forecast_quiet(my_predbat=None):
    """A fetch covering the full 48 hours the API publishes logs no warning"""
    now_utc = datetime.now(timezone.utc)
    slot_start = now_utc.replace(minute=(now_utc.minute // 30) * 30, second=0, microsecond=0)
    warns = [line for line in _fetch_with_response(_carbon_api_response(slot_start, 48)) if line.startswith("Warn")]
    if warns:
        print(f"ERROR: Expected no warning for a full forecast, got {warns}")
        return 1
    print("  ✓ Full API forecast fetched quietly")
    return 0


def _test_intensity_warn_only_when_thin(my_predbat=None):
    """The per-cycle replication message is only a warning once the forecast covers less than a day of the plan (#5964)"""
    saved_forecast_minutes = my_predbat.forecast_minutes
    patched = {name: my_predbat.__dict__[name] for name in ("log", "get_state_wrapper") if name in my_predbat.__dict__}
    logs = []
    forecast = []
    try:
        my_predbat.forecast_minutes = 48 * 60
        my_predbat.log = lambda message, *args, **kwargs: logs.append(str(message))
        my_predbat.get_state_wrapper = lambda entity_id=None, default=None, attribute=None, **kwargs: forecast if attribute == "forecast" else None

        # 44 hours left of a forecast that started 4 hours ago - the normal state between the component's polls
        start = my_predbat.now_utc - timedelta(hours=4)
        forecast[:] = _carbon_forecast_points(start, 48)
        my_predbat.fetch_carbon_intensity("sensor.predbat_carbon_intensity")
        lines = [line for line in logs if "Carbon intensity forecast only covers" in line]
        if len(lines) != 1 or lines[0].startswith("Warn"):
            print(f"ERROR: Expected one plain replication message for a 44 hour forecast, got {lines}")
            return 1

        # Only 12 hours left - the polls have been failing, so this is worth a warning
        logs.clear()
        forecast[:] = _carbon_forecast_points(my_predbat.now_utc - timedelta(hours=36), 48)
        my_predbat.fetch_carbon_intensity("sensor.predbat_carbon_intensity")
        lines = [line for line in logs if "Carbon intensity forecast only covers" in line]
        if len(lines) != 1 or not lines[0].startswith("Warn"):
            print(f"ERROR: Expected one replication warning for a 12 hour forecast, got {lines}")
            return 1
    finally:
        my_predbat.forecast_minutes = saved_forecast_minutes
        for name in ("log", "get_state_wrapper"):
            if name in patched:
                setattr(my_predbat, name, patched[name])
            else:
                my_predbat.__dict__.pop(name, None)

    print("  ✓ Replication only warns once coverage is thin")
    return 0


def _carbon_discovery_api(published=True):
    """A CarbonAPI whose state lookup reads back what it published, with its intensity sensor published if asked."""
    api = MockCarbonAPI()
    api.automatic = True
    api.get_state_wrapper = lambda entity_id=None, default=None, **kwargs: api.dashboard_items.get(entity_id, {}).get("state", default)
    if published:
        api.publish_carbon_data()
    return api


def _test_carbon_discovery_record(my_predbat=None):
    """The service is a carbon forecast for the postcode district it queries, 48 hours at 30-minute resolution, bound to carbon_intensity."""
    report = _carbon_discovery_api().build_discovery()
    assert report["automatic"] is True
    record = report["forecasts"][0]
    expected = {
        "device_id": "carbon:BS16",
        "kind": "carbon",
        "info": {"vendor": "Carbon Intensity API", "postcode_district": "BS16"},
        "coverage": {"horizon_hours": 48, "resolution_minutes": 30},
        "entities": {"carbon_intensity": {"entity_id": "sensor.predbat_carbon_intensity", "domain": "sensor", "access": "r", "unit": "gCO2/kWh"}},
    }
    assert record == expected, record
    return 0


def _test_carbon_discovery_entity_only_when_published(my_predbat=None):
    """Before the intensity sensor has been published, the binding is not claimed."""
    record = _carbon_discovery_api(published=False).build_discovery()["forecasts"][0]
    assert "entities" not in record, record
    return 0


def _test_carbon_discovery_none_without_postcode(my_predbat=None):
    """With no postcode there is nothing to query, so no record."""
    api = _carbon_discovery_api()
    api.postcode = None
    assert api.build_discovery() is None
    return 0


def _test_carbon_discovery_round_trip(my_predbat=None):
    """Through the real Coordinator with no warnings: kind, coverage and the binding survive."""
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("carbon", _carbon_discovery_api().build_discovery())
    record = coordinator.catalogue()["forecasts"][0]
    assert not [line for line in logs if line.startswith("Warn")], logs
    assert record["kind"] == "carbon" and record["coverage"] == {"horizon_hours": 48, "resolution_minutes": 30}, record
    assert record["entities"]["carbon_intensity"]["entity_id"] == "sensor.predbat_carbon_intensity", record
    return 0


def _test_carbon_discovery_run_files_report(my_predbat=None):
    """run() files the report on a cycle that does not fetch."""
    api = _carbon_discovery_api()
    api.last_updated_timestamp = datetime.now(timezone.utc)
    filed = []
    api.report_discovery = filed.append
    asyncio.run(api.run(60, False))
    assert len(filed) == 1 and filed[0]["forecasts"][0]["kind"] == "carbon", filed
    return 0


def _test_refresh_health(my_predbat=None):
    """Empty timeouts stay visible, stale forecasts survive failures, and valid refreshes recover."""
    api = MockCarbonAPI()
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(minutes=5), 48)
    previous = list(api.carbon_data_points)
    session = create_aiohttp_mock_session(exception=asyncio.TimeoutError())
    with patch("carbon.aiohttp.ClientSession", return_value=session) as factory:
        # Inside the grace period a failed refresh doesn't fail the run, so the cycle's status isn't flagged
        assert run_async(api.run(900, False)) is True
        timeout = factory.call_args.kwargs["timeout"]
        assert (timeout.total, timeout.connect, timeout.sock_read) == (30, 10, 20)
    # Within the grace period a held current forecast keeps the component healthy; the error stays visible
    assert api.failures_total == 1 and api.is_alive() and api.health_message() is None
    assert api.last_updated_timestamp is None
    assert "TimeoutError" in api.last_fetch_error
    assert "TimeoutError" in api.dashboard_items["sensor.predbat_carbon_intensity"]["attributes"]["refresh_error"]
    # A second failure keeps the original start of the failure streak
    first_failure = api.failing_since
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        assert run_async(api.run(1800, False)) is True
    assert api.failing_since == first_failure and api.failures_total == 2 and api.is_alive()
    # After an hour of continuous failure the component reports unhealthy even with a current forecast
    api.failing_since = datetime.now(timezone.utc) - timedelta(minutes=61)
    assert not api.is_alive()
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        api.polls_to_skip = 0  # Due for a retry despite the back-off (covered by retry_backoff)
        # The run still succeeds: the failure is reported as a component error through is_alive() / health_message()
        assert run_async(api.run(2700, False)) is True
    message = api.health_message()
    assert message == "Refresh failing since {}: {}".format(api.failing_since.strftime("%a %H:%M"), api.last_fetch_error) and "TimeoutError" in message, message
    # The text stays the same as the outage goes on, so it doesn't raise a new status notification every few minutes
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        api.polls_to_skip = 0  # Due for a retry despite the back-off (covered by retry_backoff)
        run_async(api.run(3600, False))
    assert api.health_message() == message, api.health_message()
    # While the next attempt is in flight the streak's error stays readable, so the status never pairs the start time with no error
    seen = []

    def session_factory(*args, **kwargs):
        """Record what Predbat's thread would read mid-fetch, then fail the request."""
        seen.append(api.health_message())
        return create_aiohttp_mock_session(exception=asyncio.TimeoutError())

    api.polls_to_skip = 0  # Due for a retry despite the back-off
    with patch("carbon.aiohttp.ClientSession", side_effect=session_factory):
        run_async(api.run(4500, False))
    assert seen == [message], seen
    assert any("total timeout=30s" in line and "TimeoutError" in line for line in api.log_messages)
    assert api.dashboard_items["sensor.predbat_carbon_intensity"]["attributes"]["forecast"] == previous
    response = create_aiohttp_mock_response(status=200, json_data=_carbon_api_response(datetime.now(timezone.utc) - timedelta(minutes=5), 48))
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(response)):
        api.polls_to_skip = 0  # Due for a retry despite the back-off (covered by retry_backoff)
        assert run_async(api.run(1800, False)) is True
    assert api.is_alive() and api.last_fetch_error is None and api.failing_since is None and api.health_message() is None
    updated = api.last_updated_timestamp
    with patch("carbon.aiohttp.ClientSession") as factory:
        assert run_async(api.fetch_carbon_data()) is True
        factory.assert_not_called()
    assert api.last_updated_timestamp == updated
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(hours=50), 48)
    api.publish_carbon_data()
    assert not api.is_alive()
    item = api.dashboard_items["sensor.predbat_carbon_intensity"]
    assert item["state"] == "unknown" and item["attributes"]["forecast"] == []
    api.last_updated_timestamp = None
    response = create_aiohttp_mock_response(status=200, json_data={"data": {"data": [{"from": "invalid"}]}})
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(response)):
        assert run_async(api.fetch_carbon_data()) is False
    # No current forecast held, so a failure is unhealthy straight away without waiting for the grace period
    assert api.last_updated_timestamp is None and not api.is_alive() and api.failing_since is not None
    assert "No usable forecast" in api.health_message()
    return 0


def _test_failure_details(my_predbat=None):
    """Each failed refresh counts once, preserves fetch age, and exposes a meaningful reason."""
    for session, expected in [
        (create_aiohttp_mock_session(exception=aiohttp.ClientConnectionError("Temporary failure in name resolution")), "ClientConnectionError"),
        (create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_exception=asyncio.TimeoutError())), "TimeoutError"),
        (create_aiohttp_mock_session(create_aiohttp_mock_response(status=503)), "HTTP 503"),
        (create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_exception=ValueError("bad JSON"))), "ValueError"),
        (create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_exception=aiohttp.ContentTypeError(MagicMock(), (), message="text/html"))), "ContentTypeError"),
        (create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data={"data": {"data": []}})), "No usable forecast"),
    ]:
        api = MockCarbonAPI()
        api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(hours=5), 48)
        updated = datetime.now(timezone.utc) - timedelta(hours=5)
        api.last_updated_timestamp = updated
        with patch("carbon.aiohttp.ClientSession", return_value=session):
            assert run_async(api.run(900, False)) is True
        assert api.failures_total == 1 and api.last_updated_timestamp == updated
        assert expected in api.last_fetch_error, api.last_fetch_error
        assert api.is_alive() and api.failing_since is not None
        api.failing_since = datetime.now(timezone.utc) - timedelta(hours=1)
        assert not api.is_alive()
        assert expected in api.health_message(), api.health_message()
        if expected == "TimeoutError":
            assert any("read=20s" in line for line in api.log_messages)
        if expected == "ContentTypeError":
            assert any("Failed to parse JSON response" in line for line in api.log_messages), "a non-JSON body is a decode error, not a connection failure"
    return 0


def _test_startup_failure_starts(my_predbat=None):
    """A failed first fetch returns True so Predbat's startup doesn't wait on the component, while health shows the failure."""
    api = MockCarbonAPI()
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        assert run_async(api.run(0, True)) is True
    assert api.failures_total == 1 and not api.is_alive() and "TimeoutError" in api.health_message()
    assert api.last_updated_time() is None
    # Later failed polls are counted and reported through health, not by failing the run
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        assert run_async(api.run(900, False)) is True
    assert api.failures_total == 2 and not api.is_alive()
    return 0


def _test_grace_heartbeat(my_predbat=None):
    """Every run heartbeats while is_alive() holds, so the registry's 60-minute check matches the one-hour grace period."""
    api = MockCarbonAPI()
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(hours=5), 48)
    api.last_updated_timestamp = datetime.now(timezone.utc) - timedelta(hours=5)
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        assert run_async(api.run(900, False)) is True
    assert api.is_alive() and api.last_updated_time() is not None
    api._last_updated_time = None
    assert run_async(api.run(960, False)) is True
    assert api.last_updated_time() is not None, "a non-fetch run inside the grace period should heartbeat"
    api.failing_since = datetime.now(timezone.utc) - timedelta(minutes=61)
    api._last_updated_time = None
    run_async(api.run(1020, False))
    assert not api.is_alive() and api.last_updated_time() is None, "no heartbeat once the grace period has run out"
    return 0


def _test_malformed_points_skipped(my_predbat=None):
    """A null intensity or a non-dict entry skips that point only."""
    response = _carbon_api_response(datetime.now(timezone.utc) - timedelta(minutes=5), 2)
    good = len(response["data"]["data"])
    response["data"]["data"] += [{"from": "2030-01-01T00:00Z", "to": "2030-01-01T00:30Z", "intensity": None}, "junk", None]
    api = MockCarbonAPI()
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data=response))):
        assert run_async(api.fetch_carbon_data()) is True
    assert len(api.carbon_data_points) == good and api.last_fetch_error is None
    assert sum("Skipping invalid carbon forecast point" in line for line in api.log_messages) == 3
    return 0


def _test_publish_frequency(my_predbat=None):
    """One publish per successful fetch, one per failed refresh, and otherwise only when the half-hour slot changes."""
    api = MockCarbonAPI()
    publishes = []
    original = api.dashboard_item

    def counting_dashboard_item(entity_id, state, attributes, app=None):
        """Count each publish before recording it."""
        publishes.append(entity_id)
        original(entity_id, state, attributes, app=app)

    api.dashboard_item = counting_dashboard_item
    response = create_aiohttp_mock_response(status=200, json_data=_carbon_api_response(datetime.now(timezone.utc) - timedelta(minutes=5), 48))
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(response)):
        assert run_async(api.run(0, True)) is True
    assert len(publishes) == 1, "a successful fetch publishes once"
    for seconds in (60, 120, 180):
        # Pinned to now's slot, so a run that crosses a :00 or :30 boundary mid-test can't add a publish
        api.published_slot = api.current_slot(datetime.now(timezone.utc))
        run_async(api.run(seconds, False))
    assert len(publishes) == 1, "minutes inside the same half-hour slot don't republish"
    api.published_slot = api.published_slot - timedelta(minutes=30)
    run_async(api.run(240, False))
    assert len(publishes) == 2, "a new half-hour slot republishes the current value"
    # A Home Assistant restart loses the sensor; once the reconnect refresh rebuilds the state cache it is missing (#6756)
    del api.dashboard_items["sensor.predbat_carbon_intensity"]
    api.published_slot = api.current_slot(datetime.now(timezone.utc))
    run_async(api.run(300, False))
    assert len(publishes) == 3 and "sensor.predbat_carbon_intensity" in api.dashboard_items, "a sensor HA has lost is republished within a minute"
    with patch("carbon.aiohttp.ClientSession") as factory:
        run_async(api.run(900, False))
        factory.assert_not_called()
    assert len(publishes) == 3, "a cached poll doesn't republish"
    api.last_updated_timestamp = datetime.now(timezone.utc) - timedelta(hours=5)
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(exception=asyncio.TimeoutError())):
        run_async(api.run(1800, False))
    assert len(publishes) == 4 and "TimeoutError" in api.dashboard_items["sensor.predbat_carbon_intensity"]["attributes"]["refresh_error"], "a failed refresh publishes its error"
    return 0


def _test_retry_backoff(my_predbat=None):
    """While the API keeps failing the gap between attempts doubles from 15 minutes up to 2 hours, and a success resets it (#6857)."""
    api = MockCarbonAPI()
    api.carbon_data_points = _carbon_forecast_points(datetime.now(timezone.utc) - timedelta(hours=5), 48)
    attempts = []

    def failing_session(*args, **kwargs):
        """Record the poll an attempt was made on, then fail it."""
        attempts.append(poll)
        return create_aiohttp_mock_session(exception=asyncio.TimeoutError())

    with patch("carbon.aiohttp.ClientSession", side_effect=failing_session):
        for poll in range(1, 30):
            run_async(api.run(poll * 900, False))
    # Gaps of 1, 2, 4 then 8 polls (15, 30, 60, 120 minutes) between attempts
    assert attempts == [1, 2, 4, 8, 16, 24], attempts
    assert api.failures_total == len(attempts) and any("next attempt in 120 minutes" in line for line in api.log_messages)
    assert api.failure_streak == 4, "the streak stops growing once the gap is at its 2 hour cap"
    # The next due attempt succeeds and resets the back-off to the normal 15 minute poll
    api.polls_to_skip = 0
    response = create_aiohttp_mock_response(status=200, json_data=_carbon_api_response(datetime.now(timezone.utc) - timedelta(minutes=5), 48))
    with patch("carbon.aiohttp.ClientSession", return_value=create_aiohttp_mock_session(response)):
        assert run_async(api.run(30 * 900, False)) is True
    assert api.failure_streak == 0 and api.polls_to_skip == 0 and api.last_fetch_error is None
    return 0
