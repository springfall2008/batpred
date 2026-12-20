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

from axle import AxleAPI
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from const import TIME_FORMAT
from config import CONFIG_ITEMS
from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session, run_async


class MockAxleAPI(AxleAPI):
    """Mock AxleAPI class for testing without ComponentBase dependencies"""

    def __init__(self):
        # Don't call parent __init__ to avoid ComponentBase
        self.api_key = "test_api_key"
        self.pence_per_kwh = 100
        self.mock_api_responses = {}
        self.dashboard_items = {}
        self.log_messages = []
        self.config_args = {}
        self.prefix = "predbat"

        # Initialise instance variables that AxleAPI expects
        self.failures_total = 0
        self.last_updated_timestamp = None
        self.last_success_timestamp = None
        self.event_history = []
        self.current_event = {
            "start_time": None,
            "end_time": None,
            "import_export": None,
            "pence_per_kwh": None,
        }
        self.updated_at = None
        self.history_loaded = False
        self._now_utc = datetime.now(timezone.utc)
        self.local_tz = timezone.utc
        self._state_store = {}  # Mock state storage

        # Managed mode defaults
        self.managed_mode = False
        self.site_id = None
        self.partner_username = None
        self.partner_password = None
        self.api_base_url = "https://api.axle.energy"
        self.partner_token = None
        self.partner_token_expiry = None
        self.automatic = False

    @property
    def now_utc(self):
        """Mock now_utc property"""
        return self._now_utc

    def log(self, message):
        """Mock log method"""
        self.log_messages.append(message)

    def call_notify(self, message):
        """Mock notify method"""
        self.log_messages.append("Alert: " + message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Mock dashboard_item - tracks calls and stores in state"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes, "app": app}
        self._state_store[entity_id] = {"state": state, "attributes": attributes}

    def get_state_wrapper(self, entity_id, default=None, attribute=None):
        """Mock get_state_wrapper - retrieves from state store"""
        if entity_id not in self._state_store:
            return default

        if attribute:
            return self._state_store[entity_id]["attributes"].get(attribute, default)
        return self._state_store[entity_id]["state"]

    def get_arg(self, arg, default=None, indirect=False):
        """Mock get_arg - retrieves from config_args with CONFIG_ITEMS defaults"""
        if arg in self.config_args:
            return self.config_args[arg]

        # Look up default from CONFIG_ITEMS like the real get_arg does
        for item in CONFIG_ITEMS:
            if item.get("name") == arg:
                return item.get("default", default)

        return default

    def set_arg(self, arg, value):
        """Mock set_arg - records the value in config_args (the real one routes through self.base)"""
        self.config_args[arg] = value

    def update_success_timestamp(self):
        """Mock update_success_timestamp"""
        pass

    def last_updated_time(self):
        """Mock last_updated_time"""
        return datetime.now(timezone.utc)


class FakeStorage:
    """In-memory stand-in for the storage component's load/save API, with optional failure injection."""

    def __init__(self, data=None, load_error=None, save_error=None):
        """Seed the stored blobs and optionally make load/save raise."""
        self.data = dict(data) if data else {}
        self.load_error = load_error
        self.save_error = save_error

    async def load(self, module, filename):
        """Return the stored blob for (module, filename), or None; raises load_error when set."""
        if self.load_error is not None:
            raise self.load_error
        return self.data.get((module, filename))

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Store a blob for (module, filename); raises save_error when set."""
        if self.save_error is not None:
            raise self.save_error
        self.data[(module, filename)] = data
        return True


def _attach_storage(axle, storage):
    """ComponentBase.storage is a read-only property routing through base.components;
    give the mock a minimal base so getattr(api, "storage") finds the fake storage."""
    axle.base = SimpleNamespace(components=SimpleNamespace(get_component=lambda name: storage))


def test_axle(my_predbat=None):
    """
    ======================================================================
    AXLE ENERGY VPP TEST SUITE
    ======================================================================
    Comprehensive test suite for Axle Energy Virtual Power Plant integration including:
    - Initialisation and configuration
    - Event fetching (active, future, past, no events)
    - Error handling (HTTP errors, request exceptions, JSON parse errors)
    - Retry logic and datetime parsing
    - History loading and cleanup
    - Fetch sessions and load slot export
    - Active status checking
    """
    print("\n" + "=" * 70)
    print("AXLE ENERGY VPP TEST SUITE")
    print("=" * 70)

    # Sub-test registry - each entry is (key, function, description)
    sub_tests = [
        ("initialisation", _test_axle_initialization, "Axle API initialisation"),
        ("list_api_key", _test_axle_list_api_key_validation, "List API key validation and error logging"),
        ("active_event", _test_axle_fetch_with_active_event, "Fetch with active event"),
        ("duplicate_event", _test_axle_duplicate_event_detection, "Duplicate event detection"),
        ("notify_config", _test_axle_fetch_with_notify_config, "Notification config control"),
        ("future_event", _test_axle_fetch_with_future_event, "Fetch with future event"),
        ("past_event", _test_axle_fetch_with_past_event, "Fetch with past event"),
        ("no_event", _test_axle_fetch_no_event, "Fetch with no event"),
        ("http_error", _test_axle_http_error, "HTTP error handling"),
        ("request_exception", _test_axle_request_exception, "Request exception handling"),
        ("retry_success", _test_axle_retry_success_after_failure, "Retry success after failure"),
        ("datetime_parsing", _test_axle_datetime_parsing_variations, "Datetime parsing variations"),
        ("json_parse_error", _test_axle_json_parse_error, "JSON parse error handling"),
        ("run_method", _test_axle_run_method, "Run method execution"),
        ("publish_after_fetch_failure", _test_axle_publishes_state_after_fetch_failure, "Republish state despite fetch failure"),
        ("history_loading", _test_axle_history_loading, "History loading from state"),
        ("history_cleanup", _test_axle_history_cleanup, "History cleanup old events"),
        ("fetch_sessions", _test_axle_fetch_sessions, "Fetch sessions from API"),
        ("load_slot_export", _test_axle_load_slot_export, "Load slot export integration"),
        ("load_slot_export_boosts_import", _test_axle_load_slot_export_boosts_import_rate, "Load slot export event also boosts rate_import"),
        ("load_slot_import", _test_axle_load_slot_import, "Load slot import integration"),
        ("byok_export_boosts_import", _test_axle_byok_export_event_boosts_import_rate, "BYOK export event boosts import rate"),
        ("active_function", _test_axle_active_function, "Active status checking"),
        ("active_from_event_window", _test_axle_active_from_event_window, "Active status follows the event window, not the stale state"),
        ("read_only_at_event_start", _test_axle_read_only_at_event_start, "Read-only on the plan cycle at the event start and off at the end"),
        ("managed_init", _test_axle_managed_initialization, "Managed mode initialisation"),
        ("managed_price_curve", _test_axle_managed_price_curve_processing, "Managed mode price curve processing"),
        ("managed_dedup", _test_axle_managed_event_dedup, "Managed mode event deduplication"),
        ("managed_future", _test_axle_managed_future_events, "Managed mode future events"),
        ("managed_publish", _test_axle_managed_publish, "Managed mode publish attributes"),
        ("managed_no_creds", _test_axle_managed_disabled_without_creds, "Managed mode disabled without credentials"),
        ("managed_token", _test_axle_managed_get_partner_token, "Managed mode partner token auth"),
        ("managed_fetch_e2e", _test_axle_managed_fetch_end_to_end, "Managed mode end-to-end fetch"),
        ("managed_token_retry", _test_axle_managed_token_retry, "Managed mode token invalidation and retry"),
        ("discovery_none_when_disabled", _test_axle_discovery_none_when_disabled, "No programme without a configured Axle account"),
        ("discovery_byok_programme", _test_axle_discovery_byok_programme, "BYOK account reported as a vpp programme"),
        ("discovery_managed_programme", _test_axle_discovery_managed_programme, "Managed site reported with its site id"),
        ("discovery_forces_read_only_effect", _test_axle_discovery_forces_read_only_effect, "forces_read_only only with axle_control"),
        ("discovery_round_trip", _test_axle_discovery_round_trip, "Programme round-trips through the Coordinator"),
        ("discovery_run_files_report", _test_axle_discovery_run_files_report, "run() files the report every cycle"),
        ("history_sensor_strings", _test_axle_history_sensor_strings, "Sensor fallback history with string timestamps, event_current and updated_at"),
        ("history_storage_fallback", _test_axle_history_storage_fallback, "Storage fallback history load, including a raising storage"),
        ("save_event_history", _test_axle_save_event_history, "save_event_history persists to storage and warns on failure"),
        ("history_cleanup_invalid", _test_axle_history_cleanup_invalid_timestamps, "History cleanup skips events with unparseable timestamps"),
        ("add_event_validation", _test_axle_add_event_validation, "add_event_to_history rejects missing and unparseable timestamps"),
        ("server_error_retry", _test_axle_server_error_retry, "5xx responses retry with backoff then give up"),
        ("partner_token_exception", _test_axle_partner_token_exception, "Partner token auth exception is warned, not raised"),
        ("byok_no_api_key", _test_axle_byok_fetch_without_api_key, "BYOK fetch without an API key fails gracefully"),
        ("byok_garbage_timestamps", _test_axle_byok_garbage_timestamps, "BYOK fetch with unparseable event timestamps"),
        ("managed_no_site_id", _test_axle_managed_no_site_id, "Managed fetch without a site id warns and skips"),
        ("managed_token_failure", _test_axle_managed_token_failure, "Managed fetch records a failure when partner auth fails"),
        ("price_curve_bad_slots", _test_axle_price_curve_bad_slots, "Price curve slots with missing or unparseable timestamps are skipped"),
        ("publish_unparseable_event", _test_axle_publish_unparseable_event, "Publish warns when the event window cannot be parsed"),
        ("automatic_config", _test_axle_automatic_config, "Automatic configuration binds the axle_session entity"),
        ("run_garbage_updated_at", _test_axle_run_garbage_updated_at, "run() treats an unparseable updated_at as stale"),
        ("load_slot_bad_times", _test_axle_load_slot_defaults_and_bad_times, "load_axle_slot defaults rate_replicate and skips undecodable sessions"),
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


def _test_axle_initialization(my_predbat=None):
    """Test AxleAPI component initialisation"""
    print("Test: Axle API initialisation")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key_12345", pence_per_kwh=150, automatic=False)

    assert axle.api_key == "test_key_12345", "API key not set correctly"
    assert axle.pence_per_kwh == 150, "Pence per kWh not set correctly"
    assert axle.failures_total == 0, "Failures should be 0 on init"
    assert axle.last_updated_timestamp is None, "Last updated should be None on init"
    assert axle.updated_at is None, "updated_at should be None on init"
    assert axle.current_event["start_time"] is None, "Current event should be None on init"
    assert axle.event_history == [], "Event history should be empty on init"
    assert axle.history_loaded is False, "History should not be loaded on init"

    print("  ✓ Initialisation successful")
    return False


def _test_axle_list_api_key_validation(my_predbat=None):
    """Test that a list-type API key (incorrect YAML format) is handled with clear error logging"""
    print("Test: Axle API list API key validation")

    # Case 1: api_key is a non-empty list (most common misconfiguration)
    axle = MockAxleAPI()
    axle.initialize(api_key=["correct_key_as_list"], pence_per_kwh=100, automatic=False)

    assert axle.api_key is None, "Should failed to allow a list as an API key"

    # Case 2: api_key is an empty list
    axle2 = MockAxleAPI()
    axle2.initialize(api_key=[], pence_per_kwh=100, automatic=False)

    assert axle2.api_key is None, "Empty list should result in None api_key"

    print("  ✓ List API key validation works correctly")
    return False


def _test_axle_fetch_with_active_event(my_predbat=None):
    """Test fetching an active VPP event from API"""
    print("Test: Axle API fetch with active event")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set current time
    now = datetime(2025, 12, 20, 14, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock aiohttp response
    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()  # run() always republishes after a fetch attempt

    # Verify current event data was parsed correctly (stored as strings)
    assert axle.current_event["start_time"] == "2025-12-20T14:00:00+0000"
    assert axle.current_event["end_time"] == "2025-12-20T16:00:00+0000"
    assert axle.current_event["import_export"] == "export"
    assert axle.current_event["pence_per_kwh"] == 100, "Pence per kWh should be set"

    # Event SHOULD be in history (added as soon as it starts)
    assert len(axle.event_history) == 1, "Active event should be added to history when it starts"
    assert axle.event_history[0]["start_time"] == "2025-12-20T14:00:00+0000"
    assert axle.event_history[0]["import_export"] == "export"
    assert axle.event_history[0]["pence_per_kwh"] == 100, "Event history should include pence_per_kwh"

    # Verify binary sensor was published with "on" state (event is active)
    sensor_id = "binary_sensor.predbat_axle_event"
    assert sensor_id in axle.dashboard_items, "Binary sensor not published"
    sensor = axle.dashboard_items[sensor_id]
    assert sensor["state"] == "on", "Sensor should be ON during active event"
    assert len(sensor["attributes"]["event_current"]) == 1, "Should have current event"
    assert sensor["attributes"]["event_current"][0]["start_time"] == "2025-12-20T14:00:00+0000"
    assert sensor["attributes"]["event_current"][0]["end_time"] == "2025-12-20T16:00:00+0000"
    assert sensor["attributes"]["event_current"][0]["import_export"] == "export"
    assert sensor["attributes"]["event_current"][0]["pence_per_kwh"] == 100, "Current event should include pence_per_kwh"
    assert len(sensor["attributes"]["event_history"]) == 1, "History should contain the active event"

    assert axle.failures_total == 0, "No failures should be recorded"

    print("  ✓ Active event fetched and published correctly")
    return False


def _test_axle_duplicate_event_detection(my_predbat=None):
    """Test duplicate event detection - should not trigger alert for same event"""
    print("Test: Axle API duplicate event detection")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set current time
    now = datetime(2025, 12, 20, 14, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Pre-populate state with existing event in sensor
    sensor_id = "binary_sensor.predbat_axle_event"
    existing_event = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T16:00:00+0000",
        "import_export": "export",
        "pence_per_kwh": 100,
    }
    axle._state_store[sensor_id] = {
        "state": "on",
        "attributes": {
            "event_current": [existing_event],
            "event_history": [existing_event],
        },
    }

    # Test 1: Fetch the SAME event (duplicate) - should NOT trigger alert
    print("  Test 1: Same event (duplicate)")
    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())

    # Check that NO alert was sent for duplicate event
    alert_messages = [msg for msg in axle.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages) == 0, "Should NOT send alert for duplicate event"
    print("    ✓ No alert sent for duplicate event")

    # Reset log messages
    axle.log_messages = []

    # Test 2: Fetch a DIFFERENT event - should trigger alert
    print("  Test 2: Different event (new)")
    json_data_new = {"start_time": "2025-12-20T18:00:00Z", "end_time": "2025-12-20T20:00:00Z", "import_export": "import", "updated_at": "2025-12-20T17:45:00Z"}
    mock_response_new = create_aiohttp_mock_response(status=200, json_data=json_data_new)
    mock_session_new = create_aiohttp_mock_session(mock_response=mock_response_new)

    with patch("aiohttp.ClientSession", return_value=mock_session_new):
        run_async(axle.fetch_axle_event())

    # Check that alert WAS sent for new event
    alert_messages = [msg for msg in axle.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages) == 1, "Should send alert for new/different event"
    assert "18:00" in alert_messages[0], "Alert should contain new event time"
    assert "20:00" in alert_messages[0], "Alert should contain new event end time"
    print("    ✓ Alert sent for new/different event")

    # Test 3: Fetch event with different end time - should trigger alert
    print("  Test 3: Same start but different end time")
    axle.log_messages = []
    json_data_diff_end = {"start_time": "2025-12-20T18:00:00Z", "end_time": "2025-12-20T21:00:00Z", "import_export": "import", "updated_at": "2025-12-20T17:50:00Z"}
    mock_response_diff = create_aiohttp_mock_response(status=200, json_data=json_data_diff_end)
    mock_session_diff = create_aiohttp_mock_session(mock_response=mock_response_diff)

    with patch("aiohttp.ClientSession", return_value=mock_session_diff):
        run_async(axle.fetch_axle_event())

    # Check that alert WAS sent for modified event
    alert_messages = [msg for msg in axle.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages) == 1, "Should send alert for event with different end time"
    assert "21:00" in alert_messages[0], "Alert should contain updated end time"
    print("    ✓ Alert sent for event with different end time")

    # Test 4: No current_event in sensor (empty state) - should trigger alert for new event
    print("  Test 4: Empty sensor state (first event)")
    axle.log_messages = []
    axle._state_store[sensor_id] = {
        "state": "off",
        "attributes": {
            "event_current": [],
            "event_history": [],
        },
    }

    json_data_first = {"start_time": "2025-12-20T22:00:00Z", "end_time": "2025-12-20T23:00:00Z", "import_export": "export", "updated_at": "2025-12-20T21:45:00Z"}
    mock_response_first = create_aiohttp_mock_response(status=200, json_data=json_data_first)
    mock_session_first = create_aiohttp_mock_session(mock_response=mock_response_first)

    with patch("aiohttp.ClientSession", return_value=mock_session_first):
        run_async(axle.fetch_axle_event())

    # Check that alert WAS sent for first event
    alert_messages = [msg for msg in axle.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages) == 1, "Should send alert for first event when sensor is empty"
    assert "22:00" in alert_messages[0], "Alert should contain first event time"
    print("    ✓ Alert sent for first event when sensor empty")

    print("  ✓ All duplicate event detection tests passed")
    return False


def _test_axle_fetch_with_notify_config(my_predbat=None):
    """Test set_event_notify configuration option controls notifications"""
    print("Test: Axle API fetch with notification config")

    # Test 1: set_event_notify enabled (default) - should send notification
    print("  Test 1: Notifications enabled (set_event_notify=True)")
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle.config_args = {"set_event_notify": True}

    # Set current time during event
    now = datetime(2025, 12, 20, 18, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock API response with active event
    json_data = {"start_time": "2025-12-20T18:00:00Z", "end_time": "2025-12-20T20:00:00Z", "import_export": "import", "updated_at": "2025-12-20T17:50:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    # Clear logs and fetch event
    axle.log_messages.clear()
    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())

    # Verify notification was sent
    alert_messages = [msg for msg in axle.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages) == 1, "Should send notification when set_event_notify=True"
    assert "18:00" in alert_messages[0], "Notification should contain event time"
    print("    ✓ Notification sent when enabled")

    # Test 2: set_event_notify disabled - should NOT send notification
    print("  Test 2: Notifications disabled (set_event_notify=False)")
    axle2 = MockAxleAPI()
    axle2.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle2.config_args = {"set_event_notify": False}
    axle2._now_utc = now

    # Same event data
    mock_response2 = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session2 = create_aiohttp_mock_session(mock_response=mock_response2)

    # Clear logs and fetch event
    axle2.log_messages.clear()
    with patch("aiohttp.ClientSession", return_value=mock_session2):
        run_async(axle2.fetch_axle_event())
    axle2.publish_axle_event()  # run() always republishes after a fetch attempt

    # Verify NO notification was sent
    alert_messages2 = [msg for msg in axle2.log_messages if msg.startswith("Alert:")]
    assert len(alert_messages2) == 0, "Should NOT send notification when set_event_notify=False"
    print("    ✓ Notification blocked when disabled")

    # Verify event data was still processed correctly
    assert axle2.current_event["start_time"] == "2025-12-20T18:00:00+0000"
    assert axle2.current_event["import_export"] == "import"
    sensor2 = axle2.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor2["state"] == "on", "Sensor should be ON even without notification"
    print("    ✓ Event data processed correctly without notification")

    print("  ✓ Notification config tests passed")
    return False


def _test_axle_fetch_with_future_event(my_predbat=None):
    """Test fetching a future VPP event (not yet active)"""
    print("Test: Axle API fetch with future event")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set current time before event starts
    now = datetime(2025, 12, 20, 13, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock API response with a future event
    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "import", "updated_at": "2025-12-20T13:25:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()  # run() always republishes after a fetch attempt

    # Verify event data was parsed (stored as strings)
    assert axle.current_event["start_time"] == "2025-12-20T14:00:00+0000"
    assert axle.current_event["import_export"] == "import"

    # Event should NOT be in history (not ended)
    assert len(axle.event_history) == 0, "Future event should not be in history"

    # Verify binary sensor is OFF (event not yet active)
    sensor = axle.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor["state"] == "off", "Sensor should be OFF before event starts"
    assert len(sensor["attributes"]["event_current"]) == 1, "Should have current event in list"
    assert len(sensor["attributes"]["event_history"]) == 0, "Future event not in history"

    print("  ✓ Future event shows OFF state correctly")
    return False


def _test_axle_fetch_with_past_event(my_predbat=None):
    """Test fetching a past VPP event (already ended) - should be added to history"""
    print("Test: Axle API fetch with past event")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set current time after event ends
    now = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock API response with a past event
    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()  # run() always republishes after a fetch attempt

    # Event should be added to history (ended)
    assert len(axle.event_history) == 1, "Past event should be in history"
    assert axle.event_history[0]["import_export"] == "export"

    # Verify binary sensor is OFF (event already ended)
    sensor = axle.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor["state"] == "off", "Sensor should be OFF after event ends"
    assert len(sensor["attributes"]["event_current"]) == 1, "Should have current event"
    assert len(sensor["attributes"]["event_history"]) == 1, "Past event in history"

    print("  ✓ Past event added to history correctly")
    return False


def _test_axle_fetch_no_event(my_predbat=None):
    """Test API response when no event is scheduled"""
    print("Test: Axle API fetch with no event")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Mock API response with empty/null data
    mock_response = create_aiohttp_mock_response(status=200, json_data={})
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()  # run() always republishes after a fetch attempt

    # Verify all event data is None
    assert axle.current_event["start_time"] is None
    assert axle.current_event["end_time"] is None
    assert axle.current_event["import_export"] is None

    # Verify binary sensor is OFF with empty event_current
    sensor = axle.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor["state"] == "off", "Sensor should be OFF when no event"
    assert len(sensor["attributes"]["event_current"]) == 0, "Should have empty event_current list"
    assert len(sensor["attributes"]["event_history"]) == 0, "Should have empty history"

    assert axle.failures_total == 0, "No failures for empty response"

    print("  ✓ No event handled correctly")
    return False


def _test_axle_http_error(my_predbat=None):
    """Test handling of HTTP errors (no retry on non-200 status)"""
    print("Test: Axle API HTTP error handling")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Mock API response with error status
    mock_response = create_aiohttp_mock_response(status=401)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        with patch("asyncio.sleep") as mock_sleep:
            run_async(axle.fetch_axle_event())

            # Should only call once - no retries for non-200 status
            assert mock_sleep.call_count == 0, "Should not sleep on first failure with status code"

    assert axle.failures_total == 1, "Failure should be recorded for HTTP error"
    assert any("status code 401" in msg for msg in axle.log_messages), "Error should be logged"

    print("  ✓ HTTP error handled correctly (no retry)")
    return False


def _test_axle_request_exception(my_predbat=None):
    """Test handling of request exceptions with retry mechanism"""
    print("Test: Axle API request exception handling with retries")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Mock request exception
    import aiohttp

    mock_session = create_aiohttp_mock_session(exception=aiohttp.ClientError("Connection timeout"))

    call_count = [0]
    original_aenter = mock_session.__aenter__

    async def count_calls(self):
        call_count[0] += 1
        return await original_aenter()

    mock_session.__aenter__ = count_calls

    with patch("aiohttp.ClientSession", return_value=mock_session):
        with patch("asyncio.sleep") as mock_sleep:
            run_async(axle.fetch_axle_event())

            # Should retry 3 times total
            assert call_count[0] == 3, f"Should retry 3 times on ClientError, got {call_count[0]}"

            # Should sleep twice (between retries): 1s, 2s
            assert mock_sleep.call_count == 2, "Should sleep between retries"

            # Verify exponential backoff: 2^0=1s, 2^1=2s
            sleep_calls = [call[0][0] for call in mock_sleep.call_args_list]
            assert sleep_calls == [1, 2], f"Expected [1, 2] second sleeps, got {sleep_calls}"

    assert axle.failures_total == 1, "Failure should be recorded for request exception"
    assert any("Request failed after 3 attempts" in msg for msg in axle.log_messages), "Exception should be logged with retry count"
    assert any("Retrying in" in msg for msg in axle.log_messages), "Retry messages should be logged"

    print("  ✓ Request exception handled correctly with 3 retries and exponential backoff")
    return False


def _test_axle_retry_success_after_failure(my_predbat=None):
    """Test successful request after initial failures (retry succeeds)"""
    print("Test: Axle API retry success after failures")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set current time
    now = datetime(2025, 12, 20, 14, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock API response - fail twice, then succeed
    import aiohttp

    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}

    # Create sessions - first two raise exceptions, third succeeds
    call_count = [0]

    def get_session(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] <= 2:
            return create_aiohttp_mock_session(exception=aiohttp.ClientError(f"Error {call_count[0]}"))
        else:
            mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
            return create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", side_effect=get_session):
        with patch("asyncio.sleep") as mock_sleep:
            run_async(axle.fetch_axle_event())

            # Should try 3 times total (2 failures, 1 success)
            assert call_count[0] == 3, f"Should retry until success, got {call_count[0]} attempts"

            # Should sleep twice (between first 2 failures)
            assert mock_sleep.call_count == 2, "Should sleep between retries"

            # Verify exponential backoff: 2^0=1s, 2^1=2s
            sleep_calls = [call[0][0] for call in mock_sleep.call_args_list]
            assert sleep_calls == [1, 2], f"Expected [1, 2] second sleeps, got {sleep_calls}"

    # Verify event was successfully fetched after retries
    assert axle.current_event["start_time"] == "2025-12-20T14:00:00+0000", "Event should be fetched after retry"
    assert axle.current_event["import_export"] == "export"
    assert axle.failures_total == 0, "No failure should be recorded when retry succeeds"
    assert any("Successfully fetched event data" in msg for msg in axle.log_messages), "Success should be logged"
    assert any("Retrying in" in msg for msg in axle.log_messages), "Retry attempts should be logged"

    print("  ✓ Retry mechanism succeeds after initial failures")
    return False


def _test_axle_datetime_parsing_variations(my_predbat=None):
    """Test parsing of different ISO 8601 datetime formats"""
    print("Test: Axle API datetime parsing variations")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Set time after event
    axle._now_utc = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)

    # Test with Z suffix (already handled)
    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00+00:00", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}  # Alternative format
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())

    # Timestamps should be converted to strings in TIME_FORMAT
    assert axle.current_event["start_time"] is not None, "Should parse Z suffix"
    assert axle.current_event["end_time"] is not None, "Should parse +00:00 suffix"
    # Verify they are strings, not datetime objects
    assert isinstance(axle.current_event["start_time"], str), "Should be stored as string"
    assert isinstance(axle.current_event["end_time"], str), "Should be stored as string"

    print("  ✓ Different datetime formats parsed correctly")
    return False


def _test_axle_json_parse_error(my_predbat=None):
    """Test handling of JSON parsing errors (no retry)"""
    print("Test: Axle API JSON parsing error handling")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Mock API response with invalid JSON
    mock_response = create_aiohttp_mock_response(status=200, json_exception=ValueError("Invalid JSON"))
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        with patch("asyncio.sleep") as mock_sleep:
            run_async(axle.fetch_axle_event())

            # Should only call once - no retries for JSON parse errors
            assert mock_sleep.call_count == 0, "Should not sleep on JSON parse error"

    assert axle.failures_total == 1, "Failure should be recorded for JSON parse error"
    assert any("Failed to parse JSON response" in msg for msg in axle.log_messages), "Parse error should be logged"

    print("  ✓ JSON parse error handled correctly (no retry)")
    return False


def _test_axle_run_method(my_predbat=None):
    """Test the run method time-based polling logic and history loading"""
    print("Test: Axle API run method")

    fetch_called = []

    async def mock_fetch():
        fetch_called.append(True)

    # Test 1: first run with no previous fetch - should load history and fetch
    print("  Test 1: First run, no previous fetch")
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle.fetch_axle_event = mock_fetch

    result = run_async(axle.run(seconds=0, first=True))
    assert result is True, "Run should return True"
    assert axle.history_loaded is True, "Should load history on first run"
    assert len(fetch_called) == 1, "Should fetch when updated_at is None"
    print("    ✓ Fetches when no previous updated_at")

    # Test 2: recent updated_at (< 10 min ago) - should NOT fetch
    print("  Test 2: Recent updated_at (5 min ago) - should skip")
    axle2 = MockAxleAPI()
    axle2.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle2.fetch_axle_event = mock_fetch
    axle2.updated_at = (axle2.now_utc - timedelta(minutes=5)).strftime(TIME_FORMAT)

    fetch_called.clear()
    result = run_async(axle2.run(seconds=300, first=False))
    assert len(fetch_called) == 0, "Should not fetch when updated_at is < 10 min old"
    print("    ✓ Skips fetch when data is fresh")

    # Test 3: stale updated_at (>= 10 min ago) - should fetch
    print("  Test 3: Stale updated_at (11 min ago) - should fetch")
    axle3 = MockAxleAPI()
    axle3.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle3.fetch_axle_event = mock_fetch
    axle3.updated_at = (axle3.now_utc - timedelta(minutes=11)).strftime(TIME_FORMAT)

    fetch_called.clear()
    result = run_async(axle3.run(seconds=660, first=False))
    assert len(fetch_called) == 1, "Should fetch when updated_at is 10+ min old"
    print("    ✓ Fetches when data is stale")

    # Test 4: restart with recent updated_at (restored from storage) - should NOT fetch
    print("  Test 4: Restart with recent updated_at (2 min ago) - should skip")
    axle4 = MockAxleAPI()
    axle4.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle4.fetch_axle_event = mock_fetch
    axle4.updated_at = (axle4.now_utc - timedelta(minutes=2)).strftime(TIME_FORMAT)

    fetch_called.clear()
    result = run_async(axle4.run(seconds=0, first=True))
    assert axle4.history_loaded is True, "Should still load history on first run"
    assert len(fetch_called) == 0, "Should not fetch on restart when updated_at is still fresh"
    print("    ✓ Skips fetch on restart when updated_at is still fresh")

    # Test 5: exactly 10 minutes - boundary: should fetch
    print("  Test 5: Exactly 10 minutes old - boundary fetch")
    axle5 = MockAxleAPI()
    axle5.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle5.fetch_axle_event = mock_fetch
    axle5.updated_at = (axle5.now_utc - timedelta(minutes=10)).strftime(TIME_FORMAT)

    fetch_called.clear()
    run_async(axle5.run(seconds=600, first=False))
    assert len(fetch_called) == 1, "Should fetch at exactly 10 min boundary"
    print("    ✓ Fetches at exactly 10 min boundary")

    print("  ✓ Run method time-based polling logic correct")
    return False


def _test_axle_publishes_state_after_fetch_failure(my_predbat=None):
    """Published state must reflect the current time even when the fetch itself fails.

    Otherwise a component stuck erroring (e.g. an expired API key) never republishes,
    so a cached event that has since ended keeps being reported as active forever.
    """
    print("Test: Axle API republishes state when fetch fails")

    async def failing_fetch():
        """Simulate a fetch that always raises, as if the Axle API key had expired."""
        raise RuntimeError("simulated persistent API failure (e.g. expired key)")

    now = datetime(2025, 12, 20, 14, 30, 0, tzinfo=timezone.utc)
    sensor_id = "binary_sensor.predbat_axle_event"

    # Scenario 1: cached event has already ended - state must flip to "off" even though
    # the fetch that would normally refresh it is broken.
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle._now_utc = now
    axle.current_event = {
        "start_time": "2025-12-20T12:00:00+0000",
        "end_time": "2025-12-20T13:00:00+0000",  # ended 90 minutes ago
        "import_export": "export",
        "pence_per_kwh": 100,
    }
    axle.updated_at = None  # force fetch_due True
    axle.fetch_axle_event = failing_fetch

    result = run_async(axle.run(seconds=600, first=False))

    assert result is True, "Run should still return True even when the fetch fails"
    assert axle.failures_total == 1, "Failure should be recorded"
    assert sensor_id in axle.dashboard_items, "State must still be published even though the fetch failed"
    assert axle.dashboard_items[sensor_id]["state"] == "off", "Expired cached event must not be reported as active forever just because fetching stopped working"

    print("    ✓ Expired event correctly reported off despite fetch failure")

    # Scenario 2: cached event is still within its own window - state should still
    # correctly show "on" from the cached data alone.
    axle2 = MockAxleAPI()
    axle2.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle2._now_utc = now
    axle2.current_event = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T16:00:00+0000",  # still active
        "import_export": "export",
        "pence_per_kwh": 100,
    }
    axle2.updated_at = None
    axle2.fetch_axle_event = failing_fetch

    run_async(axle2.run(seconds=600, first=False))

    assert sensor_id in axle2.dashboard_items, "State must still be published even though the fetch failed"
    assert axle2.dashboard_items[sensor_id]["state"] == "on", "Still-active cached event should remain correctly reported on"

    print("    ✓ Still-active event correctly reported on despite fetch failure")

    print("  ✓ State republished from cached data regardless of fetch outcome")
    return False


def _test_axle_history_loading(my_predbat=None):
    """Test loading event history from sensor on startup"""
    print("Test: Axle API history loading")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    now = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Simulate existing sensor state with history
    past_event_1 = {
        "start_time": datetime(2025, 12, 19, 14, 0, 0, tzinfo=timezone.utc),
        "end_time": datetime(2025, 12, 19, 16, 0, 0, tzinfo=timezone.utc),
        "import_export": "import",
    }
    future_event = {
        "start_time": datetime(2025, 12, 21, 14, 0, 0, tzinfo=timezone.utc),
        "end_time": datetime(2025, 12, 21, 16, 0, 0, tzinfo=timezone.utc),
        "import_export": "export",
    }

    # Store in mock state
    sensor_id = "binary_sensor.predbat_axle_event"
    axle._state_store[sensor_id] = {
        "state": "off",
        "attributes": {
            "event_history": [past_event_1, future_event],  # Mix of past and future
        },
    }

    # Load history
    run_async(axle.load_event_history())

    # Should only load past events
    assert len(axle.event_history) == 1, "Should only load past events"
    assert axle.event_history[0]["import_export"] == "import"
    assert axle.history_loaded is True

    print("  ✓ History loading filters future events correctly")
    return False


def _test_axle_history_cleanup(my_predbat=None):
    """Test cleanup of events older than AXLE_HISTORY_DAYS"""
    print("Test: Axle API history cleanup")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    now = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Add events at different ages (as strings - how they're stored in sensor)
    old_event = {
        "start_time": "2025-12-10T14:00:00+0000",
        "end_time": "2025-12-10T16:00:00+0000",
        "import_export": "import",
    }
    recent_event = {
        "start_time": "2025-12-19T14:00:00+0000",
        "end_time": "2025-12-19T16:00:00+0000",
        "import_export": "export",
    }

    axle.event_history = [old_event, recent_event]

    # Run cleanup
    axle.cleanup_event_history()

    # Should only keep events within AXLE_HISTORY_DAYS (9) days
    assert len(axle.event_history) == 1, "Should remove events older than 9 days"
    assert axle.event_history[0]["import_export"] == "export"

    # An event 8.5 days old is kept: the History view's billing comparison reaches back 7 whole local days
    week_old_event = {
        "start_time": "2025-12-12T03:00:00+0000",
        "end_time": "2025-12-12T05:00:00+0000",
        "import_export": "export",
    }
    axle.event_history = [week_old_event]
    axle.cleanup_event_history()
    assert len(axle.event_history) == 1, "Should keep an event 8.5 days old for the History view's oldest billed day"

    print("  ✓ History cleanup removes old events correctly")
    return False


def _test_axle_fetch_sessions(my_predbat=None):
    """Test fetching Axle sessions from sensor (current + history)"""
    print("Test: Axle API fetch sessions")

    from axle import fetch_axle_sessions

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    # Configure axle_session in config_args
    sensor_id = "binary_sensor.predbat_axle_event"
    axle.config_args["axle_session"] = sensor_id

    # Set current time
    now = datetime(2025, 12, 20, 15, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Simulate sensor state with both current event and history (as strings)
    current_event = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T16:00:00+0000",
        "import_export": "export",
        "pence_per_kwh": 100,
    }

    past_event_1 = {
        "start_time": "2025-12-19T10:00:00+0000",
        "end_time": "2025-12-19T12:00:00+0000",
        "import_export": "import",
        "pence_per_kwh": 100,
    }

    past_event_2 = {
        "start_time": "2025-12-18T14:00:00+0000",
        "end_time": "2025-12-18T16:00:00+0000",
        "import_export": "export",
        "pence_per_kwh": 100,
    }

    # Store in mock state
    axle._state_store[sensor_id] = {
        "state": "on",
        "attributes": {
            "event_current": [current_event],
            "event_history": [past_event_1, past_event_2],
        },
    }

    # Fetch sessions
    sessions = fetch_axle_sessions(axle)

    # Should return all events (current + history)
    assert len(sessions) == 3, "Should return current event + 2 history events"

    # Verify current event is included (as strings)
    assert sessions[0]["start_time"] == "2025-12-20T14:00:00+0000"
    assert sessions[0]["import_export"] == "export"
    assert sessions[0]["pence_per_kwh"] == 100

    # Verify history events are included (as strings)
    assert sessions[1]["start_time"] == "2025-12-19T10:00:00+0000"
    assert sessions[1]["import_export"] == "import"

    assert sessions[2]["start_time"] == "2025-12-18T14:00:00+0000"
    assert sessions[2]["import_export"] == "export"

    print("  ✓ Fetch sessions returns current + history correctly")
    return False


def _test_axle_load_slot_export(my_predbat=None):
    """
    Test that load_axle_slot increases export rates by pence_per_kwh for export events
    """
    from axle import load_axle_slot
    from datetime import datetime, timezone

    print("Testing load_axle_slot export rate increase...")

    # Create a mock base object with necessary attributes
    class MockBase:
        def __init__(self):
            self.midnight_utc = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.now_utc = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 10 * 60  # 10:00 AM
            self.forecast_minutes = 24 * 60  # 24 hours
            self.prefix = "predbat"

            # Initialise rate_export with base rates for each minute
            self.rate_export = {}
            for minute in range(self.forecast_minutes):
                self.rate_export[minute] = 5.0  # Base rate of 5p/kWh

            self.rate_import = {}
            self.load_scaling_dynamic = {}
            self.load_scaling_saving = 0.5
            self.load_scaling_free = 0.0

        def log(self, message):
            print(f"  [LOG] {message}")

        def call_notify(self, message):
            """Mock notify method"""
            self.log_messages.append("Alert: " + message)

        def time_abs_str(self, minutes):
            return f"{minutes//60:02d}:{minutes%60:02d}"

        def get_arg(self, name, indirect=True):
            return None

    base = MockBase()

    # Create an export event from 14:00 to 16:00 (2 hours) with 100p/kWh payment
    # Use ISO 8601 string format since load_axle_slot expects strings
    start_time = "2024-01-01T14:00:00+00:00"
    end_time = "2024-01-01T16:00:00+00:00"

    axle_sessions = [
        {
            "start_time": start_time,
            "end_time": end_time,
            "import_export": "export",
            "pence_per_kwh": 100.0,
        }
    ]

    # Get the rate before the event
    start_minutes = 14 * 60  # 14:00 = 840 minutes
    end_minutes = 16 * 60  # 16:00 = 960 minutes

    original_rate_before = base.rate_export[start_minutes]

    # Load the Axle export slot
    rate_replicate = {}
    load_axle_slot(base, axle_sessions, base.rate_export, export=True, rate_replicate=rate_replicate)

    # Verify rates were increased by 100p/kWh during the event period
    for minute in range(start_minutes, end_minutes):
        expected_rate = original_rate_before + 100.0  # 5.0 + 100.0 = 105.0
        actual_rate = base.rate_export[minute]
        assert actual_rate == expected_rate, f"Rate at minute {minute} should be {expected_rate}, got {actual_rate}"
        assert rate_replicate.get(minute) == "saving", f"Minute {minute} should be marked as 'saving' in rate_replicate"
        assert base.load_scaling_dynamic.get(minute) == base.load_scaling_saving, f"load_scaling_dynamic at minute {minute} should be {base.load_scaling_saving}, got {base.load_scaling_dynamic.get(minute)}"

    # Verify rates outside the event period were NOT modified
    assert base.rate_export[start_minutes - 1] == 5.0, "Rate before event should be unchanged"
    assert base.rate_export[end_minutes] == 5.0, "Rate at end_minutes (not inclusive) should be unchanged"
    assert base.load_scaling_dynamic.get(start_minutes - 1) is None, "load_scaling_dynamic before event should be unchanged"
    assert base.load_scaling_dynamic.get(end_minutes) is None, "load_scaling_dynamic after event should be unchanged"

    # Verify the event was logged
    print("  ✓ Export rates increased by 100p/kWh for 2-hour period (14:00-16:00)")
    print(f"  ✓ Rate at 14:00 changed from {original_rate_before} to {base.rate_export[start_minutes]}")
    print(f"  ✓ Rate at 13:59 unchanged: {base.rate_export[start_minutes - 1]}")
    print(f"  ✓ Rate at 16:00 unchanged: {base.rate_export[end_minutes]}")
    print(f"  ✓ {len(rate_replicate)} minutes marked as 'saving' events")
    print(f"  ✓ load_scaling_saving ({base.load_scaling_saving}) applied to {len(base.load_scaling_dynamic)} minutes in export event")

    return False


def _test_axle_load_slot_export_boosts_import_rate(my_predbat=None):
    """
    Test that load_axle_slot also raises rate_import for an export-direction session.

    Exporting during an Axle event earns a premium, so charging instead carries the same
    opportunity cost - the import rate should reflect that too, not just the export rate.
    """
    from axle import load_axle_slot
    from datetime import datetime, timezone

    print("Testing load_axle_slot export event also boosts rate_import...")

    class MockBase:
        def __init__(self):
            self.midnight_utc = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.now_utc = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 10 * 60
            self.forecast_minutes = 24 * 60
            self.prefix = "predbat"
            self.rate_import = {minute: 15.0 for minute in range(self.forecast_minutes)}
            self.load_scaling_dynamic = {}
            self.load_scaling_saving = 0.5
            self.load_scaling_free = 0.0

        def log(self, message):
            print(f"  [LOG] {message}")

        def time_abs_str(self, minutes):
            return f"{minutes // 60:02d}:{minutes % 60:02d}"

    base = MockBase()

    axle_sessions = [
        {
            "start_time": "2024-01-01T14:00:00+00:00",
            "end_time": "2024-01-01T16:00:00+00:00",
            "import_export": "export",
            "pence_per_kwh": 100.0,
        }
    ]

    start_minutes = 14 * 60
    end_minutes = 16 * 60

    rate_replicate = {}
    load_axle_slot(base, axle_sessions, base.rate_import, export=False, rate_replicate=rate_replicate)

    for minute in range(start_minutes, end_minutes):
        assert base.rate_import[minute] == 115.0, f"rate_import at minute {minute} should be boosted to 115.0 (15.0 + 100), got {base.rate_import[minute]}"
        assert rate_replicate.get(minute) == "saving"

    assert base.rate_import[start_minutes - 1] == 15.0, "Rate before event should be unchanged"
    assert base.rate_import[end_minutes] == 15.0, "Rate at end_minutes (not inclusive) should be unchanged"

    # load_scaling_saving is only set on the export=True call (see _test_axle_load_slot_export);
    # an export-direction session processed here (export=False) should not touch it.
    assert base.load_scaling_dynamic == {}, "Processing rate_import should not set load_scaling_dynamic for an export session"

    print("  ✓ rate_import boosted by 100p/kWh for the export event's 2-hour period")

    return False


def _test_axle_load_slot_import(my_predbat=None):
    """
    Test that load_axle_slot decreases import rates by pence_per_kwh and applies load_scaling_free for import events
    """
    from axle import load_axle_slot
    from datetime import datetime, timezone

    print("Testing load_axle_slot import rate decrease...")

    class MockBase:
        def __init__(self):
            self.midnight_utc = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.now_utc = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 10 * 60  # 10:00 AM
            self.forecast_minutes = 24 * 60  # 24 hours
            self.prefix = "predbat"

            # Initialise rate_import with base rates for each minute
            self.rate_import = {}
            for minute in range(self.forecast_minutes):
                self.rate_import[minute] = 30.0  # Base rate of 30p/kWh

            self.rate_export = {}
            self.load_scaling_dynamic = {}
            self.load_scaling_saving = 0.5
            self.load_scaling_free = 0.0

        def log(self, message):
            print(f"  [LOG] {message}")

        def time_abs_str(self, minutes):
            return f"{minutes//60:02d}:{minutes%60:02d}"

        def get_arg(self, name, indirect=True):
            return None

    base = MockBase()

    start_time = "2024-01-01T02:00:00+00:00"
    end_time = "2024-01-01T04:00:00+00:00"

    axle_sessions = [
        {
            "start_time": start_time,
            "end_time": end_time,
            "import_export": "import",
            "pence_per_kwh": 10.0,
        }
    ]

    start_minutes = 2 * 60  # 02:00 = 120 minutes
    end_minutes = 4 * 60  # 04:00 = 240 minutes

    original_rate = base.rate_import[start_minutes]

    rate_replicate = {}
    load_axle_slot(base, axle_sessions, base.rate_import, export=False, rate_replicate=rate_replicate)

    # Verify import rates were decreased by pence_per_kwh during the event period
    for minute in range(start_minutes, end_minutes):
        expected_rate = original_rate - 10.0  # 30.0 - 10.0 = 20.0
        actual_rate = base.rate_import[minute]
        assert actual_rate == expected_rate, f"Import rate at minute {minute} should be {expected_rate}, got {actual_rate}"
        assert rate_replicate.get(minute) == "saving", f"Minute {minute} should be marked as 'saving' in rate_replicate"
        assert base.load_scaling_dynamic.get(minute) == base.load_scaling_free, f"load_scaling_dynamic at minute {minute} should be {base.load_scaling_free}, got {base.load_scaling_dynamic.get(minute)}"

    # Verify outside the event period were NOT modified
    assert base.rate_import[start_minutes - 1] == 30.0, "Import rate before event should be unchanged"
    assert base.rate_import[end_minutes] == 30.0, "Import rate at end_minutes (not inclusive) should be unchanged"
    assert base.load_scaling_dynamic.get(start_minutes - 1) is None, "load_scaling_dynamic before event should be unchanged"
    assert base.load_scaling_dynamic.get(end_minutes) is None, "load_scaling_dynamic after event should be unchanged"

    print("  ✓ Import rates decreased by 10p/kWh for 2-hour period (02:00-04:00)")
    print(f"  ✓ Rate at 02:00 changed from {original_rate} to {base.rate_import[start_minutes]}")
    print(f"  ✓ Rate at 01:59 unchanged: {base.rate_import[start_minutes - 1]}")
    print(f"  ✓ Rate at 04:00 unchanged: {base.rate_import[end_minutes]}")
    print(f"  ✓ {len(rate_replicate)} minutes marked as 'saving' events")
    print(f"  ✓ load_scaling_free ({base.load_scaling_free}) applied to {len(base.load_scaling_dynamic)} minutes in import event")

    return False


def _test_axle_byok_export_event_boosts_import_rate(my_predbat=None):
    """
    A BYOK Axle export event pays a premium to export, so charging (importing) instead during
    the same window carries the same opportunity cost - Predbat should not see it as free to
    charge cheaply for the whole period. load_axle_slot now applies an export-direction
    session's pence_per_kwh to both rate_export and rate_import (mirroring how Octopus saving
    sessions boost both directions), so the single event Axle reports is enough - no need to
    fabricate a second session.

    Regression test for: BYOK export events only boosted rate_export, leaving rate_import
    untouched for the event period.
    """
    from axle import load_axle_slot, fetch_axle_sessions
    from datetime import datetime, timezone

    print("Test: BYOK Axle export event also boosts the import rate")

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    now = datetime(2025, 12, 20, 13, 30, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    json_data = {"start_time": "2025-12-20T14:00:00Z", "end_time": "2025-12-20T16:00:00Z", "import_export": "export", "updated_at": "2025-12-20T13:45:00Z"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()

    # The event hasn't started yet, so it's only visible via event_current - no history entry
    # is needed or created for it to be seen ahead of time.
    assert axle.event_history == [], "Future export event should not be in history yet"

    class MockBase:
        def __init__(self):
            self.midnight_utc = datetime(2025, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 13 * 60 + 30
            self.forecast_minutes = 24 * 60
            self.rate_import = {minute: 15.0 for minute in range(24 * 60)}
            self.rate_export = {minute: 5.0 for minute in range(24 * 60)}
            self.load_scaling_dynamic = {}
            self.load_scaling_saving = 0.5
            self.load_scaling_free = 0.0
            self.prefix = "predbat"

        def log(self, message):
            pass

        def time_abs_str(self, minutes):
            return f"{minutes // 60:02d}:{minutes % 60:02d}"

        def get_state_wrapper(self, entity_id, default=None, attribute=None):
            sensor = axle.dashboard_items.get(entity_id)
            if not sensor:
                return default
            if attribute:
                return sensor["attributes"].get(attribute, default)
            return sensor["state"]

        def get_arg(self, name, indirect=True):
            return "binary_sensor.predbat_axle_event"

    base = MockBase()
    axle_sessions = fetch_axle_sessions(base)
    assert len(axle_sessions) == 1, "Only the single export event should be reported, no synthetic companion"

    rate_replicate_import = {}
    rate_replicate_export = {}
    load_axle_slot(base, axle_sessions, base.rate_import, export=False, rate_replicate=rate_replicate_import)
    load_axle_slot(base, axle_sessions, base.rate_export, export=True, rate_replicate=rate_replicate_export)

    start_minutes = 14 * 60
    end_minutes = 16 * 60
    for minute in range(start_minutes, end_minutes):
        assert base.rate_import[minute] == 115.0, f"rate_import at minute {minute} should be boosted to 115.0 (15.0 + 100 opportunity cost), got {base.rate_import[minute]}"
        assert base.rate_export[minute] == 105.0, f"rate_export at minute {minute} should still be boosted to 105.0, got {base.rate_export[minute]}"

    print("  ✓ Import rate boosted by pence_per_kwh during the Axle export event window")
    print("  ✓ Export rate still boosted, from the same single session")

    return False


def _test_axle_active_function(my_predbat=None):
    """Test fetch_axle_active function to check if VPP event is currently active"""
    print("Testing fetch_axle_active function...")

    # Test with active event
    now = datetime.now(timezone.utc)
    active_event = {
        "id": "evt_active_123",
        "start_time": (now - timedelta(hours=1)).strftime(TIME_FORMAT),
        "end_time": (now + timedelta(hours=1)).strftime(TIME_FORMAT),
        "import_export": "export",
        "status": "active",
        "payment_pence_per_kwh": 150,
    }

    # Create test interface with active event sensor
    test_interface = MockAxleAPI()
    test_interface.config_args["axle_session"] = "binary_sensor.predbat_axle_event"

    # Manually set the sensor state to "on" since fetch_axle_event hasn't been called yet
    test_interface.dashboard_item(
        entity_id="binary_sensor.predbat_axle_event",
        state="on",
        attributes={"event_current": [active_event], "event_history": []},
    )

    # Test fetch_axle_active returns True when event is active
    from axle import fetch_axle_active

    result = fetch_axle_active(test_interface)
    assert result is True, "fetch_axle_active should return True when sensor is 'on'"

    # Test with no active event
    test_interface.dashboard_item(
        entity_id="binary_sensor.predbat_axle_event",
        state="off",
        attributes={"event_current": [], "event_history": []},
    )

    result = fetch_axle_active(test_interface)
    assert result is False, "fetch_axle_active should return False when sensor is 'off'"

    # Test with missing sensor (no axle_session config)
    test_interface_no_config = MockAxleAPI()
    test_interface_no_config.config_args["axle_session"] = None

    result = fetch_axle_active(test_interface_no_config)
    assert result is False, "fetch_axle_active should return False when axle_session is not configured"

    print("✓ fetch_axle_active function test passed")
    return False


def _test_axle_active_from_event_window(my_predbat=None):
    """fetch_axle_active follows the event window at the caller's clock, not the last published on/off state (GH#6522)"""
    from axle import fetch_axle_active

    failed = False
    start = datetime(2026, 12, 4, 15, 30, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    axle = MockAxleAPI()
    axle.config_args["axle_session"] = "binary_sensor.predbat_axle_event"
    axle.current_event = {"start_time": start.strftime(TIME_FORMAT), "end_time": end.strftime(TIME_FORMAT), "import_export": "export", "pence_per_kwh": 100}

    # The Axle loop last published a minute before the start, so the sensor still reads "off"
    axle._now_utc = start - timedelta(minutes=1)
    axle.publish_axle_event()
    if axle.dashboard_items["binary_sensor.predbat_axle_event"]["state"] != "off":
        print("ERROR: setup expected the sensor to be published 'off' before the event")
        failed = True
    if fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should be False before the event starts")
        failed = True

    # The plan cycle at the start reads that stale "off" state but the window says the event is running
    axle._now_utc = start
    if not fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should be True at the event start even though the published state is still 'off'")
        failed = True

    # The Axle loop last published a minute before the end, so the sensor still reads "on"
    axle._now_utc = end - timedelta(minutes=1)
    axle.publish_axle_event()
    if axle.dashboard_items["binary_sensor.predbat_axle_event"]["state"] != "on":
        print("ERROR: setup expected the sensor to be published 'on' during the event")
        failed = True
    axle._now_utc = end
    if fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should be False at the event end even though the published state is still 'on'")
        failed = True

    # A sensor without the event_current attribute falls back to its on/off state
    axle._state_store["binary_sensor.predbat_axle_event"] = {"state": "on", "attributes": {}}
    if not fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should fall back to the 'on' state when the sensor has no event_current")
        failed = True
    axle._state_store["binary_sensor.predbat_axle_event"] = {"state": "off", "attributes": {}}
    if fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should fall back to the 'off' state when the sensor has no event_current")
        failed = True

    # Unreadable event times also fall back to the state
    axle._state_store["binary_sensor.predbat_axle_event"] = {"state": "on", "attributes": {"event_current": [{"start_time": "not a time", "end_time": "nor this"}]}}
    if not fetch_axle_active(axle):
        print("ERROR: fetch_axle_active should fall back to the state when the event times cannot be parsed")
        failed = True

    return failed


def _test_axle_read_only_at_event_start(my_predbat=None):
    """fetch_config_options() goes read-only on the plan cycle at the event start, and leaves it on the cycle at the end (GH#6522)"""
    if my_predbat is None:
        print("Skipped: needs a PredBat instance")
        return False

    failed = False
    entity_id = "binary_sensor.predbat_axle_event"
    saved_args = dict(my_predbat.args)
    saved_now_utc = my_predbat.now_utc
    saved_item = my_predbat.ha_interface.dummy_items.get(entity_id)
    try:
        my_predbat.args["axle_control"] = True
        my_predbat.args["axle_session"] = entity_id
        my_predbat.load_user_config()

        start = my_predbat.now_utc
        end = start + timedelta(hours=1)
        event = {"start_time": start.strftime(TIME_FORMAT), "end_time": end.strftime(TIME_FORMAT), "import_export": "export", "pence_per_kwh": 100}

        # Start of the event: the Axle loop has not yet republished, so the state is still "off"
        my_predbat.ha_interface.set_state(entity_id, "off", attributes={"event_current": [event], "event_history": []})
        my_predbat.fetch_config_options()
        if not (my_predbat.set_read_only and my_predbat.set_read_only_axle):
            print("ERROR: the plan cycle at the event start should be read-only, got set_read_only {} set_read_only_axle {}".format(my_predbat.set_read_only, my_predbat.set_read_only_axle))
            failed = True

        # End of the event: the state is still "on" but the window has closed
        my_predbat.now_utc = end
        my_predbat.ha_interface.set_state(entity_id, "on", attributes={"event_current": [event], "event_history": [event]})
        my_predbat.fetch_config_options()
        if my_predbat.set_read_only or my_predbat.set_read_only_axle:
            print("ERROR: the plan cycle at the event end should not be read-only, got set_read_only {} set_read_only_axle {}".format(my_predbat.set_read_only, my_predbat.set_read_only_axle))
            failed = True
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.now_utc = saved_now_utc
        if saved_item is None:
            my_predbat.ha_interface.dummy_items.pop(entity_id, None)
        else:
            my_predbat.ha_interface.dummy_items[entity_id] = saved_item
        my_predbat.fetch_config_options()

    return failed


def _test_axle_managed_initialization(my_predbat=None):
    """Test managed mode initialisation with valid and missing params"""
    print("Test: Managed mode initialisation")

    # Valid managed mode config
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret", api_base_url="https://api-sandbox.axle.energy")
    assert axle.managed_mode is True, "managed_mode should be True"
    assert axle.site_id == "site_123"
    assert axle.partner_username == "user@test.com"
    assert axle.partner_password == "secret"
    assert axle.api_base_url == "https://api-sandbox.axle.energy"
    assert axle.api_key is None, "api_key should be None in managed mode"
    print("  ✓ Valid managed mode initialisation")

    # Missing site_id should disable managed mode
    axle2 = MockAxleAPI()
    axle2.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id=None, partner_username="user@test.com", partner_password="secret")
    assert axle2.managed_mode is False, "managed_mode should be False when site_id missing"
    assert any("site_id" in msg for msg in axle2.log_messages), "Should log missing site_id"
    print("  ✓ Missing site_id disables managed mode")

    # Missing all managed params
    axle3 = MockAxleAPI()
    axle3.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True)
    assert axle3.managed_mode is False, "managed_mode should be False when all params missing"
    assert any("partner_username" in msg for msg in axle3.log_messages)
    assert any("partner_password" in msg for msg in axle3.log_messages)
    print("  ✓ Missing all params disables managed mode")

    return False


def _test_axle_managed_price_curve_processing(my_predbat=None):
    """Test price curve GBP/MWh to p/kWh conversion and session creation"""
    print("Test: Managed mode price curve processing")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    now = datetime(2025, 12, 20, 14, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Mock price curve data (GBP/MWh)
    price_curve = {
        "half_hourly_traded_prices": [
            {"start_timestamp": "2025-12-20T14:00:00Z", "price_gbp_per_mwh": 50.0},
            {"start_timestamp": "2025-12-20T14:30:00Z", "price_gbp_per_mwh": -20.0},
            {"start_timestamp": "2025-12-20T15:00:00Z", "price_gbp_per_mwh": None},  # Should be skipped
        ]
    }

    axle._process_price_curve(price_curve)

    # 2 valid slots × 1 session each = 2 events. load_axle_slot applies an export-direction
    # session to both rate_export and rate_import, so a single session per slot is enough.
    assert len(axle.event_history) == 2, f"Expected 2 events, got {len(axle.event_history)}"
    assert all(e["import_export"] == "export" for e in axle.event_history)

    # First slot: 50 GBP/MWh → 5.0 p/kWh
    first = [e for e in axle.event_history if "14:00:00" in e["start_time"]][0]
    assert first["pence_per_kwh"] == 5.0, f"Expected 5.0, got {first['pence_per_kwh']}"

    # Second slot: -20 GBP/MWh = -2.0 p/kWh (negative wholesale price passes straight through,
    # so load_axle_slot lowers both rate_export and rate_import for this slot)
    second = [e for e in axle.event_history if "14:30:00" in e["start_time"]][0]
    assert second["pence_per_kwh"] == -2.0, f"Expected -2.0, got {second['pence_per_kwh']}"

    # Null price slot should be skipped
    null_events = [e for e in axle.event_history if "15:00:00" in e.get("start_time", "")]
    assert len(null_events) == 0, "Null price slots should be skipped"

    print("  ✓ Price curve conversion correct (GBP/MWh → p/kWh)")
    print("  ✓ One session created per slot (load_axle_slot applies it to both directions)")
    print("  ✓ Null prices skipped")
    return False


def _test_axle_managed_event_dedup(my_predbat=None):
    """Test event deduplication by start_time and import_export direction"""
    print("Test: Managed mode event deduplication")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    now = datetime(2025, 12, 20, 14, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Add an export event
    event1 = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T14:30:00+0000",
        "import_export": "export",
        "pence_per_kwh": 5.0,
    }
    axle.add_event_to_history(event1, allow_future=True)
    assert len(axle.event_history) == 1

    # Add import at same time — should NOT be deduped (different direction)
    event2 = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T14:30:00+0000",
        "import_export": "import",
        "pence_per_kwh": -5.0,
    }
    axle.add_event_to_history(event2, allow_future=True)
    assert len(axle.event_history) == 2, "Different directions should not dedup"

    # Add duplicate export at same time — SHOULD be deduped (same start + direction)
    event3 = {
        "start_time": "2025-12-20T14:00:00+0000",
        "end_time": "2025-12-20T14:30:00+0000",
        "import_export": "export",
        "pence_per_kwh": 6.0,  # Updated price
    }
    axle.add_event_to_history(event3, allow_future=True)
    assert len(axle.event_history) == 2, "Same start_time + direction should dedup"
    # Price should be updated
    export_event = [e for e in axle.event_history if e["import_export"] == "export"][0]
    assert export_event["pence_per_kwh"] == 6.0, "Deduped event should have updated price"

    print("  ✓ Different directions at same time are kept separately")
    print("  ✓ Same direction at same time is deduped with update")
    return False


def _test_axle_managed_future_events(my_predbat=None):
    """Test that managed mode allows future events via allow_future=True"""
    print("Test: Managed mode future events")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    now = datetime(2025, 12, 20, 14, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Future event (tomorrow)
    future_event = {
        "start_time": "2025-12-21T14:00:00+0000",
        "end_time": "2025-12-21T14:30:00+0000",
        "import_export": "export",
        "pence_per_kwh": 5.0,
    }

    # Without allow_future, should be rejected
    axle.add_event_to_history(future_event, allow_future=False)
    assert len(axle.event_history) == 0, "Future event should be rejected without allow_future"

    # With allow_future, should be accepted
    axle.add_event_to_history(future_event, allow_future=True)
    assert len(axle.event_history) == 1, "Future event should be accepted with allow_future"

    print("  ✓ Future events rejected without allow_future")
    print("  ✓ Future events accepted with allow_future")
    return False


def _test_axle_managed_publish(my_predbat=None):
    """Test that managed_mode attribute appears in published sensor"""
    print("Test: Managed mode publish attributes")

    # Test BYOK mode
    axle_byok = MockAxleAPI()
    axle_byok.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle_byok.publish_axle_event()

    sensor = axle_byok.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor["attributes"]["managed_mode"] is False, "BYOK should have managed_mode=False"

    # Test managed mode
    axle_managed = MockAxleAPI()
    axle_managed.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")
    axle_managed.publish_axle_event()

    sensor = axle_managed.dashboard_items["binary_sensor.predbat_axle_event"]
    assert sensor["attributes"]["managed_mode"] is True, "Managed should have managed_mode=True"

    print("  ✓ managed_mode attribute correctly set in sensor")
    return False


def _test_axle_managed_disabled_without_creds(my_predbat=None):
    """Test managed mode falls back to disabled when credentials are missing"""
    print("Test: Managed mode disabled without credentials")

    axle = MockAxleAPI()
    axle.initialize(
        api_key=None,
        pence_per_kwh=100,
        automatic=False,
        managed_mode=True,
        site_id="site_123",
        partner_username=None,
        partner_password=None,
    )

    assert axle.managed_mode is False, "Should disable managed mode without credentials"
    assert any("partner_username" in msg for msg in axle.log_messages)
    assert any("partner_password" in msg for msg in axle.log_messages)

    # BYOK mode warning only appears when managed_mode was False from the start
    # (elif branch). When managed was True but failed, only the managed error is logged.
    axle2 = MockAxleAPI()
    axle2.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=False)
    assert any("BYOK" in msg for msg in axle2.log_messages), "Should warn about BYOK needing api_key"

    print("  ✓ Managed mode disabled when credentials missing")
    print("  ✓ BYOK warning logged when managed_mode=False and no api_key")
    return False


def _test_axle_managed_get_partner_token(my_predbat=None):
    """Test _get_partner_token: success, caching, missing token, and auth failure"""
    print("Test: Managed mode partner token auth")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    # Test 1: Successful token fetch
    auth_response = create_aiohttp_mock_response(status=200, json_data={"access_token": "tok_abc123"})
    auth_session = create_aiohttp_mock_session(mock_response=auth_response)

    with patch("aiohttp.ClientSession", return_value=auth_session):
        token = run_async(axle._get_partner_token())

    assert token == "tok_abc123", f"Expected tok_abc123, got {token}"
    assert axle.partner_token == "tok_abc123"
    assert axle.partner_token_expiry is not None
    print("  ✓ Token fetched successfully")

    # Test 2: Cached token returned without HTTP call
    call_count = [0]
    original_return = auth_session.__aenter__

    async def counting_aenter(*args):
        call_count[0] += 1
        return await original_return(*args)

    auth_session.__aenter__ = counting_aenter

    with patch("aiohttp.ClientSession", return_value=auth_session):
        token2 = run_async(axle._get_partner_token())

    assert token2 == "tok_abc123", "Should return cached token"
    assert call_count[0] == 0, "Should not make HTTP call for cached token"
    print("  ✓ Cached token returned without HTTP call")

    # Test 3: Auth response missing access_token
    axle2 = MockAxleAPI()
    axle2.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    empty_token_response = create_aiohttp_mock_response(status=200, json_data={"token_type": "bearer"})
    empty_token_session = create_aiohttp_mock_session(mock_response=empty_token_response)

    with patch("aiohttp.ClientSession", return_value=empty_token_session):
        token3 = run_async(axle2._get_partner_token())

    assert token3 is None, "Should return None when access_token missing from response"
    assert axle2.partner_token is None, "Should not cache empty token"
    assert any("missing access_token" in msg for msg in axle2.log_messages), "Should log missing token warning"
    print("  ✓ Missing access_token handled correctly")

    # Test 4: Auth failure (401)
    axle3 = MockAxleAPI()
    axle3.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="bad_pass")

    fail_response = create_aiohttp_mock_response(status=401)
    fail_session = create_aiohttp_mock_session(mock_response=fail_response)

    with patch("aiohttp.ClientSession", return_value=fail_session):
        token4 = run_async(axle3._get_partner_token())

    assert token4 is None, "Should return None on auth failure"
    assert any("auth failed" in msg for msg in axle3.log_messages), "Should log auth failure"
    print("  ✓ Auth failure returns None")

    return False


def _test_axle_managed_fetch_end_to_end(my_predbat=None):
    """Test full managed fetch: auth -> price curve -> sessions created"""
    print("Test: Managed mode end-to-end fetch")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    now = datetime(2025, 12, 20, 14, 15, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    # Auth response (POST)
    auth_json = {"access_token": "tok_managed_123"}
    # Price curve response (GET)
    price_curve_json = {
        "half_hourly_traded_prices": [
            {"start_timestamp": "2025-12-20T14:00:00Z", "price_gbp_per_mwh": 80.0},
            {"start_timestamp": "2025-12-20T14:30:00Z", "price_gbp_per_mwh": 60.0},
        ]
    }

    # We need POST to return auth, GET to return price curve
    # The mock session uses the same response for both, so we use side_effect on ClientSession
    call_order = [0]

    def session_factory(*args, **kwargs):
        call_order[0] += 1
        if call_order[0] == 1:
            # First session: auth (POST)
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=auth_json))
        else:
            # Second session: price curve (GET)
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=price_curve_json))

    with patch("aiohttp.ClientSession", side_effect=session_factory):
        run_async(axle.fetch_axle_event())
    axle.publish_axle_event()  # run() always republishes after a fetch attempt

    # Should have 2 events: 2 slots × 1 session each
    assert len(axle.event_history) == 2, f"Expected 2 events, got {len(axle.event_history)}"

    # Check conversion: 80 GBP/MWh = 8.0 p/kWh
    assert all(e["import_export"] == "export" for e in axle.event_history)
    first_export = [e for e in axle.event_history if "14:00:00" in e["start_time"]][0]
    assert first_export["pence_per_kwh"] == 8.0

    # Sensor should be published
    sensor_id = "binary_sensor.predbat_axle_event"
    assert sensor_id in axle.dashboard_items, "Sensor should be published"
    sensor = axle.dashboard_items[sensor_id]
    assert sensor["attributes"]["managed_mode"] is True

    # Current event should be the active export slot (14:00 is active at 14:15)
    assert axle.current_event["import_export"] == "export"
    assert "14:00:00" in axle.current_event["start_time"]

    assert axle.failures_total == 0
    assert any("Price curve processed successfully" in msg for msg in axle.log_messages)

    print("  ✓ Auth + price curve fetch works end-to-end")
    print("  ✓ Sessions created with correct prices")
    print("  ✓ Current event set to active export slot")
    return False


def _test_axle_managed_token_retry(my_predbat=None):
    """Test token invalidation and retry when price curve fetch fails"""
    print("Test: Managed mode token invalidation and retry")

    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    now = datetime(2025, 12, 20, 14, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    auth_json = {"access_token": "tok_fresh_456"}
    price_curve_json = {
        "half_hourly_traded_prices": [
            {"start_timestamp": "2025-12-20T14:00:00Z", "price_gbp_per_mwh": 50.0},
        ]
    }

    # Sequence: auth OK -> price curve 401 (fail) -> auth OK (re-auth) -> price curve OK
    call_order = [0]

    def session_factory(*args, **kwargs):
        call_order[0] += 1
        if call_order[0] == 1:
            # First auth
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=auth_json))
        elif call_order[0] == 2:
            # Price curve fails with 401 (client error, no retry in _request_with_retry)
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=401))
        elif call_order[0] == 3:
            # Re-auth after token invalidation
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=auth_json))
        else:
            # Retry price curve succeeds
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=price_curve_json))

    with patch("aiohttp.ClientSession", side_effect=session_factory):
        with patch("asyncio.sleep"):
            run_async(axle.fetch_axle_event())

    # Should succeed after retry: 1 slot × 1 session = 1 event
    assert len(axle.event_history) == 1, f"Expected 1 event after token retry, got {len(axle.event_history)}"
    assert axle.partner_token == "tok_fresh_456"

    # Verify token was invalidated and re-fetched
    assert call_order[0] == 4, f"Expected 4 HTTP calls (auth, fail, re-auth, success), got {call_order[0]}"
    assert any("Price curve processed successfully" in msg for msg in axle.log_messages)

    print("  ✓ Token invalidated after price curve failure")
    print("  ✓ Re-auth and retry succeeds")

    # Test 2: Both attempts fail — should record failure
    axle2 = MockAxleAPI()
    axle2.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")
    axle2._now_utc = now

    call_order2 = [0]

    def session_factory_all_fail(*args, **kwargs):
        call_order2[0] += 1
        if call_order2[0] in (1, 3):
            # Auth succeeds
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data=auth_json))
        else:
            # Price curve always fails
            return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=401))

    with patch("aiohttp.ClientSession", side_effect=session_factory_all_fail):
        with patch("asyncio.sleep"):
            run_async(axle2.fetch_axle_event())

    assert axle2.failures_total == 1, f"Expected 1 failure, got {axle2.failures_total}"
    assert len(axle2.event_history) == 0, "No events should be created on complete failure"
    assert any("No price curve data after retry" in msg for msg in axle2.log_messages)
    print("  ✓ Complete failure after retry records failure correctly")

    return False


def _axle_discovery_api(managed=False):
    """An AxleAPI with its event sensor published, in BYOK or managed mode."""
    api = MockAxleAPI()
    api.automatic = True
    if managed:
        api.managed_mode = True
        api.site_id = "site-4471"
        api.partner_username = "partner@example.com"
        api.partner_password = "partner-secret"
        api.partner_token = "eyJhbGciOiJIUzI1NiJ9.partner"
    api.publish_axle_event()
    return api


def _test_axle_discovery_none_when_disabled(my_predbat=None):
    """With no API key and no managed site Axle is disabled, so there is no programme to describe."""
    api = MockAxleAPI()
    api.api_key = None
    assert api.build_discovery() is None
    return 0


def _test_axle_discovery_byok_programme(my_predbat=None):
    """A BYOK account is a vpp programme that rewrites rates through the axle_session sensor, with no meter it can name."""
    report = _axle_discovery_api().build_discovery()
    assert report["automatic"] is True
    programme = report["programmes"][0]
    assert programme["device_id"] == "axle:vpp", programme
    assert programme["kind"] == "vpp"
    assert "meter" not in programme, "Axle does not know which supply point it is enrolled on"
    assert programme["info"] == {"vendor": "Axle Energy", "mode": "byok"}, programme
    assert programme["effects"] == ["rate_override"], programme
    assert programme["entities"] == {"axle_session": {"entity_id": "binary_sensor.predbat_axle_event", "domain": "binary_sensor", "access": "r"}}, programme
    assert "test_api_key" not in str(report), "the API key never reaches the report"
    return 0


def _test_axle_discovery_managed_programme(my_predbat=None):
    """A managed site is keyed by its site id; the partner login, password and token never reach the report."""
    report = _axle_discovery_api(managed=True).build_discovery()
    programme = report["programmes"][0]
    assert programme["device_id"] == "axle:site:site-4471", programme
    assert programme["account_ids"] == {"site_id": "site-4471"}, programme
    assert programme["info"]["mode"] == "managed"
    for secret in ("partner@example.com", "partner-secret", "eyJhbGciOiJIUzI1NiJ9"):
        assert secret not in str(report), secret
    return 0


def _test_axle_discovery_forces_read_only_effect(my_predbat=None):
    """With axle_control on, an active session puts Predbat in read-only mode, so the programme says so."""
    api = _axle_discovery_api()
    api.config_args["axle_control"] = True
    assert api.build_discovery()["programmes"][0]["effects"] == ["rate_override", "forces_read_only"]
    return 0


def _test_axle_discovery_round_trip(my_predbat=None):
    """Through the real Coordinator: no warnings, and kind, effects and the entity survive validation."""
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("axle", _axle_discovery_api(managed=True).build_discovery())
    programme = coordinator.catalogue()["programmes"][0]
    assert not [line for line in logs if line.startswith("Warn")], logs
    assert programme["kind"] == "vpp" and programme["effects"] == ["rate_override"], programme
    assert programme["account_ids"] == {"site_id": "site-4471"}, programme
    assert "axle_session" in programme["entities"], programme
    return 0


def _test_axle_discovery_run_files_report(my_predbat=None):
    """run() files the report after publishing, on every cycle."""
    api = MockAxleAPI()
    api.updated_at = api.now_utc.isoformat()  # fresh, so run() does not fetch
    filed = []
    api.report_discovery = filed.append
    assert run_async(api.run(60, False)) is True
    assert len(filed) == 1 and filed[0]["programmes"][0]["kind"] == "vpp", filed
    return 0


def _test_axle_history_sensor_strings(my_predbat=None):
    """Sensor-fallback history load: string end_times parse via fromisoformat, unparseable
    ones are skipped, future ones are held back, and the event_current / updated_at
    attributes are picked up alongside the history."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    now = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    past_event = {"start_time": "2025-12-19T14:00:00+0000", "end_time": "2025-12-19T16:00:00+0000", "import_export": "import"}
    garbage_event = {"start_time": "2025-12-19T14:00:00+0000", "end_time": "not-a-date", "import_export": "import"}
    future_event = {"start_time": "2025-12-21T14:00:00+0000", "end_time": "2025-12-21T16:00:00+0000", "import_export": "export"}
    current = [{"start_time": "2025-12-20T16:00:00+0000", "end_time": "2025-12-20T18:00:00+0000", "import_export": "export"}]

    sensor_id = "binary_sensor.predbat_axle_event"
    axle._state_store[sensor_id] = {
        "state": "off",
        "attributes": {
            "event_history": [past_event, garbage_event, future_event],
            "event_current": current,
            "updated_at": "2025-12-20T16:30:00+0000",
        },
    }

    run_async(axle.load_event_history())

    assert len(axle.event_history) == 1, f"Only the parseable past event should load, got {axle.event_history}"
    assert axle.event_history[0] is past_event
    assert axle.current_event is current[0], "The event_current attribute should become the current event"
    assert axle.updated_at == "2025-12-20T16:30:00+0000", "updated_at attribute should be restored"
    assert axle.history_loaded is True
    assert any("Loaded 1 past events from sensor history" in msg for msg in axle.log_messages), axle.log_messages

    print("  ✓ Sensor-fallback history load handles string timestamps, garbage, future events, event_current and updated_at")
    return False


def _test_axle_history_storage_fallback(my_predbat=None):
    """Storage fallback: with no sensor state at all, history comes from the storage
    component; a storage that raises on load is warned about, not fatal."""
    stored = {
        ("axle", "event_history"): {
            "event_history": [{"start_time": "2025-12-19T14:00:00+0000", "end_time": "2025-12-19T16:00:00+0000", "import_export": "import"}],
            "current_event": {"start_time": "2025-12-20T16:00:00+0000", "end_time": "2025-12-20T18:00:00+0000", "import_export": "export"},
            "updated_at": "2025-12-20T16:30:00+0000",
        }
    }

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    _attach_storage(axle, FakeStorage(data=dict(stored)))

    run_async(axle.load_event_history())

    assert len(axle.event_history) == 1, f"History should load from storage, got {axle.event_history}"
    assert axle.current_event["import_export"] == "export"
    assert axle.updated_at == "2025-12-20T16:30:00+0000"
    assert axle.history_loaded is True
    assert any("Loaded 1 past events from storage" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ History loads from storage when no sensor state exists")

    # A storage that raises on load logs the documented warning; loading is still marked done.
    axle2 = MockAxleAPI()
    axle2.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    _attach_storage(axle2, FakeStorage(load_error=RuntimeError("disk on fire")))

    run_async(axle2.load_event_history())

    assert axle2.event_history == [], "A failing storage must not invent history"
    assert axle2.history_loaded is True
    assert any("Failed to load event history from storage" in msg for msg in axle2.log_messages), axle2.log_messages
    print("  ✓ A raising storage is warned about, not fatal")

    return False


def _test_axle_save_event_history(my_predbat=None):
    """save_event_history persists history, current event and updated_at to storage,
    and warns (rather than raising) when the save fails."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    storage = FakeStorage()
    _attach_storage(axle, storage)

    axle.event_history = [{"start_time": "2025-12-19T14:00:00+0000", "end_time": "2025-12-19T16:00:00+0000", "import_export": "import"}]
    axle.current_event = {"start_time": "2025-12-20T16:00:00+0000", "end_time": "2025-12-20T18:00:00+0000", "import_export": "export"}
    axle.updated_at = "2025-12-20T16:30:00+0000"

    run_async(axle.save_event_history())

    assert storage.data[("axle", "event_history")] == {
        "event_history": axle.event_history,
        "current_event": axle.current_event,
        "updated_at": axle.updated_at,
    }, storage.data
    print("  ✓ save_event_history persists to storage")

    # A failing save is warned about, not raised.
    axle2 = MockAxleAPI()
    axle2.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    _attach_storage(axle2, FakeStorage(save_error=RuntimeError("disk full")))
    axle2.event_history = [{"start_time": "s", "end_time": "e"}]

    run_async(axle2.save_event_history())

    assert any("Failed to save event history" in msg for msg in axle2.log_messages), axle2.log_messages
    print("  ✓ A failing save is warned about, not fatal")

    return False


def _test_axle_history_cleanup_invalid_timestamps(my_predbat=None):
    """cleanup_event_history skips events whose end_time cannot be parsed and keeps
    the ones inside the retention window."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    now = datetime(2025, 12, 20, 17, 0, 0, tzinfo=timezone.utc)
    axle._now_utc = now

    axle.event_history = [
        {"start_time": "garbage", "end_time": "garbage", "import_export": "import"},
        {"start_time": "2025-12-19T14:00:00+0000", "end_time": "2025-12-19T16:00:00+0000", "import_export": "export"},
        {"start_time": "2025-12-19T14:00:00+0000", "end_time": None, "import_export": "import"},
    ]

    axle.cleanup_event_history()

    assert len(axle.event_history) == 1, f"Only the parseable recent event should survive, got {axle.event_history}"
    assert axle.event_history[0]["import_export"] == "export"
    print("  ✓ Cleanup skips events with unparseable timestamps")
    return False


def _test_axle_add_event_validation(my_predbat=None):
    """add_event_to_history rejects events with missing timestamps and warns on
    unparseable ones, leaving history untouched."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    axle.add_event_to_history({"start_time": None, "end_time": None, "import_export": "import", "pence_per_kwh": 100})
    axle.add_event_to_history({})
    assert axle.event_history == [], f"Events without timestamps should be rejected, got {axle.event_history}"
    print("  ✓ Events without timestamps are rejected")

    axle.add_event_to_history({"start_time": "garbage", "end_time": "2025-12-19T16:00:00+0000", "import_export": "import", "pence_per_kwh": 100})
    assert axle.event_history == [], f"Events with unparseable start_time should be rejected, got {axle.event_history}"
    assert any("Unable to parse start_time" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ Events with unparseable start_time are rejected with a warning")

    return False


def _test_axle_server_error_retry(my_predbat=None):
    """A 5xx response retries with exponential backoff and gives up after max_retries,
    recording the failure once."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    call_count = [0]

    def get_session(*args, **kwargs):
        call_count[0] += 1
        return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=503))

    with patch("aiohttp.ClientSession", side_effect=get_session):
        with patch("asyncio.sleep") as mock_sleep:
            run_async(axle.fetch_axle_event())

            assert call_count[0] == 3, f"Should retry 3 times on 5xx, got {call_count[0]}"
            assert mock_sleep.call_count == 2, "Should sleep between retries"
            sleep_calls = [call[0][0] for call in mock_sleep.call_args_list]
            assert sleep_calls == [1, 2], f"Expected [1, 2] second backoff sleeps, got {sleep_calls}"

    assert axle.failures_total == 1, "Failure should be recorded once after exhausting retries"
    assert any("Server error 503, retrying" in msg for msg in axle.log_messages), axle.log_messages
    assert any("Server error 503 after 3 attempts" in msg for msg in axle.log_messages), axle.log_messages
    assert any("No event data in response" in msg for msg in axle.log_messages), axle.log_messages

    print("  ✓ 5xx responses retry with backoff then give up")
    return False


def _test_axle_partner_token_exception(my_predbat=None):
    """An exception while opening the auth session is warned about and yields no token."""
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    with patch("aiohttp.ClientSession", side_effect=Exception("session factory down")):
        token = run_async(axle._get_partner_token())

    assert token is None, "An auth exception should yield no token"
    assert any("Partner auth exception" in msg for msg in axle.log_messages), axle.log_messages

    print("  ✓ Partner token auth exception is warned, not raised")
    return False


def _test_axle_byok_fetch_without_api_key(my_predbat=None):
    """BYOK fetch without an API key logs the configuration error and records one failure."""
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False)

    run_async(axle.fetch_axle_event())

    assert axle.failures_total == 1, "Failure should be recorded when the API key is missing"
    assert any("Cannot fetch event" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ BYOK fetch without an API key fails gracefully")
    return False


def _test_axle_byok_garbage_timestamps(my_predbat=None):
    """Unparseable start/end/updated_at in a 200 response are each warned about and
    dropped; the event is treated as having no window."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)

    json_data = {"start_time": "garbage", "end_time": "garbage", "import_export": "import", "updated_at": "garbage"}
    mock_response = create_aiohttp_mock_response(status=200, json_data=json_data)
    mock_session = create_aiohttp_mock_session(mock_response=mock_response)

    with patch("aiohttp.ClientSession", return_value=mock_session):
        run_async(axle.fetch_axle_event())

    assert axle.current_event["start_time"] is None, "Unparseable start_time should be dropped"
    assert axle.current_event["end_time"] is None, "Unparseable end_time should be dropped"
    assert axle.updated_at is None, "Unparseable updated_at should be dropped"
    for needle in ("Failed to parse start_time", "Failed to parse end_time", "Failed to parse updated_at"):
        assert any(needle in msg for msg in axle.log_messages), f"Missing warning for {needle}: {axle.log_messages}"
    assert any("No scheduled event" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ Garbage event timestamps are warned about and dropped")
    return False


def _test_axle_managed_no_site_id(my_predbat=None):
    """Managed fetch without a site id warns and makes no HTTP call at all."""
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")
    axle.site_id = None  # site id lost at runtime (e.g. a config edit between cycles)

    session_calls = [0]

    def get_session(*args, **kwargs):
        session_calls[0] += 1
        return create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=200, json_data={}))

    with patch("aiohttp.ClientSession", side_effect=get_session):
        run_async(axle.fetch_axle_event())

    assert session_calls[0] == 0, "No HTTP call should be made without a site id"
    assert any("Managed mode requires site_id" in msg for msg in axle.log_messages), axle.log_messages
    assert axle.failures_total == 0, "A missing site id is a configuration warning, not a fetch failure"
    print("  ✓ Managed fetch without a site id warns and skips")
    return False


def _test_axle_managed_token_failure(my_predbat=None):
    """Managed fetch records a failure when partner auth fails, without reaching the price curve."""
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    fail_response = create_aiohttp_mock_response(status=401)
    fail_session = create_aiohttp_mock_session(mock_response=fail_response)

    with patch("aiohttp.ClientSession", return_value=fail_session):
        run_async(axle.fetch_axle_event())

    assert axle.failures_total == 1, "Failure should be recorded when no token can be obtained"
    assert any("Could not obtain partner token" in msg for msg in axle.log_messages), axle.log_messages
    assert any("Partner auth failed" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ Managed fetch records a failure when partner auth fails")
    return False


def _test_axle_price_curve_bad_slots(my_predbat=None):
    """Price curve slots without a start timestamp or with an unparseable one are skipped
    with a warning; the current-event scan tolerates unparseable history entries."""
    axle = MockAxleAPI()
    axle.initialize(api_key=None, pence_per_kwh=100, automatic=False, managed_mode=True, site_id="site_123", partner_username="user@test.com", partner_password="secret")

    axle.event_history = [
        {"start_time": "garbage", "end_time": "garbage", "import_export": "export"},
        {"import_export": "export"},  # missing start_time key entirely
    ]

    data = {
        "half_hourly_traded_prices": [
            {"price_gbp_per_mwh": 50.0},  # no start_timestamp
            {"price_gbp_per_mwh": 60.0, "start_timestamp": "garbage"},  # unparseable
            {"price_gbp_per_mwh": None, "start_timestamp": "2025-12-20T14:00:00+0000"},  # null price
        ]
    }

    axle._process_price_curve(data)

    assert axle.event_history == [
        {"start_time": "garbage", "end_time": "garbage", "import_export": "export"},
        {"import_export": "export"},
    ], f"No sessions should be added for bad slots, got {axle.event_history}"
    assert any("Failed to parse price curve timestamp" in msg for msg in axle.log_messages), axle.log_messages
    assert any("Processed 0 price curve slots" in msg for msg in axle.log_messages), axle.log_messages
    assert axle.current_event == {"start_time": None, "end_time": None, "import_export": None, "pence_per_kwh": None}, axle.current_event
    assert axle.updated_at is not None, "updated_at should still be stamped"
    print("  ✓ Bad price curve slots are skipped; the current-event scan tolerates garbage history")
    return False


def _test_axle_publish_unparseable_event(my_predbat=None):
    """publish_axle_event warns and reports 'off' when the event window cannot be parsed;
    axle_event_in_window returns None for a non-dict event."""
    from axle import axle_event_in_window

    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle.current_event = {"start_time": "garbage", "end_time": "garbage", "import_export": "import", "pence_per_kwh": 100}

    axle.publish_axle_event()

    assert any("Unable to parse event times" in msg for msg in axle.log_messages), axle.log_messages
    published = axle.dashboard_items.get("binary_sensor.predbat_axle_event")
    assert published is not None and published["state"] == "off", published
    print("  ✓ Publish warns and reports off for an unparseable event window")

    assert axle_event_in_window("not a dict", axle.now_utc) is None, "A non-dict event has no window"
    assert axle_event_in_window(None, axle.now_utc) is None, "None has no window"
    print("  ✓ axle_event_in_window returns None for non-dict events")
    return False


def _test_axle_automatic_config(my_predbat=None):
    """With automatic on, run() binds the axle_session entity via automatic_config."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=True)

    with patch("aiohttp.ClientSession", return_value=create_aiohttp_mock_session(mock_response=create_aiohttp_mock_response(status=401))):
        run_async(axle.run(seconds=0, first=True))

    assert axle.config_args.get("axle_session") == "binary_sensor.predbat_axle_event", axle.config_args
    assert any("Automatic configuration of entities" in msg for msg in axle.log_messages), axle.log_messages
    print("  ✓ Automatic configuration binds the axle_session entity")
    return False


def _test_axle_run_garbage_updated_at(my_predbat=None):
    """An unparseable updated_at is treated as stale: run() fetches rather than skipping."""
    axle = MockAxleAPI()
    axle.initialize(api_key="test_key", pence_per_kwh=100, automatic=False)
    axle.updated_at = "garbage"

    fetch_called = []

    async def mock_fetch():
        fetch_called.append(True)

    axle.fetch_axle_event = mock_fetch

    run_async(axle.run(seconds=0, first=False))

    assert len(fetch_called) == 1, f"A garbage updated_at should force a fetch, fetches: {len(fetch_called)}"
    print("  ✓ run() treats an unparseable updated_at as stale")
    return False


def _test_axle_load_slot_defaults_and_bad_times(my_predbat=None):
    """load_axle_slot defaults rate_replicate when omitted and skips sessions whose
    start/end cannot be decoded, warning once for them."""
    from axle import load_axle_slot

    class SlotBase:
        """Minimal base for load_axle_slot: minutes clock, rate dicts and a log."""

        def __init__(self):
            """Initialise the rate dicts and the minutes clock."""
            self.midnight_utc = datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            self.now_utc = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
            self.minutes_now = 10 * 60
            self.forecast_minutes = 24 * 60
            self.prefix = "predbat"
            self.rate_export = {minute: 5.0 for minute in range(self.forecast_minutes)}
            self.rate_import = {}
            self.load_scaling_dynamic = {}
            self.load_scaling_saving = 0.5
            self.load_scaling_free = 0.0
            self.log_messages = []

        def log(self, message):
            """Record log messages."""
            self.log_messages.append(message)

        def call_notify(self, message):
            """Record notifications as log messages."""
            self.log_messages.append("Alert: " + message)

        def time_abs_str(self, minutes):
            """Format a minute offset as HH:MM."""
            return f"{minutes // 60:02d}:{minutes % 60:02d}"

        def get_arg(self, name, indirect=True):
            """No configuration for this base."""
            return None

    base = SlotBase()

    axle_sessions = [
        {"start_time": "garbage", "end_time": "garbage", "import_export": "export", "pence_per_kwh": 10.0},
        {"start_time": "2024-01-01T14:00:00+00:00", "end_time": "2024-01-01T16:00:00+00:00", "import_export": "export", "pence_per_kwh": 100.0},
    ]

    # No rate_replicate passed: the function defaults it and still applies the valid session.
    load_axle_slot(base, axle_sessions, base.rate_export, export=True)

    assert base.rate_export[14 * 60] == 105.0, f"Valid export session should boost rate_export, got {base.rate_export[14 * 60]}"
    assert any("Unable to decode Axle VPP session start/end time" in msg for msg in base.log_messages), base.log_messages
    print("  ✓ load_axle_slot defaults rate_replicate and skips undecodable sessions")
    return False
