# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import asyncio
import copy
import threading
import time
import solis as solis_module
from datetime import datetime, timedelta, UTC
from unittest.mock import MagicMock, patch
from solis import SolisAPI, SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_CHARGE_TIME, SOLIS_CID_CHARGE_SOC_BASE, SOLIS_CID_CHARGE_CURRENT, SOLIS_CID_DISCHARGE_ENABLE_BASE, SOLIS_CID_BATTERY_CAPACITY
from solis import SOLIS_CID_BATTERY_FORCE_CHARGE_SOC, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, SOLIS_CID_CHARGE_DISCHARGE_SETTINGS
from solis import SOLIS_CID_STORAGE_MODE, SOLIS_BIT_GRID_CHARGING, SOLIS_BIT_TOU_MODE, SOLIS_LEGACY_USER_WINS, SOLIS_RECORD_SETTINGS
from solis import SOLIS_CID_TOU_V2_MODE, SOLIS_CID_LIST_TOU_V2
from solis import SOLIS_CID_ALLOW_EXPORT, SOLIS_ALLOW_EXPORT_ON, SOLIS_ALLOW_EXPORT_OFF, SOLIS_CID_BATTERY_RESERVE_SOC
from solis import SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, SOLIS_CID_BATTERY_RECOVERY_SOC, SOLIS_CID_DISCHARGE_SOC
from solis import SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT, SOLIS_CID_DISCHARGE_CURRENT, SOLIS_CID_DISCHARGE_TIME
from solis import SOLIS_CID_POWER_LIMIT, SOLIS_BIT_BACKUP_MODE
from solis import SOLIS_READ_ENDPOINT, SOLIS_READ_BATCH_ENDPOINT, SOLIS_CONTROL_ENDPOINT, SOLIS_INVERTER_LIST_ENDPOINT, SOLIS_INVERTER_DETAIL_ENDPOINT
from solis import get_solis_mode_enum, compute_solis_mode_value, parse_cid_int, parse_cid_number, cid_value_matches
from solis import ENUM_OTHER, ENUM_SELF_USE, ENUM_SELF_USE_NO_GRID_CHARGING, ENUM_FEED_IN_PRIORITY, ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, ENUM_SELF_USE_HOLD
from solis import SOLIS_BIT_SELF_USE, SOLIS_BIT_FEED_IN_PRIORITY, SOLIS_BIT_OFF_GRID
from solis import SOLIS_CID_MAX_EXPORT_POWER, SOLIS_CLOUD_CAPABILITIES
from coordinator import inverter_definition, validate_report
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters


class MockBase:
    """Mock base object for get_arg calls"""

    def __init__(self, prefix="predbat"):
        self.prefix = prefix
        self.args = {}
        # No component registry, so no discovery coordinator, as for a standalone CLI run (mock_base.MockBase)
        self.components = None

    def get_arg(self, key, default=None, **kwargs):
        """Mock get_arg method - prefix, then anything a test put in args, else the default"""
        if key == "prefix":
            return self.prefix
        return self.args.get(key, default)


class MockSolisAPI(SolisAPI):
    """Mock SolisAPI class for testing without ComponentBase dependencies"""

    def __init__(self, prefix="predbat"):
        # Don't call parent __init__ to avoid ComponentBase
        self.prefix = prefix
        self.api_key = "test_key"
        self.api_secret = "test_secret"
        # OAuth state — mirrors what SolisAPI.initialize()/_init_oauth sets for api-key mode,
        # so tests exercise the same attributes the real component reads directly.
        self.auth_method = "api_key"
        self.access_token = None
        self.oauth_failed = False
        self.oauth_failed_reason = ""
        self._same_token_count = 0
        self._forced_refresh_after = 0
        self.base_url = "https://api.soliscloud.com"
        self.automatic = False
        self.session = None
        # Entity callbacks queue here for the component loop to drain; the real
        # __init__ (skipped above) sets this.
        self.queued_events = []
        self.charge_slot_holding = {}
        # Guards the slot schedule, which slot events change from the caller's loop; the real __init__ sets both
        self.schedule_lock = threading.Lock()
        self.schedules_loaded = set()
        self.nominal_voltage = 48.0
        self.live_voltage_last_known = {}
        self.nominal_voltage_reported = {}
        self.nominal_pack_voltage = None
        self.capacity_voltage_warned = set()
        self.storage_mode_unreadable_warned = set()
        self.storage_mode_refused_warned = set()
        # No wall-clock pause in tests; the settle re-read itself is asserted by the tests that
        # care about it, and every other test would just be waiting for nothing.
        self.verify_settle_seconds = 0
        self.control_event_loop = None
        self.read_only_reset_error = ""
        self.read_only_reset_progress = 0.0
        self.detail_summary_logged = {}
        self.slot_limits_logged = {}
        self.response_observer = None
        self.slot_current_probed = {}
        self.slot_current_probes_loaded = False
        self.slot_probe_no_slot_logged = set()
        self.slot_probe_pending_logged = set()
        self.slot_probe_failures = {}
        self.slot_probe_retry_at = {}
        self.mode_asserted_for = {}
        self.slot_direction_deferred = {}
        self.control_enable = True
        self.parallel_slaves = {}
        self.parallel_slot_current_max = None
        self.parallel_slaves_warned = set()
        self.parallel_folded = None
        self.configured_inverter_sn = []
        self.inverter_sn = []

        # Mock base object for get_arg calls
        self.base = MockBase(prefix)

        # Cache structures
        self.cached_values = {}
        self.inverter_details = {}
        self.parallel_battery_count = {}
        self.max_charge_current = {}
        self.max_discharge_current = {}
        self.charge_discharge_time_windows = {}
        self.cached_infos = {}
        self.slots_reset = set()
        self.quota_exhausted_until = None
        self.datalogger_offline_until = {}
        self.datalogger_cooldown_code = {}
        self.export_blocked_warned = set()
        self.automatic_config_done = False
        self.automatic_unavailable_warned = False
        self.no_battery_logged = set()
        self.battery_seen = set()
        self.automatic_check_logged = set()
        self.tou_v2_mode_saved = None
        self.time_windows_reload_pending = set()

        # Timezone for now_utc_exact property (from ComponentBase)
        self.local_tz = datetime.now().astimezone().tzinfo
        self._test_now_utc_exact = None  # Set to a datetime to override now_utc_exact in tests

        # Logging
        self.log_messages = []
        self.dashboard_items = {}

        # Track method calls
        self.read_and_write_cid_calls = []
        self.set_storage_mode_calls = []

    def log(self, message):
        """Mock log method"""
        self.log_messages.append(message)
        print(message)

    def call_notify(self, message):
        """Mock notify method"""
        self.log_messages.append("Alert: " + message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Mock dashboard_item method"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes}

    def get_state_wrapper(self, entity_id, default=None):
        """Mock get_state_wrapper method"""
        if entity_id in self.dashboard_items:
            return self.dashboard_items[entity_id]["state"]
        return default

    def set_arg(self, key, value):
        """Mock set_arg method"""
        pass

    def get_arg(self, name, default=None):
        """Mock get_arg"""
        return default

    @property
    def now_utc_exact(self):
        """Allow tests to override the current time via _test_now_utc_exact"""
        if self._test_now_utc_exact is not None:
            return self._test_now_utc_exact
        return datetime.now(self.local_tz)

    def is_tou_v2_mode(self, sn):
        """Mock is_tou_v2_mode - can be overridden in tests"""
        # Default to V1 mode unless overridden
        return getattr(self, "_test_v2_mode", False)

    async def read_and_write_cid(self, inverter_sn, cid, value, field_description=None):
        """Mock read_and_write_cid - track calls"""
        self.read_and_write_cid_calls.append({"inverter_sn": inverter_sn, "cid": cid, "value": str(value), "field_description": field_description})  # Convert to string like real implementation

        # Update cache to simulate successful write
        if inverter_sn not in self.cached_values:
            self.cached_values[inverter_sn] = {}
        self.cached_values[inverter_sn][cid] = str(value)

        return True

    # Note: read_cid and _with_retry are NOT mocked - use real implementations from SolisAPI

    async def set_storage_mode_if_needed(self, inverter_sn, mode):
        """Override to track calls for write_time_windows tests, or use real implementation"""
        if hasattr(self, "_mock_storage_mode") and self._mock_storage_mode:
            # Mock mode: just track the call
            self.set_storage_mode_calls.append({"inverter_sn": inverter_sn, "mode": mode})
            return True
        else:
            # Real mode: use parent implementation
            return await SolisAPI.set_storage_mode_if_needed(self, inverter_sn, mode)

    # Note: encode_time_windows and set_storage_mode are NOT mocked - use real implementation from SolisAPI


async def test_fetch_entity_data():
    """Test fetch_entity_data fetches values from HA entities and updates cache"""
    print("\n=== Test: fetch_entity_data ===")

    api = MockSolisAPI()
    inverter_sn = "010262229130043"
    api.inverter_sn = [inverter_sn]
    api.nominal_voltage = 48.0
    api.max_charge_current[inverter_sn] = 62
    api.max_discharge_current[inverter_sn] = 62

    # Pre-populate time windows with some slots (simulating decode_time_windows output)
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
        },
        2: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
        },
    }

    # Mock HA entity states - simulate what publish_entities would have created
    # Charge slot 1
    api.dashboard_items[f"switch.predbat_solis_{inverter_sn}_charge_slot1_enable"] = {"state": "on", "attributes": {}}
    api.dashboard_items[f"select.predbat_solis_{inverter_sn}_charge_slot1_start_time"] = {"state": "02:30:00", "attributes": {}}
    api.dashboard_items[f"select.predbat_solis_{inverter_sn}_charge_slot1_end_time"] = {"state": "05:30:00", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn}_charge_slot1_soc"] = {"state": "95", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn}_charge_slot1_power"] = {"state": "3000", "attributes": {}}  # 3000W = ~62A at 48.0V

    # Discharge slot 1
    api.dashboard_items[f"switch.predbat_solis_{inverter_sn}_discharge_slot1_enable"] = {"state": "off", "attributes": {}}
    api.dashboard_items[f"select.predbat_solis_{inverter_sn}_discharge_slot1_start_time"] = {"state": "16:00:00", "attributes": {}}
    api.dashboard_items[f"select.predbat_solis_{inverter_sn}_discharge_slot1_end_time"] = {"state": "19:00:00", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn}_discharge_slot1_soc"] = {"state": "20", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn}_discharge_slot1_power"] = {"state": "2400", "attributes": {}}  # 2400W = ~49A at 48.0V

    # Charge slot 2 - partial data
    api.dashboard_items[f"switch.predbat_solis_{inverter_sn}_charge_slot2_enable"] = {"state": "off", "attributes": {}}
    api.dashboard_items[f"select.predbat_solis_{inverter_sn}_charge_slot2_start_time"] = {"state": "00:00:00", "attributes": {}}
    # No end_time entity exists (None return case)

    # Call fetch_entity_data
    await api.fetch_entity_data(inverter_sn)

    # Verify charge slot 1 values were fetched
    slot1 = api.charge_discharge_time_windows[inverter_sn][1]
    assert slot1["charge_enable"] == 1, f"Expected charge_enable=1, got {slot1['charge_enable']}"
    assert slot1["charge_start_time"] == "02:30", f"Expected charge_start_time='02:30', got {slot1['charge_start_time']}"
    assert slot1["charge_end_time"] == "05:30", f"Expected charge_end_time='05:30', got {slot1['charge_end_time']}"
    assert slot1["charge_soc"] == 95, f"Expected charge_soc=95, got {slot1['charge_soc']}"
    # Power converted to amps: 3000W / 48.0V = 62.5A, clamped to max 62A
    expected_charge_current = int(3000 / 48.0)  # ~62A
    assert slot1["charge_current"] == expected_charge_current, f"Expected charge_current={expected_charge_current}, got {slot1['charge_current']}"

    # Verify discharge slot 1 values were fetched
    assert slot1["discharge_enable"] == 0, f"Expected discharge_enable=0, got {slot1['discharge_enable']}"
    assert slot1["discharge_start_time"] == "16:00", f"Expected discharge_start_time='16:00', got {slot1['discharge_start_time']}"
    assert slot1["discharge_end_time"] == "19:00", f"Expected discharge_end_time='19:00', got {slot1['discharge_end_time']}"
    assert slot1["discharge_soc"] == 20, f"Expected discharge_soc=20, got {slot1['discharge_soc']}"
    # Power converted to amps: 2400W / 48.0V = 49.58A
    expected_discharge_current = int(2400 / 48.0)  # ~49A
    assert slot1["discharge_current"] == expected_discharge_current, f"Expected discharge_current={expected_discharge_current}, got {slot1['discharge_current']}"

    # Verify slot 2 values (only enable and start_time were available)
    slot2 = api.charge_discharge_time_windows[inverter_sn][2]
    assert slot2["charge_enable"] == 0, f"Expected charge_enable=0 for slot 2, got {slot2['charge_enable']}"
    assert slot2["charge_start_time"] == "00:00", f"Expected charge_start_time='00:00' for slot 2, got {slot2['charge_start_time']}"
    # end_time should be unchanged (original value) since entity didn't exist
    assert slot2["charge_end_time"] == "00:00", f"Expected charge_end_time unchanged for slot 2"

    print("PASSED: fetch_entity_data correctly fetches and converts HA entity states")
    return False


async def test_fetch_entity_data_power_clamping():
    """Test fetch_entity_data clamps power to max current limits"""
    print("\n=== Test: fetch_entity_data power clamping ===")

    api = MockSolisAPI()
    inverter_sn = "TEST12345"
    api.inverter_sn = [inverter_sn]
    api.nominal_voltage = 48.0  # Simplified voltage
    api.max_charge_current[inverter_sn] = 50  # Max 50A
    api.max_discharge_current[inverter_sn] = 40  # Max 40A

    # Pre-populate time window
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
        }
    }

    inverter_sn_lower = inverter_sn.lower()
    # Set power values that would exceed max current when converted
    # Charge: 4800W / 48V = 100A, but max is 50A
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_charge_slot1_power"] = {"state": "4800", "attributes": {}}
    # Discharge: 3000W / 48V = 62.5A, but max is 40A
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_discharge_slot1_power"] = {"state": "3000", "attributes": {}}

    # Call fetch_entity_data
    await api.fetch_entity_data(inverter_sn)

    # Verify values were clamped to max
    slot1 = api.charge_discharge_time_windows[inverter_sn][1]
    assert slot1["charge_current"] == 50, f"Expected charge_current clamped to 50A, got {slot1['charge_current']}"
    assert slot1["discharge_current"] == 40, f"Expected discharge_current clamped to 40A, got {slot1['discharge_current']}"

    print("PASSED: fetch_entity_data correctly clamps power to max current limits")
    return False


async def test_fetch_entity_data_invalid_values():
    """Test fetch_entity_data handles invalid/non-numeric values gracefully"""
    print("\n=== Test: fetch_entity_data invalid values ===")

    api = MockSolisAPI()
    inverter_sn = "BAD_DATA"
    api.inverter_sn = [inverter_sn]
    api.nominal_voltage = 48.0
    api.max_charge_current[inverter_sn] = 62
    api.max_discharge_current[inverter_sn] = 62

    # Pre-populate time window with initial values
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_soc": 10,
            "discharge_current": 0,
        }
    }

    inverter_sn_lower = inverter_sn.lower()
    # Set invalid values
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_charge_slot1_soc"] = {"state": "not_a_number", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_charge_slot1_power"] = {"state": "invalid", "attributes": {}}
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_discharge_slot1_soc"] = {"state": None, "attributes": {}}  # None state
    api.dashboard_items[f"number.predbat_solis_{inverter_sn_lower}_discharge_slot1_power"] = {"state": "", "attributes": {}}  # Empty string

    # Call fetch_entity_data - should not crash
    await api.fetch_entity_data(inverter_sn)

    # Verify original values are unchanged (exception caught and passed)
    slot1 = api.charge_discharge_time_windows[inverter_sn][1]
    assert slot1["charge_soc"] == 100, f"Expected charge_soc unchanged at 100, got {slot1['charge_soc']}"
    assert slot1["charge_current"] == 0, f"Expected charge_current unchanged at 0, got {slot1['charge_current']}"
    assert slot1["discharge_soc"] == 10, f"Expected discharge_soc unchanged at 10, got {slot1['discharge_soc']}"
    assert slot1["discharge_current"] == 0, f"Expected discharge_current unchanged at 0, got {slot1['discharge_current']}"

    print("PASSED: fetch_entity_data handles invalid values gracefully")
    return False


def _run_discovery_filter(configured_sns, api_sns):
    """
    Helper: create a MockSolisAPI with the given configured SNs, call the real
    filter_inverter_sn() method, then replicate the post-filter warning from run().
    Returns (filtered_sn_list, log_messages).
    """
    api = MockSolisAPI()
    api.configured_inverter_sn = list(configured_sns)
    api.inverter_sn = []

    all_inverters = [{"sn": sn} for sn in api_sns]
    result = api.filter_inverter_sn(api.configured_inverter_sn, all_inverters)
    if all_inverters and not result:
        api.log("Warn: Solis API: No inverters found after filtering")

    return result, api.log_messages


async def test_inverter_sn_filter_exact_match():
    """Exact SN match: configured SN equals API SN"""
    print("\n=== Test: inverter_sn_filter exact match ===")

    result, _ = _run_discovery_filter(["ABC123"], ["ABC123", "XYZ999"])
    assert result == ["ABC123"], f"Expected ['ABC123'], got {result}"
    print("PASSED: exact match returns the correct inverter")
    return False


async def test_inverter_sn_filter_case_insensitive():
    """Case-insensitive match: configured lowercase, API returns uppercase"""
    print("\n=== Test: inverter_sn_filter case insensitive ===")

    # User configured lowercase; API returns uppercase hex digits
    result, _ = _run_discovery_filter(["abc123ff"], ["ABC123FF", "XYZ999"])
    assert result == ["ABC123FF"], f"Expected ['ABC123FF'], got {result}"
    print("PASSED: case-insensitive filter picks up uppercase API SN")

    # User configured uppercase; API returns lowercase
    result, _ = _run_discovery_filter(["ABC123FF"], ["abc123ff", "xyz999"])
    assert result == ["abc123ff"], f"Expected ['abc123ff'], got {result}"
    print("PASSED: case-insensitive filter picks up lowercase API SN")
    return False


async def test_inverter_sn_filter_not_found():
    """Configured SN not present in account: empty result + warning logged"""
    print("\n=== Test: inverter_sn_filter SN not found ===")

    result, logs = _run_discovery_filter(["DOESNOTEXIST"], ["ABC123", "XYZ999"])
    assert result == [], f"Expected [], got {result}"
    warn_logs = [m for m in logs if "not found in account" in m]
    assert len(warn_logs) == 1, f"Expected 1 warning, got {warn_logs}"
    assert "DOESNOTEXIST" in warn_logs[0], f"Warning should mention the missing SN: {warn_logs[0]}"
    no_filter_logs = [m for m in logs if "No inverters found after filtering" in m]
    assert len(no_filter_logs) == 1, f"Expected 'No inverters found' warning, got {no_filter_logs}"
    print("PASSED: missing SN logs warning and returns empty list")
    return False


async def test_inverter_sn_filter_no_config_uses_all():
    """No configured SN: all discovered inverters are used"""
    print("\n=== Test: inverter_sn_filter no config uses all ===")

    result, logs = _run_discovery_filter([], ["ABC123", "XYZ999", "PQR456"])
    assert result == ["ABC123", "XYZ999", "PQR456"], f"Expected all 3 inverters, got {result}"
    all_logs = [m for m in logs if "Using all" in m]
    assert len(all_logs) == 1, f"Expected 'Using all' log, got {all_logs}"
    print("PASSED: no configured SN uses all discovered inverters")
    return False


async def test_inverter_sn_filter_retry_stability():
    """Retry stability: after a failed first run empties inverter_sn, the retry still
    filters to the originally configured SN (not all inverters)."""
    print("\n=== Test: inverter_sn_filter retry stability ===")

    api = MockSolisAPI()
    # Simulate initialize(): configured_inverter_sn holds the user config; inverter_sn starts empty
    api.configured_inverter_sn = ["ABC123FF"]
    api.inverter_sn = []

    all_inverters = [{"sn": "ABC123FF"}, {"sn": "XYZ999"}, {"sn": "PQR456"}]

    # First run: filter succeeds
    api.inverter_sn = api.filter_inverter_sn(api.configured_inverter_sn, all_inverters)
    assert api.inverter_sn == ["ABC123FF"], f"First run: expected ['ABC123FF'], got {api.inverter_sn}"

    # Simulate a failed run that empties inverter_sn (e.g. network error mid-run)
    api.inverter_sn = []

    # Second run (retry): configured_inverter_sn is unchanged, so filter still returns the right SN
    api.inverter_sn = api.filter_inverter_sn(api.configured_inverter_sn, all_inverters)
    assert api.inverter_sn == ["ABC123FF"], f"Retry: expected ['ABC123FF'], got {api.inverter_sn}"
    print("PASSED: retry uses configured_inverter_sn, not the mutated empty inverter_sn")
    return False


async def test_inverter_sn_filter_multiple_sns():
    """Multiple configured SNs: only matching ones are returned"""
    print("\n=== Test: inverter_sn_filter multiple SNs ===")

    result, logs = _run_discovery_filter(["ABC123", "XYZ999"], ["ABC123", "XYZ999", "PQR456"])
    assert set(result) == {"ABC123", "XYZ999"}, f"Expected ABC123+XYZ999, got {result}"
    assert "PQR456" not in result, "PQR456 should not be included"

    # One configured SN present, one missing
    result, logs = _run_discovery_filter(["ABC123", "MISSING"], ["ABC123", "XYZ999"])
    assert result == ["ABC123"], f"Expected ['ABC123'], got {result}"
    warn_logs = [m for m in logs if "not found in account" in m and "MISSING" in m]
    assert len(warn_logs) == 1, f"Expected warning for MISSING SN, got {warn_logs}"
    print("PASSED: multiple SNs - only matching ones included, missing ones warned")
    return False


# ---------------------------------------------------------------------------
# run() method tests
# ---------------------------------------------------------------------------


class _FakeAiohttpSession:
    """Minimal fake aiohttp session — avoids real network connections in run() tests."""

    async def close(self):
        """Pretend to close the session."""
        pass


def _make_run_api(configured_sns=None, control_enable=True, automatic=False):
    """
    Return a MockSolisAPI with no-op async mocks for every method called by run().
    Tests override only the methods they care about.
    """
    api = MockSolisAPI()
    api.configured_inverter_sn = list(configured_sns or [])
    api.inverter_sn = []
    api.control_enable = control_enable
    api.automatic = automatic

    # Call-tracking lists/counters used by assertions
    api.fetch_inverter_details_calls = []
    api.poll_inverter_data_calls = []
    api.startup_reset_registers_calls = []
    api.reset_charge_windows_calls = []
    api.write_time_windows_calls = []
    api.publish_entities_calls = 0
    api.decode_time_windows_calls = []
    api.decode_time_windows_v2_calls = []
    api.fetch_entity_data_calls = []
    api.automatic_config_calls = 0
    api.update_success_timestamp_calls = 0

    async def mock_get_inverter_list():
        return []

    api.get_inverter_list = mock_get_inverter_list

    async def mock_fetch_inverter_details(sn):
        api.fetch_inverter_details_calls.append(sn)
        return True

    api.fetch_inverter_details = mock_fetch_inverter_details

    async def mock_poll_inverter_data(sn, cids, batch=True):
        api.poll_inverter_data_calls.append((sn, cids))
        return True

    api.poll_inverter_data = mock_poll_inverter_data

    async def mock_startup_reset_registers(sn):
        api.startup_reset_registers_calls.append(sn)

    api.startup_reset_registers = mock_startup_reset_registers

    async def mock_reset_charge_windows_if_needed(sn):
        api.reset_charge_windows_calls.append(sn)

    api.reset_charge_windows_if_needed = mock_reset_charge_windows_if_needed

    async def mock_write_time_windows_if_changed(sn):
        api.write_time_windows_calls.append(sn)
        # Mirror the real method, which reports whether every control register write verified
        return getattr(api, "_test_write_result", True)

    api.write_time_windows_if_changed = mock_write_time_windows_if_changed

    async def mock_publish_entities():
        api.publish_entities_calls += 1

    api.publish_entities = mock_publish_entities

    async def mock_decode_time_windows(sn):
        api.decode_time_windows_calls.append(sn)

    api.decode_time_windows = mock_decode_time_windows

    async def mock_decode_time_windows_v2(sn):
        api.decode_time_windows_v2_calls.append(sn)

    api.decode_time_windows_v2 = mock_decode_time_windows_v2

    async def mock_fetch_entity_data(sn):
        api.fetch_entity_data_calls.append(sn)

    api.fetch_entity_data = mock_fetch_entity_data

    def mock_calculate_max_currents(sn):
        pass

    api._calculate_max_currents = mock_calculate_max_currents

    def mock_update_success_timestamp():
        api.update_success_timestamp_calls += 1

    api.update_success_timestamp = mock_update_success_timestamp

    async def mock_automatic_config():
        # Mirrors the real method, which reports whether the args were actually bound
        api.automatic_config_calls += 1
        return getattr(api, "_test_automatic_config_result", True)

    api.automatic_config = mock_automatic_config

    return api


async def test_run_first_success():
    """First run: discovery succeeds, inverters configured, writes and publish called, returns True."""
    print("\n=== Test: run first success ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)

    async def mock_get_inverter_list():
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        result = await api.run(0, True)

    assert result is True, f"Expected True, got {result}"
    assert api.inverter_sn == [sn], f"Expected inverter_sn=['{sn}'], got {api.inverter_sn}"
    assert sn in api.fetch_inverter_details_calls, "fetch_inverter_details not called for inverter"
    assert sn in api.startup_reset_registers_calls, "startup_reset_registers not called"
    assert sn in api.write_time_windows_calls, "write_time_windows_if_changed not called"
    assert api.publish_entities_calls == 1, f"publish_entities should be called once, got {api.publish_entities_calls}"
    assert api.update_success_timestamp_calls == 1, "update_success_timestamp not called"
    print("PASSED: first successful run sets up inverters and calls all expected methods")
    return False


async def test_run_first_no_inverters_found():
    """First run: configured SN not present in account — no inverters to manage, returns False."""
    print("\n=== Test: run first no inverters found ===")

    api = _make_run_api(configured_sns=["MISSING_XX"])

    async def mock_get_inverter_list():
        return [{"sn": "OTHER001"}]  # Doesn't match configured SN

    api.get_inverter_list = mock_get_inverter_list

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        result = await api.run(0, True)

    assert result is False, f"Expected False when no inverters found, got {result}"
    assert api.inverter_sn == [], f"inverter_sn should be empty, got {api.inverter_sn}"
    no_inv_logs = [m for m in api.log_messages if "No inverters to manage" in m]
    assert no_inv_logs, "Expected 'No inverters to manage' error log"
    assert api.write_time_windows_calls == [], "write_time_windows should not be called with no inverters"
    print("PASSED: no matching inverters returns False and skips further processing")
    return False


async def test_run_first_discovery_exception():
    """First run: get_inverter_list raises — poll_success=False, returns False."""
    print("\n=== Test: run first discovery exception ===")

    api = _make_run_api()

    async def mock_get_inverter_list_fails():
        raise Exception("Network timeout")

    api.get_inverter_list = mock_get_inverter_list_fails

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        result = await api.run(0, True)

    assert result is False, f"Expected False on discovery exception, got {result}"
    error_logs = [m for m in api.log_messages if "Inverter discovery failed" in m]
    assert error_logs, f"Expected 'discovery failed' error log, got {api.log_messages}"
    assert api.update_success_timestamp_calls == 0, "update_success_timestamp should not be called on failure"
    print("PASSED: discovery exception returns False and logs error")
    return False


async def test_run_subsequent_polling_intervals():
    """Subsequent runs: polling fires at minute/hour boundaries but not in between."""
    print("\n=== Test: run subsequent polling intervals ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn])
    api.inverter_sn = [sn]  # Already discovered on first run

    # seconds=5: not on a minute boundary — nothing should fire
    result = await api.run(5, False)
    assert result is True, f"Expected True at seconds=5, got {result}"
    assert api.fetch_inverter_details_calls == [], "fetch_inverter_details should not fire at seconds=5"
    assert api.publish_entities_calls == 0, "publish_entities should not fire at seconds=5"

    # seconds=60: minute boundary — fetch_inverter_details, writes, publish should fire; hourly poll should not
    result = await api.run(60, False)
    assert result is True, f"Expected True at seconds=60, got {result}"
    assert sn in api.fetch_inverter_details_calls, "fetch_inverter_details should fire at seconds=60"
    assert sn in api.write_time_windows_calls, "write_time_windows should fire at seconds=60"
    assert api.publish_entities_calls == 1, "publish_entities should fire once at seconds=60"
    assert api.poll_inverter_data_calls == [], "hourly poll should not fire at seconds=60"

    # seconds=3600: hour boundary — hourly poll also fires
    result = await api.run(3600, False)
    assert result is True, f"Expected True at seconds=3600, got {result}"
    hourly_polls = [c for c in api.poll_inverter_data_calls if c[0] == sn]
    assert hourly_polls, "poll_inverter_data should fire at seconds=3600"

    print("PASSED: polling respects minute/hour interval gates")
    return False


async def test_run_read_only_skips_write():
    """Read-only switch active: write calls are suppressed."""
    print("\n=== Test: run read-only skips write ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)
    api.inverter_sn = [sn]
    api.dashboard_items[f"switch.predbat_set_read_only"] = {"state": "on", "attributes": {}}

    result = await api.run(60, False)

    assert result is True, f"Expected True, got {result}"
    assert api.write_time_windows_calls == [], "write_time_windows should be skipped in read-only mode"
    assert api.reset_charge_windows_calls == [], "reset_charge_windows should be skipped in read-only mode"
    skip_logs = [m for m in api.log_messages if "skipping" in m.lower()]
    assert skip_logs, f"Expected a 'skipping' log message, got {api.log_messages}"
    print("PASSED: read-only switch prevents write calls")
    return False


async def test_run_skips_control_writes_for_no_battery_inverter():
    """Issue #4707: an inverter Solis Cloud says has no battery must not be written to.

    automatic_config() already refuses to enrol it as a battery inverter, but it stays in
    self.inverter_sn, so the control loop kept driving the full charge/discharge write path
    against PV-only hardware once a minute. Predbat never plans for it, so its stale slot 1 is
    never cleared and it asks for a storage mode the inverter has no reason to accept, forever.
    """
    print("\n=== Test: run skips control writes for a No Battery inverter ===")

    with_batt = "1031260253072197"
    no_batt = "6031042245160206"
    api = _make_run_api(configured_sns=[with_batt, no_batt], control_enable=True)
    api.inverter_sn = [with_batt, no_batt]
    api.inverter_details = {with_batt: _DETAIL_WITH_BATTERY, no_batt: _DETAIL_NO_BATTERY}

    result = await api.run(60, False)

    assert result is True, f"Expected True, got {result}"
    assert api.write_time_windows_calls == [with_batt], f"Expected write_time_windows only for the battery inverter, got {api.write_time_windows_calls}"
    assert api.reset_charge_windows_calls == [with_batt], f"Expected reset_charge_windows only for the battery inverter, got {api.reset_charge_windows_calls}"
    print("PASSED: control writes skip the No Battery inverter")
    return False


async def test_run_skips_startup_register_reset_for_no_battery_inverter():
    """Issue #4707: startup_reset_registers writes too, so it must skip a No Battery inverter."""
    print("\n=== Test: run skips startup register reset for a No Battery inverter ===")

    with_batt = "1031260253072197"
    no_batt = "6031042245160206"
    api = _make_run_api(configured_sns=[with_batt, no_batt], control_enable=True)
    api.inverter_details = {with_batt: _DETAIL_WITH_BATTERY, no_batt: _DETAIL_NO_BATTERY}

    async def mock_get_inverter_list():
        return [{"sn": with_batt}, {"sn": no_batt}]

    api.get_inverter_list = mock_get_inverter_list

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        result = await api.run(0, True)

    assert result is True, f"Expected True, got {result}"
    assert api.startup_reset_registers_calls == [with_batt], f"Expected startup_reset_registers only for the battery inverter, got {api.startup_reset_registers_calls}"
    # It is still polled and published - only writes are withheld
    assert no_batt in api.fetch_inverter_details_calls, "the No Battery inverter should still be polled for its PV sensors"
    print("PASSED: startup register reset skips the No Battery inverter")
    return False


async def test_run_logs_why_a_no_battery_inverter_is_not_controlled():
    """Issue #4707: withholding control must not be silent.

    automatic_config() logs its own skip, but it only runs when automatic is enabled. With
    auto-config off nothing else would say why an enrolled inverter is never written to.
    """
    print("\n=== Test: run explains why a No Battery inverter is not controlled ===")

    with_batt = "1031260253072197"
    no_batt = "6031042245160206"
    api = _make_run_api(configured_sns=[with_batt, no_batt], control_enable=True, automatic=False)
    api.inverter_details = {with_batt: _DETAIL_WITH_BATTERY, no_batt: _DETAIL_NO_BATTERY}

    async def mock_get_inverter_list():
        return [{"sn": with_batt}, {"sn": no_batt}]

    api.get_inverter_list = mock_get_inverter_list

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)

    explained = [m for m in api.log_messages if no_batt in m and "no battery" in m.lower()]
    assert explained, f"Expected a log line explaining {no_batt} is not controlled, got {api.log_messages}"
    unexplained = [m for m in api.log_messages if with_batt in m and "no battery" in m.lower()]
    assert not unexplained, f"The battery inverter should not be reported as having no battery, got {unexplained}"
    print("PASSED: the No Battery skip is logged")
    return False


def test_oauth_bearer_headers():
    """OAuth mode builds a Bearer header (no HMAC); api-key mode keeps the HMAC header."""
    failed = False

    # OAuth mode — Bearer, no Content-MD5
    api = MockSolisAPI()
    api.auth_method = "oauth"
    api.access_token = "tok123"
    headers = api._build_headers("/v2/api/atRead", {"inverterSn": "X", "cid": 636})
    if headers.get("Authorization") != "Bearer tok123":
        print("ERROR: OAuth _build_headers should set Bearer Authorization, got {}".format(headers.get("Authorization")))
        failed = True
    if "Content-MD5" in headers:
        print("ERROR: OAuth _build_headers should not include Content-MD5")
        failed = True

    # API-key mode (mock defaults auth_method to "api_key", as initialize() does) — HMAC 'API <key>:<sig>'
    api2 = MockSolisAPI()
    headers2 = api2._build_headers("/v2/api/atRead", {"inverterSn": "X", "cid": 636})
    auth2 = headers2.get("Authorization", "")
    if not auth2.startswith("API test_key:"):
        print("ERROR: api-key _build_headers should set 'API <key>:<sig>', got {}".format(auth2))
        failed = True
    if "Content-MD5" not in headers2:
        print("ERROR: api-key _build_headers should include Content-MD5")
        failed = True

    if not failed:
        print("PASSED: OAuth/HMAC header selection")
    return failed


# ---------------------------------------------------------------------------
# Component activation gating (components.py required_or) — ensures Solis only
# starts when credentials are present, never for every instance.
# ---------------------------------------------------------------------------


class _GatingBase:
    """Minimal base object for driving Components.initialize() for the solis component."""

    def __init__(self, config):
        self._config = config
        self.prefix = "predbat"
        self.args = config.copy()
        self.local_tz = datetime.now().astimezone().tzinfo
        self.log_messages = []

    def log(self, message):
        """Record log output."""
        self.log_messages.append(message)

    def get_arg(self, key, default=None, indirect=True, **kwargs):
        """Return configured value for key, else default — mirrors PredBat.get_arg lookup."""
        return self._config.get(key, default)


def _init_solis_component(config):
    """Run Components.initialize() for only the solis component (phase 1) with the given config.

    Returns the constructed SolisAPI instance, or None if the component was not activated.
    """
    import components as components_module

    base = _GatingBase(config)
    manager = components_module.Components(base)
    manager.initialize(only="solis", phase=1)
    return manager.components.get("solis")


def test_solis_not_activated_without_credentials():
    """Solis must NOT activate when neither HMAC api_key nor OAuth access_token is configured.

    Regression guard: making the auth args optional (to allow OAuth-only configs) would
    otherwise start the Solis component for every instance with no credentials at all.
    """
    failed = False
    try:
        component = _init_solis_component({})  # no solis_* config supplied
    except Exception as err:
        print("ERROR: Solis init attempted to construct a component without credentials: {}".format(err))
        return True
    if component is not None:
        print("ERROR: Solis should not activate without api_key or access_token, got {}".format(component))
        failed = True
    if not failed:
        print("PASSED: Solis not activated without credentials")
    return failed


def test_solis_skipped_component_logging():
    """Solis logs missing credential alternatives only when partly configured."""
    import components as components_module

    unconfigured_base = _GatingBase({})
    components_module.Components(unconfigured_base).initialize(only="solis", phase=1)
    if any("Skipping Solis Cloud API interface" in message for message in unconfigured_base.log_messages):
        print("ERROR: Unconfigured Solis component should be skipped without a warning")
        return True

    configured_base = _GatingBase({"solis_auth_method": "oauth"})
    components_module.Components(configured_base).initialize(only="solis", phase=1)
    expected = "Warn: Skipping Solis Cloud API interface, needs at least one of: solis_api_key, solis_access_token"
    if expected not in configured_base.log_messages:
        print("ERROR: Partly configured Solis component should log missing credential alternatives")
        return True

    print("PASSED: Solis skipped component logging")
    return False


def test_solis_activated_with_api_key():
    """Solis activates in HMAC mode when api_key + api_secret are configured."""
    failed = False
    component = _init_solis_component({"solis_api_key": "k", "solis_api_secret": "s"})
    if component is None:
        print("ERROR: Solis should activate with api_key + api_secret")
        failed = True
    elif component.auth_method != "api_key":
        print("ERROR: expected api_key auth_method, got {}".format(component.auth_method))
        failed = True
    if not failed:
        print("PASSED: Solis activated with HMAC api_key")
    return failed


def test_initialize_attribute_parity_with_mock():
    """Every attribute MockSolisAPI stubs must also be set by the real SolisAPI.initialize().

    MockSolisAPI replaces __init__ wholesale, so an attribute added to the mock but forgotten in
    the real initialize() passes every unit test here and then raises AttributeError against a
    live inverter — which is exactly how capacity_voltage_warned shipped broken in #4502.
    """
    failed = False
    # Attributes that exist only to drive the test harness and have no production counterpart.
    test_only = {"_test_now_utc_exact", "log_messages", "dashboard_items", "read_and_write_cid_calls", "set_storage_mode_calls"}
    component = _init_solis_component({"solis_api_key": "k", "solis_api_secret": "s"})
    if component is None:
        print("ERROR: Solis should activate with api_key + api_secret")
        return True
    mock_attrs = set(vars(MockSolisAPI()).keys()) - test_only
    missing = sorted(attr for attr in mock_attrs if not hasattr(component, attr))
    if missing:
        print("ERROR: SolisAPI.initialize() does not set attributes stubbed by MockSolisAPI: {}".format(missing))
        failed = True
    if not failed:
        print("PASSED: SolisAPI.initialize() sets every attribute MockSolisAPI stubs")
    return failed


def test_solis_activated_with_oauth_token():
    """Solis activates in OAuth mode when auth_method=oauth + access_token are configured (no api_key)."""
    failed = False
    component = _init_solis_component({"solis_auth_method": "oauth", "solis_access_token": "tok"})
    if component is None:
        print("ERROR: Solis should activate with OAuth access_token")
        failed = True
    elif component.auth_method != "oauth":
        print("ERROR: expected oauth auth_method, got {}".format(component.auth_method))
        failed = True
    if not failed:
        print("PASSED: Solis activated with OAuth access_token")
    return failed


# ---------------------------------------------------------------------------
# OAuth request paths (pre-call refresh, fail-fast on missing token, retry abort)
# ---------------------------------------------------------------------------


class _FakeResponse:
    """Async-context-manager fake aiohttp response."""

    def __init__(self, status=200, payload=None):
        self.status = status
        self._payload = payload or {}

    async def __aenter__(self):
        """Enter the async context, returning the response."""
        return self

    async def __aexit__(self, *exc):
        """Exit the async context without suppressing exceptions."""
        return False

    async def json(self):
        """Return the canned JSON payload."""
        return self._payload

    async def text(self):
        """Return the payload as text."""
        return str(self._payload)


class _RecordingSession:
    """Fake aiohttp session that records post() calls and returns a canned response."""

    def __init__(self, response):
        self._response = response
        self.post_calls = []

    def post(self, url, headers=None, json=None):
        """Record the request and return the canned response context manager."""
        self.post_calls.append({"url": url, "headers": headers, "json": json})
        return self._response

    async def close(self):
        """Pretend to close the session."""
        pass


class _GuardSession:
    """Fake session whose post() must never be called — asserts fail-fast before any HTTP."""

    def post(self, *args, **kwargs):
        """Fail loudly if an HTTP request is attempted."""
        raise AssertionError("HTTP request should not be issued when OAuth token is missing")

    async def close(self):
        """Pretend to close the session."""
        pass


async def test_oauth_execute_request_refreshes_before_call():
    """OAuth mode refreshes the token before issuing the request and uses the new Bearer header."""
    failed = False
    api = MockSolisAPI()
    api.auth_method = "oauth"
    api.access_token = "stale"
    api.base_url = "https://solis.test"

    refreshed = {"called": False}

    async def fake_refresh():
        """Pretend the refresh succeeded and install a fresh access token."""
        refreshed["called"] = True
        api.access_token = "fresh-token"
        return True

    api.check_and_refresh_oauth_token = fake_refresh

    session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {"ok": 1}}))
    api.session = session

    result = await api._execute_request("/v2/api/atRead", {"inverterSn": "X", "cid": 636})

    if not refreshed["called"]:
        print("ERROR: check_and_refresh_oauth_token was not awaited before the request")
        failed = True
    if result != {"ok": 1}:
        print("ERROR: expected data {{'ok': 1}}, got {}".format(result))
        failed = True
    if session.post_calls and session.post_calls[0]["headers"].get("Authorization") != "Bearer fresh-token":
        print("ERROR: expected 'Bearer fresh-token' header, got {}".format(session.post_calls[0]["headers"].get("Authorization") if session.post_calls else "<no call>"))
        failed = True
    if not failed:
        print("PASSED: OAuth _execute_request refreshes token and sends new Bearer header")
    return failed


async def _always_valid_token():
    """Pretend the OAuth token is already valid so no refresh is attempted."""
    return True


async def test_oauth_endpoint_namespace_translation():
    """OAuth mode must post to the gateway's /api/access_data|control_device routes.

    Regression test for FD#1538: the HMAC host's paths are not served on
    api-oauth2.soliscloud.com (they return an XML <ForbiddenException>), so an
    OAuth-only instance never discovered its inverter and published no entities.
    """
    failed = False

    expected = {
        SOLIS_READ_ENDPOINT: "/api/control_device/atRead",
        SOLIS_READ_BATCH_ENDPOINT: "/api/control_device/atReadBatch",
        SOLIS_CONTROL_ENDPOINT: "/api/control_device/control",
        SOLIS_INVERTER_LIST_ENDPOINT: "/api/access_data/inverterList",
        SOLIS_INVERTER_DETAIL_ENDPOINT: "/api/access_data/inverterDetail",
    }

    for hmac_path, oauth_path in expected.items():
        api = MockSolisAPI()
        api.auth_method = "oauth"
        api.access_token = "tok"
        api.base_url = "https://solis.test"
        api.check_and_refresh_oauth_token = _always_valid_token
        api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {}}))

        await api._execute_request(hmac_path, {})

        got = api.session.post_calls[0]["url"]
        if got != "https://solis.test" + oauth_path:
            print("ERROR: OAuth {} should post to {}, got {}".format(hmac_path, oauth_path, got))
            failed = True

    # api-key mode must keep the HMAC paths untouched.
    api = MockSolisAPI()
    api.auth_method = "api_key"
    api.api_key = "key"
    api.api_secret = "secret"
    api.base_url = "https://solis.hmac"
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {}}))

    await api._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, {})

    got = api.session.post_calls[0]["url"]
    if got != "https://solis.hmac" + SOLIS_INVERTER_LIST_ENDPOINT:
        print("ERROR: api-key mode must not translate endpoints, got {}".format(got))
        failed = True

    if not failed:
        print("PASSED: OAuth endpoint namespace translation (api-key paths unchanged)")
    return failed


async def test_oauth_execute_request_aborts_when_token_missing():
    """In OAuth mode, _execute_request must fail fast (no HTTP) when no access_token is available,
    even if check_and_refresh_oauth_token() reports success (e.g. refresh skipped — missing env)."""
    failed = False
    api = MockSolisAPI()
    api.auth_method = "oauth"
    api.access_token = None
    api.base_url = "https://solis.test"
    api.session = _GuardSession()

    async def fake_refresh():
        """Report success but leave access_token unset (mirrors the skipped-refresh path)."""
        return True

    api.check_and_refresh_oauth_token = fake_refresh

    try:
        await api._execute_request("/v2/api/atRead", {"inverterSn": "X", "cid": 636})
        print("ERROR: expected SolisAPIError when access_token missing in OAuth mode")
        failed = True
    except solis_module.SolisAPIError as err:
        if err.status_code != 401:
            print("ERROR: expected status_code 401, got {}".format(err.status_code))
            failed = True
    except AssertionError:
        print("ERROR: HTTP request was issued with a missing token (no fail-fast)")
        failed = True

    if not failed:
        print("PASSED: OAuth _execute_request fails fast when token missing")
    return failed


async def test_with_retry_aborts_on_oauth_failed():
    """_with_retry aborts immediately (single attempt, no backoff loop) once oauth_failed is set."""
    failed = False
    api = MockSolisAPI()
    api.oauth_failed = True
    attempts = {"n": 0}

    async def operation():
        """Always fail so the retry/abort decision is exercised."""
        attempts["n"] += 1
        raise solis_module.SolisAPIError("boom", status_code=500)

    try:
        await api._with_retry(operation, max_retry_time=5)
        print("ERROR: expected SolisAPIError to propagate from _with_retry")
        failed = True
    except solis_module.SolisAPIError:
        pass

    if attempts["n"] != 1:
        print("ERROR: expected a single attempt when oauth_failed, got {}".format(attempts["n"]))
        failed = True
    if not failed:
        print("PASSED: _with_retry aborts immediately when oauth_failed")
    return failed


# Battery blocks as SolisCloud inverterDetail actually returns them. Trimmed to the fields the
# enrolment gate looks at; captured from a live two-inverter account where the battery had been
# moved off the older inverter onto a newer one.
_DETAIL_WITH_BATTERY = {
    "batteryHealthSoh": 100.0,
    "batteryType": "PYLON_LV",
    "batteryTypeCode": "0001",
    "batteryVoltage": 51.28,
    "batteryCDEnableSet": 1,
    "batteryJump": {"canJump": True, "batteryCount": 1, "batterySn": "1031260253072197BAT01"},
    "batteryList": [{"batteryTypeName": "PYLON_LV", "battSn": "PYLON", "batteryVoltage": 51.28}],
}

_DETAIL_NO_BATTERY = {
    "batteryHealthSoh": 0.0,
    "batteryType": "No Battery",
    "batteryTypeCode": "0000",
    "batteryVoltage": 0.0,
    "batteryCDEnableSet": 0,
    "batteryJump": {"canJump": False, "batteryCount": 0},
    "batteryList": [{"batteryTypeName": "No Battery", "battSn": "", "noBattery": True, "batteryVoltage": 0.0}],
    # Lifetime counters survive the battery being removed - this inverter really did cycle
    # 7.3 MWh before the pack was taken off it, so they must NOT be read as "has a battery".
    "batteryTotalChargeEnergy": 7.332,
    "batteryTotalDischargeEnergy": 6.619,
    "batteryYearChargeEnergy": 1.159,
    "batteryMonthChargeEnergy": 0.0,
}

# A second firmware, from a different account. Same "No Battery" verdict, but reported differently:
# noBattery is None rather than True, batteryJump is None rather than a dict, and the only positive
# statements are the two name fields. This is why the boolean cannot be the sole signal.
_DETAIL_NO_BATTERY_ALT_FIRMWARE = {
    "batteryHealthSoh": 0.0,
    "batteryType": "No Battery",
    "batteryTypeCode": "0000",
    "batteryVoltage": 0.0,
    "batteryCDEnableSet": 0,
    "batteryJump": None,
    "batteryList": [{"batteryType": 0, "batteryTypeName": "No Battery", "battSn": "", "noBattery": None, "batteryVoltage": 0.0}],
    "batteryTotalChargeEnergy": 0.0,
}

# A real pack on that same firmware. Note the type name is 'Lithium Battery LV', not 'PYLON_LV' -
# the positive values vary by pack, which is why detection matches "No Battery" rather than a
# whitelist of known batteries.
_DETAIL_WITH_BATTERY_ALT_FIRMWARE = {
    "batteryHealthSoh": 100.0,
    "batteryType": "Lithium Battery LV",
    "batteryTypeCode": "0063",
    "batteryVoltage": 54.83,
    "batteryCDEnableSet": 1,
    "batteryJump": None,
    "batteryList": [{"batteryType": 99, "batteryTypeName": "Lithium Battery LV", "battSn": "", "noBattery": None, "batteryVoltage": 54.83}],
}

# A real pack that happens to report SoH 0 - a documented, valid SolisCloud response. It must stay
# enrolled; SoH alone can never be the reason to drop an inverter.
_DETAIL_REAL_BATTERY_ZERO_SOH = {
    "batteryHealthSoh": 0.0,
    "batteryType": "PYLON_LV",
    "batteryTypeCode": "0001",
    "batteryVoltage": 50.9,
    "batteryCDEnableSet": 1,
    "batteryJump": {"canJump": True, "batteryCount": 1},
    "batteryList": [{"batteryTypeName": "PYLON_LV", "battSn": "PYLON", "batteryVoltage": 50.9}],
}

# A plain string inverter sharing an account with an AC-coupled battery inverter (issue #5279), trimmed
# from its live inverterDetail. It never says "No Battery": batteryType is the code '0' rather than a
# name, batteryList is empty and every battery reading is zero.
_DETAIL_STRING_INVERTER = {
    "productModel": "0106",
    "model": "0106",
    "inverterType": 0,
    "power": 3.6,
    "powerStr": "kW",
    "pac": 0.27,
    "pacStr": "kW",
    "eTotal": 22258.0,
    "eTotalStr": "kWh",
    "uPv1": 228.8,
    "batteryType": "0",
    "batteryType2": 0,
    "batteryNum": 0,
    "batteryList": [],
    "batteries": [],
    "batteryJump": {"canJump": False, "batteryCount": 0},
    "batteryHealthSoh": 0.0,
    "batteryCapacitySoc": 0.0,
    "batteryVoltage": 0.0,
    "batteryPower": 0.0,
    "batteryAcvSet": 0.0,
    "dataTimestamp": "1790579858000",
}

# A grid-tied string inverter (S6-GR1P: GR = grid-tied, no battery port) beside an S5-EH1P hybrid on one
# account. The summary fields are as its inverterDetail logged them on a live system; the battery
# readings are as its published sensors read. batteryType alternates between '0' and '0.0' from one
# poll to the next, and it was still enrolled as a battery inverter when it reported '0'.
_DETAIL_GRID_TIED_STRING_INVERTER = {
    "machine": "S6-GR1P6K",
    "productModel": "0206",
    "model": "0206",
    "power": 6.0,
    "powerStr": "kW",
    "batteryModel": None,
    "batteryType": "0.0",
    "parallelBattery": 0,
    "batteryHealthSoh": 0.0,
    "batteryCapacitySoc": 0.0,
    "batteryVoltage": 0.0,
}


def _run_legacy(api):
    """Apply api._legacy_bindings() through api.set_arg_auto as the previous automatic_config() did (SOLIS_LEGACY_USER_WINS with overwrite=False); return the bindings."""
    bindings = api._legacy_bindings()
    for key, value in bindings.items():
        api.set_arg_auto(key, value, overwrite=key not in SOLIS_LEGACY_USER_WINS)
    return bindings


async def _run_automatic_config(details):
    """The previous automatic configuration over `details` ({sn: detail}), logging its lines: (its bindings, the api)."""
    api = MockSolisAPI()
    api.inverter_sn = list(details.keys())
    api.inverter_details = dict(details)
    return dict(api._legacy_bindings(log=api.log)), api


def _solis_fleet():
    """A MockSolisAPI holding one captured battery inverter and one captured PV-only inverter.

    Both details are the live-captured _DETAIL_WITH_BATTERY / _DETAIL_NO_BATTERY. The battery
    inverter additionally carries productModel from test_publish_entities' sample and a DERIVED
    power/powerStr pair: the repository holds no captured power field, so 5.0 kW follows the
    sample's "Solis-5G-Hybrid" rating and the API's <field>Str "kW" convention.
    """
    api = MockSolisAPI()
    api.inverter_sn = ["BAT001", "PV001"]
    api.inverter_details = {
        "BAT001": dict(_DETAIL_WITH_BATTERY, productModel="Solis-5G-Hybrid", power=5.0, powerStr="kW"),
        "PV001": dict(_DETAIL_NO_BATTERY),
    }
    api.cached_values = {"BAT001": {SOLIS_CID_BATTERY_CAPACITY: "100", SOLIS_CID_TOU_V2_MODE: "43605"}}
    api.parallel_battery_count = {"BAT001": 2}
    api.nominal_pack_voltage = None
    # build_discovery() reads the CID 6798 register via is_tou_v2_mode(), so the real
    # cached_values-based detection is bound here rather than MockSolisAPI's _test_v2_mode
    # shortcut (same reasoning as _StorageModeInverter's override, #4774).
    api.is_tou_v2_mode = SolisAPI.is_tou_v2_mode.__get__(api)
    return api


def test_solis_catalogue_describes_battery_and_pv_only():
    """A battery inverter is a SolisCloud inverter; a PV-only one reports solar with no inverter_type.

    A third serial carries no entry in inverter_details at all - not read yet, or a failed fetch -
    which automatic_config() retries rather than treats as settled; its record must claim neither
    "solar" nor any other function, rather than the misleading PV-only guess it would get if empty
    detail were treated the same as a confirmed no-battery detail (_DETAIL_NO_BATTERY, on PV001,
    which does have a read detail and must still get ["solar"]).
    """
    api = _solis_fleet()
    api.inverter_sn = api.inverter_sn + ["NODETAIL001"]
    report = api.build_discovery()
    by_id = {record["device_id"]: record for record in report["inverters"]}
    assert set(by_id) == {"solis:BAT001", "solis:PV001", "solis:NODETAIL001"}, sorted(by_id)
    battery = by_id["solis:BAT001"]
    assert battery["inverter_type"] == "SolisCloud"
    assert battery["composition"] == "direct"
    assert battery["functions"] == ["solar", "battery"]
    assert battery["hardware_ids"] == {"serial": "BAT001"}
    assert battery["info"] == {"model": "Solis-5G-Hybrid"}
    assert battery["capabilities"] == SOLIS_CLOUD_CAPABILITIES, battery["capabilities"]
    assert battery["flags"] == ["reports_soh", "tou_v2"], battery["flags"]
    pv = by_id["solis:PV001"]
    assert "inverter_type" not in pv, "a PV-only inverter is not one automatic_config() configures"
    assert pv["functions"] == ["solar"], "every Solis inverter feeds the PV totals (automatic_config's pv_devices)"
    assert "capabilities" not in pv, pv
    assert set(pv["entities"]) == {"pv_power", "pv_today"}, "a PV-only record carries only its PV sensors (spec D12)"
    no_detail = by_id["solis:NODETAIL001"]
    assert "functions" not in no_detail, "no detail read yet must not claim PV-only"
    assert "inverter_type" not in no_detail
    # Review Focus 2: a device whose detail has not been read claims no entities and no capabilities
    assert "capabilities" not in no_detail and "entities" not in no_detail, no_detail
    return False


def test_solis_catalogue_reports_hybrid_from_the_machine_name():
    """hybrid is True for a machine Solis names a hybrid (S5/S6-EH, RHI), False for an AC-coupled storage range
    (S5/S6-EA, RAI), absent for every other name.

    The grid-tied GR range is left out: it names no coupling, and a GR record has no inverter_type, so the
    coordinator would not count it anyway. productModel is not the evidence - live inverterDetail carries a
    numeric code there - so a fixture model name alone says nothing.
    """
    cases = [
        ("single-phase EH hybrid", "S5-EH1P6K-L", True),
        ("three-phase EH hybrid", "S6-EH3P10K-H", True),
        ("EH in lower case", "s6-eh1p5k-l", True),
        ("RHI hybrid", "RHI-6K-48ES-5G", True),
        ("three-phase RHI hybrid", "RHI-3P10K-HV-5G", True),
        ("EA AC-coupled storage", "S6-EA1P5K-L", False),
        ("EA in lower case", "s6-ea1p5k-l", False),
        ("RAI AC-coupled retrofit", "RAI-3K-48ES-5G", False),
        ("EH padded with whitespace", "  S6-EH1P5K-L ", True),
        ("RAI padded with whitespace", " RAI-3K-48ES-5G\t", False),
        ("grid-tied GR", "S6-GR1P6K", "absent"),
        ("EH only later in the name", "S6-GR1P-EH1P", "absent"),
        ("EA only later in the name", "S6-GR1P-EA1P", "absent"),
        ("EA without a phase count is not the range", "S6-EAX5K", "absent"),
        ("machine empty", "", "absent"),
        ("machine absent", None, "absent"),
    ]
    for label, machine, expected in cases:
        api = _solis_fleet()
        if machine is None:
            api.inverter_details["BAT001"].pop("machine", None)
        else:
            api.inverter_details["BAT001"]["machine"] = machine
        record = {record["device_id"]: record for record in validated_inverters(api.build_discovery())}["solis:BAT001"]
        actual = record.get("hybrid", "absent")
        assert actual == expected and type(actual) is type(expected), "{}: expected hybrid {!r}, got {!r}".format(label, expected, actual)
    api = _solis_fleet()
    pv_record = {record["device_id"]: record for record in api.build_discovery()["inverters"]}["solis:PV001"]
    assert "hybrid" not in pv_record, "a PV-only detail names no hybrid or AC-coupled machine"
    return False


def test_solis_catalogue_battery_ratings_carry_only_stated_facts():
    """battery_capacity_ah is the bank total (register 172 x pack count); no kWh rating, even with the voltage configured.

    The fixture is 100 Ah per pack (register 172) with 2 packs, so the bank total is 200.0 Ah -
    publish_entities() multiplies by parallel_battery_count the same way, so battery_capacity_ah
    means the same thing here as on every other reporter.

    Spec D14: a rating is a figure the device reports. A kWh capacity is Predbat's product of the
    register and a voltage - inferred, or the user's solis_nominal_voltage (GH#5090) - so it is not
    reported as soc_max whether or not the voltage is configured.
    """
    api = _solis_fleet()
    ratings = {r["device_id"]: r for r in api.build_discovery()["inverters"]}["solis:BAT001"]["ratings"]
    assert ratings == {"inverter_limit": 5000.0, "battery_capacity_ah": 200.0, "battery_pack_count": 2}, ratings
    api.nominal_pack_voltage = 51.2
    ratings = {r["device_id"]: r for r in api.build_discovery()["inverters"]}["solis:BAT001"]["ratings"]
    assert ratings == {"inverter_limit": 5000.0, "battery_capacity_ah": 200.0, "battery_pack_count": 2}, ratings
    # A junk register read is not a stated capacity (issue #5190)
    api.cached_values["BAT001"][SOLIS_CID_BATTERY_CAPACITY] = SOLIS_JUNK_READ
    ratings = {r["device_id"]: r for r in api.build_discovery()["inverters"]}["solis:BAT001"]["ratings"]
    assert ratings == {"inverter_limit": 5000.0}, ratings
    return False


async def test_solis_catalogue_inverter_type_tracks_automatic_config():
    """inverter_type is set exactly where the real automatic_config() would configure the inverter.

    Uses the existing _run_automatic_config() helper, which runs the real automatic_config() over the
    captured details and returns the set_arg_auto args it recorded. "battery but no SoH field" is the
    case the predicate excludes despite a battery: automatic_config() needs batteryHealthSoh to parse.
    """
    cases = {
        "with battery": _DETAIL_WITH_BATTERY,
        "no battery": _DETAIL_NO_BATTERY,
        "no battery, alt firmware": _DETAIL_NO_BATTERY_ALT_FIRMWARE,
        "with battery, alt firmware": _DETAIL_WITH_BATTERY_ALT_FIRMWARE,
        "battery but no SoH field": {key: value for key, value in _DETAIL_WITH_BATTERY.items() if key != "batteryHealthSoh"},
    }
    for label, detail in cases.items():
        recorded, api = await _run_automatic_config({"INV001": dict(detail)})
        record = api.build_discovery()["inverters"][0]
        assert ("inverter_type" in record) == ("inverter_type" in recorded), "{}: catalogue says {!r}, automatic_config configured {!r}".format(label, record.get("inverter_type"), recorded.get("inverter_type"))
    return False


def test_solis_catalogue_never_reports_the_inverter_name():
    """inverterName is user-set free text and must never reach the report."""
    api = _solis_fleet()
    api.inverter_details["BAT001"]["inverterName"] = "12 Acacia Avenue"
    assert "Acacia" not in str(api.build_discovery()), "inverterName leaked into the report"
    return False


def test_solis_catalogue_none_before_discovery():
    """With no inverters there is nothing to describe."""
    assert MockSolisAPI().build_discovery() is None
    return False


def test_solis_catalogue_round_trips_through_validate_report():
    """validate_report() hands every Solis record back unchanged."""
    api = _solis_fleet()
    api.nominal_pack_voltage = 51.2
    report = api.build_discovery()
    warnings = []
    cleaned = validate_report(report, "solis", warnings.append)
    assert not warnings, warnings
    assert cleaned["inverters"] == report["inverters"], (report["inverters"], cleaned["inverters"])
    return False


def _solis_battery_pair():
    """A MockSolisAPI holding two battery inverters, both with the captured _DETAIL_WITH_BATTERY (plan Review Focus 1)."""
    api = _solis_fleet()
    api.inverter_sn = ["BAT001", "BAT002"]
    api.inverter_details = {
        "BAT001": dict(_DETAIL_WITH_BATTERY, productModel="Solis-5G-Hybrid", power=5.0, powerStr="kW"),
        "BAT002": dict(_DETAIL_WITH_BATTERY, productModel="Solis-5G-Hybrid", power=3.6, powerStr="kW"),
    }
    api.cached_values = {sn: {SOLIS_CID_BATTERY_CAPACITY: "100", SOLIS_CID_TOU_V2_MODE: "43605"} for sn in api.inverter_sn}
    api.parallel_battery_count = {"BAT001": 2, "BAT002": 1}
    return api


# automatic_config() builds these lists over every inverter (pv_devices, PV-only ones included - GH#4922),
# and every other per-device list over the battery inverters it drives only.
SOLIS_PV_LIST_SETTINGS = ("pv_today", "pv_power")

# The settings solis_cloud_pv_load_ignore stops automatic_config() binding; the record keeps them (spec D11).
SOLIS_PV_LOAD_IGNORED = ("load_today", "pv_today", "load_power", "pv_power")


def _captured_for_device(captured, battery_index, pv_index):
    """automatic_config()'s bindings for one inverter, each list cut down to that inverter's own entry.

    One serial sits at different positions in automatic_config()'s two kinds of list: in a fleet of
    [PV001, BAT001], BAT001 is index 0 of soc_percent but index 1 of pv_power. Each list is picked at the
    index that belongs to it and returned as a one-entry list, so the shared contract checks run at index
    0 without depending on how the fixture orders its inverters. battery_index is None for an inverter
    automatic_config() does not drive, whose battery lists then come back empty (nothing bound).
    """
    device = {}
    for setting, value in captured.items():
        if not isinstance(value, list):
            device[setting] = value
            continue
        index = pv_index if setting in SOLIS_PV_LIST_SETTINGS else battery_index
        device[setting] = [value[index]] if index is not None and index < len(value) else []
    return device


def _assert_solis_fleet_agrees(api, allowed_extra=()):
    """Every record agrees with automatic_config() in both directions, each at its own index in each kind of list.

    A driven record runs both shared checks. A PV-only record has no inverter_type for them to key on,
    so it is compared directly: exactly pv_today and pv_power, read-only, with the ids automatic_config()
    binds at its pv_devices position (spec D12). A record whose detail has not been read carries no
    entities, although automatic_config() still lists its serial in pv_devices (Review Focus 2).
    Returns the records by serial.
    """
    records = validated_inverters(api.build_discovery())
    captured = dict(api._legacy_bindings())
    by_serial = {record["hardware_ids"]["serial"]: record for record in records}
    assert list(by_serial) == list(api.inverter_sn), (list(by_serial), api.inverter_sn)
    driven = [sn for sn in api.inverter_sn if by_serial[sn].get("inverter_type")]
    for sn in api.inverter_sn:
        record = by_serial[sn]
        pv_index = api.inverter_sn.index(sn)
        battery_index = driven.index(sn) if sn in driven else None
        device = _captured_for_device(captured, battery_index, pv_index)
        if battery_index is not None:
            assert_record_agrees(record, device, index=0)
            assert_record_binds_nothing_extra(record, device, index=0, allowed_extra=allowed_extra)
        elif "functions" not in record:
            assert "entities" not in record and "capabilities" not in record, record
        else:
            assert "inverter_type" not in record and "capabilities" not in record, record
            expected = {setting: {"entity_id": "sensor.{}_solis_{}_{}".format(api.prefix, sn.lower(), "pv_energy_total" if setting == "pv_today" else "pv_power"), "access": "r"} for setting in SOLIS_PV_LIST_SETTINGS}
            assert record["entities"] == expected, record["entities"]
            for setting in SOLIS_PV_LIST_SETTINGS:
                if setting not in allowed_extra:
                    assert device[setting] == [expected[setting]["entity_id"]], (setting, device[setting])
    return by_serial


def test_solis_catalogue_record_rebuilds_the_row():
    """The driven inverter's record alone rebuilds INVERTER_DEF["SolisCloud"], with no row as a base (spec section 2)."""
    api = _solis_fleet()
    checked = 0
    for record in validated_inverters(api.build_discovery()):
        if record.get("inverter_type"):
            assert_definition_complete(record, SolisAPI.WRITE_AND_POLL_SLEEP)
            checked += 1
    assert checked == 1, "expected exactly one driven SolisCloud record, checked {}".format(checked)
    return False


def test_solis_catalogue_record_agrees_with_automatic_config():
    """Every record matches exactly what the real automatic_config() binds for it, in both directions."""
    by_serial = _assert_solis_fleet_agrees(_solis_fleet())
    assert by_serial["BAT001"]["inverter_type"] == "SolisCloud" and "inverter_type" not in by_serial["PV001"]
    return False


def test_solis_catalogue_mixed_fleet_matches_each_list_by_position():
    """A PV-only inverter listed first puts the battery inverter at different indexes in the two kinds of list.

    [PV001, BAT001, NODETAIL001]: BAT001 is index 0 of automatic_config()'s battery lists but index 1 of
    pv_today/pv_power; PV001 is index 0 of those; NODETAIL001 (detail not read) is index 2 of them and
    its record still carries nothing.
    """
    api = _solis_fleet()
    api.inverter_sn = ["PV001", "BAT001", "NODETAIL001"]
    captured = dict(api._legacy_bindings())
    assert captured["soc_percent"] == ["sensor.predbat_solis_bat001_battery_soc"], captured["soc_percent"]
    assert captured["pv_power"] == ["sensor.predbat_solis_pv001_pv_power", "sensor.predbat_solis_bat001_pv_power", "sensor.predbat_solis_nodetail001_pv_power"], captured["pv_power"]
    by_serial = _assert_solis_fleet_agrees(api)
    assert by_serial["PV001"]["entities"]["pv_power"]["entity_id"] == "sensor.predbat_solis_pv001_pv_power"
    assert by_serial["BAT001"]["entities"]["pv_power"]["entity_id"] == "sensor.predbat_solis_bat001_pv_power"
    assert "entities" not in by_serial["NODETAIL001"], by_serial["NODETAIL001"]
    return False


def test_solis_catalogue_pv_load_ignore_keeps_the_entities():
    """Spec D11: solis_cloud_pv_load_ignore stops automatic_config() binding the PV/load sensors, not the record carrying them."""
    records = {}
    for ignore in (False, True):
        api = _solis_fleet()
        api.get_arg = lambda name, default=None, ignore=ignore: ignore if name == "solis_cloud_pv_load_ignore" else default
        captured = dict(api._legacy_bindings())
        for setting in SOLIS_PV_LOAD_IGNORED:
            assert (setting in captured) == (not ignore), (setting, ignore)
        records[ignore] = _assert_solis_fleet_agrees(api, allowed_extra=SOLIS_PV_LOAD_IGNORED if ignore else ())
    assert records[True] == records[False], "the record must not change with solis_cloud_pv_load_ignore"
    for setting in SOLIS_PV_LOAD_IGNORED:
        assert setting in records[True]["BAT001"]["entities"], setting
    return False


def test_solis_catalogue_two_inverters_get_their_own_entities():
    """Two battery inverters give two records, each matching its own index of automatic_config()'s lists."""
    api = _solis_battery_pair()
    by_serial = _assert_solis_fleet_agrees(api)
    for record in by_serial.values():
        assert_definition_complete(record, SolisAPI.WRITE_AND_POLL_SLEEP)
    first, second = by_serial["BAT001"]["entities"], by_serial["BAT002"]["entities"]
    assert set(first) == set(second), (sorted(first), sorted(second))
    for setting in first:
        assert "bat001" in first[setting]["entity_id"] and "bat002" in second[setting]["entity_id"], setting
    return False


def test_solis_catalogue_reports_reserve_soc_and_battery_min_soc():
    """The record carries reserve as the Battery Reserve SOC (CID 157, written) and battery_min_soc as the over-discharge SOC (read-only).

    Superseding spec D9: the reserve Predbat writes is the Reserved SOC, which the inverter holds as a
    discharge floor while the Battery Reserve bit of CID 636 is on (set_storage_mode_if_needed keeps it on
    while set_reserve_enable is). The over-discharge SOC stays the hard minimum it only reads. Also pins
    the row's time_button_press False (no schedule_write_button is bound) and battery_power_invert's
    string "True" becoming invert on battery_power.
    """
    api = _solis_fleet()
    api.cached_values["BAT001"][SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC] = "20"
    record = validated_inverters(api.build_discovery())[0]
    entities = record["entities"]
    assert entities["reserve"] == {"entity_id": "number.predbat_solis_bat001_reserve_soc", "access": "rw", "unit": "%"}, entities.get("reserve")
    assert entities["battery_min_soc"] == {"entity_id": "number.predbat_solis_bat001_over_discharge_soc", "access": "r", "unit": "%"}, entities["battery_min_soc"]
    assert record["ratings"]["battery_min_soc"] == 20, record["ratings"]
    captured = dict(api._legacy_bindings())
    assert captured["reserve"] == ["number.predbat_solis_bat001_reserve_soc"], captured["reserve"]
    assert captured["battery_min_soc"] == ["number.predbat_solis_bat001_over_discharge_soc"], captured["battery_min_soc"]
    definition, gaps, _ = inverter_definition(record, SolisAPI.WRITE_AND_POLL_SLEEP)
    assert not gaps, gaps
    assert definition["has_reserve_soc"] is True
    assert "schedule_write_button" not in entities and "schedule_write_button" not in captured
    assert definition["time_button_press"] is False
    assert captured["battery_power_invert"] == ["True"] and entities["battery_power"]["invert"] is True, entities["battery_power"]
    return False


def test_solis_catalogue_export_limit_is_the_configured_register():
    """export_limit is register 499 in watts, converted as publish_entities() presents it; 0 or unread gives no rating.

    publish_entities() shows an unset or 0 register as 99999 W ("no limit") - a placeholder, not a
    configured figure, so no rating is reported for it. Every other value is in 100 W units (GH#5385).
    """
    api = _solis_fleet()

    def ratings():
        """The battery inverter's ratings as currently reported."""
        return {record["device_id"]: record for record in api.build_discovery()["inverters"]}["solis:BAT001"]["ratings"]

    assert "export_limit" not in ratings(), "register not read yet"
    api.cached_values["BAT001"][SOLIS_CID_MAX_EXPORT_POWER] = "0"
    assert "export_limit" not in ratings(), "0 means no limit"
    api.cached_values["BAT001"][SOLIS_CID_MAX_EXPORT_POWER] = "37"
    assert ratings()["export_limit"] == 3700.0, ratings()
    api.cached_values["BAT001"][SOLIS_CID_MAX_EXPORT_POWER] = "480"
    assert ratings()["export_limit"] == 48000.0, ratings()
    return False


async def test_solis_catalogue_filed_even_when_automatic_config_configures_nothing():
    """run() files the report on a cycle where the real automatic_config() finds no battery inverter.

    automatic_config() writes no arg itself: it opts in to the discovery coordinator, which configures from the report.
    So "configures nothing" means the report asks for nothing - no record carries an inverter_type - and the report
    is filed all the same. Built on _make_run_api() and test_run_first_success(): the discovered inverter has the
    captured no-battery detail.
    """
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], automatic=True)
    # _make_run_api() stubs automatic_config(); put the real one back so it genuinely runs.
    api.automatic_config = SolisAPI.automatic_config.__get__(api)

    async def mock_get_inverter_list():
        """Discover the one inverter."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list
    # _make_run_api()'s fetch_inverter_details stub only records the call, so this detail survives.
    api.inverter_details = {sn: dict(_DETAIL_NO_BATTERY)}
    reports = []
    api.report_discovery = reports.append
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
    # The coordinator configures an inverter only from a record with an inverter_type, so the report asking for
    # none is what "configures nothing" means now - not a flag, and not a setter the component no longer calls
    assert len(reports) == 1 and reports[0]["inverters"][0]["device_id"] == "solis:" + sn, reports
    assert not [record for record in reports[0]["inverters"] if record.get("inverter_type")], "no battery inverter, so no record may ask to be configured: {}".format(reports[0]["inverters"])
    return False


async def test_solis_catalogue_filed_when_automatic_config_gate_is_closed():
    """run() files the report even when the auto-configure gate never opens.

    The neighbouring test (_configures_nothing, above) runs with the gate open
    (self.automatic=True), so moving refresh_discovery() inside `if self.automatic and
    self.inverter_sn and not self.automatic_config_done:` in run() would not be caught by it -
    that block still executes on that cycle and the call would still fire. Here self.automatic is
    False (the _make_run_api() default), so the gate never opens at all; automatic_config() must
    not even be called, and the report must still be filed.
    """
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn])
    api.inverter_details = {sn: dict(_DETAIL_NO_BATTERY)}
    reports = []
    api.report_discovery = reports.append

    async def mock_get_inverter_list():
        """Discover the one inverter."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
    assert api.automatic_config_calls == 0, "the gate must stay closed for this test to prove anything: {}".format(api.automatic_config_calls)
    assert len(reports) == 1 and reports[0]["inverters"][0]["device_id"] == "solis:" + sn, reports
    return False


async def test_solis_catalogue_refiled_on_a_later_cycle():
    """run() files a second, different report once a reported fact changes on a later cycle.

    Every wiring test above only drives first=True, so none of them proves the refresh_discovery()
    call sits outside a one-shot `if first:` block. Here run() is driven twice - first=True, then
    first=False after the pack's cached Ah rating changes - and both reports must be filed and
    differ from each other.
    """
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn])
    api.inverter_details = {sn: dict(_DETAIL_WITH_BATTERY)}
    api.cached_values = {sn: {SOLIS_CID_BATTERY_CAPACITY: "100"}}
    api.parallel_battery_count = {sn: 1}
    reports = []
    api.report_discovery = reports.append

    async def mock_get_inverter_list():
        """Discover the one inverter."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
        # A changed fact on a later cycle - the bank's cached Ah rating moved.
        api.cached_values[sn][SOLIS_CID_BATTERY_CAPACITY] = "150"
        await api.run(60, False)
    assert len(reports) == 2, "a changed rating on a later cycle must file a second report: {}".format(reports)
    assert reports[0] != reports[1], "the second report must actually differ from the first: {}".format(reports)
    return False


async def test_automatic_config_skips_no_battery_inverter():
    """An inverter SolisCloud reports as having no battery must not be enrolled as a battery inverter.

    Enrolling it makes num_inverters too high; every per-inverter arg is then short by one entry, so
    inverter N reads out of range, and inverter.py invents an 8 kWh battery for hardware that has none.
    """
    failed = False
    print("**** Testing automatic_config skips a No Battery inverter ****")

    with_batt = "1031260253072197"
    no_batt = "6031042245160206"
    recorded, api = await _run_automatic_config({with_batt: _DETAIL_WITH_BATTERY, no_batt: _DETAIL_NO_BATTERY})

    if recorded.get("num_inverters") != 1:
        print("ERROR: expected num_inverters 1 (only the inverter with a battery), got {}".format(recorded.get("num_inverters")))
        failed = True

    soc_entities = recorded.get("soc_percent") or []
    if len(soc_entities) != 1 or no_batt.lower() in " ".join(soc_entities):
        print("ERROR: expected only the battery inverter to be wired up, got soc_percent={}".format(soc_entities))
        failed = True
    if soc_entities and with_batt.lower() not in " ".join(soc_entities):
        print("ERROR: the inverter that does have a battery was dropped, got soc_percent={}".format(soc_entities))
        failed = True

    if not any("no battery" in m.lower() for m in api.log_messages):
        print("ERROR: expected a log line explaining the inverter was skipped for having no battery")
        failed = True

    if not failed:
        print("PASSED: automatic_config skips a No Battery inverter")
    return failed


async def test_automatic_config_skips_no_battery_on_alt_firmware():
    """The other firmware leaves noBattery as None - only the name fields say "No Battery"."""
    failed = False
    print("**** Testing automatic_config skips a No Battery inverter on the alternate firmware ****")

    with_batt = "6031052256280133"
    no_batt = "6031052254150188"
    recorded, _ = await _run_automatic_config({with_batt: _DETAIL_WITH_BATTERY_ALT_FIRMWARE, no_batt: _DETAIL_NO_BATTERY_ALT_FIRMWARE})

    if recorded.get("num_inverters") != 1:
        print("ERROR: expected num_inverters 1, got {} - noBattery is None here, so the name fields must carry it".format(recorded.get("num_inverters")))
        failed = True

    soc_entities = recorded.get("soc_percent") or []
    if len(soc_entities) != 1 or no_batt.lower() in " ".join(soc_entities):
        print("ERROR: expected only the battery inverter to be wired up, got soc_percent={}".format(soc_entities))
        failed = True
    if soc_entities and with_batt.lower() not in " ".join(soc_entities):
        print("ERROR: the 'Lithium Battery LV' inverter was dropped - detection must not whitelist pack names, got soc_percent={}".format(soc_entities))
        failed = True

    if not failed:
        print("PASSED: automatic_config skips a No Battery inverter on the alternate firmware")
    return failed


async def test_automatic_config_skips_no_battery_named_only_in_battery_list():
    """ "No Battery" stated only inside batteryList must still be believed.

    Which of Solis's battery fields are populated varies by firmware - one sets noBattery True,
    another leaves it None, batteryJump is a dict on one and None on the other. So no single field
    can be the only thing standing between us and inventing an 8 kWh battery; every place Solis
    names the battery type is checked.
    """
    failed = False
    print("**** Testing automatic_config believes 'No Battery' stated only in batteryList ****")

    detail = {
        "batteryHealthSoh": 0.0,
        # No top-level batteryType at all - the list is the only statement.
        "batteryList": [{"batteryTypeName": "No Battery", "noBattery": None}],
    }
    recorded, _ = await _run_automatic_config({"6000000000000001": detail})

    if recorded.get("num_inverters") is not None:
        print("ERROR: expected no configuration at all (no inverters with batteries), got num_inverters={}".format(recorded.get("num_inverters")))
        failed = True

    if not failed:
        print("PASSED: automatic_config believes 'No Battery' stated only in batteryList")
    return failed


async def test_automatic_config_keeps_battery_when_battery_list_contradicts_battery_type():
    """A real batteryType beats a "No Battery" batteryList entry - the pack is there.

    Seen in the field: batteryType 'PYLON_LV' with SoC 72%, SoH 94% and 50.31V on the wire, while
    batteryList still carried a "No Battery" entry. Believing the list drops the inverter, and a
    dropped inverter means automatic_config sets no args at all - so Predbat then raises
    "unable to read charge window time" every cycle and the installation is dead until someone
    intervenes. Costly enough that a disagreement must resolve in favour of the battery existing.
    """
    failed = False
    print("**** Testing automatic_config keeps a real battery when batteryList contradicts batteryType ****")

    detail = {
        "batteryType": "PYLON_LV",
        "batteryTypeCode": "0001",
        "batteryHealthSoh": 94.0,
        "batteryList": [{"batteryTypeName": "No Battery", "battSn": "", "noBattery": True, "batteryVoltage": 0.0}],
    }
    recorded, _ = await _run_automatic_config({"6000000000000002": detail})

    if recorded.get("num_inverters") != 1:
        print("ERROR: batteryType 'PYLON_LV' must win over a 'No Battery' batteryList entry, got num_inverters={}".format(recorded.get("num_inverters")))
        failed = True

    if not failed:
        print("PASSED: automatic_config keeps a real battery when batteryList contradicts batteryType")
    return failed


async def test_automatic_config_keeps_real_battery_reporting_zero_soh():
    """SoH 0 on a real pack is a valid SolisCloud response - such an inverter must stay enrolled."""
    failed = False
    print("**** Testing automatic_config keeps a real battery reporting SoH 0 ****")

    sn = "1031260253072197"
    recorded, _ = await _run_automatic_config({sn: _DETAIL_REAL_BATTERY_ZERO_SOH})

    if recorded.get("num_inverters") != 1:
        print("ERROR: a real battery reporting SoH 0 must stay enrolled, got num_inverters={}".format(recorded.get("num_inverters")))
        failed = True

    if not failed:
        print("PASSED: automatic_config keeps a real battery reporting SoH 0")
    return failed


async def test_automatic_config_keeps_no_battery_inverter_in_pv_totals():
    """Issue #4922: a PV-only inverter must stay out of battery control but stay in the PV totals.

    Predbat sums pv_today/pv_power across the whole arg list, so a second inverter's generation is
    simply added to the array total - dropping it hid ~45% of the generation on the reporting site.
    load/import/export stay battery-only: those registers can overlap on a shared-CT install.
    """
    failed = False
    print("**** Testing automatic_config keeps a No Battery inverter in the PV totals ****")

    with_batt = "1031260253072197"
    no_batt = "6031042245160206"
    recorded, api = await _run_automatic_config({with_batt: _DETAIL_WITH_BATTERY, no_batt: _DETAIL_NO_BATTERY})

    if recorded.get("num_inverters") != 1:
        print("ERROR: expected num_inverters 1 - the PV-only inverter must not become a battery inverter, got {}".format(recorded.get("num_inverters")))
        failed = True

    expect_pv_today = [f"sensor.predbat_solis_{with_batt.lower()}_pv_energy_total", f"sensor.predbat_solis_{no_batt.lower()}_pv_energy_total"]
    if recorded.get("pv_today") != expect_pv_today:
        print("ERROR: expected pv_today to cover both inverters {}, got {}".format(expect_pv_today, recorded.get("pv_today")))
        failed = True

    expect_pv_power = [f"sensor.predbat_solis_{with_batt.lower()}_pv_power", f"sensor.predbat_solis_{no_batt.lower()}_pv_power"]
    if recorded.get("pv_power") != expect_pv_power:
        print("ERROR: expected pv_power to cover both inverters {}, got {}".format(expect_pv_power, recorded.get("pv_power")))
        failed = True

    # Control and battery args must not have widened along with the PV ones
    for arg in ("soc_percent", "charge_limit", "reserve", "grid_power", "load_today", "load_power", "import_today", "export_today"):
        entities = recorded.get(arg) or []
        if len(entities) != 1 or no_batt.lower() in " ".join(entities):
            print("ERROR: {} must stay on the battery inverter alone, got {}".format(arg, entities))
            failed = True

    if not any("in the PV totals" in message for message in api.log_messages):
        print("ERROR: expected a log line naming the battery-less inverter(s) added to the PV totals")
        failed = True

    if not failed:
        print("PASSED: automatic_config keeps a No Battery inverter in the PV totals")
    return failed


def test_reports_no_battery_for_a_silent_string_inverter():
    """Issue #5279: a string inverter that names no battery type (absent, or the code '0') is PV-only only when its readings and pack counts are all present and zero.

    Every other case must still count as a battery - an unread or empty detail, a missing reading or
    count, a live reading, a pack count above 0, a named pack reporting zeros (issue #4494), or any
    non-empty batteryList that does not say "No Battery", parseable or not.
    """
    print("\n=== Test: _reports_no_battery on a string inverter with no battery fields ===")
    # Everything a battery-less string inverter reports as zero: the readings and the pack counts
    zeros = {"batteryVoltage": 0.0, "batteryCapacitySoc": 0.0, "batteryNum": 0, "batteryJump": {"canJump": False, "batteryCount": 0}}
    readings_only = {"batteryVoltage": 0.0, "batteryCapacitySoc": 0.0}
    cases = [
        ("string inverter as captured", dict(_DETAIL_STRING_INVERTER), True),
        ("batteryType null, all zero", dict(zeros, batteryType=None), True),
        ("batteryType code '0', all zero", dict(zeros, batteryType="0"), True),
        ("batteryType code 0 as a number, all zero", dict(zeros, batteryType=0), True),
        ("batteryType code '0.0', all zero", dict(zeros, batteryType="0.0"), True),
        ("batteryType code 0.0 as a number, all zero", dict(zeros, batteryType=0.0), True),
        ("batteryType code '0.0' but a live battery", dict(zeros, batteryType="0.0", batteryVoltage=49.3, batteryCapacitySoc=66.0), False),
        ("empty batteryList, all zero", dict(zeros, batteryList=[]), True),
        ("all zero as strings", {"batteryVoltage": "0", "batteryCapacitySoc": "0.0", "batteryNum": "0", "batteryJump": {"batteryCount": "0"}}, True),
        # A transient all-zero reading on a battery inverter that names no type - the pack counts must corroborate it
        ("readings zero, no pack counts", dict(readings_only), False),
        ("readings zero, batteryNum 0 but batteryJump absent", dict(readings_only, batteryNum=0), False),
        ("readings zero, batteryJump count 0 but batteryNum absent", dict(readings_only, batteryJump={"batteryCount": 0}), False),
        ("readings zero, batteryNum 1", dict(zeros, batteryNum=1), False),
        ("readings zero, batteryJump count 1", dict(zeros, batteryJump={"canJump": True, "batteryCount": 1}), False),
        ("readings zero, batteryJump null", dict(zeros, batteryJump=None), False),
        ("readings zero, batteryJump without a count", dict(zeros, batteryJump={"canJump": False}), False),
        ("batteryType code '0' but a live battery", dict(zeros, batteryType="0", batteryVoltage=49.3, batteryCapacitySoc=66.0), False),
        ("batteryType code '0' with a pack in batteryList", dict(zeros, batteryType="0", batteryList=[{"batteryType": 1, "batteryTypeName": "PYLON_LV"}]), False),
        ("empty detail - not read yet", {}, False),
        ("voltage zero, SOC absent", dict(zeros, batteryCapacitySoc=None), False),
        ("SOC zero, voltage absent", dict(zeros, batteryVoltage=None), False),
        ("voltage zero, SOC live", dict(zeros, batteryCapacitySoc=45.0), False),
        ("voltage live, SOC zero", dict(zeros, batteryVoltage=50.1), False),
        ("voltage unparseable", dict(zeros, batteryVoltage=""), False),
        ("named pack reading zero", dict(zeros, batteryType="PYLON_LV"), False),
        ("unrecognised pack name reading zero", dict(zeros, batteryType="Some New Pack"), False),
        ("batteryList names a pack, all zero", dict(zeros, batteryList=[{"batteryTypeName": "PYLON_LV", "batteryVoltage": 0.0}]), False),
        # Any non-empty batteryList that is not a "No Battery" entry means a battery, parseable or not
        ("batteryList holding only an unparseable entry", dict(zeros, batteryList=["x"]), False),
        ("batteryList a dict rather than a list", dict(zeros, batteryList={"batteryTypeName": "PYLON_LV"}), False),
        ("batteryList unparseable entry beside a No Battery entry", dict(zeros, batteryList=["x", {"batteryTypeName": "No Battery"}]), True),
    ]
    for label, detail, expected in cases:
        got = MockSolisAPI._reports_no_battery(detail)
        assert got is expected, "{}: expected _reports_no_battery {} for {}, got {}".format(label, expected, detail, got)
    # The existing captured fixtures keep their verdicts
    assert MockSolisAPI._reports_no_battery(_DETAIL_WITH_BATTERY) is False
    assert MockSolisAPI._reports_no_battery(_DETAIL_REAL_BATTERY_ZERO_SOH) is False
    assert MockSolisAPI._reports_no_battery(_DETAIL_NO_BATTERY) is True
    print("PASSED: a silent string inverter is PV-only, nothing else is")
    return False


def test_reports_no_battery_for_a_grid_tied_model():
    """A machine Solis names grid-tied (S6-GR1P...) is PV-only when its battery readings are zero, whatever its pack fields say.

    The model has no battery port, so a batteryList entry or a missing pack count cannot mean a battery
    there. The readings must still be present and zero, and a named pack still decides on its own, so
    a misreported model never drops a battery that is actually reading.
    """
    print("\n=== Test: _reports_no_battery on a grid-tied model ===")
    gr = dict(_DETAIL_GRID_TIED_STRING_INVERTER)
    cases = [
        ("grid-tied model as captured", dict(gr), True),
        ("grid-tied model, batteryType '0'", dict(gr, batteryType="0"), True),
        ("grid-tied model, batteryType absent", {k: v for k, v in gr.items() if k != "batteryType"}, True),
        ("grid-tied model, batteryList entry that names no pack", dict(gr, batteryType="0", batteryList=[{"batteryType": 0}]), True),
        ("three-phase grid-tied model", dict(gr, machine="S5-GR3P10K"), True),
        ("grid-tied model in lower case", dict(gr, machine="s6-gr1p6k"), True),
        ("grid-tied model but a live voltage", dict(gr, batteryVoltage=51.2), False),
        ("grid-tied model but a live SOC", dict(gr, batteryCapacitySoc=40.0), False),
        ("grid-tied model, voltage absent", dict(gr, batteryVoltage=None), False),
        ("grid-tied model, SOC absent", dict(gr, batteryCapacitySoc=None), False),
        ("grid-tied model naming a pack", dict(gr, batteryType="PYLON_LV"), False),
        # The same zeros on a hybrid are a transient placeholder (issue #4494) without the pack counts
        ("hybrid model, same zeros", dict(gr, machine="S5-EH1P6K-L"), False),
        ("AC-coupled storage model, same zeros", dict(gr, machine="S6-EA1P5K-L"), False),
        ("RHI hybrid, same zeros", dict(gr, machine="RHI-6K-48ES-5G"), False),
        ("machine absent, same zeros", {k: v for k, v in gr.items() if k != "machine"}, False),
        ("GR only later in the name", dict(gr, machine="S6-EH1P-GR1P"), False),
    ]
    for label, detail, expected in cases:
        got = MockSolisAPI._reports_no_battery(detail)
        assert got is expected, "{}: expected _reports_no_battery {} for {}, got {}".format(label, expected, detail, got)
    print("PASSED: a grid-tied model reading zero is PV-only, a hybrid is not")
    return False


async def test_automatic_config_treats_grid_tied_model_as_pv_only():
    """A grid-tied string inverter beside a hybrid is left out of the battery args but kept in the PV totals."""
    print("\n=== Test: automatic_config treats a grid-tied model as PV-only ===")
    with_batt = "6031050241180AA"
    string_inv = "1802060232170BB"
    for battery_type in ("0", "0.0"):
        recorded, api = await _run_automatic_config({with_batt: _DETAIL_WITH_BATTERY, string_inv: dict(_DETAIL_GRID_TIED_STRING_INVERTER, batteryType=battery_type)})
        assert recorded.get("num_inverters") == 1, "batteryType {!r}: expected only the hybrid to be enrolled, got num_inverters={}".format(battery_type, recorded.get("num_inverters"))
        for arg in ("soc_percent", "discharge_start_time", "charge_start_time", "reserve"):
            entities = recorded.get(arg) or []
            assert len(entities) == 1 and string_inv.lower() not in " ".join(entities), "batteryType {!r}: {} must stay on the hybrid alone, got {}".format(battery_type, arg, entities)
        expect_pv_today = [f"sensor.predbat_solis_{with_batt.lower()}_pv_energy_total", f"sensor.predbat_solis_{string_inv.lower()}_pv_energy_total"]
        assert recorded.get("pv_today") == expect_pv_today, "batteryType {!r}: expected pv_today to cover both inverters, got {}".format(battery_type, recorded.get("pv_today"))
        assert api.is_battery_inverter(string_inv) is False and api.is_battery_inverter(with_batt) is True
    print("PASSED: the grid-tied model is PV-only and stays in the PV totals")
    return False


async def test_automatic_config_treats_silent_string_inverter_as_pv_only():
    """Issue #5279: the string inverter must not be wired up as a second battery inverter, but its PV must still count."""
    print("\n=== Test: automatic_config treats a silent string inverter as PV-only ===")
    with_batt = "0602622270600AA"
    string_inv = "1001060219020BB"
    recorded, api = await _run_automatic_config({with_batt: _DETAIL_WITH_BATTERY, string_inv: _DETAIL_STRING_INVERTER})

    assert recorded.get("num_inverters") == 1, "expected only the battery inverter to be enrolled, got num_inverters={}".format(recorded.get("num_inverters"))
    for arg in ("soc_percent", "battery_scaling", "charge_start_time", "scheduled_charge_enable", "reserve", "battery_rate_max", "inverter_limit_charge", "inverter_limit_discharge"):
        entities = recorded.get(arg) or []
        assert len(entities) == 1 and string_inv.lower() not in " ".join(entities), "{} must stay on the battery inverter alone, got {}".format(arg, entities)
    expect_pv_today = [f"sensor.predbat_solis_{with_batt.lower()}_pv_energy_total", f"sensor.predbat_solis_{string_inv.lower()}_pv_energy_total"]
    assert recorded.get("pv_today") == expect_pv_today, "expected pv_today to cover both inverters, got {}".format(recorded.get("pv_today"))
    assert api.is_battery_inverter(string_inv) is False and api.is_battery_inverter(with_batt) is True
    print("PASSED: the string inverter is PV-only and stays in the PV totals")
    return False


async def test_run_reads_no_registers_from_a_pv_only_inverter():
    """Issue #5279: a PV-only inverter gets inverterDetail and nothing else - no TOU mode read, no hourly register reads.

    A string inverter has none of the storage registers, so each read is refused and still spends part
    of the account's daily allowance.
    """
    print("\n=== Test: run reads no registers from a PV-only inverter ===")
    with_batt = "1031260253072197"
    string_inv = "1001060219020BB"
    api = _make_run_api(configured_sns=[with_batt, string_inv], control_enable=True)
    api.inverter_details = {with_batt: _DETAIL_WITH_BATTERY, string_inv: _DETAIL_STRING_INVERTER}

    async def mock_get_inverter_list():
        return [{"sn": with_batt}, {"sn": string_inv}]

    api.get_inverter_list = mock_get_inverter_list

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        result = await api.run(0, True)
        # A later hourly boundary, which is when the infrequent and slot reads repeat
        await api.run(3600, False)

    assert result is True, f"Expected True, got {result}"
    string_polls = [call for call in api.poll_inverter_data_calls if call[0] == string_inv]
    assert string_polls == [], f"no register reads should go to the PV-only inverter, got {string_polls}"
    battery_polls = [call for call in api.poll_inverter_data_calls if call[0] == with_batt]
    assert battery_polls, "the battery inverter must still be read"
    assert api.fetch_inverter_details_calls.count(string_inv) >= 2, f"the PV-only inverter's details must still be polled, got {api.fetch_inverter_details_calls}"
    assert api.startup_reset_registers_calls == [with_batt], f"startup reset only for the battery inverter, got {api.startup_reset_registers_calls}"
    assert string_inv not in api.decode_time_windows_calls + api.decode_time_windows_v2_calls, "the PV-only inverter has no time windows to decode"
    explained = [m for m in api.log_messages if string_inv in m and "no battery" in m.lower()]
    assert explained, f"expected a log line explaining why {string_inv} is left alone, got {api.log_messages}"
    tou_logs = [m for m in api.log_messages if string_inv in m and "Time of Use" in m]
    assert not tou_logs, f"no TOU mode is read from the PV-only inverter, so none should be reported, got {tou_logs}"
    print("PASSED: the PV-only inverter is only ever asked for its details")
    return False


async def test_publish_entities_pv_only_inverter_gets_detail_sensors_only():
    """Issue #5279: a PV-only inverter publishes its inverterDetail sensors, but no register-backed controls."""
    print("\n=== Test: publish_entities for a PV-only inverter ===")
    with_batt = "BAT001"
    string_inv = "STR001"
    api = MockSolisAPI()
    api.inverter_sn = [with_batt, string_inv]
    api.inverter_details = {with_batt: dict(_DETAIL_WITH_BATTERY), string_inv: dict(_DETAIL_STRING_INVERTER)}

    await api.publish_entities()

    string_entities = [entity_id for entity_id in api.dashboard_items if "_solis_str001_" in entity_id]
    for expected in ("sensor.predbat_solis_str001_pv_power", "sensor.predbat_solis_str001_pv_energy_total", "sensor.predbat_solis_str001_data_timestamp"):
        assert expected in api.dashboard_items, "{} should be published, got {}".format(expected, string_entities)
    assert api.dashboard_items["sensor.predbat_solis_str001_pv_power"]["state"] == 0.27
    controls = [entity_id for entity_id in string_entities if entity_id.split(".")[0] in ("select", "number", "switch") or entity_id.endswith("_battery_capacity")]
    assert controls == [], "a PV-only inverter must not publish register-backed entities, got {}".format(controls)
    assert "select.predbat_solis_bat001_storage_mode" in api.dashboard_items, "the battery inverter must keep its controls"
    print("PASSED: the PV-only inverter publishes detail sensors only")
    return False


async def test_publish_entities_home_grid_energy_for_observation():
    """Issue #5279: homeGridTodayEnergy is published with yesterday's grid counterparts, and bound to nothing.

    What the field measures is undocumented, so it is only there to be watched: the attributes let the
    day's final reading be compared with the next day's purchased/sold figures.
    """
    print("\n=== Test: publish_entities home grid energy sensor ===")
    sn = "BAT001"
    api = MockSolisAPI()
    api.inverter_sn = [sn]
    api.inverter_details = {
        sn: dict(
            _DETAIL_WITH_BATTERY,
            homeGridTodayEnergy=2.0,
            homeGridTodayEnergyStr="kWh",
            homeGridYesterdayEnergy=0.0,
            gridPurchasedYesterdayEnergy=15.1,
            gridSellYesterdayEnergy=20.5,
        )
    }

    await api.publish_entities()

    item = api.dashboard_items.get("sensor.predbat_solis_bat001_today_home_grid_energy")
    assert item is not None, "the home grid energy sensor should be published"
    assert item["state"] == 2.0, item
    attributes = item["attributes"]
    assert attributes["unit_of_measurement"] == "kWh" and attributes["device_class"] == "energy", attributes
    assert attributes["state_class"] == "total", "a net figure can fall, so it must not be total_increasing: {}".format(attributes)
    assert attributes["grid_purchased_yesterday_energy"] == 15.1 and attributes["grid_sell_yesterday_energy"] == 20.5, attributes
    assert attributes["home_grid_yesterday_energy"] == 0.0, attributes

    recorded, _ = await _run_automatic_config({sn: api.inverter_details[sn]})
    bound = [key for key, value in recorded.items() if "home_grid" in str(value)]
    assert bound == [], "the sensor is for observation only and must not be bound to a Predbat arg, got {}".format(bound)

    # Each figure is converted to kWh on its own unit, as the other energy totals are, so they stay comparable
    api = MockSolisAPI()
    api.inverter_sn = [sn]
    api.inverter_details = {
        sn: dict(
            _DETAIL_WITH_BATTERY,
            homeGridTodayEnergy=0.002,
            homeGridTodayEnergyStr="MWh",
            gridPurchasedYesterdayEnergy=1.51,
            gridPurchasedYesterdayEnergyStr="MWh",
            gridSellYesterdayEnergy=20.5,
            gridSellYesterdayEnergyStr="kWh",
        )
    }
    await api.publish_entities()
    item = api.dashboard_items["sensor.predbat_solis_bat001_today_home_grid_energy"]
    assert item["state"] == 2.0 and item["attributes"]["unit_of_measurement"] == "kWh", item
    assert item["attributes"]["grid_purchased_yesterday_energy"] == 1510.0, item["attributes"]
    assert item["attributes"]["grid_sell_yesterday_energy"] == 20.5, item["attributes"]
    assert item["attributes"]["home_grid_yesterday_energy"] is None, "an absent counterpart stays None, got {}".format(item["attributes"])

    # A detail without the field gets no entity at all, rather than one stuck at unknown
    api = MockSolisAPI()
    api.inverter_sn = [sn]
    api.inverter_details = {sn: dict(_DETAIL_WITH_BATTERY)}
    await api.publish_entities()
    assert "sensor.predbat_solis_bat001_today_home_grid_energy" not in api.dashboard_items, "no entity should be published when homeGridTodayEnergy is absent"
    print("PASSED: home grid energy is published for observation only")
    return False


async def test_run_startup_sends_no_register_reads_after_a_failed_detail_read():
    """Issue #5279: an inverter whose detail read failed on a startup attempt gets no register reads on that attempt.

    Without the detail there is no telling whether it has a battery, and is_battery_inverter() assumes one
    when unsure - so a string inverter would be sent the TOU read it refuses. The attempt fails instead, and
    the next one, with the detail read, leaves the string inverter alone.
    """
    print("\n=== Test: startup sends no register reads after a failed detail read ===")
    with_batt = "1031260253072197"
    string_inv = "1001060219020BB"
    api = _make_run_api(configured_sns=[with_batt, string_inv], control_enable=True)
    detail_fails = {string_inv}

    async def mock_get_inverter_list():
        return [{"sn": with_batt}, {"sn": string_inv}]

    async def mock_fetch_inverter_details(sn):
        api.fetch_inverter_details_calls.append(sn)
        if sn in detail_fails:
            return False
        api.inverter_details[sn] = {with_batt: _DETAIL_WITH_BATTERY, string_inv: _DETAIL_STRING_INVERTER}[sn]
        return True

    api.get_inverter_list = mock_get_inverter_list
    api.fetch_inverter_details = mock_fetch_inverter_details

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        first_attempt = await api.run(0, True)
        startup_polls = [call for call in api.poll_inverter_data_calls if call[0] == string_inv and call[1] == [SOLIS_CID_TOU_V2_MODE]]
        assert startup_polls == [], "no TOU read may go to an inverter whose detail read failed, got {}".format(startup_polls)
        assert first_attempt is False, "a failed detail read must fail the startup attempt so it is retried"
        assert with_batt in api.startup_reset_registers_calls, "the battery inverter, whose detail was read, still gets its startup reset"
        assert string_inv not in api.startup_reset_registers_calls

        # The next attempt reads the detail, finds no battery, and still sends nothing
        detail_fails.clear()
        api.poll_inverter_data_calls = []
        second_attempt = await api.run(0, True)
    assert second_attempt is True, "the retry, with every detail read, should succeed"
    string_polls = [call for call in api.poll_inverter_data_calls if call[0] == string_inv]
    assert string_polls == [], "the string inverter gets no register reads once its detail is read either, got {}".format(string_polls)
    print("PASSED: a failed detail read holds back register reads for that attempt")
    return False


async def test_register_primitives_refuse_a_pv_only_inverter():
    """Issue #5279: read_cid, read_batch and write_cid refuse a PV-only inverter themselves, whatever the caller checked.

    The backstop behind every call site's own is_battery_inverter() check: nothing is sent, and the refusal is
    not retried.
    """
    print("\n=== Test: register primitives refuse a PV-only inverter ===")
    string_inv = "STR001"
    with_batt = "BAT001"
    api = MockSolisAPI()
    api.inverter_sn = [with_batt, string_inv]
    api.inverter_details = {with_batt: dict(_DETAIL_WITH_BATTERY), string_inv: dict(_DETAIL_STRING_INVERTER)}
    sent = []

    async def record_execute_request(endpoint, payload):
        sent.append((endpoint, payload))
        if endpoint == SOLIS_CONTROL_ENDPOINT:
            return [{"code": "0"}]
        if endpoint == SOLIS_READ_BATCH_ENDPOINT:
            return []
        return {"msg": "1"}

    api._execute_request = record_execute_request

    for label, call in (("read_cid", lambda: api.read_cid(string_inv, 636)), ("read_batch", lambda: api.read_batch(string_inv, [636, 157]))):
        try:
            await call()
            raise AssertionError("{} should refuse a PV-only inverter".format(label))
        except solis_module.SolisAPIError as e:
            assert "no battery" in str(e), "{}: unexpected refusal {}".format(label, e)
    assert await api.write_cid(string_inv, 636, "17") is False, "write_cid should report failure for a PV-only inverter"
    assert sent == [], "nothing may be sent to a PV-only inverter, got {}".format(sent)
    refused = [m for m in api.log_messages if string_inv in m and "no battery" in m]
    assert refused, "the refused write should be logged, got {}".format(api.log_messages)

    # The battery inverter is unaffected
    assert (await api.read_cid(with_batt, 636))[0] == "1"
    assert await api.write_cid(with_batt, 636, "17") is True
    assert [endpoint for endpoint, _ in sent] == [SOLIS_READ_ENDPOINT, SOLIS_CONTROL_ENDPOINT], sent
    print("PASSED: the register primitives refuse a PV-only inverter")
    return False


async def test_event_handlers_ignore_a_pv_only_inverter():
    """Issue #5279: a leftover control entity for a PV-only inverter must never reach its registers."""
    print("\n=== Test: event handlers ignore a PV-only inverter ===")
    string_inv = "STR001"
    api = MockSolisAPI()
    api.inverter_sn = [string_inv]
    api.inverter_details = {string_inv: dict(_DETAIL_STRING_INVERTER)}
    writes = []

    async def record_read_and_write_cid(*args, **kwargs):
        writes.append(("read_and_write_cid", args))
        return True

    async def record_set_storage_mode(*args, **kwargs):
        writes.append(("set_storage_mode_if_needed", args))
        return True

    api.read_and_write_cid = record_read_and_write_cid
    api.set_storage_mode_if_needed = record_set_storage_mode

    await api.select_event_handler("select.predbat_solis_str001_storage_mode", "Self-Use")
    await api.number_event_handler("number.predbat_solis_str001_reserve_soc", 20)
    await api.switch_event_handler("switch.predbat_solis_str001_battery_reserve", "turn_on")

    assert writes == [], f"no write may reach a PV-only inverter, got {writes}"
    ignored = [m for m in api.log_messages if "ignoring" in m and "STR001" in m]
    assert len(ignored) == 3, f"each refused event should be logged, got {api.log_messages}"
    print("PASSED: events for a PV-only inverter are ignored")
    return False


async def test_automatic_config_pv_totals_unchanged_when_all_have_batteries():
    """With no PV-only inverter present the PV args must still be exactly the battery inverters."""
    failed = False
    print("**** Testing automatic_config leaves the PV totals alone when every inverter has a battery ****")

    first = "1031260253072197"
    second = "6031052256280133"
    recorded, api = await _run_automatic_config({first: _DETAIL_WITH_BATTERY, second: _DETAIL_WITH_BATTERY_ALT_FIRMWARE})

    if recorded.get("num_inverters") != 2:
        print("ERROR: expected num_inverters 2, got {}".format(recorded.get("num_inverters")))
        failed = True

    expect_pv_today = [f"sensor.predbat_solis_{first.lower()}_pv_energy_total", f"sensor.predbat_solis_{second.lower()}_pv_energy_total"]
    if recorded.get("pv_today") != expect_pv_today:
        print("ERROR: expected pv_today {}, got {}".format(expect_pv_today, recorded.get("pv_today")))
        failed = True

    if any("in the PV totals" in message for message in api.log_messages):
        print("ERROR: the PV-only inclusion must not be logged when there is no PV-only inverter")
        failed = True

    if not failed:
        print("PASSED: automatic_config leaves the PV totals alone when every inverter has a battery")
    return failed


def run_solis_tests(my_predbat):
    """
    Run all Solis API tests
    Returns False on success, True on failure
    """
    failed = False

    from tests.test_solis_handover import run_solis_handover_tests

    try:
        failed |= run_solis_handover_tests()
        # Run tests
        failed |= test_oauth_bearer_headers()
        failed |= test_solis_not_activated_without_credentials()
        failed |= test_solis_skipped_component_logging()
        failed |= test_solis_activated_with_api_key()
        failed |= test_solis_activated_with_oauth_token()
        failed |= test_initialize_attribute_parity_with_mock()
        failed |= asyncio.run(test_oauth_execute_request_refreshes_before_call())
        failed |= asyncio.run(test_oauth_endpoint_namespace_translation())
        failed |= asyncio.run(test_oauth_execute_request_aborts_when_token_missing())
        failed |= asyncio.run(test_with_retry_aborts_on_oauth_failed())
        failed |= asyncio.run(test_quota_exhausted_response_pauses_all_requests())
        failed |= asyncio.run(test_with_retry_does_not_retry_settled_codes())
        failed |= asyncio.run(test_datalogger_offline_does_not_sleep())
        failed |= asyncio.run(test_run_retries_automatic_config_until_it_succeeds())
        failed |= asyncio.run(test_quota_pause_is_capped_at_an_hour_and_at_utc_midnight())
        failed |= asyncio.run(test_quota_pause_expires_and_requests_resume())
        failed |= asyncio.run(test_health_message_names_the_quota_limit())
        failed |= test_health_message_names_a_lost_oauth_connection()
        failed |= test_export_blocked_warned_once_per_change()
        failed |= asyncio.run(test_quota_diagnostic_survives_until_a_request_succeeds())
        failed |= asyncio.run(test_offline_datalogger_stops_being_polled())
        failed |= asyncio.run(test_run_survives_startup_register_reset_refusal())
        failed |= asyncio.run(test_b0600_backs_off_without_calling_the_datalogger_offline())
        failed |= asyncio.run(test_startup_leaves_an_inverter_in_datalogger_cooldown_alone())
        failed |= asyncio.run(test_datalogger_diagnostic_dropped_once_the_inverter_leaves_the_rotation())
        failed |= asyncio.run(test_datalogger_diagnostic_cleared_by_an_unrelated_failure_after_its_cooldown())
        failed |= asyncio.run(test_datalogger_reason_follows_the_latest_refusal())
        failed |= asyncio.run(test_discovery_cache_lets_a_restart_configure_without_the_api())
        failed |= asyncio.run(test_successful_discovery_is_cached_and_session_reused())
        failed |= asyncio.run(test_failed_tou_mode_read_is_retried_and_saved())
        failed |= asyncio.run(test_saved_tou_mode_is_used_without_reading())
        failed |= asyncio.run(test_successful_tou_mode_read_is_not_polled_again())
        failed |= asyncio.run(test_tou_mode_older_than_a_day_is_read_again())
        failed |= asyncio.run(test_tou_mode_change_retries_a_failed_slot_register_read())
        failed |= asyncio.run(test_automatic_config_skips_no_battery_inverter())
        failed |= asyncio.run(test_automatic_config_skips_no_battery_on_alt_firmware())
        failed |= asyncio.run(test_automatic_config_skips_no_battery_named_only_in_battery_list())
        failed |= asyncio.run(test_automatic_config_keeps_battery_when_battery_list_contradicts_battery_type())
        failed |= asyncio.run(test_automatic_config_keeps_real_battery_reporting_zero_soh())
        failed |= asyncio.run(test_automatic_config_keeps_no_battery_inverter_in_pv_totals())
        failed |= test_reports_no_battery_for_a_silent_string_inverter()
        failed |= asyncio.run(test_automatic_config_treats_silent_string_inverter_as_pv_only())
        failed |= test_reports_no_battery_for_a_grid_tied_model()
        failed |= asyncio.run(test_automatic_config_treats_grid_tied_model_as_pv_only())
        failed |= asyncio.run(test_automatic_config_pv_totals_unchanged_when_all_have_batteries())
        failed |= test_solis_catalogue_describes_battery_and_pv_only()
        failed |= test_solis_catalogue_reports_hybrid_from_the_machine_name()
        failed |= test_solis_catalogue_battery_ratings_carry_only_stated_facts()
        failed |= asyncio.run(test_solis_catalogue_inverter_type_tracks_automatic_config())
        failed |= test_solis_catalogue_never_reports_the_inverter_name()
        failed |= test_solis_catalogue_none_before_discovery()
        failed |= test_solis_catalogue_round_trips_through_validate_report()
        failed |= test_solis_catalogue_record_rebuilds_the_row()
        failed |= test_solis_catalogue_record_agrees_with_automatic_config()
        failed |= test_solis_catalogue_mixed_fleet_matches_each_list_by_position()
        failed |= test_solis_catalogue_pv_load_ignore_keeps_the_entities()
        failed |= test_solis_catalogue_two_inverters_get_their_own_entities()
        failed |= test_solis_catalogue_reports_reserve_soc_and_battery_min_soc()
        failed |= test_solis_catalogue_export_limit_is_the_configured_register()
        failed |= asyncio.run(test_solis_catalogue_filed_even_when_automatic_config_configures_nothing())
        failed |= asyncio.run(test_solis_catalogue_filed_when_automatic_config_gate_is_closed())
        failed |= asyncio.run(test_solis_catalogue_refiled_on_a_later_cycle())
        failed |= asyncio.run(test_read_cid())
        failed |= asyncio.run(test_read_batch())
        failed |= asyncio.run(test_read_and_write_cid())
        failed |= asyncio.run(test_write_cid())
        failed |= asyncio.run(test_decode_time_windows_v2())
        failed |= asyncio.run(test_write_time_windows_v2_mode())
        failed |= asyncio.run(test_write_time_windows_v1_mode())
        failed |= asyncio.run(test_write_time_windows_v2_no_changes())
        failed |= asyncio.run(test_write_time_windows_v2_stale_slot_clearing())
        failed |= asyncio.run(test_write_time_windows_v2_no_active_slot())
        for held in ("discharge", "charge"):
            failed |= asyncio.run(test_write_time_windows_v2_held_window_waits(held))
            failed |= asyncio.run(test_write_time_windows_v2_held_window_takes_slot_when_running_ends(held))
            failed |= asyncio.run(test_write_time_windows_v2_held_window_waits_after_restart(held))
            failed |= asyncio.run(test_write_time_windows_v2_held_window_moves_later(held))
            failed |= asyncio.run(test_write_time_windows_v2_held_window_moves_to_now(held))
            failed |= asyncio.run(test_write_time_windows_v2_held_window_removed(held))
            failed |= asyncio.run(test_run_v2_hold_back_through_re_reads(held))
        failed |= asyncio.run(test_write_time_windows_v2_sooner_window_takes_slot())
        failed |= asyncio.run(test_discharge_soc_clamped_to_recovery_soc())
        failed |= asyncio.run(test_recovery_soc_lowered_when_above_minimum())
        failed |= asyncio.run(test_recovery_soc_lowered_to_target_when_reachable())
        failed |= asyncio.run(test_discharge_soc_unchanged_above_recovery())
        failed |= asyncio.run(test_discharge_soc_unclamped_when_recovery_unknown())
        failed |= asyncio.run(test_recovery_soc_not_lowered_below_inverter_minimum())
        failed |= asyncio.run(test_implausible_recovery_soc_falls_back_to_inverter_minimum())
        failed |= test_get_rated_current()
        failed |= asyncio.run(test_v2_slot_currents_capped_at_inverter_rating())
        failed |= asyncio.run(test_v1_slot_currents_capped_at_inverter_rating())
        failed |= asyncio.run(test_slot_currents_uncapped_when_inverter_size_unknown())
        failed |= asyncio.run(test_parallel_master_writes_the_group_current())
        failed |= test_parallel_config_parsing()
        failed |= asyncio.run(test_parallel_master_probed_afresh_at_the_group_limit())
        failed |= asyncio.run(test_parallel_group_edges())
        failed |= test_parallel_slave_folded_into_master()
        failed |= test_parallel_slave_unchanged_without_setting()
        failed |= test_parallel_slave_kept_when_master_has_no_battery()
        failed |= asyncio.run(test_parallel_folded_master_stands_for_the_group())
        failed |= test_parallel_folded_slave_discovery_record()
        failed |= test_parallel_pv_only_slave_not_folded()
        failed |= asyncio.run(test_parallel_fold_latched_when_ready())
        failed |= asyncio.run(test_battery_seen_only_updated_by_the_detail_poll())
        failed |= test_solis_automatic_config_opts_in()
        failed |= test_solis_automatic_config_pv_load_ignore_skips()
        failed |= test_solis_keeps_settings_its_record_never_binds()
        failed |= test_solis_no_battery_logs()
        failed |= test_solis_without_coordinator_warns_once()
        failed |= asyncio.run(test_solis_run_cycle_opts_in_before_first_report())
        failed |= test_solis_checker_quiet_on_a_matching_site()
        failed |= test_solis_checker_warns_on_a_changed_slot_setting()
        failed |= test_solis_checker_compares_battery_power_invert_as_a_bool()
        failed |= test_solis_checker_skips_user_caps()
        failed |= test_solis_checker_unread_pv_is_info()
        failed |= test_solis_checker_warns_on_a_leftover_modbus_slot()
        failed |= test_solis_checker_never_raises()
        failed |= test_solis_export_limit_in_apps_yaml_wins()
        failed |= test_solis_checker_reports_a_kept_export_limit_as_info()
        failed |= test_solis_checker_export_limit_beside_a_manual_inverter()
        failed |= test_solis_checker_export_limit_logs_the_live_value()
        failed |= test_solis_checker_single_export_limit_equal_to_the_inverters_own()
        failed |= test_solis_export_limit_list_outlives_a_late_inverter()
        failed |= asyncio.run(test_parallel_probe_upper_saved_and_loaded())
        failed |= asyncio.run(test_control_write_failure_withholds_success_timestamp())
        failed |= asyncio.run(test_control_write_success_updates_success_timestamp())
        failed |= asyncio.run(test_storage_mode_failure_does_not_fail_control_write())
        failed |= asyncio.run(test_recovery_soc_polled_outside_batch())
        failed |= asyncio.run(test_write_time_windows_zero_charge_current())
        failed |= asyncio.run(test_write_time_windows_hold_in_charge_slot())
        failed |= asyncio.run(test_compute_solis_mode_value_hold_and_reserve())
        failed |= asyncio.run(test_storage_mode_always_sets_battery_reserve())
        failed |= asyncio.run(test_number_event_soc_limit_shows_at_once())
        failed |= asyncio.run(test_reads_recover_after_soc_limit_shown_before_first_poll())
        failed |= asyncio.run(test_warns_when_reserve_is_the_over_discharge_soc())
        failed |= asyncio.run(test_write_time_windows_v1_slot_detection())
        failed |= asyncio.run(test_write_time_windows_v1_discharge_slot_detection())
        failed |= asyncio.run(test_write_time_windows_v1_local_time_not_utc())
        failed |= asyncio.run(test_encode_time_windows_variant1())
        failed |= asyncio.run(test_encode_time_windows_variant2())
        failed |= asyncio.run(test_encode_time_windows_empty())
        failed |= asyncio.run(test_encode_time_windows_defaults())
        failed |= asyncio.run(test_encode_decode_roundtrip_variant1())
        failed |= asyncio.run(test_encode_decode_roundtrip_variant2())
        failed |= asyncio.run(test_publish_entities())
        failed |= asyncio.run(test_event_queued_not_executed_on_calling_loop())
        failed |= asyncio.run(test_queued_event_failure_does_not_stop_the_queue())
        failed |= asyncio.run(test_queued_event_drained_after_startup())
        failed |= asyncio.run(test_slot_select_applied_before_queue_drains())
        failed |= asyncio.run(test_slot_number_and_switch_applied_before_queue_drains())
        failed |= asyncio.run(test_slot_event_before_discovery_still_queued())
        failed |= asyncio.run(test_read_and_write_cid_trusts_read_back_after_write_error())
        failed |= asyncio.run(test_failed_slot_time_write_restores_inverter_value())
        failed |= asyncio.run(test_failed_slot_enable_write_restores_inverter_value())
        failed |= asyncio.run(test_failed_slot_write_keeps_newer_request())
        failed |= asyncio.run(test_read_and_write_cid_settles_after_write_error())
        failed |= asyncio.run(test_slot_event_before_schedule_decoded_is_queued())
        failed |= asyncio.run(test_slot_event_waits_for_schedule_lock())
        failed |= asyncio.run(test_schedule_copied_under_lock())
        failed |= asyncio.run(test_select_event_storage_mode())
        failed |= asyncio.run(test_select_event_charge_time())
        failed |= asyncio.run(test_select_event_discharge_time())
        failed |= asyncio.run(test_select_event_unknown_inverter())
        failed |= asyncio.run(test_switch_event_charge_enable())
        failed |= asyncio.run(test_switch_event_discharge_enable())
        failed |= asyncio.run(test_switch_event_battery_reserve())
        failed |= asyncio.run(test_switch_event_allow_grid_charging())
        failed |= asyncio.run(test_switch_event_time_of_use())
        failed |= asyncio.run(test_switch_event_allow_export())
        failed |= asyncio.run(test_switch_event_unknown_service())
        failed |= asyncio.run(test_switch_event_foreign_entity())
        failed |= asyncio.run(test_switch_event_unknown_inverter())
        failed |= asyncio.run(test_switch_event_slot_guards())
        failed |= asyncio.run(test_switch_event_mode_switch_services())
        failed |= asyncio.run(test_switch_event_write_failure_contained())
        failed |= asyncio.run(test_number_event_charge_soc())
        failed |= asyncio.run(test_number_event_charge_power())
        failed |= asyncio.run(test_number_event_discharge_soc())
        failed |= asyncio.run(test_number_event_discharge_power())
        failed |= asyncio.run(test_number_event_battery_soc_limits())
        failed |= asyncio.run(test_number_event_max_power())
        failed |= asyncio.run(test_number_event_power_controls())
        failed |= asyncio.run(test_number_event_unknown_inverter())
        failed |= asyncio.run(test_set_storage_mode_self_use())
        failed |= asyncio.run(test_set_storage_mode_feed_in_priority())
        failed |= asyncio.run(test_set_storage_mode_unknown_mode())
        failed |= asyncio.run(test_set_storage_mode_if_needed_changes())
        failed |= asyncio.run(test_set_storage_mode_if_needed_no_changes())
        failed |= test_parse_cid_number_is_strict()
        failed |= asyncio.run(test_storage_mode_is_not_written_from_an_unreadable_mode())
        failed |= asyncio.run(test_junk_soc_limit_and_current_reads_are_not_used())
        failed |= asyncio.run(test_unreadable_storage_mode_is_warned_once())
        failed |= asyncio.run(test_junk_cached_slot_current_is_rewritten())
        failed |= asyncio.run(test_junk_slot_and_limit_registers_are_not_used())
        failed |= asyncio.run(test_unread_slot_registers_are_not_written())
        failed |= asyncio.run(test_unread_slot_registers_are_filled_once_readable())
        failed |= asyncio.run(test_unread_charge_target_and_current_do_not_choose_the_mode())
        failed |= asyncio.run(test_v1_schedule_with_a_junk_current_is_not_used())
        failed |= asyncio.run(test_run_recovers_from_junk_slot_registers())
        failed |= asyncio.run(test_set_storage_mode_if_needed_all_modes())
        failed |= asyncio.run(test_compute_solis_mode_value_can_drop_the_tou_bit())
        failed |= asyncio.run(test_storage_mode_drops_the_tou_bit_on_tou_v2_firmware())
        failed |= asyncio.run(test_storage_mode_keeps_asking_for_the_tou_bit_on_tou_v1_firmware())
        failed |= asyncio.run(test_a_transient_tou_bit_strip_is_recovered_on_the_next_cycle())
        failed |= asyncio.run(test_storage_mode_keeps_the_tou_bit_when_the_inverter_accepts_it())
        failed |= asyncio.run(test_storage_mode_retries_a_wholesale_write_refusal())
        failed |= asyncio.run(test_a_lagging_verify_read_is_settled_before_it_is_called_a_failure())
        failed |= asyncio.run(test_a_write_that_never_verifies_is_still_a_failure())
        failed |= asyncio.run(test_is_inside_active_window())
        failed |= asyncio.run(test_slot_registers_are_re_read_while_a_window_is_live())
        failed |= asyncio.run(test_a_failed_hourly_slot_poll_is_retried_by_the_in_window_read())
        failed |= asyncio.run(test_active_window_key_identifies_the_window_in_force())
        failed |= asyncio.run(test_the_storage_mode_is_re_asserted_when_a_window_opens())
        failed |= asyncio.run(test_a_window_rewritten_mid_flight_gets_its_own_mode_assertion())
        failed |= asyncio.run(test_get_solis_mode_enum())
        failed |= asyncio.run(test_compute_solis_mode_value())
        failed |= asyncio.run(test_get_solis_mode_enum_compute_roundtrip())
        failed |= asyncio.run(test_fetch_entity_data())
        failed |= asyncio.run(test_fetch_entity_data_power_clamping())
        failed |= asyncio.run(test_fetch_entity_data_invalid_values())
        failed |= asyncio.run(test_set_arg_auto_warns_once_on_apps_yaml_override())
        failed |= asyncio.run(test_automatic_config())
        failed |= test_solis_cli_config_keys_match_component()
        failed |= test_merge_solis_cli_settings()
        failed |= test_load_solis_cli_config_resolves_secrets()
        failed |= test_slot_current_limits_inputs()
        failed |= test_slot_current_limits_logged_on_change()
        failed |= test_describe_inverter_detail_allow_list()
        failed |= asyncio.run(test_fetch_inverter_details_logs_summary_on_change())
        failed |= test_calculated_max_currents_names_inputs()
        failed |= asyncio.run(test_response_observer_sees_whole_reply())
        failed |= asyncio.run(test_slot_probe_finds_exact_ceiling())
        failed |= asyncio.run(test_slot_probe_expected_maximum_accepted())
        failed |= asyncio.run(test_slot_probe_finds_half_amp_ceiling())
        failed |= asyncio.run(test_slot_probe_offline_learns_nothing())
        failed |= asyncio.run(test_slot_probe_refusing_everything_learns_nothing())
        failed |= asyncio.run(test_slot_probe_reloaded_not_repeated())
        failed |= asyncio.run(test_slot_probe_skips())
        failed |= asyncio.run(test_publish_slot_power_limits_follow_the_cap())
        failed |= asyncio.run(test_slot_probe_pending_while_read_only())
        failed |= asyncio.run(test_slot_probe_backs_off_after_failures())
        failed |= asyncio.run(test_slot_probe_second_settle_for_a_slow_relay())
        failed |= asyncio.run(test_slot_probe_load_is_robust())
        failed |= test_slot_current_limits_unreadable_values()
        failed |= test_slot_current_limits_hv_voltage_logged_once()
        failed |= asyncio.run(test_run_probes_after_control_and_publish())
        failed |= asyncio.run(test_automatic_config_keeps_apps_yaml_inverter_limits())
        failed |= asyncio.run(test_publish_battery_rate_max_is_larger_limit())
        failed |= asyncio.run(test_get_nominal_voltage_and_capacity_voltage())
        failed |= asyncio.run(test_publish_entities_capacity_voltage_reliability())
        failed |= test_nominal_voltage_sources_and_stability()
        failed |= asyncio.run(test_rate_setpoints_do_not_drift_with_battery_voltage())
        failed |= asyncio.run(test_publish_entities_export_power_unit_conversion())
        failed |= asyncio.run(test_inverter_sn_filter_exact_match())
        failed |= asyncio.run(test_inverter_sn_filter_case_insensitive())
        failed |= asyncio.run(test_inverter_sn_filter_not_found())
        failed |= asyncio.run(test_inverter_sn_filter_no_config_uses_all())
        failed |= asyncio.run(test_inverter_sn_filter_retry_stability())
        failed |= asyncio.run(test_inverter_sn_filter_multiple_sns())
        failed |= asyncio.run(test_run_first_success())
        failed |= asyncio.run(test_run_first_no_inverters_found())
        failed |= asyncio.run(test_run_first_discovery_exception())
        failed |= asyncio.run(test_run_subsequent_polling_intervals())
        failed |= asyncio.run(test_run_read_only_skips_write())
        failed |= asyncio.run(test_run_skips_control_writes_for_no_battery_inverter())
        failed |= asyncio.run(test_run_skips_startup_register_reset_for_no_battery_inverter())
        failed |= asyncio.run(test_run_logs_why_a_no_battery_inverter_is_not_controlled())
        failed |= asyncio.run(test_run_reads_no_registers_from_a_pv_only_inverter())
        failed |= asyncio.run(test_publish_entities_pv_only_inverter_gets_detail_sensors_only())
        failed |= asyncio.run(test_publish_entities_home_grid_energy_for_observation())
        failed |= asyncio.run(test_run_startup_sends_no_register_reads_after_a_failed_detail_read())
        failed |= asyncio.run(test_register_primitives_refuse_a_pv_only_inverter())
        failed |= asyncio.run(test_event_handlers_ignore_a_pv_only_inverter())

    except Exception as e:
        print(f"Error running Solis tests: {e}")
        import traceback

        traceback.print_exc()
        failed = True

    if failed:
        print("ERROR: One or more Solis tests failed")
    else:
        print("PASSED: All Solis tests")

    return failed


async def test_read_cid():
    """Test read_cid method reads single CID value successfully"""
    print("\n=== Test: read_cid ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123456"

    # Mock _execute_request to return test data
    async def mock_execute_request(endpoint, payload):
        # Verify the endpoint and payload
        assert endpoint == "/v2/api/atRead", f"Unexpected endpoint: {endpoint}"
        assert "inverterSn" in payload, "Missing inverterSn in payload"
        assert "cid" in payload, "Missing cid in payload"
        assert payload["inverterSn"] == inverter_sn, f"Expected inverterSn {inverter_sn}, got {payload['inverterSn']}"

        # Return mock response based on CID
        cid = payload["cid"]
        if cid == 103:
            return {"msg": "50"}  # Battery SOC
        elif cid == 633:
            return {"msg": "33"}  # Storage mode
        else:
            return {"msg": "0"}

    api._execute_request = mock_execute_request

    # Test reading battery SOC
    result, info = await api.read_cid(inverter_sn, 103)
    assert result == "50", f"Expected '50', got '{result}'"
    print("PASSED: read_cid returns correct value for battery SOC")

    # Test reading storage mode
    result, info = await api.read_cid(inverter_sn, 633)
    assert result == "33", f"Expected '33', got '{result}'"
    print("PASSED: read_cid returns correct value for storage mode")

    # Test error handling - missing data field
    # Mock asyncio.sleep and time.monotonic to avoid delays during retry testing
    import asyncio
    import time

    original_sleep = asyncio.sleep
    original_monotonic = time.monotonic

    mock_time = [0]  # Use list so we can modify in nested function

    def mock_monotonic():
        """Mock monotonic that advances time with each call"""
        mock_time[0] += 100  # Advance by 100 seconds to exceed max_retry_time
        return mock_time[0]

    async def mock_sleep(delay):
        """Mock sleep that returns immediately"""
        pass

    asyncio.sleep = mock_sleep
    time.monotonic = mock_monotonic

    async def mock_execute_request_no_data(endpoint, payload):
        return None

    api._execute_request = mock_execute_request_no_data

    try:
        await api.read_cid(inverter_sn, 103)
        assert False, "Should have raised SolisAPIError for missing data"
    except Exception as e:
        assert "missing 'data' field" in str(e), f"Unexpected error message: {e}"
        print("PASSED: read_cid handles missing data field correctly")

    # Test error handling - missing msg field
    async def mock_execute_request_no_msg(endpoint, payload):
        return {}  # Empty dict, no msg field

    api._execute_request = mock_execute_request_no_msg

    try:
        await api.read_cid(inverter_sn, 103)
        assert False, "Should have raised SolisAPIError for missing msg"
    except Exception as e:
        assert "missing 'msg' field" in str(e), f"Unexpected error message: {e}"
        print("PASSED: read_cid handles missing msg field correctly")

    # Test retry logic - API fails first 2 times then succeeds
    mock_time[0] = 0  # Reset mock time
    call_count = [0]  # Track number of calls

    def mock_monotonic_gradual():
        """Mock monotonic that advances time gradually"""
        mock_time[0] += 0.1  # Advance by 0.1 seconds to stay within max_retry_time
        return mock_time[0]

    time.monotonic = mock_monotonic_gradual

    async def mock_execute_request_with_retries(endpoint, payload):
        call_count[0] += 1
        if call_count[0] <= 2:
            # First 2 calls fail
            from solis import SolisAPIError

            raise SolisAPIError(f"API error on attempt {call_count[0]}")
        else:
            # Third call succeeds
            cid = payload["cid"]
            if cid == 103:
                return {"msg": "50"}
            else:
                return {"msg": "0"}

    api._execute_request = mock_execute_request_with_retries

    result, info = await api.read_cid(inverter_sn, 103)
    assert result == "50", f"Expected '50' after retries, got '{result}'"
    assert call_count[0] == 3, f"Expected 3 API calls (2 failures + 1 success), got {call_count[0]}"
    print("PASSED: read_cid retries after API failures and eventually succeeds")

    # Restore original sleep and monotonic
    asyncio.sleep = original_sleep
    time.monotonic = original_monotonic

    return False


async def test_read_batch():
    """Test read_batch method reads multiple CID values successfully"""
    print("\n=== Test: read_batch ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123456"

    # Mock _execute_request to return batch test data
    async def mock_execute_request(endpoint, payload):
        # Verify the endpoint and payload
        assert endpoint == "/v2/api/atReadBatch", f"Unexpected endpoint: {endpoint}"
        assert "inverterSn" in payload, "Missing inverterSn in payload"
        assert "cids" in payload, "Missing cids in payload"
        assert payload["inverterSn"] == inverter_sn, f"Expected inverterSn {inverter_sn}, got {payload['inverterSn']}"

        # Return mock nested response arrays: [[{"cid": "103", "msg": "50"}, {"cid": "633", "msg": "33"}]]
        return [[{"cid": "103", "msg": "50"}, {"cid": "633", "msg": "33"}, {"cid": "104", "msg": "100"}]]

    api._execute_request = mock_execute_request

    # Test reading multiple CIDs
    result, result_info = await api.read_batch(inverter_sn, [103, 633, 104])
    assert isinstance(result, dict), f"Expected dict result, got {type(result)}"
    assert result[103] == "50", f"Expected '50' for CID 103, got '{result.get(103)}'"
    assert result[633] == "33", f"Expected '33' for CID 633, got '{result.get(633)}'"
    assert result[104] == "100", f"Expected '100' for CID 104, got '{result.get(104)}'"
    assert len(result) == 3, f"Expected 3 values, got {len(result)}"
    print("PASSED: read_batch returns correct values for multiple CIDs")

    # Test error handling - missing data field
    import asyncio
    import time

    original_sleep = asyncio.sleep
    original_monotonic = time.monotonic

    mock_time = [0]

    def mock_monotonic():
        """Mock monotonic that advances time with each call"""
        mock_time[0] += 100  # Advance by 100 seconds to exceed max_retry_time
        return mock_time[0]

    async def mock_sleep(delay):
        """Mock sleep that returns immediately"""
        pass

    asyncio.sleep = mock_sleep
    time.monotonic = mock_monotonic

    async def mock_execute_request_no_data(endpoint, payload):
        return None

    api._execute_request = mock_execute_request_no_data

    try:
        await api.read_batch(inverter_sn, [103, 633])
        assert False, "Should have raised SolisAPIError for missing data"
    except Exception as e:
        assert "missing 'data' field" in str(e), f"Unexpected error message: {e}"
        print("PASSED: read_batch handles missing data field correctly")

    # Test empty result handling
    async def mock_execute_request_empty(endpoint, payload):
        return []

    api._execute_request = mock_execute_request_empty

    result, result_info = await api.read_batch(inverter_sn, [103, 633])
    assert result == {}, f"Expected empty dict for empty response, got {result}"
    print("PASSED: read_batch handles empty response correctly")

    # Test retry logic - API fails first 2 times then succeeds
    mock_time[0] = 0  # Reset mock time
    call_count = [0]

    def mock_monotonic_gradual():
        """Mock monotonic that advances time gradually"""
        mock_time[0] += 0.1  # Advance by 0.1 seconds to stay within max_retry_time
        return mock_time[0]

    time.monotonic = mock_monotonic_gradual

    async def mock_execute_request_with_retries(endpoint, payload):
        call_count[0] += 1
        if call_count[0] <= 2:
            # First 2 calls fail
            from solis import SolisAPIError

            raise SolisAPIError(f"Batch API error on attempt {call_count[0]}")
        else:
            # Third call succeeds
            return [[{"cid": "103", "msg": "50"}, {"cid": "633", "msg": "33"}]]

    api._execute_request = mock_execute_request_with_retries

    result, result_info = await api.read_batch(inverter_sn, [103, 633])
    assert result[103] == "50", f"Expected '50' after retries, got '{result.get(103)}'"
    assert result[633] == "33", f"Expected '33' after retries, got '{result.get(633)}'"
    assert call_count[0] == 3, f"Expected 3 API calls (2 failures + 1 success), got {call_count[0]}"
    print("PASSED: read_batch retries after API failures and eventually succeeds")

    # Restore original sleep and monotonic
    asyncio.sleep = original_sleep
    time.monotonic = original_monotonic

    return False


async def test_read_and_write_cid():
    """Test read_and_write_cid method reads, writes, and verifies CID values"""
    print("\n=== Test: read_and_write_cid ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123456"

    # Track calls to read_cid and write_cid with stateful storage
    read_calls = []
    write_calls = []
    cid_state = {103: "50", 633: "33"}  # Simulated CID register values

    async def mock_read_cid(inv_sn, cid):
        read_calls.append({"inverter_sn": inv_sn, "cid": cid})
        return cid_state.get(cid, "0"), {"msg": cid_state.get(cid, "0")}

    async def mock_write_cid(inv_sn, cid, value, old_value=None, field_description=None):
        write_calls.append({"inverter_sn": inv_sn, "cid": cid, "value": value, "old_value": old_value, "field_description": field_description})
        cid_state[cid] = value  # Update state so verify read returns new value
        return True

    # Replace methods with mocks - need to use real read_and_write_cid from SolisAPI
    original_read_cid = api.read_cid
    original_write_cid = api.write_cid
    original_read_and_write_cid = api.read_and_write_cid
    api.read_cid = mock_read_cid
    api.write_cid = mock_write_cid
    # Use the real implementation from SolisAPI parent class
    from solis import SolisAPI

    api.read_and_write_cid = SolisAPI.read_and_write_cid.__get__(api, MockSolisAPI)

    # Test 1: Value changes - should read, write, then verify
    result = await api.read_and_write_cid(inverter_sn, 103, "80", field_description="battery SOC")
    assert result is True, "Expected True for successful write"
    assert len(read_calls) == 2, f"Expected 2 read calls (initial + verify), got {len(read_calls)}"
    assert read_calls[0]["cid"] == 103, f"Expected read CID 103, got {read_calls[0]['cid']}"
    assert len(write_calls) == 1, f"Expected 1 write call, got {len(write_calls)}"
    assert write_calls[0]["cid"] == 103, f"Expected write CID 103, got {write_calls[0]['cid']}"
    assert write_calls[0]["value"] == "80", f"Expected write value '80', got '{write_calls[0]['value']}'"
    assert write_calls[0]["old_value"] == "50", f"Expected old_value '50', got '{write_calls[0]['old_value']}'"
    assert write_calls[0]["field_description"] == "battery SOC", "Expected field_description to be passed"
    print("PASSED: read_and_write_cid reads current value, writes new value, and verifies")

    # Test 2: Value unchanged - should read, write, and verify (value already matches)
    read_calls.clear()
    write_calls.clear()
    result = await api.read_and_write_cid(inverter_sn, 633, "33", field_description="storage mode")
    assert result is True, "Expected True when value unchanged"
    assert len(read_calls) == 2, f"Expected 2 read calls (initial + verify), got {len(read_calls)}"
    assert len(write_calls) == 1, f"Expected 1 write call, got {len(write_calls)}"
    print("PASSED: read_and_write_cid succeeds when value already matches")

    # Test 3: Write without field_description
    read_calls.clear()
    write_calls.clear()
    result = await api.read_and_write_cid(inverter_sn, 104, "100")
    assert result is True, "Expected True for successful write"
    assert len(read_calls) == 2, f"Expected 2 read calls, got {len(read_calls)}"
    assert len(write_calls) == 1, f"Expected 1 write call, got {len(write_calls)}"
    assert write_calls[0]["field_description"] is None, "Expected no field_description when not provided"
    print("PASSED: read_and_write_cid works without field_description")

    # Test 4: Read failure - should return False and log warning
    read_calls.clear()
    write_calls.clear()

    async def mock_read_cid_fail(inv_sn, cid):
        from solis import SolisAPIError

        raise SolisAPIError("Read failed")

    api.read_cid = mock_read_cid_fail

    result = await api.read_and_write_cid(inverter_sn, 105, "50", field_description="test field")
    assert result is False, "Expected False when read fails"
    assert len(write_calls) == 0, f"Expected 0 write calls when read fails, got {len(write_calls)}"
    # Check that warning was logged
    assert any("Failed to read and set test field" in msg for msg in api.log_messages), "Expected warning log message"
    print("PASSED: read_and_write_cid returns False and logs warning on read failure")

    # Test 5: Write failure - should return False
    read_calls.clear()
    write_calls.clear()
    api.log_messages.clear()
    api.read_cid = mock_read_cid  # Restore successful read

    async def mock_write_cid_fail(inv_sn, cid, value, old_value=None, field_description=None):
        return False  # Write fails

    api.write_cid = mock_write_cid_fail

    result = await api.read_and_write_cid(inverter_sn, 106, "60")
    assert result is False, "Expected False when write fails"
    print("PASSED: read_and_write_cid returns False when write fails")

    # Test 6: Verify fails (write succeeds but read-back doesn't match) - should return False
    read_calls.clear()
    write_calls.clear()
    api.log_messages.clear()

    async def mock_write_cid_no_update(inv_sn, cid, value, old_value=None, field_description=None):
        write_calls.append({"inverter_sn": inv_sn, "cid": cid, "value": value, "old_value": old_value, "field_description": field_description})
        # Write returns True but does NOT update cid_state, so verify read returns old value
        return True

    api.read_cid = mock_read_cid  # Restore stateful read
    api.write_cid = mock_write_cid_no_update
    cid_state[107] = "10"  # Set initial value

    result = await api.read_and_write_cid(inverter_sn, 107, "99", field_description="verify test")
    assert result is False, "Expected False when verify read doesn't match written value"
    assert len(write_calls) == 1, f"Expected 1 write call, got {len(write_calls)}"
    assert any("Failed to verify" in msg for msg in api.log_messages), "Expected verify failure log message"
    print("PASSED: read_and_write_cid returns False when verify read doesn't match")

    # Restore original methods
    api.read_cid = original_read_cid
    api.write_cid = original_write_cid
    api.read_and_write_cid = original_read_and_write_cid

    return False


async def test_write_cid():
    """Test write_cid method writes CID values with optional old_value verification"""
    print("\n=== Test: write_cid ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123456"

    # Track _execute_request calls
    execute_calls = []

    async def mock_execute_request_success(endpoint, payload):
        execute_calls.append({"endpoint": endpoint, "payload": payload})
        # Verify expected endpoint
        assert endpoint == "/v2/api/control", f"Expected /v2/api/control endpoint, got {endpoint}"

        # Return success response
        return [{"code": "0", "msg": "Success"}]

    api._execute_request = mock_execute_request_success

    # Test 1: Write without old_value verification
    result = await api.write_cid(inverter_sn, 103, "80", field_description="battery SOC")
    assert result is True, "Expected True for successful write"
    assert len(execute_calls) == 1, f"Expected 1 API call, got {len(execute_calls)}"
    assert execute_calls[0]["payload"]["inverterSn"] == inverter_sn, "Expected correct inverter SN"
    assert execute_calls[0]["payload"]["cid"] == 103, "Expected correct CID"
    assert execute_calls[0]["payload"]["value"] == "80", "Expected correct value"
    assert "yuanzhi" not in execute_calls[0]["payload"], "Expected no yuanzhi (old_value) when not provided"
    assert any("Set battery SOC on TEST123456" in msg for msg in api.log_messages), "Expected success log with field description"
    print("PASSED: write_cid writes value without old_value verification")

    # Test 2: Write with old_value verification
    execute_calls.clear()
    api.log_messages.clear()
    result = await api.write_cid(inverter_sn, 633, "35", old_value="33", field_description="storage mode")
    assert result is True, "Expected True for successful write"
    assert len(execute_calls) == 1, f"Expected 1 API call, got {len(execute_calls)}"
    assert execute_calls[0]["payload"]["yuanzhi"] == "33", "Expected old_value in yuanzhi field"
    assert execute_calls[0]["payload"]["value"] == "35", "Expected new value"
    print("PASSED: write_cid writes value with old_value verification")

    # Test 3: Write without field_description
    execute_calls.clear()
    api.log_messages.clear()
    result = await api.write_cid(inverter_sn, 104, "100")
    assert result is True, "Expected True for successful write"
    assert any(f"Set CID 104 to 100 on {inverter_sn}" in msg for msg in api.log_messages), "Expected success log without field description"
    print("PASSED: write_cid works without field_description")

    # Mock time for retry testing (do this before tests that cause retries)
    import asyncio
    import time

    original_sleep = asyncio.sleep
    original_monotonic = time.monotonic

    mock_time = [0]

    def mock_monotonic():
        mock_time[0] += 100  # Advance rapidly to exceed max_retry_time
        return mock_time[0]

    async def mock_sleep(delay):
        pass

    asyncio.sleep = mock_sleep
    time.monotonic = mock_monotonic

    # Test 4: API returns error code
    execute_calls.clear()
    api.log_messages.clear()

    async def mock_execute_request_error_code(endpoint, payload):
        # Return error response with non-zero code
        return [{"code": "1", "msg": "Invalid value"}]

    api._execute_request = mock_execute_request_error_code

    result = await api.write_cid(inverter_sn, 105, "50", field_description="test field")
    assert result is False, "Expected False when API returns error code"
    assert any("Failed to set test field" in msg for msg in api.log_messages), "Expected warning log on failure"
    print("PASSED: write_cid handles API error codes correctly")

    # Test 5: API returns missing data field
    execute_calls.clear()
    api.log_messages.clear()
    mock_time[0] = 0  # Reset time

    async def mock_execute_request_no_data(endpoint, payload):
        return None

    api._execute_request = mock_execute_request_no_data

    result = await api.write_cid(inverter_sn, 106, "60")
    assert result is False, "Expected False when API returns None data"
    print("PASSED: write_cid handles missing data field correctly")

    # Test 6: API returns non-array data
    execute_calls.clear()
    api.log_messages.clear()
    mock_time[0] = 0  # Reset time

    async def mock_execute_request_bad_format(endpoint, payload):
        return "not an array"

    api._execute_request = mock_execute_request_bad_format

    result = await api.write_cid(inverter_sn, 107, "70")
    assert result is False, "Expected False when API returns non-array data"
    print("PASSED: write_cid handles non-array data field correctly")

    # Test 7: Retry logic - fails twice then succeeds
    execute_calls.clear()
    api.log_messages.clear()
    mock_time[0] = 0  # Reset time
    call_count = [0]

    # Create new mock_monotonic for gradual time advance
    gradual_time = [0]

    def mock_monotonic_gradual():
        gradual_time[0] += 0.1
        return gradual_time[0]

    # Replace monotonic with gradual version
    time.monotonic = mock_monotonic_gradual

    async def mock_execute_request_retry(endpoint, payload):
        call_count[0] += 1
        if call_count[0] < 3:
            from solis import SolisAPIError

            raise SolisAPIError(f"API error on attempt {call_count[0]}")
        # Third attempt succeeds
        return [{"code": "0", "msg": "Success"}]

    api._execute_request = mock_execute_request_retry

    result = await api.write_cid(inverter_sn, 108, "80", field_description="retry test")
    assert result is True, f"Expected True after retries succeed, got {result}"
    assert call_count[0] == 3, f"Expected 3 attempts, got {call_count[0]}"
    assert any("retry 1" in msg for msg in api.log_messages), "Expected retry warning for attempt 1"
    assert any("retry 2" in msg for msg in api.log_messages), "Expected retry warning for attempt 2"
    print("PASSED: write_cid retries after failures and eventually succeeds")

    # Test 8: Cache is updated on success
    api.cached_values = {}  # Clear cache
    api._execute_request = mock_execute_request_success

    result = await api.write_cid(inverter_sn, 109, "90")
    assert result is True, "Expected True for successful write"
    assert inverter_sn in api.cached_values, "Expected inverter in cache"
    assert 109 in api.cached_values[inverter_sn], "Expected CID in cache"
    assert api.cached_values[inverter_sn][109] == "90", "Expected cached value to match written value"
    print("PASSED: write_cid updates cache on success")

    # Restore original sleep and monotonic
    asyncio.sleep = original_sleep
    time.monotonic = original_monotonic

    return False


async def test_decode_time_windows_v2():
    """Test decode_time_windows_v2 reads V2 split registers and decodes correctly"""
    print("\n=== Test: decode_time_windows_v2 ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123456"

    # Set up cache with V2 time window data for 6 slots
    # Slot 1: Full data with charging and discharging
    api.cached_values[inverter_sn] = {
        # Slot 1
        5948: "62",  # charge current
        5967: "45",  # discharge current
        5946: "02:00-05:30",  # charge time
        5964: "16:00-19:00",  # discharge time
        5928: "95",  # charge SOC (base + 0)
        5965: "10",  # discharge SOC
        5916: "1",  # charge enable (base + 0)
        5922: "1",  # discharge enable (base + 0)
        # Slot 2: Partial data with charge only
        5951: "30",  # charge current
        5971: "0",  # discharge current
        5949: "23:00-01:00",  # charge time
        5968: "00:00-00:00",  # discharge time (disabled)
        5929: "80",  # charge SOC (base + 1)
        5969: "0",  # discharge SOC
        5917: "1",  # charge enable (base + 1)
        5923: "0",  # discharge enable (base + 1)
        # Slot 3: Empty/disabled slot
        5954: "0",  # charge current
        5975: "0",  # discharge current
        5952: "00:00-00:00",  # charge time
        5972: "00:00-00:00",  # discharge time
        5930: "0",  # charge SOC (base + 2)
        5973: "0",  # discharge SOC
        5918: "0",  # charge enable (base + 2)
        5924: "0",  # discharge enable (base + 2)
        # Slots 4-6: Similar to slot 3 (disabled)
        5957: "0",
        5979: "0",
        5955: "00:00-00:00",
        5976: "00:00-00:00",
        5931: "0",
        5977: "0",
        5919: "0",
        5925: "0",
        5960: "0",
        5983: "0",
        5958: "00:00-00:00",
        5980: "00:00-00:00",
        5932: "0",
        5981: "0",
        5920: "0",
        5926: "0",
        5963: "0",
        5986: "0",
        5961: "00:00-00:00",
        5987: "00:00-00:00",
        5933: "0",
        5984: "0",
        5921: "0",
        5927: "0",
    }

    # Decode the time windows
    result = await api.decode_time_windows_v2(inverter_sn)

    # Verify result structure
    assert result is not None, "Expected result dict"
    assert len(result) == 6, f"Expected 6 slots, got {len(result)}"

    # Test Slot 1 - full data
    slot1 = result[1]
    assert slot1["charge_current"] == 62.0, f"Expected charge_current 62.0, got {slot1['charge_current']}"
    assert slot1["discharge_current"] == 45.0, f"Expected discharge_current 45.0, got {slot1['discharge_current']}"
    assert slot1["charge_start_time"] == "02:00", f"Expected charge_start_time '02:00', got '{slot1['charge_start_time']}'"
    assert slot1["charge_end_time"] == "05:30", f"Expected charge_end_time '05:30', got '{slot1['charge_end_time']}'"
    assert slot1["discharge_start_time"] == "16:00", f"Expected discharge_start_time '16:00', got '{slot1['discharge_start_time']}'"
    assert slot1["discharge_end_time"] == "19:00", f"Expected discharge_end_time '19:00', got '{slot1['discharge_end_time']}'"
    assert slot1["charge_soc"] == 95.0, f"Expected charge_soc 95.0, got {slot1['charge_soc']}"
    assert slot1["discharge_soc"] == 10.0, f"Expected discharge_soc 10.0, got {slot1['discharge_soc']}"
    assert slot1["charge_enable"] == 1, f"Expected charge_enable 1, got {slot1['charge_enable']}"
    assert slot1["discharge_enable"] == 1, f"Expected discharge_enable 1, got {slot1['discharge_enable']}"
    assert slot1["field_length"] == 0, "Expected field_length 0 for V2 format"
    print("PASSED: decode_time_windows_v2 correctly decodes slot 1 with full data")

    # Test Slot 2 - charge only
    slot2 = result[2]
    assert slot2["charge_current"] == 30.0, f"Expected charge_current 30.0, got {slot2['charge_current']}"
    assert slot2["discharge_current"] == 0.0, f"Expected discharge_current 0.0, got {slot2['discharge_current']}"
    assert slot2["charge_start_time"] == "23:00", f"Expected charge_start_time '23:00', got '{slot2['charge_start_time']}'"
    assert slot2["charge_end_time"] == "01:00", f"Expected charge_end_time '01:00', got '{slot2['charge_end_time']}'"
    assert slot2["discharge_start_time"] == "00:00", f"Expected discharge_start_time '00:00', got '{slot2['discharge_start_time']}'"
    assert slot2["discharge_end_time"] == "00:00", f"Expected discharge_end_time '00:00', got '{slot2['discharge_end_time']}'"
    assert slot2["charge_soc"] == 80.0, f"Expected charge_soc 80.0, got {slot2['charge_soc']}"
    assert slot2["charge_enable"] == 1, f"Expected charge_enable 1, got {slot2['charge_enable']}"
    assert slot2["discharge_enable"] == 0, f"Expected discharge_enable 0, got {slot2['discharge_enable']}"
    print("PASSED: decode_time_windows_v2 correctly decodes slot 2 with charge only")

    # Test Slot 3 - disabled slot
    slot3 = result[3]
    assert slot3["charge_current"] == 0.0, f"Expected charge_current 0.0, got {slot3['charge_current']}"
    assert slot3["discharge_current"] == 0.0, f"Expected discharge_current 0.0, got {slot3['discharge_current']}"
    assert slot3["charge_enable"] == 0, f"Expected charge_enable 0, got {slot3['charge_enable']}"
    assert slot3["discharge_enable"] == 0, f"Expected discharge_enable 0, got {slot3['discharge_enable']}"
    print("PASSED: decode_time_windows_v2 correctly decodes disabled slot 3")

    # Verify all slots exist
    for slot_num in range(1, 7):
        assert slot_num in result, f"Expected slot {slot_num} in result"
    print("PASSED: decode_time_windows_v2 creates all 6 slots")

    # Verify data is stored in charge_discharge_time_windows
    assert inverter_sn in api.charge_discharge_time_windows, "Expected inverter_sn in charge_discharge_time_windows"
    assert api.charge_discharge_time_windows[inverter_sn] == result, "Expected stored data to match result"
    print("PASSED: decode_time_windows_v2 stores data in charge_discharge_time_windows")

    # Test with missing cache data (defaults to 0)
    api2 = MockSolisAPI()
    inverter_sn2 = "TEST789"
    api2.cached_values[inverter_sn2] = {}  # Empty cache

    result2 = await api2.decode_time_windows_v2(inverter_sn2)

    # Should return all slots with default values
    assert len(result2) == 6, f"Expected 6 slots with defaults, got {len(result2)}"
    slot1_defaults = result2[1]
    assert slot1_defaults["charge_current"] == 0.0, "Expected default charge_current 0.0"
    assert slot1_defaults["discharge_current"] == 0.0, "Expected default discharge_current 0.0"
    assert slot1_defaults["charge_start_time"] == "00:00", "Expected default charge_start_time '00:00'"
    assert slot1_defaults["charge_end_time"] == "00:00", "Expected default charge_end_time '00:00'"
    assert slot1_defaults["charge_soc"] == 0.0, "Expected default charge_soc 0.0"
    assert slot1_defaults["discharge_soc"] == 0.0, "Expected default discharge_soc 0.0"
    assert slot1_defaults["charge_enable"] == 0, "Expected default charge_enable 0"
    assert slot1_defaults["discharge_enable"] == 0, "Expected default discharge_enable 0"
    print("PASSED: decode_time_windows_v2 handles missing cache with defaults")

    # Test with malformed time format (no dash)
    api3 = MockSolisAPI()
    inverter_sn3 = "TEST999"
    api3.cached_values[inverter_sn3] = {
        5948: "50",
        5967: "40",
        5946: "02:00",  # Missing dash separator
        5964: "16:00",  # Missing dash separator
        5928: "90",
        5965: "15",
        5916: "1",
        5922: "1",
    }

    result3 = await api3.decode_time_windows_v2(inverter_sn3)
    slot1_malformed = result3[1]
    # When there's no dash, the split returns single element list, so start = first element, end = default 00:00
    assert slot1_malformed["charge_start_time"] == "00:00", f"Expected '00:00' when no dash, got '{slot1_malformed['charge_start_time']}'"
    assert slot1_malformed["charge_end_time"] == "00:00", f"Expected '00:00' when no dash, got '{slot1_malformed['charge_end_time']}'"
    assert slot1_malformed["discharge_start_time"] == "00:00", f"Expected '00:00' when no dash, got '{slot1_malformed['discharge_start_time']}'"
    assert slot1_malformed["discharge_end_time"] == "00:00", f"Expected '00:00' when no dash, got '{slot1_malformed['discharge_end_time']}'"
    print("PASSED: decode_time_windows_v2 handles malformed time format")

    return False


async def test_write_time_windows_v2_mode():
    """Test write_time_windows_if_changed in V2 mode"""
    print("\n=== Test: write_time_windows_if_changed V2 mode ===")

    api = MockSolisAPI()
    api._test_v2_mode = True  # Enable V2 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Setup time windows with all fields for V2 mode
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 1,
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_enable": 0,
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "discharge_soc": 10,
            "discharge_current": 30,
        }
    }

    # Initialize cache to empty (no previous values)
    api.cached_values[inverter_sn] = {}

    # Call the function
    result = await api.write_time_windows_if_changed(inverter_sn)

    # Verify results
    assert result is True, "write_time_windows_if_changed should return True"

    # Check that read_and_write_cid was called with two-pass ordering:
    # Pass 1 (clear disabled slots):
    #   discharge: enable=0, time=00:00-00:00 (2 calls)
    # Pass 2 (write active slots):
    #   charge: enable=1, time, soc, current (4 calls)
    # = 6 calls total (disabled slots do NOT get SOC/current written)
    calls = api.read_and_write_cid_calls
    assert len(calls) == 6, f"Expected 6 calls for V2 mode (2 discharge clear + 4 charge active), got {len(calls)}"

    # Verify charge enable was written
    charge_enable_call = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_ENABLE_BASE), None)
    assert charge_enable_call is not None, "Charge enable should be written"
    assert charge_enable_call["value"] == "1", "Charge enable should be 1"

    # Verify charge time was written
    charge_time_call = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_TIME[0]), None)
    assert charge_time_call is not None, "Charge time should be written"
    assert charge_time_call["value"] == "02:00-05:00", "Charge time should be 02:00-05:00"

    # Verify charge SOC was written
    charge_soc_call = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_SOC_BASE), None)
    assert charge_soc_call is not None, "Charge SOC should be written"
    assert charge_soc_call["value"] == "100", "Charge SOC should be 100"

    # Verify charge current was written (as float string)
    charge_current_call = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_CURRENT[0]), None)
    assert charge_current_call is not None, "Charge current should be written"
    assert charge_current_call["value"] == "50.0", "Charge current should be 50.0"

    # Verify discharge enable was written
    discharge_enable_call = next((c for c in calls if c["cid"] == SOLIS_CID_DISCHARGE_ENABLE_BASE), None)
    assert discharge_enable_call is not None, "Discharge enable should be written"
    assert discharge_enable_call["value"] == "0", "Discharge enable should be 0"

    # For disabled discharge: only enable and time are cleared (SOC/current not written)
    from solis import SOLIS_CID_DISCHARGE_TIME, SOLIS_CID_DISCHARGE_SOC, SOLIS_CID_DISCHARGE_CURRENT

    discharge_time_call = next((c for c in calls if c["cid"] == SOLIS_CID_DISCHARGE_TIME[0]), None)
    assert discharge_time_call is not None, "Discharge time should be written (cleared) for disabled slot"
    assert discharge_time_call["value"] == "00:00-00:00", "Disabled discharge time should be cleared to 00:00-00:00"
    discharge_soc_call = next((c for c in calls if c["cid"] == SOLIS_CID_DISCHARGE_SOC[0]), None)
    assert discharge_soc_call is None, "Discharge SOC should NOT be written for a disabled slot"
    discharge_current_call = next((c for c in calls if c["cid"] == SOLIS_CID_DISCHARGE_CURRENT[0]), None)
    assert discharge_current_call is None, "Discharge current should NOT be written for a disabled slot"

    # Verify storage mode was set to Self-Use (non-zero charge current)
    storage_mode_calls = api.set_storage_mode_calls
    assert len(storage_mode_calls) == 1, f"Expected 1 storage mode call, got {len(storage_mode_calls)}"
    assert storage_mode_calls[0]["mode"] == "Self-Use", "Storage mode should be Self-Use for non-zero charge current"

    print("PASSED: V2 mode writes all fields and sets storage mode")
    return False


async def test_write_time_windows_v2_stale_slot_clearing():
    """Test that stale times on disabled slots are cleared (Pass 1) before the active slot is written (Pass 2).

    Scenario: slot 2 was previously active and has stale 02:00-05:30 times on the inverter
    (reflected in cache).  Slot 1 is the new active window.  The two-pass approach must send
    the slot-2 clear writes *before* the slot-1 active writes so the API never sees an
    overlap conflict.
    """
    print("\n=== Test: write_time_windows_if_changed V2 mode stale slot clearing ===")

    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    inverter_sn = "TEST_STALE"
    api.inverter_sn = [inverter_sn]

    from solis import SOLIS_CID_DISCHARGE_TIME

    # Desired state: slot 1 charge-active, everything else disabled/cleared
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 1,
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
        },
        2: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 0,
            "charge_current": 0,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 0,
            "discharge_current": 0,
        },
    }

    # Cache reflects stale inverter state: slot 2 still has old active times.
    # Slot 1 charge time is STALE (03:00-06:00 != 02:00-05:00 desired) so Pass 2 must write it,
    # giving us a concrete slot-1 active write to assert ordering against.
    api.cached_values[inverter_sn] = {
        # Slot 1 charge - enable/SOC/current already match, but time is STALE so Pass 2 must write it
        SOLIS_CID_CHARGE_ENABLE_BASE: "1",
        SOLIS_CID_CHARGE_TIME[0]: "03:00-06:00",
        SOLIS_CID_CHARGE_SOC_BASE: "100",
        SOLIS_CID_CHARGE_CURRENT[0]: "50.0",
        # Slot 1 discharge - already cleared in cache
        SOLIS_CID_DISCHARGE_ENABLE_BASE: "0",
        SOLIS_CID_DISCHARGE_TIME[0]: "00:00-00:00",
        # Slot 2 charge - STALE: was previously enabled with old times
        SOLIS_CID_CHARGE_ENABLE_BASE + 1: "1",
        SOLIS_CID_CHARGE_TIME[1]: "02:00-05:30",
        # Slot 2 discharge - already cleared
        SOLIS_CID_DISCHARGE_ENABLE_BASE + 1: "0",
        SOLIS_CID_DISCHARGE_TIME[1]: "00:00-00:00",
    }

    result = await api.write_time_windows_if_changed(inverter_sn)
    assert result is True, "write_time_windows_if_changed should return True"

    calls = api.read_and_write_cid_calls

    # Pass 1 should clear slot 2 charge (enable + time) even though slot 1 is also processed.
    # Slot 1 charge is active so Pass 1 skips it; slot 1 discharge is already clear.
    # Slot 2 charge is disabled AND stale → 2 clear writes expected.
    slot2_enable_clear = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_ENABLE_BASE + 1 and c["value"] == "0"), None)
    assert slot2_enable_clear is not None, "Pass 1 must clear stale slot 2 charge enable"

    slot2_time_clear = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_TIME[1] and c["value"] == "00:00-00:00"), None)
    assert slot2_time_clear is not None, "Pass 1 must clear stale slot 2 charge time"

    # Verify ordering: both slot-2 clears must appear before the slot-1 time write from Pass 2.
    # Narrowing to SOLIS_CID_CHARGE_TIME[0] only ensures we only match the stale time update,
    # not an enable write that might have come from Pass 1 (which doesn't write active slots).
    call_cids = [c["cid"] for c in calls]
    slot2_enable_idx = call_cids.index(SOLIS_CID_CHARGE_ENABLE_BASE + 1)
    slot2_time_idx = call_cids.index(SOLIS_CID_CHARGE_TIME[1])
    # Slot 1 time write must exist (cache was stale) and must come after both Pass-1 clears
    slot1_active_idxs = [i for i, c in enumerate(calls) if c["cid"] == SOLIS_CID_CHARGE_TIME[0]]
    assert len(slot1_active_idxs) > 0, "Pass 2 must write slot 1 charge time (stale in cache)"
    first_slot1_active = min(slot1_active_idxs)
    assert slot2_enable_idx < first_slot1_active, "Slot 2 enable clear must precede slot 1 active write"
    assert slot2_time_idx < first_slot1_active, "Slot 2 time clear must precede slot 1 active write"

    print("PASSED: V2 mode two-pass clears stale disabled slots before writing active slot")
    return False


def _discharge_slot_api(discharge_soc, recovery_soc, over_discharge_soc, inverter_sn="TEST123"):
    """Build a V2-mode MockSolisAPI with one enabled discharge slot and the given SOC limits.

    Args:
        discharge_soc: Cut-off SOC Predbat wants for the slot
        recovery_soc: Value cached for CID 7229, or None to leave it absent
        over_discharge_soc: Value cached for CID 158, or None to leave it absent
        inverter_sn: Inverter serial number to use

    Returns: The configured MockSolisAPI
    """
    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    api.inverter_sn = [inverter_sn]
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_enable": 1,
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "discharge_soc": discharge_soc,
            "discharge_current": 30,
        }
    }
    cache = {}
    if recovery_soc is not None:
        cache[SOLIS_CID_BATTERY_RECOVERY_SOC] = str(recovery_soc)
    if over_discharge_soc is not None:
        cache[SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC] = str(over_discharge_soc)
    api.cached_values[inverter_sn] = cache
    return api


def _written_soc(api, inverter_sn="TEST123"):
    """Return the value written to the discharge slot 1 cut-off SOC register, or None.

    Args:
        api: MockSolisAPI whose recorded calls should be searched
        inverter_sn: Inverter serial number the write was made against

    Returns: The written value as a string, or None if the register was not written
    """
    call = next((c for c in api.read_and_write_cid_calls if c["cid"] == SOLIS_CID_DISCHARGE_SOC[0]), None)
    return call["value"] if call else None


def _written_recovery(api):
    """Return the value written to the battery recovery SOC register, or None.

    Args:
        api: MockSolisAPI whose recorded calls should be searched

    Returns: The written value as a string, or None if the register was not written
    """
    call = next((c for c in api.read_and_write_cid_calls if c["cid"] == SOLIS_CID_BATTERY_RECOVERY_SOC), None)
    return call["value"] if call else None


async def test_discharge_soc_clamped_to_recovery_soc():
    """A discharge target below the recovery SOC is raised to it when recovery cannot be lowered.

    Reproduces issue #4702: with over-discharge at 20 the inverter holds recovery at 21 and
    silently discards a write of 20, leaving the slot on a stale cut-off.
    """
    print("\n=== Test: discharge SOC clamped to recovery SOC ===")

    api = _discharge_slot_api(discharge_soc=20, recovery_soc=21, over_discharge_soc=20)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_soc(api) == "21", f"Discharge SOC should be clamped up to 21, got {_written_soc(api)}"
    # Recovery is already at the inverter's minimum of over_discharge + 1, so must not be touched
    assert _written_recovery(api) is None, "Recovery SOC must not be written when already at its minimum"
    print("PASSED: Target of 20 clamped to recovery SOC of 21, recovery left alone")
    return False


async def test_recovery_soc_lowered_when_above_minimum():
    """A recovery SOC above over-discharge + 1 is lowered towards the target before clamping."""
    print("\n=== Test: recovery SOC lowered when above its minimum ===")

    # Recovery sits at 50 but over-discharge is 20, so the inverter would accept 21
    api = _discharge_slot_api(discharge_soc=20, recovery_soc=50, over_discharge_soc=20)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_recovery(api) == "21", f"Recovery SOC should be lowered to 21, got {_written_recovery(api)}"
    assert _written_soc(api) == "21", f"Discharge SOC should then be 21, got {_written_soc(api)}"
    print("PASSED: Recovery lowered 50 -> 21 and discharge SOC written as 21 rather than a stale 50")
    return False


async def test_recovery_soc_lowered_to_target_when_reachable():
    """When the target sits above over-discharge + 1 the recovery SOC drops to the target exactly."""
    print("\n=== Test: recovery SOC lowered to the target itself ===")

    # Target 30 is comfortably above the inverter minimum of 11, so no clamping is needed
    api = _discharge_slot_api(discharge_soc=30, recovery_soc=45, over_discharge_soc=10)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_recovery(api) == "30", f"Recovery SOC should be lowered to the target 30, got {_written_recovery(api)}"
    assert _written_soc(api) == "30", f"Discharge SOC should be the unclamped target 30, got {_written_soc(api)}"
    print("PASSED: Recovery lowered to the target so no capacity is given up")
    return False


async def test_discharge_soc_unchanged_above_recovery():
    """A target already at or above the recovery SOC is written through untouched."""
    print("\n=== Test: discharge SOC above recovery SOC is untouched ===")

    api = _discharge_slot_api(discharge_soc=40, recovery_soc=21, over_discharge_soc=20)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_soc(api) == "40", f"Discharge SOC should stay at 40, got {_written_soc(api)}"
    assert _written_recovery(api) is None, "Recovery SOC must not be written when the target is already reachable"
    print("PASSED: Reachable target written unchanged with no recovery write")
    return False


async def test_discharge_soc_unclamped_when_recovery_unknown():
    """With no cached recovery SOC the target is written as-is rather than guessed at."""
    print("\n=== Test: discharge SOC unclamped when recovery SOC is unknown ===")

    api = _discharge_slot_api(discharge_soc=20, recovery_soc=None, over_discharge_soc=20)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_soc(api) == "20", f"Discharge SOC should be the raw target 20, got {_written_soc(api)}"
    assert _written_recovery(api) is None, "Recovery SOC must not be written when its value is unknown"
    print("PASSED: Unknown recovery SOC leaves the target untouched")
    return False


async def test_recovery_soc_not_lowered_below_inverter_minimum():
    """Recovery is never driven below over-discharge + 1, which the inverter refuses."""
    print("\n=== Test: recovery SOC floored at over-discharge + 1 ===")

    # Target of 5 is below the inverter minimum of 21, so recovery stops at 21 and the target clamps
    api = _discharge_slot_api(discharge_soc=5, recovery_soc=40, over_discharge_soc=20)
    assert await api.write_time_windows_if_changed("TEST123") is True, "write_time_windows_if_changed should succeed"

    assert _written_recovery(api) == "21", f"Recovery SOC should stop at over-discharge + 1 = 21, got {_written_recovery(api)}"
    assert _written_soc(api) == "21", f"Discharge SOC should be clamped to 21, got {_written_soc(api)}"
    print("PASSED: Recovery floored at 21 and the target clamped to match")
    return False


async def test_implausible_recovery_soc_falls_back_to_inverter_minimum():
    """A recovery SOC reading that cannot be right is replaced by over-discharge + 1 (issue #5187).

    Most of the fleet reports 0, 1, the over-discharge SOC itself or 65521 for CID 7229. Taken at
    face value any of those let a target at the over-discharge SOC through unclamped, which the
    inverter refuses, so the slot kept a stale cut-off of 40-50%. The fallback is never written
    back to the inverter, since the reading it would be verified against is the one that is wrong.
    """
    print("\n=== Test: implausible recovery SOC falls back to over-discharge + 1 ===")

    # (description, discharge target, recovery reading, over-discharge, expected SOC write)
    cases = [
        ("recovery reads 0", 12, 0, 12, "13"),
        ("recovery reads the over-discharge SOC", 15, 15, 15, "16"),
        ("recovery reads 65521", 10, 65521, 10, "11"),
        ("recovery reads 0 but the target is reachable anyway", 40, 0, 12, "40"),
        ("recovery reads 65521 and over-discharge is unknown", 20, 65521, None, "20"),
    ]
    for description, target, recovery, over_discharge, expected in cases:
        api = _discharge_slot_api(discharge_soc=target, recovery_soc=recovery, over_discharge_soc=over_discharge)
        assert await api.write_time_windows_if_changed("TEST123") is True, f"{description}: write_time_windows_if_changed should succeed"
        assert _written_soc(api) == expected, f"{description}: discharge SOC should be {expected}, got {_written_soc(api)}"
        assert _written_recovery(api) is None, f"{description}: an implausible recovery SOC must not be written back, got {_written_recovery(api)}"

    print("PASSED: Implausible recovery SOC readings clamp to over-discharge + 1 without being written")
    return False


def _rated_inverter_api(inverter_sn="TEST123", power=3.6):
    """Build a V2-mode MockSolisAPI for a 3.6kW inverter whose battery limits read 100A, as in issue #5187.

    Args:
        inverter_sn: Inverter serial number to use
        power: inverterDetail power in kW, or None to leave the inverter size unknown

    Returns: The configured MockSolisAPI, with an enabled discharge slot 1 asking for 100A
    """
    api = _discharge_slot_api(discharge_soc=40, recovery_soc=21, over_discharge_soc=20, inverter_sn=inverter_sn)
    api.charge_discharge_time_windows[inverter_sn][1]["discharge_current"] = 100
    api.cached_values[inverter_sn][SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT] = "100"
    api.cached_values[inverter_sn][SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT] = "100"
    if power is not None:
        api.inverter_details[inverter_sn] = {"power": power, "powerStr": "kW"}
    return api


def _written_value(api, cid):
    """Return the last value written to a CID, or None if it was not written.

    Args:
        api: MockSolisAPI whose recorded calls should be searched
        cid: CID to look for

    Returns: The written value as a string, or None
    """
    values = [c["value"] for c in api.read_and_write_cid_calls if c["cid"] == cid]
    return values[-1] if values else None


def test_get_rated_current():
    """The rated current is the inverter size over the nominal pack voltage, floored to whole amps."""
    print("\n=== Test: get_rated_current ===")

    sn = "TEST123"
    # (description, inverterDetail, expected amps)
    cases = [
        ("3.6kW on a 48V pack", {"power": 3.6, "powerStr": "kW"}, 75.0),
        ("3.6kW on a 16S pack", {"power": "3.6", "powerStr": "kW", "batteryAcvSet": 56.8}, 70.0),
        ("size reported in watts", {"power": 3600, "powerStr": "W"}, 75.0),
        ("unit missing, taken as kW", {"power": 3.6}, 75.0),
        ("size missing", {}, None),
        ("size zero", {"power": 0, "powerStr": "kW"}, None),
        ("size not a number", {"power": "junk", "powerStr": "kW"}, None),
        ("unrecognised unit", {"power": 3.6, "powerStr": "kVA"}, None),
    ]
    for description, detail, expected in cases:
        api = MockSolisAPI()
        api.inverter_details[sn] = detail
        rated = api.get_rated_current(sn)
        assert rated == expected, f"{description}: expected {expected}, got {rated}"

    print("PASSED: Rated current derived from inverter size and nominal voltage")
    return False


async def test_v2_slot_currents_capped_at_inverter_rating():
    """A V2 slot current is never written above what the inverter can deliver (issue #5187).

    The battery limit (CID 7226) reads 100A, but on a 3.6kW inverter at 48V the most it can move is
    75A; the inverter refused 100A every minute and left the slot at 0A instead.
    """
    print("\n=== Test: V2 slot currents capped at the inverter rating ===")

    sn = "TEST123"
    api = _rated_inverter_api(inverter_sn=sn)
    api.cached_values[sn][SOLIS_CID_DISCHARGE_CURRENT[0]] = "0"
    assert await api.write_time_windows_if_changed(sn) is True, "write_time_windows_if_changed should succeed"
    assert _written_value(api, SOLIS_CID_DISCHARGE_CURRENT[0]) == "75.0", f"Discharge current should be capped at 75.0A, got {_written_value(api, SOLIS_CID_DISCHARGE_CURRENT[0])}"
    assert any("Slot current limits for TEST123" in m and "discharge 75.0A from the rated current" in m for m in api.log_messages), "The cap and what set it should be logged"

    # The same cap applies to a charge slot
    api = _rated_inverter_api(inverter_sn=sn)
    api.cached_values[sn][SOLIS_CID_CHARGE_CURRENT[0]] = "0"
    slot = api.charge_discharge_time_windows[sn][1]
    slot.update({"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_current": 100, "discharge_enable": 0})
    assert await api.write_time_windows_if_changed(sn) is True, "write_time_windows_if_changed should succeed"
    assert _written_value(api, SOLIS_CID_CHARGE_CURRENT[0]) == "75.0", f"Charge current should be capped at 75.0A, got {_written_value(api, SOLIS_CID_CHARGE_CURRENT[0])}"

    # The windows Predbat asked for are left as they were, only the write is capped
    assert api.charge_discharge_time_windows[sn][1]["charge_current"] == 100, "The requested current must not be rewritten in the local windows"

    print("PASSED: 100A requests written as 75A on a 3.6kW inverter")
    return False


async def test_v1_slot_currents_capped_at_inverter_rating():
    """The V1 path encodes capped currents into CID 103 as well."""
    print("\n=== Test: V1 slot currents capped at the inverter rating ===")

    sn = "TEST123"
    api = MockSolisAPI()
    api._test_v2_mode = False
    api._mock_storage_mode = True
    api.inverter_sn = [sn]
    api.inverter_details[sn] = {"power": 3.6, "powerStr": "kW"}
    windows = {}
    for slot in range(1, 4):
        windows[slot] = {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_current": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_current": 0,
            "field_length": 18,
        }
    windows[1].update({"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_current": 100, "discharge_current": 100})
    api.charge_discharge_time_windows[sn] = windows
    api.cached_values[sn] = {}
    # Outside the window, so the in-slot SOC handling cannot zero a current either way
    api._test_now_utc_exact = datetime(2026, 9, 21, 12, 0, tzinfo=api.local_tz)

    assert await api.write_time_windows_if_changed(sn) is True, "write_time_windows_if_changed should succeed"
    encoded = _written_value(api, SOLIS_CID_CHARGE_DISCHARGE_SETTINGS)
    assert encoded is not None, "CID 103 should be written"
    assert encoded.startswith("75,75,02:00,05:00,"), f"Slot 1 currents should be encoded as 75A, got {encoded}"

    print("PASSED: V1 currents encoded at the 75A rating")
    return False


def _parallel_api(slave_current=135, slave_enable=1, group=True, group_max=270.0, probed=270.0):
    """A V2 MockSolisAPI for the issue #5556 pair: two 6kW inverters in parallel on 51.2V, each reading 135A battery limits.

    Both are planned to discharge 135A in slot 1; MASTER's slot current is the one the pair shares.
    probed is MASTER's measured slot ceiling (None for none), recorded as probed against the group limit.
    """
    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    master, slave = "MASTER01", "SLAVE01"
    api.inverter_sn = [slave, master]
    for sn, current, enable in ((master, 135, 1), (slave, slave_current, slave_enable)):
        api.inverter_details[sn] = {"power": 6, "powerStr": "kW", "batteryAcvSet": 57.6}
        api.cached_values[sn] = {SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "135", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "135", SOLIS_CID_DISCHARGE_CURRENT[0]: "0"}
        api.charge_discharge_time_windows[sn] = {
            1: {
                "charge_enable": 0,
                "charge_start_time": "00:00",
                "charge_end_time": "00:00",
                "charge_soc": 100,
                "charge_current": 0,
                "discharge_enable": enable,
                "discharge_start_time": "16:00",
                "discharge_end_time": "19:00",
                "discharge_soc": 20,
                "discharge_current": current,
            }
        }
    if group:
        api.parallel_slaves = api.parse_parallel_slaves({master: slave})
        api.parallel_slot_current_max = group_max
    if probed is not None:
        upper = group_max if group and group_max else 135.0
        api.slot_current_probed[master] = {"charge": probed, "discharge": probed, "probed_at": "2026-11-01T00:00:00+00:00", "upper": {"charge": upper, "discharge": upper}}
        # The slave's slots take its full 135A on its own, as the master's did before it led a group
        api.slot_current_probed[slave] = {"charge": 135.0, "discharge": 135.0, "probed_at": "2026-11-01T00:00:00+00:00"}
    return api, master, slave


def _written_for(api, sn, cid):
    """The last value written to cid on inverter sn, or None."""
    values = [c["value"] for c in api.read_and_write_cid_calls if c["cid"] == cid and c["inverter_sn"] == sn]
    return values[-1] if values else None


async def test_parallel_master_writes_the_group_current():
    """Issue #5556: a parallel master's slot current is shared by the group, so it is written with every member's share."""
    print("\n=== Test: parallel master writes the group's slot current ===")
    failed = False
    cid = SOLIS_CID_DISCHARGE_CURRENT[0]

    # Full rate on both: the master's slot gets 270A, which the pair shares as 135A each; the slave keeps its own 135A
    api, master, slave = _parallel_api()
    for sn in api.inverter_sn:
        assert await api.write_time_windows_if_changed(sn) is True
    if _written_for(api, master, cid) != "270.0" or _written_for(api, slave, cid) != "135.0":
        print(f"ERROR: expected master 270.0A and slave 135.0A, got {_written_for(api, master, cid)} and {_written_for(api, slave, cid)}")
        failed = True
    if not any("Slot current limits for MASTER01 for its parallel group with SLAVE01" in m and "solis_parallel_slot_current_max 270.0A" in m for m in api.log_messages):
        print(f"ERROR: the group limits should be logged, got {[m for m in api.log_messages if 'Slot current limits' in m]}")
        failed = True

    # A part rate is summed too, rather than halved
    api, master, slave = _parallel_api(slave_current=50)
    api.charge_discharge_time_windows[master][1]["discharge_current"] = 50
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, cid) != "100.0":
        print(f"ERROR: two 50A shares should write 100.0A on the master, got {_written_for(api, master, cid)}")
        failed = True

    # A slave whose slot is not discharging adds nothing
    api, master, slave = _parallel_api(slave_enable=0)
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, cid) != "135.0":
        print(f"ERROR: an idle slave should add nothing, got {_written_for(api, master, cid)}")
        failed = True

    # The total never goes past the group limit the user set
    api, master, slave = _parallel_api(group_max=200.0, probed=200.0)
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, cid) != "200.0":
        print(f"ERROR: the group total should be capped at 200.0A, got {_written_for(api, master, cid)}")
        failed = True

    # Without solis_parallel_slot_current_max the master's own 135A limit still binds - nothing is assumed about the bank
    api, master, slave = _parallel_api(group_max=None, probed=135.0)
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, cid) != "135.0":
        print(f"ERROR: without a group limit the master's own cap should bind, got {_written_for(api, master, cid)}")
        failed = True

    # Without solis_parallel_slaves nothing changes
    api, master, slave = _parallel_api(group=False, probed=135.0)
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, cid) != "135.0":
        print(f"ERROR: an ungrouped inverter writes its own current, got {_written_for(api, master, cid)}")
        failed = True

    # Each member is still planned at its own rate: the group limit only applies to the slot write
    api, master, slave = _parallel_api()
    planned = api.slot_power_limits(master)
    if planned != api.slot_power_limits(slave) or planned["discharge"] != int(135 * api.get_nominal_voltage(master)):
        print(f"ERROR: the master should be planned at its own 135A, got {planned} against the slave's {api.slot_power_limits(slave)}")
        failed = True

    if not failed:
        print("PASSED: parallel master writes the group's slot current")
    return failed


def test_parallel_config_parsing():
    """solis_parallel_slaves and solis_parallel_slot_current_max are read leniently, and a bad value is warned about and ignored."""
    print("\n=== Test: parallel group configuration ===")
    failed = False
    api = MockSolisAPI()
    cases = [
        ({"MASTER01": "SLAVE01"}, {"MASTER01": ["SLAVE01"]}),
        ({"MASTER01": ["SLAVE01", "SLAVE02"]}, {"MASTER01": ["SLAVE01", "SLAVE02"]}),
        ({1234567: 7654321}, {"1234567": ["7654321"]}),
        ({"MASTER01": "master01"}, {}),
        (None, {}),
    ]
    for value, expected in cases:
        got = api.parse_parallel_slaves(value)
        if got != expected:
            print(f"ERROR: parse_parallel_slaves({value!r}) gave {got}, expected {expected}")
            failed = True
    if api.parse_parallel_slaves(["SLAVE01"]) != {} or not any("solis_parallel_slaves must map" in m for m in api.log_messages):
        print("ERROR: a list instead of a mapping should be warned about and ignored")
        failed = True
    for value, expected in ((270, 270.0), ("270", 270.0), (None, None), (0, None), ("lots", None)):
        got = api.parse_parallel_slot_current_max(value)
        if got != expected:
            print(f"ERROR: parse_parallel_slot_current_max({value!r}) gave {got}, expected {expected}")
            failed = True

    # A slave that is not one of the inverters is left out, warned about once; serials match ignoring case
    api, master, slave = _parallel_api()
    api.parallel_slaves = api.parse_parallel_slaves({"master01": ["slave01", "MISSING9"]})
    for _ in range(2):
        found = api.parallel_group_slaves(master)
    if found != [slave] or len([m for m in api.log_messages if "MISSING9" in m]) != 1:
        print(f"ERROR: expected [{slave}] and one warning about MISSING9, got {found} and {[m for m in api.log_messages if 'MISSING9' in m]}")
        failed = True
    if api.parallel_group_slaves(slave) != []:
        print("ERROR: a slave is not a master of anything")
        failed = True

    if not failed:
        print("PASSED: parallel group configuration")
    return failed


async def test_parallel_group_edges():
    """Issue #5556 edges: charging is summed too, a slave listed twice counts once, the decoded share is split, and the 0A rule and V1 see the group."""
    print("\n=== Test: parallel group edges ===")
    failed = False

    # Charging is summed the same way as discharging
    api, master, slave = _parallel_api()
    for sn in (master, slave):
        api.charge_discharge_time_windows[sn][1].update({"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_current": 120, "discharge_enable": 0})
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, SOLIS_CID_CHARGE_CURRENT[0]) != "240.0":
        print(f"ERROR: two 120A charge shares should write 240.0A, got {_written_for(api, master, SOLIS_CID_CHARGE_CURRENT[0])}")
        failed = True

    # A slave listed twice, in any case, is counted once
    api, master, slave = _parallel_api(group_max=400.0, probed=400.0)
    api.parallel_slaves = api.parse_parallel_slaves({master: [slave, slave.lower()]})
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) != "270.0":
        print(f"ERROR: a duplicated slave should count once, got {_written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])}")
        failed = True

    # After a restart the master's register holds the group's total; its own share is that less the slave's enabled
    # current, so the first write finds nothing to change - with equal shares, unequal ones, or an idle slave
    for master_register, slave_register, slave_enable, expected in (("270", "135", "1", 135.0), ("185", "50", "1", 135.0), ("135", "50", "0", 135.0)):
        api, master, slave = _parallel_api()
        for sn, register in ((master, master_register), (slave, slave_register)):
            api.cached_values[sn][SOLIS_CID_DISCHARGE_CURRENT[0]] = register
            api.cached_values[sn][SOLIS_CID_DISCHARGE_ENABLE_BASE] = "1" if sn == master else slave_enable
            api.cached_values[sn][SOLIS_CID_DISCHARGE_TIME[0]] = "16:00-19:00"
        # Slaves first, as run_cycle() decodes them
        await api.decode_time_windows_v2(slave)
        await api.decode_time_windows_v2(master)
        share = api.charge_discharge_time_windows[master][1]["discharge_current"]
        if share != expected:
            print(f"ERROR: master register {master_register}A with the slave at {slave_register}A (enable {slave_enable}) should decode a {expected}A share, got {share}")
            failed = True
        assert await api.write_time_windows_if_changed(master) is True
        if _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) is not None:
            print(f"ERROR: an unchanged schedule (master {master_register}A, slave {slave_register}A) should not be rewritten, wrote {_written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])}")
            failed = True

    # A slave not yet decoded counts for nothing either way: the master keeps the register's value, and writing it back changes nothing
    api, master, slave = _parallel_api()
    api.charge_discharge_time_windows.pop(slave)
    api.cached_values[master].update({SOLIS_CID_DISCHARGE_CURRENT[0]: "185", SOLIS_CID_DISCHARGE_ENABLE_BASE: "1", SOLIS_CID_DISCHARGE_TIME[0]: "16:00-19:00"})
    await api.decode_time_windows_v2(master)
    if api.charge_discharge_time_windows[master][1]["discharge_current"] != 185.0:
        print(f"ERROR: with the slave not yet decoded the master should keep 185A, got {api.charge_discharge_time_windows[master][1]['discharge_current']}")
        failed = True
    assert await api.write_time_windows_if_changed(master) is True
    if _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) is not None:
        print(f"ERROR: with the slave not yet decoded the master's 185A should not be rewritten, wrote {_written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])}")
        failed = True

    # The first poll decodes parallel masters after their slaves, whatever order the inverters are listed in
    api, master, slave = _parallel_api()
    api.inverter_sn = [master, slave]
    if api.inverters_masters_last() != [slave, master]:
        print(f"ERROR: a parallel master should come after its slave, got {api.inverters_masters_last()}")
        failed = True

    # With the master's own charge share at 0A but the slave charging, the group is charging: not the 0A Feed-in rule
    api, master, slave = _parallel_api()
    api.charge_discharge_time_windows[master][1].update({"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_current": 0, "discharge_enable": 0})
    api.charge_discharge_time_windows[slave][1].update({"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_current": 120, "discharge_enable": 0})
    assert await api.write_time_windows_if_changed(master) is True
    modes = [c["mode"] for c in api.set_storage_mode_calls if c["inverter_sn"] == master]
    if modes != ["Self-Use"]:
        print(f"ERROR: the master should stay in Self-Use while the group charges, got {modes}")
        failed = True

    # In V1 mode the group is not applied, and that is warned about once
    api, master, slave = _parallel_api()
    api._test_v2_mode = False
    api._test_now_utc_exact = datetime(2026, 11, 1, 12, 0, tzinfo=api.local_tz)
    for _ in range(2):
        await api.write_time_windows_if_changed(master)
    if len([m for m in api.log_messages if "is not in TOU V2 mode" in m]) != 1:
        print(f"ERROR: expected one V1 warning, got {[m for m in api.log_messages if 'TOU V2' in m]}")
        failed = True

    # A bad group limit is ignored
    for value in ("inf", "nan", True):
        if api.parse_parallel_slot_current_max(value) is not None:
            print(f"ERROR: {value!r} should not be taken as a group limit")
            failed = True

    if not failed:
        print("PASSED: parallel group edges")
    return failed


# Parallel slave folding: a master/slave pair on one battery bank, both reporting it
_PARALLEL_SETTINGS_PV = ("pv_today", "pv_power")


def _parallel_fold_api(details=None, slaves=None, automatic=True):
    """A MockSolisAPI holding a parallel pair, MASTER01 and SLAVE01, both with a battery and 8kW each; solis_parallel_slaves maps MASTER01 to SLAVE01 unless slaves says otherwise."""
    api = MockSolisAPI()
    api.automatic = automatic
    master, slave = "MASTER01", "SLAVE01"
    api.inverter_sn = [master, slave]
    api.inverter_details = details if details is not None else {master: dict(_DETAIL_WITH_BATTERY, power=8, powerStr="kW"), slave: dict(_DETAIL_WITH_BATTERY, power=8, powerStr="kW")}
    api.parallel_slaves = api.parse_parallel_slaves({master: slave} if slaves is None else slaves)
    return api, master, slave


def _capture_fold(api):
    """The previous automatic configuration of api, logging its lines: (whether it bound anything, {setting: value bound})."""
    recorded = api._legacy_bindings(log=api.log)
    return bool(recorded), recorded


def test_parallel_slave_folded_into_master():
    """A slave in solis_parallel_slaves is left out of every battery, meter and control arg, the master standing for the group; both stay in the PV totals."""
    print("\n=== Test: parallel slave folded into its master ===")
    api, master, slave = _parallel_fold_api()
    result, recorded = _capture_fold(api)
    assert result is True, result
    assert recorded["num_inverters"] == 1, recorded["num_inverters"]
    assert recorded["inverter_type"] == ["SolisCloud"], recorded["inverter_type"]
    for setting, value in recorded.items():
        if not isinstance(value, list):
            continue
        if setting in _PARALLEL_SETTINGS_PV:
            assert value == [f"sensor.predbat_solis_{master.lower()}_{'pv_energy_total' if setting == 'pv_today' else 'pv_power'}", f"sensor.predbat_solis_{slave.lower()}_{'pv_energy_total' if setting == 'pv_today' else 'pv_power'}"], (setting, value)
        else:
            assert len(value) == 1, (setting, value)
            assert slave.lower() not in str(value), (setting, value)
    for setting in ("soc_percent", "battery_scaling", "battery_power", "grid_power", "battery_voltage", "load_today", "load_power", "import_today", "export_today", "charge_rate", "inverter_limit", "battery_rate_max", "export_limit"):
        assert master.lower() in recorded[setting][0], (setting, recorded[setting])
    folded_logs = [m for m in api.log_messages if "share the battery of master" in m]
    assert len(folded_logs) == 1 and slave in folded_logs[0] and master in folded_logs[0], folded_logs
    # The count is logged after the fold, and the folded slave is not called an inverter with no battery
    assert "Solis API: Configuring Predbat for 1 inverter(s) with batteries" in api.log_messages, [m for m in api.log_messages if "Configuring" in m]
    assert not any("with no battery" in m for m in api.log_messages), [m for m in api.log_messages if "no battery" in m]

    # Serials match ignoring case, and an all-digit serial written unquoted still matches
    api, master, slave = _parallel_fold_api(slaves={"master01": ["slave01"]})
    _, recorded = _capture_fold(api)
    assert recorded["num_inverters"] == 1, recorded["num_inverters"]
    print("PASSED: parallel slave folded into its master")
    return False


def test_parallel_slave_unchanged_without_setting():
    """Without solis_parallel_slaves both battery inverters are configured, exactly as before."""
    print("\n=== Test: parallel pair without solis_parallel_slaves ===")
    api, master, slave = _parallel_fold_api(slaves={})
    _, recorded = _capture_fold(api)
    assert recorded["num_inverters"] == 2, recorded["num_inverters"]
    assert recorded["battery_power"] == [f"sensor.predbat_solis_{master.lower()}_battery_power", f"sensor.predbat_solis_{slave.lower()}_battery_power"], recorded["battery_power"]
    assert recorded["soc_percent"] == [f"sensor.predbat_solis_{master.lower()}_battery_soc", f"sensor.predbat_solis_{slave.lower()}_battery_soc"], recorded["soc_percent"]
    assert not any("share the battery of master" in m for m in api.log_messages), api.log_messages
    assert api.folded_parallel_slaves() == {}
    print("PASSED: parallel pair without solis_parallel_slaves")
    return False


def test_parallel_slave_kept_when_master_has_no_battery():
    """A slave whose master is missing, or is not a battery inverter Predbat configures, keeps its own battery, with a warning; one whose master's details are not read yet waits for them."""
    print("\n=== Test: parallel slave kept without a battery master ===")
    # The master reports no battery
    api, master, slave = _parallel_fold_api(details={"MASTER01": dict(_DETAIL_NO_BATTERY), "SLAVE01": dict(_DETAIL_WITH_BATTERY)})
    result, recorded = _capture_fold(api)
    assert result is True and recorded["num_inverters"] == 1, (result, recorded.get("num_inverters"))
    assert recorded["battery_power"] == [f"sensor.predbat_solis_{slave.lower()}_battery_power"], recorded["battery_power"]
    warnings = [m for m in api.log_messages if m.startswith("Warn:") and "keep their own battery" in m]
    assert len(warnings) == 1 and "is not a battery inverter" in warnings[0] and slave in warnings[0], warnings

    # The master is not one of the inverters at all
    api, master, slave = _parallel_fold_api(slaves={"OTHER99": "SLAVE01"})
    _, recorded = _capture_fold(api)
    assert recorded["num_inverters"] == 2, recorded["num_inverters"]
    warnings = [m for m in api.log_messages if "keep their own battery" in m]
    assert len(warnings) == 1 and "is not one of the inverters" in warnings[0], warnings
    assert api.folded_parallel_slaves() == {}

    # The master's details have not been read yet: retried rather than configuring the slave on its own
    api, master, slave = _parallel_fold_api(details={"SLAVE01": dict(_DETAIL_WITH_BATTERY)})
    result, recorded = _capture_fold(api)
    assert result is False and "num_inverters" not in recorded, (result, recorded)
    assert any("details not read yet, will retry" in m for m in api.log_messages), api.log_messages

    # ...but an unread master whose slave has no battery decides nothing, so the rest of the fleet is configured now
    api, master, slave = _parallel_fold_api(details={"SLAVE01": dict(_DETAIL_NO_BATTERY), "OTHER01": dict(_DETAIL_WITH_BATTERY)})
    api.inverter_sn = [master, slave, "OTHER01"]
    result, recorded = _capture_fold(api)
    assert result is True and recorded["num_inverters"] == 1, (result, recorded.get("num_inverters"))
    assert recorded["battery_power"] == ["sensor.predbat_solis_other01_battery_power"], recorded["battery_power"]
    assert not any("will retry" in m for m in api.log_messages), api.log_messages
    print("PASSED: parallel slave kept without a battery master")
    return False


async def test_parallel_folded_master_stands_for_the_group():
    """With the slave folded, the master is planned at the group's slot caps and sized with the group's power, its slot carries its own current alone, and the slave is never written to."""
    print("\n=== Test: folded parallel master stands for the group ===")
    # The issue #5556 pair: the master's 270A slot is the group's
    api, master, slave = _parallel_api()
    api.automatic = True
    for sn in (master, slave):
        api.inverter_details[sn].update(_DETAIL_WITH_BATTERY)
    assert api.is_folded_parallel_slave(slave) and not api.is_folded_parallel_slave(master)
    assert api.folded_slaves_of(master) == [slave] and api.folded_slaves_of(slave) == []
    voltage = api.get_nominal_voltage(master)
    planned = api.slot_power_limits(master)
    assert planned["discharge"] == int(270 * voltage), planned

    # The master's planned current is already the group's, so the slave's enabled slot adds nothing
    api.charge_discharge_time_windows[master][1]["discharge_current"] = 270
    assert await api.write_time_windows_if_changed(master) is True
    assert _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) == "270.0", _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])
    assert api.parallel_master_share(master, 1, "discharge", "270") == 270.0

    # The group's inverter size, converted to the master's unit
    assert api.parallel_group_inverter_size(master) == 12.0, api.parallel_group_inverter_size(master)
    api.inverter_details[slave]["power"], api.inverter_details[slave]["powerStr"] = 6000, "W"
    assert api.parallel_group_inverter_size(master) == 12.0, api.parallel_group_inverter_size(master)
    api.inverter_details[slave]["power"] = None
    assert api.parallel_group_inverter_size(master) is None
    api.inverter_details[slave]["power"] = 6
    api.inverter_details[slave]["powerStr"] = "kW"
    await api.publish_entities()
    assert api.dashboard_items[f"sensor.predbat_solis_{master.lower()}_inverter_size"]["state"] == 12.0, api.dashboard_items[f"sensor.predbat_solis_{master.lower()}_inverter_size"]
    assert api.dashboard_items[f"sensor.predbat_solis_{slave.lower()}_inverter_size"]["state"] == 6, api.dashboard_items[f"sensor.predbat_solis_{slave.lower()}_inverter_size"]

    # A hand-written apps.yaml (no solis_automatic) folds nothing: each member is planned and summed as before (issue #5556)
    api, master, slave = _parallel_api()
    for sn in (master, slave):
        api.inverter_details[sn].update(_DETAIL_WITH_BATTERY)
    assert not api.is_folded_parallel_slave(slave) and api.folded_slaves_of(master) == []
    assert api.slot_power_limits(master)["discharge"] == int(135 * voltage)
    assert await api.write_time_windows_if_changed(master) is True
    assert _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) == "270.0", _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])

    # The run loop never writes to, resets, probes or startup-resets a folded slave
    api = _make_run_api(configured_sns=[master, slave], control_enable=True, automatic=True)
    api.inverter_sn = [master, slave]
    api.inverter_details = {master: dict(_DETAIL_WITH_BATTERY), slave: dict(_DETAIL_WITH_BATTERY)}
    api.parallel_slaves = api.parse_parallel_slaves({master: slave})
    probed = []

    async def mock_probe(sn):
        """Record which inverters the probe is asked about."""
        probed.append(sn)

    api.ensure_slot_current_probed = mock_probe
    api.automatic_config_done = True
    assert await api.run(60, False) is True
    assert api.write_time_windows_calls == [master], api.write_time_windows_calls
    assert api.reset_charge_windows_calls == [master], api.reset_charge_windows_calls
    assert probed == [master], probed

    # Nor does the first run's startup register reset
    api = _make_run_api(configured_sns=[master, slave], control_enable=True, automatic=True)
    api.inverter_details = {master: dict(_DETAIL_WITH_BATTERY), slave: dict(_DETAIL_WITH_BATTERY)}
    api.parallel_slaves = api.parse_parallel_slaves({master: slave})

    async def mock_get_inverter_list():
        """Both inverters of the pair."""
        return [{"sn": master}, {"sn": slave}]

    api.get_inverter_list = mock_get_inverter_list
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
    assert api.startup_reset_registers_calls == [master], api.startup_reset_registers_calls
    assert api.write_time_windows_calls == [master], api.write_time_windows_calls
    print("PASSED: folded parallel master stands for the group")
    return False


def test_parallel_pv_only_slave_not_folded():
    """A slave with no battery is not a share of the bank: it is not folded, and its AC rating is not added to the master's inverter_size."""
    print("\n=== Test: PV-only parallel slave not folded ===")
    api, master, slave = _parallel_fold_api(details={"MASTER01": dict(_DETAIL_WITH_BATTERY, power=8, powerStr="kW"), "SLAVE01": dict(_DETAIL_NO_BATTERY, power=6, powerStr="kW")})
    assert api.folded_parallel_slaves() == {}, api.folded_parallel_slaves()
    assert api.folded_slaves_of(master) == [] and not api.is_folded_parallel_slave(slave)
    assert api.parallel_group_inverter_size(master) == 8.0, api.parallel_group_inverter_size(master)
    _, recorded = _capture_fold(api)
    assert recorded["num_inverters"] == 1 and recorded["pv_power"][1] == "sensor.predbat_solis_slave01_pv_power", recorded
    assert not any("share the battery of master" in m for m in api.log_messages), api.log_messages
    print("PASSED: PV-only parallel slave not folded")
    return False


def _record_opt_in(api, answer=True):
    """Replace api's coordinator calls with recorders: allow_automatic_config() answers answer. Returns the record."""
    calls = {"allow": [], "refresh": 0, "set_arg_auto": 0}

    def allow(**options):
        """Record the opt-in options."""
        calls["allow"].append(options)
        return answer

    def refresh():
        """Count a report filed."""
        calls["refresh"] += 1

    def set_arg_auto(*args, **kwargs):
        """Count a write the component made itself."""
        calls["set_arg_auto"] += 1

    api.allow_automatic_config = allow
    api.refresh_discovery = refresh
    api.set_arg_auto = set_arg_auto
    return calls


def test_solis_automatic_config_opts_in():
    """automatic_config() opts in to the coordinator with Solis's options, files its report and writes no arg itself."""
    api = _solis_fleet()
    api.automatic = True
    calls = _record_opt_in(api)
    assert asyncio.run(api.automatic_config()) is True
    assert calls["allow"] == [{"skip_settings": (), "keep_user_settings": ("export_limit",), "include_pv_only": True}], calls["allow"]
    assert calls["refresh"] == 1 and calls["set_arg_auto"] == 0, calls
    return False


def test_solis_automatic_config_pv_load_ignore_skips():
    """solis_cloud_pv_load_ignore leaves load_today, pv_today, load_power and pv_power to apps.yaml."""
    api = _solis_fleet()
    api.automatic = True
    api.get_arg = lambda name, default=None: True if name == "solis_cloud_pv_load_ignore" else default
    calls = _record_opt_in(api)
    asyncio.run(api.automatic_config())
    assert calls["allow"][0]["skip_settings"] == ("load_today", "pv_today", "load_power", "pv_power"), calls["allow"]
    return False


def test_solis_keeps_settings_its_record_never_binds():
    """Solis names no fallback or reset settings: soc_max, which its record never binds and the template has the user set by hand, keeps the user's value by the coordinator's default."""
    from bindings import USER_VALUE_SETTINGS

    api = MockSolisAPI()
    bound = set(api._discovery_entities("X")) | set(api._discovery_pv_entities("X"))
    assert SOLIS_RECORD_SETTINGS == bound, sorted(SOLIS_RECORD_SETTINGS ^ bound)
    assert "soc_max" in USER_VALUE_SETTINGS - SOLIS_RECORD_SETTINGS
    options = api._automatic_options()
    assert "fallback_user_settings" not in options and "reset_settings" not in options, options
    return False


def test_solis_no_battery_logs():
    """No inverter with a battery: one Warn once the details are read, one Info while they are not; never an exception, and it still opts in."""
    api = _solis_fleet()
    api.automatic = True
    api.inverter_sn = ["PV001"]
    calls = _record_opt_in(api)
    for _ in range(2):
        asyncio.run(api.automatic_config())
    warns = [m for m in api.log_messages if m.startswith("Warn: Solis API: no inverter with a battery Predbat can drive")]
    assert len(warns) == 1, api.log_messages
    assert calls["allow"], "it opts in all the same, so an inverter whose battery appears later is configured"

    api = _solis_fleet()
    api.automatic = True
    api.inverter_sn = ["NEW001"]
    _record_opt_in(api)
    for _ in range(2):
        asyncio.run(api.automatic_config())
    infos = [m for m in api.log_messages if m.startswith("Info: Solis API: inverter details not read yet")]
    assert len(infos) == 1 and not any(m.startswith("Warn:") for m in api.log_messages), api.log_messages
    return False


def test_solis_without_coordinator_warns_once():
    """With no coordinator nothing is configured and one Warn says so, however often it is asked."""
    api = _solis_fleet()
    api.automatic = True
    _record_opt_in(api, answer=False)
    assert asyncio.run(api.automatic_config()) is False
    assert asyncio.run(api.automatic_config()) is False
    expected = "Warn: Solis API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"
    assert [m for m in api.log_messages if m.startswith("Warn:")] == [expected], api.log_messages
    return False


async def test_solis_run_cycle_opts_in_before_first_report():
    """run()'s first cycle opts in before it files its first report, so the coordinator configures from that report."""
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], automatic=True)
    order = []

    async def automatic_config():
        """Record the opt-in."""
        order.append("automatic_config")
        return True

    api.automatic_config = automatic_config
    api.refresh_discovery = lambda: order.append("refresh_discovery")

    async def mock_get_inverter_list():
        """Discover the one inverter."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list
    api.inverter_details = {sn: dict(_DETAIL_WITH_BATTERY)}
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
    assert order and order[0] == "automatic_config" and "refresh_discovery" in order, order
    return False


async def test_battery_seen_only_updated_by_the_detail_poll():
    """drives_battery() and build_discovery() only read: the detail poll remembers a battery inverter, and forgets one Solis Cloud reports battery-less."""
    print("\n=== Test: battery_seen only updated by the detail poll ===")
    api = MockSolisAPI()
    sn = "INV001"
    api.inverter_sn = [sn]
    api.inverter_details = {sn: dict(_DETAIL_WITH_BATTERY)}
    api.battery_seen = set()
    assert api.drives_battery(sn)
    api.build_discovery()
    assert api.battery_seen == set(), "a read changed which inverters count as battery inverters: {}".format(api.battery_seen)

    async def poll_with_battery(_sn):
        """Solis Cloud answers with the battery's health."""
        return dict(_DETAIL_WITH_BATTERY)

    async def poll_without_battery(_sn):
        """Solis Cloud reports the battery gone."""
        return dict(_DETAIL_NO_BATTERY)

    api.get_inverter_detail = poll_with_battery
    assert await api.fetch_inverter_details(sn)
    assert api.battery_seen == {sn}, api.battery_seen
    api.get_inverter_detail = poll_without_battery
    assert await api.fetch_inverter_details(sn)
    assert api.battery_seen == set(), api.battery_seen
    print("PASSED: battery_seen only updated by the detail poll")
    return False


async def test_parallel_fold_latched_when_ready():
    """The fold latches once the master's detail is read, and then holds: a later detail poll that drops the master's battery fields does not un-fold the group."""
    print("\n=== Test: parallel fold latched when ready ===")
    api, master, slave = _parallel_api()
    api.automatic = True
    api.inverter_details[slave].update(_DETAIL_WITH_BATTERY)
    master_detail = dict(api.inverter_details[master], **_DETAIL_WITH_BATTERY)
    api.inverter_details[master] = {}

    # The master's detail decides whether the slave folds: nothing latches until it is read
    await api.latch_fold_when_ready()
    assert api.parallel_folded is None, api.parallel_folded
    api.inverter_details[master] = master_detail
    api.note_battery_state(master)
    voltage = api.get_nominal_voltage(master)
    await api.latch_fold_when_ready()
    assert api.parallel_folded == {slave: master}, api.parallel_folded
    assert sum("share the battery of master" in m for m in api.log_messages) == 1, api.log_messages

    # A poll answers without batteryHealthSoh: the master stays a battery inverter (drives_battery() is sticky), so the live fold holds too
    api.inverter_details[master].pop("batteryHealthSoh")
    assert api.folded_parallel_slaves() == {slave: master}, api.folded_parallel_slaves()
    # Were the live computation to un-fold (a fresh process seeing that poll first), the latched fold does not
    api.battery_seen.discard(master)
    assert api.folded_parallel_slaves() == {}
    assert api.is_folded_parallel_slave(slave) and api.folded_slaves_of(master) == [slave]
    assert api.slot_power_limits(master)["discharge"] == int(270 * voltage), api.slot_power_limits(master)
    assert api.parallel_slot_current(master, 1, "discharge", 135) == 135.0
    # A second call changes nothing once latched
    await api.latch_fold_when_ready()
    assert api.parallel_folded == {slave: master} and api.is_folded_parallel_slave(slave), api.parallel_folded

    # A master decoded before the fold took the slave's current off its share; latching hands it back, so the
    # first write after auto-config finds the register unchanged rather than dropping the group to the master's share
    api, master, slave = _parallel_api()
    api.automatic = True
    for sn in (master, slave):
        api.inverter_details[sn].update(_DETAIL_WITH_BATTERY)
    api.inverter_details[master].pop("batteryHealthSoh")  # Not folded when decoded
    for sn, register in ((master, "270"), (slave, "135")):
        api.cached_values[sn].update({SOLIS_CID_DISCHARGE_CURRENT[0]: register, SOLIS_CID_DISCHARGE_ENABLE_BASE: "1", SOLIS_CID_DISCHARGE_TIME[0]: "16:00-19:00"})
    await api.decode_time_windows_v2(slave)
    await api.decode_time_windows_v2(master)
    assert api.charge_discharge_time_windows[master][1]["discharge_current"] == 135.0
    api.inverter_details[master]["batteryHealthSoh"] = 100.0
    await api.latch_parallel_fold(api.folded_parallel_slaves())
    assert api.charge_discharge_time_windows[master][1]["discharge_current"] == 270.0, api.charge_discharge_time_windows[master][1]
    assert await api.write_time_windows_if_changed(master) is True
    assert _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0]) is None, _written_for(api, master, SOLIS_CID_DISCHARGE_CURRENT[0])

    # Latching again changes nothing: the share is decoded from the register, not added to
    await api.latch_parallel_fold(api.folded_parallel_slaves())
    assert api.charge_discharge_time_windows[master][1]["discharge_current"] == 270.0
    print("PASSED: parallel fold latched when ready")
    return False


def _solis_on_coordinator(details, apps_yaml=None, pv_load_ignore=False, parallel_slaves=None):
    """A real SolisAPI with solis_automatic on, registered with a real discovery Coordinator and configured from details ({sn: detail, None for unread}): (base, harness, api)."""
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args = copy.deepcopy(base.args_from_apps_yaml)
    if pv_load_ignore:
        base.args["solis_cloud_pv_load_ignore"] = True
    harness = CoordinatorHarness(base)
    api = SolisAPI(base, api_key="k", api_secret="s", automatic=True, parallel_slaves=parallel_slaves)
    api.component_name = "solis"
    harness.register("solis", api)
    api.inverter_sn = list(details)
    api.inverter_details = {sn: dict(detail) for sn, detail in details.items() if detail is not None}
    api.cached_values = {}
    asyncio.run(api.automatic_config())
    api.refresh_discovery()
    asyncio.run(api.latch_fold_when_ready())
    return base, harness, api


def _solis_checker_warns(harness):
    """The Warn lines Solis's checker logged."""
    return [line for line in harness.log_lines if line.startswith("Warn: Solis API: discovery")]


def test_solis_checker_quiet_on_a_matching_site():
    """A site configured through discovery matches the previous automatic configuration: no Warn, one matches line."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY})
    assert base.args.get("inverter_type") == ["SolisCloud"], base.args.get("inverter_type")
    assert api.check_automatic_config([]) == []
    assert _solis_checker_warns(harness) == [], _solis_checker_warns(harness)
    matches = [line for line in harness.log_lines if line.startswith("Solis API: discovery configuration matches the previous automatic configuration")]
    assert len(matches) == 1, harness.log_lines
    return False


def test_solis_checker_warns_on_a_changed_slot_setting():
    """A per-inverter setting that differs at the inverter's slot is a Warn naming the slot and both values."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY})
    base.args["soc_percent"] = ["sensor.other"]
    warnings = api.check_automatic_config([])
    assert warnings == ["Warn: Solis API: discovery set soc_percent[0] to sensor.other, the previous automatic configuration would set sensor.predbat_solis_bat001_battery_soc"], warnings
    return False


def test_solis_checker_compares_battery_power_invert_as_a_bool():
    """The previous configuration's "True" and discovery's True are the same; a False is a difference."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY})
    assert base.args["battery_power_invert"] == [True], base.args["battery_power_invert"]
    assert api.check_automatic_config([]) == []
    base.args["battery_power_invert"] = [False]
    warnings = api.check_automatic_config([])
    assert len(warnings) == 1 and "battery_power_invert[0]" in warnings[0], warnings
    return False


def test_solis_checker_skips_user_caps():
    """A slot power cap the user gives in apps.yaml is theirs, as it was before: not a difference."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY}, apps_yaml={"inverter_limit_charge": [3000]})
    assert base.args["inverter_limit_charge"] == [3000], base.args["inverter_limit_charge"]
    assert api.check_automatic_config([]) == []
    return False


def test_solis_checker_unread_pv_is_info():
    """An inverter whose details are unread was in the previous PV lists but its record carries none yet: one Info naming it, not a Warn."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY, "NEW001": None})
    assert "sensor.predbat_solis_new001_pv_energy_total" not in base.args["pv_today"], base.args["pv_today"]
    assert api.check_automatic_config([]) == []
    infos = [line for line in harness.log_lines if line.startswith("Info: Solis API:") and "NEW001" in line]
    assert len(infos) == 1, harness.log_lines
    return False


def test_solis_checker_warns_on_a_leftover_modbus_slot():
    """A slot configured by hand as a Solis Modbus inverter beside the discovered ones is one Warn naming it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GS"], "charge_rate": ["number.solis_charge_rate"]}
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY}, apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GS", "SolisCloud"], base.args["inverter_type"]
    warnings = [line for line in api.check_automatic_config([]) if line.startswith("Warn: Solis API: inverter slot 0 is configured by hand as GS")]
    assert len(warnings) == 1, api.check_automatic_config([])
    return False


def test_solis_export_limit_in_apps_yaml_wins():
    """An export_limit apps.yaml gives wins over Solis's own: a single value as written, a list per slot, a slot it gives no value taking the inverter's."""
    own = {sn: "number.predbat_solis_{}_max_export_power".format(sn.lower()) for sn in ("BAT001", "BAT002")}
    one, two = ("BAT001",), ("BAT001", "BAT002")
    cases = [
        ("single value", one, {"export_limit": 3600}, 3600),
        ("zero", one, {"export_limit": 0}, 0),
        ("list", two, {"export_limit": [2000, 1600]}, [2000, 1600]),
        ("zero in a list", two, {"export_limit": [0, 0]}, [0, 0]),
        ("short list", two, {"export_limit": [2000]}, [2000, own["BAT002"]]),
        ("None entry", two, {"export_limit": [None, 1600]}, [own["BAT001"], 1600]),
        ("single value, two inverters", two, {"export_limit": 3600}, 3600),
        ("nothing set", two, {}, [own["BAT001"], own["BAT002"]]),
    ]
    for name, serials, apps_yaml, expected in cases:
        base, harness, api = _solis_on_coordinator({sn: _DETAIL_WITH_BATTERY for sn in serials}, apps_yaml=apps_yaml)
        assert base.args.get("inverter_type") == ["SolisCloud"] * len(serials), (name, base.args.get("inverter_type"))
        assert base.args.get("export_limit") == expected, "{}: {}".format(name, base.args.get("export_limit"))
        harness.coordinator.configure()
        assert base.args.get("export_limit") == expected, "{}, second pass: {}".format(name, base.args.get("export_limit"))
    return False


def test_solis_checker_reports_a_kept_export_limit_as_info():
    """A kept export_limit is one Info line per slot the user gave a value, never a Warn."""
    details = {sn: _DETAIL_WITH_BATTERY for sn in ("BAT001", "BAT002")}
    for apps_value, kept in ((3600, ["export_limit[0]", "export_limit[1]"]), ([None, 0], ["export_limit[1]"]), (None, [])):
        apps_yaml = {} if apps_value is None else {"export_limit": apps_value}
        base, harness, api = _solis_on_coordinator(details, apps_yaml=apps_yaml)
        assert api.check_automatic_config([]) == [] and api.check_automatic_config([]) == []
        assert _solis_checker_warns(harness) == [], (apps_value, _solis_checker_warns(harness))
        infos = [line for line in harness.log_lines if line.startswith("Info: Solis API: export_limit[")]
        assert [line.split()[3] for line in infos] == kept, (apps_value, infos)
    return False


def test_solis_checker_export_limit_beside_a_manual_inverter():
    """With a manual inverter in slot 0 the Solis one is slot 1: the checker reads apps.yaml at the slot, not at Solis's own index."""
    manual = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.ge_charge_rate"]}
    own = "number.predbat_solis_bat001_max_export_power"
    for given, live, lines in (([5000], [5000, own], []), ([5000, 3000], [5000, 3000], ["Info: Solis API: export_limit[1] keeps your apps.yaml value 3000"])):
        base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY}, apps_yaml=dict(manual, export_limit=given))
        assert base.args["inverter_type"] == ["GE", "SolisCloud"] and base.args["export_limit"] == live, (given, base.args["inverter_type"], base.args["export_limit"])
        api.check_automatic_config([])
        assert [line for line in harness.log_lines if "export_limit" in line and line.startswith(("Info: Solis API", "Warn: Solis API"))] == lines, (given, harness.log_lines)
    return False


def test_solis_checker_single_export_limit_equal_to_the_inverters_own():
    """A single value that equals an inverter's own reading still counts for every inverter: no Warn."""
    details = {sn: _DETAIL_WITH_BATTERY for sn in ("BAT001", "BAT002")}
    for value in ("number.predbat_solis_bat002_max_export_power", "number.predbat_solis_bat001_max_export_power"):
        base, harness, api = _solis_on_coordinator(details, apps_yaml={"export_limit": value})
        assert api.check_automatic_config([]) == [] and _solis_checker_warns(harness) == [], (value, _solis_checker_warns(harness))
    return False


def test_solis_checker_export_limit_logs_the_live_value():
    """The kept line gives what is in use, not the apps.yaml text; a kept slot with no live value is a Warn."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY}, apps_yaml={"export_limit": "re:(sensor.my_cap)"})
    base.args["export_limit"] = "sensor.my_cap"
    assert api.check_automatic_config([]) == []
    assert "Info: Solis API: export_limit[0] keeps your apps.yaml value sensor.my_cap" in harness.log_lines, harness.log_lines
    base.args["export_limit"] = [None]
    warnings = api.check_automatic_config([])
    assert len(warnings) == 1 and warnings[0].startswith("Warn: Solis API: discovery set export_limit[0] to None"), warnings
    return False


def test_solis_export_limit_list_outlives_a_late_inverter():
    """A second Solis inverter whose detail arrives late gets its own apps.yaml list entry, with no Warn."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY, "BAT002": None}, apps_yaml={"export_limit": [2000, 1600]})
    assert base.args["inverter_type"] == ["SolisCloud"], base.args["inverter_type"]
    api.inverter_details["BAT002"] = dict(_DETAIL_WITH_BATTERY)
    api.refresh_discovery()
    assert base.args["export_limit"] == [2000, 1600], base.args["export_limit"]
    assert api.check_automatic_config([]) == [] and _solis_checker_warns(harness) == [], _solis_checker_warns(harness)

    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY}, apps_yaml={"export_limit": ["re:(sensor.no_such_cap)"]})
    base.args["export_limit"] = [None]
    harness.coordinator.configure()
    assert base.args.get("export_limit") is None, "every entry unset, so no key: {}".format(base.args.get("export_limit"))
    warnings = api.check_automatic_config([])
    assert len(warnings) == 1 and warnings[0].startswith("Warn: Solis API: discovery set export_limit[0] to None"), warnings
    return False


def test_solis_checker_never_raises():
    """A failure inside the checker is one Info line and no differences."""
    base, harness, api = _solis_on_coordinator({"BAT001": _DETAIL_WITH_BATTERY})

    def broken(log=None):
        """Fail as a bug would."""
        raise RuntimeError("broken")

    api._legacy_bindings = broken
    assert api.check_automatic_config([]) == []
    assert api.check_automatic_config([]) == []
    infos = [line for line in harness.log_lines if line.startswith("Info: Solis API: could not compare")]
    assert len(infos) == 1, harness.log_lines
    return False


def test_parallel_folded_slave_discovery_record():
    """The discovery record of a folded slave is a declined battery inverter's (PV entities only), and the fleet still agrees with automatic_config()."""
    print("\n=== Test: folded parallel slave discovery record ===")
    api, master, slave = _parallel_fold_api()
    api.cached_values = {}
    api.parallel_battery_count = {}
    api.nominal_pack_voltage = None
    api.is_tou_v2_mode = SolisAPI.is_tou_v2_mode.__get__(api)
    by_serial = _assert_solis_fleet_agrees(api)
    assert by_serial[master]["inverter_type"] == "SolisCloud", by_serial[master]
    assert "inverter_type" not in by_serial[slave], by_serial[slave]
    assert by_serial[slave]["functions"] == ["solar", "battery"], by_serial[slave]
    assert set(by_serial[slave]["entities"]) == set(_PARALLEL_SETTINGS_PV), by_serial[slave]["entities"]
    # The master's inverter_limit rating is the group's, as its published inverter_size sensor is
    assert by_serial[master]["ratings"]["inverter_limit"] == 16000.0, by_serial[master]["ratings"]
    assert by_serial[slave]["ratings"]["inverter_limit"] == 8000.0, by_serial[slave]["ratings"]
    print("PASSED: folded parallel slave discovery record")
    return False


async def test_parallel_probe_upper_saved_and_loaded():
    """The upper limit a ceiling was probed against survives a restart, and a malformed one drops that entry."""
    print("\n=== Test: probe upper limit saved and loaded ===")
    failed = False
    upper = {"charge": 270.0, "discharge": 270.0}
    saved = {"MASTER01": {"charge": 270, "discharge": 270, "probed_at": "2026-11-01T00:00:00+00:00", "upper": upper}, "OTHER01": {"charge": 60, "discharge": 60, "probed_at": "2026-11-01T00:00:00+00:00", "upper": "junk"}}
    api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): saved}), loaded=False)
    await api.load_slot_current_probes()
    if api.slot_current_probed.get("MASTER01", {}).get("upper") != upper:
        print(f"ERROR: the upper limit should be loaded, got {api.slot_current_probed.get('MASTER01')}")
        failed = True
    if "OTHER01" in api.slot_current_probed:
        print("ERROR: an entry with a malformed upper limit should be ignored")
        failed = True
    if not failed:
        print("PASSED: probe upper limit saved and loaded")
    return failed


async def test_parallel_master_probed_afresh_at_the_group_limit():
    """A master whose ceiling was probed at its own 135A is probed again from the group limit once one is set, not climbed 1A at a time."""
    print("\n=== Test: parallel master probed afresh at the group limit ===")
    failed = False
    api, master, slave = _parallel_api(probed=None)
    api.slot_current_probes_loaded = True
    # Probed yesterday against the master's own 135A limit, before the ceiling recorded what it was probed against
    api._test_now_utc_exact = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    api.slot_current_probed[master] = {"charge": 135.0, "discharge": 135.0, "probed_at": "2026-11-01T11:00:00+00:00"}
    for slot in range(2, 7):
        api.charge_discharge_time_windows[master][slot] = {"charge_enable": 0, "discharge_enable": 0, "charge_current": 50.0, "discharge_current": 50.0}
    inverter = _ProbeInverter(api, ceiling=270)

    if not api.slot_probe_due(master):
        print("ERROR: the group limit should make the master's 135A ceiling due for probing")
        failed = True
    await api.ensure_slot_current_probed(master)
    probed = api.slot_current_probed.get(master, {})
    if (probed.get("charge"), probed.get("discharge"), probed.get("upper")) != (270.0, 270.0, {"charge": 270.0, "discharge": 270.0}):
        print(f"ERROR: expected 270A both ways probed against 270A, got {probed}")
        failed = True
    first = [value for cid, value in inverter.writes if cid == SOLIS_CID_DISCHARGE_CURRENT[5]][:1]
    if first != ["270.0"] and first != ["270"]:
        print(f"ERROR: the probe should start at the group limit, got {first}")
        failed = True
    if api.slot_probe_due(master):
        print("ERROR: once probed at the group limit the master is not due again")
        failed = True

    # An ungrouped inverter's old ceiling, saved without its upper limit, is not probed again
    if api.slot_probe_upper_changed(slave):
        print("ERROR: an inverter outside a group keeps its saved ceiling")
        failed = True
    api.slot_current_probed[slave] = {"charge": 120.0, "discharge": 120.0, "probed_at": "2026-11-01T11:00:00+00:00"}
    if api.slot_probe_upper_changed(slave) or api.slot_probe_due(slave):
        print("ERROR: an old ceiling probed at the inverter's own limits is still current")
        failed = True

    if not failed:
        print("PASSED: parallel master probed afresh at the group limit")
    return failed


async def test_slot_currents_uncapped_when_inverter_size_unknown():
    """Without an inverter size there is no rating to cap at, so the existing limits alone apply."""
    print("\n=== Test: slot currents uncapped when the inverter size is unknown ===")

    sn = "TEST123"
    api = _rated_inverter_api(inverter_sn=sn, power=None)
    # An absent register is taken to be at the battery limit already, so give it something to change from
    api.cached_values[sn][SOLIS_CID_DISCHARGE_CURRENT[0]] = "0"
    assert await api.write_time_windows_if_changed(sn) is True, "write_time_windows_if_changed should succeed"
    assert _written_value(api, SOLIS_CID_DISCHARGE_CURRENT[0]) == "100.0", f"Discharge current should be the uncapped 100.0A, got {_written_value(api, SOLIS_CID_DISCHARGE_CURRENT[0])}"
    assert not any("Capping" in m for m in api.log_messages), "Nothing should be capped"

    print("PASSED: Unknown inverter size leaves the current at the battery limit")
    return False


async def test_control_write_failure_withholds_success_timestamp():
    """A refused control register write stops the success timestamp advancing, so the component ages out.

    components.is_alive() treats a timestamp older than an hour as unhealthy, which is what puts
    "component errors: Solis" into the run status instead of the failure sitting only in the log.
    """
    print("\n=== Test: control write failure withholds the success timestamp ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)
    api._test_write_result = False

    async def mock_get_inverter_list():
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list

    result = await api.run(seconds=0, first=True)

    assert api.write_time_windows_calls == [sn], "The control write should still have been attempted"
    assert api.update_success_timestamp_calls == 0, "A failed control write must not refresh the success timestamp"
    # Still True: routing this through the return value would hit non_fatal_error_occurred(), whose
    # had_errors flag makes update_pred() skip record_status() and freeze predbat.status
    assert result is True, "The run itself should still be reported as successful"
    print("PASSED: Failed control write withheld the timestamp without failing the run")
    return False


async def test_control_write_success_updates_success_timestamp():
    """A clean control write refreshes the success timestamp as before."""
    print("\n=== Test: successful control write updates the success timestamp ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)

    async def mock_get_inverter_list():
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list

    result = await api.run(seconds=0, first=True)

    assert api.update_success_timestamp_calls == 1, "A successful control write should refresh the timestamp"
    assert result is True, "Run should return True"
    print("PASSED: Successful control write refreshed the timestamp")
    return False


async def test_storage_mode_failure_does_not_fail_control_write():
    """A refused CID 636 write must not make write_time_windows_if_changed report failure.

    The TOU bit on CID 636 is cleared by some inverters for reasons that are not understood, and it
    fails verification on every cycle. Letting that count as a control failure would age those
    systems out to unhealthy permanently, so the storage mode result is deliberately not folded
    into the return value. This test pins that down.
    """
    print("\n=== Test: storage mode failure does not fail the control write ===")

    inverter_sn = "TEST123"
    api = _discharge_slot_api(discharge_soc=40, recovery_soc=21, over_discharge_soc=20, inverter_sn=inverter_sn)
    api._mock_storage_mode = False  # Exercise the real set_storage_mode_if_needed path
    # Force a mode change so the CID 636 write is actually attempted
    api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE] = "0"

    async def failing_storage_mode_write(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"inverter_sn": sn, "cid": cid, "value": str(value), "field_description": field_description})
        if cid == SOLIS_CID_STORAGE_MODE:
            return False
        if sn not in api.cached_values:
            api.cached_values[sn] = {}
        api.cached_values[sn][cid] = str(value)
        return True

    api.read_and_write_cid = failing_storage_mode_write

    result = await api.write_time_windows_if_changed(inverter_sn)

    storage_calls = [c for c in api.read_and_write_cid_calls if c["cid"] == SOLIS_CID_STORAGE_MODE]
    assert len(storage_calls) > 0, "The storage mode write should have been attempted"
    assert result is True, "A failed storage mode write must not fail the control write"
    print("PASSED: CID 636 failure left the control write reporting success")
    return False


async def test_recovery_soc_polled_outside_batch():
    """CID 7229 is polled individually, the batch endpoint mis-reports it as 1."""
    print("\n=== Test: recovery SOC excluded from the batch poll ===")

    assert SOLIS_CID_BATTERY_RECOVERY_SOC not in solis_module.SOLIS_CID_INFREQUENT, "Recovery SOC must not be in the batched infrequent list"
    assert SOLIS_CID_BATTERY_RECOVERY_SOC in solis_module.SOLIS_CID_INFREQUENT_SINGLE, "Recovery SOC must be in the single-read infrequent list"
    print("PASSED: Recovery SOC is polled via the single-read list")
    return False


async def test_write_time_windows_v2_no_active_slot():
    """Test write_time_windows_if_changed in V2 mode when slot 1 has no charge or discharge window.

    Regression test: when neither charge nor discharge is enabled for slot 1, the inverter has no
    time-of-use schedule configured and will not retain the TOU bit (SOLIS_BIT_TOU_MODE) on CID 636 -
    it always reads back with that bit cleared. Predbat must mirror the V1 branch's behaviour and
    request the '... - No Timed Charge/Discharge' mode variant in this case, otherwise every cycle
    writes a value the inverter immediately rejects, producing a permanent verify-failure loop.
    """
    print("\n=== Test: write_time_windows_if_changed V2 mode no active slot ===")

    api = MockSolisAPI()
    api._test_v2_mode = True  # Enable V2 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Slot 1 has neither charge nor discharge enabled - no TOU schedule configured at all
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 30,
        }
    }

    api.cached_values[inverter_sn] = {}

    result = await api.write_time_windows_if_changed(inverter_sn)
    assert result is True, "write_time_windows_if_changed should return True"

    # Storage mode must use the 'No Timed Charge/Discharge' variant since no slot is active
    storage_mode_calls = api.set_storage_mode_calls
    assert len(storage_mode_calls) == 1, f"Expected 1 storage mode call, got {len(storage_mode_calls)}"
    assert storage_mode_calls[0]["mode"] == "Self-Use - No Timed Charge/Discharge", f"Storage mode should be 'Self-Use - No Timed Charge/Discharge' when no slot is active, got '{storage_mode_calls[0]['mode']}'"

    print("PASSED: V2 mode uses 'No Timed Charge/Discharge' variant when no slot is active")
    return False


SLOT1_CIDS = {
    "charge": (SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_CHARGE_TIME[0], SOLIS_CID_CHARGE_SOC_BASE, SOLIS_CID_CHARGE_CURRENT[0]),
    "discharge": (SOLIS_CID_DISCHARGE_ENABLE_BASE, SOLIS_CID_DISCHARGE_TIME[0], SOLIS_CID_DISCHARGE_SOC[0], SOLIS_CID_DISCHARGE_CURRENT[0]),
}
SLOT1_ENABLE_CID = {"charge": SOLIS_CID_CHARGE_ENABLE_BASE, "discharge": SOLIS_CID_DISCHARGE_ENABLE_BASE}
SLOT1_TIME_CID = {"charge": SOLIS_CID_CHARGE_TIME[0], "discharge": SOLIS_CID_DISCHARGE_TIME[0]}


def make_slot1_collision_api(charge_window, discharge_window, inverter_registers):
    """A V2 MockSolisAPI whose slot 1 has both a charge and a discharge window enabled (issue #6210).

    Args:
        charge_window: (start, end) of the charge window Predbat asked for, as "HH:MM"
        discharge_window: (start, end) of the discharge window Predbat asked for, as "HH:MM"
        inverter_registers: The register cache, i.e. what the inverter last reported

    Returns: The mock API
    """
    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    api.inverter_sn = ["TEST123"]
    api.charge_discharge_time_windows["TEST123"] = {
        1: {
            "charge_enable": 1,
            "charge_start_time": charge_window[0],
            "charge_end_time": charge_window[1],
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_enable": 1,
            "discharge_start_time": discharge_window[0],
            "discharge_end_time": discharge_window[1],
            "discharge_soc": 10,
            "discharge_current": 30,
        }
    }
    api.cached_values["TEST123"] = dict(inverter_registers)
    return api


def slot1_registers(charge_enable, charge_time, discharge_enable, discharge_time):
    """The slot 1 registers as the inverter reports them, with SOC and currents already matching the request.

    Args:
        charge_enable: CID 5916 value, "0" or "1"
        charge_time: CID 5946 value, "HH:MM-HH:MM"
        discharge_enable: CID 5922 value, "0" or "1"
        discharge_time: CID 5964 value, "HH:MM-HH:MM"

    Returns: A register cache dict
    """
    return {
        SOLIS_CID_CHARGE_ENABLE_BASE: charge_enable,
        SOLIS_CID_CHARGE_TIME[0]: charge_time,
        SOLIS_CID_CHARGE_SOC_BASE: "100",
        SOLIS_CID_CHARGE_CURRENT[0]: "50",
        SOLIS_CID_DISCHARGE_ENABLE_BASE: discharge_enable,
        SOLIS_CID_DISCHARGE_TIME[0]: discharge_time,
        SOLIS_CID_DISCHARGE_SOC[0]: "10",
        SOLIS_CID_DISCHARGE_CURRENT[0]: "30",
    }


def written_cids(api):
    """The CIDs write_time_windows_if_changed wrote, in order.

    Args:
        api: The mock API

    Returns: A list of CIDs
    """
    return [call["cid"] for call in api.read_and_write_cid_calls]


def written_values(api, cid):
    """The values written to one CID, in order.

    Args:
        api: The mock API
        cid: The CID

    Returns: A list of value strings
    """
    return [call["value"] for call in api.read_and_write_cid_calls if call["cid"] == cid]


def held_back_scenario(held):
    """A slot 1 with one window running and the other, the held-back one, armed to start when it ends (issue #6210).

    held "discharge": a charge runs 09:00-10:00 and an export is armed for 10:00-11:00 (the reported case).
    held "charge": an export runs 16:00-19:00 and a charge is armed for 19:00-21:00 (the reverse).

    Args:
        held: The direction held back, "charge" or "discharge"

    Returns: A dict of running (direction), windows ({direction: (start, end)}), registers (the inverter
        before the held-back window was armed), held_start (datetime of its start) and moved_later (a later window)
    """
    if held == "discharge":
        return {
            "running": "charge",
            "windows": {"charge": ("09:00", "10:00"), "discharge": ("10:00", "11:00")},
            "registers": slot1_registers("1", "09:00-10:00", "0", "00:00-00:00"),
            "held_start": datetime(2026, 11, 15, 10, 0),
            "moved_later": ("10:30", "11:30"),
        }
    return {
        "running": "discharge",
        "windows": {"charge": ("19:00", "21:00"), "discharge": ("16:00", "19:00")},
        "registers": slot1_registers("0", "00:00-00:00", "1", "16:00-19:00"),
        "held_start": datetime(2026, 11, 15, 19, 0),
        "moved_later": ("19:30", "21:30"),
    }


def held_back_api(scenario):
    """The mock API for a held_back_scenario(), with both windows asked for.

    Args:
        scenario: From held_back_scenario()

    Returns: The mock API
    """
    return make_slot1_collision_api(scenario["windows"]["charge"], scenario["windows"]["discharge"], scenario["registers"])


def at(scenario, minutes):
    """A time relative to the held-back window's start.

    Args:
        scenario: From held_back_scenario()
        minutes: Minutes after the held-back window's start, negative for before

    Returns: A datetime
    """
    return scenario["held_start"] + timedelta(minutes=minutes)


async def test_write_time_windows_v2_held_window_waits(held):
    """Issue #6210: a window armed early must not cut off the other direction's window running in slot 1.

    On TOU V2 the inverter keeps only one of slot 1's two enables on, so writing one turns the other off. Predbat
    arms its next window set_window_minutes before it starts, so slot 1 must stay with the running window until it
    ends - and the 5-minute in-window re-read must not then flip the two enables back and forth. Predbat's own view
    of both windows must be unchanged, so it does not try to re-arm the held-back one every cycle.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 the {held} window waits for the one running in slot 1 (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]
    api = held_back_api(scenario)

    # 29 minutes before it starts, the held-back window has just been armed
    api._test_now_utc_exact = at(scenario, -29)
    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert not any(cid in SLOT1_CIDS[held] for cid in written), f"No {held} slot 1 write while {running} slot 1 runs, wrote {written}"
    assert SLOT1_ENABLE_CID[running] not in written, f"{running} slot 1 is already enabled, wrote {written}"

    # 7 minutes later, the in-window re-read finds the inverter as it was left: still no write in either direction
    api.read_and_write_cid_calls.clear()
    api._test_now_utc_exact = at(scenario, -22)
    assert await api.write_time_windows_if_changed("TEST123") is True
    assert written_cids(api) == [], f"A second cycle must write nothing, wrote {written_cids(api)}"
    held_logs = [m for m in api.log_messages if f"Holding back {held} slot 1" in m]
    assert len(held_logs) == 1, f"The hold-back is logged once, not every cycle: {held_logs}"

    # Predbat's view of both windows is what it asked for, not what was written
    slot1 = api.charge_discharge_time_windows["TEST123"][1]
    api.publish_slot_entities("TEST123")
    for direction, (start, end) in scenario["windows"].items():
        assert slot1[f"{direction}_enable"] == 1 and slot1[f"{direction}_start_time"] == start and slot1[f"{direction}_end_time"] == end, f"The {direction} request is kept: {slot1}"
        assert api.dashboard_items[f"switch.predbat_solis_test123_{direction}_slot1_enable"]["state"] == "on"
        assert api.dashboard_items[f"select.predbat_solis_test123_{direction}_slot1_start_time"]["state"] == f"{start}:00"
        assert api.dashboard_items[f"select.predbat_solis_test123_{direction}_slot1_end_time"]["state"] == f"{end}:00"

    print(f"PASSED: the {held} window waits and Predbat's view of both windows is unchanged")
    return False


async def test_write_time_windows_v2_held_window_takes_slot_when_running_ends(held):
    """Issue #6210: at the running window's end minute slot 1 passes to the held-back window, and the ended one is not written back.

    The plan normally turns the running window off by then, but if it is still enabled the held-back window must win
    from that end minute (time_in_window() counts it as inside), and the enable the inverter dropped must stay dropped.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 the {held} window takes slot 1 when the running one ends (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]

    # The hand-over minute: the held-back enable is written, the ended window left alone
    api = held_back_api(scenario)
    api._test_now_utc_exact = at(scenario, 0)
    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert SLOT1_ENABLE_CID[held] in written, f"The {held} enable is written once the {running} has ended, wrote {written}"
    assert not any(cid in SLOT1_CIDS[running] for cid in written), f"No {running} slot 1 write once its window has ended, wrote {written}"

    # 2 minutes on, the inverter has dropped the ended window's enable: it must not be rewritten
    api.read_and_write_cid_calls.clear()
    api.cached_values["TEST123"][SLOT1_ENABLE_CID[running]] = "0"
    api._test_now_utc_exact = at(scenario, 2)
    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert not any(cid in SLOT1_CIDS[running] for cid in written), f"The ended {running} must not be written back, wrote {written}"

    print(f"PASSED: slot 1 passes to the {held} window when the {running} ends")
    return False


async def test_write_time_windows_v2_held_window_waits_after_restart(held):
    """Issue #6210: a restart while a window is held back must not let it cut off the running one.

    The hold-back keeps no state: after a restart the schedule is decoded from the registers, which show the held-back
    window off, Predbat re-arms it through the slot controls, and it is held back again.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 the {held} window still waits after a restart (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]

    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    api.inverter_sn = ["TEST123"]
    api.cached_values["TEST123"] = dict(scenario["registers"])
    api._test_now_utc_exact = at(scenario, -19)

    # First cycle after the restart: the schedule comes from the inverter, so the held-back window shows as off
    await api.decode_time_windows_v2("TEST123")
    slot1 = api.charge_discharge_time_windows["TEST123"][1]
    assert slot1[f"{running}_enable"] == 1 and slot1[f"{held}_enable"] == 0, f"Decoded from the registers: {slot1}"

    # Predbat's execute re-arms it through the slot controls, as adjust_force_export() / adjust_charge_window() do
    start, end = scenario["windows"][held]
    api.set_slot_schedule_field("TEST123", 1, f"{held}_start_time", start)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_end_time", end)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_enable", 1)

    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert not any(cid in SLOT1_CIDS[held] for cid in written), f"The re-armed {held} still waits, wrote {written}"
    assert SLOT1_ENABLE_CID[running] not in written, f"{running} slot 1 is already enabled, wrote {written}"
    assert any(f"Holding back {held} slot 1" in m for m in api.log_messages), "The hold-back is logged again after the restart"

    print(f"PASSED: the {held} window still waits after a restart")
    return False


async def test_write_time_windows_v2_held_window_moves_later(held):
    """Issue #6210: a held-back window moved later keeps waiting, is logged at its new times, and its new times are written once it takes the slot.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 a held-back {held} window moved later (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]
    new_start, new_end = scenario["moved_later"]

    api = held_back_api(scenario)
    api._test_now_utc_exact = at(scenario, -29)
    await api.write_time_windows_if_changed("TEST123")

    # The plan moves it 30 minutes later while it is held back
    api.read_and_write_cid_calls.clear()
    api.set_slot_schedule_field("TEST123", 1, f"{held}_start_time", new_start)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_end_time", new_end)
    api._test_now_utc_exact = at(scenario, -19)
    await api.write_time_windows_if_changed("TEST123")
    written = written_cids(api)
    assert not any(cid in SLOT1_CIDS[held] for cid in written), f"The moved {held} still waits, wrote {written}"
    assert any(f"Holding back {held} slot 1 ({new_start}-{new_end})" in m for m in api.log_messages), "The hold-back is logged again at the new times"

    # The plan has ended the running window: the held-back one is written at its new times
    api.read_and_write_cid_calls.clear()
    api.set_slot_schedule_field("TEST123", 1, f"{running}_enable", 0)
    api._test_now_utc_exact = at(scenario, 31)
    await api.write_time_windows_if_changed("TEST123")
    assert written_values(api, SLOT1_TIME_CID[held]) == [f"{new_start}-{new_end}"], f"Written at its new times, wrote {written_values(api, SLOT1_TIME_CID[held])}"
    assert written_values(api, SLOT1_ENABLE_CID[held]) == ["1"], f"The {held} enable is written, wrote {written_cids(api)}"

    print(f"PASSED: a held-back {held} window moved later is written at its new times")
    return False


async def test_write_time_windows_v2_held_window_moves_to_now(held):
    """Issue #6210: a held-back window moved earlier, to start now, takes the slot at once at its new times.

    The running window is left enabled to pin the both-running rule: the moved one started later, so it wins. execute.py
    reaches that state only for a charge moved to now, between arming it and withdrawing the export in the same execute
    (see slot_direction_to_defer()); an export moved to now has had the charge withdrawn first.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 a held-back {held} window moved to start now (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]
    end = scenario["windows"][held][1]

    api = held_back_api(scenario)
    api._test_now_utc_exact = at(scenario, -29)
    await api.write_time_windows_if_changed("TEST123")
    assert not any(cid in SLOT1_CIDS[held] for cid in written_cids(api)), f"Held back first, wrote {written_cids(api)}"

    # The plan moves it to start now
    now = at(scenario, -19)
    api.read_and_write_cid_calls.clear()
    api.set_slot_schedule_field("TEST123", 1, f"{held}_start_time", now.strftime("%H:%M"))
    api._test_now_utc_exact = now
    await api.write_time_windows_if_changed("TEST123")
    written = written_cids(api)
    assert written_values(api, SLOT1_ENABLE_CID[held]) == ["1"], f"The {held} enable is written now, wrote {written}"
    assert written_values(api, SLOT1_TIME_CID[held]) == [f"{now.strftime('%H:%M')}-{end}"], f"Written at its new times, wrote {written_values(api, SLOT1_TIME_CID[held])}"
    assert not any(cid in SLOT1_CIDS[running] for cid in written), f"The older {running} is left alone, wrote {written}"

    # The in-window re-read finds the older window's enable dropped by the inverter: it is not written back
    api.read_and_write_cid_calls.clear()
    api.cached_values["TEST123"][SLOT1_ENABLE_CID[running]] = "0"
    api._test_now_utc_exact = at(scenario, -14)
    await api.write_time_windows_if_changed("TEST123")
    assert written_cids(api) == [], f"Nothing flips back, wrote {written_cids(api)}"

    print(f"PASSED: a held-back {held} window moved to now takes the slot at its new times")
    return False


async def test_write_time_windows_v2_held_window_removed(held):
    """Issue #6210: a held-back window the plan removes leaves the running one untouched and nothing behind.

    Re-armed later, it is held back - and logged - again, so the hold-back keeps nothing over from the first time.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: V2 a held-back {held} window that is removed (issue #6210) ===")
    scenario = held_back_scenario(held)
    start, end = scenario["windows"][held]

    api = held_back_api(scenario)
    api._test_now_utc_exact = at(scenario, -29)
    await api.write_time_windows_if_changed("TEST123")

    # The plan drops it, as adjust_force_export(False) / a disabled charge window does
    api.read_and_write_cid_calls.clear()
    api.set_slot_schedule_field("TEST123", 1, f"{held}_enable", 0)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_start_time", "00:00")
    api.set_slot_schedule_field("TEST123", 1, f"{held}_end_time", "00:00")
    api._test_now_utc_exact = at(scenario, -24)
    await api.write_time_windows_if_changed("TEST123")
    written = written_cids(api)
    assert written == [], f"Nothing to write: it never reached the inverter and the running window is unchanged, wrote {written}"
    assert ("TEST123", 1) not in api.slot_direction_deferred, "No hold-back is left behind"

    # The plan re-arms it: it is held back again, and logged again
    api.log_messages.clear()
    api.set_slot_schedule_field("TEST123", 1, f"{held}_start_time", start)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_end_time", end)
    api.set_slot_schedule_field("TEST123", 1, f"{held}_enable", 1)
    api._test_now_utc_exact = at(scenario, -19)
    await api.write_time_windows_if_changed("TEST123")
    assert not any(cid in SLOT1_CIDS[held] for cid in written_cids(api)), f"The re-armed {held} waits again, wrote {written_cids(api)}"
    assert any(f"Holding back {held} slot 1 ({start}-{end})" in m for m in api.log_messages), "The second hold-back is logged"

    print(f"PASSED: a held-back {held} window that is removed leaves nothing behind")
    return False


async def test_run_v2_hold_back_through_re_reads(held):
    """Issue #6210 end to end: run() every minute from the held-back window being armed until after the hand-over.

    The inverter is simulated with the exclusion the issue reports - writing one of slot 1's enables turns the other
    off - and the slot register polls (the 5-minute in-window re-read and the hourly poll) read from it, so the
    real write path sees what a real inverter would show. Before the fix this reproduced the flip-flop. Every minute:
    the running window stays on at the inverter, and Predbat's view of both windows - the published slot entities
    it reads its windows back from - is exactly what it asked for.

    Args:
        held: The direction held back, "charge" or "discharge"
    """
    print(f"\n=== Test: run() holds the {held} window back through the slot re-reads (issue #6210) ===")
    scenario = held_back_scenario(held)
    running = scenario["running"]
    sn = "TEST123"

    api = _make_run_api(configured_sns=[sn])
    api.inverter_sn = [sn]
    api._test_v2_mode = True
    api._mock_storage_mode = True
    held_start = scenario["held_start"].replace(tzinfo=api.local_tz)
    api.tou_v2_mode_saved = {sn: {"value": "43605", "read_at": (held_start - timedelta(minutes=40)).isoformat()}}  # The TOU mode is not due a re-read
    api.write_time_windows_if_changed = SolisAPI.write_time_windows_if_changed.__get__(api)  # The real write path

    # The inverter: the running window is programmed, the held-back one is not
    inverter = dict(scenario["registers"])
    api.cached_values[sn] = dict(inverter)
    api.charge_discharge_time_windows[sn] = copy.deepcopy(held_back_api(scenario).charge_discharge_time_windows["TEST123"])

    async def inverter_write(inverter_sn, cid, value, field_description=None):
        """Write a CID to the simulated inverter, which keeps only one of a slot's two enables on, and read back just that CID."""
        api.read_and_write_cid_calls.append({"inverter_sn": inverter_sn, "cid": cid, "value": str(value), "field_description": field_description})
        inverter[cid] = str(value)
        if str(value) == "1" and cid == SOLIS_CID_CHARGE_ENABLE_BASE:
            inverter[SOLIS_CID_DISCHARGE_ENABLE_BASE] = "0"
        elif str(value) == "1" and cid == SOLIS_CID_DISCHARGE_ENABLE_BASE:
            inverter[SOLIS_CID_CHARGE_ENABLE_BASE] = "0"
        api.cached_values[inverter_sn][cid] = str(value)
        return True

    async def inverter_poll(inverter_sn, cids, batch=True):
        """A slot register poll refreshes the register cache from the simulated inverter."""
        api.poll_inverter_data_calls.append((inverter_sn, cids))
        if cids == SOLIS_CID_LIST_TOU_V2:
            api.cached_values[inverter_sn].update(inverter)
        return True

    api.read_and_write_cid = inverter_write
    api.poll_inverter_data = inverter_poll

    def assert_predbat_view(label):
        """Predbat reads its windows back from the published slot entities: they must be what it asked for."""
        api.publish_slot_entities(sn)
        for direction, (start, end) in scenario["windows"].items():
            if direction == running and not api.charge_discharge_time_windows[sn][1][f"{running}_enable"]:
                continue  # Ended by Predbat at the hand-over
            assert api.dashboard_items[f"switch.predbat_solis_test123_{direction}_slot1_enable"]["state"] == "on", f"{label}: {direction} enable changed"
            assert api.dashboard_items[f"select.predbat_solis_test123_{direction}_slot1_start_time"]["state"] == f"{start}:00", f"{label}: {direction} start changed"
            assert api.dashboard_items[f"select.predbat_solis_test123_{direction}_slot1_end_time"]["state"] == f"{end}:00", f"{label}: {direction} end changed"

    # The cycle counter puts the hourly poll 9 minutes before the hand-over: armed at -29, hour at -9
    for minute in range(-29, 4):
        seconds = 3600 + (minute + 9) * 60
        now = held_start + timedelta(minutes=minute)
        api._test_now_utc_exact = now
        if minute == 0:
            # Predbat's execute ends the running window at the hand-over, as adjust_charge_window() / adjust_force_export(False) do
            api.set_slot_schedule_field(sn, 1, f"{running}_enable", 0)
        await api.run(seconds, False)
        label = f"{now.strftime('%H:%M')} (seconds {seconds})"
        if minute < 0:
            assert inverter[SLOT1_ENABLE_CID[running]] == "1", f"{label}: the running {running} was cut off at the inverter"
            assert inverter[SLOT1_ENABLE_CID[held]] == "0", f"{label}: the held-back {held} reached the inverter early"
        else:
            assert inverter[SLOT1_ENABLE_CID[held]] == "1", f"{label}: the {held} did not take the slot at the hand-over"
            assert inverter[SLOT1_TIME_CID[held]] == "{}-{}".format(*scenario["windows"][held]), f"{label}: the {held} times written are {inverter[SLOT1_TIME_CID[held]]}"
        assert_predbat_view(label)

    slot_polls = [call for call in api.poll_inverter_data_calls if call[1] == SOLIS_CID_LIST_TOU_V2]
    assert len(slot_polls) >= 6, f"The hold spanned the in-window re-reads and the hourly poll, got {len(slot_polls)} slot polls"
    assert written_values(api, SLOT1_ENABLE_CID[running]) == ["0"], f"The running {running} enable is only cleared at the hand-over, wrote {written_values(api, SLOT1_ENABLE_CID[running])}"
    assert written_values(api, SLOT1_ENABLE_CID[held]) == ["1"], f"The {held} enable is written once, at the hand-over, wrote {written_values(api, SLOT1_ENABLE_CID[held])}"

    print(f"PASSED: run() held the {held} window back through {len(slot_polls)} slot polls and Predbat's view never changed")
    return False


async def test_write_time_windows_v2_sooner_window_takes_slot():
    """Issue #6210: with neither window running, slot 1 goes to the one that starts first, counting across midnight."""
    print("\n=== Test: V2 the sooner window takes slot 1 (issue #6210) ===")

    # 23:50: the export at 23:55 starts before the charge at 00:30 tomorrow
    api = make_slot1_collision_api(("00:30", "02:00"), ("23:55", "23:59"), {})
    api._test_now_utc_exact = datetime(2026, 11, 15, 23, 50)
    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert SOLIS_CID_DISCHARGE_ENABLE_BASE in written, f"The sooner export is written, wrote {written}"
    assert not any(cid in SLOT1_CIDS["charge"] for cid in written), f"The later charge waits, wrote {written}"

    # 08:45: the charge at 09:00 starts before the export at 10:00
    api = make_slot1_collision_api(("09:00", "10:00"), ("10:00", "11:00"), {})
    api._test_now_utc_exact = datetime(2026, 11, 15, 8, 45)
    assert await api.write_time_windows_if_changed("TEST123") is True
    written = written_cids(api)
    assert SOLIS_CID_CHARGE_ENABLE_BASE in written, f"The sooner charge is written, wrote {written}"
    assert not any(cid in SLOT1_CIDS["discharge"] for cid in written), f"The later export waits, wrote {written}"

    print("PASSED: the sooner window takes slot 1")
    return False


async def test_write_time_windows_v1_mode():
    """Test write_time_windows_if_changed in V1 mode"""
    print("\n=== Test: write_time_windows_if_changed V1 mode ===")

    api = MockSolisAPI()
    api._test_v2_mode = False  # V1 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Setup time windows for V1 mode
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 100,
            "charge_current": 50,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
            "field_length": 18,
        },
        2: {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
            "field_length": 18,
        },
        3: {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
            "field_length": 18,
        },
    }

    # Initialize cache with different values to force writes
    api.cached_values[inverter_sn] = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: "50,50,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00"}  # Different

    # Call the function
    result = await api.write_time_windows_if_changed(inverter_sn)

    # Verify results
    assert result is True, "write_time_windows_if_changed should return True"

    # Check that read_and_write_cid was called for CID 103 only
    # V1 mode no longer writes global SOC values - it only encodes and writes CID 103
    calls = api.read_and_write_cid_calls
    assert len(calls) == 1, f"Expected 1 call for V1 mode (CID 103 only), got {len(calls)}"

    # Verify CID 103 was written
    cid_103_call = next((c for c in calls if c["cid"] == SOLIS_CID_CHARGE_DISCHARGE_SETTINGS), None)
    assert cid_103_call is not None, "CID 103 should be written"

    # Verify the encoded value looks reasonable (should contain time data)
    encoded_value = cid_103_call["value"]
    assert "," in encoded_value, "Encoded value should contain commas"
    assert "00:00" in encoded_value, "Encoded value should contain time values"

    # Verify storage mode was set to Self-Use - No Timed Charge/Discharge (outside of charge slots)
    storage_mode_calls = api.set_storage_mode_calls
    assert len(storage_mode_calls) == 1, f"Expected 1 storage mode call, got {len(storage_mode_calls)}"
    assert storage_mode_calls[0]["mode"] == "Self-Use - No Timed Charge/Discharge", "Storage mode should be Self-Use - No Timed Charge/Discharge when outside charge slots"

    print("PASSED: V1 mode writes CID 103 and sets storage mode")
    return False


async def test_write_time_windows_v2_no_changes():
    """Test write_time_windows_if_changed in V2 mode with no changes"""
    print("\n=== Test: write_time_windows_if_changed V2 mode no changes ===")

    api = MockSolisAPI()
    api._test_v2_mode = True  # Enable V2 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Setup time windows
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 1,
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 100,
            "charge_current": 50,
        }
    }

    # Initialize cache with same values (no changes) - including discharge cleared state
    # so Pass 1 finds no diff and generates zero calls for discharge too
    from solis import SOLIS_CID_DISCHARGE_TIME

    api.cached_values[inverter_sn] = {
        SOLIS_CID_CHARGE_ENABLE_BASE: "1",
        SOLIS_CID_CHARGE_TIME[0]: "02:00-05:00",
        SOLIS_CID_CHARGE_SOC_BASE: "100",
        SOLIS_CID_CHARGE_CURRENT[0]: "50",
        SOLIS_CID_DISCHARGE_ENABLE_BASE: "0",
        SOLIS_CID_DISCHARGE_TIME[0]: "00:00-00:00",
    }

    # Call the function
    result = await api.write_time_windows_if_changed(inverter_sn)

    # Verify results
    assert result is True, "write_time_windows_if_changed should return True"

    # Check that read_and_write_cid was NOT called (no changes)
    calls = api.read_and_write_cid_calls
    assert len(calls) == 0, f"Expected 0 calls when no changes, got {len(calls)}"

    # Verify storage mode was still set (always called)
    storage_mode_calls = api.set_storage_mode_calls
    assert len(storage_mode_calls) == 1, f"Expected 1 storage mode call, got {len(storage_mode_calls)}"
    assert storage_mode_calls[0]["mode"] == "Self-Use", "Storage mode should be Self-Use for non-zero charge current"

    print("PASSED: V2 mode skips writes when no changes (but sets storage mode)")
    return False


async def test_write_time_windows_zero_charge_current():
    """Test write_time_windows_if_changed with zero charge current sets Feed-in priority"""
    print("\n=== Test: write_time_windows_if_changed zero charge current ===")

    api = MockSolisAPI()
    api._test_v2_mode = True  # V2 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Setup time windows with ZERO charge current
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,  # Zero charge current
            "discharge_enable": 1,
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "discharge_soc": 10,
            "discharge_current": 30,
        }
    }

    # Initialize cache
    api.cached_values[inverter_sn] = {}

    # Call the function
    result = await api.write_time_windows_if_changed(inverter_sn)

    # Verify results
    assert result is True, "write_time_windows_if_changed should return True"

    # Verify storage mode was set to Feed-in priority (zero charge current)
    storage_mode_calls = api.set_storage_mode_calls
    assert len(storage_mode_calls) == 1, f"Expected 1 storage mode call, got {len(storage_mode_calls)}"
    assert storage_mode_calls[0]["mode"] == "Feed-in priority", "Storage mode should be Feed-in priority for zero charge current"
    assert storage_mode_calls[0]["inverter_sn"] == inverter_sn, "Storage mode should be set for correct inverter"

    print("PASSED: Zero charge current sets Feed-in priority storage mode")
    return False


def _hold_slot_api(v2, battery_soc, charge_soc, charge_current=50, now="03:00", real_mode=False):
    """A MockSolisAPI at 03:00 inside charge slot 1 (02:00-05:00) with the battery at battery_soc.

    Args:
        v2: True for TOU V2 firmware (per-slot registers), False for V1 (CID 103)
        battery_soc: batteryCapacitySoc the inverter reports
        charge_soc: Slot 1's charge target SOC
        charge_current: Slot 1's charge current in amps
        now: Local time the slot is checked at, "HH:MM"
        real_mode: Drive the real set_storage_mode_if_needed, so the CID 636 value written is recorded

    Returns: (api, inverter_sn)
    """
    api = MockSolisAPI()
    api._test_v2_mode = v2
    api._mock_storage_mode = not real_mode
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]
    empty = {"charge_start_time": "00:00", "charge_end_time": "00:00", "charge_soc": 100, "charge_current": 0, "discharge_start_time": "00:00", "discharge_end_time": "00:00", "discharge_soc": 10, "discharge_current": 0}
    slot1 = {
        "charge_enable": 1,
        "charge_start_time": "02:00",
        "charge_end_time": "05:00",
        "charge_soc": charge_soc,
        "charge_current": charge_current,
        "discharge_enable": 0,
        "discharge_start_time": "00:00",
        "discharge_end_time": "00:00",
        "discharge_soc": 10,
        "discharge_current": 30,
    }
    if v2:
        api.charge_discharge_time_windows[inverter_sn] = {1: slot1}
    else:
        api.charge_discharge_time_windows[inverter_sn] = {1: dict(slot1, field_length=18), 2: dict(empty, field_length=18), 3: dict(empty, field_length=18)}
    api.cached_values[inverter_sn] = {}
    api.inverter_details[inverter_sn] = {"batteryCapacitySoc": battery_soc}
    mock_now = MagicMock()
    mock_now.strftime.return_value = now
    api._test_now_utc_exact = mock_now
    return api, inverter_sn


async def test_write_time_windows_hold_in_charge_slot():
    """In an active charge slot with the battery at or above its target, grid charging goes off.

    That is what a freeze charge looks like here - Predbat keeps the charge window with the target at the
    current SoC - and a hold at the end of a charge: the slot keeps the battery from discharging, and
    without grid charging it cannot import to top up to the target, while PV can still charge it. It
    takes precedence over the 0A -> Feed-in priority rule, which would export PV during a freeze charge.
    Below the target it is an ordinary charge and grid charging stays on.
    """
    print("\n=== Test: write_time_windows_if_changed hold in charge slot ===")
    cases = [
        # (v2, battery_soc, charge_soc, charge_current, expected mode)
        (True, 60, 60, 50, "Self-Use - No Grid Charging"),
        (True, 61, 60, 50, "Self-Use - No Grid Charging"),
        (True, 60, 60, 0, "Self-Use - No Grid Charging"),
        (True, 40, 60, 50, "Self-Use"),
        (False, 60, 60, 50, "Self-Use - No Grid Charging"),
        (False, 40, 60, 50, "Self-Use"),
    ]
    for v2, battery_soc, charge_soc, charge_current, expected in cases:
        api, inverter_sn = _hold_slot_api(v2, battery_soc, charge_soc, charge_current)
        result = await api.write_time_windows_if_changed(inverter_sn)
        assert result is True, "write_time_windows_if_changed should return True"
        modes = [call["mode"] for call in api.set_storage_mode_calls]
        assert modes == [expected], "v2={} soc={} target={} current={}A: expected [{}], got {}".format(v2, battery_soc, charge_soc, charge_current, expected, modes)

    # Hysteresis: once holding, a dip of 1% stays in the hold rather than re-importing it; more than that
    # charges again. Without a hold to stay in, 1% below the target is an ordinary charge that finishes.
    api, inverter_sn = _hold_slot_api(True, 60, 60)
    for battery_soc, expected in [(60, "Self-Use - No Grid Charging"), (59, "Self-Use - No Grid Charging"), (58, "Self-Use"), (59, "Self-Use"), (60, "Self-Use - No Grid Charging")]:
        api.inverter_details[inverter_sn]["batteryCapacitySoc"] = battery_soc
        api.set_storage_mode_calls = []
        await api.write_time_windows_if_changed(inverter_sn)
        modes = [call["mode"] for call in api.set_storage_mode_calls]
        assert modes == [expected], "hysteresis at soc {}: expected [{}], got {}".format(battery_soc, expected, modes)

    # The hold written for real carries the Battery Reserve bit: 19 on V1 (TOU bit kept), 17 on V2
    for v2, expected_value in [(False, "19"), (True, "17")]:
        api, inverter_sn = _hold_slot_api(v2, 60, 60, real_mode=True)
        await api.write_time_windows_if_changed(inverter_sn)
        values = [call["value"] for call in api.read_and_write_cid_calls if call["cid"] == SOLIS_CID_STORAGE_MODE]
        assert values == [expected_value], "v2={}: expected CID 636 write [{}], got {}".format(v2, expected_value, values)

    # Outside the slot's window the hold ends even though the slot is still programmed
    for v2, expected in [(True, "Self-Use"), (False, "Self-Use - No Timed Charge/Discharge")]:
        api, inverter_sn = _hold_slot_api(v2, 60, 60, now="06:00")
        await api.write_time_windows_if_changed(inverter_sn)
        modes = [call["mode"] for call in api.set_storage_mode_calls]
        assert modes == [expected], "v2={} after the slot: expected [{}], got {}".format(v2, expected, modes)

    print("PASSED: charge slot at target holds without grid charging")
    return False


async def test_compute_solis_mode_value_hold_and_reserve():
    """The hold mode keeps the TOU bit only where it is the slot enable, and battery_reserve sets bit 4.

    Self-Use - No Grid Charging is Self-Use with timed charge/discharge on but grid charging off: 3 on V1
    firmware, where bit 1 enables the slots, and 1 on TOU V2, where the per-slot registers do. The existing
    Self-Use - No Timed Charge/Discharge (1) would switch the V1 slots off and lose the hold.
    battery_reserve=True sets the Battery Reserve bit so the Reserved SOC is a discharge floor; left at None
    the bit is kept as it was, so a Battery Reserve the user turned on is not cleared.
    """
    print("\n=== Test: compute_solis_mode_value hold and battery reserve ===")
    assert compute_solis_mode_value(ENUM_SELF_USE_HOLD, 0) == 3
    assert compute_solis_mode_value(ENUM_SELF_USE_HOLD, 0, drop_tou_bit=True) == 1
    assert compute_solis_mode_value(ENUM_SELF_USE_HOLD, 35) == 3, "grid charging and nothing else cleared from Self-Use"
    assert get_solis_mode_enum(3) == (ENUM_SELF_USE_HOLD, "Self-Use - No Grid Charging")
    assert get_solis_mode_enum(1) == (ENUM_SELF_USE_NO_GRID_CHARGING, "Self-Use - No Timed Charge/Discharge")

    backup = 1 << SOLIS_BIT_BACKUP_MODE
    assert compute_solis_mode_value(ENUM_SELF_USE, 0, battery_reserve=True) == 35 | backup
    assert compute_solis_mode_value(ENUM_SELF_USE, 0, drop_tou_bit=True, battery_reserve=True) == 49
    assert compute_solis_mode_value(ENUM_SELF_USE_NO_GRID_CHARGING, 0, battery_reserve=True) == 17
    assert compute_solis_mode_value(ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, 0, battery_reserve=True) == 80
    assert compute_solis_mode_value(ENUM_SELF_USE, backup) == 35 | backup, "bit 4 is kept when battery_reserve is not asked for"
    assert compute_solis_mode_value(ENUM_SELF_USE, 0) == 35, "and not added"
    assert get_solis_mode_enum(49) == (ENUM_SELF_USE, "Self-Use")
    assert get_solis_mode_enum(80) == (ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, "Feed-in priority - No Timed Charge/Discharge")

    print("PASSED: hold mode and battery reserve bit")
    return False


async def test_storage_mode_always_sets_battery_reserve():
    """set_storage_mode_if_needed always keeps the Battery Reserve bit on, so the Battery Reserve SOC is honoured.

    set_reserve_enable only says whether Predbat may change that SOC (reserve_min, or SoC + 1 for a hold). With
    it off the user manages the reserve themselves, but it is still their reserve: the inverter enforces it,
    and Predbat plans against it, whichever way the switch is set.
    """
    print("\n=== Test: storage mode always sets the Battery Reserve bit ===")
    for reserve_enable, mode, cached, expected in [
        (True, "Self-Use", "1", "49"),
        (True, "Self-Use - No Timed Charge/Discharge", "33", "17"),
        (True, "Feed-in priority - No Timed Charge/Discharge", "1", "80"),
        (False, "Self-Use", "1", "49"),
        (False, "Self-Use - No Timed Charge/Discharge", "33", "17"),
    ]:
        api = MockSolisAPI()
        api._test_v2_mode = True
        inverter_sn = "RES001"
        api.inverter_sn = [inverter_sn]
        api.base.args["set_reserve_enable"] = reserve_enable
        api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: cached}
        await api.set_storage_mode_if_needed(inverter_sn, mode)
        values = [call["value"] for call in api.read_and_write_cid_calls if call["cid"] == SOLIS_CID_STORAGE_MODE]
        assert values == [expected], "set_reserve_enable={} {} from {}: expected [{}], got {}".format(reserve_enable, mode, cached, expected, values)

    print("PASSED: Battery Reserve bit always set")
    return False


async def test_number_event_soc_limit_shows_at_once():
    """A battery SOC limit change shows in the cache and its entity at once; the write waits in the queue.

    Predbat checks a write within write_and_poll_sleep (2s on SolisCloud), but events other than slot schedule
    ones are only handled at the top of the next run(), up to a minute later - so the requested value is shown
    straight away, and the queued handler writes it and refreshes the cache from what the inverter reports.
    """
    print("\n=== Test: number_event SOC limit shows at once ===")
    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_BATTERY_RESERVE_SOC: "10"}
    entity_id = f"number.predbat_solis_{inverter_sn}_reserve_soc"

    await api.number_event(entity_id, 55)
    assert api.cached_values[inverter_sn][SOLIS_CID_BATTERY_RESERVE_SOC] == "55", api.cached_values[inverter_sn]
    assert api.dashboard_items[entity_id]["state"] == "55", api.dashboard_items.get(entity_id)
    assert api.dashboard_items[entity_id]["attributes"]["unit_of_measurement"] == "%"
    assert not [call for call in api.read_and_write_cid_calls if call["cid"] == SOLIS_CID_BATTERY_RESERVE_SOC], "the write waits for the queue"
    assert len(api.queued_events) == 1, api.queued_events

    handler, *args = api.queued_events.pop(0)
    await handler(*args)
    writes = [call["value"] for call in api.read_and_write_cid_calls if call["cid"] == SOLIS_CID_BATTERY_RESERVE_SOC]
    assert writes == ["55"], writes

    print("PASSED: SOC limit change shown at once, written from the queue")
    return False


async def test_reads_recover_after_soc_limit_shown_before_first_poll():
    """A SOC limit shown before the first successful poll must not break every later read.

    When the datalogger refuses the startup poll (B0600), Predbat still writes reserve_soc, and
    show_soc_limit_now() creates cached_values[sn] with no cached_infos[sn]. The read paths only
    created both caches when cached_values had no entry, so every later poll and single-CID read
    raised KeyError(sn) and the inverter stayed unread until the pod restarted.
    """
    print("\n=== Test: reads recover after a SOC limit was shown before the first poll ===")
    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    await api.number_event(f"number.predbat_solis_{inverter_sn}_reserve_soc", 12)
    assert inverter_sn in api.cached_values and inverter_sn not in api.cached_infos, (api.cached_values, api.cached_infos)

    async def read_batch(sn, cids):
        """Return one CID as SolisCloud's batch read would"""
        return {SOLIS_CID_STORAGE_MODE: "35"}, {SOLIS_CID_STORAGE_MODE: {"cid": str(SOLIS_CID_STORAGE_MODE), "msg": "35"}}

    api.read_batch = read_batch
    assert await api.poll_inverter_data(inverter_sn, [SOLIS_CID_STORAGE_MODE]) is True, "poll should succeed"
    assert api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE] == "35", api.cached_values
    assert api.cached_values[inverter_sn][SOLIS_CID_BATTERY_RESERVE_SOC] == "12", "the shown SOC limit should survive the poll"
    assert api.cached_infos[inverter_sn][SOLIS_CID_STORAGE_MODE]["msg"] == "35", api.cached_infos

    # The single-CID read path had the same guard
    del api.cached_infos[inverter_sn]

    async def execute_request(endpoint, payload):
        """Return a single CID read"""
        return {"msg": "20"}

    async def no_retry(operation, *args, **kwargs):
        """Run the operation once"""
        return await operation()

    api._execute_request = execute_request
    api._with_retry = no_retry
    value, _ = await api.read_cid(inverter_sn, SOLIS_CID_BATTERY_RESERVE_SOC)
    assert value == "20", value
    assert api.cached_infos[inverter_sn][SOLIS_CID_BATTERY_RESERVE_SOC]["msg"] == "20", api.cached_infos

    print("PASSED: reads recover after a SOC limit was shown before the first poll")
    return False


async def test_warns_when_reserve_is_the_over_discharge_soc():
    """A reserve binding still pointing at the over-discharge SOC is warned about.

    automatic_config() used to bind reserve there, so a manual (solis_automatic: false) setup copied from it
    would now have Predbat raise the over-discharge SOC - a safety floor it otherwise never writes - to hold
    the battery, and battery_min_soc would follow it up.
    """
    print("\n=== Test: warn when reserve is the over-discharge SOC ===")
    api = MockSolisAPI()
    api.base.args["reserve"] = ["number.predbat_solis_123456_over_discharge_soc"]
    api.warn_reserve_bound_to_over_discharge_soc()
    assert any("over_discharge_soc" in msg and msg.startswith("Warn:") for msg in api.log_messages), api.log_messages

    api = MockSolisAPI()
    api.base.args["reserve"] = ["number.predbat_solis_123456_reserve_soc"]
    api.warn_reserve_bound_to_over_discharge_soc()
    assert not any(msg.startswith("Warn:") for msg in api.log_messages), api.log_messages

    print("PASSED: over-discharge reserve binding warned about")
    return False


async def test_write_time_windows_v1_slot_detection():
    """Test V1 mode slot detection for active charge/discharge windows"""
    print("\n=== Test: write_time_windows_if_changed V1 mode slot detection ===")

    api = MockSolisAPI()
    api._test_v2_mode = False  # V1 mode
    api._mock_storage_mode = True  # Mock storage mode tracking
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Setup time windows with charge slot 1 active from 02:00-05:00
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 95,
            "charge_current": 50,
            "charge_enable": 1,
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "discharge_soc": 15,
            "discharge_current": 30,
            "discharge_enable": 1,
            "field_length": 18,
        },
        2: {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
            "field_length": 18,
        },
    }

    # Initialize cache
    api.cached_values[inverter_sn] = {}

    # Mock current time to be during charge slot (03:00)
    mock_now = MagicMock()
    mock_now.strftime.return_value = "03:00"
    api._test_now_utc_exact = mock_now

    # Call the function
    result = await api.write_time_windows_if_changed(inverter_sn)
    api._test_now_utc_exact = None

    # Verify results
    assert result is True, "write_time_windows_if_changed should return True"

    # Check that charge_soc_to_write was detected and logged
    charge_log = any("In charge slot" in msg and "95%" in msg for msg in api.log_messages)
    assert charge_log, "Should log that we're in charge slot with target SOC"

    print("PASSED: V1 mode detects active time slots correctly")
    return False


async def test_write_time_windows_v1_discharge_slot_detection():
    """Test V1 mode discharge slot detection — reproduces the bug where a discharge window
    was set up but Predbat set storage mode to 'Self-Use - No Timed Charge/Discharge', blocking
    the discharge.  The root cause was using UTC time instead of local time for slot comparison."""
    print("\n=== Test: write_time_windows_if_changed V1 mode discharge slot detection ===")

    api = MockSolisAPI()
    api._test_v2_mode = False  # V1 mode
    api._mock_storage_mode = True  # Track storage mode calls
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Discharge window 21:30-23:59 (like the reporter's slot)
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 50,
            "charge_enable": 0,
            "discharge_start_time": "21:30",
            "discharge_end_time": "23:59",
            "discharge_soc": 15,
            "discharge_current": 30,
            "discharge_enable": 1,
            "field_length": 18,
        },
    }
    api.cached_values[inverter_sn] = {}
    api.inverter_details[inverter_sn] = {"batteryCapacitySoc": 50}

    # Mock local time to 21:43 — inside the discharge window
    mock_now = MagicMock()
    mock_now.strftime.return_value = "21:43"
    api._test_now_utc_exact = mock_now

    result = await api.write_time_windows_if_changed(inverter_sn)
    api._test_now_utc_exact = None

    assert result is True, "write_time_windows_if_changed should return True"

    # Must detect we are inside the discharge slot and use 'Self-Use', NOT 'Self-Use - No Timed Charge/Discharge'
    discharge_log = any("In discharge slot" in msg for msg in api.log_messages)
    assert discharge_log, "Should log that we're in discharge slot"

    storage_calls = api.set_storage_mode_calls
    assert len(storage_calls) == 1, f"Expected 1 storage mode call, got {len(storage_calls)}"
    assert storage_calls[0]["mode"] == "Self-Use", f"Storage mode should be 'Self-Use' when inside discharge window, got '{storage_calls[0]['mode']}'"

    print("PASSED: V1 mode correctly detects active discharge slot and sets Self-Use storage mode")
    return False


async def test_write_time_windows_v1_local_time_not_utc():
    """Regression test: V1 slot detection must use local time, not UTC.
    A BST user (UTC+1) with a discharge window at 21:30-23:59 local time would see
    UTC time as 20:30-22:59.  At local 21:43 (UTC 20:43) the window is active in local
    time but would appear inactive if UTC were used, causing TOU to be disabled."""
    print("\n=== Test: write_time_windows_if_changed V1 mode uses local time not UTC ===")

    api = MockSolisAPI()
    api._test_v2_mode = False
    api._mock_storage_mode = True
    inverter_sn = "TEST123"
    api.inverter_sn = [inverter_sn]

    # Discharge window 21:30-23:59 local time
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 50,
            "charge_enable": 0,
            "discharge_start_time": "21:30",
            "discharge_end_time": "23:59",
            "discharge_soc": 15,
            "discharge_current": 30,
            "discharge_enable": 1,
            "field_length": 18,
        },
    }
    api.cached_values[inverter_sn] = {}
    api.inverter_details[inverter_sn] = {"batteryCapacitySoc": 50}

    # Simulate local time 21:43 (inside window) — this is what now_utc_exact returns
    mock_local = MagicMock()
    mock_local.strftime.return_value = "21:43"
    api._test_now_utc_exact = mock_local
    result_inside = await api.write_time_windows_if_changed(inverter_sn)
    api._test_now_utc_exact = None

    assert result_inside is True
    assert any("In discharge slot" in m for m in api.log_messages), "Should detect discharge slot at local 21:43"
    inside_mode = api.set_storage_mode_calls[-1]["mode"]
    assert inside_mode == "Self-Use", f"Expected 'Self-Use' at local 21:43, got '{inside_mode}'"

    # Now simulate UTC time 20:43 (1 hour behind, outside window) — the old buggy behaviour
    api.log_messages.clear()
    api.set_storage_mode_calls.clear()

    mock_utc = MagicMock()
    mock_utc.strftime.return_value = "20:43"
    api._test_now_utc_exact = mock_utc
    result_outside = await api.write_time_windows_if_changed(inverter_sn)
    api._test_now_utc_exact = None

    assert result_outside is True
    outside_mode = api.set_storage_mode_calls[-1]["mode"]
    assert outside_mode == "Self-Use - No Timed Charge/Discharge", f"With UTC time 20:43 (outside window) expected 'Self-Use - No Timed Charge/Discharge', got '{outside_mode}'"

    # The fix ensures now_utc_exact (local time) is used, so 21:43 local → Self-Use (in slot)
    # If UTC were used (20:43), result would be Self-Use - No Timed Charge/Discharge (outside slot)
    print("PASSED: V1 mode uses local time for slot detection (regression: UTC offset no longer causes missed discharge windows)")
    return False


async def test_encode_time_windows_variant1():
    """Test encoding time windows in variant 1 format (18 fields, 6 per slot)"""
    print("\n=== Test: encode_time_windows variant 1 ===")

    api = MockSolisAPI()
    inverter_sn = "TEST123"

    # Setup time windows with variant 1 format (18 fields)
    time_windows = {
        1: {
            "charge_current": 62,
            "discharge_current": 45,
            "charge_start_time": "02:00",
            "charge_end_time": "05:30",
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "field_length": 18,
        },
        2: {
            "charge_current": 30,
            "discharge_current": 20,
            "charge_start_time": "23:00",
            "charge_end_time": "01:00",
            "discharge_start_time": "12:00",
            "discharge_end_time": "14:00",
            "field_length": 18,
        },
        3: {
            "charge_current": 0,
            "discharge_current": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "field_length": 18,
        },
    }

    # Call encode_time_windows
    result = await api.encode_time_windows(inverter_sn, time_windows)

    # Expected format: charge_current, discharge_current, charge_start, charge_end, discharge_start, discharge_end (repeated 3 times)
    expected = "62,45,02:00,05:30,16:00,19:00,30,20,23:00,01:00,12:00,14:00,0,0,00:00,00:00,00:00,00:00"

    assert result == expected, f"Expected '{expected}', got '{result}'"

    # Verify log message
    log_msg = any("Encoding time windows variant 1 (18 fields)" in msg for msg in api.log_messages)
    assert log_msg, "Should log variant 1 encoding"

    print("PASSED: Variant 1 encoding works correctly")
    return False


async def test_encode_time_windows_variant2():
    """Test encoding time windows in variant 2 format (12 fields, 4 per slot)"""
    print("\n=== Test: encode_time_windows variant 2 ===")

    api = MockSolisAPI()
    inverter_sn = "TEST456"

    # Setup time windows with variant 2 format (12 fields)
    time_windows = {
        1: {
            "charge_current": 62,
            "discharge_current": 45,
            "charge_start_time": "02:00",
            "charge_end_time": "05:30",
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "field_length": 12,
        },
        2: {
            "charge_current": 30,
            "discharge_current": 20,
            "charge_start_time": "23:00",
            "charge_end_time": "01:00",
            "discharge_start_time": "12:00",
            "discharge_end_time": "14:00",
            "field_length": 12,
        },
        3: {
            "charge_current": 0,
            "discharge_current": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "field_length": 12,
        },
    }

    # Call encode_time_windows
    result = await api.encode_time_windows(inverter_sn, time_windows)

    # Expected format: charge_current, discharge_current, charge_time_slot, discharge_time_slot (repeated 3 times)
    expected = "62,45,02:00-05:30,16:00-19:00,30,20,23:00-01:00,12:00-14:00,0,0,00:00-00:00,00:00-00:00"

    assert result == expected, f"Expected '{expected}', got '{result}'"

    # Verify log message
    log_msg = any("Encoding time windows variant 2 (12 fields)" in msg for msg in api.log_messages)
    assert log_msg, "Should log variant 2 encoding"

    print("PASSED: Variant 2 encoding works correctly")
    return False


async def test_encode_time_windows_empty():
    """Test encoding with empty time windows"""
    print("\n=== Test: encode_time_windows empty input ===")

    api = MockSolisAPI()
    inverter_sn = "TEST789"

    # Call with empty dict
    result = await api.encode_time_windows(inverter_sn, {})

    # Should return None and log warning
    assert result is None, "Should return None for empty time_windows"

    warn_msg = any("No time windows data provided" in msg for msg in api.log_messages)
    assert warn_msg, "Should log warning for empty time_windows"

    print("PASSED: Empty time windows handled correctly")
    return False


async def test_encode_time_windows_defaults():
    """Test encoding with missing fields uses defaults"""
    print("\n=== Test: encode_time_windows with defaults ===")

    api = MockSolisAPI()
    inverter_sn = "TEST999"

    # Setup time windows with only field_length, all other fields should use defaults
    time_windows = {
        1: {
            "field_length": 18,
        },
        2: {
            "charge_current": 50,  # Only some fields
            "field_length": 18,
        },
        3: {
            "field_length": 18,
        },
    }

    # Call encode_time_windows
    result = await api.encode_time_windows(inverter_sn, time_windows)

    # Expected: all missing values default to 0 for current, "00:00" for times
    expected = "0,0,00:00,00:00,00:00,00:00,50,0,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00"

    assert result == expected, f"Expected '{expected}', got '{result}'"

    print("PASSED: Default values handled correctly")
    return False


async def test_encode_decode_roundtrip_variant1():
    """Test that encode -> decode -> encode produces the same result (variant 1)"""
    print("\n=== Test: encode/decode roundtrip variant 1 ===")

    api = MockSolisAPI()
    inverter_sn = "ROUNDTRIP1"

    # Original time windows with variant 1 format
    original_windows = {
        1: {
            "charge_current": 62,
            "discharge_current": 45,
            "charge_start_time": "02:00",
            "charge_end_time": "05:30",
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "field_length": 18,
        },
        2: {
            "charge_current": 30,
            "discharge_current": 20,
            "charge_start_time": "23:00",
            "charge_end_time": "01:00",
            "discharge_start_time": "12:00",
            "discharge_end_time": "14:00",
            "field_length": 18,
        },
        3: {
            "charge_current": 0,
            "discharge_current": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "field_length": 18,
        },
    }

    # Encode the original windows
    encoded1 = await api.encode_time_windows(inverter_sn, original_windows)
    assert encoded1 is not None, "First encoding should succeed"

    # Store encoded result in cache (decode_time_windows reads from cache)
    api.cached_values[inverter_sn] = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: encoded1, SOLIS_CID_BATTERY_FORCE_CHARGE_SOC: "95", SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC: "10"}

    # Decode the encoded result
    decoded_windows = await api.decode_time_windows(inverter_sn)
    assert decoded_windows is not None, "Decoding should succeed"

    # Encode the decoded result
    encoded2 = await api.encode_time_windows(inverter_sn, decoded_windows)
    assert encoded2 is not None, "Second encoding should succeed"

    # Compare the two encoded strings
    assert encoded1 == encoded2, f"Roundtrip encoding mismatch:\n  Original: {encoded1}\n  Roundtrip: {encoded2}"

    print("PASSED: Variant 1 roundtrip encoding matches")
    return False


async def test_encode_decode_roundtrip_variant2():
    """Test that encode -> decode -> encode produces the same result (variant 2)"""
    print("\n=== Test: encode/decode roundtrip variant 2 ===")

    api = MockSolisAPI()
    inverter_sn = "ROUNDTRIP2"

    # Original time windows with variant 2 format
    original_windows = {
        1: {
            "charge_current": 62,
            "discharge_current": 45,
            "charge_start_time": "02:00",
            "charge_end_time": "05:30",
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "field_length": 12,
        },
        2: {
            "charge_current": 30,
            "discharge_current": 20,
            "charge_start_time": "23:00",
            "charge_end_time": "01:00",
            "discharge_start_time": "12:00",
            "discharge_end_time": "14:00",
            "field_length": 12,
        },
        3: {
            "charge_current": 0,
            "discharge_current": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "field_length": 12,
        },
    }

    # Encode the original windows
    encoded1 = await api.encode_time_windows(inverter_sn, original_windows)
    assert encoded1 is not None, "First encoding should succeed"

    # Store encoded result in cache (decode_time_windows reads from cache)
    api.cached_values[inverter_sn] = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: encoded1, SOLIS_CID_BATTERY_FORCE_CHARGE_SOC: "95", SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC: "10"}

    # Decode the encoded result
    decoded_windows = await api.decode_time_windows(inverter_sn)
    assert decoded_windows is not None, "Decoding should succeed"

    # Encode the decoded result
    encoded2 = await api.encode_time_windows(inverter_sn, decoded_windows)
    assert encoded2 is not None, "Second encoding should succeed"

    # Compare the two encoded strings
    assert encoded1 == encoded2, f"Roundtrip encoding mismatch:\n  Original: {encoded1}\n  Roundtrip: {encoded2}"

    print("PASSED: Variant 2 roundtrip encoding matches")
    return False


async def test_publish_entities():
    """Test publish_entities creates all expected Home Assistant entities"""
    print("\n=== Test: publish_entities ===")

    api = MockSolisAPI()
    inverter_sn = "TEST_PUBLISH"
    api.inverter_sn = [inverter_sn]

    # Setup inverter details (from detail API)
    api.inverter_details[inverter_sn] = {
        "inverterName": "Test Inverter",
        "homeLoadTotalEnergy": 1234.5,
        "gridSellTodayEnergy": 12.3,
        "gridSellTodayEnergyStr": "kWh",
        "gridPurchasedTodayEnergy": 8.7,
        "gridPurchasedTodayEnergyStr": "kWh",
        "batteryCapacitySoc": 85,
        "batteryHealthSoh": 0,  # documented, valid API response (issue #4494) - must not publish as 0% health
        "maxChargePowerW": 5000,
        "eTotal": 9876.5,
        "eTotalStr": "kWh",
        "pac": 2.5,
        "pacStr": "kW",
        "productModel": "Solis-5G-Hybrid",
        "inverterTemperature": 35.2,
        "batteryPower": 1.5,
        "batteryPowerStr": "kW",
        "batteryTodayChargeEnergy": 5.2,
        "batteryTodayChargeEnergyStr": "kWh",
        "batteryTodayDischargeEnergy": 3.8,
        "batteryTodayDischargeEnergyStr": "kWh",
        "batteryVoltage": 52.3,
        "batteryVoltageStr": "V",
        "batteryCurrent": 28.7,
        "batteryCurrentStr": "A",
        "familyLoadPower": 3.2,
        "familyLoadPowerStr": "kW",
        "psum": -1.2,
        "psumStr": "kW",
        "uPv1": 285.3,
        "uPv2": 272.1,
        "pvVoltageStr": "V",
    }

    # Setup cached CID values
    from solis import (
        SOLIS_CID_STORAGE_MODE,
        SOLIS_CID_ALLOW_EXPORT,
        SOLIS_CID_BATTERY_RESERVE_SOC,
        SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC,
        SOLIS_CID_BATTERY_FORCE_CHARGE_SOC,
        SOLIS_CID_BATTERY_RECOVERY_SOC,
        SOLIS_CID_BATTERY_MAX_CHARGE_SOC,
        SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT,
        SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT,
        SOLIS_CID_POWER_LIMIT,
        SOLIS_CID_MAX_OUTPUT_POWER,
        SOLIS_CID_MAX_EXPORT_POWER,
        SOLIS_CID_BATTERY_CAPACITY,
    )

    api.cached_values[inverter_sn] = {
        SOLIS_CID_STORAGE_MODE: "35",  # Self-use mode with TOU
        SOLIS_CID_ALLOW_EXPORT: "0",  # Export allowed
        SOLIS_CID_BATTERY_RESERVE_SOC: "10",
        SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC: "15",
        SOLIS_CID_BATTERY_FORCE_CHARGE_SOC: "95",
        SOLIS_CID_BATTERY_RECOVERY_SOC: "20",
        SOLIS_CID_BATTERY_MAX_CHARGE_SOC: "100",
        SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "50",
        SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "50",
        SOLIS_CID_POWER_LIMIT: "100",
        SOLIS_CID_MAX_OUTPUT_POWER: "100",
        SOLIS_CID_MAX_EXPORT_POWER: "5000",
        SOLIS_CID_BATTERY_CAPACITY: "100",  # 100 Ah
    }

    # Setup time windows (slot 1 active, others disabled)
    api.charge_discharge_time_windows[inverter_sn] = {
        1: {
            "charge_enable": 1,
            "charge_start_time": "02:00",
            "charge_end_time": "05:00",
            "charge_soc": 95,
            "charge_current": 50,
            "discharge_enable": 1,
            "discharge_start_time": "16:00",
            "discharge_end_time": "19:00",
            "discharge_soc": 15,
            "discharge_current": 30,
        },
        2: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100,
            "charge_current": 0,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10,
            "discharge_current": 0,
        },
    }

    # Setup max currents
    api.max_charge_current[inverter_sn] = 50
    api.max_discharge_current[inverter_sn] = 50

    # Configured nominal pack voltage (issue #4493) - deliberately distinct from the fixture's
    # live batteryVoltage (52.3V) so that the assertions below pin down which of the two every
    # derived value uses. Since #5090 that is the configured voltage for all of them; the live
    # reading survives only as the battery_voltage sensor.
    api.nominal_pack_voltage = 512.0

    # Call publish_entities
    await api.publish_entities()

    # Verify key entities were created
    prefix = api.prefix
    inverter_sn_lower = inverter_sn.lower()

    # Check some sensor entities
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soc" in api.dashboard_items, "Battery SOC sensor should be published"
    battery_soc_item = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soc"]
    assert battery_soc_item["state"] == 85, f"Battery SOC should be 85, got {battery_soc_item['state']}"
    assert battery_soc_item["attributes"]["unit_of_measurement"] == "%", "Battery SOC should have % unit"

    # Check charge slot 1 controls
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_charge_slot1_enable" in api.dashboard_items, "Charge slot 1 enable switch should be published"
    charge_enable = api.dashboard_items[f"switch.{prefix}_solis_{inverter_sn_lower}_charge_slot1_enable"]
    assert charge_enable["state"] == "on", "Charge slot 1 should be enabled"

    assert f"select.{prefix}_solis_{inverter_sn_lower}_charge_slot1_start_time" in api.dashboard_items, "Charge slot 1 start time should be published"
    charge_start = api.dashboard_items[f"select.{prefix}_solis_{inverter_sn_lower}_charge_slot1_start_time"]
    assert charge_start["state"] == "02:00:00", f"Charge start time should be 02:00:00, got {charge_start['state']}"

    assert f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot1_soc" in api.dashboard_items, "Charge slot 1 SOC should be published"
    charge_soc = api.dashboard_items[f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot1_soc"]
    assert charge_soc["state"] == 95, f"Charge SOC should be 95, got {charge_soc['state']}"

    # Check power conversion (amps to watts), using the configured nominal pack voltage (512V) -
    # not the old hard-coded 48.0V (issue #4493), and not the live 52.3V reading (issue #5090)
    assert f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot1_power" in api.dashboard_items, "Charge slot 1 power should be published"
    charge_power = api.dashboard_items[f"number.{prefix}_solis_{inverter_sn_lower}_charge_slot1_power"]
    expected_power = int(50 * 512.0)  # 50A * 512.0V (configured nominal, not the live reading)
    assert charge_power["state"] == expected_power, f"Charge power should be {expected_power}W, got {charge_power['state']}"
    assert charge_power["attributes"]["unit_of_measurement"] == "W", "Charge power should have W unit"

    # Check discharge slot 1 controls
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_discharge_slot1_enable" in api.dashboard_items, "Discharge slot 1 enable switch should be published"
    discharge_enable = api.dashboard_items[f"switch.{prefix}_solis_{inverter_sn_lower}_discharge_slot1_enable"]
    assert discharge_enable["state"] == "on", "Discharge slot 1 should be enabled"

    # Check storage mode selector
    assert f"select.{prefix}_solis_{inverter_sn_lower}_storage_mode" in api.dashboard_items, "Storage mode selector should be published"

    # Check switches (battery reserve, grid charging, TOU, export)
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_battery_reserve" in api.dashboard_items, "Battery reserve switch should be published"
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_allow_grid_charging" in api.dashboard_items, "Grid charging switch should be published"
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_time_of_use" in api.dashboard_items, "TOU switch should be published"
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_allow_export" in api.dashboard_items, "Export switch should be published"

    # Check SOC limit numbers
    assert f"number.{prefix}_solis_{inverter_sn_lower}_reserve_soc" in api.dashboard_items, "Reserve SOC should be published"
    reserve_soc = api.dashboard_items[f"number.{prefix}_solis_{inverter_sn_lower}_reserve_soc"]
    assert reserve_soc["state"] == "10", f"Reserve SOC should be 10, got {reserve_soc['state']}"

    # Check max power numbers (converted from amps using the configured nominal pack voltage,
    # 512V - not the old hard-coded 48.0V per issue #4493, nor the live 52.3V per issue #5090)
    assert f"number.{prefix}_solis_{inverter_sn_lower}_max_charge_power" in api.dashboard_items, "Max charge power should be published"
    max_charge = api.dashboard_items[f"number.{prefix}_solis_{inverter_sn_lower}_max_charge_power"]
    expected_max_power = int(50 * 512.0)  # 50A * 512.0V (configured nominal, not the live reading)
    assert max_charge["state"] == expected_max_power, f"Max charge power should be {expected_max_power}W, got {max_charge['state']}"

    # Check battery capacity calculation (Ah to kWh), using the configured nominal PACK voltage
    # (512V) rather than the live measured voltage (issue #4493)
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_capacity" in api.dashboard_items, "Battery capacity should be published"
    battery_cap = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_capacity"]
    expected_kwh = round(100 * 512.0 / 1000.0, 2)  # 100Ah * 512.0V / 1000 = 51.2 kWh
    assert battery_cap["state"] == expected_kwh, f"Battery capacity should be {expected_kwh}kWh, got {battery_cap['state']}"
    assert battery_cap["attributes"]["unit_of_measurement"] == "kWh", "Battery capacity should have kWh unit"

    # Check that slot 2 entities are also published (even if disabled)
    assert f"switch.{prefix}_solis_{inverter_sn_lower}_charge_slot2_enable" in api.dashboard_items, "Charge slot 2 should be published"
    charge2_enable = api.dashboard_items[f"switch.{prefix}_solis_{inverter_sn_lower}_charge_slot2_enable"]
    assert charge2_enable["state"] == "off", "Charge slot 2 should be disabled"

    # Check detail API sensors
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_pv_power" in api.dashboard_items, "PV power should be published"
    pv_power = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_pv_power"]
    assert pv_power["state"] == 2.5, f"PV power should be 2.5, got {pv_power['state']}"

    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_power" in api.dashboard_items, "Battery power should be published"
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_load_power" in api.dashboard_items, "Load power should be published"
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_grid_power" in api.dashboard_items, "Grid power should be published"

    # Check battery energy charged/discharged today sensors
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_charged_today" in api.dashboard_items, "Battery energy charged today should be published"
    charged_today = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_charged_today"]
    assert charged_today["state"] == 5.2, f"Battery energy charged today should be 5.2, got {charged_today['state']}"

    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_discharged_today" in api.dashboard_items, "Battery energy discharged today should be published"
    discharged_today = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_energy_discharged_today"]
    assert discharged_today["state"] == 3.8, f"Battery energy discharged today should be 3.8, got {discharged_today['state']}"

    # Check PV voltage sensors
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_pv1_voltage" in api.dashboard_items, "PV1 voltage should be published"
    pv1_voltage = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_pv1_voltage"]
    assert pv1_voltage["state"] == 285.3, f"PV1 voltage should be 285.3, got {pv1_voltage['state']}"
    assert pv1_voltage["attributes"]["unit_of_measurement"] == "V", "PV1 voltage should have V unit"

    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_pv2_voltage" in api.dashboard_items, "PV2 voltage should be published"
    pv2_voltage = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_pv2_voltage"]
    assert pv2_voltage["state"] == 272.1, f"PV2 voltage should be 272.1, got {pv2_voltage['state']}"
    assert pv2_voltage["attributes"]["unit_of_measurement"] == "V", "PV2 voltage should have V unit"

    # A batteryHealthSoh of 0 is published as-is (0.0) - it's ambiguous (flaky API vs genuinely
    # unhealthy battery) so it's reported honestly rather than assumed to mean "fully healthy".
    # It's Inverter.__init__ that protects battery_scaling itself from a 0/negative reading.
    assert f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soh" in api.dashboard_items, "Battery SOH should be published"
    battery_soh = api.dashboard_items[f"sensor.{prefix}_solis_{inverter_sn_lower}_battery_soh"]
    assert battery_soh["state"] == 0.0, f"Battery SOH of 0 should be published as-is (0.0), got {battery_soh['state']}"

    print(f"PASSED: publish_entities created {len(api.dashboard_items)} entities correctly")
    return False


async def test_select_event_storage_mode():
    """Test select_event for storage mode changes"""
    print("\n=== Test: select_event storage mode ===")

    api = MockSolisAPI()
    inverter_sn = "123456"  # Use a simple SN without underscores
    api.inverter_sn = [inverter_sn]

    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "33"}

    # Setup time windows (required for publish_entities)
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_soc": 95, "charge_current": 50}}

    api.max_charge_current[inverter_sn] = 50
    api.max_discharge_current[inverter_sn] = 50

    # Use mock mode for set_storage_mode_if_needed tracking
    api._mock_storage_mode = True
    api.set_storage_mode_calls = []

    # Call select_event with storage mode change
    entity_id = f"select.predbat_solis_{inverter_sn}_storage_mode"
    value = "Self-Use"  # Text value from SOLIS_STORAGE_MODES (note: with hyphen, not "Self Use")

    await api.select_event_handler(entity_id, value)

    # Verify set_storage_mode_if_needed was called
    assert len(api.set_storage_mode_calls) == 1, "set_storage_mode_if_needed should be called once"
    call = api.set_storage_mode_calls[0]
    assert call["inverter_sn"] == inverter_sn, f"Expected inverter_sn {inverter_sn}, got {call['inverter_sn']}"

    # The mode text should be passed through
    assert call["mode"] == "Self-Use", f"Expected mode 'Self-Use', got {call['mode']}"

    print("PASSED: Storage mode select event handled correctly")
    return False


async def test_select_event_charge_time():
    """Test select_event for charge slot time changes"""
    print("\n=== Test: select_event charge time ===")

    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "00:00", "charge_end_time": "00:00", "charge_soc": 95, "charge_current": 50}}

    api.max_charge_current[inverter_sn] = 50
    api.max_discharge_current[inverter_sn] = 50

    # Call select_event for start time
    entity_id = f"select.predbat_solis_{inverter_sn}_charge_slot1_start_time"
    value = "02:00:00"  # HH:MM:SS format from select

    await api.select_event_handler(entity_id, value)

    # Verify time was updated (should strip seconds)
    slot_data = api.charge_discharge_time_windows[inverter_sn][1]
    assert slot_data["charge_start_time"] == "02:00", f"Expected 02:00, got {slot_data['charge_start_time']}"

    # Call select_event for end time
    entity_id = f"select.predbat_solis_{inverter_sn}_charge_slot1_end_time"
    value = "05:30:00"

    await api.select_event_handler(entity_id, value)

    # Verify end time was updated
    slot_data = api.charge_discharge_time_windows[inverter_sn][1]
    assert slot_data["charge_end_time"] == "05:30", f"Expected 05:30, got {slot_data['charge_end_time']}"

    print("PASSED: Charge time select events handled correctly")
    return False


async def test_select_event_discharge_time():
    """Test select_event for discharge slot time changes"""
    print("\n=== Test: select_event discharge time ===")

    api = MockSolisAPI()
    inverter_sn = "789012"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {2: {"discharge_enable": 1, "discharge_start_time": "00:00", "discharge_end_time": "00:00", "discharge_soc": 15, "discharge_current": 30}}

    api.max_charge_current[inverter_sn] = 50
    api.max_discharge_current[inverter_sn] = 50

    # Call select_event for discharge start time
    entity_id = f"select.predbat_solis_{inverter_sn}_discharge_slot2_start_time"
    value = "16:00:00"

    await api.select_event_handler(entity_id, value)

    # Verify time was updated
    slot_data = api.charge_discharge_time_windows[inverter_sn][2]
    assert slot_data["discharge_start_time"] == "16:00", f"Expected 16:00, got {slot_data['discharge_start_time']}"

    # Call select_event for discharge end time
    entity_id = f"select.predbat_solis_{inverter_sn}_discharge_slot2_end_time"
    value = "19:30:00"

    await api.select_event_handler(entity_id, value)

    # Verify end time was updated
    slot_data = api.charge_discharge_time_windows[inverter_sn][2]
    assert slot_data["discharge_end_time"] == "19:30", f"Expected 19:30, got {slot_data['discharge_end_time']}"

    print("PASSED: Discharge time select events handled correctly")
    return False


async def test_select_event_unknown_inverter():
    """Test select_event with unknown inverter (should log warning)"""
    print("\n=== Test: select_event unknown inverter ===")

    api = MockSolisAPI()
    api.inverter_sn = ["999999"]

    # Call select_event with unknown inverter
    entity_id = "select.predbat_solis_888888_charge_slot1_start_time"  # 888888 is unknown
    value = "02:00:00"

    await api.select_event_handler(entity_id, value)

    # Verify warning was logged
    warn_log = any("Unknown inverter" in msg and "888888" in msg for msg in api.log_messages)
    assert warn_log, "Should log warning for unknown inverter"

    print("PASSED: Unknown inverter handled correctly")
    return False


async def test_switch_event_charge_enable():
    """Test switch_event for charge slot enable/disable"""
    print("\n=== Test: switch_event charge enable ===")

    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    # Setup cached values for charge enable CID
    enable_cid = SOLIS_CID_CHARGE_ENABLE_BASE  # Slot 1 = base + 0
    api.cached_values[inverter_sn] = {enable_cid: "0"}  # Initially disabled

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 0, "charge_start_time": "02:00", "charge_end_time": "05:00", "charge_soc": 95, "charge_current": 50}}

    # Test turn_on service
    entity_id = f"switch.predbat_solis_{inverter_sn}_charge_slot1_enable"
    await api.switch_event_handler(entity_id, "turn_on")

    # Verify enable was updated in cache
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_enable"] == 1, "Charge enable should be 1 after turn_on"

    # Test turn_off service
    await api.switch_event_handler(entity_id, "turn_off")
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_enable"] == 0, "Charge enable should be 0 after turn_off"

    # Test toggle service - update cached_values to reflect current state
    api.cached_values[inverter_sn][enable_cid] = "0"
    await api.switch_event_handler(entity_id, "toggle")
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_enable"] == 1, "Charge enable should be 1 after toggle from 0"

    # Toggle again
    api.cached_values[inverter_sn][enable_cid] = "1"
    await api.switch_event_handler(entity_id, "toggle")
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_enable"] == 0, "Charge enable should be 0 after toggle from 1"

    print("PASSED: Charge slot enable switch handled correctly")
    return False


async def test_switch_event_discharge_enable():
    """Test switch_event for discharge slot enable/disable"""
    print("\n=== Test: switch_event discharge enable ===")

    api = MockSolisAPI()
    inverter_sn = "789012"
    api.inverter_sn = [inverter_sn]

    # Setup cached values for discharge enable CID (slot 2 = base + 1)
    enable_cid = SOLIS_CID_DISCHARGE_ENABLE_BASE + 1
    api.cached_values[inverter_sn] = {enable_cid: "1"}  # Initially enabled

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {2: {"discharge_enable": 1, "discharge_start_time": "16:00", "discharge_end_time": "19:00", "discharge_soc": 15, "discharge_current": 30}}

    # Test turn_off service
    entity_id = f"switch.predbat_solis_{inverter_sn}_discharge_slot2_enable"
    await api.switch_event_handler(entity_id, "turn_off")

    # Verify enable was updated in cache
    assert api.charge_discharge_time_windows[inverter_sn][2]["discharge_enable"] == 0, "Discharge enable should be 0 after turn_off"

    # Test turn_on service
    await api.switch_event_handler(entity_id, "turn_on")
    assert api.charge_discharge_time_windows[inverter_sn][2]["discharge_enable"] == 1, "Discharge enable should be 1 after turn_on"

    print("PASSED: Discharge slot enable switch handled correctly")
    return False


async def test_switch_event_battery_reserve():
    """Test switch_event for battery reserve (backup mode bit manipulation)"""
    print("\n=== Test: switch_event battery reserve ===")

    api = MockSolisAPI()
    inverter_sn = "345678"
    api.inverter_sn = [inverter_sn]

    # Setup initial storage mode (bit 4 = 0, backup off)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "33"}  # Binary: 100001, bit 4 is 0

    # Mock read_and_write_cid to capture calls
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value, "description": field_description})
        # Update cache
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test turn_on service (set bit 4)
    entity_id = f"switch.predbat_solis_{inverter_sn}_battery_reserve"
    await api.switch_event_handler(entity_id, "turn_on")

    # Verify read_and_write_cid was called with correct value
    assert len(api.read_and_write_cid_calls) == 1, "read_and_write_cid should be called once"
    call = api.read_and_write_cid_calls[0]
    expected_value = 33 | (1 << SOLIS_BIT_BACKUP_MODE)  # Set bit 4: 33 | 16 = 49
    assert call["value"] == str(expected_value), f"Expected value {expected_value}, got {call['value']}"
    assert call["cid"] == SOLIS_CID_STORAGE_MODE, f"Expected CID {SOLIS_CID_STORAGE_MODE}, got {call['cid']}"

    # Test turn_off service (clear bit 4) - after turn_on, cached value is 49
    api.read_and_write_cid_calls = []
    await api.switch_event_handler(entity_id, "turn_off")

    call = api.read_and_write_cid_calls[0]
    expected_value = 49 & ~(1 << SOLIS_BIT_BACKUP_MODE)  # Clear bit 4: 49 & ~16 = 33
    assert call["value"] == str(expected_value), f"Expected value {expected_value}, got {call['value']}"

    # Test toggle service - after turn_off, cached value is 33
    api.read_and_write_cid_calls = []
    await api.switch_event_handler(entity_id, "toggle")

    call = api.read_and_write_cid_calls[0]
    expected_value = 33 ^ (1 << SOLIS_BIT_BACKUP_MODE)  # Toggle bit 4: 33 ^ 16 = 49
    assert call["value"] == str(expected_value), f"Expected value {expected_value}, got {call['value']}"

    print("PASSED: Battery reserve switch handled correctly")
    return False


async def test_switch_event_allow_grid_charging():
    """Test switch_event for allow grid charging (bit 5 manipulation)"""
    print("\n=== Test: switch_event allow grid charging ===")

    api = MockSolisAPI()
    inverter_sn = "456789"
    api.inverter_sn = [inverter_sn]

    # Setup initial storage mode (bit 5 = 0, grid charging off)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "3"}  # Binary: 11, bit 5 is 0

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test turn_on service (set bit 5)
    entity_id = f"switch.predbat_solis_{inverter_sn}_allow_grid_charging"
    await api.switch_event_handler(entity_id, "turn_on")

    call = api.read_and_write_cid_calls[0]
    expected_value = 3 | (1 << SOLIS_BIT_GRID_CHARGING)  # Set bit 5: 3 | 32 = 35
    assert call["value"] == str(expected_value), f"Expected value {expected_value}, got {call['value']}"

    print("PASSED: Allow grid charging switch handled correctly")
    return False


async def test_switch_event_time_of_use():
    """Test switch_event for time of use mode (bit 1 manipulation)"""
    print("\n=== Test: switch_event time of use ===")

    api = MockSolisAPI()
    inverter_sn = "567890"
    api.inverter_sn = [inverter_sn]

    # Setup initial storage mode (bit 1 = 0, TOU off)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "33"}  # Binary: 100001, bit 1 is 0

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test turn_on service (set bit 1)
    entity_id = f"switch.predbat_solis_{inverter_sn}_time_of_use"
    await api.switch_event_handler(entity_id, "turn_on")

    call = api.read_and_write_cid_calls[0]
    expected_value = 33 | (1 << SOLIS_BIT_TOU_MODE)  # Set bit 1: 33 | 2 = 35
    assert call["value"] == str(expected_value), f"Expected value {expected_value}, got {call['value']}"

    print("PASSED: Time of use switch handled correctly")
    return False


async def test_switch_event_allow_export():
    """Test switch_event for allow export (inverted logic: 0=on, 1=off)"""
    print("\n=== Test: switch_event allow export ===")

    api = MockSolisAPI()
    inverter_sn = "678901"
    api.inverter_sn = [inverter_sn]

    # Setup initial state (allow export off = "1")
    api.cached_values[inverter_sn] = {SOLIS_CID_ALLOW_EXPORT: SOLIS_ALLOW_EXPORT_OFF}  # "1" = block export

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test turn_on service (should set to "0" = allow export)
    entity_id = f"switch.predbat_solis_{inverter_sn}_allow_export"
    await api.switch_event_handler(entity_id, "turn_on")

    call = api.read_and_write_cid_calls[0]
    assert call["value"] == SOLIS_ALLOW_EXPORT_ON, f"Expected {SOLIS_ALLOW_EXPORT_ON}, got {call['value']}"

    # Test turn_off service (should set to "1" = block export)
    api.read_and_write_cid_calls = []
    await api.switch_event_handler(entity_id, "turn_off")

    call = api.read_and_write_cid_calls[0]
    assert call["value"] == SOLIS_ALLOW_EXPORT_OFF, f"Expected {SOLIS_ALLOW_EXPORT_OFF}, got {call['value']}"

    # Test toggle service
    api.read_and_write_cid_calls = []
    await api.switch_event_handler(entity_id, "toggle")

    call = api.read_and_write_cid_calls[0]
    assert call["value"] == SOLIS_ALLOW_EXPORT_ON, f"Expected {SOLIS_ALLOW_EXPORT_ON}, got {call['value']}"

    print("PASSED: Allow export switch handled correctly")
    return False


async def test_switch_event_unknown_service():
    """Test switch_event with unknown service (should log warning)"""
    print("\n=== Test: switch_event unknown service ===")

    api = MockSolisAPI()
    inverter_sn = "111222"
    api.inverter_sn = [inverter_sn]

    # Setup cached values
    enable_cid = SOLIS_CID_CHARGE_ENABLE_BASE
    api.cached_values[inverter_sn] = {enable_cid: "0"}

    # Setup time windows
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 0}}

    # Call switch_event with unknown service
    entity_id = f"switch.predbat_solis_{inverter_sn}_charge_slot1_enable"
    await api.switch_event_handler(entity_id, "unknown_service")

    # Verify warning was logged
    warn_log = any("Unknown service" in msg and "unknown_service" in msg for msg in api.log_messages)
    assert warn_log, "Should log warning for unknown service"

    # Verify value wasn't changed
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_enable"] == 0, "Value should not change for unknown service"

    print("PASSED: Unknown service handled correctly")
    return False


async def test_switch_event_foreign_entity():
    """Test switch_event silently ignores entities that are not Solis switch controls"""
    print("\n=== Test: switch_event foreign entity ===")

    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    # An entity from another integration carries none of the switch.{prefix}_solis_ prefix
    await api.switch_event_handler("switch.not_solis_123456_battery_reserve", "turn_on")
    # A Solis entity with no field suffix is dropped by the len(parts) < 2 guard
    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}", "turn_on")

    # Both guards return before any inverter work, and neither logs
    assert api.read_and_write_cid_calls == [], "Foreign or no-suffix entities must not trigger inverter writes"
    assert api.log_messages == [], "Foreign or no-suffix entities are ignored silently"

    print("PASSED: Foreign and no-suffix switch entities ignored")
    return False


async def test_switch_event_unknown_inverter():
    """Test switch_event warns and drops events for an inverter it does not know"""
    print("\n=== Test: switch_event unknown inverter ===")

    api = MockSolisAPI()
    api.inverter_sn = ["123456"]

    # Call switch_event with an unknown inverter
    entity_id = "switch.predbat_solis_888888_battery_reserve"  # 888888 is unknown
    await api.switch_event_handler(entity_id, "turn_on")

    # Verify warning was logged
    warn_log = any("Unknown inverter" in msg and "888888" in msg for msg in api.log_messages)
    assert warn_log, "Should log warning for unknown inverter"
    assert api.read_and_write_cid_calls == [], "Unknown inverter must not trigger inverter writes"

    print("PASSED: Unknown inverter switch event dropped with a warning")
    return False


async def test_switch_event_slot_guards():
    """Test switch_event rejects malformed, out-of-range and wrongly-serviced slot entities"""
    print("\n=== Test: switch_event slot guards ===")

    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    # A charge slot entity with no slot number fails int() and is dropped with a warning
    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_charge_slot_enable", "turn_on")
    assert any("Cannot parse slot number from charge_slot_enable" in msg for msg in api.log_messages), "Should warn about the unparseable charge slot"

    # A charge slot number above the six available slots is dropped with a warning
    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_charge_slot7_enable", "turn_on")
    assert any("Slot number 7 out of range in charge_slot7_enable" in msg for msg in api.log_messages), "Should warn about the out-of-range charge slot"

    # The discharge twins of both guards
    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_discharge_slot_enable", "turn_on")
    assert any("Cannot parse slot number from discharge_slot_enable" in msg for msg in api.log_messages), "Should warn about the unparseable discharge slot"

    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_discharge_slot7_enable", "turn_on")
    assert any("Slot number out of range in switch_event" in msg for msg in api.log_messages), "Should warn about the out-of-range discharge slot"

    # A well-formed slot entity with an unrecognised service is dropped with a warning
    await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_discharge_slot1_enable", "unknown_service")
    assert any("Unknown service 'unknown_service'" in msg for msg in api.log_messages), "Should warn about the unknown service"

    # None of the guards touched the schedule or the register cache
    assert api.charge_discharge_time_windows == {}, "Slot guards must not change the schedule"
    assert api.cached_values == {}, "Slot guards must not change the register cache"
    assert api.read_and_write_cid_calls == [], "Slot guards must not trigger inverter writes"

    print("PASSED: Slot guard paths rejected malformed entities")
    return False


async def test_switch_event_mode_switch_services():
    """Test the turn_off/toggle and unknown-service arms of the four mode-field switches, driven from an empty cache"""
    print("\n=== Test: switch_event mode switch services ===")

    api = MockSolisAPI()
    # One inverter per field: each field's first event must find its cache entry absent, which is what
    # exercises the per-branch cached_values[inverter_sn] = {} guard
    battery_sn = "246801"
    grid_sn = "246802"
    tou_sn = "246803"
    export_sn = "246804"
    api.inverter_sn = [battery_sn, grid_sn, tou_sn, export_sn]

    # The empty-cache default mode is 1 << SOLIS_BIT_SELF_USE: bit 0 only
    default_mode = 1 << SOLIS_BIT_SELF_USE

    # battery_reserve: turn_on sets bit 4 from the default, an unknown service is refused without a write
    entity_id = f"switch.predbat_solis_{battery_sn}_battery_reserve"
    await api.switch_event_handler(entity_id, "turn_on")
    assert len(api.read_and_write_cid_calls) == 1, "battery_reserve turn_on should write once"
    call = api.read_and_write_cid_calls[0]
    expected = default_mode | (1 << SOLIS_BIT_BACKUP_MODE)  # 1 | 16 = 17
    assert call["cid"] == SOLIS_CID_STORAGE_MODE, f"Expected CID {SOLIS_CID_STORAGE_MODE}, got {call['cid']}"
    assert call["value"] == str(expected), f"Expected value {expected}, got {call['value']}"
    # One api instance serves all four arms below: clear the log before each unknown-service call so
    # each any() check pins only that arm's warning
    api.log_messages.clear()
    await api.switch_event_handler(entity_id, "unknown_service")
    assert any("Unknown service 'unknown_service'" in msg for msg in api.log_messages), "Should warn about the unknown service"
    assert len(api.read_and_write_cid_calls) == 1, "Unknown service must not write"

    # allow_grid_charging: turn_on sets bit 5, turn_off clears it, toggle flips it, unknown service refused
    entity_id = f"switch.predbat_solis_{grid_sn}_allow_grid_charging"
    await api.switch_event_handler(entity_id, "turn_on")
    mode_on = default_mode | (1 << SOLIS_BIT_GRID_CHARGING)  # 1 | 32 = 33
    assert api.read_and_write_cid_calls[-1]["value"] == str(mode_on), f"Expected value {mode_on}, got {api.read_and_write_cid_calls[-1]['value']}"
    await api.switch_event_handler(entity_id, "turn_off")
    mode_off = mode_on & ~(1 << SOLIS_BIT_GRID_CHARGING)  # 33 & ~32 = 1
    assert api.read_and_write_cid_calls[-1]["value"] == str(mode_off), f"Expected value {mode_off}, got {api.read_and_write_cid_calls[-1]['value']}"
    await api.switch_event_handler(entity_id, "toggle")
    assert api.read_and_write_cid_calls[-1]["value"] == str(mode_on), f"Toggle from {mode_off} should give {mode_on}, got {api.read_and_write_cid_calls[-1]['value']}"
    api.log_messages.clear()
    await api.switch_event_handler(entity_id, "unknown_service")
    assert any("Unknown service 'unknown_service'" in msg for msg in api.log_messages), "Should warn about the unknown service"
    assert len(api.read_and_write_cid_calls) == 4, "Unknown service must not write"

    # time_of_use: the same three services against bit 1
    entity_id = f"switch.predbat_solis_{tou_sn}_time_of_use"
    await api.switch_event_handler(entity_id, "turn_on")
    tou_on = default_mode | (1 << SOLIS_BIT_TOU_MODE)  # 1 | 2 = 3
    assert api.read_and_write_cid_calls[-1]["value"] == str(tou_on), f"Expected value {tou_on}, got {api.read_and_write_cid_calls[-1]['value']}"
    await api.switch_event_handler(entity_id, "turn_off")
    tou_off = tou_on & ~(1 << SOLIS_BIT_TOU_MODE)  # 3 & ~2 = 1
    assert api.read_and_write_cid_calls[-1]["value"] == str(tou_off), f"Expected value {tou_off}, got {api.read_and_write_cid_calls[-1]['value']}"
    await api.switch_event_handler(entity_id, "toggle")
    assert api.read_and_write_cid_calls[-1]["value"] == str(tou_on), f"Toggle from {tou_off} should give {tou_on}, got {api.read_and_write_cid_calls[-1]['value']}"
    api.log_messages.clear()
    await api.switch_event_handler(entity_id, "unknown_service")
    assert any("Unknown service 'unknown_service'" in msg for msg in api.log_messages), "Should warn about the unknown service"
    assert len(api.read_and_write_cid_calls) == 7, "Unknown service must not write"

    # allow_export: the unknown-service arm; the empty-cache guard still creates the cache entry
    entity_id = f"switch.predbat_solis_{export_sn}_allow_export"
    api.log_messages.clear()
    await api.switch_event_handler(entity_id, "unknown_service")
    assert any("Unknown service 'unknown_service'" in msg for msg in api.log_messages), "Should warn about the unknown service"
    assert api.cached_values.get(export_sn) == {}, "The unknown-service call should still have created the cache entry"
    assert all(call["cid"] != SOLIS_CID_ALLOW_EXPORT for call in api.read_and_write_cid_calls), "Unknown service must not write"

    print("PASSED: Mode switch turn_off/toggle and unknown-service arms handled correctly")
    return False


async def test_switch_event_write_failure_contained():
    """Test switch_event contains a failing inverter write and logs it instead of raising"""
    print("\n=== Test: switch_event write failure contained ===")

    api = MockSolisAPI()
    inverter_sn = "345678"
    api.inverter_sn = [inverter_sn]

    async def failing_write(sn, cid, value, field_description=None):
        raise RuntimeError("inverter refused the write")

    api.read_and_write_cid = failing_write

    entity_id = f"switch.predbat_solis_{inverter_sn}_battery_reserve"
    await api.switch_event_handler(entity_id, "turn_on")  # Must not raise: the handler contains the failure

    # Verify the failure was logged and the cache left untouched
    error_log = any("Error: Solis API switch_event failed" in msg and entity_id in msg for msg in api.log_messages)
    assert error_log, "Should log the contained write failure"
    assert SOLIS_CID_STORAGE_MODE not in api.cached_values.get(inverter_sn, {}), "A failed write must not update the cache"

    print("PASSED: Write failure contained and logged")
    return False


async def test_number_event_charge_soc():
    """Test number_event for charge slot SOC changes"""
    print("\n=== Test: number_event charge SOC ===")

    api = MockSolisAPI()
    inverter_sn = "123456"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_soc": 90.0, "charge_current": 50}}

    # Test updating charge SOC
    entity_id = f"number.predbat_solis_{inverter_sn}_charge_slot1_soc"
    await api.number_event_handler(entity_id, 95)

    # Verify SOC was updated
    assert api.charge_discharge_time_windows[inverter_sn][1]["charge_soc"] == 95.0, f"Expected 95.0, got {api.charge_discharge_time_windows[inverter_sn][1]['charge_soc']}"

    print("PASSED: Charge SOC number event handled correctly")
    return False


async def test_number_event_charge_power():
    """Test number_event for charge slot power (converts watts to amps)"""
    print("\n=== Test: number_event charge power ===")

    api = MockSolisAPI()
    inverter_sn = "234567"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {2: {"charge_current": 0}}

    # Test updating charge power (watts -> amps conversion)
    # nominal_voltage = 48.0V, so 2420W = 50A
    entity_id = f"number.predbat_solis_{inverter_sn}_charge_slot2_power"
    await api.number_event_handler(entity_id, 2420)

    # Verify current was updated (2420W / 48.0V = 50A)
    expected_amps = int(2420 / 48.0)  # = 50A
    assert api.charge_discharge_time_windows[inverter_sn][2]["charge_current"] == float(expected_amps), f"Expected {expected_amps}, got {api.charge_discharge_time_windows[inverter_sn][2]['charge_current']}"

    print("PASSED: Charge power number event handled correctly")
    return False


async def test_number_event_discharge_soc():
    """Test number_event for discharge slot SOC changes"""
    print("\n=== Test: number_event discharge SOC ===")

    api = MockSolisAPI()
    inverter_sn = "345678"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {3: {"discharge_soc": 20.0}}

    # Test updating discharge SOC
    entity_id = f"number.predbat_solis_{inverter_sn}_discharge_slot3_soc"
    await api.number_event_handler(entity_id, 15)

    # Verify SOC was updated
    assert api.charge_discharge_time_windows[inverter_sn][3]["discharge_soc"] == 15.0, f"Expected 15.0, got {api.charge_discharge_time_windows[inverter_sn][3]['discharge_soc']}"

    print("PASSED: Discharge SOC number event handled correctly")
    return False


async def test_number_event_discharge_power():
    """Test number_event for discharge slot power (converts watts to amps)"""
    print("\n=== Test: number_event discharge power ===")

    api = MockSolisAPI()
    inverter_sn = "456789"
    api.inverter_sn = [inverter_sn]

    # Setup initial time windows
    api.charge_discharge_time_windows[inverter_sn] = {4: {"discharge_current": 0}}

    # Test updating discharge power (watts -> amps conversion)
    # nominal_voltage = 48.0V, so 1452W = 30A
    entity_id = f"number.predbat_solis_{inverter_sn}_discharge_slot4_power"
    await api.number_event_handler(entity_id, 1452)

    # Verify current was updated (1452W / 48.0V = 30A)
    expected_amps = float(round(1452 / 48.0, 1))  # = 30.2A
    assert api.charge_discharge_time_windows[inverter_sn][4]["discharge_current"] == float(expected_amps), f"Expected {expected_amps}, got {api.charge_discharge_time_windows[inverter_sn][4]['discharge_current']}"

    print("PASSED: Discharge power number event handled correctly")
    return False


async def test_number_event_battery_soc_limits():
    """Test number_event for battery SOC limits (reserve, over_discharge, etc.)"""
    print("\n=== Test: number_event battery SOC limits ===")

    api = MockSolisAPI()
    inverter_sn = "567890"
    api.inverter_sn = [inverter_sn]

    # Setup cached values
    api.cached_values[inverter_sn] = {}

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value, "description": field_description})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test reserve_soc
    entity_id = f"number.predbat_solis_{inverter_sn}_reserve_soc"
    await api.number_event_handler(entity_id, 10)

    assert len(api.read_and_write_cid_calls) == 1, "Should call read_and_write_cid once"
    call = api.read_and_write_cid_calls[0]
    assert call["cid"] == SOLIS_CID_BATTERY_RESERVE_SOC, f"Expected CID {SOLIS_CID_BATTERY_RESERVE_SOC}, got {call['cid']}"
    assert call["value"] == "10", f"Expected '10', got {call['value']}"

    # Test over_discharge_soc
    api.read_and_write_cid_calls = []
    entity_id = f"number.predbat_solis_{inverter_sn}_over_discharge_soc"
    await api.number_event_handler(entity_id, 5)

    call = api.read_and_write_cid_calls[0]
    assert call["cid"] == SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, f"Expected CID {SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC}, got {call['cid']}"
    assert call["value"] == "5", f"Expected '5', got {call['value']}"

    print("PASSED: Battery SOC limits number event handled correctly")
    return False


async def test_number_event_max_power():
    """Test number_event for max charge/discharge power (converts watts to amps)"""
    print("\n=== Test: number_event max power ===")

    api = MockSolisAPI()
    inverter_sn = "678901"
    api.inverter_sn = [inverter_sn]

    # Setup cached values
    api.cached_values[inverter_sn] = {}

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value, "description": field_description})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test max_charge_power (watts -> amps conversion)
    # nominal_voltage = 48.0V, so 4840W = 100A
    entity_id = f"number.predbat_solis_{inverter_sn}_max_charge_power"
    await api.number_event_handler(entity_id, 4840)

    assert len(api.read_and_write_cid_calls) == 1, "Should call read_and_write_cid once"
    call = api.read_and_write_cid_calls[0]
    assert call["cid"] == SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, f"Expected CID {SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT}, got {call['cid']}"
    expected_amps = round(float(4840) / api.nominal_voltage, 1)  # = "100.0"
    assert call["value"] == expected_amps, f"Expected '{expected_amps}', got {call['value']}"

    print("PASSED: Max power number event handled correctly")
    return False


async def test_number_event_power_controls():
    """Test number_event for power control limits"""
    print("\n=== Test: number_event power controls ===")

    from solis import SOLIS_CID_MAX_EXPORT_POWER

    api = MockSolisAPI()
    inverter_sn = "789012"
    api.inverter_sn = [inverter_sn]

    # Setup cached values
    api.cached_values[inverter_sn] = {}

    # Mock read_and_write_cid
    api.read_and_write_cid_calls = []

    async def mock_read_and_write_cid(sn, cid, value, field_description=None):
        api.read_and_write_cid_calls.append({"sn": sn, "cid": cid, "value": value, "description": field_description})
        api.cached_values[sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid

    # Test power_limit (no unit conversion — value sent as-is)
    entity_id = f"number.predbat_solis_{inverter_sn}_power_limit"
    await api.number_event_handler(entity_id, 3000)

    assert len(api.read_and_write_cid_calls) == 1, "Should call read_and_write_cid once"
    call = api.read_and_write_cid_calls[0]
    assert call["cid"] == SOLIS_CID_POWER_LIMIT, f"Expected CID {SOLIS_CID_POWER_LIMIT}, got {call['cid']}"
    assert call["value"] == "3000", f"Expected '3000', got {call['value']}"

    # Test max_export_power: HA sends watts, inverter expects 100W units (÷100)
    api.read_and_write_cid_calls = []
    entity_id = f"number.predbat_solis_{inverter_sn}_max_export_power"
    await api.number_event_handler(entity_id, 5000)  # 5000 W → 50 (100W units)

    assert len(api.read_and_write_cid_calls) == 1, "Should call read_and_write_cid once for max_export_power"
    call = api.read_and_write_cid_calls[0]
    assert call["cid"] == SOLIS_CID_MAX_EXPORT_POWER, f"Expected CID {SOLIS_CID_MAX_EXPORT_POWER}, got {call['cid']}"
    assert call["value"] == "50", f"Expected '50' (5000÷100), got {call['value']}"

    # Test with a value that truncates (e.g. 550W → 5 in 100W units, not 5.5)
    api.read_and_write_cid_calls = []
    await api.number_event_handler(entity_id, 550)
    call = api.read_and_write_cid_calls[0]
    assert call["value"] == "5", f"Expected '5' (550÷100 truncated), got {call['value']}"

    # Test with an invalid value — str(int(value)) at the top of number_event raises
    # ValueError before reaching the max_export_power branch; caught by outer except handler.
    api.read_and_write_cid_calls = []
    await api.number_event_handler(entity_id, "not_a_number")
    assert len(api.read_and_write_cid_calls) == 0, "Should not write CID for invalid max_export_power value"
    assert any("number_event failed" in msg for msg in api.log_messages), "Should log error for invalid value"

    print("PASSED: Power controls number event handled correctly")
    return False


async def test_number_event_unknown_inverter():
    """Test number_event with unknown inverter (should log warning)"""
    print("\n=== Test: number_event unknown inverter ===")

    api = MockSolisAPI()
    api.inverter_sn = ["999999"]

    # Call number_event with unknown inverter
    entity_id = "number.predbat_solis_888888_charge_slot1_soc"
    await api.number_event_handler(entity_id, 95)

    # Verify warning was logged
    warn_log = any("Unknown inverter" in msg and "888888" in msg for msg in api.log_messages)
    assert warn_log, "Should log warning for unknown inverter"

    print("PASSED: Unknown inverter handled correctly")
    return False


async def test_set_storage_mode_self_use():
    """Test set_storage_mode_if_needed writes correct CID value for Self-Use mode"""
    print("\n=== Test: set_storage_mode Self-Use ===")

    api = MockSolisAPI()
    inverter_sn = "345678"
    api.inverter_sn = [inverter_sn]

    # Setup initial cached value (different from target so a write occurs)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    # Call set_storage_mode_if_needed with mode name
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    # Verify read_and_write_cid was called
    calls = api.read_and_write_cid_calls
    assert len(calls) == 1, f"Expected 1 call, got {len(calls)}"

    # Verify correct CID and value (Self-Use = bits 0,5 set = 33)
    call = calls[0]
    assert call["cid"] == SOLIS_CID_STORAGE_MODE, f"Expected CID {SOLIS_CID_STORAGE_MODE}, got {call['cid']}"
    assert call["value"] == "51", f"Expected value '51' (Self-Use + Battery Reserve), got {call['value']}"
    assert "storage mode to 51" in call["field_description"], "Field description should mention value 51"

    print("PASSED: set_storage_mode_if_needed writes Self-Use correctly")
    return False


async def test_set_storage_mode_feed_in_priority():
    """Test set_storage_mode_if_needed writes correct CID value for Feed-in priority mode"""
    print("\n=== Test: set_storage_mode Feed-in priority ===")

    api = MockSolisAPI()
    inverter_sn = "456789"
    api.inverter_sn = [inverter_sn]

    # Setup initial cached value (different from target so a write occurs)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    # Call set_storage_mode_if_needed with mode name
    await api.set_storage_mode_if_needed(inverter_sn, "Feed-in priority")

    # Verify read_and_write_cid was called
    calls = api.read_and_write_cid_calls
    assert len(calls) == 1, f"Expected 1 call, got {len(calls)}"

    # Verify correct CID and value (Feed-in priority = bits 5,6 set = 96)
    call = calls[0]
    assert call["cid"] == SOLIS_CID_STORAGE_MODE, f"Expected CID {SOLIS_CID_STORAGE_MODE}, got {call['cid']}"
    assert call["value"] == "114", f"Expected value '114' (Feed-in priority + Battery Reserve), got {call['value']}"
    assert "storage mode to 114" in call["field_description"], "Field description should mention value 114"

    print("PASSED: set_storage_mode_if_needed writes Feed-in priority correctly")
    return False


async def test_set_storage_mode_unknown_mode():
    """Test set_storage_mode_if_needed with unknown mode (should log error and not write)"""
    print("\n=== Test: set_storage_mode unknown mode ===")

    api = MockSolisAPI()
    inverter_sn = "567890"
    api.inverter_sn = [inverter_sn]

    # Setup initial cached value
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    # Call set_storage_mode_if_needed with unknown mode
    await api.set_storage_mode_if_needed(inverter_sn, "Invalid Mode")

    # Verify no write was attempted
    calls = api.read_and_write_cid_calls
    assert len(calls) == 0, f"Expected 0 calls for unknown mode, got {len(calls)}"

    # Verify error was logged
    error_log = any("Unknown storage mode" in msg and "Invalid Mode" in msg for msg in api.log_messages)
    assert error_log, "Should log error for unknown storage mode"

    print("PASSED: Unknown storage mode handled correctly")
    return False


async def test_set_storage_mode_if_needed_changes():
    """Test set_storage_mode_if_needed writes when mode differs from cache"""
    print("\n=== Test: set_storage_mode_if_needed changes ===")

    api = MockSolisAPI()
    inverter_sn = "678901"
    api.inverter_sn = [inverter_sn]

    # Setup cached value (currently Self-Use - No Grid Charging = 1)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    # Call set_storage_mode_if_needed to change to Self-Use (bits 0,5 = 33)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    # Verify read_and_write_cid was called
    calls = api.read_and_write_cid_calls
    assert len(calls) == 1, f"Expected 1 call when mode changes, got {len(calls)}"

    # Verify correct CID and value
    call = calls[0]
    assert call["cid"] == SOLIS_CID_STORAGE_MODE, f"Expected CID {SOLIS_CID_STORAGE_MODE}, got {call['cid']}"
    assert call["value"] == "51", f"Expected value '51' (Self-Use + Battery Reserve), got {call['value']}"

    print("PASSED: set_storage_mode_if_needed writes when mode changes")
    return False


# A control register read from a datalogger that is not on the remote-control platform (issue #5190):
# Python's int()/float() read it as 123456789000 because they accept digit separators
SOLIS_JUNK_READ = "1234567890_00"


def test_parse_cid_number_is_strict():
    """Issue #5190: only a plain decimal number is a register value, and a range check rejects the rest"""
    print("\n=== Test: CID values parse strictly ===")
    assert parse_cid_int(SOLIS_JUNK_READ) is None, parse_cid_int(SOLIS_JUNK_READ)
    assert parse_cid_number(SOLIS_JUNK_READ, default=10.0) == 10.0
    for junk in ("1_0", "1e5", "nan", "inf", "0x10", "", " ", "12a", None, True, float("nan")):
        assert parse_cid_number(junk) is None, (junk, parse_cid_number(junk))
    assert parse_cid_number("35") == 35.0
    assert parse_cid_number(" 35.5 ") == 35.5
    assert parse_cid_number("-3") == -3.0
    assert parse_cid_number(51) == 51.0
    assert parse_cid_int("51.0") == 51
    assert parse_cid_int("101", minimum=0, maximum=100) is None
    assert parse_cid_int("-1", default=7, minimum=0, maximum=100) == 7
    assert parse_cid_int("100", minimum=0, maximum=100) == 100
    assert cid_value_matches("35.0", 35)
    assert not cid_value_matches(SOLIS_JUNK_READ, 123456788999)
    assert not cid_value_matches(SOLIS_JUNK_READ, 123456789000)
    print("PASSED: CID values parse strictly")
    return False


async def test_storage_mode_is_not_written_from_an_unreadable_mode():
    """Issue #5190: a storage mode is built on the bits read back, so a junk read must not lead to a CID 636 write"""
    print("\n=== Test: storage mode not written from an unreadable mode ===")
    api = MockSolisAPI()
    inverter_sn = "519001"
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: SOLIS_JUNK_READ}

    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    for field in ("battery_reserve", "allow_grid_charging", "time_of_use"):
        await api.switch_event_handler(f"switch.predbat_solis_{inverter_sn}_{field}", "turn_on")

    assert api.read_and_write_cid_calls == [], f"nothing may be written from a junk mode read, got {api.read_and_write_cid_calls}"
    refused = [m for m in api.log_messages if "current storage mode can't be read" in m]
    assert len(refused) == 4, f"each refused write should be logged, got {api.log_messages}"

    # The display still shows a mode, the one assumed before the register is read
    assert api.get_current_solis_mode_value(inverter_sn) == 1 << SOLIS_BIT_SELF_USE

    # A readable mode is still written
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    assert [call["value"] for call in api.read_and_write_cid_calls] == ["51"], api.read_and_write_cid_calls
    print("PASSED: storage mode not written from an unreadable mode")
    return False


async def test_junk_soc_limit_and_current_reads_are_not_used():
    """Issue #5190: a junk SOC limit is published as unknown and decoded as its default, a junk max current is not used"""
    print("\n=== Test: junk SOC limit and current reads are not used ===")
    api = MockSolisAPI()
    inverter_sn = "519002"
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {
        SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC: SOLIS_JUNK_READ,
        SOLIS_CID_BATTERY_RESERVE_SOC: "20",
        SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: SOLIS_JUNK_READ,
        SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "50",
    }

    api.publish_soc_limit(inverter_sn, SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC, "over_discharge_soc", "Battery Over Discharge SOC", "mdi:battery-50")
    api.publish_soc_limit(inverter_sn, SOLIS_CID_BATTERY_RESERVE_SOC, "reserve_soc", "Battery Reserve SOC", "mdi:battery-50")
    assert api.dashboard_items[f"number.predbat_solis_{inverter_sn}_over_discharge_soc"]["state"] is None
    assert api.dashboard_items[f"number.predbat_solis_{inverter_sn}_reserve_soc"]["state"] == "20"

    api._calculate_max_currents(inverter_sn)
    assert api.max_charge_current[inverter_sn] == 100.0, api.max_charge_current[inverter_sn]
    assert api.max_discharge_current[inverter_sn] == 50.0, api.max_discharge_current[inverter_sn]
    print("PASSED: junk SOC limit and current reads are not used")
    return False


async def test_unreadable_storage_mode_is_warned_once():
    """Issue #5190: the mode is read several times a cycle, so a junk read must not fill the log with warnings"""
    print("\n=== Test: unreadable storage mode is warned about once ===")
    api = MockSolisAPI()
    inverter_sn = "519003"
    api.inverter_sn = [inverter_sn]

    def count(text):
        """How many log lines contain text"""
        return len([m for m in api.log_messages if text in m])

    for round_number in (1, 2):
        api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: SOLIS_JUNK_READ}
        for _ in range(3):
            api.get_current_solis_mode_value(inverter_sn)
            await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
        assert count("Warn: Failed to parse storage mode value") == round_number, api.log_messages
        assert count("Warn: Solis API not setting storage mode") == round_number, api.log_messages
        assert count("Info: Solis API not setting storage mode") == 2 * round_number, api.log_messages

        # Once the mode can be read, a later junk read is news again
        api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "51"}
        assert api.get_current_solis_mode_value(inverter_sn) == 51
    print("PASSED: unreadable storage mode is warned about once")
    return False


async def test_junk_cached_slot_current_is_rewritten():
    """Issue #5190: a cached slot current that is not a number is written over, and doesn't stop the rest of the V2 pass"""
    print("\n=== Test: junk cached slot current is rewritten ===")
    for direction, enable_cid, current_cids in (("charge", SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_CHARGE_CURRENT), ("discharge", SOLIS_CID_DISCHARGE_ENABLE_BASE, SOLIS_CID_DISCHARGE_CURRENT)):
        for junk in ("", "junk", SOLIS_JUNK_READ):
            api = MockSolisAPI()
            inverter_sn = "519004"
            api.inverter_sn = [inverter_sn]
            api.inverter_details[inverter_sn] = {}
            api.is_tou_v2_mode = lambda sn: True
            slot = {"charge_enable": 0, "discharge_enable": 0}
            slot.update({f"{direction}_enable": 1, f"{direction}_start_time": "02:00", f"{direction}_end_time": "05:00", f"{direction}_soc": 50, f"{direction}_current": 30})
            api.charge_discharge_time_windows[inverter_sn] = {1: slot}
            api.cached_values[inverter_sn] = {enable_cid: "1", current_cids[0]: junk}

            assert await api.write_time_windows_if_changed(inverter_sn) is True, (direction, junk, api.log_messages)
            written = [float(call["value"]) for call in api.read_and_write_cid_calls if call["cid"] == current_cids[0]]
            assert written == [30.0], (direction, junk, api.read_and_write_cid_calls)
            assert not any("write_time_windows_if_changed failed" in m for m in api.log_messages), (direction, junk, api.log_messages)
    print("PASSED: junk cached slot current is rewritten")
    return False


async def test_junk_slot_and_limit_registers_are_not_used():
    """Issue #5190: junk slot, max current and capacity registers don't reach the slot caps, the decoded windows or the sensors"""
    print("\n=== Test: junk slot and limit registers are not used ===")
    # No inverter power, so no rated current hides the register
    api, inverter_sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: SOLIS_JUNK_READ, SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "50"}, power=None)
    limits = api.slot_current_limits(inverter_sn)
    assert (limits["charge"], limits["discharge"]) == (60.0, 50.0), limits
    assert limits["charge_register"] is None, limits

    api.cached_values[inverter_sn].update(
        {
            SOLIS_CID_CHARGE_CURRENT[0]: SOLIS_JUNK_READ,
            SOLIS_CID_DISCHARGE_CURRENT[0]: "25",
            SOLIS_CID_CHARGE_SOC_BASE: SOLIS_JUNK_READ,
            SOLIS_CID_DISCHARGE_SOC[0]: "15",
            SOLIS_CID_CHARGE_ENABLE_BASE: SOLIS_JUNK_READ,
            SOLIS_CID_DISCHARGE_ENABLE_BASE: "1",
        }
    )
    slot = (await api.decode_time_windows_v2(inverter_sn))[1]
    assert (slot["charge_current"], slot["charge_soc"], slot["charge_enable"]) == (0.0, 0.0, 0), slot
    assert (slot["discharge_current"], slot["discharge_soc"], slot["discharge_enable"]) == (25.0, 15.0, 1), slot

    entity_id = f"sensor.predbat_solis_{inverter_sn.lower()}_battery_capacity"
    api.cached_values[inverter_sn][SOLIS_CID_BATTERY_CAPACITY] = SOLIS_JUNK_READ
    await api.publish_entities()
    assert entity_id not in api.dashboard_items, api.dashboard_items.get(entity_id)
    api.cached_values[inverter_sn][SOLIS_CID_BATTERY_CAPACITY] = "100"
    await api.publish_entities()
    assert entity_id in api.dashboard_items
    print("PASSED: junk slot and limit registers are not used")
    return False


def _junk_v2_api(readable=None):
    """A TOU V2 MockSolisAPI whose slot registers all read as issue #5190's junk, except those given."""
    api = MockSolisAPI()
    inverter_sn = "519010"
    api.inverter_sn = [inverter_sn]
    api.inverter_details[inverter_sn] = {}
    api.is_tou_v2_mode = lambda sn: True
    api.cached_values[inverter_sn] = {cid: SOLIS_JUNK_READ for cid in SOLIS_CID_LIST_TOU_V2}
    api.cached_values[inverter_sn].update(readable or {})
    return api, inverter_sn


async def test_unread_slot_registers_are_not_written():
    """Issue #5190: defaults standing in for unreadable V2 slot registers are never written, what Predbat asks for is"""
    print("\n=== Test: unread slot registers are not written ===")
    slot_cids = set(SOLIS_CID_LIST_TOU_V2)

    def slot_writes(api):
        """The slot registers written so far, as {cid: value}."""
        return {call["cid"]: str(call["value"]) for call in api.read_and_write_cid_calls if call["cid"] in slot_cids}

    # Everything junk: nothing is written, also once the unused slots have been reset
    api, inverter_sn = _junk_v2_api()
    await api.decode_time_windows_v2(inverter_sn)
    await api.reset_charge_windows_if_needed(inverter_sn)
    assert await api.write_time_windows_if_changed(inverter_sn) is True, api.log_messages
    assert slot_writes(api) == {}, slot_writes(api)
    assert len([m for m in api.log_messages if "can't be read, so they are not written" in m]) == 1, api.log_messages
    assert api.find_probe_slot(inverter_sn) is None, "a slot that can't be read may be in use"

    # Only the enable and times can be read: no 0% target or 0A current is made up for the slot
    for enable_cid, time_cid in ((SOLIS_CID_CHARGE_ENABLE_BASE, SOLIS_CID_CHARGE_TIME[0]), (SOLIS_CID_DISCHARGE_ENABLE_BASE, SOLIS_CID_DISCHARGE_TIME[0])):
        api, inverter_sn = _junk_v2_api({enable_cid: "1", time_cid: "02:00-05:00"})
        slot = (await api.decode_time_windows_v2(inverter_sn))[1]
        assert "02:00" in (slot["charge_start_time"], slot["discharge_start_time"]), slot
        assert await api.write_time_windows_if_changed(inverter_sn) is True, api.log_messages
        assert slot_writes(api) == {}, slot_writes(api)

    # What Predbat sets is written over the junk, including turning a slot off
    api, inverter_sn = _junk_v2_api()
    await api.decode_time_windows_v2(inverter_sn)
    for field, value in (("charge_enable", 1), ("charge_start_time", "02:00"), ("charge_end_time", "05:00"), ("charge_soc", 80.0), ("charge_current", 30.0), ("discharge_enable", 0)):
        api.set_slot_schedule_field(inverter_sn, 1, field, value)
    assert await api.write_time_windows_if_changed(inverter_sn) is True, api.log_messages
    expected = {SOLIS_CID_CHARGE_ENABLE_BASE: "1", SOLIS_CID_CHARGE_TIME[0]: "02:00-05:00", SOLIS_CID_CHARGE_SOC_BASE: "80", SOLIS_CID_CHARGE_CURRENT[0]: "30.0", SOLIS_CID_DISCHARGE_ENABLE_BASE: "0"}
    assert slot_writes(api) == expected, slot_writes(api)
    print("PASSED: unread slot registers are not written")
    return False


async def test_unread_slot_registers_are_filled_once_readable():
    """Issue #5190: a slot register that reads properly later fills the schedule, unless Predbat has set the field since"""
    print("\n=== Test: unread slot registers are filled once readable ===")
    api, inverter_sn = _junk_v2_api()
    await api.decode_time_windows_v2(inverter_sn)
    api.set_slot_schedule_field(inverter_sn, 1, "charge_soc", 80.0)
    api.fill_unread_slot_fields(inverter_sn)
    assert "charge_enable" in api.charge_discharge_time_windows[inverter_sn][1]["unread"]

    for slot in range(1, 7):
        api.cached_values[inverter_sn].update(
            {
                SOLIS_CID_CHARGE_ENABLE_BASE + slot - 1: "1",
                SOLIS_CID_DISCHARGE_ENABLE_BASE + slot - 1: "0",
                SOLIS_CID_CHARGE_TIME[slot - 1]: "01:00-02:00",
                SOLIS_CID_DISCHARGE_TIME[slot - 1]: "00:00-00:00",
                SOLIS_CID_CHARGE_SOC_BASE + slot - 1: "50",
                SOLIS_CID_DISCHARGE_SOC[slot - 1]: "15",
                SOLIS_CID_CHARGE_CURRENT[slot - 1]: "20",
                SOLIS_CID_DISCHARGE_CURRENT[slot - 1]: "25",
            }
        )
    api.fill_unread_slot_fields(inverter_sn)
    slot = api.charge_discharge_time_windows[inverter_sn][1]
    assert (slot["charge_enable"], slot["charge_start_time"], slot["charge_end_time"], slot["charge_current"]) == (1, "01:00", "02:00", 20.0), slot
    assert slot["charge_soc"] == 80.0, slot
    assert all("unread" not in slot_data for slot_data in api.charge_discharge_time_windows[inverter_sn].values())

    # An unused slot found enabled is then turned off as usual
    await api.reset_charge_windows_if_needed(inverter_sn)
    assert await api.write_time_windows_if_changed(inverter_sn) is True, api.log_messages
    written = {call["cid"]: str(call["value"]) for call in api.read_and_write_cid_calls}
    assert written.get(SOLIS_CID_CHARGE_ENABLE_BASE + 1) == "0", written
    assert SOLIS_CID_CHARGE_ENABLE_BASE not in written, written
    print("PASSED: unread slot registers are filled once readable")
    return False


async def test_unread_charge_target_and_current_do_not_choose_the_mode():
    """Issue #5190: an unreadable target SOC is not a target of 0% already met, and an unreadable current is not 0A"""
    print("\n=== Test: unread charge target and current do not choose the storage mode ===")
    api, inverter_sn = _junk_v2_api({SOLIS_CID_CHARGE_ENABLE_BASE: "1", SOLIS_CID_CHARGE_TIME[0]: "00:00-23:59"})
    api.inverter_details[inverter_sn] = {"batteryCapacitySoc": 50}
    modes = []

    async def record_mode(sn, mode):
        """Record the storage mode asked for."""
        modes.append(mode)

    api.set_storage_mode_if_needed = record_mode
    await api.decode_time_windows_v2(inverter_sn)
    assert await api.write_time_windows_if_changed(inverter_sn) is True, api.log_messages
    assert modes == ["Self-Use"], modes
    print("PASSED: unread charge target and current do not choose the storage mode")
    return False


async def test_v1_schedule_with_a_junk_current_is_not_used():
    """Issue #5190: a V1 schedule register with an unreadable current is not decoded, so nothing is written back from it"""
    print("\n=== Test: V1 schedule with a junk current is not used ===")
    good = {
        18: "62,,00:00,05:30,00:00,00:00,0,0,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00",
        12: "62,,00:00-05:30,00:00-00:00,0,0,00:00-00:00,00:00-00:00,0,0,00:00-00:00,00:00-00:00",
    }
    for length, register in good.items():
        for junk in ("1_0", "12a", "-5"):
            api = MockSolisAPI()
            inverter_sn = "519011"
            api.inverter_sn = [inverter_sn]
            api.is_tou_v2_mode = lambda sn: False
            api.cached_values[inverter_sn] = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: register.replace("62", junk)}
            assert await api.decode_time_windows(inverter_sn) is None, (length, junk)
            assert inverter_sn not in api.schedules_loaded
            assert await api.write_time_windows_if_changed(inverter_sn) is True
            assert api.read_and_write_cid_calls == [], (length, junk, api.read_and_write_cid_calls)

            # The same inverter once the register reads properly, an empty current still being 0A
            api.cached_values[inverter_sn] = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: register}
            slot = (await api.decode_time_windows(inverter_sn))[1]
            assert (slot["charge_current"], slot["discharge_current"], slot["charge_end_time"]) == (62.0, 0.0, "05:30"), slot
    print("PASSED: V1 schedule with a junk current is not used")
    return False


async def test_set_storage_mode_if_needed_no_changes():
    """Test set_storage_mode_if_needed skips write when mode matches cache"""
    print("\n=== Test: set_storage_mode_if_needed no changes ===")

    api = MockSolisAPI()
    inverter_sn = "789012"
    api.inverter_sn = [inverter_sn]

    # Setup cached value (currently Self-Use + Battery Reserve = 51)
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "51"}

    # Call set_storage_mode_if_needed with same mode
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    # Verify NO write was attempted
    calls = api.read_and_write_cid_calls
    assert len(calls) == 0, f"Expected 0 calls when mode unchanged, got {len(calls)}"

    print("PASSED: set_storage_mode_if_needed skips write when mode unchanged")
    return False


async def test_set_storage_mode_if_needed_all_modes():
    """Test set_storage_mode_if_needed with multiple mode transitions"""
    print("\n=== Test: set_storage_mode_if_needed all modes ===")

    api = MockSolisAPI()
    inverter_sn = "890123"
    api.inverter_sn = [inverter_sn]

    # Initialize cache
    api.cached_values[inverter_sn] = {}

    # Test mode transitions (sequential, each uses previous cached value)
    # Default cache = 1 (1<<SOLIS_BIT_SELF_USE)
    test_modes = [
        ("Self-Use", "51"),  # bits 0,1,4,5 = 1+2+16+32 = 51
        ("Feed-in priority", "114"),  # bits 1,4,5,6 = 2+16+32+64 = 114
        ("Self-Use - No Timed Charge/Discharge", "17"),  # bits 0,4 = 17
        ("Feed-in priority - No Timed Charge/Discharge", "80"),  # bits 4,6 = 80
    ]

    for mode_name, expected_value in test_modes:
        # Clear call log
        api.read_and_write_cid_calls = []

        # Change mode
        await api.set_storage_mode_if_needed(inverter_sn, mode_name)

        # Verify write occurred
        calls = api.read_and_write_cid_calls
        assert len(calls) == 1, f"Expected 1 call for mode '{mode_name}', got {len(calls)}"

        # Verify correct value
        call = calls[0]
        assert call["value"] == expected_value, f"Expected value '{expected_value}' for {mode_name}, got {call['value']}"

        # Update cache to simulate successful write
        api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE] = expected_value

        # Call again - should NOT write (already set)
        api.read_and_write_cid_calls = []
        await api.set_storage_mode_if_needed(inverter_sn, mode_name)
        assert len(api.read_and_write_cid_calls) == 0, f"Should not write when {mode_name} already set"

    print("PASSED: Multiple mode transitions handled correctly")
    return False


class _StorageModeInverter(MockSolisAPI):
    """Stub whose CID 636 behaviour the test controls, driven through the real write/verify path.

    MockSolisAPI.read_and_write_cid always reports success, which cannot express an inverter that
    accepts a write and then reports a different value back, so the real implementation is used
    here with only read_cid/write_cid replaced.
    """

    def __init__(self, register, strip_tou=False, refuse_all=False):
        """Start at `register`; optionally mask off the TOU bit, or ignore writes entirely."""
        super().__init__()
        self.register = register
        self.strip_tou = strip_tou
        self.refuse_all = refuse_all
        self.writes = []

    read_and_write_cid = SolisAPI.read_and_write_cid
    # The firmware generation now decides whether the mode value carries the TOU bit, so the real
    # CID 6798 detection is used here rather than MockSolisAPI's _test_v2_mode override (#4774).
    is_tou_v2_mode = SolisAPI.is_tou_v2_mode

    async def read_cid(self, inverter_sn, cid):
        """Report the stub register, refreshing the cache the way the real read does."""
        self.cached_values.setdefault(inverter_sn, {})[cid] = str(self.register)
        return str(self.register), {}

    async def write_cid(self, inverter_sn, cid, value, old_value=None, field_description=None):
        """Accept the write (the API answers code 0 either way) and apply the stub's policy."""
        self.writes.append(int(value))
        if not self.refuse_all:
            self.register = int(value)
            if self.strip_tou:
                self.register &= ~(1 << SOLIS_BIT_TOU_MODE)
        self.cached_values.setdefault(inverter_sn, {})[cid] = str(value)
        self.log(f"Solis API: Set storage mode to {value} on {inverter_sn}")
        return True


async def test_compute_solis_mode_value_can_drop_the_tou_bit():
    """Issue #4707: callers must be able to ask for a mode value with the TOU bit left clear.

    Some inverters will not take bit 1 on CID 636 - the control API answers with code 0 and the
    register comes back without it. The remaining modes are still valid, they just shift down:
    35 becomes 33 and 98 becomes 96.
    """
    failed = False
    print("\n=== Test: compute_solis_mode_value can drop the TOU bit ===")

    # (mode, starting value, expected with the bit dropped, expected by default, description)
    cases = [
        (ENUM_SELF_USE, 33, 33, 35, "Self-Use"),
        (ENUM_FEED_IN_PRIORITY, 96, 96, 98, "Feed-in priority"),
        # Bits outside the mode table (here bit 7) are independent modifiers and must survive:
        # this is the 179 -> 177 pair reported in the issue.
        (ENUM_SELF_USE, 179, 177, 179, "Self-Use with an unrelated bit 7 set"),
        # Modes that already clear the bit are unaffected either way.
        (ENUM_SELF_USE_NO_GRID_CHARGING, 33, 1, 1, "Self-Use - No Timed Charge/Discharge"),
        (ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, 98, 64, 64, "Feed-in priority - No Timed Charge/Discharge"),
    ]

    for mode_enum, old_value, expected_dropped, expected_default, description in cases:
        dropped = compute_solis_mode_value(mode_enum, old_value, drop_tou_bit=True)
        if dropped != expected_dropped:
            print("ERROR: {} from {} with the bit dropped: expected {}, got {}".format(description, old_value, expected_dropped, dropped))
            failed = True
        if dropped & (1 << SOLIS_BIT_TOU_MODE):
            print("ERROR: {} from {}: TOU bit still set in {}".format(description, old_value, dropped))
            failed = True

        default = compute_solis_mode_value(mode_enum, old_value)
        if default != expected_default:
            print("ERROR: {} from {} by default: expected {}, got {}".format(description, old_value, expected_default, default))
            failed = True

    if not failed:
        print("PASSED: compute_solis_mode_value can drop the TOU bit, and does not by default")
    return failed


async def test_storage_mode_drops_the_tou_bit_on_tou_v2_firmware():
    """Issue #4774: on TOU V2 firmware the mode value must never carry the TOU bit.

    On firmware 4B and above the timed charge/discharge enable moved into the per-slot registers
    (CIDs 5916/5922) and every mode value carrying bit 1 was dropped from the table - 35 became
    33, 98 became 96. Asking for the bit there produces a write the control API answers with code
    0 and then reads back without it, which is the verify-fail loop #4707 reported. Deciding it
    from the firmware generation is deterministic, so one inconsistent read-back cannot change it.

    The Battery Reserve bit (16) is always set now, so the values below carry it: 33 -> 49, 35 -> 51.
    """
    failed = False
    print("\n=== Test: storage mode drops the TOU bit on TOU V2 firmware ===")

    inverter_sn = "6031052254150188"
    api = _StorageModeInverter(register=1, strip_tou=True)
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1", SOLIS_CID_TOU_V2_MODE: "43605"}

    for _ in range(3):
        await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [49]:
        print("ERROR: expected one write of 49 with the TOU bit already dropped, got {}".format(api.writes))
        failed = True
    if api.register != 49:
        print("ERROR: expected the inverter to settle at 49, got {}".format(api.register))
        failed = True

    warnings = [m for m in api.log_messages if m.startswith("Warn:") and str(SOLIS_CID_STORAGE_MODE) in m]
    if warnings:
        print("ERROR: expected no verify warnings on TOU V2 firmware, got {}".format(warnings))
        failed = True

    if not failed:
        print("PASSED: the TOU bit is never asked for on TOU V2 firmware")
    return failed


async def test_storage_mode_keeps_asking_for_the_tou_bit_on_tou_v1_firmware():
    """Issue #4774: a stripped TOU bit on V1 firmware must not latch a refusal.

    #4710 concluded "this inverter will not take bit 1" from a single read-back taken about half
    a second after the write, and held it for eight hours. On the inverters in #4774 that mismatch
    is transient - the same write of 179 verifies minutes before and minutes after the one that
    fails - so a single sample cannot establish a firmware property. On V1 firmware bit 1 *is* the
    timed charge/discharge enable, so dropping it silently disables the charge window; keep asking.

    The Battery Reserve bit (16) is always set now, so the values below carry it: 33 -> 49, 35 -> 51.
    """
    failed = False
    print("\n=== Test: storage mode keeps asking for the TOU bit on TOU V1 firmware ===")

    inverter_sn = "1031260253072197"
    # No CID 6798 in the cache, so this is the older per-mode-table firmware.
    api = _StorageModeInverter(register=1, strip_tou=True)
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    for _ in range(3):
        await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [51, 51, 51]:
        print("ERROR: expected the TOU bit to be asked for every cycle, got {}".format(api.writes))
        failed = True

    if not failed:
        print("PASSED: a stripped TOU bit on V1 firmware is retried rather than latched")
    return failed


async def test_a_transient_tou_bit_strip_is_recovered_on_the_next_cycle():
    """Issue #4774: the cycle after a stripped TOU bit must re-assert it, not go quiet.

    This is the reported failure. The verify read refreshes the cache, so after a stripped write
    the cache holds 33; with the refusal latched the computed value was also 33, the two matched,
    and set_storage_mode_if_needed() stopped writing CID 636 altogether - for eight hours, right
    across an overnight charge window. Predbat reported a charge target every cycle while the
    inverter sat with timed charge/discharge disabled.

    The Battery Reserve bit (16) is always set now, so the values below carry it: 33 -> 49, 35 -> 51.
    """
    failed = False
    print("\n=== Test: a transient TOU bit strip is recovered on the next cycle ===")

    inverter_sn = "1031260253072197"
    api = _StorageModeInverter(register=1, strip_tou=True)
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "1"}

    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.register != 49:
        print("ERROR: expected the stripped write to leave the inverter at 49, got {}".format(api.register))
        failed = True

    # The very same write succeeds on the next cycle, as it does in the reported logs.
    api.strip_tou = False
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [51, 51]:
        print("ERROR: expected 51 to be requested again after the strip, got {}".format(api.writes))
        failed = True
    if api.register != 51:
        print("ERROR: expected the inverter to recover to 51, got {}".format(api.register))
        failed = True

    if not failed:
        print("PASSED: a transient TOU bit strip is re-asserted rather than believed")
    return failed


async def test_storage_mode_keeps_the_tou_bit_when_the_inverter_accepts_it():
    """Issue #4707: an inverter that does take bit 1 must keep getting it.

    Dropping it there would be a silent downgrade - without the TOU bit, 33 means
    "Self-Use - No Timed Charge/Discharge" on the firmware that still uses that table.

    The Battery Reserve bit (16) is always set now, so the values below carry it: 33 -> 49, 35 -> 51.
    """
    failed = False
    print("\n=== Test: storage mode keeps the TOU bit when it is accepted ===")

    inverter_sn = "1031260253072197"
    api = _StorageModeInverter(register=49, strip_tou=False)
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "49"}

    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.register != 51:
        print("ERROR: expected the inverter to reach 51, got {}".format(api.register))
        failed = True

    # Something outside Predbat moves it back; the next cycle must still ask for the TOU bit.
    api.register = 1
    api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE] = "1"
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [51, 51]:
        print("ERROR: expected 51 to be requested both times, got {}".format(api.writes))
        failed = True

    if not failed:
        print("PASSED: the TOU bit is retained on an inverter that accepts it")
    return failed


async def test_storage_mode_retries_a_wholesale_write_refusal():
    """Issue #4707: a write the inverter drops wholesale must keep being retried.

    Nothing about it says anything about bit 1 in particular, so it must not switch Predbat to a
    mode value it never asked for - on V1 firmware that would disable timed charge/discharge.
    """
    failed = False
    print("\n=== Test: storage mode retries a wholesale write refusal ===")

    inverter_sn = "1031260253072198"
    # Backup/Reserve (bit 4) already set; Self-Use computes 51, and this inverter takes nothing.
    api = _StorageModeInverter(register=17, refuse_all=True)
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "17"}

    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [51, 51]:
        print("ERROR: expected 51 (with the TOU bit) to be retried, got {}".format(api.writes))
        failed = True

    if not failed:
        print("PASSED: a wholesale write refusal is retried, not believed")
    return failed


class _LaggingReadInverter(MockSolisAPI):
    """Stub whose CID read-back can lag the write, the way a cloud snapshot does.

    The real write/verify path is used, with only read_cid/write_cid replaced, so the settle
    behaviour of read_and_write_cid() is exercised rather than described.
    """

    def __init__(self, register, stale_reads=0):
        """Start at `register`; the next `stale_reads` reads after each write report the old value."""
        super().__init__()
        self.register = register
        self.previous = register
        self.stale_reads = stale_reads
        self.stale_remaining = 0
        self.reads = 0
        self.writes = []

    read_and_write_cid = SolisAPI.read_and_write_cid

    async def read_cid(self, inverter_sn, cid):
        """Report the stub register, or the pre-write value while the snapshot is still behind."""
        self.reads += 1
        if self.stale_remaining > 0:
            self.stale_remaining -= 1
            value = self.previous
        else:
            value = self.register
        self.cached_values.setdefault(inverter_sn, {})[cid] = str(value)
        return str(value), {}

    async def write_cid(self, inverter_sn, cid, value, old_value=None, field_description=None):
        """Take the write, then hold the old value for the configured number of reads."""
        self.writes.append(int(value))
        self.previous = self.register
        self.register = int(value)
        self.stale_remaining = self.stale_reads
        self.cached_values.setdefault(inverter_sn, {})[cid] = str(value)
        return True


async def test_a_lagging_verify_read_is_settled_before_it_is_called_a_failure():
    """Issue #4774: re-read once after a settle delay before declaring a write failed.

    The verify read is taken about half a second after the write, and a read-back that disagrees
    is not proof the write was refused - the snapshot it came from can predate the write. Reading
    once more after a pause turns most of those into the success they actually were, which keeps
    the warning for writes that really were refused.
    """
    failed = False
    print("\n=== Test: a lagging verify read is settled before it is called a failure ===")

    inverter_sn = "1031260253072197"
    api = _LaggingReadInverter(register=33, stale_reads=1)

    result = await api.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, 35, field_description="storage mode to 35")

    if not result:
        print("ERROR: expected the settled read to report success")
        failed = True

    warnings = [m for m in api.log_messages if m.startswith("Warn:") and str(SOLIS_CID_STORAGE_MODE) in m]
    if warnings:
        print("ERROR: expected no failure warning once the read settled, got {}".format(warnings))
        failed = True

    if api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE] != "35":
        print("ERROR: expected the settled value to be cached, got {}".format(api.cached_values[inverter_sn][SOLIS_CID_STORAGE_MODE]))
        failed = True

    if not failed:
        print("PASSED: a lagging verify read is settled rather than reported as a failure")
    return failed


async def test_a_write_that_never_verifies_is_still_a_failure():
    """Issue #4774: the settle re-read must not paper over a write the inverter really did refuse.

    A refused write has to keep reaching the caller: write_time_windows_if_changed() reports it
    up to run(), which withholds the success timestamp so the component shows as unhealthy rather
    than silently fighting a register the inverter keeps rejecting (issue #4702).
    """
    failed = False
    print("\n=== Test: a write that never verifies is still a failure ===")

    inverter_sn = "1031260253072197"
    # Every read after a write reports the old value, so the settle read cannot rescue it.
    api = _LaggingReadInverter(register=33, stale_reads=99)

    result = await api.read_and_write_cid(inverter_sn, SOLIS_CID_STORAGE_MODE, 35, field_description="storage mode to 35")

    if result:
        print("ERROR: expected a write that never verifies to report failure")
        failed = True

    warnings = [m for m in api.log_messages if m.startswith("Warn:") and str(SOLIS_CID_STORAGE_MODE) in m]
    if len(warnings) != 1:
        print("ERROR: expected exactly one failure warning, got {}".format(warnings))
        failed = True

    if not failed:
        print("PASSED: a write that never verifies is still reported as a failure")
    return failed


async def test_is_inside_active_window():
    """Issue #4774: recognise when local time is inside a window Predbat has configured.

    Drives the extra slot-register read below, so it has to agree with the in_charge_slot /
    in_discharge_slot handling the V1 control path already uses - including windows that wrap
    midnight, and slots whose start and end are equal, which mean "not configured".
    """
    failed = False
    print("\n=== Test: is_inside_active_window ===")

    inverter_sn = "INV001"
    api = MockSolisAPI()
    api.inverter_sn = [inverter_sn]

    # (windows, "HH:MM" now, expected, description)
    cases = [
        ({}, "23:35", False, "no windows cached at all"),
        ({1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}, "23:35", True, "inside a charge window"),
        ({1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}, "23:50", False, "after a charge window"),
        ({1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "01:30"}}, "00:10", True, "inside a window that wraps midnight"),
        ({1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "01:30"}}, "02:00", False, "after a window that wraps midnight"),
        ({1: {"charge_enable": 0, "charge_start_time": "23:30", "charge_end_time": "23:45"}}, "23:35", False, "window is disabled"),
        ({1: {"charge_enable": 1, "charge_start_time": "00:00", "charge_end_time": "00:00"}}, "00:00", False, "start equals end, so nothing is configured"),
        ({1: {"discharge_enable": 1, "discharge_start_time": "17:00", "discharge_end_time": "19:00"}}, "18:00", True, "inside a discharge window"),
        ({2: {"charge_enable": 1, "charge_start_time": "04:00", "charge_end_time": "05:00"}}, "04:30", True, "a slot other than slot 1"),
    ]

    for windows, now_hhmm, expected, description in cases:
        api.charge_discharge_time_windows[inverter_sn] = windows
        hour, minute = (int(part) for part in now_hhmm.split(":"))
        api._test_now_utc_exact = datetime(2026, 8, 26, hour, minute, tzinfo=api.local_tz)
        result = api.is_inside_active_window(inverter_sn)
        if result != expected:
            print("ERROR: {} at {}: expected {}, got {}".format(description, now_hhmm, expected, result))
            failed = True

    if not failed:
        print("PASSED: is_inside_active_window agrees with the configured windows")
    return failed


async def test_slot_registers_are_re_read_while_a_window_is_live():
    """Issue #4774: poll the slot registers every 5 minutes while a window is in force.

    The slot registers are otherwise read once an hour, so drift during the one period that
    actually matters - the inverter dropping or rewriting the window Predbat programmed - can go
    unseen for up to 59 minutes. Re-reading refreshes cached_values, which is what
    write_time_windows_if_changed() compares against, so a drifted slot is rewritten the same
    cycle rather than at the top of the next hour.
    """
    failed = False
    print("\n=== Test: slot registers are re-read while a window is live ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn])
    api.inverter_sn = [sn]
    api.tou_v2_mode_saved = {sn: {"value": "43605", "read_at": datetime(2026, 8, 26, 23, 0, tzinfo=api.local_tz).isoformat()}}  # Startup read the TOU mode, so it is not read again
    api._test_v2_mode = True
    api._test_now_utc_exact = datetime(2026, 8, 26, 23, 35, tzinfo=api.local_tz)
    api.charge_discharge_time_windows[sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}

    await api.run(300, False)
    slot_polls = [c for c in api.poll_inverter_data_calls if c[1] == SOLIS_CID_LIST_TOU_V2]
    if len(slot_polls) != 1:
        print("ERROR: expected one slot-register poll inside the window, got {}".format(api.poll_inverter_data_calls))
        failed = True

    # Outside the window the hourly cadence is enough, so nothing extra is read.
    api.poll_inverter_data_calls = []
    api._test_now_utc_exact = datetime(2026, 8, 26, 23, 50, tzinfo=api.local_tz)
    await api.run(600, False)
    if api.poll_inverter_data_calls:
        print("ERROR: expected no extra poll outside the window, got {}".format(api.poll_inverter_data_calls))
        failed = True

    # And it stays on the 5 minute grid rather than firing every cycle.
    api._test_now_utc_exact = datetime(2026, 8, 26, 23, 35, tzinfo=api.local_tz)
    await api.run(305, False)
    if api.poll_inverter_data_calls:
        print("ERROR: expected no poll off the 5 minute boundary, got {}".format(api.poll_inverter_data_calls))
        failed = True

    # An hour boundary is also a 5 minute boundary, but the hourly poll has just read the same
    # registers, so the window must not read them a second time.
    api.poll_inverter_data_calls = []
    await api.run(3600, False)
    slot_polls = [c for c in api.poll_inverter_data_calls if c[1] == SOLIS_CID_LIST_TOU_V2]
    if len(slot_polls) != 1:
        print("ERROR: expected the hourly poll to read the slot registers once, got {}".format(api.poll_inverter_data_calls))
        failed = True

    if not failed:
        print("PASSED: slot registers are re-read every 5 minutes while a window is live")
    return failed


async def test_a_failed_hourly_slot_poll_is_retried_by_the_in_window_read():
    """PR #4783 review: a failed hourly poll must not count as having read the slot registers.

    poll_inverter_data() returns False only when the read raised, and it preserves the old cache
    in that case, so nothing was refreshed. Suppressing the in-window re-read on the strength of an
    attempt would leave stale slot data in place for another 5 minutes during a live window - the
    one period the extra read exists for.
    """
    failed = False
    print("\n=== Test: a failed hourly slot poll is retried by the in-window read ===")

    sn = "INV001"
    api = _make_run_api(configured_sns=[sn])
    api.inverter_sn = [sn]
    api._test_v2_mode = True
    api._test_now_utc_exact = datetime(2026, 8, 26, 23, 35, tzinfo=api.local_tz)
    api.charge_discharge_time_windows[sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}

    async def failing_slot_poll(inverter_sn, cids, batch=True):
        """Fail only the slot register read, so the assertion is about that one call."""
        api.poll_inverter_data_calls.append((inverter_sn, cids))
        return cids != SOLIS_CID_LIST_TOU_V2

    api.poll_inverter_data = failing_slot_poll

    await api.run(3600, False)
    slot_polls = [c for c in api.poll_inverter_data_calls if c[1] == SOLIS_CID_LIST_TOU_V2]
    if len(slot_polls) != 2:
        print("ERROR: expected the failed hourly slot poll to be retried in-window, got {} slot polls".format(len(slot_polls)))
        failed = True

    if not failed:
        print("PASSED: a failed hourly slot poll is retried by the in-window read")
    return failed


async def test_active_window_key_identifies_the_window_in_force():
    """Issue #4774: name the window that is running, so one window can be told from the next.

    The identity carries the slot and its times, because Predbat rewrites slot 1 while a window is
    running when the plan moves - the 23:30-23:45 window in the report became 00:00-01:30 - and
    that has to count as a new window rather than the one already seen.
    """
    failed = False
    print("\n=== Test: active_window_key identifies the window in force ===")

    inverter_sn = "INV001"
    api = MockSolisAPI()
    api.inverter_sn = [inverter_sn]
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}

    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 25, tzinfo=api.local_tz)
    if api.active_window_key(inverter_sn) is not None:
        print("ERROR: expected no window before it opens, got {}".format(api.active_window_key(inverter_sn)))
        failed = True

    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 35, tzinfo=api.local_tz)
    first_key = api.active_window_key(inverter_sn)
    if first_key is None:
        print("ERROR: expected a window key inside the window")
        failed = True

    # Steady inside the same window
    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 40, tzinfo=api.local_tz)
    if api.active_window_key(inverter_sn) != first_key:
        print("ERROR: expected the same key throughout one window, got {} then {}".format(first_key, api.active_window_key(inverter_sn)))
        failed = True

    # The plan moves the window while it is running
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "00:00", "charge_end_time": "01:30"}}
    api._test_now_utc_exact = datetime(2026, 8, 26, 0, 10, tzinfo=api.local_tz)
    if api.active_window_key(inverter_sn) == first_key:
        print("ERROR: expected a rewritten window to get its own key")
        failed = True

    if not failed:
        print("PASSED: active_window_key identifies the window in force")
    return failed


async def test_the_storage_mode_is_re_asserted_when_a_window_opens():
    """Issue #4774: write CID 636 once when a window comes into force, even if it already matches.

    The V1 control path chooses its mode from the clock, so the mode value changes at the moment a
    window opens and CID 636 is written there anyway. The V2 path chooses from slot1_active, which
    is "slot 1 has a window configured" - Predbat's intent, not the time - so the mode is written
    when the slot is programmed and then nothing happens at the window boundary at all. On the
    reported night the last CID 636 write was at 23:08 and the window opened at 23:30 with no write
    anywhere near it. Assert it once per window so V2 matches V1.
    """
    failed = False
    print("\n=== Test: the storage mode is re-asserted when a window opens ===")

    inverter_sn = "6031052254150188"
    # Already in the value V2 computes, so nothing but the window open can trigger a write.
    api = _StorageModeInverter(register=49)  # Self-Use + Battery Reserve on V2
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "49", SOLIS_CID_TOU_V2_MODE: "43605"}
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}

    # Slot programmed, window not yet open: the mode already matches, so nothing is written.
    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 25, tzinfo=api.local_tz)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.writes:
        print("ERROR: expected no write before the window opens, got {}".format(api.writes))
        failed = True

    # Window opens: assert the mode even though it equals the cache.
    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 30, tzinfo=api.local_tz)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.writes != [49]:
        print("ERROR: expected one mode write when the window opened, got {}".format(api.writes))
        failed = True

    # Still the same window: asserted once, not every cycle.
    for minute in (35, 40):
        api._test_now_utc_exact = datetime(2026, 8, 25, 23, minute, tzinfo=api.local_tz)
        await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.writes != [49]:
        print("ERROR: expected the assertion to happen once per window, got {}".format(api.writes))
        failed = True

    # Window over, then the same times come round again the next night: a new window, asserted again.
    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 50, tzinfo=api.local_tz)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    api._test_now_utc_exact = datetime(2026, 8, 26, 23, 30, tzinfo=api.local_tz)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")
    if api.writes != [49, 49]:
        print("ERROR: expected the next night's window to be asserted too, got {}".format(api.writes))
        failed = True

    if not failed:
        print("PASSED: the storage mode is re-asserted once when a window opens")
    return failed


async def test_a_window_rewritten_mid_flight_gets_its_own_mode_assertion():
    """Issue #4774: a window whose times move while it is running is a new window.

    This is the case that demonstrably worked in the report - charging began only after the plan
    rewrote slot 1 at 00:01 to a window that was already in progress - so it must not be mistaken
    for the window already asserted for.
    """
    failed = False
    print("\n=== Test: a window rewritten mid-flight gets its own mode assertion ===")

    inverter_sn = "6031052254150188"
    api = _StorageModeInverter(register=49)  # Self-Use + Battery Reserve on V2
    api.inverter_sn = [inverter_sn]
    api.cached_values[inverter_sn] = {SOLIS_CID_STORAGE_MODE: "49", SOLIS_CID_TOU_V2_MODE: "43605"}
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "23:45"}}

    api._test_now_utc_exact = datetime(2026, 8, 25, 23, 35, tzinfo=api.local_tz)
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    # The plan moves slot 1 to a window that is already in progress.
    api.charge_discharge_time_windows[inverter_sn] = {1: {"charge_enable": 1, "charge_start_time": "23:30", "charge_end_time": "01:30"}}
    await api.set_storage_mode_if_needed(inverter_sn, "Self-Use")

    if api.writes != [49, 49]:
        print("ERROR: expected the rewritten window to be asserted as well, got {}".format(api.writes))
        failed = True

    if not failed:
        print("PASSED: a window rewritten mid-flight gets its own mode assertion")
    return failed


async def test_set_arg_auto_warns_once_on_apps_yaml_override():
    """
    Test ComponentBase.set_arg_auto() (issue #4494 follow-up, PR #4500 review): when
    automatic_config() binds a key to an auto-discovered entity, and the user had already set
    that key explicitly in apps.yaml, auto-discovery must still win (unchanged behaviour) but a
    one-time note should be logged so the override isn't silently invisible.
    """
    print("\n=== Test: set_arg_auto warns once on apps.yaml override ===")

    api = MockSolisAPI()
    set_arg_calls = {}

    def mock_set_arg(key, value):
        set_arg_calls[key] = value

    api.set_arg = mock_set_arg
    api.base.args_from_apps_yaml = {"battery_scaling": [1.0], "num_inverters": 1}
    api.base.apps_yaml_override_warned = set()

    # User's apps.yaml value differs from what auto-discovery wants to set - warn once, but
    # still apply the auto-discovered value (existing precedence is unchanged)
    api.set_arg_auto("battery_scaling", ["sensor.predbat_solis_abc123_battery_soh"])
    assert set_arg_calls.get("battery_scaling") == ["sensor.predbat_solis_abc123_battery_soh"], "Auto-discovered value should still win"
    assert any("apps.yaml sets 'battery_scaling: [1.0]'" in msg for msg in api.log_messages), "Should warn once about the apps.yaml override"
    warn_count = sum(1 for msg in api.log_messages if "apps.yaml sets 'battery_scaling" in msg)
    assert warn_count == 1, f"Should warn exactly once, got {warn_count}"

    # Calling again for the same key (e.g. next automatic_config() run) must not repeat the warning
    api.set_arg_auto("battery_scaling", ["sensor.predbat_solis_abc123_battery_soh"])
    warn_count = sum(1 for msg in api.log_messages if "apps.yaml sets 'battery_scaling" in msg)
    assert warn_count == 1, f"Warning should not repeat, got {warn_count}"

    # apps.yaml value happens to already equal the auto-discovered value - nothing was actually
    # overridden, so no warning
    api.set_arg_auto("num_inverters", 1)
    assert not any("num_inverters" in msg for msg in api.log_messages), "Should not warn when nothing was actually overridden"

    # Key never set in apps.yaml at all - no warning
    api.set_arg_auto("grid_power", ["sensor.predbat_solis_abc123_grid_power"])
    assert not any("grid_power" in msg for msg in api.log_messages), "Should not warn for a key the user never configured"

    print("PASSED: set_arg_auto warns once on a genuine apps.yaml override and stays silent otherwise")
    return False


async def test_automatic_config_keeps_apps_yaml_inverter_limits():
    """GH#4940: an inverter_limit_charge/_discharge the user set in apps.yaml wins over the inverter's own limit.

    automatic_config() binds each direction's limit to the inverter's max charge/discharge power, but
    those settings are also where a user states a lower cap (an AC rating, a DNO limit), so they are
    bound with overwrite=False - while battery_rate_max keeps the usual auto-discovery-wins rule.
    """
    print("\n=== Test: automatic_config keeps apps.yaml inverter limits ===")
    api = MockSolisAPI(prefix="predbat")
    api.inverter_sn = ["ABC123"]
    api.inverter_details = {"ABC123": {"batteryHealthSoh": 95}}
    set_arg_calls = {}

    def mock_set_arg(key, value):
        set_arg_calls[key] = value

    api.set_arg = mock_set_arg
    api.base.args_from_apps_yaml = {"inverter_limit_discharge": 5000, "battery_rate_max": 6000}
    api.base.apps_yaml_override_warned = set()

    _run_legacy(api)

    assert "inverter_limit_discharge" not in set_arg_calls, f"The apps.yaml inverter_limit_discharge must be left as written, got {set_arg_calls.get('inverter_limit_discharge')}"
    assert any("keeping your apps.yaml setting" in msg and "inverter_limit_discharge" in msg for msg in api.log_messages), "Keeping the user's inverter_limit_discharge should be logged"
    assert set_arg_calls.get("inverter_limit_charge") == ["sensor.predbat_solis_abc123_slot_charge_power_max"], f"An unset inverter_limit_charge must still be auto-bound, got {set_arg_calls.get('inverter_limit_charge')}"
    assert set_arg_calls.get("battery_rate_max") == ["sensor.predbat_solis_abc123_battery_rate_max"], f"battery_rate_max keeps auto-discovery precedence, got {set_arg_calls.get('battery_rate_max')}"
    print("PASSED: apps.yaml inverter limits win, unset ones are auto-bound")
    return False


async def test_publish_battery_rate_max_is_larger_limit():
    """GH#4940: the battery_rate_max sensor is the larger of the max charge and discharge power.

    Predbat clamps both directions to battery_rate_max, so it must not be the charge limit alone
    (the reporter's 2647W charge / 5559W discharge battery was planned discharging at 2647W). With
    one limit unread it is the other, and with neither there is no figure to publish.
    """
    print("\n=== Test: battery_rate_max sensor is the larger of the two limits ===")
    from solis import SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT, SOLIS_CID_STORAGE_MODE

    sn = "SN0RATE1"
    # A 15S LV pack (batteryAcvSet 53.2V), so amps convert at its 48V nominal
    cases = [
        ("discharge above charge", "55", "116", int(116 * 48.0)),
        ("charge above discharge", "116", "55", int(116 * 48.0)),
        ("equal limits", "70", "70", int(70 * 48.0)),
        ("discharge unread", "55", None, int(55 * 48.0)),
        ("charge unread", None, "116", int(116 * 48.0)),
        ("neither read", None, None, None),
    ]
    for label, charge_amps, discharge_amps, expected in cases:
        api = MockSolisAPI()
        api.inverter_sn = [sn]
        api.inverter_details[sn] = {"inverterName": "Rate Test", "batteryVoltage": 52.1, "batteryAcvSet": 53.2}
        values = {SOLIS_CID_STORAGE_MODE: "33"}
        if charge_amps is not None:
            values[SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT] = charge_amps
        if discharge_amps is not None:
            values[SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT] = discharge_amps
        api.cached_values[sn] = values
        api.charge_discharge_time_windows[sn] = {}

        await api.publish_entities()

        rate_max = api.dashboard_items.get(f"sensor.{api.prefix}_solis_{sn.lower()}_battery_rate_max")
        assert rate_max is not None, f"{label}: battery_rate_max sensor should be published"
        assert rate_max["state"] == expected, f"{label}: expected battery_rate_max {expected}W, got {rate_max['state']}"
        assert rate_max["attributes"]["unit_of_measurement"] == "W", f"{label}: battery_rate_max should be in W"
    print("PASSED: battery_rate_max is the larger of the two limits")
    return False


def test_solis_cli_config_keys_match_component():
    """The CLI's apps.yaml key names are the ones the Solis component declares, and it reads every one it needs.

    The CLI maps its argument names onto apps.yaml keys by hand, because components.py imports
    solis.py. This keeps that copy honest if a key is renamed or a new one added in COMPONENT_LIST.
    """
    print("\n=== Test: Solis CLI config keys match the component ===")
    from components import COMPONENT_LIST
    from solis import SOLIS_CLI_CONFIG_KEYS

    declared = {name: spec["config"] for name, spec in COMPONENT_LIST["solis"]["args"].items() if spec.get("config")}
    for name, config_key in SOLIS_CLI_CONFIG_KEYS.items():
        assert declared.get(name) == config_key, f"CLI maps {name} to {config_key}, the component declares {declared.get(name)}"
    # automatic and control_enable are the CLI's own decision (--write), everything else it must read
    unread = set(declared) - set(SOLIS_CLI_CONFIG_KEYS) - {"automatic", "control_enable"}
    assert not unread, f"component args the CLI --config does not read: {sorted(unread)}"
    print("PASSED: Solis CLI config keys match the component")
    return False


def test_merge_solis_cli_settings():
    """--config fills in what the command line left unset, the command line wins, and the auth method follows the credentials."""
    print("\n=== Test: merge Solis CLI settings ===")
    from solis import merge_solis_cli_settings

    blank_cli = {"api_key": None, "api_secret": None, "auth_method": None, "access_token": None, "token_hash": None, "user_id": None, "supabase_url": None, "supabase_key": None}

    # An api-key config: taken as is, and the used list names the keys (never values)
    config = {"solis_api_key": "cfg_key", "solis_api_secret": "cfg_secret", "solis_inverter_sn": ["SN1"], "solis_nominal_voltage": 51.2, "solis_automatic": True}
    merged, used = merge_solis_cli_settings(blank_cli, config)
    assert merged["api_key"] == "cfg_key" and merged["api_secret"] == "cfg_secret", f"credentials not taken from config: {merged}"
    assert merged["inverter_sn"] == ["SN1"] and merged["nominal_voltage"] == 51.2, f"inverter settings not taken from config: {merged}"
    assert merged["auth_method"] == "api_key", f"api-key config should resolve to api_key, got {merged['auth_method']}"
    assert set(used) == {"solis_api_key", "solis_api_secret", "solis_inverter_sn", "solis_nominal_voltage"}, f"unexpected used keys {used}"
    assert "solis_automatic" not in used, "solis_automatic is the CLI's own decision and must not be read"

    # The command line wins over the config
    merged, used = merge_solis_cli_settings(dict(blank_cli, api_key="cli_key"), config)
    assert merged["api_key"] == "cli_key" and "solis_api_key" not in used, f"command line api_key should win, got {merged['api_key']} with used {used}"

    # A predbat.com OAuth config: token plus the refresh settings, and OAuth chosen from the token alone
    oauth_config = {"solis_token_hash": "hash", "solis_token_expires_at": "2026-10-01T00:00:00Z", "user_id": "instance", "supabase_url": "https://example.supabase.co", "supabase_key": "anon"}
    merged, used = merge_solis_cli_settings(blank_cli, oauth_config)
    assert merged["auth_method"] == "oauth", f"a token with no api key should resolve to oauth, got {merged['auth_method']}"
    assert merged["user_id"] == "instance" and merged["supabase_url"] == "https://example.supabase.co" and merged["supabase_key"] == "anon", f"OAuth refresh settings not taken: {merged}"
    assert merged["token_hash"] == "hash" and merged["token_expires_at"] == "2026-10-01T00:00:00Z", f"token not taken: {merged}"

    # Both present and no declared method: the component's api_key default, unless solis_auth_method says otherwise
    both = dict(config, solis_access_token="token")
    assert merge_solis_cli_settings(blank_cli, both)[0]["auth_method"] == "api_key", "with both credentials and no declared method, api_key is the default"
    assert merge_solis_cli_settings(blank_cli, dict(both, solis_auth_method="oauth"))[0]["auth_method"] == "oauth", "solis_auth_method must decide when declared"
    assert merge_solis_cli_settings(dict(blank_cli, auth_method="oauth"), config)[0]["auth_method"] == "oauth", "--auth-method must win over the config"

    # Empty values in the config are not taken
    merged, used = merge_solis_cli_settings(blank_cli, {"solis_api_key": "", "solis_inverter_sn": []})
    assert not used and not merged.get("api_key"), f"empty config values should be skipped, got {merged} with used {used}"
    print("PASSED: Solis CLI settings merge")
    return False


def test_load_solis_cli_config_resolves_secrets():
    """--config resolves !secret against a secrets.yaml beside the file, unless PREDBAT_SECRETS_FILE names another."""
    print("\n=== Test: Solis CLI config resolves secrets ===")
    import os
    import tempfile
    from solis import load_solis_cli_config

    saved_env = os.environ.pop("PREDBAT_SECRETS_FILE", None)
    try:
        with tempfile.TemporaryDirectory() as config_dir, tempfile.TemporaryDirectory() as other_dir:
            apps_path = os.path.join(config_dir, "apps.yaml")
            with open(apps_path, "w") as handle:
                handle.write("pred_bat:\n  module: predbat\n  solis_api_key: !secret solis_key\n  solis_inverter_sn: SN1\n")
            with open(os.path.join(config_dir, "secrets.yaml"), "w") as handle:
                handle.write("solis_key: beside_value\n")
            other_secrets = os.path.join(other_dir, "secrets.yaml")
            with open(other_secrets, "w") as handle:
                handle.write("solis_key: env_value\n")

            config = load_solis_cli_config(apps_path)
            assert config.get("solis_api_key") == "beside_value", f"secret should resolve from the secrets.yaml beside the config, got {config.get('solis_api_key')!r}"
            assert config.get("solis_inverter_sn") == "SN1", f"plain values should load, got {config.get('solis_inverter_sn')!r}"

            os.environ["PREDBAT_SECRETS_FILE"] = other_secrets
            config = load_solis_cli_config(apps_path)
            assert config.get("solis_api_key") == "env_value", f"PREDBAT_SECRETS_FILE should win over the file beside the config, got {config.get('solis_api_key')!r}"
    finally:
        os.environ.pop("PREDBAT_SECRETS_FILE", None)
        if saved_env is not None:
            os.environ["PREDBAT_SECRETS_FILE"] = saved_env
    print("PASSED: Solis CLI config resolves secrets")
    return False


def _limits_api(values, infos=None, power=3.6):
    """A MockSolisAPI holding one 15S LV inverter (48V) with the given registers and per-register cloud info."""
    api = MockSolisAPI()
    sn = "SN0LIMITS"
    api.inverter_sn = [sn]
    api.inverter_details[sn] = {"power": power, "powerStr": "kW", "batteryAcvSet": 53.2}
    api.cached_values[sn] = dict(values)
    api.cached_infos[sn] = dict(infos or {})
    return api, sn


def test_slot_current_limits_inputs():
    """slot_current_limits() keeps the write path's cap and reports each input to it (issue #5187)."""
    print("\n=== Test: slot current limits and their inputs ===")

    # The issue #5187 shape: 100A registers on a 3.6kW inverter, capped at the 75A rated current
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "100", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "100"})
    limits = api.slot_current_limits(sn)
    assert (limits["charge"], limits["discharge"]) == (75.0, 75.0), f"expected both capped at 75A, got {limits}"
    assert limits["rated"] == 75.0 and limits["rated_capped"], f"the rated cap should apply, got {limits}"
    assert (limits["charge_register"], limits["discharge_register"]) == ("100", "100"), f"raw registers should be reported, got {limits}"

    # Issue #5068: the sysCommand max SolisCloud returns with each slot register is ignored. An
    # S5-EH1P5K-L (model 3104, 5kW, 51.2V pack, 100A registers) was handed the 60A limit defined for
    # models 3101/3102 - and 62.5A for slot 1 charge, from yet another model list - while its slots
    # 2-6 held 100A. Before probing it runs at its rated estimate, and the probe starts at 100A.
    def definition(limit, models):
        """A sysCommand definition as the API-key route returns it."""
        return {"sysCommand": {"min": 0.0, "max": limit, "unit": "A", "productModel": models}}

    infos = {cid: definition(60.0, "f4,f7,f8,3101,3102,3109,3110,3121,3122,f5") for cid in SOLIS_CID_CHARGE_CURRENT[1:] + SOLIS_CID_DISCHARGE_CURRENT}
    infos[SOLIS_CID_CHARGE_CURRENT[0]] = definition(62.5, "3111,3140,3145")
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "100", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "100"}, infos, power=5.0)
    api.inverter_details[sn]["batteryAcvSet"] = 58.0  # 16S, so 51.2V
    limits = api.slot_current_limits(sn)
    assert (limits["charge_battery"], limits["discharge_battery"]) == (100.0, 100.0), f"the slot metadata must not lower the battery-side cap, got {limits}"
    assert (limits["charge"], limits["discharge"]) == (97.0, 97.0) and limits["rated_capped"], f"before probing the 97A rated estimate should apply, not the 60A metadata, got {limits}"
    assert "metadata" not in api.describe_slot_current_limits(sn, limits), "the limits line should not mention metadata that is not used"

    # Registers not read: the 60A default is the starting point, below the rated current so nothing caps it
    api, sn = _limits_api({})
    limits = api.slot_current_limits(sn)
    assert limits["charge_register"] is None and limits["charge_base"] == 60.0 and limits["charge"] == 60.0, f"unread register should start from the 60A default, got {limits}"
    assert not limits["rated_capped"], f"75A rated should not cap a 60A default, got {limits}"

    # Unknown size: no rated cap at all
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "100"}, power=None)
    limits = api.slot_current_limits(sn)
    assert limits["rated"] is None and not limits["rated_capped"] and limits["discharge"] == 100.0, f"no rating should leave 100A, got {limits}"  # encoding-ok: slot current in amps, not an export limit
    print("PASSED: slot current limits and their inputs")
    return False


def test_slot_current_limits_logged_on_change():
    """The limits line names every input, and is logged once per change rather than every cycle."""
    print("\n=== Test: slot current limits logged on change ===")
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "100"}, {SOLIS_CID_DISCHARGE_CURRENT[0]: {"sysCommand": {"max": 100}}})
    text = api.describe_slot_current_limits(sn, api.slot_current_limits(sn))
    print(text)
    assert "charge 75.0A from the rated current (register 100A)" in text, f"charge inputs missing: {text}"
    assert "discharge 60.0A from the default (register not read, default 60.0A)" in text, f"discharge inputs missing: {text}"
    assert "rated 75.0A from 3.6kW at 48.0V" in text and "applied" not in text, f"rated inputs missing: {text}"

    for _ in range(3):
        api.log_slot_current_limits(sn, api.slot_current_limits(sn))
    assert sum("Slot current limits for" in m for m in api.log_messages) == 1, "unchanged limits should be logged once"
    api.cached_values[sn][SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT] = "62.5"
    api.log_slot_current_limits(sn, api.slot_current_limits(sn))
    assert sum("Slot current limits for" in m for m in api.log_messages) == 2, "changed limits should be logged again"
    print("PASSED: slot current limits logged on change")
    return False


def test_describe_inverter_detail_allow_list():
    """The inverter summary carries model, rating, firmware and packs, and none of the owner's details."""
    print("\n=== Test: inverter detail summary allow-list ===")
    api = MockSolisAPI()
    sn = "SN0DETAIL"
    api.parallel_battery_count[sn] = 2
    detail = {
        "productModel": "3102",
        "power": 3.6,
        "powerStr": "kW",
        "parallelBattery": "1.0",
        "batteryType": "PYLON_LV",
        "version": "3F0075",
        "inverterSoftwareVersion": "0075",
        "stationName": "Home",
        "address": "1 Private Road",
        "sn": sn,
        "userId": "12345",
        "batteryJump": {"canJump": True, "batteryCount": 1, "batterySn": "PRIVATE-PACK-SERIAL"},
        "batteryVoltage": 52.1,
    }
    text = api.describe_inverter_detail(sn, detail)
    print(text)
    for expected in ("productModel='3102'", "power=3.6", "powerStr='kW'", "parallelBattery='1.0'", "batteryType='PYLON_LV'", "version='3F0075'", "inverterSoftwareVersion='0075'", "2 battery pack(s)"):
        assert expected in text, f"{expected} missing from {text}"
    for private in ("Home", "Private Road", "12345", "PRIVATE-PACK-SERIAL", "batteryVoltage"):
        assert private not in text, f"{private} must not be logged: {text}"
    print("PASSED: inverter detail summary allow-list")
    return False


async def test_fetch_inverter_details_logs_summary_on_change():
    """fetch_inverter_details() logs the inverter summary the first time and whenever it changes."""
    print("\n=== Test: inverter detail summary logged on change ===")
    api = MockSolisAPI()
    sn = "SN0FETCH"
    detail = {"productModel": "3102", "power": 3.6, "powerStr": "kW", "parallelBattery": "0.0"}

    async def fake_get_inverter_detail(inverter_sn):
        """Return the current simulated detail."""
        return dict(detail)

    api.get_inverter_detail = fake_get_inverter_detail
    for _ in range(3):
        assert await api.fetch_inverter_details(sn)
    lines = [m for m in api.log_messages if f"Inverter {sn} details:" in m]
    assert len(lines) == 1 and "1 battery pack(s)" in lines[0], f"expected one summary line, got {lines}"
    detail["parallelBattery"] = "1.0"
    await api.fetch_inverter_details(sn)
    lines = [m for m in api.log_messages if f"Inverter {sn} details:" in m]
    assert len(lines) == 2 and "2 battery pack(s)" in lines[1], f"a changed pack count should be logged, got {lines}"
    print("PASSED: inverter detail summary logged on change")
    return False


def test_calculated_max_currents_names_inputs():
    """The max currents line separates a register x pack count from the default used when it was never read."""
    print("\n=== Test: calculated max currents names its inputs ===")
    api = MockSolisAPI()
    sn = "SN0CURRENTS"
    api.parallel_battery_count[sn] = 2
    api.cached_values[sn] = {SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "50"}
    api._calculate_max_currents(sn)
    line = [m for m in api.log_messages if "Calculated max currents" in m][-1]
    print(line)
    assert "charge=100.0A (register 50A x 2 pack(s))" in line, f"charge inputs missing: {line}"
    assert "discharge=100.0A (register not read, default)" in line, f"discharge default not named: {line}"
    print("PASSED: calculated max currents names its inputs")
    return False


async def test_response_observer_sees_whole_reply():
    """response_observer is handed every reply in full - error replies and HTTP failures included - and is off by default."""
    print("\n=== Test: response observer sees the whole reply ===")
    from solis import SolisAPIError

    reply = {"code": "0", "msg": "success", "data": {"msg": "60", "yuanzhi": "60", "extra": {"min": 0, "max": 60}}}
    api = MockSolisAPI()
    assert api.response_observer is None, "the observer must be off by default"
    api.session = _RecordingSession(_FakeResponse(status=200, payload=reply))
    seen = []
    api.response_observer = lambda endpoint, payload, received: seen.append((endpoint, payload, received))
    data = await api._execute_request(SOLIS_READ_ENDPOINT, {"inverterSn": "SN1", "cid": 5967})
    assert data == reply["data"], f"the data field should still be returned, got {data}"
    assert seen == [(SOLIS_READ_ENDPOINT, {"inverterSn": "SN1", "cid": 5967}, reply)], f"the observer should get the whole reply, got {seen}"

    # A refused request is observed before it raises - its reply is what explains the refusal
    refused = {"code": "B0107", "msg": "value out of range"}
    api.session = _RecordingSession(_FakeResponse(status=200, payload=refused))
    try:
        await api._execute_request(SOLIS_CONTROL_ENDPOINT, {"inverterSn": "SN1", "cid": 5967, "value": "75"})
    except SolisAPIError:
        pass
    assert seen[-1][2] == refused, f"an error reply should be observed, got {seen[-1]}"

    api.session = _RecordingSession(_FakeResponse(status=500, payload={"oops": 1}))
    try:
        await api._execute_request(SOLIS_READ_ENDPOINT, {"inverterSn": "SN1", "cid": 5967})
    except SolisAPIError:
        pass
    assert seen[-1][2].get("http_status") == 500, f"an HTTP failure should be observed, got {seen[-1]}"
    print("PASSED: response observer sees the whole reply")
    return False


async def test_publish_slot_power_limits_follow_the_cap():
    """The planner's limits are what a slot can be set to, not the raw battery limit registers (issue #5187).

    A 3.6kW inverter reads 100A in CID 7224/7226 - 4800W at 48V - but a slot can be set to 75A by its
    rating, and only 60A once probed. battery_rate_max, the slot power limits and the slot power
    sliders must all follow that, while max_charge_power keeps showing the register itself.
    """
    print("\n=== Test: published slot power limits follow the slot current cap ===")
    from solis import SOLIS_CID_STORAGE_MODE

    api, sn = _probe_api()
    api.cached_values[sn][SOLIS_CID_STORAGE_MODE] = "33"
    prefix, lower = api.prefix, sn.lower()

    def published():
        """The published limits, in watts."""
        return {name: api.dashboard_items[f"{kind}.{prefix}_solis_{lower}_{name}"]["state"] for kind, name in (("sensor", "slot_charge_power_max"), ("sensor", "slot_discharge_power_max"), ("sensor", "battery_rate_max"), ("number", "max_charge_power"))}

    await api.publish_entities()
    assert published() == {"slot_charge_power_max": 3600, "slot_discharge_power_max": 3600, "battery_rate_max": 3600, "max_charge_power": 4800}, f"before a probe the 75A rated cap should apply, got {published()}"

    api.slot_current_probed[sn] = {"charge": 60.0, "discharge": 60.0, "probed_at": "2026-09-29T20:00:00+00:00"}
    await api.publish_entities()
    assert published() == {"slot_charge_power_max": 2880, "slot_discharge_power_max": 2880, "battery_rate_max": 2880, "max_charge_power": 4800}, f"after the probe 60A should apply, got {published()}"
    slider = api.dashboard_items[f"number.{prefix}_solis_{lower}_discharge_slot1_power"]["attributes"]["max"]
    assert slider == 2880, f"the slot power slider should stop at what the slot accepts, got {slider}"

    # A measured ceiling above the rated estimate is what gets planned with
    api.slot_current_probed[sn] = {"charge": 100.0, "discharge": 90.0, "probed_at": "2026-09-29T20:00:00+00:00"}
    await api.publish_entities()
    assert published() == {"slot_charge_power_max": 4800, "slot_discharge_power_max": 4320, "battery_rate_max": 4800, "max_charge_power": 4800}, f"a probed ceiling above the rated 75A should be used, got {published()}"
    print("PASSED: published slot power limits follow the slot current cap")
    return False


async def test_slot_probe_pending_while_read_only():
    """Read-only holds the probe back - no writes at all - and it runs on the first cycle once writes are allowed again."""
    print("\n=== Test: slot probe pending while read-only ===")
    api, sn = _probe_api(storage=_FakeStorage())
    inverter = _ProbeInverter(api, ceiling=60)
    api.dashboard_items["switch.predbat_set_read_only"] = {"state": "on", "attributes": {}}
    for _ in range(3):
        await api.ensure_slot_current_probed(sn)
    assert inverter.requests == 0, f"nothing may be read or written while read-only, made {inverter.requests} requests"
    assert sum("pending until read-only is turned off" in m for m in api.log_messages) == 1, "the pending probe should be logged once"
    api.dashboard_items["switch.predbat_set_read_only"]["state"] = "off"
    await api.ensure_slot_current_probed(sn)
    assert api.slot_current_probed[sn]["charge"] == 60.0, f"the probe should run as soon as read-only is off, got {api.slot_current_probed.get(sn)}"
    print("PASSED: slot probe pending while read-only")
    return False


async def test_slot_probe_backs_off_after_failures():
    """A probe that learns nothing waits an hour, then doubles the wait each time, up to a day - never every hour for good."""
    print("\n=== Test: slot probe backs off after failures ===")
    now = datetime(2026, 9, 29, 20, 0, 0, tzinfo=UTC)
    api, sn = _probe_api(storage=_FakeStorage())
    api._test_now_utc_exact = now
    inverter = _ProbeInverter(api, write_error=True)
    await api.ensure_slot_current_probed(sn)
    assert api.slot_probe_retry_at[sn] == now + timedelta(hours=1), f"the first failure should wait an hour, got {api.slot_probe_retry_at.get(sn)}"
    before = inverter.requests
    api._test_now_utc_exact = now + timedelta(minutes=59)
    await api.ensure_slot_current_probed(sn)
    assert inverter.requests == before, "nothing may be tried before the retry time"
    waits = []
    for _ in range(7):
        api._test_now_utc_exact = api.slot_probe_retry_at[sn]
        await api.ensure_slot_current_probed(sn)
        waits.append((api.slot_probe_retry_at[sn] - api._test_now_utc_exact).total_seconds() / 3600)
    assert waits == [2, 4, 8, 16, 24, 24, 24], f"the wait should double up to a day, got {waits}"

    # A success clears the backoff
    inverter.write_error = False
    api._test_now_utc_exact = api.slot_probe_retry_at[sn]
    await api.ensure_slot_current_probed(sn)
    assert api.slot_current_probed[sn]["charge"] == 60.0 and sn not in api.slot_probe_retry_at and sn not in api.slot_probe_failures, "a success should clear the backoff"
    print("PASSED: slot probe backs off after failures")
    return False


async def test_slot_probe_second_settle_for_a_slow_relay():
    """A write that lands after the first settle is kept, not saved as a refusal; one that never lands is refused."""
    print("\n=== Test: slot probe gives a slow relay a second settle ===")
    api, sn = _probe_api(storage=_FakeStorage())
    # Each accepted write shows up only on the third read after it - after the first settle, before the second
    inverter = _ProbeInverter(api, ceiling=60, lag_reads=2)
    await api.ensure_slot_current_probed(sn)
    assert api.slot_current_probed[sn]["discharge"] == 60.0, f"a late-landing write must not lower the ceiling, got {api.slot_current_probed.get(sn)}"
    assert any("kept, after a second settle" in m for m in api.log_messages), "the late landing should be logged"
    # Landing any later than that is a refusal, so the probe still finishes (the slot holds 0A, so no
    # value it already holds is reached on the way down)
    api, sn = _probe_api(storage=_FakeStorage())
    _ProbeInverter(api, ceiling=100, lag_reads=5, held="0")
    await api.ensure_slot_current_probed(sn)
    assert sn not in api.slot_current_probed, f"a write landing after both settles cannot be told from a refusal of everything, got {api.slot_current_probed.get(sn)}"
    print("PASSED: slot probe gives a slow relay a second settle")
    return False


async def test_slot_probe_load_is_robust():
    """A storage error is retried and holds the probe back; a malformed file or entry is ignored without raising."""
    print("\n=== Test: slot probe load is robust ===")

    class _FailingOnceStorage(_FakeStorage):
        """Raises on the first load, as a transient storage error does."""

        def __init__(self, contents=None):
            super().__init__(contents)
            self.loads = 0

        async def load(self, module, filename):
            """Fail the first time."""
            self.loads += 1
            if self.loads == 1:
                raise OSError("storage unavailable")
            return await super().load(module, filename)

    saved = {"SN0PROBE": {"charge": 60, "discharge": 60, "probed_at": datetime.now(UTC).isoformat()}}
    storage = _FailingOnceStorage({("solis", "slot_current_limits"): saved})
    api, sn = _probe_api(storage=storage, loaded=False)
    inverter = _ProbeInverter(api, ceiling=60)
    await api.load_slot_current_probes()
    assert not api.slot_current_probes_loaded, "a failed load must not count as loaded"
    await api.ensure_slot_current_probed(sn)
    assert inverter.requests == 0, "nothing may be probed until the saved ceilings have loaded"
    await api.load_slot_current_probes()
    assert api.slot_current_probes_loaded and api.slot_current_probed[sn]["charge"] == 60.0, f"the retried load should succeed, got {api.slot_current_probed}"

    for label, data in (("a list", [1, 2]), ("an entry that is a string", {"SN0PROBE": "junk"})):
        api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): data}), loaded=False)
        await api.load_slot_current_probes()
        assert api.slot_current_probes_loaded and sn not in api.slot_current_probed, f"{label}: should be ignored without raising, got {api.slot_current_probed}"
    print("PASSED: slot probe load is robust")
    return False


def test_slot_current_limits_unreadable_values():
    """An unreadable register is treated as not read, so publishing never raises on it."""
    print("\n=== Test: slot current limits with unreadable values ===")
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "junk", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: ""}, {SOLIS_CID_DISCHARGE_CURRENT[0]: {"sysCommand": {"max": "n/a"}}, SOLIS_CID_CHARGE_CURRENT[0]: {"sysCommand": "text"}})
    limits = api.slot_current_limits(sn)
    assert limits["charge_register"] is None and limits["discharge_register"] is None, f"unreadable registers should read as not read, got {limits}"
    assert api.slot_power_limits(sn) == {"charge": None, "discharge": None}, "with nothing readable there is no slot power limit to publish"
    print("PASSED: slot current limits with unreadable values")
    return False


def test_slot_current_limits_hv_voltage_logged_once():
    """On an HV pack the conversion voltage is the live reading; the limits line must not be logged again just because it moved."""
    print("\n=== Test: slot current limits line not re-logged for a moving HV voltage ===")
    api, sn = _limits_api({SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "25", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "25"}, power=8.0)
    api.inverter_details[sn].pop("batteryAcvSet")
    for live in (402.3, 402.7, 401.9):
        api.inverter_details[sn]["batteryVoltage"] = live
        api.log_slot_current_limits(sn, api.slot_current_limits(sn))
    assert sum("Slot current limits for" in m for m in api.log_messages) == 1, "a moving live voltage should not re-log unchanged limits"
    print("PASSED: slot current limits line not re-logged for a moving HV voltage")
    return False


async def test_run_probes_after_control_and_publish():
    """run() probes last in the cycle, so a first probe never delays the control writes or the publish."""
    print("\n=== Test: run probes after control and publish ===")
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)
    order = []

    async def mock_get_inverter_list():
        """Discover the one inverter."""
        return [{"sn": sn}]

    async def record_write(inverter_sn):
        """Record the control write."""
        order.append("write")
        return True

    async def record_publish():
        """Record the publish."""
        order.append("publish")

    async def record_probe(inverter_sn):
        """Record the probe."""
        order.append("probe")

    api.get_inverter_list = mock_get_inverter_list
    api.write_time_windows_if_changed = record_write
    api.publish_entities = record_publish
    api.ensure_slot_current_probed = record_probe
    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
    assert order == ["write", "publish", "probe"], f"the probe should come after the write and the publish, got {order}"
    print("PASSED: run probes after control and publish")
    return False


class _ProbeInverter:
    """A simulated inverter for the slot current probe: it keeps a current up to its ceiling and leaves the old value on refusal.

    offline_after makes every request after that many fail as an offline datalogger does; write_error
    makes the control endpoint report an error instead.
    """

    def __init__(self, api, ceiling=60, offline_after=None, write_error=False, held="50", lag_reads=0):
        from solis import SolisAPIError

        self.error_class = SolisAPIError
        self.lag_reads = lag_reads  # Reads after an accepted write that still return the old value, as a slow relay does
        self.lagging = {}  # {cid: [reads left, value landing]}
        self.registers = {cid: held for cid in SOLIS_CID_CHARGE_CURRENT + SOLIS_CID_DISCHARGE_CURRENT}
        self.registers[SOLIS_CID_DISCHARGE_CURRENT[0]] = "0"
        self.ceiling = ceiling
        self.offline_after = offline_after
        self.write_error = write_error
        self.requests = 0
        self.writes = []
        api.read_cid = self.read_cid
        api.write_cid = self.write_cid

    def _offline(self):
        """Count a request and say whether it goes unanswered."""
        self.requests += 1
        return self.offline_after is not None and self.requests > self.offline_after

    async def read_cid(self, inverter_sn, cid):
        """Read a simulated register."""
        if self._offline():
            raise self.error_class("Datalogger offline or disconnected", response_code="B0115")
        if cid in self.lagging:
            if self.lagging[cid][0] > 0:
                self.lagging[cid][0] -= 1
            else:
                self.registers[cid] = self.lagging.pop(cid)[1]
        return self.registers.get(cid), {}

    async def write_cid(self, inverter_sn, cid, value, old_value=None, field_description=None):
        """Write a simulated register, keeping only a current at or below the ceiling."""
        if self._offline() or self.write_error:
            return False
        self.writes.append((cid, value))
        if float(value) <= self.ceiling:
            if self.lag_reads:
                self.lagging[cid] = [self.lag_reads, value]
            else:
                self.registers[cid] = value
        return True


def _probe_api(storage=None, control_enable=True, v2=True, slot6_enabled=False, loaded=True):
    """A MockSolisAPI for one 3.6kW V2 battery inverter (48V pack) reading 100A limits, with slot 1 discharging and slots 2-6 disabled.

    loaded marks the saved ceilings as already loaded, which the probe waits for; pass False to test the load itself.
    """
    api = MockSolisAPI()
    api.slot_current_probes_loaded = loaded
    if storage is not None:
        # ComponentBase.storage reads through base.components, which MockBase does not have
        api.__class__ = type("MockSolisAPIWithStorage", (MockSolisAPI,), {"storage": property(lambda self: storage)})
    sn = "SN0PROBE"
    api.inverter_sn = [sn]
    api.control_enable = control_enable
    api._test_v2_mode = v2
    api.inverter_details[sn] = {"power": 3.6, "powerStr": "kW", "batteryAcvSet": 53.2, "batteryType": "PYLON_LV"}
    api.cached_values[sn] = {SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "100", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "100"}
    windows = {slot: {"charge_enable": 0, "discharge_enable": 0, "charge_current": 50.0, "discharge_current": 50.0} for slot in range(1, 7)}
    windows[1]["discharge_enable"] = 1
    windows[6]["charge_enable"] = 1 if slot6_enabled else 0
    api.charge_discharge_time_windows[sn] = windows
    return api, sn


async def test_slot_probe_finds_exact_ceiling():
    """Issue #5187: the probe writes the expected maximum, steps down 5A until kept, then up 1A to the exact ceiling, and restores the slot."""
    print("\n=== Test: slot probe finds the exact ceiling ===")
    storage = _FakeStorage()
    api, sn = _probe_api(storage=storage)
    inverter = _ProbeInverter(api, ceiling=60)

    await api.ensure_slot_current_probed(sn)

    probed = dict(api.slot_current_probed.get(sn, {}))
    probed_at = probed.pop("probed_at", None)
    upper = {"charge": 100.0, "discharge": 100.0}
    assert probed == {"charge": 60.0, "discharge": 60.0, "upper": upper} and probed_at, f"expected 60A both ways, probed against the 100A battery limits, with a probe time, got {api.slot_current_probed.get(sn)}"
    discharge_cid = SOLIS_CID_DISCHARGE_CURRENT[5]
    discharge_writes = [value for cid, value in inverter.writes if cid == discharge_cid]
    assert discharge_writes == ["100", "95", "90", "85", "80", "75", "70", "65", "60", "61", "60.5", "50"], f"expected 100 (the battery limit), down 5 to 60, up to 61, a half amp at 60.5, then restore 50; got {discharge_writes}"
    assert {cid for cid, _ in inverter.writes} == {SOLIS_CID_CHARGE_CURRENT[5], discharge_cid}, f"only disabled slot 6 may be written, got {inverter.writes}"
    assert inverter.registers[discharge_cid] == "50" and inverter.registers[SOLIS_CID_CHARGE_CURRENT[5]] == "50", "slot 6 must be restored in both directions"
    assert storage.contents.get(("solis", "slot_current_limits")) == {sn: {"charge": 60.0, "discharge": 60.0, "probed_at": probed_at, "upper": upper}}, f"the ceiling should be saved, got {storage.contents}"

    # The learned ceiling now caps every slot write, and the limits line says where it came from
    limits = api.slot_current_limits(sn)
    assert (limits["charge"], limits["discharge"]) == (60.0, 60.0), f"slot writes should be capped at 60A, got {limits}"
    text = api.describe_slot_current_limits(sn, limits)
    assert "charge 60.0A from the probed ceiling (register 100A, probed max 60.0A)" in text, f"the limits line should say the probed ceiling set the cap: {text}"
    assert "from the rated current" not in text and "not used once probed" in text, f"the rated 75A must not read as the cap once probed: {text}"
    assert any("probe discharge slot 6 current 61A on SN0PROBE: refused, still 60" in m for m in api.log_messages), "each refusal should be logged with the value kept"
    assert any("probe discharge slot 6 current 60A on SN0PROBE: kept" in m for m in api.log_messages), "each accepted value should be logged"
    print("PASSED: slot probe finds the exact ceiling")
    return False


async def test_slot_probe_expected_maximum_accepted():
    """When the inverter keeps its battery limit, that is the ceiling - and it replaces a lower rated estimate.

    An 8kW hybrid reading 180A is rated for only 156A at 51.2V, yet takes 180A (charging from PV
    above the AC rating); the rated estimate must not hold it below what was measured. One write
    each way plus the restore.
    """
    print("\n=== Test: slot probe keeps an accepted battery limit ===")
    api, sn = _probe_api(storage=_FakeStorage())
    inverter = _ProbeInverter(api, ceiling=100)
    assert api.slot_current_limits(sn)["discharge"] == 75.0, "before probing, the 75A rated estimate should apply"
    await api.ensure_slot_current_probed(sn)
    assert (api.slot_current_probed[sn]["charge"], api.slot_current_probed[sn]["discharge"]) == (100.0, 100.0), f"expected the 100A battery limit to be kept, got {api.slot_current_probed.get(sn)}"
    assert len(inverter.writes) == 4, f"expected one probe write and one restore per direction, got {inverter.writes}"
    limits = api.slot_current_limits(sn)
    assert (limits["charge"], limits["discharge"]) == (100.0, 100.0) and not limits["rated_capped"], f"a measured ceiling above the rated estimate should replace it, got {limits}"
    print("PASSED: slot probe keeps an accepted battery limit")
    return False


async def test_slot_probe_finds_half_amp_ceiling():
    """A ceiling on a half amp (62.5A) is found exactly: after 63A is refused, 62.5A is tried."""
    print("\n=== Test: slot probe finds a half-amp ceiling ===")
    api, sn = _probe_api(storage=_FakeStorage())
    inverter = _ProbeInverter(api, ceiling=62.5)
    await api.ensure_slot_current_probed(sn)
    assert (api.slot_current_probed[sn]["charge"], api.slot_current_probed[sn]["discharge"]) == (62.5, 62.5), f"expected 62.5A both ways, got {api.slot_current_probed.get(sn)}"
    charge_writes = [value for cid, value in inverter.writes if cid == SOLIS_CID_CHARGE_CURRENT[5]]
    assert charge_writes[-4:] == ["62", "63", "62.5", "50"], f"expected 62 kept, 63 refused, 62.5 kept, then restore; got {charge_writes}"
    print("PASSED: slot probe finds a half-amp ceiling")
    return False


async def test_slot_probe_offline_learns_nothing():
    """An inverter that stops answering must not be read as one that refuses every current - nothing is learned or saved."""
    print("\n=== Test: slot probe learns nothing from an offline inverter ===")
    for label, kwargs in (("offline from the start", {"offline_after": 0}), ("offline mid-probe", {"offline_after": 6}), ("control endpoint erroring", {"write_error": True})):
        storage = _FakeStorage()
        api, sn = _probe_api(storage=storage)
        inverter = _ProbeInverter(api, ceiling=60, **kwargs)
        await api.ensure_slot_current_probed(sn)
        assert sn not in api.slot_current_probed, f"{label}: nothing should be learned, got {api.slot_current_probed}"
        assert not storage.contents, f"{label}: nothing should be saved, got {storage.contents}"
        assert any("abandoned" in m for m in api.log_messages), f"{label}: the abandoned probe should be logged"
        limits = api.slot_current_limits(sn)
        assert limits["discharge"] == 75.0, f"{label}: the cap must stay at the rated 75A, not fall to a minimum, got {limits}"
        if label == "offline mid-probe":
            assert inverter.registers[SOLIS_CID_CHARGE_CURRENT[5]] == "50", "a probe that gets no answer must not leave slot 6 changed where it could restore it"
    print("PASSED: slot probe learns nothing from an offline inverter")
    return False


async def test_slot_probe_refusing_everything_learns_nothing():
    """Refusing every current down to the floor is not a ceiling, so nothing is learned."""
    print("\n=== Test: slot probe gives up when everything is refused ===")
    storage = _FakeStorage()
    api, sn = _probe_api(storage=storage)
    # The slots hold 0A: a current the inverter already holds counts as accepted without a write
    inverter = _ProbeInverter(api, ceiling=0, held="0")
    await api.ensure_slot_current_probed(sn)
    assert sn not in api.slot_current_probed and not storage.contents, f"nothing should be learned, got {api.slot_current_probed}"
    tried = [float(value) for cid, value in inverter.writes if cid == SOLIS_CID_CHARGE_CURRENT[5]]
    assert min(tried[:-1]) >= 10, f"the probe should stop at the 10A floor, tried {tried}"
    print("PASSED: slot probe gives up when everything is refused")
    return False


async def test_slot_probe_reloaded_not_repeated():
    """A saved ceiling is loaded and used; it is only probed again once a day old, and a failed re-check keeps it."""
    print("\n=== Test: slot probe result reloaded from storage ===")
    now = datetime(2026, 9, 29, 20, 0, 0, tzinfo=UTC)
    recent = {"SN0PROBE": {"charge": 60, "discharge": 58, "probed_at": (now - timedelta(hours=23)).isoformat()}}
    api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): recent}), loaded=False)
    api._test_now_utc_exact = now
    inverter = _ProbeInverter(api, ceiling=60)
    await api.load_slot_current_probes()
    await api.ensure_slot_current_probed(sn)
    assert inverter.requests == 0, f"a ceiling under a day old must not be probed again, made {inverter.requests} requests"
    limits = api.slot_current_limits(sn)
    assert (limits["charge"], limits["discharge"]) == (60.0, 58.0), f"the saved ceilings should cap the slots, got {limits}"

    # A day old with the ceiling unchanged: the re-check starts at the known ceiling, so it costs three writes and the restore
    unchanged = {"SN0PROBE": {"charge": 60, "discharge": 60, "probed_at": (now - timedelta(hours=25)).isoformat()}}
    api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): unchanged}), loaded=False)
    api._test_now_utc_exact = now
    inverter = _ProbeInverter(api, ceiling=60)
    await api.load_slot_current_probes()
    await api.ensure_slot_current_probed(sn)
    discharge_writes = [value for cid, value in inverter.writes if cid == SOLIS_CID_DISCHARGE_CURRENT[5]]
    assert discharge_writes == ["60", "61", "60.5", "50"], f"an unchanged re-check should write the ceiling, one above, a half above, then restore; got {discharge_writes}"
    assert api.slot_current_probed[sn]["probed_at"] == now.isoformat(), "the re-check should refresh the probe time"

    # A day old: checked again, and the fresh result replaces it
    stale = {"SN0PROBE": {"charge": 60, "discharge": 58, "probed_at": (now - timedelta(hours=25)).isoformat()}}
    storage = _FakeStorage({("solis", "slot_current_limits"): stale})
    api, sn = _probe_api(storage=storage, loaded=False)
    api._test_now_utc_exact = now
    inverter = _ProbeInverter(api, ceiling=62)
    await api.load_slot_current_probes()
    await api.ensure_slot_current_probed(sn)
    assert inverter.requests > 0, "a ceiling a day old should be probed again"
    assert api.slot_current_probed[sn]["discharge"] == 62.0 and api.slot_current_probed[sn]["probed_at"] == now.isoformat(), f"the re-check should replace it, got {api.slot_current_probed[sn]}"
    assert storage.contents[("solis", "slot_current_limits")][sn]["discharge"] == 62.0, "the re-check should be saved"

    # A re-check that gets no answer keeps the ceiling already known
    storage = _FakeStorage({("solis", "slot_current_limits"): stale})
    api, sn = _probe_api(storage=storage, loaded=False)
    api._test_now_utc_exact = now
    _ProbeInverter(api, offline_after=0)
    await api.load_slot_current_probes()
    await api.ensure_slot_current_probed(sn)
    assert (api.slot_current_probed[sn]["charge"], api.slot_current_probed[sn]["discharge"]) == (60.0, 58.0), f"a failed re-check must keep the known ceiling, got {api.slot_current_probed[sn]}"
    assert storage.contents[("solis", "slot_current_limits")] == stale, "a failed re-check must not change what is saved"
    assert any("keeping charge 60.0A, discharge 58.0A" in m for m in api.log_messages), "keeping the known ceiling should be logged"

    # No probe time at all counts as due
    api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): {"SN0PROBE": {"charge": 60, "discharge": 58}}}), loaded=False)
    await api.load_slot_current_probes()
    assert api.slot_probe_due(sn), "a saved ceiling with no probe time should be due for a check"

    # An unreadable saved entry is ignored rather than trusted
    api, sn = _probe_api(storage=_FakeStorage({("solis", "slot_current_limits"): {"SN0PROBE": {"charge": "junk"}}}), loaded=False)
    await api.load_slot_current_probes()
    assert sn not in api.slot_current_probed, f"an unreadable saved ceiling should be ignored, got {api.slot_current_probed}"
    print("PASSED: slot probe result reloaded from storage")
    return False


async def test_slot_probe_skips():
    """No probe without control, on V1 firmware, before the limit registers are read, or with no disabled slot to use."""
    print("\n=== Test: slot probe skip conditions ===")
    for label, kwargs in (("control disabled", {"control_enable": False}), ("V1 firmware", {"v2": False})):
        api, sn = _probe_api(**kwargs)
        inverter = _ProbeInverter(api)
        await api.ensure_slot_current_probed(sn)
        assert inverter.requests == 0 and sn not in api.slot_current_probed, f"{label}: no probe expected"

    api, sn = _probe_api()
    api.cached_values[sn].pop(SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT)
    inverter = _ProbeInverter(api)
    await api.ensure_slot_current_probed(sn)
    assert inverter.requests == 0, "the probe must wait for the limit registers to be read"

    api, sn = _probe_api()
    for slot in range(2, 7):
        api.charge_discharge_time_windows[sn][slot]["discharge_enable"] = 1
    inverter = _ProbeInverter(api)
    for _ in range(2):
        await api.ensure_slot_current_probed(sn)
    assert inverter.requests == 0, "with no disabled slot nothing may be written"
    assert sum("No disabled slot" in m for m in api.log_messages) == 1, "the missing slot should be logged once"

    # A slot with only one direction disabled is not used; the next one down is
    api, sn = _probe_api(slot6_enabled=True)
    assert api.find_probe_slot(sn) == 5, f"slot 6 has charge enabled, so slot 5 should be chosen, got {api.find_probe_slot(sn)}"
    print("PASSED: slot probe skip conditions")
    return False


async def test_automatic_config():
    """Test automatic_config method configures Predbat correctly"""
    print("Testing automatic_config...")

    # Create API with multiple inverters
    api = MockSolisAPI(prefix="predbat")
    api.inverter_sn = ["ABC123", "DEF456"]
    api.inverter_details = {
        "ABC123": {"batteryHealthSoh": 95},
        "DEF456": {"batteryHealthSoh": 88},
    }

    # Run automatic_config
    set_arg_calls = _run_legacy(api)

    # Verify inverter_type configured correctly
    assert "inverter_type" in set_arg_calls, "inverter_type not configured"
    assert set_arg_calls["inverter_type"] == ["SolisCloud", "SolisCloud"], f"Expected ['SolisCloud', 'SolisCloud'], got {set_arg_calls['inverter_type']}"

    # Verify num_inverters
    assert "num_inverters" in set_arg_calls, "num_inverters not configured"
    assert set_arg_calls["num_inverters"] == 2, f"Expected 2 inverters, got {set_arg_calls['num_inverters']}"

    # Verify SOC entities use lowercase serial numbers
    assert "soc_percent" in set_arg_calls, "soc_percent not configured"
    expected_soc = ["sensor.predbat_solis_abc123_battery_soc", "sensor.predbat_solis_def456_battery_soc"]
    assert set_arg_calls["soc_percent"] == expected_soc, f"Expected {expected_soc}, got {set_arg_calls['soc_percent']}"

    # Verify battery_power configured correctly
    assert "battery_power" in set_arg_calls, "battery_power not configured"
    expected_battery_power = ["sensor.predbat_solis_abc123_battery_power", "sensor.predbat_solis_def456_battery_power"]
    assert set_arg_calls["battery_power"] == expected_battery_power, f"Expected {expected_battery_power}, got {set_arg_calls['battery_power']}"

    # Verify battery_power_invert set to True for all inverters
    assert "battery_power_invert" in set_arg_calls, "battery_power_invert not configured"
    assert set_arg_calls["battery_power_invert"] == ["True", "True"], f"Expected ['True', 'True'], got {set_arg_calls['battery_power_invert']}"

    # Verify charge controls point to slot1
    assert "charge_start_time" in set_arg_calls, "charge_start_time not configured"
    expected_charge_start = ["select.predbat_solis_abc123_charge_slot1_start_time", "select.predbat_solis_def456_charge_slot1_start_time"]
    assert set_arg_calls["charge_start_time"] == expected_charge_start, f"Expected {expected_charge_start}, got {set_arg_calls['charge_start_time']}"

    assert "charge_limit" in set_arg_calls, "charge_limit not configured"
    expected_charge_limit = ["number.predbat_solis_abc123_charge_slot1_soc", "number.predbat_solis_def456_charge_slot1_soc"]
    assert set_arg_calls["charge_limit"] == expected_charge_limit, f"Expected {expected_charge_limit}, got {set_arg_calls['charge_limit']}"

    # Verify discharge controls point to slot1
    assert "discharge_start_time" in set_arg_calls, "discharge_start_time not configured"
    expected_discharge_start = ["select.predbat_solis_abc123_discharge_slot1_start_time", "select.predbat_solis_def456_discharge_slot1_start_time"]
    assert set_arg_calls["discharge_start_time"] == expected_discharge_start, f"Expected {expected_discharge_start}, got {set_arg_calls['discharge_start_time']}"

    # Verify grid, load, and PV power entities
    assert "grid_power" in set_arg_calls, "grid_power not configured"
    assert "load_power" in set_arg_calls, "load_power not configured"
    assert "pv_power" in set_arg_calls, "pv_power not configured"

    # Verify energy entities configured
    assert "load_today" in set_arg_calls, "load_today not configured"
    assert "import_today" in set_arg_calls, "import_today not configured"
    assert "export_today" in set_arg_calls, "export_today not configured"
    assert "pv_today" in set_arg_calls, "pv_today not configured"

    # Verify the reserve is the Battery Reserve SOC Predbat writes, and the minimum the over-discharge SOC it reads
    assert "reserve" in set_arg_calls, "reserve not configured"
    expected_reserve = ["number.predbat_solis_abc123_reserve_soc", "number.predbat_solis_def456_reserve_soc"]
    assert set_arg_calls["reserve"] == expected_reserve, f"Expected {expected_reserve}, got {set_arg_calls['reserve']}"
    assert "battery_min_soc" in set_arg_calls, "battery_min_soc not configured"
    expected_min_soc = ["number.predbat_solis_abc123_over_discharge_soc", "number.predbat_solis_def456_over_discharge_soc"]
    assert set_arg_calls["battery_min_soc"] == expected_min_soc, f"Expected {expected_min_soc}, got {set_arg_calls['battery_min_soc']}"

    # Verify rate controls configured - battery_rate_max is the larger of the two limits and each
    # direction gets its own limit, as the battery can discharge faster than it charges (GH#4940)
    expected_rate_max = ["sensor.predbat_solis_abc123_battery_rate_max", "sensor.predbat_solis_def456_battery_rate_max"]
    assert set_arg_calls.get("battery_rate_max") == expected_rate_max, f"Expected {expected_rate_max}, got {set_arg_calls.get('battery_rate_max')}"
    expected_limit_charge = ["sensor.predbat_solis_abc123_slot_charge_power_max", "sensor.predbat_solis_def456_slot_charge_power_max"]
    assert set_arg_calls.get("inverter_limit_charge") == expected_limit_charge, f"Expected {expected_limit_charge}, got {set_arg_calls.get('inverter_limit_charge')}"
    expected_limit_discharge = ["sensor.predbat_solis_abc123_slot_discharge_power_max", "sensor.predbat_solis_def456_slot_discharge_power_max"]
    assert set_arg_calls.get("inverter_limit_discharge") == expected_limit_discharge, f"Expected {expected_limit_discharge}, got {set_arg_calls.get('inverter_limit_discharge')}"
    assert "inverter_limit" in set_arg_calls, "inverter_limit not configured"
    assert "export_limit" in set_arg_calls, "export_limit not configured"

    print("PASSED: automatic_config configures all entities correctly")

    # Test with single inverter
    api2 = MockSolisAPI(prefix="test_prefix")
    api2.inverter_sn = ["SINGLE123"]
    api2.inverter_details = {"SINGLE123": {"batteryHealthSoh": 90}}

    set_arg_calls2 = _run_legacy(api2)

    # Verify single inverter config
    assert set_arg_calls2["num_inverters"] == 1, f"Expected 1 inverter, got {set_arg_calls2['num_inverters']}"
    assert set_arg_calls2["soc_percent"] == ["sensor.test_prefix_solis_single123_battery_soc"], f"Unexpected soc_percent: {set_arg_calls2['soc_percent']}"

    print("PASSED: automatic_config works with single inverter and custom prefix")

    # Test with empty inverter list
    api3 = MockSolisAPI()
    api3.inverter_sn = []

    set_arg_calls3 = _run_legacy(api3)

    # Nothing to configure
    assert set_arg_calls3 == {}, "Should not configure entities when no inverters present"

    print("PASSED: automatic_config handles empty inverter list")

    # Test with inverters that have no batteries (batteryHealthSoh absent)
    api4 = MockSolisAPI()
    api4.inverter_sn = ["GOOD123"]
    # inverter_details exists but has no batteryHealthSoh entry
    api4.inverter_details = {"GOOD123": {"someOtherField": "value"}}

    set_arg_calls4 = _run_legacy(api4)

    # Nothing to configure
    assert set_arg_calls4 == {}, "Should not configure entities when no inverters have batteries"

    print("PASSED: automatic_config skips inverters without batteries")

    # Test with a battery reporting batteryHealthSoh: 0 - a documented, valid Solis Cloud API
    # response (issue #4494), not the same as the field being absent. The inverter must still be
    # configured (not treated as having no battery), otherwise automatic_config aborts entirely
    # and load_today/charge_start_time etc. are never set.
    api5 = MockSolisAPI()
    api5.inverter_sn = ["SN0SOH999"]
    api5.inverter_details = {"SN0SOH999": {"batteryHealthSoh": 0}}

    set_arg_calls5 = _run_legacy(api5)

    assert set_arg_calls5.get("num_inverters") == 1, f"Expected 1 inverter configured despite batteryHealthSoh 0, got {set_arg_calls5.get('num_inverters')}"
    assert "load_today" in set_arg_calls5, "load_today should still be configured when batteryHealthSoh is 0"

    print("PASSED: automatic_config still configures an inverter with batteryHealthSoh 0")

    return False


async def test_get_nominal_voltage_and_capacity_voltage():
    """
    Test get_nominal_voltage() and get_capacity_voltage() (issue #4493): power/current
    conversions must scale with the real pack voltage rather than the old hard-coded 48V, and
    survive the live reading becoming unavailable. get_capacity_voltage() reports only the
    configured nominal pack voltage, so that callers can tell a configured value from an
    inferred one; it never guesses at one.
    """
    print("\n=== Test: get_nominal_voltage and get_capacity_voltage ===")

    api = MockSolisAPI()
    sn = "TEST_SN"
    api.inverter_sn = [sn]

    # No details yet - falls back to the 48.0V default
    assert api.get_nominal_voltage(sn) == 48.0, "Should fall back to 48.0V default with no data"
    assert api.get_capacity_voltage(sn) is None, "Should return None when solis_nominal_voltage isn't configured"

    # An HV batteryVoltage reported - used for conversions, as it has been since issue #4493
    api.inverter_details[sn] = {"batteryVoltage": 533.0}
    assert api.get_nominal_voltage(sn) == 533.0, "Should use the reported battery voltage on an HV pack"

    # Reading becomes unavailable (e.g. API outage) - retains the last known value, not 48.0
    api.inverter_details[sn] = {"batteryVoltage": None}
    assert api.get_nominal_voltage(sn) == 533.0, "Should retain the last known voltage when unavailable"

    # solis_nominal_voltage configured - capacity uses it, and so does everything else
    api.nominal_pack_voltage = 512.0
    assert api.get_capacity_voltage(sn) == 512.0, "Should use the configured nominal pack voltage for capacity"
    assert api.get_nominal_voltage(sn) == 512.0, "A configured nominal pack voltage should also win for conversions"

    print("PASSED: get_nominal_voltage and get_capacity_voltage behave correctly")
    return False


async def test_publish_entities_capacity_voltage_reliability():
    """
    Test battery_capacity behaviour with and without solis_nominal_voltage configured (issue
    #4493). The sensor is always published - dropping it outright for every existing install
    that hasn't set the new option was judged too disruptive - but without a configured nominal
    pack voltage it falls back to the conversion voltage get_nominal_voltage() picked (issue #5090)
    and is flagged
    unreliable (a warning is logged, and the "reliable"/"voltage_source" attributes say so),
    since a measured voltage is only within a few percent of the true nominal figure.
    parallel_battery_count is applied either way.
    """
    print("\n=== Test: publish_entities battery_capacity voltage reliability ===")
    from solis import SOLIS_CID_BATTERY_CAPACITY

    api = MockSolisAPI()
    sn = "SN0CAP999"
    api.inverter_sn = [sn]
    api.inverter_details[sn] = {"batteryVoltage": 533.0}
    api.cached_values[sn] = {SOLIS_CID_BATTERY_CAPACITY: "100"}

    prefix = api.prefix
    entity_id = f"sensor.{prefix}_solis_{sn.lower()}_battery_capacity"

    # No solis_nominal_voltage configured - still published from the HV pack's live voltage, flagged unreliable
    await api.publish_entities()
    assert entity_id in api.dashboard_items, "battery_capacity should still be published without solis_nominal_voltage configured"
    capacity_item = api.dashboard_items[entity_id]
    expected_kwh_estimated = round(100 * 533.0 / 1000.0, 2)  # 100Ah * 533.0V (HV, live) / 1000 = 53.3 kWh
    assert capacity_item["state"] == expected_kwh_estimated, f"Expected {expected_kwh_estimated}kWh from the measured voltage, got {capacity_item['state']}"
    assert capacity_item["attributes"]["reliable"] is False, "Should be flagged unreliable when using a measured voltage"
    assert "estimated using an inferred pack voltage" in capacity_item["attributes"]["voltage_source"]
    warn_count = sum(1 for msg in api.log_messages if "estimated using an inferred pack voltage" in msg)
    assert warn_count == 1, f"Should warn that the value is an estimate exactly once, got {warn_count}"

    # publish_entities() runs roughly once a minute in production - a second call must not repeat
    # the warning, or it would drown out the log for every install that hasn't configured this
    api.dashboard_items = {}
    await api.publish_entities()
    warn_count = sum(1 for msg in api.log_messages if "estimated using an inferred pack voltage" in msg)
    assert warn_count == 1, f"Warning should not repeat on a second publish_entities() call, got {warn_count}"

    # With solis_nominal_voltage AND 2 parallel batteries configured - both applied, flagged reliable
    api.nominal_pack_voltage = 512.0
    api.parallel_battery_count[sn] = 2
    api.dashboard_items = {}
    await api.publish_entities()
    assert entity_id in api.dashboard_items, "battery_capacity should be published once configured"
    capacity_item = api.dashboard_items[entity_id]
    expected_kwh = round(100 * 2 * 512.0 / 1000.0, 2)  # 100Ah x 2 parallel x 512V / 1000 = 102.4 kWh
    assert capacity_item["state"] == expected_kwh, f"Expected {expected_kwh}kWh, got {capacity_item['state']}"
    assert capacity_item["attributes"]["reliable"] is True, "Should be flagged reliable when solis_nominal_voltage is configured"

    print("PASSED: battery_capacity is always published, flags reliability, and respects parallel_battery_count")
    return False


def test_nominal_voltage_sources_and_stability():
    """
    Test get_nominal_voltage()'s priority order and, above all, that it holds still (issue #5090).

    The inverter stores its limits as currents, so a conversion voltage that tracks the live
    reading republishes a fixed 70A limit as a different wattage every poll. The pack class is
    decided from the BMS-requested charge voltage, which is a setting and does not move; the live
    reading cannot decide it because the two LV classes overlap.
    """
    print("\n=== Test: get_nominal_voltage sources and stability ===")
    sn = "SN0VOLT01"

    # 1. An LV pack with no BMS charge voltage reported at all - the 48V fallback. One sampled
    #    S5-EH1P3.6K-L reports exactly this: batteryChargingVoltage absent, batteryAcvSet 0.0.
    api = MockSolisAPI()
    assert api.get_nominal_voltage(sn) == 48.0, f"Expected the 48V fallback with nothing reported, got {api.get_nominal_voltage(sn)}"
    api.inverter_details[sn] = {"batteryVoltage": 51.3, "batteryAcvSet": 0.0, "batteryList": [{"battSn": "X"}]}
    assert api.get_nominal_voltage(sn) == 48.0, f"Expected the 48V fallback when no charge voltage is reported, got {api.get_nominal_voltage(sn)}"

    # 2. The charge voltage classifies the pack, from either field. The values here are the ones
    #    measured across 14 systems: 53.2V on every 15S pack, 56.5-58.4V on every 16S.
    for charge_voltage, expected in ((53.2, 48.0), (54.9, 48.0), (55.0, 51.2), (56.5, 51.2), (58.4, 51.2)):
        for field, detail in (("batteryAcvSet", {"batteryAcvSet": charge_voltage}), ("batteryChargingVoltage", {"batteryList": [{"batteryChargingVoltage": charge_voltage}]})):
            api = MockSolisAPI()
            api.inverter_details[sn] = dict(detail, batteryVoltage=50.0)
            got = api.get_nominal_voltage(sn)
            assert got == expected, f"A {field} of {charge_voltage}V should give {expected}V nominal, got {got}"

    # 3. The result holds still across the whole live range, which is the point of the exercise.
    #    47.89V-53.24V is what the reporter's 15S pack actually covered over three days, and it
    #    spans both classes' averages - so a live-voltage rule would reclassify mid-range.
    api = MockSolisAPI()
    api.inverter_details[sn] = {"batteryVoltage": 52.1, "batteryAcvSet": 53.2}
    for live in (47.89, 50.0, 53.24, 53.5, 47.1):
        api.inverter_details[sn]["batteryVoltage"] = live
        assert api.get_nominal_voltage(sn) == 48.0, f"Conversion voltage moved to {api.get_nominal_voltage(sn)} when the live value went to {live}V"

    # It is announced when chosen, not on every conversion - this runs for every published entity
    chosen_logs = [msg for msg in api.log_messages if "for amp<->watt conversions" in msg and sn in msg]
    assert len(chosen_logs) == 1, f"Expected exactly one conversion-voltage log line for {sn}, got {len(chosen_logs)}"

    # 4. An HV pack keeps the live measured voltage, as it has since issue #4493. No LV system
    #    sampled exceeded 57.5V live, so above 60V the charge-voltage rule must not apply.
    hv = MockSolisAPI()
    hv.inverter_details[sn] = {"batteryVoltage": 204.8, "batteryAcvSet": 230.0}
    assert hv.get_nominal_voltage(sn) == 204.8, f"An HV pack should keep the live voltage, got {hv.get_nominal_voltage(sn)}"
    hv.inverter_details[sn]["batteryVoltage"] = 0.0
    assert hv.get_nominal_voltage(sn) == 204.8, "A missing reading should fall back to the last known live voltage, as before"

    # 5. A configured solis_nominal_voltage wins outright - the pack stating its own nominal beats
    #    any inference, and it is the only route to a stable value for an HV pack
    configured = MockSolisAPI()
    configured.nominal_pack_voltage = 51.2
    configured.inverter_details[sn] = {"batteryVoltage": 53.24, "batteryAcvSet": 53.2}
    assert configured.get_nominal_voltage(sn) == 51.2, f"Configured solis_nominal_voltage should win, got {configured.get_nominal_voltage(sn)}"

    # 6. An unparseable or zero charge voltage is not a classification
    for bad in (0, 0.0, "", None, "unknown"):
        rejects = MockSolisAPI()
        rejects.inverter_details[sn] = {"batteryVoltage": 51.0, "batteryAcvSet": bad}
        assert rejects.get_nominal_voltage(sn) == 48.0, f"Expected the 48V fallback for batteryAcvSet={bad!r}, got {rejects.get_nominal_voltage(sn)}"

    print("PASSED: get_nominal_voltage classifies the pack from the BMS charge voltage and holds still")
    return False


async def test_rate_setpoints_do_not_drift_with_battery_voltage():
    """
    Test that a rate written in watts reads back unchanged when the pack voltage moves (#5090).

    This is the symptom the reporter saw: with the current limit untouched, max_charge_power and
    max_discharge_power swung 3352W-3726W as the pack moved between 47.89V and 53.24V, dragging
    battery_rate_max (then auto-bound to max_charge_power) and the write tolerance derived from it with
    them, and making Predbat rewrite slot rates it had already written correctly.
    """
    print("\n=== Test: rate setpoints do not drift with battery voltage ===")
    from solis import SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT, SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT, SOLIS_CID_STORAGE_MODE

    api = MockSolisAPI()
    sn = "SN0DRIFT1"
    api.inverter_sn = [sn]
    # A 15S LV pack: batteryAcvSet 53.2V classifies it, batteryVoltage is the reading that moves
    api.inverter_details[sn] = {"inverterName": "Drift Test", "batteryVoltage": 52.1, "batteryAcvSet": 53.2}
    # A constant 70A charge/discharge limit, as held by the inverter
    api.cached_values[sn] = {SOLIS_CID_STORAGE_MODE: "33", SOLIS_CID_BATTERY_MAX_CHARGE_CURRENT: "70", SOLIS_CID_BATTERY_MAX_DISCHARGE_CURRENT: "70"}
    api.max_charge_current[sn] = 70
    api.max_discharge_current[sn] = 70
    api.charge_discharge_time_windows[sn] = {1: {"discharge_current": 0}}

    prefix = api.prefix
    max_charge_entity = f"number.{prefix}_solis_{sn.lower()}_max_charge_power"
    max_discharge_entity = f"number.{prefix}_solis_{sn.lower()}_max_discharge_power"
    rate_max_entity = f"sensor.{prefix}_solis_{sn.lower()}_battery_rate_max"
    slot_entity = f"number.{prefix}_solis_{sn.lower()}_discharge_slot1_power"

    # Predbat writes a discharge rate in watts; the handler converts it to amps and republishes the
    # slots, and run() republishes everything else
    await api.number_event_handler(slot_entity, 3437)
    await api.publish_entities()
    written_amps = api.charge_discharge_time_windows[sn][1]["discharge_current"]
    before = {entity: api.dashboard_items[entity]["state"] for entity in (max_charge_entity, max_discharge_entity, rate_max_entity, slot_entity)}

    # The pack now sags under the export it was just told to do, then recovers past where it began
    for live in (47.89, 53.24):
        api.inverter_details[sn]["batteryVoltage"] = live
        await api.publish_entities()
        for entity, was in before.items():
            now = api.dashboard_items[entity]["state"]
            assert now == was, f"{entity} moved from {was}W to {now}W at {live}V with the current unchanged"

    # battery_rate_max and inverter_limit_charge/_discharge are auto-bound to these entities, so a
    # stable entity is the whole point: 70A on a 15S pack must publish as 70A at its 48V nominal, whatever the pack
    # happens to read at the time - and 3360W is outside the 3352W-3726W the reporter observed
    assert before[max_charge_entity] == int(70 * 48.0), f"Expected 70A at the 15S pack's 48V nominal, got {before[max_charge_entity]}W"

    # ...and the round trip must close, or Predbat rewrites a setpoint that never changed and logs
    # "Trying to write X to discharge_rate didn't complete got Y"
    await api.number_event_handler(slot_entity, api.dashboard_items[slot_entity]["state"])
    assert api.charge_discharge_time_windows[sn][1]["discharge_current"] == written_amps, f"Re-writing the published wattage changed the current from {written_amps}A to {api.charge_discharge_time_windows[sn][1]['discharge_current']}A"

    print("PASSED: published rate wattages and the write round trip are unaffected by pack voltage")
    return False


async def test_publish_entities_export_power_unit_conversion():
    """Test publish_entities converts max export power CID value to watts correctly.

    The Solis API returns CID 499 (max export power) in 100W units at every value - the same units
    number_event_handler() writes - so a read of 480 is 48000W (GH#5385).  A value of 0 is treated
    as 'no limit' and mapped to 99999.
    """
    print("\n=== Test: publish_entities export power unit conversion ===")

    from solis import SOLIS_CID_MAX_EXPORT_POWER, SOLIS_CID_STORAGE_MODE

    def _make_api(export_power_cid_value):
        """Helper: create a minimal MockSolisAPI with a single inverter."""
        api = MockSolisAPI()
        sn = "SN0EXPORT1"  # No underscore, so number_event_handler() can parse it back out of the entity id
        api.inverter_sn = [sn]
        api.inverter_details[sn] = {"inverterName": "Test"}
        api.cached_values[sn] = {
            SOLIS_CID_STORAGE_MODE: "33",
            SOLIS_CID_MAX_EXPORT_POWER: export_power_cid_value,
        }
        api.charge_discharge_time_windows[sn] = {}
        api.max_charge_current[sn] = 50
        api.max_discharge_current[sn] = 50
        return api, sn

    # Case 1: GH#5385 - a register reading of 480 is 48000W, not 480W
    api, sn = _make_api("480")
    await api.publish_entities()
    entity_id = f"number.predbat_solis_{sn.lower()}_max_export_power"
    item = api.dashboard_items[entity_id]
    assert item["state"] == 48000.0, f"Expected 480 * 100 = 48000W, got {item['state']}"

    # Case 2: small value — 100W units, multiplied by 100
    api, sn = _make_api("50")
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 5000.0, f"Expected 50 * 100 = 5000W, got {item['state']}"

    # Case 3: value is "0" — no limit sentinel, should become 99999
    api, sn = _make_api("0")
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 99999, f"Expected 99999 for zero value, got {item['state']}"

    # Case 4: value is None (CID missing from cache) — treated as no limit
    api, sn = _make_api(None)
    # Remove the key entirely so values.get() returns None
    del api.cached_values[sn][SOLIS_CID_MAX_EXPORT_POWER]
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 99999, f"Expected 99999 for missing CID, got {item['state']}"

    # Case 5: value is non-numeric string — treated as no limit
    api, sn = _make_api("invalid")
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 99999, f"Expected 99999 for invalid value, got {item['state']}"

    # Case 6: no threshold — 199 and 200 either side of the old < 200 cut-off both convert
    api, sn = _make_api("199")
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 19900.0, f"Expected 199 * 100 = 19900W, got {item['state']}"
    api, sn = _make_api("200")
    await api.publish_entities()
    item = api.dashboard_items[entity_id]
    assert item["state"] == 20000.0, f"Expected 200 * 100 = 20000W, got {item['state']}"

    # Case 7: round trip — a watt value written through number_event_handler() reads back unchanged
    api, sn = _make_api("0")
    written = {}

    async def mock_read_and_write_cid(inverter_sn, cid, value, field_description=None):
        """Record the written register value in the cache as the inverter would hold it."""
        written["value"] = value
        api.cached_values[inverter_sn][cid] = value
        return True

    api.read_and_write_cid = mock_read_and_write_cid
    await api.number_event_handler(entity_id, 30000)
    assert written["value"] == "300", f"Expected 30000W written as '300', got {written}"
    item = api.dashboard_items[entity_id]
    assert item["state"] == 30000.0, f"Expected 30000W to read back as 30000W, got {item['state']}"

    # Verify unit of measurement on the published entity
    assert item["attributes"]["unit_of_measurement"] == "W", "unit_of_measurement should be W"

    print("PASSED: publish_entities converts max export power CID correctly in all cases")
    return False


async def test_get_solis_mode_enum():
    """Test get_solis_mode_enum decodes register values to correct enums"""
    print("\n=== Test: get_solis_mode_enum ===")

    # Self-Use with grid charging: bits 0,5 = 1 + 32 = 33
    mode, mode_str = get_solis_mode_enum(33)
    assert mode == ENUM_SELF_USE, f"Expected ENUM_SELF_USE, got {mode}"
    assert mode_str == "Self-Use", f"Expected 'Self-Use', got '{mode_str}'"
    print("PASSED: Self-Use (33) decoded correctly")

    # Self-Use without grid charging: bit 0 = 1
    mode, mode_str = get_solis_mode_enum(1)
    assert mode == ENUM_SELF_USE_NO_GRID_CHARGING, f"Expected ENUM_SELF_USE_NO_GRID_CHARGING, got {mode}"
    assert mode_str == "Self-Use - No Timed Charge/Discharge", f"Expected 'Self-Use - No Timed Charge/Discharge', got '{mode_str}'"
    print("PASSED: Self-Use - No Timed Charge/Discharge (1) decoded correctly")

    # Feed-in priority with grid charging: bits 5,6 = 32 + 64 = 96
    mode, mode_str = get_solis_mode_enum(96)
    assert mode == ENUM_FEED_IN_PRIORITY, f"Expected ENUM_FEED_IN_PRIORITY, got {mode}"
    assert mode_str == "Feed-in priority", f"Expected 'Feed-in priority', got '{mode_str}'"
    print("PASSED: Feed-in priority (96) decoded correctly")

    # Feed-in priority without grid charging: bit 6 = 64
    mode, mode_str = get_solis_mode_enum(64)
    assert mode == ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, f"Expected ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, got {mode}"
    print("PASSED: Feed-in priority - No Grid Charging (64) decoded correctly")

    # Other: no relevant bits set (e.g. 0)
    mode, mode_str = get_solis_mode_enum(0)
    assert mode == ENUM_OTHER, f"Expected ENUM_OTHER, got {mode}"
    assert mode_str == "Other", f"Expected 'Other', got '{mode_str}'"
    print("PASSED: Other (0) decoded correctly")

    # Extra bits preserved: Self-Use with backup (bits 0,4,5 = 1+16+32 = 49)
    mode, mode_str = get_solis_mode_enum(49)
    assert mode == ENUM_SELF_USE, f"Expected ENUM_SELF_USE for 49, got {mode}"
    print("PASSED: Self-Use with extra backup bit (49) decoded correctly")

    # Feed-in priority wins over self-use when both set (bits 0,5,6 = 1+32+64 = 97)
    mode, mode_str = get_solis_mode_enum(97)
    assert mode == ENUM_FEED_IN_PRIORITY, f"Expected ENUM_FEED_IN_PRIORITY for 97, got {mode}"
    print("PASSED: Feed-in priority takes precedence when both bits set (97)")

    return False


async def test_compute_solis_mode_value():
    """Test compute_solis_mode_value encodes enums to correct register values"""
    print("\n=== Test: compute_solis_mode_value ===")

    # Self-Use from clean slate
    value = compute_solis_mode_value(ENUM_SELF_USE, 0)
    assert value == (1 << SOLIS_BIT_SELF_USE) | (1 << SOLIS_BIT_TOU_MODE) | (1 << SOLIS_BIT_GRID_CHARGING), f"Expected 35, got {value}"
    assert value == 35
    print("PASSED: ENUM_SELF_USE from 0 -> 35")

    # Self-Use - No Grid Charging from clean slate
    value = compute_solis_mode_value(ENUM_SELF_USE_NO_GRID_CHARGING, 0)
    assert value == (1 << SOLIS_BIT_SELF_USE), f"Expected 1, got {value}"
    assert value == 1
    print("PASSED: ENUM_SELF_USE_NO_GRID_CHARGING from 0 -> 1")

    # Feed-in priority from clean slate
    value = compute_solis_mode_value(ENUM_FEED_IN_PRIORITY, 0)
    assert value == (1 << SOLIS_BIT_GRID_CHARGING) | (1 << SOLIS_BIT_TOU_MODE) | (1 << SOLIS_BIT_FEED_IN_PRIORITY), f"Expected 98, got {value}"
    assert value == 98
    print("PASSED: ENUM_FEED_IN_PRIORITY from 0 -> 98")

    # Feed-in priority - No Grid Charging from clean slate
    value = compute_solis_mode_value(ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, 0)
    assert value == (1 << SOLIS_BIT_FEED_IN_PRIORITY), f"Expected 64, got {value}"
    assert value == 64
    print("PASSED: ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING from 0 -> 64")

    # Preserves unrelated bits (backup bit 4 = 16)
    value = compute_solis_mode_value(ENUM_SELF_USE, 16)  # old_value has backup set
    assert value & (1 << SOLIS_BIT_BACKUP_MODE), "Backup bit should be preserved"
    assert value == 51, f"Expected 51 (32 +2 +16), got {value}"
    print("PASSED: Preserves backup bit when switching to Self-Use")

    # Clears conflicting bits when changing modes
    value = compute_solis_mode_value(ENUM_FEED_IN_PRIORITY, 33)  # old_value is Self-Use
    assert not (value & (1 << SOLIS_BIT_SELF_USE)), "Self-use bit should be cleared"
    assert value & (1 << SOLIS_BIT_FEED_IN_PRIORITY), "Feed-in priority bit should be set"
    assert value & (1 << SOLIS_BIT_GRID_CHARGING), "Grid charging bit should be set"
    assert value & (1 << SOLIS_BIT_TOU_MODE), "TOU mode bit should be set"
    assert value == 98, f"Expected 98, got {value}"
    print("PASSED: Clears self-use when switching to Feed-in priority")

    # ENUM_OTHER doesn't change anything
    value = compute_solis_mode_value(ENUM_OTHER, 33)
    assert value == 33, f"Expected 33 (unchanged), got {value}"
    print("PASSED: ENUM_OTHER leaves value unchanged")

    # Clears TOU and off-grid bits
    old_with_tou = (1 << SOLIS_BIT_SELF_USE) | (1 << SOLIS_BIT_TOU_MODE) | (1 << SOLIS_BIT_OFF_GRID)  # bits 0,1,2 = 7
    value = compute_solis_mode_value(ENUM_SELF_USE, old_with_tou)
    assert value & (1 << SOLIS_BIT_TOU_MODE), "TOU bit should be set"
    assert not (value & (1 << SOLIS_BIT_OFF_GRID)), "Off-grid bit should be cleared"
    assert value == 35, f"Expected 35, got {value}"
    print("PASSED: Clears TOU and off-grid bits on mode change")

    return False


async def test_get_solis_mode_enum_compute_roundtrip():
    """Test that get_solis_mode_enum and compute_solis_mode_value roundtrip correctly"""
    print("\n=== Test: get_solis_mode_enum / compute_solis_mode_value roundtrip ===")

    # For each mode, compute the register value then decode it back
    test_cases = [
        (ENUM_SELF_USE, "Self-Use"),
        (ENUM_SELF_USE_NO_GRID_CHARGING, "Self-Use - No Timed Charge/Discharge"),
        (ENUM_FEED_IN_PRIORITY, "Feed-in priority"),
        (ENUM_FEED_IN_PRIORITY_NO_GRID_CHARGING, "Feed-in priority - No Timed Charge/Discharge"),
    ]

    for mode_enum, expected_str in test_cases:
        # Encode
        reg_value = compute_solis_mode_value(mode_enum, 0)
        # Decode
        decoded_enum, decoded_str = get_solis_mode_enum(reg_value)
        assert decoded_enum == mode_enum, f"Roundtrip failed for {expected_str}: encoded {reg_value}, decoded enum {decoded_enum} != {mode_enum}"
        assert decoded_str == expected_str, f"Roundtrip failed: decoded str '{decoded_str}' != '{expected_str}'"
        print(f"PASSED: Roundtrip {expected_str} -> {reg_value} -> {decoded_str}")

    # Roundtrip with preserved bits (backup=16)
    for mode_enum, expected_str in test_cases:
        reg_value = compute_solis_mode_value(mode_enum, 16)  # Start with backup bit
        decoded_enum, decoded_str = get_solis_mode_enum(reg_value)
        assert decoded_enum == mode_enum, f"Roundtrip with backup failed for {expected_str}: decoded {decoded_enum} != {mode_enum}"
        assert reg_value & (1 << SOLIS_BIT_BACKUP_MODE), f"Backup bit lost for {expected_str}"
        print(f"PASSED: Roundtrip with backup {expected_str} -> {reg_value} -> {decoded_str}")

    return False


async def test_event_queued_not_executed_on_calling_loop():
    """Entity callbacks must not perform API work on the caller's event loop.

    They are invoked from the HA component's loop, while the ClientSession belongs
    to the Solis component's loop. Doing the work inline issues requests from a
    foreign loop; aiohttp raises, the handler swallows it, and the user is told a
    write succeeded that never reached the inverter. The callback must only queue.
    """
    api = MockSolisAPI()

    executed = []

    async def spy(*args):
        executed.append(args)

    api.select_event_handler = spy
    api.number_event_handler = spy
    api.switch_event_handler = spy

    await api.select_event("select.predbat_solis_x_storage_mode", "Self Use")
    await api.number_event("number.predbat_solis_x_battery_reserve", 20)
    await api.switch_event("switch.predbat_solis_x_charge_enable", "turn_on")

    if executed:
        print("ERROR: callback executed API work on the calling loop: {}".format(executed))
        return 1
    if len(api.queued_events) != 3:
        print("ERROR: expected 3 queued events, got {}".format(len(api.queued_events)))
        return 1

    # Draining — which run() does on the Solis loop — is what performs the work.
    while api.queued_events:
        handler, *args = api.queued_events.pop(0)
        await handler(*args)

    if len(executed) != 3:
        print("ERROR: expected 3 handlers run on drain, got {}".format(len(executed)))
        return 1
    return 0


async def test_queued_event_failure_does_not_stop_the_queue():
    """One failing event must not strand the rest of the queue.

    The queue is in memory only, so anything dropped here is lost outright.
    """
    api = MockSolisAPI()
    ran = []

    async def boom(*args):
        raise RuntimeError("inverter offline")

    async def ok(*args):
        ran.append(args)

    api.queued_events.append((boom, "a"))
    api.queued_events.append((ok, "b"))

    while api.queued_events:
        handler, *args = api.queued_events.pop(0)
        try:
            await handler(*args)
        except Exception:
            pass

    if len(ran) != 1:
        print("ERROR: a failing event stranded the rest of the queue: {}".format(ran))
        return 1
    return 0


async def test_queued_event_drained_after_startup():
    """An event queued before the first run() cycle must not drain before startup.

    The handlers need the ClientSession and the discovered inverter list, which the
    first-cycle startup block creates. Draining before it would run the handler against
    session=None and an empty inverter list, and the event would be popped and lost.
    """
    api = MockSolisAPI()
    order = []

    async def fake_get_inverter_list():
        order.append("startup")
        return [{"sn": "1234567890"}]

    async def fake_poll(*args, **kwargs):
        return True

    async def fake_noop(*args, **kwargs):
        pass

    async def fake_write_if_changed(*args, **kwargs):
        return True

    api.get_inverter_list = fake_get_inverter_list
    api.fetch_inverter_details = fake_poll
    api.poll_inverter_data = fake_poll
    api.decode_time_windows = fake_noop
    api.decode_time_windows_v2 = fake_noop
    api.startup_reset_registers = fake_noop
    api.reset_charge_windows_if_needed = fake_noop
    api.write_time_windows_if_changed = fake_write_if_changed
    api.publish_entities = fake_noop

    async def spy(entity_id, value):
        order.append("event")
        if api.session is None:
            print("ERROR: queued event drained before the ClientSession was created")
            return 1
        if not api.inverter_sn:
            print("ERROR: queued event drained before inverters were discovered")
            return 1
        return 0

    api.select_event_handler = spy

    # Queue as a real callback would, before the first run() cycle
    api.queued_events.append((api.select_event_handler, "select.predbat_solis_1234567890_storage_mode", "Self Use"))

    try:
        result = await api.run(0, True)
        if not result:
            print("ERROR: run() returned {} on the first cycle".format(result))
            return 1
    finally:
        if api.session:
            await api.session.close()
            api.session = None

    if order != ["startup", "event"]:
        print("ERROR: expected startup before event drain, got {}".format(order))
        return 1
    if api.queued_events:
        print("ERROR: queue should be empty after a successful run, got {}".format(api.queued_events))
        return 1
    return 0


def _slot_event_api():
    """A discovered V2 inverter whose slot 1 is idle, as Predbat finds it before programming an export."""
    api = MockSolisAPI()
    api._test_v2_mode = True
    api._mock_storage_mode = True
    sn = "1031730261290196"
    api.inverter_sn = [sn]
    api.charge_discharge_time_windows[sn] = {
        1: {
            "charge_enable": 0,
            "charge_start_time": "00:00",
            "charge_end_time": "00:00",
            "charge_soc": 100.0,
            "charge_current": 75.0,
            "discharge_enable": 0,
            "discharge_start_time": "00:00",
            "discharge_end_time": "00:00",
            "discharge_soc": 10.0,
            "discharge_current": 75.0,
        }
    }
    api.schedules_loaded.add(sn)
    return api, sn


async def test_slot_select_applied_before_queue_drains():
    """A slot time Predbat writes shows on its select straight away, not at the next run().

    Predbat writes the select and polls it for about 20s; the queue is only drained once a
    minute, so a queued slot time left the select on the old value and Predbat logged a write
    that then went through as failed. The slot handlers only touch the in-memory schedule -
    there is no API work to keep off the calling loop (issue #4875).
    """
    api, sn = _slot_event_api()
    entity_id = f"select.predbat_solis_{sn}_discharge_slot1_start_time"

    await api.select_event(entity_id, "11:30:00")

    if api.queued_events:
        print("ERROR: slot time should be applied, not queued: {}".format(api.queued_events))
        return 1
    if api.charge_discharge_time_windows[sn][1]["discharge_start_time"] != "11:30":
        print("ERROR: schedule not updated, got {}".format(api.charge_discharge_time_windows[sn][1]["discharge_start_time"]))
        return 1
    state = api.dashboard_items.get(entity_id, {}).get("state")
    if state != "11:30:00":
        print("ERROR: select should read back 11:30:00 for Predbat's poll, got {}".format(state))
        return 1
    return 0


async def test_slot_number_and_switch_applied_before_queue_drains():
    """Slot SoC numbers and slot enable switches are schedule-only too, so they apply straight away."""
    api, sn = _slot_event_api()
    soc_entity = f"number.predbat_solis_{sn}_discharge_slot1_soc"
    enable_entity = f"switch.predbat_solis_{sn}_discharge_slot1_enable"

    await api.number_event(soc_entity, 15)
    await api.switch_event(enable_entity, "turn_on")

    if api.queued_events:
        print("ERROR: slot number/switch should be applied, not queued: {}".format(api.queued_events))
        return 1
    slot = api.charge_discharge_time_windows[sn][1]
    if slot["discharge_soc"] != 15.0 or slot["discharge_enable"] != 1:
        print("ERROR: schedule not updated, got soc {} enable {}".format(slot["discharge_soc"], slot["discharge_enable"]))
        return 1
    if api.dashboard_items.get(soc_entity, {}).get("state") != 15.0:
        print("ERROR: SoC number should read back 15, got {}".format(api.dashboard_items.get(soc_entity)))
        return 1
    if api.dashboard_items.get(enable_entity, {}).get("state") != "on":
        print("ERROR: enable switch should read back on, got {}".format(api.dashboard_items.get(enable_entity)))
        return 1
    return 0


async def test_slot_event_before_discovery_still_queued():
    """Before the first run() has discovered the inverter a slot event cannot be applied, so it waits in the queue."""
    api, sn = _slot_event_api()
    api.inverter_sn = []

    await api.select_event(f"select.predbat_solis_{sn}_discharge_slot1_start_time", "11:30:00")

    if len(api.queued_events) != 1:
        print("ERROR: expected the event to be queued until discovery, got {}".format(api.queued_events))
        return 1
    return 0


async def test_read_and_write_cid_trusts_read_back_after_write_error():
    """A write whose reply errored but whose value is on the inverter is a success, not a failure.

    SolisCloud relays a control write to the datalogger, and the reply can time out or error
    after the value has landed. read_and_write_cid already reads the value back; it must use
    that read before reporting failure.
    """
    api = MockSolisAPI()
    api.read_and_write_cid = SolisAPI.read_and_write_cid.__get__(api, MockSolisAPI)
    cid_state = {5964: "00:00-00:00"}

    async def mock_read_cid(inv_sn, cid):
        return cid_state[cid], {"msg": cid_state[cid]}

    async def mock_write_cid_landed_but_errored(inv_sn, cid, value, old_value=None, field_description=None):
        cid_state[cid] = value
        return False

    api.read_cid = mock_read_cid
    api.write_cid = mock_write_cid_landed_but_errored

    result = await api.read_and_write_cid("SN1", 5964, "11:30-12:00", field_description="discharge slot 1 time")

    if result is not True:
        print("ERROR: a value confirmed by the read-back should report success, got {}".format(result))
        return 1
    if any("Failed to write" in msg for msg in api.log_messages):
        print("ERROR: should not log a write failure for a value that landed: {}".format(api.log_messages))
        return 1
    return 0


def _fake_inverter(api, inverter_state, refused_cids=(), on_attempt=None):
    """Drive the real read_and_write_cid() and read_cid() against a fake inverter.

    Only the network request and the control write are replaced, so cached_values is refreshed by
    read_cid()'s own read-back - the value restore_refused_slot_write() relies on. Writes to
    refused_cids are rejected and leave the inverter as it was.
    """
    api.read_and_write_cid = SolisAPI.read_and_write_cid.__get__(api, MockSolisAPI)
    # read_cid() creates cached_values[sn] and cached_infos[sn] together; tests seed cached_values alone
    for sn in api.cached_values:
        api.cached_infos.setdefault(sn, {})

    async def execute_request(endpoint, payload):
        assert endpoint == SOLIS_READ_ENDPOINT, endpoint
        return {"msg": inverter_state.get(payload["cid"], "")}

    async def write_cid(inverter_sn, cid, value, old_value=None, field_description=None):
        api.read_and_write_cid_calls.append({"inverter_sn": inverter_sn, "cid": cid, "value": str(value), "field_description": field_description})
        if on_attempt:
            on_attempt(cid)
        if cid in refused_cids:
            return False
        inverter_state[cid] = str(value)
        return True

    api._execute_request = execute_request
    api.write_cid = write_cid


async def test_failed_slot_time_write_restores_inverter_value():
    """A slot time the inverter refused goes back to what the inverter holds, so Predbat sees it and writes again.

    cached_values starts stale (10:00-10:30): the restore must use the read-back taken after the
    refused write (00:00-00:00), not whatever the cache held before it.
    """
    from solis import SOLIS_CID_DISCHARGE_TIME

    api, sn = _slot_event_api()
    time_cid = SOLIS_CID_DISCHARGE_TIME[0]
    api.cached_values[sn] = {time_cid: "10:00-10:30", SOLIS_CID_DISCHARGE_ENABLE_BASE: "1"}
    slot = api.charge_discharge_time_windows[sn][1]
    slot.update({"discharge_enable": 1, "discharge_start_time": "11:30", "discharge_end_time": "12:00"})
    _fake_inverter(api, {time_cid: "00:00-00:00", SOLIS_CID_DISCHARGE_ENABLE_BASE: "1"}, refused_cids={time_cid})

    result = await api.write_time_windows_if_changed(sn)

    if result is not False:
        print("ERROR: a refused write should still report failure, got {}".format(result))
        return 1
    if (slot["discharge_start_time"], slot["discharge_end_time"]) != ("00:00", "00:00"):
        print("ERROR: refused time should be restored to the inverter's 00:00-00:00 from the read-back, got {}-{}".format(slot["discharge_start_time"], slot["discharge_end_time"]))
        return 1
    if slot["discharge_enable"] != 1:
        print("ERROR: the enable was already on and should be left alone, got {}".format(slot["discharge_enable"]))
        return 1
    return 0


async def test_failed_slot_enable_write_restores_inverter_value():
    """A slot enable the inverter refused goes back to what the inverter holds, taken from the read-back."""
    api, sn = _slot_event_api()
    api.cached_values[sn] = {SOLIS_CID_DISCHARGE_ENABLE_BASE: "stale"}
    slot = api.charge_discharge_time_windows[sn][1]
    slot.update({"discharge_enable": 1, "discharge_start_time": "11:30", "discharge_end_time": "12:00"})
    _fake_inverter(api, {SOLIS_CID_DISCHARGE_ENABLE_BASE: "0"}, refused_cids={SOLIS_CID_DISCHARGE_ENABLE_BASE})

    await api.write_time_windows_if_changed(sn)

    if slot["discharge_enable"] != 0:
        print("ERROR: refused enable should be restored to the inverter's 0, got {}".format(slot["discharge_enable"]))
        return 1
    return 0


async def test_failed_slot_write_keeps_newer_request():
    """A request that arrives while the old value is being written is not overwritten when that write fails."""
    from solis import SOLIS_CID_DISCHARGE_TIME

    api, sn = _slot_event_api()
    time_cid = SOLIS_CID_DISCHARGE_TIME[0]
    api.cached_values[sn] = {time_cid: "00:00-00:00", SOLIS_CID_DISCHARGE_ENABLE_BASE: "1"}
    slot = api.charge_discharge_time_windows[sn][1]
    slot.update({"discharge_enable": 1, "discharge_start_time": "11:30", "discharge_end_time": "12:00"})

    def newer_request_arrives(cid):
        if cid == time_cid:
            slot["discharge_start_time"] = "13:00"

    _fake_inverter(api, {time_cid: "00:00-00:00", SOLIS_CID_DISCHARGE_ENABLE_BASE: "1"}, refused_cids={time_cid}, on_attempt=newer_request_arrives)

    await api.write_time_windows_if_changed(sn)

    if (slot["discharge_start_time"], slot["discharge_end_time"]) != ("13:00", "12:00"):
        print("ERROR: the newer 13:00 request should survive the failed write, got {}-{}".format(slot["discharge_start_time"], slot["discharge_end_time"]))
        return 1
    return 0


async def test_read_and_write_cid_settles_after_write_error():
    """A write whose reply errored and whose value lands a moment later is a success, not a failure to roll back.

    The immediate read-back can still show the old value; the same settled re-read the successful
    reply path uses decides it. Otherwise the rollback would revert a value that had landed.
    """
    api = MockSolisAPI()
    api.read_and_write_cid = SolisAPI.read_and_write_cid.__get__(api, MockSolisAPI)
    reads = []

    async def mock_read_cid(inv_sn, cid):
        reads.append(cid)
        # pre-read and immediate read-back show the old value; the settled read shows the new one
        value = "11:30-12:00" if len(reads) >= 3 else "00:00-00:00"
        return value, {"msg": value}

    async def mock_write_cid_errored(inv_sn, cid, value, old_value=None, field_description=None):
        return False

    api.read_cid = mock_read_cid
    api.write_cid = mock_write_cid_errored

    result = await api.read_and_write_cid("SN1", 5964, "11:30-12:00", field_description="discharge slot 1 time")

    if result is not True:
        print("ERROR: a value that landed by the settled read should report success, got {}".format(result))
        return 1
    if len(reads) != 3:
        print("ERROR: expected pre-read, read-back and settled read, got {} reads".format(len(reads)))
        return 1
    return 0


async def test_slot_event_before_schedule_decoded_is_queued():
    """A slot event for a discovered inverter whose schedule has not been decoded yet waits in the queue.

    The first run() discovers the inverter before it decodes the schedule, and the decode replaces
    the schedule wholesale - a slot event applied in between would be lost.
    """
    api, sn = _slot_event_api()
    api.schedules_loaded.clear()

    await api.select_event(f"select.predbat_solis_{sn}_discharge_slot1_start_time", "11:30:00")

    if len(api.queued_events) != 1:
        print("ERROR: expected the event to be queued until the schedule is decoded, got {}".format(api.queued_events))
        return 1
    if api.charge_discharge_time_windows[sn][1]["discharge_start_time"] != "00:00":
        print("ERROR: schedule should not change before decode, got {}".format(api.charge_discharge_time_windows[sn][1]["discharge_start_time"]))
        return 1
    return 0


def _run_in_thread(coroutine_factory):
    """Run a coroutine on its own loop in another thread, as the HA event loop calls the component."""
    thread = threading.Thread(target=lambda: asyncio.run(coroutine_factory()))
    thread.start()
    return thread


async def test_slot_event_waits_for_schedule_lock():
    """A slot event changes the schedule only while holding the schedule lock that run() copies it under."""
    api, sn = _slot_event_api()
    api.schedule_lock.acquire()
    thread = _run_in_thread(lambda: api.select_event(f"select.predbat_solis_{sn}_discharge_slot1_start_time", "11:30:00"))
    time.sleep(0.2)
    blocked = api.charge_discharge_time_windows[sn][1]["discharge_start_time"]
    api.schedule_lock.release()
    thread.join(2)

    if blocked != "00:00":
        print("ERROR: the slot event changed the schedule without the lock, got {}".format(blocked))
        return 1
    if api.charge_discharge_time_windows[sn][1]["discharge_start_time"] != "11:30":
        print("ERROR: the slot event should apply once the lock is free, got {}".format(api.charge_discharge_time_windows[sn][1]["discharge_start_time"]))
        return 1
    return 0


async def test_schedule_copied_under_lock():
    """write_time_windows_if_changed() takes its copy of the schedule while holding the schedule lock."""
    api, sn = _slot_event_api()
    api.charge_discharge_time_windows[sn][1].update({"discharge_enable": 1, "discharge_start_time": "11:30", "discharge_end_time": "12:00"})
    api.cached_values[sn] = {}
    api.schedule_lock.acquire()
    thread = _run_in_thread(lambda: api.write_time_windows_if_changed(sn))
    time.sleep(0.2)
    calls_while_locked = len(api.read_and_write_cid_calls)
    api.schedule_lock.release()
    thread.join(2)

    if calls_while_locked:
        print("ERROR: the schedule was copied and written without the lock ({} writes)".format(calls_while_locked))
        return 1
    if not api.read_and_write_cid_calls:
        print("ERROR: the write should go ahead once the lock is free")
        return 1
    return 0


# ==================== Daily API allowance (issue #5087) ====================


class _GuardQuotaSession:
    """Fake session whose post() must never be called — asserts no request leaves while paused."""

    def post(self, *args, **kwargs):
        """Fail loudly if an HTTP request is attempted while the allowance pause is in force."""
        raise AssertionError("HTTP request should not be issued while the daily allowance pause is in force")

    async def close(self):
        """Pretend to close the session."""
        pass


def _quota_api(now=None):
    """Return a MockSolisAPI with an api-key identity, ready for _execute_request quota tests."""
    api = MockSolisAPI()
    api.auth_method = "api_key"
    api.base_url = "https://solis.test"
    if now is not None:
        api._test_now_utc_exact = now
    return api


async def test_quota_exhausted_response_pauses_all_requests():
    """R0000 pauses every further Solis request rather than sending them into a spent allowance.

    Each refused request still counts against the SolisCloud daily allowance of 200, so the old
    behaviour - treating R0000 as a generic error and retrying it - is what kept it exhausted
    (issue #5087).
    """
    failed = False
    api = _quota_api(now=datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC))
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "R0000", "msg": "No authority too many request 200 times in 1DAYS"}))

    try:
        await api._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, {})
        print("ERROR: expected SolisAPIError for the R0000 response")
        failed = True
    except solis_module.SolisAPIError as err:
        if err.response_code != "R0000":
            print("ERROR: expected response_code R0000, got {}".format(err.response_code))
            failed = True

    if api.quota_exhausted_until is None:
        print("ERROR: R0000 did not pause requests")
        failed = True

    # A second call must not reach the network at all
    api.session = _GuardQuotaSession()
    try:
        await api._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, {})
        print("ERROR: expected the paused request to raise rather than be sent")
        failed = True
    except AssertionError:
        print("ERROR: a request was sent while the daily allowance pause was in force")
        failed = True
    except solis_module.SolisAPIError as err:
        if err.response_code != "R0000":
            print("ERROR: paused request should report R0000, got {}".format(err.response_code))
            failed = True

    if not failed:
        print("PASSED: R0000 pauses all Solis requests instead of spending more of the allowance")
    return failed


async def test_quota_pause_is_capped_at_an_hour_and_at_utc_midnight():
    """The pause lasts an hour, or less when UTC midnight comes first.

    SolisCloud doesn't document which timezone the daily allowance rolls over in, so the pause is
    capped rather than running to the assumed boundary: a wrong guess must not leave Predbat blind
    for a whole day, and one probe an hour costs almost nothing of the next day's budget.
    """
    failed = False

    midday = datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC)
    api = _quota_api(now=midday)
    api.note_quota_exhausted()
    if api.quota_exhausted_until != midday + timedelta(hours=1):
        print("ERROR: midday pause should last SOLIS_QUOTA_RETRY_SECONDS, got {}".format(api.quota_exhausted_until))
        failed = True

    late = datetime(2026, 3, 4, 23, 30, 0, tzinfo=UTC)
    api = _quota_api(now=late)
    api.note_quota_exhausted()
    if api.quota_exhausted_until != datetime(2026, 3, 5, 0, 0, 0, tzinfo=UTC):
        print("ERROR: a pause crossing UTC midnight should stop there, got {}".format(api.quota_exhausted_until))
        failed = True

    if not failed:
        print("PASSED: quota pause capped at an hour and never runs past UTC midnight")
    return failed


async def test_quota_pause_expires_and_requests_resume():
    """Once the pause expires the next request is sent, so a restored allowance is noticed."""
    failed = False
    api = _quota_api(now=datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC))
    api.note_quota_exhausted()

    api._test_now_utc_exact = datetime(2026, 3, 4, 13, 0, 1, tzinfo=UTC)
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {"ok": 1}}))

    result = await api._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, {})
    if result != {"ok": 1}:
        print("ERROR: expected the request to be sent once the pause expired, got {}".format(result))
        failed = True
    if api.quota_exhausted_until is not None:
        print("ERROR: expired pause should have been cleared, got {}".format(api.quota_exhausted_until))
        failed = True

    if not failed:
        print("PASSED: quota pause expires and requests resume")
    return failed


async def test_with_retry_does_not_retry_settled_codes():
    """R0000, B0115 and B0600 get one attempt: retrying them cannot help and each attempt costs a request."""
    failed = False

    for code in ("R0000", "B0115", "B0600"):
        api = MockSolisAPI()
        attempts = {"n": 0}

        async def operation(code=code):
            """Always fail with the settled code under test."""
            attempts["n"] += 1
            raise solis_module.SolisAPIError("boom", response_code=code)

        try:
            await api._with_retry(operation, max_retry_time=5)
            print("ERROR: expected SolisAPIError to propagate for {}".format(code))
            failed = True
        except solis_module.SolisAPIError:
            pass

        if attempts["n"] != 1:
            print("ERROR: {} should be attempted once, got {} attempts".format(code, attempts["n"]))
            failed = True

    # A genuinely transient failure must still be retried
    api = MockSolisAPI()
    transient_attempts = {"n": 0}

    async def flaky_operation():
        """Fail once with a server error, then succeed."""
        transient_attempts["n"] += 1
        if transient_attempts["n"] == 1:
            raise solis_module.SolisAPIError("transient", status_code=500)
        return "ok"

    # The retry delay is shortened so the test asserts that a retry happens without sitting out the real 1s back-off
    with patch.object(solis_module, "SOLIS_INITIAL_RETRY_DELAY", 0.01):
        result = await api._with_retry(flaky_operation, max_retry_time=5)
    if result != "ok" or transient_attempts["n"] != 2:
        print("ERROR: a transient error should still be retried, got {} attempts".format(transient_attempts["n"]))
        failed = True

    if not failed:
        print("PASSED: settled codes are not retried, transient errors still are")
    return failed


async def test_datalogger_offline_does_not_sleep():
    """B0115 means the datalogger is offline, so it must not wait 10 seconds 'for rate limiting'.

    The old sleep-and-retry drained the daily allowance across hours of an offline datalogger,
    which is how the account in issue #5087 reached R0000 in the first place.
    """
    failed = False
    api = _quota_api()
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "B0115", "msg": "Sending failure ,the current datalogger is offline or disconnected"}))

    slept = []

    async def fake_sleep(seconds):
        """Record any sleep the request path asks for."""
        slept.append(seconds)

    with patch.object(solis_module.asyncio, "sleep", fake_sleep):
        try:
            await api._execute_request(SOLIS_READ_ENDPOINT, {"inverterSn": "INV001", "cid": 636})
            print("ERROR: expected SolisAPIError for the B0115 response")
            failed = True
        except solis_module.SolisAPIError as err:
            if err.response_code != "B0115":
                print("ERROR: expected response_code B0115, got {}".format(err.response_code))
                failed = True

    if slept:
        print("ERROR: B0115 should not sleep, slept for {}".format(slept))
        failed = True
    if api.quota_exhausted_until is not None:
        print("ERROR: B0115 is not a quota failure and must not pause requests")
        failed = True
    offline_logs = [m for m in api.log_messages if "offline or disconnected" in m]
    if not offline_logs:
        print("ERROR: expected a log line naming the datalogger as offline, got {}".format(api.log_messages))
        failed = True
    if not api.datalogger_offline("INV001"):
        print("ERROR: B0115 should back off that inverter's reads")
        failed = True

    if not failed:
        print("PASSED: B0115 is reported as an offline datalogger with no sleep")
    return failed


def test_health_message_names_a_lost_oauth_connection():
    """An OAuth connection that needs reconnecting is named in the run status, ahead of anything else."""
    failed = False
    api = MockSolisAPI()
    api.auth_method = "oauth"

    if api.health_message() is not None:
        print("ERROR: a connected OAuth component should offer no message, got {}".format(api.health_message()))
        failed = True

    api.oauth_failed = True
    api.oauth_failed_reason = "needs_reauth"
    message = api.health_message()
    if not message or "reconnecting" not in message:
        print("ERROR: expected the health message to ask for a reconnect, got {}".format(message))
        failed = True

    # Every request is refused before it is sent while the token is gone, so a quota pause left over
    # from earlier is not what the user needs to act on.
    api.quota_exhausted_until = datetime(2026, 3, 4, 13, 0, 0, tzinfo=UTC)
    message = api.health_message()
    if not message or "reconnecting" not in message:
        print("ERROR: expected the reconnect to outrank a quota pause, got {}".format(message))
        failed = True

    # API-key mode never uses OAuth, so a stale flag there must not claim a reconnect is needed
    api.auth_method = "api_key"
    message = api.health_message()
    if message and "reconnecting" in message:
        print("ERROR: an API-key connection should not ask for an OAuth reconnect, got {}".format(message))
        failed = True

    if not failed:
        print("PASSED: health_message names a SolisCloud connection that needs reconnecting")
    return failed


def test_export_blocked_warned_once_per_change():
    """A battery inverter with Allow Export off is warned about once, again only after it is turned back on and off."""
    failed = False
    api = MockSolisAPI()
    api.inverter_sn = ["BAT001", "STR001"]
    api.inverter_details = {"BAT001": _DETAIL_WITH_BATTERY, "STR001": _DETAIL_NO_BATTERY}
    api.cached_values = {"BAT001": {SOLIS_CID_ALLOW_EXPORT: SOLIS_ALLOW_EXPORT_OFF}, "STR001": {SOLIS_CID_ALLOW_EXPORT: SOLIS_ALLOW_EXPORT_OFF}}

    def warnings():
        return [m for m in api.log_messages if m.startswith("Warn:") and "Allow Export turned off" in m]

    api.check_export_allowed()
    api.check_export_allowed()
    if len(warnings()) != 1 or "BAT001" not in warnings()[0]:
        print("ERROR: expected one warning for the battery inverter only, got {}".format(warnings()))
        failed = True

    # A failed read leaves the value unknown: neither a new warning nor a false all-clear
    api.cached_values["BAT001"] = {}
    api.check_export_allowed()
    if len(warnings()) != 1 or "BAT001" not in api.export_blocked_warned:
        print("ERROR: an unread value should leave the warning state alone, got {} / {}".format(warnings(), api.export_blocked_warned))
        failed = True

    api.cached_values["BAT001"] = {SOLIS_CID_ALLOW_EXPORT: SOLIS_ALLOW_EXPORT_ON}
    api.check_export_allowed()
    if "BAT001" in api.export_blocked_warned or not any("Allow Export turned on again" in m for m in api.log_messages):
        print("ERROR: turning export back on should be logged and clear the warning, got {}".format(api.log_messages))
        failed = True

    api.cached_values["BAT001"] = {SOLIS_CID_ALLOW_EXPORT: SOLIS_ALLOW_EXPORT_OFF}
    api.check_export_allowed()
    if len(warnings()) != 2:
        print("ERROR: blocking export again should warn again, got {}".format(warnings()))
        failed = True

    if not failed:
        print("PASSED: a blocked Allow Export is warned about once per change, battery inverters only")
    return failed


async def test_health_message_names_the_quota_limit():
    """While paused, the component tells the run status why, rather than just 'component errors'."""
    failed = False
    api = _quota_api(now=datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC))

    if api.health_message() is not None:
        print("ERROR: a healthy component should offer no message, got {}".format(api.health_message()))
        failed = True

    api.note_quota_exhausted()
    message = api.health_message()
    if not message or "daily API limit" not in message:
        print("ERROR: expected the health message to name the daily API limit, got {}".format(message))
        failed = True

    if not failed:
        print("PASSED: health_message names the exhausted Solis daily API limit")
    return failed


async def test_run_retries_automatic_config_until_it_succeeds():
    """Auto-config is retried on later cycles when the first cycle couldn't bind the args.

    With the allowance gone the inverter details never arrive, so automatic_config() bails and
    load_today is left unset - and before this it was a first-cycle-only step, so a restart into
    an exhausted allowance left fetch_sensor_data raising ValueError until the next restart
    (issue #5087).
    """
    failed = False
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=False, automatic=True)
    api.inverter_sn = [sn]
    api._test_automatic_config_result = False

    await api.run(60, False)
    if api.automatic_config_calls != 1:
        print("ERROR: expected auto-config to be attempted once, got {}".format(api.automatic_config_calls))
        failed = True
    if api.automatic_config_done:
        print("ERROR: a failed auto-config must not be marked done")
        failed = True

    # Details arrive on a later cycle and auto-config now binds the args
    api._test_automatic_config_result = True
    await api.run(120, False)
    if api.automatic_config_calls != 2:
        print("ERROR: expected auto-config to be retried, got {} calls".format(api.automatic_config_calls))
        failed = True
    if not api.automatic_config_done:
        print("ERROR: a successful auto-config should be marked done")
        failed = True

    # ...and is not repeated once it has succeeded
    await api.run(180, False)
    if api.automatic_config_calls != 2:
        print("ERROR: auto-config should not re-run once done, got {} calls".format(api.automatic_config_calls))
        failed = True

    if not failed:
        print("PASSED: automatic_config is retried until it binds the args, then left alone")
    return failed


# ==================== Review follow-ups on issue #5087 ====================


class _FakeStorage:
    """In-memory stand-in for the Storage component, recording what a component saves."""

    def __init__(self, contents=None):
        self.contents = dict(contents or {})

    async def save(self, module, filename, data, format="yaml", expiry=None, indent=None):
        """Store the data under module/filename."""
        self.contents[(module, filename)] = data

    async def load(self, module, filename):
        """Return the stored data, or None when nothing was saved."""
        return self.contents.get((module, filename))


def _storage_api(storage):
    """Return a MockSolisAPI whose storage property resolves to the given fake."""
    api = _make_run_api(configured_sns=[], control_enable=False, automatic=True)
    # ComponentBase.storage reads through base.components, which MockBase does not have. Subclass
    # per instance rather than patching MockSolisAPI itself, which would leak into other tests.
    api.__class__ = type("MockSolisAPIWithStorage", (MockSolisAPI,), {"storage": property(lambda self: storage)})
    return api


async def test_quota_diagnostic_survives_until_a_request_succeeds():
    """The quota diagnostic must outlive the pause window, or the run status never gets to show it.

    components.is_alive() only turns false after 60 minutes without a successful poll, and the pause
    is itself an hour, so a diagnostic tied to the pause window expires at almost exactly the moment
    anything would consult it. It is a successful request that clears it instead.
    """
    failed = False
    api = _quota_api(now=datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC))
    api.note_quota_exhausted()

    # The pause has expired, so a probe may go out - but nothing has succeeded yet
    api._test_now_utc_exact = datetime(2026, 3, 4, 13, 30, 0, tzinfo=UTC)
    if api.quota_paused():
        print("ERROR: an expired pause should not hold requests back")
        failed = True
    if not api.health_message():
        print("ERROR: the diagnostic should survive the pause window until a request succeeds")
        failed = True

    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {"ok": 1}}))
    await api._execute_request(SOLIS_INVERTER_LIST_ENDPOINT, {})

    if api.quota_exhausted_until is not None:
        print("ERROR: a successful request should clear the quota diagnostic")
        failed = True
    if api.health_message() is not None:
        print("ERROR: expected no health message once the allowance is back, got {}".format(api.health_message()))
        failed = True

    if not failed:
        print("PASSED: the quota diagnostic is retained until a request actually succeeds")
    return failed


async def test_offline_datalogger_stops_being_polled():
    """An offline datalogger is dropped from the polling rotation until its cooldown expires.

    Not retrying a B0115 is only half of it: run() polls every inverter every minute, so an offline
    inverter left in the rotation still spends a request a minute out of the 200 a day.
    """
    failed = False
    offline_sn = "INV_OFFLINE"
    healthy_sn = "INV_OK"
    api = _make_run_api(configured_sns=[offline_sn, healthy_sn], control_enable=False)
    api.inverter_sn = [offline_sn, healthy_sn]
    api._test_now_utc_exact = datetime(2026, 3, 4, 12, 0, 0, tzinfo=UTC)
    api.note_datalogger_offline(offline_sn, solis_module.SOLIS_API_CODE_DATALOGGER_OFFLINE)

    await api.run(60, False)

    if offline_sn in api.fetch_inverter_details_calls:
        print("ERROR: an offline inverter should not be polled, got {}".format(api.fetch_inverter_details_calls))
        failed = True
    if healthy_sn not in api.fetch_inverter_details_calls:
        print("ERROR: the healthy inverter should still be polled, got {}".format(api.fetch_inverter_details_calls))
        failed = True
    if api.update_success_timestamp_calls:
        print("ERROR: a skipped inverter must still fail the poll, so the component reads unhealthy")
        failed = True
    message = api.health_message()
    if not message or offline_sn not in message:
        print("ERROR: expected the health message to name the offline inverter, got {}".format(message))
        failed = True

    # Once the cooldown expires it is probed again
    api._test_now_utc_exact = datetime(2026, 3, 4, 12, 20, 0, tzinfo=UTC)
    api.fetch_inverter_details_calls = []
    await api.run(120, False)
    if offline_sn not in api.fetch_inverter_details_calls:
        print("ERROR: the inverter should be re-probed once its cooldown expires")
        failed = True

    if not failed:
        print("PASSED: an offline datalogger is skipped until its cooldown expires, then re-probed")
    return failed


# ==================== Datalogger refusing remote reads (issue #5177) ====================


async def test_run_survives_startup_register_reset_refusal():
    """A refused startup register read must not abort the whole first cycle.

    startup_reset_registers() only lowers the over-discharge SoC, but its read was unguarded, so a
    datalogger that refuses every remote read (B0600, and B0115 the same way) killed each startup
    attempt before automatic_config() could bind the args, and Predbat ran with no inverter at all
    (issue #5177). This drives the real reset against a canned SolisCloud refusal.
    """
    failed = False
    sn = "INV001"
    refusals = (
        ("B0600", "Datalogger returns data abnormally. Please try again later"),
        ("B0115", "Sending failure ,the current datalogger is offline or disconnected"),
    )
    for code, msg in refusals:
        api = _make_run_api(configured_sns=[sn], control_enable=True, automatic=True)
        api._test_now_utc_exact = datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC)
        del api.startup_reset_registers  # The real reset, not _make_run_api's no-op
        session = _RecordingSession(_FakeResponse(status=200, payload={"code": code, "msg": msg}))
        api.session = session  # run() reuses an existing session rather than opening one

        async def mock_get_inverter_list():
            """Discovery succeeds, as it did on the reporting account."""
            return [{"sn": sn}]

        api.get_inverter_list = mock_get_inverter_list

        try:
            await api.run(0, True)
        except solis_module.SolisAPIError as err:
            print("ERROR: {} on the startup register read aborted run(): {}".format(code, err))
            failed = True
            continue

        if len(session.post_calls) != 1:
            print("ERROR: {} on the startup register read should be sent once, got {} requests".format(code, len(session.post_calls)))
            failed = True
        if not any("Startup register reset failed for inverter {}".format(sn) in m for m in api.log_messages):
            print("ERROR: expected a warning naming the failed startup reset for {}, got {}".format(code, api.log_messages))
            failed = True
        if api.automatic_config_calls != 1:
            print("ERROR: auto-config should still be attempted after a {} startup reset, got {} calls".format(code, api.automatic_config_calls))
            failed = True
        if api.publish_entities_calls != 1:
            print("ERROR: entities should still be published after a {} startup reset, got {} calls".format(code, api.publish_entities_calls))
            failed = True
        if not api.datalogger_offline(sn):
            print("ERROR: {} should back off the inverter for the rest of the cycle".format(code))
            failed = True
        message = api.health_message()
        if not message or sn not in message:
            print("ERROR: expected the run status to name {} for {}, got {}".format(sn, code, message))
            failed = True

    if not failed:
        print("PASSED: a refused startup register read is logged and startup carries on")
    return failed


async def test_b0600_backs_off_without_calling_the_datalogger_offline():
    """B0600 is backed off like B0115, but the log and run status must not call it offline.

    The owner in issue #5177 could see the datalogger online in SolisCloud; it just would not answer
    remote reads. The run status also has to outlast the cooldown, because a component stuck in
    startup backoff re-probes up to two hours apart.
    """
    failed = False
    sn = "INV001"
    other_sn = "INV002"
    api = _quota_api(now=datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC))
    api.inverter_sn = [sn, other_sn]
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "B0600", "msg": "Datalogger returns data abnormally. Please try again later"}))

    try:
        await api._execute_request(SOLIS_READ_ENDPOINT, {"inverterSn": sn, "cid": SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC})
        print("ERROR: expected SolisAPIError for the B0600 response")
        failed = True
    except solis_module.SolisAPIError as err:
        if err.response_code != "B0600":
            print("ERROR: expected response_code B0600, got {}".format(err.response_code))
            failed = True
        if "Unknown code" in str(err):
            print("ERROR: B0600 should be a known code, got {}".format(err))
            failed = True

    if not api.datalogger_offline(sn):
        print("ERROR: B0600 should back off that inverter's reads")
        failed = True
    if api.quota_exhausted_until is not None:
        print("ERROR: B0600 is not a quota failure and must not pause requests")
        failed = True
    pause_logs = [m for m in api.log_messages if sn in m and "pausing its reads" in m]
    if not pause_logs or "offline" in pause_logs[0] or "abnormally" not in pause_logs[0]:
        print("ERROR: expected a pause log naming B0600 as abnormal data rather than offline, got {}".format(pause_logs))
        failed = True
    message = api.health_message()
    if not message or sn not in message or "B0600" not in message or "offline" in message:
        print("ERROR: expected the health message to name B0600 for {} without calling it offline, got {}".format(sn, message))
        failed = True

    # A second inverter that is genuinely offline is reported under its own reason
    api.note_datalogger_offline(other_sn, solis_module.SOLIS_API_CODE_DATALOGGER_OFFLINE)
    message = api.health_message() or ""
    if "offline or disconnected for inverter {}".format(other_sn) not in message or "B0600) for inverter {}".format(sn) not in message:
        print("ERROR: expected each inverter under its own reason, got {}".format(message))
        failed = True

    # The cooldown lapses, but nothing has succeeded yet, so the run status still names it
    api._test_now_utc_exact = datetime(2026, 9, 7, 13, 0, 0, tzinfo=UTC)
    if api.datalogger_offline(sn):
        print("ERROR: the B0600 cooldown should have lapsed after an hour")
        failed = True
    message = api.health_message()
    if not message or sn not in message:
        print("ERROR: the diagnostic should outlast the cooldown until a request succeeds, got {}".format(message))
        failed = True

    # A read that succeeds clears it
    api.session = _RecordingSession(_FakeResponse(status=200, payload={"code": "0", "data": {"msg": "20"}}))
    await api._execute_request(SOLIS_READ_ENDPOINT, {"inverterSn": sn, "cid": SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC})
    message = api.health_message() or ""
    if sn in message or sn in api.datalogger_cooldown_code:
        print("ERROR: a successful read should clear the B0600 diagnostic, got {}".format(message))
        failed = True

    if not failed:
        print("PASSED: B0600 backs off the inverter and is reported as abnormal data, not offline")
    return failed


async def test_startup_leaves_an_inverter_in_datalogger_cooldown_alone():
    """Startup attempts inside a datalogger cooldown send nothing for that inverter.

    Early startup backoff re-runs the first-cycle block 2, 6 and 14 minutes in, all inside the 15
    minute cooldown, and each attempt used to send the detail read, the TOU mode read and the reset
    read regardless - every one refused, every one counted against the 200 a day (issue #5177). This
    drives the real detail, poll and reset code against a datalogger that refuses everything.
    """
    failed = False
    sn = "INV001"
    api = _make_run_api(configured_sns=[sn], control_enable=True)
    api._test_now_utc_exact = datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC)
    # The real requests, not _make_run_api's no-ops
    del api.fetch_inverter_details
    del api.poll_inverter_data
    del api.startup_reset_registers
    session = _RecordingSession(_FakeResponse(status=200, payload={"code": "B0600", "msg": "Datalogger returns data abnormally. Please try again later"}))
    api.session = session

    async def mock_get_inverter_list():
        """Discovery succeeds, as it did on the reporting account."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list

    # The first refusal starts the cooldown, and nothing more is sent for that inverter
    if await api.run(0, True):
        print("ERROR: a startup attempt whose only inverter is in cooldown should fail, so startup is retried")
        failed = True
    if len(session.post_calls) != 1:
        print("ERROR: the first startup attempt should stop at its first refusal, got {} requests".format(len(session.post_calls)))
        failed = True

    # The early backoff attempts all land inside the cooldown and send nothing
    for minutes in (2, 6, 14):
        api._test_now_utc_exact = datetime(2026, 9, 7, 12, minutes, 0, tzinfo=UTC)
        session.post_calls = []
        if await api.run(minutes * 60, True):
            print("ERROR: the startup attempt at {} minutes should still fail".format(minutes))
            failed = True
        if session.post_calls:
            print("ERROR: the startup attempt at {} minutes should send nothing, got {} requests".format(minutes, len(session.post_calls)))
            failed = True

    # The first attempt after the cooldown expires probes it again
    api._test_now_utc_exact = datetime(2026, 9, 7, 12, 30, 0, tzinfo=UTC)
    session.post_calls = []
    await api.run(30 * 60, True)
    if len(session.post_calls) != 1:
        print("ERROR: the attempt after the cooldown should re-probe with one request, got {}".format(len(session.post_calls)))
        failed = True

    if not failed:
        print("PASSED: startup sends nothing to a datalogger in its cooldown and re-probes once it expires")
    return failed


async def test_datalogger_diagnostic_dropped_once_the_inverter_leaves_the_rotation():
    """An inverter that is no longer polled is not reported for ever, since no request will clear it."""
    failed = False
    sn = "INV001"
    api = _quota_api(now=datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC))
    api.inverter_sn = [sn]
    api.note_datalogger_offline(sn, solis_module.SOLIS_API_CODE_DATALOGGER_ABNORMAL)

    message = api.health_message()
    if not message or sn not in message:
        print("ERROR: expected the health message to name {} while it is polled, got {}".format(sn, message))
        failed = True

    # Dropped by discovery, or removed from the inverter_sn setting
    api.inverter_sn = []
    if api.health_message() is not None:
        print("ERROR: an inverter no longer polled should not be reported, got {}".format(api.health_message()))
        failed = True

    if not failed:
        print("PASSED: the datalogger diagnostic only covers inverters still being polled")
    return failed


async def test_datalogger_diagnostic_cleared_by_an_unrelated_failure_after_its_cooldown():
    """Once the cooldown has expired, a re-probe failing for another reason stops the datalogger being blamed.

    The diagnostic outlasts the cooldown until a request succeeds, so without this an HTTP error or an
    unrelated API code on the re-probe - a SolisCloud outage, say - would still be reported as the
    datalogger returning data abnormally.
    """
    failed = False
    sn = "INV001"
    payload = {"inverterSn": sn, "cid": SOLIS_CID_BATTERY_OVER_DISCHARGE_SOC}
    unrelated_failures = (
        ("an HTTP 500", _FakeResponse(status=500, payload={"error": "Internal Server Error"})),
        ("an unrelated API code", _FakeResponse(status=200, payload={"code": "1", "msg": "System error"})),
    )
    for description, response in unrelated_failures:
        api = _quota_api(now=datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC))
        api.inverter_sn = [sn]
        api.note_datalogger_offline(sn, solis_module.SOLIS_API_CODE_DATALOGGER_ABNORMAL)
        api.session = _RecordingSession(response)

        # Inside the cooldown it changes nothing
        api._test_now_utc_exact = datetime(2026, 9, 7, 12, 5, 0, tzinfo=UTC)
        try:
            await api._execute_request(SOLIS_READ_ENDPOINT, payload)
        except solis_module.SolisAPIError:
            pass
        message = api.health_message() or ""
        if not api.datalogger_offline(sn) or "B0600" not in message:
            print("ERROR: {} inside the cooldown should leave it and its reason alone, got {}".format(description, message))
            failed = True

        # After it expires the datalogger is no longer the latest explanation
        api._test_now_utc_exact = datetime(2026, 9, 7, 12, 20, 0, tzinfo=UTC)
        try:
            await api._execute_request(SOLIS_READ_ENDPOINT, payload)
        except solis_module.SolisAPIError:
            pass
        if api.health_message() is not None or sn in api.datalogger_cooldown_code:
            print("ERROR: {} after the cooldown should clear the datalogger diagnostic, got {}".format(description, api.health_message()))
            failed = True

    if not failed:
        print("PASSED: an unrelated failure after the cooldown clears the datalogger diagnostic")
    return failed


async def test_datalogger_reason_follows_the_latest_refusal():
    """A refusal inside the cooldown updates the reported reason without extending the cooldown or re-logging."""
    failed = False
    sn = "INV001"
    api = _quota_api(now=datetime(2026, 9, 7, 12, 0, 0, tzinfo=UTC))
    api.inverter_sn = [sn]
    api.note_datalogger_offline(sn, solis_module.SOLIS_API_CODE_DATALOGGER_OFFLINE)
    resume_at = api.datalogger_offline_until[sn]

    # The refusals turn from B0115 into B0600 part way through the cooldown
    api._test_now_utc_exact = datetime(2026, 9, 7, 12, 5, 0, tzinfo=UTC)
    api.note_datalogger_offline(sn, solis_module.SOLIS_API_CODE_DATALOGGER_ABNORMAL)

    message = api.health_message() or ""
    if "B0600" not in message or "offline" in message:
        print("ERROR: expected the health message to report the latest refusal, B0600, got {}".format(message))
        failed = True
    if api.datalogger_offline_until[sn] != resume_at:
        print("ERROR: a refusal inside the cooldown must not extend it, got {} instead of {}".format(api.datalogger_offline_until[sn], resume_at))
        failed = True
    pause_logs = [m for m in api.log_messages if "pausing its reads" in m]
    if len(pause_logs) != 1:
        print("ERROR: the pause should be logged once, got {}".format(pause_logs))
        failed = True

    if not failed:
        print("PASSED: the reported reason follows the latest refusal")
    return failed


async def test_discovery_cache_lets_a_restart_configure_without_the_api():
    """A restart while the allowance is gone still binds load_today, from the cached fleet.

    Discovery is the first thing a restart does and the first thing an exhausted allowance refuses,
    which leaves no serial numbers to build entity names from - so automatic_config() never ran and
    fetch_sensor_data raised ValueError every cycle (issue #5087).
    """
    failed = False
    sn = "INV001"
    storage = _FakeStorage({("solis", "discovery"): {"inverter_sn": [sn], "inverter_details": {sn: {"batteryHealthSoh": "98"}}}})
    api = _storage_api(storage)

    async def mock_get_inverter_list_refused():
        """Discovery fails the way an exhausted daily allowance makes it fail."""
        raise solis_module.SolisAPIError("quota", response_code="R0000")

    api.get_inverter_list = mock_get_inverter_list_refused

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)

    if api.inverter_sn != [sn]:
        print("ERROR: expected the cached inverter list to be restored, got {}".format(api.inverter_sn))
        failed = True
    if api.automatic_config_calls != 1:
        print("ERROR: auto-config should run from the cached fleet, got {} calls".format(api.automatic_config_calls))
        failed = True
    fallback_logs = [m for m in api.log_messages if "falling back to" in m]
    if not fallback_logs:
        print("ERROR: expected a log line naming the fallback, got {}".format(api.log_messages))
        failed = True

    if not failed:
        print("PASSED: a restart with no API access configures from the cached inverter list")
    return failed


def _tou_mode_api(storage, sn, tou_reads, slot_read_failures=0):
    """Return a run() API with storage whose CID 6798 reads follow tou_reads, a list of values or None (a timed-out read) used in turn.

    The first slot_read_failures reads of the V2 slot registers fail, as a timeout does.

    The real is_tou_v2_mode() is bound in place of MockSolisAPI's, so the mode comes from the cached register.
    """
    api = _storage_api(storage)
    api.configured_inverter_sn = [sn]
    api.is_tou_v2_mode = SolisAPI.is_tou_v2_mode.__get__(api)

    async def mock_get_inverter_list():
        """Discovery finds the one inverter."""
        return [{"sn": sn}]

    async def mock_poll_inverter_data(inverter_sn, cids, batch=True):
        """Answer CID 6798 from tou_reads, failing the way a timeout does (cache left alone) for None."""
        api.poll_inverter_data_calls.append((inverter_sn, cids))
        if cids == [SOLIS_CID_TOU_V2_MODE]:
            value = tou_reads.pop(0)
            if value is None:
                return False
            api.cached_values.setdefault(inverter_sn, {})[SOLIS_CID_TOU_V2_MODE] = value
        if cids == SOLIS_CID_LIST_TOU_V2 and failures_left[0] > 0:
            failures_left[0] -= 1
            return False
        return True

    failures_left = [slot_read_failures]
    api.get_inverter_list = mock_get_inverter_list
    api.poll_inverter_data = mock_poll_inverter_data
    return api


async def test_failed_tou_mode_read_is_retried_and_saved():
    """A TOU mode read that times out at startup is polled again, and a good read is saved.

    The flag was read once at startup with the result unchecked, so a timeout left a V2 inverter driven with
    V1 registers it ignores, and no charge or export ran until the next restart (two nights on one site).
    """
    failed = False
    print("\n=== Test: a failed TOU mode read is retried and saved ===")
    sn = "INV001"
    storage = _FakeStorage()
    api = _tou_mode_api(storage, sn, [None, None, "43605"])

    def tou_polls():
        """The CID 6798 reads made so far."""
        return [call for call in api.poll_inverter_data_calls if call[1] == [SOLIS_CID_TOU_V2_MODE]]

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
        if api.is_tou_v2_mode(sn):
            print("ERROR: with no read and nothing saved the mode should default to standard")
            failed = True
        if not any("Could not read the time of use mode of inverter {}, treating it as standard mode".format(sn) in m for m in api.log_messages):
            print("ERROR: expected a warning that the default is in use, got {}".format(api.log_messages))
            failed = True

        await api.run(60, False)
        if len(tou_polls()) != 1:
            print("ERROR: off the 5 minute boundary the TOU mode should not be polled, got {}".format(tou_polls()))
            failed = True

        await api.run(300, False)  # Times out again
        await api.run(600, False)  # Reads V2
        if len(tou_polls()) != 3:
            print("ERROR: expected the TOU mode polled at startup and on each 5 minute boundary until read, got {}".format(tou_polls()))
            failed = True
        if not api.is_tou_v2_mode(sn):
            print("ERROR: once read, the inverter should be in V2 mode")
            failed = True
        if storage.contents.get(("solis", "tou_v2_mode"), {}).get(sn, {}).get("value") != "43605":
            print("ERROR: expected the read TOU mode to be saved, got {}".format(storage.contents.get(("solis", "tou_v2_mode"))))
            failed = True
        if api.decode_time_windows_v2_calls != [sn] or (sn, SOLIS_CID_LIST_TOU_V2) not in api.poll_inverter_data_calls:
            print("ERROR: a change to V2 should re-read and decode the V2 slot registers, got decodes {}".format(api.decode_time_windows_v2_calls))
            failed = True

        await api.run(900, False)
        if len(tou_polls()) != 3:
            print("ERROR: once read, the TOU mode should not be polled again, got {}".format(tou_polls()))
            failed = True

    if not failed:
        print("PASSED: a failed TOU mode read is retried until it succeeds, and the result saved")
    return failed


async def test_saved_tou_mode_is_used_without_reading():
    """A TOU mode read under a day ago by an earlier run is used by a restart without reading CID 6798 again."""
    failed = False
    print("\n=== Test: a saved TOU mode is used without reading ===")
    sn = "INV001"
    storage = _FakeStorage({("solis", "tou_v2_mode"): {sn: {"value": "43605", "read_at": (datetime.now(UTC) - timedelta(hours=2)).isoformat()}}})
    api = _tou_mode_api(storage, sn, [])  # Any CID 6798 read would pop from an empty list and raise

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
        await api.run(300, False)

    tou_polls = [call for call in api.poll_inverter_data_calls if call[1] == [SOLIS_CID_TOU_V2_MODE]]
    if tou_polls:
        print("ERROR: a saved TOU mode should not be read again, got {}".format(tou_polls))
        failed = True
    if not api.is_tou_v2_mode(sn):
        print("ERROR: the saved V2 mode should be in use")
        failed = True
    if not any("Inverter {} is in Time of Use V2 mode".format(sn) in m for m in api.log_messages):
        print("ERROR: startup should report the saved V2 mode, got {}".format(api.log_messages))
        failed = True
    if api.decode_time_windows_v2_calls != [sn] or api.decode_time_windows_calls:
        print("ERROR: startup should decode the V2 slot registers once, got v2 {} v1 {}".format(api.decode_time_windows_v2_calls, api.decode_time_windows_calls))
        failed = True

    if not failed:
        print("PASSED: a saved TOU mode is used without reading it again")
    return failed


async def test_tou_mode_older_than_a_day_is_read_again():
    """A TOU mode read over a day ago is read again, keeping the old value in use until a read succeeds.

    This is what clears a wrong saved value, or picks up a firmware upgrade, without anyone touching storage.
    """
    failed = False
    print("\n=== Test: a TOU mode older than a day is read again ===")
    sn = "INV001"
    now = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    storage = _FakeStorage({("solis", "tou_v2_mode"): {sn: {"value": "43605", "read_at": (now - timedelta(hours=25)).isoformat()}}})
    api = _tou_mode_api(storage, sn, [None, "0", "0"])
    api._test_now_utc_exact = now

    def tou_polls():
        """The CID 6798 reads made so far."""
        return [call for call in api.poll_inverter_data_calls if call[1] == [SOLIS_CID_TOU_V2_MODE]]

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)  # The re-read times out
        if len(tou_polls()) != 1:
            print("ERROR: a TOU mode read over a day ago should be read again at startup, got {}".format(tou_polls()))
            failed = True
        if not api.is_tou_v2_mode(sn):
            print("ERROR: a failed re-read must keep the last value read in use")
            failed = True
        if not any("Could not re-read the time of use mode of inverter {}, keeping Time of Use V2 mode".format(sn) in m for m in api.log_messages):
            print("ERROR: expected a warning that the last value read is kept, got {}".format(api.log_messages))
            failed = True

        api.decode_time_windows_calls = []
        await api.run(300, False)  # The inverter now reports standard mode
        if api.is_tou_v2_mode(sn):
            print("ERROR: the newly read standard mode should replace the old V2 value")
            failed = True
        if api.decode_time_windows_calls != [sn]:
            print("ERROR: a change to standard mode should re-read and decode the V1 window register, got {}".format(api.decode_time_windows_calls))
            failed = True
        saved = storage.contents[("solis", "tou_v2_mode")][sn]
        if saved != {"value": "0", "read_at": now.isoformat()}:
            print("ERROR: expected the new value saved with its read time, got {}".format(saved))
            failed = True

        # A pod that stays up is read again once the value is a day old, and not before
        api._test_now_utc_exact = now + timedelta(hours=23)
        await api.run(600, False)
        if len(tou_polls()) != 2:
            print("ERROR: a TOU mode read under a day ago should not be read again, got {}".format(tou_polls()))
            failed = True
        api._test_now_utc_exact = now + timedelta(hours=24)
        await api.run(900, False)
        if len(tou_polls()) != 3:
            print("ERROR: a running pod should read the TOU mode again once it is a day old, got {}".format(tou_polls()))
            failed = True

    if not failed:
        print("PASSED: a TOU mode older than a day is read again, keeping the old value until a read succeeds")
    return failed


async def test_tou_mode_change_retries_a_failed_slot_register_read():
    """A TOU mode change whose slot register re-read fails is retried on the next 5 minute boundary until it decodes.

    The flag read marks the mode current, so without its own retry a failed re-read straight after it left the slots
    decoded in the old layout for the rest of the run, as the hourly poll only decodes on the first cycle.
    """
    failed = False
    print("\n=== Test: a TOU mode change retries a failed slot register read ===")
    sn = "INV001"
    storage = _FakeStorage()
    api = _tou_mode_api(storage, sn, [None, "43605"], slot_read_failures=1)

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)  # Flag read times out, standard mode assumed
        await api.run(300, False)  # Flag reads V2, the V2 slot register read fails
        if api.decode_time_windows_v2_calls:
            print("ERROR: a failed slot register read should not decode, got {}".format(api.decode_time_windows_v2_calls))
            failed = True
        if sn not in api.time_windows_reload_pending:
            print("ERROR: a failed slot register read after a mode change should stay pending")
            failed = True

        await api.run(600, False)  # The retry reads and decodes them
        if api.decode_time_windows_v2_calls != [sn]:
            print("ERROR: the retry should decode the V2 slot registers once, got {}".format(api.decode_time_windows_v2_calls))
            failed = True
        if sn in api.time_windows_reload_pending:
            print("ERROR: a decoded reload should no longer be pending")
            failed = True

        slot_polls = len([call for call in api.poll_inverter_data_calls if call[1] == SOLIS_CID_LIST_TOU_V2])
        await api.run(900, False)
        if len([call for call in api.poll_inverter_data_calls if call[1] == SOLIS_CID_LIST_TOU_V2]) != slot_polls:
            print("ERROR: once decoded, the slot registers should not be re-read for the mode change again")
            failed = True

    if not failed:
        print("PASSED: a TOU mode change retries a failed slot register read until it decodes")
    return failed


async def test_successful_tou_mode_read_is_not_polled_again():
    """A TOU mode read that succeeds at startup is saved and not polled again on the 5 minute grid."""
    failed = False
    print("\n=== Test: a successful TOU mode read is not polled again ===")
    sn = "INV001"
    storage = _FakeStorage()
    api = _tou_mode_api(storage, sn, ["43605"])

    with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
        await api.run(300, False)

    tou_polls = [call for call in api.poll_inverter_data_calls if call[1] == [SOLIS_CID_TOU_V2_MODE]]
    if len(tou_polls) != 1:
        print("ERROR: expected only the startup TOU mode read, got {}".format(tou_polls))
        failed = True
    saved = storage.contents.get(("solis", "tou_v2_mode"), {}).get(sn, {})
    if saved.get("value") != "43605" or not saved.get("read_at"):
        print("ERROR: expected the TOU mode to be saved with its read time, got {}".format(storage.contents.get(("solis", "tou_v2_mode"))))
        failed = True
    if any("Could not read the time of use mode" in m for m in api.log_messages):
        print("ERROR: a successful read should not warn, got {}".format(api.log_messages))
        failed = True

    if not failed:
        print("PASSED: a successful TOU mode read is saved and not polled again")
    return failed


async def test_successful_discovery_is_cached_and_session_reused():
    """A successful discovery is saved for next time, and startup retries reuse one ClientSession."""
    failed = False
    sn = "INV001"
    storage = _FakeStorage()
    api = _storage_api(storage)

    async def mock_get_inverter_list():
        """Discovery succeeds with one inverter."""
        return [{"sn": sn}]

    api.get_inverter_list = mock_get_inverter_list

    sessions = []

    def make_session(*args, **kwargs):
        """Record every ClientSession the startup path builds."""
        sessions.append(_FakeAiohttpSession())
        return sessions[-1]

    with patch.object(solis_module.aiohttp, "ClientSession", make_session), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
        await api.run(0, True)
        await api.run(60, True)

    saved = storage.contents.get(("solis", "discovery"))
    if not saved or saved.get("inverter_sn") != [sn]:
        print("ERROR: expected the discovered fleet to be cached, got {}".format(saved))
        failed = True
    if len(sessions) != 1:
        print("ERROR: a startup retry should reuse the session, {} were created".format(len(sessions)))
        failed = True

    if not failed:
        print("PASSED: discovery is cached and the startup retry reuses one session")
    return failed


async def test_run_recovers_from_junk_slot_registers():
    """Issue #5190: run() writes nothing from slot registers that read as junk at startup, and takes them from the next hourly poll that reads them"""
    print("\n=== Test: run() recovers from junk slot registers ===")
    v1_register = "62,62,02:00,05:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00,0,0,00:00,00:00,00:00,00:00"
    v2_registers = {cid: "0" for cid in SOLIS_CID_LIST_TOU_V2}
    v2_registers.update({cid: "00:00-00:00" for cid in SOLIS_CID_CHARGE_TIME + SOLIS_CID_DISCHARGE_TIME})
    v2_registers.update({SOLIS_CID_CHARGE_ENABLE_BASE: "1", SOLIS_CID_CHARGE_TIME[0]: "02:00-05:00", SOLIS_CID_CHARGE_CURRENT[0]: "62", SOLIS_CID_CHARGE_SOC_BASE: "90"})
    v1_registers = {SOLIS_CID_CHARGE_DISCHARGE_SETTINGS: v1_register}
    for mode, registers in (("43605", v2_registers), ("0", v1_registers)):
        sn = "INV001"
        api = _tou_mode_api(_FakeStorage(), sn, [mode] * 10)
        for name in ("write_time_windows_if_changed", "reset_charge_windows_if_needed", "decode_time_windows", "decode_time_windows_v2", "fetch_entity_data"):
            setattr(api, name, getattr(SolisAPI, name).__get__(api))
        tou_poll = api.poll_inverter_data
        readable = [False]

        async def poll(inverter_sn, cids, batch=True):
            """Fill the cache with this mode's slot registers, or with junk while they can't be read."""
            for cid in set(cids) & set(registers):
                junk = SOLIS_JUNK_READ if cid != SOLIS_CID_CHARGE_DISCHARGE_SETTINGS else v1_register.replace("62", "6_2")
                api.cached_values.setdefault(inverter_sn, {})[cid] = registers[cid] if readable[0] else junk
            return await tou_poll(inverter_sn, cids, batch)

        api.poll_inverter_data = poll
        with patch.object(solis_module.aiohttp, "ClientSession", return_value=_FakeAiohttpSession()), patch.object(solis_module.aiohttp, "ClientTimeout", return_value=None):
            await api.run(0, True)
            assert api.is_tou_v2_mode(sn) == (mode == "43605")
            await api.run(60, False)
            readable[0] = True
            await api.run(3600, False)
        slot_writes = [call for call in api.read_and_write_cid_calls if call["cid"] in registers]
        assert slot_writes == [], (mode, slot_writes)
        slot = api.charge_discharge_time_windows[sn][1]
        assert (slot["charge_enable"], slot["charge_start_time"], slot["charge_end_time"], slot["charge_current"]) == (1, "02:00", "05:00", 62.0), (mode, slot)
    print("PASSED: run() recovers from junk slot registers")
    return False
