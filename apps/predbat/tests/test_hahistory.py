# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import array
import pytz
from datetime import datetime, timedelta
from types import SimpleNamespace
from ha import HAHistory, EntityHistory
from predbat import PredBat
from utils import minute_data, str2time
from tests.test_infra import run_async

FIVE_MINUTE_ENTRIES_PER_DAY = 1440 // 5


class MockComponents:
    """Mock components registry"""

    def __init__(self):
        self.components = {}

    def get_component(self, name):
        return self.components.get(name, None)

    def register_component(self, name, component):
        self.components[name] = component


class MockHAInterface:
    """Mock HAInterface for testing HAHistory"""

    def __init__(self):
        self.history_data = {}  # entity_id -> list of history entries
        self.get_history_calls = []  # Track calls for verification

    def get_history(self, entity_id, now, days=30, from_time=None):
        """Mock get_history method"""
        self.get_history_calls.append({"entity_id": entity_id, "now": now, "days": days, "from_time": from_time})

        # Return mock history data if available
        if entity_id in self.history_data:
            history = self.history_data[entity_id]
            # Filter by from_time if provided
            if from_time:
                history = [entry for entry in history if str2time(entry.get("last_updated", "")) > from_time]
            # Else filter by days
            else:
                num_entries = days * FIVE_MINUTE_ENTRIES_PER_DAY
                history = history[-num_entries:]
            return [history] if history else None
        return None

    def add_mock_history(self, entity_id, history_list):
        """Add mock history data for an entity"""
        self.history_data[entity_id] = history_list


class MockBase:
    """Mock base class for HAHistory testing"""

    def __init__(self):
        self.components = MockComponents()
        self.log_messages = []
        self.local_tz = pytz.timezone("Europe/London")
        self.last_success_timestamp = None
        self.prefix = "predbat"
        self.args = {}

    def log(self, message):
        """Log messages for test verification"""
        self.log_messages.append(message)

    def call_notify(self, message):
        """Mock notify method"""
        self.log_messages.append("Alert: " + message)


def create_mock_history(entity_id, days=30, step_minutes=5, start_time=None):
    """Create realistic history data for an entity"""
    history = []
    if start_time is None:
        start_time = datetime.now(pytz.UTC) - timedelta(days=days)

    total_entries = int(days * 24 * 60 / step_minutes)
    for count in range(total_entries):
        point = start_time + timedelta(minutes=count * step_minutes)
        history.append(
            {
                "state": str(count * 0.1),
                "last_updated": point.strftime("%Y-%m-%dT%H:%M:%S.%f%z"),
                "attributes": {"unit_of_measurement": "kWh", "friendly_name": f"Test {entity_id}", "device_class": "energy"},
            }
        )

    return history


def test_hahistory_initialize(my_predbat=None):
    """Test HAHistory initialization"""
    print("\n=== Testing HAHistory initialize() ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Verify initialisation
    if not isinstance(ha_history.history_entities, dict):
        print("ERROR: history_entities should be a dict")
        failed += 1
    elif len(ha_history.history_entities) != 0:
        print("ERROR: history_entities should be empty after initialisation")
        failed += 1
    else:
        print("✓ history_entities initialised correctly")

    if not isinstance(ha_history.history_data, dict):
        print("ERROR: history_data should be a dict")
        failed += 1
    elif len(ha_history.history_data) != 0:
        print("ERROR: history_data should be empty after initialisation")
        failed += 1
    else:
        print("✓ history_data initialised correctly")

    return failed


def test_hahistory_add_entity(my_predbat=None):
    """Test HAHistory add_entity() method"""
    print("\n=== Testing HAHistory add_entity() ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Test adding new entity
    ha_history.add_entity("sensor.battery", 30)
    if ha_history.history_entities.get("sensor.battery") != 30:
        print("ERROR: Failed to add new entity with 30 days")
        failed += 1
    else:
        print("✓ Added new entity with 30 days")

    # Test updating entity with fewer days (should not update)
    ha_history.add_entity("sensor.battery", 7)
    if ha_history.history_entities.get("sensor.battery") != 30:
        print("ERROR: Should not update entity to fewer days")
        failed += 1
    else:
        print("✓ Correctly kept maximum days (30)")

    # Test updating entity with more days (should update)
    ha_history.add_entity("sensor.battery", 60)
    if ha_history.history_entities.get("sensor.battery") != 60:
        print("ERROR: Failed to update entity to more days")
        failed += 1
    else:
        print("✓ Updated entity to more days (60)")

    # Test adding multiple entities
    ha_history.add_entity("sensor.solar", 14)
    ha_history.add_entity("sensor.grid", 7)
    if len(ha_history.history_entities) != 3:
        print("ERROR: Should have 3 entities tracked")
        failed += 1
    else:
        print("✓ Multiple entities tracked correctly")

    return failed


def test_hahistory_get_history_no_interface(my_predbat=None):
    """Test HAHistory get_history() when no HAInterface available"""
    print("\n=== Testing HAHistory get_history() with no HAInterface ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Try to get history without HAInterface registered
    result = ha_history.get_history("sensor.battery", days=30)

    if result is not None:
        print("ERROR: Should return None when no HAInterface")
        failed += 1
    else:
        print("✓ Returned None when no HAInterface")

    # Check for error log
    error_found = any("No HAInterface available" in msg for msg in mock_base.log_messages)
    if not error_found:
        print("ERROR: Should log error when no HAInterface")
        failed += 1
    else:
        print("✓ Logged error when no HAInterface")

    return failed


def test_hahistory_get_history_fetch_and_cache(my_predbat=None):
    """Test HAHistory get_history() fetching from HAInterface and caching"""
    print("\n=== Testing HAHistory get_history() fetch and cache ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Setup mock HAInterface
    mock_ha = MockHAInterface()
    mock_base.components.register_component("ha", mock_ha)

    # Create mock history data
    entity_id = "sensor.battery"
    mock_history = create_mock_history(entity_id, days=60)
    mock_ha.add_mock_history(entity_id, mock_history)

    length_30_days_history = 30 * FIVE_MINUTE_ENTRIES_PER_DAY
    length_60_days_history = 60 * FIVE_MINUTE_ENTRIES_PER_DAY

    # Test 1: Fetch history (tracked=True, should cache)
    result = ha_history.get_history(entity_id, days=30, tracked=True)

    if result is None:
        print("ERROR: Should return history data")
        failed += 1
    elif len(result) != 1:
        print("ERROR: Should return list with one element")
        failed += 1
    elif len(result[0]) != length_30_days_history:
        print(f"ERROR: Expected {len(mock_history)} entries, got {len(result[0])}")
        failed += 1
    else:
        print(f"✓ Fetched history with {len(result[0])} entries")

    # Verify entity was tracked
    if entity_id not in ha_history.history_entities:
        print("ERROR: Entity should be tracked")
        failed += 1
    elif ha_history.history_entities[entity_id] != 30:
        print("ERROR: Entity should be tracked with 30 days")
        failed += 1
    else:
        print("✓ Entity tracked correctly")

    # Verify data was cached
    if entity_id not in ha_history.history_data:
        print("ERROR: History should be cached")
        failed += 1
    else:
        print("✓ History cached correctly")

    # Test 2: Get from cache (should not call HAInterface again)
    initial_call_count = len(mock_ha.get_history_calls)
    ha_history.get_history(entity_id, days=30, tracked=True)

    if len(mock_ha.get_history_calls) != initial_call_count:
        print("ERROR: Should use cache, not call HAInterface again")
        failed += 1
    else:
        print("✓ Used cache instead of fetching again")

    # Test 3: Request more days (should fetch again)
    ha_history.get_history(entity_id, days=60, tracked=True)
    if len(mock_ha.get_history_calls) == initial_call_count:
        print("ERROR: Should fetch when requesting more days")
        failed += 1
    else:
        print("✓ Fetched when requesting more days")

    # Verify entity tracking was updated
    if ha_history.history_entities[entity_id] != 60:
        print("ERROR: Entity tracking should be updated to 60 days")
        failed += 1
    else:
        print("✓ Entity tracking updated to 60 days")

    # Test 4: Request more days again - cache should have them populated
    result4 = ha_history.get_history(entity_id, days=60, tracked=True)
    if len(result4[0]) != length_60_days_history:
        print("ERROR: Cache did not correctly return 60 days")
        failed += 1
    else:
        print("✓ Cache correctly populated with longer history")

    sorted_result4 = sorted(result4[0], key=lambda x: x["last_updated"])
    if sorted_result4 != result4[0]:
        print("ERROR: Cache population did not correctly order entries when adding longer history")
        failed += 1
    else:
        print("✓ Cache order correct after adding longer history")

    return failed


def test_hahistory_get_history_untracked(my_predbat=None):
    """Test HAHistory get_history() with tracked=False"""
    print("\n=== Testing HAHistory get_history() untracked ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Setup mock HAInterface
    mock_ha = MockHAInterface()
    mock_base.components.register_component("ha", mock_ha)

    entity_id = "sensor.solar"
    mock_history = create_mock_history(entity_id, days=7)
    mock_ha.add_mock_history(entity_id, mock_history)

    # Fetch with tracked=False
    result = ha_history.get_history(entity_id, days=7, tracked=False)

    if result is None:
        print("ERROR: Should return history data")
        failed += 1
    else:
        print("✓ Fetched untracked history")

    # Verify entity was NOT tracked
    if entity_id in ha_history.history_entities:
        print("ERROR: Entity should not be tracked when tracked=False")
        failed += 1
    else:
        print("✓ Entity not tracked correctly")

    # Verify data was NOT cached
    if entity_id in ha_history.history_data:
        print("ERROR: History should not be cached when tracked=False")
        failed += 1
    else:
        print("✓ History not cached correctly")

    return failed


def test_hahistory_expand_from_7_to_30_days(my_predbat=None):
    """Test HAHistory get_history() correctly fetches full 30 days when only 7 days cached"""
    print("\n=== Testing HAHistory get_history() expand from 7 to 30 days ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    # Setup mock HAInterface
    mock_ha = MockHAInterface()
    mock_base.components.register_component("ha", mock_ha)

    # Create 30 days of mock history data available in the "backend"
    entity_id = "sensor.battery"
    mock_history_30_days = create_mock_history(entity_id, days=30)
    mock_ha.add_mock_history(entity_id, mock_history_30_days)

    length_7_days = 7 * FIVE_MINUTE_ENTRIES_PER_DAY
    length_30_days = 30 * FIVE_MINUTE_ENTRIES_PER_DAY

    # Step 1: First fetch only 7 days (simulate initial cache)
    print("\n  Step 1: Fetching 7 days to populate cache...")
    result_7 = ha_history.get_history(entity_id, days=7, tracked=True)

    if result_7 is None:
        print("ERROR: Should return 7 days of history")
        failed += 1
    elif len(result_7[0]) != length_7_days:
        print(f"ERROR: Expected {length_7_days} entries for 7 days, got {len(result_7[0])}")
        failed += 1
    else:
        print(f"✓ Fetched and cached 7 days ({len(result_7[0])} entries)")

    # Verify entity is tracked with 7 days
    if ha_history.history_entities.get(entity_id) != 7:
        print(f"ERROR: Entity should be tracked with 7 days, but has {ha_history.history_entities.get(entity_id)}")
        failed += 1
    else:
        print("✓ Entity tracked with 7 days")

    # Step 2: Now request 30 days (more than cached)
    print("\n  Step 2: Requesting 30 days (more than cached 7 days)...")
    initial_call_count = len(mock_ha.get_history_calls)
    result_30 = ha_history.get_history(entity_id, days=30, tracked=True)

    # Verify a new fetch occurred
    if len(mock_ha.get_history_calls) == initial_call_count:
        print("ERROR: Should fetch from HAInterface when requesting more days than cached")
        failed += 1
    else:
        print("✓ Correctly triggered new fetch from HAInterface")

    # Verify we got the FULL 30 days, not just 7
    if result_30 is None:
        print("ERROR: Should return 30 days of history")
        failed += 1
    elif len(result_30[0]) != length_30_days:
        print(f"ERROR: Expected {length_30_days} entries for 30 days, got {len(result_30[0])}")
        print(f"       This suggests only {len(result_30[0]) / FIVE_MINUTE_ENTRIES_PER_DAY:.1f} days were returned")
        failed += 1
    else:
        print(f"✓ Correctly returned FULL 30 days of history ({len(result_30[0])} entries)")

    # Verify entity tracking was updated to 30 days
    if ha_history.history_entities.get(entity_id) != 30:
        print(f"ERROR: Entity should be tracked with 30 days, but has {ha_history.history_entities.get(entity_id)}")
        failed += 1
    else:
        print("✓ Entity tracking updated to 30 days")

    # Verify the last fetch call requested 30 days
    last_call = mock_ha.get_history_calls[-1]
    if last_call["days"] != 30:
        print(f"ERROR: Last fetch should have requested 30 days, but requested {last_call['days']}")
        failed += 1
    else:
        print("✓ Fetch correctly requested 30 days from backend")

    # Step 3: Request 30 days again - should use cache now
    print("\n  Step 3: Requesting 30 days again (should use cache)...")
    cache_call_count = len(mock_ha.get_history_calls)
    result_30_again = ha_history.get_history(entity_id, days=30, tracked=True)

    if len(mock_ha.get_history_calls) != cache_call_count:
        print("ERROR: Should use cache when requesting same or fewer days")
        failed += 1
    else:
        print("✓ Correctly used cache for subsequent request")

    if len(result_30_again[0]) != length_30_days:
        print(f"ERROR: Cached result should still have {length_30_days} entries, got {len(result_30_again[0])}")
        failed += 1
    else:
        print("✓ Cache correctly returns full 30 days")

    return failed


def test_hahistory_update_entity_filter_attributes(my_predbat=None):
    """Test HAHistory update_entity() filters unwanted attributes"""
    print("\n=== Testing HAHistory update_entity() attribute filtering ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    entity_id = "sensor.battery"

    # Create history with attributes that should be filtered
    new_history = [
        {
            "state": "42.5",
            "last_updated": "2025-12-25T10:00:00.000000+00:00",
            "last_changed": "2025-12-25T10:00:00.000000+00:00",  # Should be filtered
            "entity_id": entity_id,  # Should be filtered
            "attributes": {
                "friendly_name": "Battery",  # Should be filtered
                "unit_of_measurement": "kWh",  # Should be filtered
                "icon": "mdi:battery",  # Should be filtered
                "device_class": "energy",  # Should be filtered
                "state_class": "measurement",  # Should be filtered
                "custom_attr": "keep_this",  # Should be kept
            },
        }
    ]

    ha_history.update_entity(entity_id, new_history)

    # Verify filtering
    if entity_id not in ha_history.history_data:
        print("ERROR: History should be stored")
        failed += 1
    else:
        entry = ha_history.history_data[entity_id][0]

        # Check filtered entry fields
        if "last_changed" in entry:
            print("ERROR: last_changed should be filtered")
            failed += 1
        if "entity_id" in entry:
            print("ERROR: entity_id should be filtered from entry")
            failed += 1

        # Check filtered attributes
        attrs = entry.get("attributes", {})
        if "friendly_name" in attrs:
            print("ERROR: friendly_name should be filtered")
            failed += 1
        if "unit_of_measurement" in attrs:
            print("ERROR: unit_of_measurement should be filtered")
            failed += 1
        if "icon" in attrs:
            print("ERROR: icon should be filtered")
            failed += 1
        if "device_class" in attrs:
            print("ERROR: device_class should be filtered")
            failed += 1
        if "state_class" in attrs:
            print("ERROR: state_class should be filtered")
            failed += 1

        # Check kept attributes
        if "custom_attr" not in attrs:
            print("ERROR: custom_attr should be kept")
            failed += 1
        elif attrs["custom_attr"] != "keep_this":
            print("ERROR: custom_attr value incorrect")
            failed += 1

        if failed == 0:
            print("✓ Attributes filtered correctly")

    return failed


def test_hahistory_update_entity_merge_new(my_predbat=None):
    """Test HAHistory update_entity() merges new entries"""
    print("\n=== Testing HAHistory update_entity() merge logic ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    entity_id = "sensor.battery"
    base_time = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)

    # Initial history
    initial_history = [
        {"state": "10", "last_updated": (base_time + timedelta(minutes=0)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},
        {"state": "20", "last_updated": (base_time + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},
        {"state": "30", "last_updated": (base_time + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},
    ]

    ha_history.update_entity(entity_id, initial_history)

    initial_count = len(ha_history.history_data[entity_id])
    if initial_count != 3:
        print(f"ERROR: Should have 3 initial entries, got {initial_count}")
        failed += 1
    else:
        print("✓ Initial history loaded correctly")

    # New history with overlapping and new entries
    new_history = [
        {"state": "30", "last_updated": (base_time + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},  # Duplicate
        {"state": "40", "last_updated": (base_time + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},  # New
        {"state": "50", "last_updated": (base_time + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%S.%f%z"), "attributes": {}},  # New
    ]

    ha_history.update_entity(entity_id, new_history)

    final_count = len(ha_history.history_data[entity_id])
    if final_count != 5:
        print(f"ERROR: Should have 5 entries after merge (3 old + 2 new), got {final_count}")
        failed += 1
    else:
        print("✓ New entries merged correctly")

    # Verify ordering (oldest to newest) - numeric states come back as floats from the columnar store
    states = [entry["state"] for entry in ha_history.history_data[entity_id]]
    expected_states = [10.0, 20.0, 30.0, 40.0, 50.0]
    if states != expected_states:
        print(f"ERROR: Expected states {expected_states}, got {states}")
        failed += 1
    else:
        print("✓ History maintained correct order")

    return failed


def test_hahistory_merge_drops_restamped_anchor(my_predbat=None):
    """Test a more-days merge replaces the record prune re-stamped at the cutoff with the fetched data"""
    print("\n=== Testing HAHistory update_entity() merge over a re-stamped prune anchor ===")
    failed = 0

    entity_id = "sensor.battery"
    base_time = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)
    cutoff = base_time + timedelta(days=2)

    def record(state, offset):
        """Build a history record stamped offset after base_time"""
        return {"state": state, "last_updated": (base_time + offset).isoformat(), "attributes": {}}

    # The cache missed the change to 5 a day in (a failed chunk), so prune re-stamps 7 at the cutoff,
    # and the refetch must not leave 7 asserted at the cutoff after the 5 it supplies
    full_history = [record("7", timedelta(0)), record("5", timedelta(days=1)), record("9", timedelta(days=3))]
    for label, cached, expected in [
        ("a cache that missed a change", [full_history[0], full_history[2]], [7.0, 5.0, 9.0]),
        ("a complete cache", full_history, [7.0, 5.0, 9.0]),
    ]:
        ha_history = HAHistory(MockBase())
        ha_history.initialize()
        ha_history.update_entity(entity_id, [dict(entry) for entry in cached])
        ha_history.history_data[entity_id].prune(cutoff.timestamp())
        ha_history.update_entity(entity_id, [dict(entry) for entry in full_history])
        states = [entry["state"] for entry in ha_history.history_data[entity_id]]
        if states != expected:
            print(f"ERROR: Merge over {label}: expected states {expected}, got {states}")
            failed += 1
        else:
            print(f"✓ Merge over {label} drops the re-stamped anchor")

    # A real record exactly on the cutoff is not a re-stamped anchor, so the merge keeps it
    ha_history = HAHistory(MockBase())
    ha_history.initialize()
    on_cutoff = [record("7", timedelta(0)), record("8", timedelta(days=2)), record("9", timedelta(days=3))]
    ha_history.update_entity(entity_id, [dict(entry) for entry in on_cutoff])
    ha_history.history_data[entity_id].prune(cutoff.timestamp())
    ha_history.update_entity(entity_id, [dict(entry) for entry in on_cutoff])
    states = [entry["state"] for entry in ha_history.history_data[entity_id]]
    if states != [7.0, 8.0, 9.0]:
        print(f"ERROR: Merge over a record on the cutoff: expected [7.0, 8.0, 9.0], got {states}")
        failed += 1
    else:
        print("✓ Merge keeps a real record that lands on the cutoff")

    return failed


def test_hahistory_prune_history(my_predbat=None):
    """Test HAHistory prune_history() removes old entries"""
    print("\n=== Testing HAHistory prune_history() ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    entity_id = "sensor.battery"
    now = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)

    # Create history spanning 60 days, offset so the cutoff falls between two records (#5456)
    history = create_mock_history(entity_id, days=60, step_minutes=60, start_time=now - timedelta(days=60, minutes=-7))
    ha_history.history_data[entity_id] = EntityHistory.from_records(history)
    ha_history.history_entities[entity_id] = 30  # Only keep 30 days

    initial_count = len(ha_history.history_data[entity_id])
    print(f"  Initial history entries: {initial_count}")

    # Prune to 30 days
    ha_history.prune_history(now)

    final_count = len(ha_history.history_data[entity_id])
    print(f"  After pruning: {final_count} entries")

    # Verify entries are within 30 days; the first holds the state in force at the cutoff, stamped there (#5456)
    cutoff_time = now - timedelta(days=30)
    for entry in ha_history.history_data[entity_id]:
        entry_time = str2time(entry["last_updated"])
        if entry_time < cutoff_time:
            print(f"ERROR: Found entry older than cutoff: {entry['last_updated']}")
            failed += 1
            break

    if failed == 0:
        print("✓ All entries within 30-day window")

    first_time = str2time(ha_history.history_data[entity_id][0]["last_updated"])
    if first_time != cutoff_time:
        print(f"ERROR: Expected the first entry at the cutoff {cutoff_time}, got {first_time}")
        failed += 1

    # Verify some entries were removed
    if final_count >= initial_count:
        print("ERROR: Expected entries to be removed")
        failed += 1
    else:
        print(f"✓ Pruned {initial_count - final_count} old entries")

    return failed


def test_hahistory_prune_empty_history(my_predbat=None):
    """Test HAHistory prune_history() with empty history"""
    print("\n=== Testing HAHistory prune_history() with empty history ===")
    failed = 0

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()

    entity_id = "sensor.battery"
    ha_history.history_data[entity_id] = EntityHistory()
    ha_history.history_entities[entity_id] = 30

    now = datetime.now(pytz.UTC)

    # Should not crash with empty history
    try:
        ha_history.prune_history(now)
        print("✓ Handled empty history without error")
    except Exception as e:
        print(f"ERROR: Exception with empty history: {e}")
        failed += 1

    return failed


def test_hahistory_run_first_call(my_predbat=None):
    """Test HAHistory run() method on first call"""
    print("\n=== Testing HAHistory run() first call ===")
    failed = 0

    async def run_test():
        mock_base = MockBase()
        ha_history = HAHistory(mock_base)
        ha_history.initialize()

        # Setup mock HAInterface
        mock_ha = MockHAInterface()
        mock_base.components.register_component("ha", mock_ha)

        # Add tracked entity
        entity_id = "sensor.battery"
        ha_history.add_entity(entity_id, 30)
        mock_history = create_mock_history(entity_id, days=30)
        mock_ha.add_mock_history(entity_id, mock_history)

        # Run with first=True
        result = await ha_history.run(seconds=0, first=True)

        if not result:
            print("ERROR: run() should return True on success")
            return 1

        # Verify startup log
        startup_log = any("Starting HAHistory" in msg for msg in mock_base.log_messages)
        if not startup_log:
            print("ERROR: Should log startup message")
            return 1
        else:
            print("✓ Logged startup message")

        # Verify history was fetched for tracked entity
        if len(mock_ha.get_history_calls) == 0:
            print("ERROR: Should fetch history on first run")
            return 1
        else:
            print(f"✓ Fetched history for {len(mock_ha.get_history_calls)} entity(ies)")

        # Verify history was cached
        if entity_id not in ha_history.history_data:
            print("ERROR: History should be cached")
            return 1
        else:
            print("✓ History cached correctly")

        return 0

    failed = run_async(run_test())
    return failed


def test_hahistory_run_no_ha_interface(my_predbat=None):
    """Test HAHistory run() returns False when no HAInterface"""
    print("\n=== Testing HAHistory run() with no HAInterface ===")
    failed = 0

    async def run_test():
        mock_base = MockBase()
        ha_history = HAHistory(mock_base)
        ha_history.initialize()

        # Run without HAInterface
        result = await ha_history.run(seconds=0, first=True)

        if result:
            print("ERROR: run() should return False when no HAInterface")
            return 1

        # Verify error log
        error_log = any("No HAInterface available" in msg for msg in mock_base.log_messages)
        if not error_log:
            print("ERROR: Should log error when no HAInterface")
            return 1
        else:
            print("✓ Returned False and logged error")

        return 0

    failed = run_async(run_test())
    return failed


def test_hahistory_run_periodic_update(my_predbat=None):
    """Test HAHistory run() periodic updates (2 minutes)"""
    print("\n=== Testing HAHistory run() periodic updates ===")
    failed = 0

    async def run_test():
        mock_base = MockBase()
        ha_history = HAHistory(mock_base)
        ha_history.initialize()

        # Setup mock HAInterface
        mock_ha = MockHAInterface()
        mock_base.components.register_component("ha", mock_ha)

        # Add tracked entity with existing history
        entity_id = "sensor.battery"
        base_time = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)
        initial_history = create_mock_history(entity_id, days=1, step_minutes=5, start_time=base_time - timedelta(days=1))

        ha_history.add_entity(entity_id, 30)
        ha_history.history_data[entity_id] = EntityHistory.from_records(initial_history)

        # Add new history to mock interface (simulating new data)
        new_history = create_mock_history(entity_id, days=1, step_minutes=5, start_time=base_time)
        mock_ha.add_mock_history(entity_id, new_history)

        # Run at 120 seconds (2 minutes) - should trigger update
        initial_call_count = len(mock_ha.get_history_calls)
        result = await ha_history.run(seconds=120, first=False)

        if not result:
            print("ERROR: run() should return True")
            return 1

        # Verify history was fetched
        if len(mock_ha.get_history_calls) <= initial_call_count:
            print("ERROR: Should fetch history at 2-minute interval")
            return 1
        else:
            print("✓ Fetched history at 2-minute interval")

        # Verify incremental fetch (with from_time)
        last_call = mock_ha.get_history_calls[-1]
        if last_call["from_time"] is None:
            print("ERROR: Should use from_time for incremental fetch")
            return 1
        else:
            print("✓ Used incremental fetch with from_time")

        return 0

    failed = run_async(run_test())
    return failed


def test_hahistory_run_hourly_prune(my_predbat=None):
    """Test HAHistory run() hourly pruning"""
    print("\n=== Testing HAHistory run() hourly pruning ===")
    failed = 0

    async def run_test():
        mock_base = MockBase()
        ha_history = HAHistory(mock_base)
        ha_history.initialize()

        # Setup mock HAInterface
        mock_ha = MockHAInterface()
        mock_base.components.register_component("ha", mock_ha)

        # Add entity with old history
        entity_id = "sensor.battery"
        now = datetime.now(pytz.UTC)
        history = create_mock_history(entity_id, days=60, step_minutes=60, start_time=now - timedelta(days=60))

        ha_history.add_entity(entity_id, 30)
        ha_history.history_data[entity_id] = EntityHistory.from_records(history)

        initial_count = len(ha_history.history_data[entity_id])

        # Run at 3600 seconds (1 hour) - should trigger prune
        result = await ha_history.run(seconds=3600, first=False)

        if not result:
            print("ERROR: run() should return True")
            return 1

        # Verify pruning log
        prune_log = any("Pruning history data" in msg for msg in mock_base.log_messages)
        if not prune_log:
            print("ERROR: Should log pruning message")
            return 1
        else:
            print("✓ Logged pruning message")

        # Verify entries were pruned
        final_count = len(ha_history.history_data[entity_id])
        if final_count >= initial_count:
            print("ERROR: Expected entries to be pruned")
            return 1
        else:
            print(f"✓ Pruned {initial_count - final_count} entries")

        return 0

    failed = run_async(run_test())
    return failed


def test_hahistory_run_no_update_timing(my_predbat=None):
    """Test HAHistory run() doesn't update at wrong timing"""
    print("\n=== Testing HAHistory run() timing logic ===")
    failed = 0

    async def run_test():
        mock_base = MockBase()
        ha_history = HAHistory(mock_base)
        ha_history.initialize()

        # Setup mock HAInterface
        mock_ha = MockHAInterface()
        mock_base.components.register_component("ha", mock_ha)

        # Add tracked entity
        entity_id = "sensor.battery"
        ha_history.add_entity(entity_id, 30)

        # Run at 60 seconds (not a 2-minute or 1-hour mark)
        result = await ha_history.run(seconds=60, first=False)

        if not result:
            print("ERROR: run() should return True")
            return 1

        # Verify NO history fetch occurred
        if len(mock_ha.get_history_calls) > 0:
            print("ERROR: Should not fetch history at 60 seconds")
            return 1
        else:
            print("✓ Correctly skipped update at non-trigger time")

        return 0

    failed = run_async(run_test())
    return failed


def test_entity_history_store(my_predbat=None):
    """Test the EntityHistory columnar store round-trip, exceptions, indexing and pruning"""
    print("\n=== Testing EntityHistory columnar store ===")
    failed = 0

    base_time = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)
    records = [
        {"state": "10.5", "last_updated": (base_time + timedelta(minutes=0)).isoformat(), "attributes": {}},
        {"state": "unknown", "last_updated": (base_time + timedelta(minutes=5)).isoformat(), "attributes": {}},
        {"state": "20.25", "last_updated": (base_time + timedelta(minutes=10)).isoformat(), "attributes": {"special": True}},
        {"state": "Charging", "last_updated": (base_time + timedelta(minutes=15)).isoformat(), "attributes": {}},
        {"state": "30", "last_updated": (base_time + timedelta(minutes=20)).isoformat(), "attributes": {}},
    ]

    store = EntityHistory.from_records(records)

    # Test 1: length and iteration
    if len(store) != 5:
        print(f"ERROR: Expected 5 records in store, got {len(store)}")
        failed += 1
    else:
        print("✓ Store holds all records")

    # Test 2: round-trip states - numeric become floats, non-numeric preserved exactly
    output = store.to_records()
    states = [entry["state"] for entry in output]
    expected = [10.5, "unknown", 20.25, "Charging", 30.0]
    if states != expected:
        print(f"ERROR: Expected states {expected}, got {states}")
        failed += 1
    else:
        print("✓ States round-trip correctly (numeric as float, non-numeric preserved)")

    # Test 3: round-trip timestamps parse back to the same instant
    times_in = [str2time(entry["last_updated"]) for entry in records]
    times_out = [str2time(entry["last_updated"]) for entry in output]
    if times_in != times_out:
        print(f"ERROR: Timestamps did not round-trip, in {times_in} out {times_out}")
        failed += 1
    else:
        print("✓ Timestamps round-trip to the same instant")

    # Test 4: attribute exceptions are preserved, shared attributes for the rest
    if output[2]["attributes"] != {"special": True}:
        print(f"ERROR: Expected exception attributes for record 2, got {output[2]['attributes']}")
        failed += 1
    elif output[0]["attributes"] != {} or output[4]["attributes"] != {}:
        print(f"ERROR: Expected empty shared attributes, got {output[0]['attributes']} and {output[4]['attributes']}")
        failed += 1
    else:
        print("✓ Attribute exceptions preserved, shared attributes returned for the rest")

    # Test 5: mutation of materialised records does not corrupt the store
    output[0]["state"] = "corrupted"
    output[0]["attributes"]["injected"] = True
    fresh = store.to_records()
    if fresh[0]["state"] != 10.5 or "injected" in fresh[0]["attributes"]:
        print(f"ERROR: Store was corrupted by mutating materialised records: {fresh[0]}")
        failed += 1
    else:
        print("✓ Materialised records are safe to mutate")

    # Test 6: indexing (including negative) and iteration match to_records
    if store[0]["state"] != 10.5 or store[-1]["state"] != 30.0 or [entry["state"] for entry in store] != expected:
        print(f"ERROR: Indexing/iteration mismatch: first {store[0]} last {store[-1]}")
        failed += 1
    else:
        print("✓ Indexing and iteration materialise records correctly")

    # Test 7: prune drops older records and their exceptions, but keeps the state in force at the
    # cutoff (the 10-minute record, with its attributes) re-stamped at the cutoff (#5456)
    cutoff_epoch = (base_time + timedelta(minutes=12)).timestamp()
    store.prune(cutoff_epoch)
    remaining = store.to_records()
    if [entry["state"] for entry in remaining] != [20.25, "Charging", 30.0]:
        print(f"ERROR: Expected [20.25, 'Charging', 30.0] after prune, got {[entry['state'] for entry in remaining]}")
        failed += 1
    elif str2time(remaining[0]["last_updated"]).timestamp() != cutoff_epoch:
        print(f"ERROR: Expected the kept record re-stamped at the cutoff, got {remaining[0]['last_updated']}")
        failed += 1
    elif remaining[0]["attributes"] != {"special": True}:
        print(f"ERROR: Expected the kept record to keep its attributes, got {remaining[0]['attributes']}")
        failed += 1
    elif store.state_exceptions and min(store.state_exceptions) < cutoff_epoch:
        print(f"ERROR: Prune left stale state exceptions: {store.state_exceptions}")
        failed += 1
    elif list(store.attribute_exceptions) != [cutoff_epoch]:
        print(f"ERROR: Expected only the kept record's attribute exception, got {store.attribute_exceptions}")
        failed += 1
    else:
        print("✓ Prune drops old records and stale exceptions, keeping the state in force at the cutoff")

    # Test 7b: a record exactly on the cutoff is the state in force there, so nothing older is kept
    store.prune((base_time + timedelta(minutes=15)).timestamp())
    remaining = [entry["state"] for entry in store.to_records()]
    if remaining != ["Charging", 30.0] or store.attribute_exceptions:
        print(f"ERROR: Expected ['Charging', 30.0] and no attribute exceptions after pruning on a record, got {remaining} {store.attribute_exceptions}")
        failed += 1
    else:
        print("✓ Prune on an exact record time keeps nothing older")

    # Test 7d: a non-numeric state in force at the cutoff keeps its value, not the 0.0 placeholder (#5456)
    switch_store = EntityHistory.from_records(
        [
            {"state": "on", "last_updated": base_time.isoformat(), "attributes": {}},
            {"state": "off", "last_updated": (base_time + timedelta(minutes=5)).isoformat(), "attributes": {}},
        ]
    )
    switch_store.prune((base_time + timedelta(minutes=10)).timestamp())
    remaining = [entry["state"] for entry in switch_store.to_records()]
    if remaining != ["off"]:
        print(f"ERROR: Expected ['off'] kept at the cutoff, got {remaining}")
        failed += 1
    else:
        print("✓ A non-numeric state in force at the cutoff is kept")

    # Test 7c: a rarely-changing sensor whose last change (a brief 'unavailable' blip) is older than
    # the cutoff keeps its current value, not just the blip (#5456)
    blip_store = EntityHistory.from_records(
        [
            {"state": "7.0", "last_updated": base_time.isoformat(), "attributes": {}},
            {"state": "unavailable", "last_updated": (base_time + timedelta(days=2)).isoformat(), "attributes": {}},
            {"state": "7.0", "last_updated": (base_time + timedelta(days=2, minutes=1)).isoformat(), "attributes": {}},
        ]
    )
    blip_cutoff = base_time + timedelta(days=3)
    blip_store.prune(blip_cutoff.timestamp())
    remaining = blip_store.to_records()
    if [entry["state"] for entry in remaining] != [7.0] or str2time(remaining[0]["last_updated"]) != blip_cutoff:
        print(f"ERROR: Expected [7.0] stamped at the cutoff, got {remaining}")
        failed += 1
    else:
        print("✓ A sensor with no change since the cutoff keeps its current value")

    # Test 8: records without a valid last_updated are not stored
    bad_store = EntityHistory.from_records([{"state": "1"}, {"state": "2", "last_updated": "junk"}, {"state": "3", "last_updated": base_time.isoformat()}])
    if len(bad_store) != 1:
        print(f"ERROR: Expected 1 valid record stored, got {len(bad_store)}")
        failed += 1
    else:
        print("✓ Records without a valid last_updated are dropped")

    return failed


class ScriptedHAInterface:
    """HAInterface stand-in whose get_history answer is set per entity: [[]] is a read that found nothing, None a read that failed"""

    def __init__(self):
        self.answers = {}
        self.get_history_calls = []

    def get_history(self, entity_id, now, days=30, from_time=None):
        """Record the call and return the scripted answer"""
        self.get_history_calls.append({"entity_id": entity_id, "now": now, "days": days, "from_time": from_time})
        answer = self.answers.get(entity_id, None)
        return answer(from_time) if callable(answer) else answer


def test_hahistory_empty_vs_failed_reads(my_predbat=None):
    """An empty history read is cached and rechecked every HISTORY_EMPTY_RECHECK_SECONDS from the last check; a failed read is never cached"""
    from ha import HISTORY_EMPTY_RECHECK_SECONDS, HISTORY_REFRESH_OVERLAP_SECONDS

    print("\n=== Testing HAHistory empty vs failed reads ===")
    failed = 0

    def check(condition, message):
        """Count and report one expectation"""
        nonlocal failed
        if condition:
            print("✓ " + message)
        else:
            print("ERROR: " + message)
            failed += 1

    def calls_for(ha, entity_id):
        """The interface calls made for one entity"""
        return [call for call in ha.get_history_calls if call["entity_id"] == entity_id]

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()
    ha = ScriptedHAInterface()
    mock_base.components.register_component("ha", ha)

    empty_id = "binary_sensor.predbat_rate_override_import"
    failing_id = "binary_sensor.saving_session"
    ha.answers[empty_id] = [[]]
    ha.answers[failing_id] = None

    # A read that worked and found nothing is cached as empty
    result = ha_history.get_history(empty_id, days=11)
    check(result == [[]], "empty read answers [[]]")
    check(empty_id in ha_history.history_data and len(ha_history.history_data[empty_id]) == 0, "empty read creates an empty store")
    check(empty_id in ha_history.history_checked, "empty read records when it was checked")
    result = ha_history.get_history(empty_id, days=11)
    check(result == [[]] and len(calls_for(ha, empty_id)) == 1, "a second read of an empty entity is a cache hit")
    check(ha_history.get_history(empty_id, days=2, tracked=False) == [[]] and len(calls_for(ha, empty_id)) == 1, "an untracked read of a cached empty entity is a cache hit too")
    ha_history.get_history(empty_id, days=20)
    check(len(calls_for(ha, empty_id)) == 2, "asking for more days than were checked reads again")

    # A read that failed is not cached, so it is asked again
    result = ha_history.get_history(failing_id, days=11)
    check(result is None, "failed read answers None")
    check(failing_id not in ha_history.history_data and failing_id not in ha_history.history_checked, "failed read caches nothing")
    ha_history.get_history(failing_id, days=11)
    check(len(calls_for(ha, failing_id)) == 2, "a failed read is tried again")

    # An untracked empty read caches nothing
    untracked_id = "binary_sensor.untracked"
    ha.answers[untracked_id] = [[]]
    ha_history.get_history(untracked_id, days=2, tracked=False)
    check(untracked_id not in ha_history.history_data and untracked_id not in ha_history.history_checked, "untracked empty read caches nothing")

    async def refresh():
        """One 2-minute refresh"""
        return await ha_history.run(seconds=120, first=False)

    # The refresh leaves a freshly checked empty entity alone, and keeps asking for a failed one
    ha.get_history_calls = []
    run_async(refresh())
    check(calls_for(ha, empty_id) == [], "refresh skips an empty entity checked under HISTORY_EMPTY_RECHECK_SECONDS ago")
    failing_calls = calls_for(ha, failing_id)
    check(len(failing_calls) == 1 and failing_calls[0]["from_time"] is None, "refresh re-reads the whole window of a failed entity")
    check(failing_id not in ha_history.history_data, "a refresh that fails caches nothing")

    # Once the recheck is due, only the time since the last check (less the overlap) is read
    checked_epoch = ha_history.history_checked[empty_id] - HISTORY_EMPTY_RECHECK_SECONDS - 60
    ha_history.history_checked[empty_id] = checked_epoch
    ha.get_history_calls = []
    run_async(refresh())
    empty_calls = calls_for(ha, empty_id)
    check(len(empty_calls) == 1, "refresh rechecks an empty entity once the recheck is due")
    if empty_calls:
        from_time = empty_calls[0]["from_time"]
        check(from_time is not None and abs(from_time.timestamp() - (checked_epoch - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1, "recheck reads from the last check less the overlap")
    check(ha_history.history_checked[empty_id] > checked_epoch, "an empty recheck moves the check time on")

    # A failed recheck leaves the check time where it was, so the next refresh asks again for the same span
    checked_epoch = ha_history.history_checked[empty_id] - HISTORY_EMPTY_RECHECK_SECONDS - 60
    ha_history.history_checked[empty_id] = checked_epoch
    ha.answers[empty_id] = None
    ha.get_history_calls = []
    run_async(refresh())
    run_async(refresh())
    empty_calls = calls_for(ha, empty_id)
    check(len(empty_calls) == 2, "a failed recheck is asked again on the next refresh")
    check(ha_history.history_checked[empty_id] == checked_epoch, "a failed recheck does not move the check time")
    check(all(abs(call["from_time"].timestamp() - (checked_epoch - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1 for call in empty_calls), "a failed recheck keeps reading from the same point")
    check(ha_history.get_history(empty_id, days=11) == [[]], "the entity is still served as empty from the cache meanwhile")

    # A recheck that finds history makes it an ordinary store, refreshed from its last record
    event_time = datetime.now(pytz.UTC) - timedelta(minutes=5)
    ha.answers[empty_id] = [[{"state": "on", "last_updated": event_time.isoformat(), "attributes": {}}]]
    ha.get_history_calls = []
    run_async(refresh())
    check(len(ha_history.history_data[empty_id]) == 1, "a recheck that finds a record stores it")
    check(ha_history.history_checked.get(empty_id, 0) > checked_epoch, "a recheck that finds a record moves the check time on")
    check(ha_history.get_history(empty_id, days=11)[0][0]["state"] == "on", "the found record is served from the cache")
    ha.get_history_calls = []
    run_async(refresh())
    empty_calls = calls_for(ha, empty_id)
    check(len(empty_calls) == 1 and empty_calls[0]["from_time"] is not None and abs(empty_calls[0]["from_time"].timestamp() - event_time.timestamp()) < 1, "it is then refreshed from its last record")

    # The refresh's own first read of a tracked entity caches an empty answer too
    late_id = "binary_sensor.added_later"
    ha_history.add_entity(late_id, 3)
    ha.answers[late_id] = [[]]
    ha.get_history_calls = []
    run_async(refresh())
    check(late_id in ha_history.history_checked and len(ha_history.history_data[late_id]) == 0, "an empty first read in the refresh is cached")

    return failed


class FixedComponentClock:
    """A component clock whose time is set by the test"""

    def __init__(self, when):
        self.when = when

    def time(self):
        """Seconds since the epoch"""
        return self.when.timestamp()

    def monotonic(self):
        """Monotonic seconds"""
        return self.when.timestamp()

    async def sleep(self, seconds):
        """No waiting"""


def test_hahistory_clock(my_predbat=None):
    """History is stamped, refreshed and pruned on the component clock; without one the wall clock is used"""
    from ha import HISTORY_REFRESH_OVERLAP_SECONDS

    print("\n=== Testing HAHistory component clock ===")
    failed = 0

    def check(condition, message):
        """Count and report one expectation"""
        nonlocal failed
        if condition:
            print("✓ " + message)
        else:
            print("ERROR: " + message)
            failed += 1

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()
    ha = ScriptedHAInterface()
    mock_base.components.register_component("ha", ha)
    entity_id = "sensor.clocked"

    async def refresh(seconds=120):
        """One refresh pass"""
        return await ha_history.run(seconds=seconds, first=False)

    # No component clock: the wall clock, timezone-aware in the local timezone
    before = datetime.now(mock_base.local_tz)
    now = ha_history._now()
    after = datetime.now(mock_base.local_tz)
    check(before <= now <= after and now.tzinfo is not None, "_now() is the wall clock when no component clock is set")

    # A component clock well behind the wall clock stamps the check time of a full read
    fixed = mock_base.local_tz.localize(datetime(2026, 3, 1, 12, 0, 0))
    mock_base.component_clock = FixedComponentClock(fixed)
    check(ha_history._now() == fixed and ha_history._now().tzinfo is not None, "_now() is the component clock's time, timezone-aware")
    first_record = fixed - timedelta(hours=2)
    ha.answers[entity_id] = [[{"state": "1", "last_updated": first_record.isoformat(), "attributes": {}}]]
    ha_history.get_history(entity_id, days=1)
    check(ha.get_history_calls[-1]["now"] == fixed, "a full read is made at the clock's time")
    check(ha_history.history_checked.get(entity_id) == fixed.timestamp(), "history_checked is stamped with the clock's time")

    # The refresh window starts from the clock's earlier check less the overlap
    later = fixed + timedelta(minutes=30)
    mock_base.component_clock = FixedComponentClock(later)
    ha.answers[entity_id] = lambda from_time: [[{"state": "1", "last_updated": from_time.isoformat(), "attributes": {}}]]
    run_async(refresh())
    call = ha.get_history_calls[-1]
    check(call["now"] == later, "a refresh is made at the clock's time")
    check(abs(call["from_time"].timestamp() - (fixed.timestamp() - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1, "the refresh window starts at the earlier check less the overlap")
    check(ha_history.history_checked[entity_id] == later.timestamp(), "a refresh stamps history_checked with the clock's time")

    even_later = later + timedelta(minutes=1)
    mock_base.component_clock = FixedComponentClock(even_later)
    run_async(refresh())
    call = ha.get_history_calls[-1]
    check(abs(call["from_time"].timestamp() - (later.timestamp() - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1, "the next window starts at the clock's earlier check minus the overlap")
    check(ha_history.history_checked[entity_id] == even_later.timestamp(), "history_checked follows the clock")

    # The hourly prune ages history from the component clock, not the wall clock
    prune_base = MockBase()
    prune_history = HAHistory(prune_base)
    prune_history.initialize()
    prune_ha = ScriptedHAInterface()
    prune_base.components.register_component("ha", prune_ha)
    prune_base.component_clock = FixedComponentClock(fixed)
    prune_ha.answers[entity_id] = None
    prune_history.add_entity(entity_id, 1)
    old_enough = fixed - timedelta(hours=20)  # inside the clock's day, far outside the wall-clock day
    recent = fixed - timedelta(hours=1)
    prune_history.update_entity(
        entity_id,
        [
            {"state": "1", "last_updated": old_enough.isoformat(), "attributes": {}},
            {"state": "2", "last_updated": recent.isoformat(), "attributes": {}},
        ],
        checked_time=fixed,
    )
    run_async(prune_history.run(seconds=60 * 60, first=False))
    kept = len(prune_history.history_data[entity_id])
    check(kept == 2, "the prune keeps history inside the clock's window even though the wall clock would drop it, got {}".format(kept))

    return failed


def test_hahistory_untracked_empty_cache(my_predbat=None):
    """An untracked read of an entity passed to allow_empty_cache that finds nothing is answered [[]] from a cache for its recheck (HISTORY_EMPTY_RECHECK_SECONDS by default); other untracked reads are not cached"""
    from ha import HISTORY_EMPTY_RECHECK_SECONDS

    print("\n=== Testing HAHistory untracked empty cache ===")
    failed = 0

    def check(condition, message):
        """Count and report one expectation"""
        nonlocal failed
        if condition:
            print("✓ " + message)
        else:
            print("ERROR: " + message)
            failed += 1

    def calls_for(ha, entity_id):
        """The interface calls made for one entity"""
        return [call for call in ha.get_history_calls if call["entity_id"] == entity_id]

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()
    ha = ScriptedHAInterface()
    mock_base.components.register_component("ha", ha)

    event_id = "binary_sensor.predbat_rate_override_export"
    chart_id = "sensor.chart_only"
    ha.answers[event_id] = [[]]
    ha.answers[chart_id] = [[]]
    ha_history.allow_empty_cache(event_id)

    # An opted-in entity found empty is answered from the cache, without becoming tracked
    check(ha_history.get_history(event_id, days=2, tracked=False) == [[]], "an empty untracked read answers [[]]")
    check(ha_history.get_history(event_id, days=2, tracked=False) == [[]] and len(calls_for(ha, event_id)) == 1, "a second untracked read of an opted-in empty entity is a cache hit")
    check(event_id not in ha_history.history_entities and event_id not in ha_history.history_data, "the cache does not make the entity tracked")
    check(ha_history.get_history(event_id, days=1, tracked=False) == [[]] and len(calls_for(ha, event_id)) == 1, "a read over fewer days is a cache hit")
    ha_history.get_history(event_id, days=9, tracked=False)
    check(len(calls_for(ha, event_id)) == 2, "a read over more days than were checked reads again")
    check(ha_history.untracked_empty[event_id][1] == 9, "the cache then covers the longer read")

    # Once the recheck is due it is read again
    checked_epoch, checked_days = ha_history.untracked_empty[event_id]
    ha_history.untracked_empty[event_id] = (checked_epoch - HISTORY_EMPTY_RECHECK_SECONDS - 60, checked_days)
    ha_history.get_history(event_id, days=2, tracked=False)
    check(len(calls_for(ha, event_id)) == 3, "an expired empty entry is read again")

    # A read that finds history drops the empty entry, so the history is never hidden
    event_time = datetime.now(pytz.UTC) - timedelta(minutes=5)
    ha.answers[event_id] = [[{"state": "on", "last_updated": event_time.isoformat(), "attributes": {}}]]
    ha_history.untracked_empty[event_id] = (checked_epoch - HISTORY_EMPTY_RECHECK_SECONDS - 60, checked_days)
    result = ha_history.get_history(event_id, days=2, tracked=False)
    check(result and result[0] and result[0][0]["state"] == "on", "a read that finds a record returns it")
    check(event_id not in ha_history.untracked_empty, "a read that finds a record drops the empty entry")
    ha_history.get_history(event_id, days=2, tracked=False)
    check(len(calls_for(ha, event_id)) == 5, "with history, each untracked read goes to the store as before")

    # A failed read caches nothing
    failing_id = "binary_sensor.saving_session_failing"
    ha.answers[failing_id] = None
    ha_history.allow_empty_cache(failing_id)
    check(ha_history.get_history(failing_id, days=2, tracked=False) is None, "a failed read answers None")
    ha_history.get_history(failing_id, days=2, tracked=False)
    check(len(calls_for(ha, failing_id)) == 2 and failing_id not in ha_history.untracked_empty, "a failed read is not cached, so it is tried again")

    # A caller can ask for a longer recheck than the default, for reads further apart than HISTORY_EMPTY_RECHECK_SECONDS
    slow_id = "binary_sensor.predbat_rate_override_import"
    slow_recheck = HISTORY_EMPTY_RECHECK_SECONDS * 2
    ha.answers[slow_id] = [[]]
    ha_history.allow_empty_cache(slow_id, recheck_seconds=slow_recheck)
    ha_history.get_history(slow_id, days=2, tracked=False)
    checked_epoch, checked_days = ha_history.untracked_empty[slow_id]
    ha_history.untracked_empty[slow_id] = (checked_epoch - HISTORY_EMPTY_RECHECK_SECONDS - 60, checked_days)
    check(ha_history.get_history(slow_id, days=2, tracked=False) == [[]] and len(calls_for(ha, slow_id)) == 1, "an entry past the default recheck but within the entity's own is still a cache hit")
    ha_history.untracked_empty[slow_id] = (checked_epoch - slow_recheck - 60, checked_days)
    ha_history.get_history(slow_id, days=2, tracked=False)
    check(len(calls_for(ha, slow_id)) == 2, "an entry past the entity's own recheck is read again")

    # An entity that was not opted in is never cached
    ha_history.get_history(chart_id, days=2, tracked=False)
    ha_history.get_history(chart_id, days=2, tracked=False)
    check(len(calls_for(ha, chart_id)) == 2 and chart_id not in ha_history.untracked_empty, "an untracked read of an entity not opted in is not cached")

    return failed


def test_hahistory_refresh_window_quiet_store(my_predbat=None):
    """A tracked store refreshes from its last record or its last check less the overlap, whichever is later"""
    from ha import HISTORY_REFRESH_OVERLAP_SECONDS

    print("\n=== Testing HAHistory refresh window for a quiet store ===")
    failed = 0

    def check(condition, message):
        """Count and report one expectation"""
        nonlocal failed
        if condition:
            print("✓ " + message)
        else:
            print("ERROR: " + message)
            failed += 1

    async def refresh():
        """One 2-minute refresh"""
        return await ha_history.run(seconds=120, first=False)

    mock_base = MockBase()
    ha_history = HAHistory(mock_base)
    ha_history.initialize()
    ha = ScriptedHAInterface()
    mock_base.components.register_component("ha", ha)

    # A quiet entity: its last change was three days ago, and the full read that loaded it worked
    entity_id = "binary_sensor.saving_session"
    now = datetime.now(pytz.UTC)
    last_change = now - timedelta(days=3)
    ha.answers[entity_id] = [[{"state": "off", "last_updated": last_change.isoformat(), "attributes": {}}]]
    ha_history.get_history(entity_id, days=11)
    checked_epoch = ha_history.history_checked.get(entity_id)
    check(checked_epoch is not None and len(ha_history.history_data[entity_id]) == 1, "the full read is stored and records its check time")

    # Home Assistant opens the window with the current state, stamped at the window start
    def ha_window(from_time):
        """The state in effect at from_time, stamped at from_time, as Home Assistant answers"""
        return [[{"state": "off", "last_updated": from_time.isoformat(), "attributes": {}}]]

    ha.answers[entity_id] = ha_window
    ha.get_history_calls = []
    run_async(refresh())
    calls = ha.get_history_calls
    check(len(calls) == 1 and abs(calls[0]["from_time"].timestamp() - (checked_epoch - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1, "a quiet store reads from its last check less the overlap, not from its last change")
    check(len(ha_history.history_data[entity_id]) == 1, "the record stamped at the window start is not stored again")
    check(ha_history.history_checked[entity_id] > checked_epoch, "a refresh that worked moves the check time on")
    run_async(refresh())
    check(len(ha_history.history_data[entity_id]) == 1, "...on any later refresh either")

    # A new record inside the window is stored, and then refreshes read from it
    event_time = datetime.now(pytz.UTC) - timedelta(minutes=1)
    ha.answers[entity_id] = lambda from_time: [[{"state": "off", "last_updated": from_time.isoformat(), "attributes": {}}, {"state": "on", "last_updated": event_time.isoformat(), "attributes": {}}]]
    run_async(refresh())
    records = ha_history.history_data[entity_id].to_records()
    check([record["state"] for record in records] == ["off", "on"], "a new record in the window is stored, without the window-start record")
    ha.answers[entity_id] = [[]]
    ha.get_history_calls = []
    run_async(refresh())
    check(abs(ha.get_history_calls[0]["from_time"].timestamp() - event_time.timestamp()) < 1, "an active store reads from its last record, as before")

    # A failed refresh leaves the check time where it was, so the next one covers the gap
    ha_history.history_data[entity_id] = EntityHistory.from_records([{"state": "off", "last_updated": last_change.isoformat(), "attributes": {}}])
    stale_epoch = now.timestamp() - 3600
    ha_history.history_checked[entity_id] = stale_epoch
    ha.answers[entity_id] = None
    ha.get_history_calls = []
    run_async(refresh())
    run_async(refresh())
    check(ha_history.history_checked[entity_id] == stale_epoch, "a failed refresh does not move the check time")
    check(all(abs(call["from_time"].timestamp() - (stale_epoch - HISTORY_REFRESH_OVERLAP_SECONDS)) < 1 for call in ha.get_history_calls), "...so each retry reads from the same point")

    # A store with no check time (filled before one was kept) refreshes from its last record, as before
    del ha_history.history_checked[entity_id]
    ha.answers[entity_id] = [[]]
    ha.get_history_calls = []
    run_async(refresh())
    check(abs(ha.get_history_calls[0]["from_time"].timestamp() - last_change.timestamp()) < 1, "a store without a check time reads from its last record")
    check(entity_id in ha_history.history_checked, "...and records one once that read works")

    return failed


def test_entity_history_packed_attributes(my_predbat=None):
    """Per-record attribute variations are stored packed (shared key tuple, array or tuple of values) and read back as equal dicts"""
    print("\n=== Testing EntityHistory packed attribute exceptions ===")
    failed = 0
    base_time = datetime(2025, 12, 25, 10, 0, 0, tzinfo=pytz.UTC)

    def stamp(minutes):
        """ISO timestamp for the record that many minutes after the base time"""
        return (base_time + timedelta(minutes=minutes)).isoformat()

    mixed_one = {"count": 3, "flag": True, "name": "a", "nested": [1, 2]}
    mixed_two = {"count": 4, "flag": False, "name": "b", "nested": [3]}
    records = [
        {"state": "1", "last_updated": stamp(0), "attributes": {"cost": 1.5, "energy": 2.5}},
        {"state": "Demand", "last_updated": stamp(5), "attributes": {"cost": 2.5, "energy": 3.5}},
        {"state": "Demand", "last_updated": stamp(10), "attributes": {"cost": 2.5, "energy": 3.5}},
        {"state": "".join(["Dem", "and"]), "last_updated": stamp(15), "attributes": {"energy": 9.0, "cost": 8.0}},
        {"state": "2", "last_updated": stamp(20), "attributes": {"cost": 1, "energy": 2.5}},
        {"state": "3", "last_updated": stamp(25), "attributes": mixed_one},
        {"state": "4", "last_updated": stamp(30), "attributes": mixed_two},
        {"state": "5", "last_updated": stamp(35), "attributes": {}},
        {"state": "6", "last_updated": stamp(40), "attributes": {"cost": float("nan")}},
    ]
    store = EntityHistory.from_records(records)

    # Test 1: every record reads back equal, with the same key order, through to_records, indexing and iteration
    output = store.to_records()
    for index, record in enumerate(records):
        wanted = record["attributes"]
        for source, got in (("to_records", output[index]["attributes"]), ("getitem", store[index]["attributes"])):
            if index == 8:
                same = list(got) == list(wanted) and got["cost"] != got["cost"]
            else:
                same = got == wanted and list(got) == list(wanted)
            if not same:
                print(f"ERROR: Record {index} attributes via {source}: expected {wanted}, got {got}")
                failed += 1
    if [entry["attributes"] for entry in store][:8] != [record["attributes"] for record in records][:8]:
        print("ERROR: Iterating the store did not return the stored attributes")
        failed += 1
    else:
        print("✓ Packed attributes round-trip equal, with key order")

    # Test 2: value types are kept - ints stay ints, bools stay bools, only all-float values are held as doubles
    if type(output[4]["attributes"]["cost"]) is not int or output[5]["attributes"]["flag"] is not True:
        print(f"ERROR: Types were not preserved: {output[4]['attributes']} {output[5]['attributes']}")
        failed += 1
    elif not isinstance(store.attribute_exceptions[store.epochs[1]][1], array.array) or not isinstance(store.attribute_exceptions[store.epochs[4]][1], tuple):
        print("ERROR: Expected all-float attributes held as an array and mixed types as a tuple")
        failed += 1
    else:
        print("✓ Value types preserved, floats held as an array")

    # Test 3: records with the same key sequence share one key tuple, a different order does not
    keys_one = store.attribute_exceptions[store.epochs[1]][0]
    keys_two = store.attribute_exceptions[store.epochs[2]][0]
    keys_three = store.attribute_exceptions[store.epochs[3]][0]
    if keys_one is not keys_two or keys_one is keys_three or len(store.attribute_schemas) != 5:
        print(f"ERROR: Key tuples not shared as expected ({len(store.attribute_schemas)} schemas)")
        failed += 1
    else:
        print("✓ Key tuples shared across records with the same keys")

    # Test 4: repeated string states share one object
    if store.state_exceptions[store.epochs[1]] is not store.state_exceptions[store.epochs[3]]:
        print("ERROR: Equal string states were not shared")
        failed += 1
    else:
        print("✓ Repeated string states are shared")

    # Test 5: a materialised dict is fresh and mutating it does not change the store, nor another record's dict
    first = store.to_records()[1]["attributes"]
    first["cost"] = 99.0
    first["extra"] = 1
    again = store.to_records()
    if again[1]["attributes"] != {"cost": 2.5, "energy": 3.5} or again[2]["attributes"] != {"cost": 2.5, "energy": 3.5}:
        print(f"ERROR: Mutating a materialised attributes dict changed the store: {again[1]['attributes']}")
        failed += 1
    else:
        print("✓ Materialised attribute dicts are independent of the store")

    # Test 6: pruning keeps the packed exceptions of the records it keeps, and a merge of older data rebuilds them
    store.prune((base_time + timedelta(minutes=12)).timestamp())
    kept = store.to_records()
    if [entry["attributes"] for entry in kept[:2]] != [{"cost": 2.5, "energy": 3.5}, {"energy": 9.0, "cost": 8.0}]:
        print(f"ERROR: Prune lost the packed attributes: {[entry['attributes'] for entry in kept]}")
        failed += 1
    else:
        rebuilt = EntityHistory.from_records(records[:1] + kept[1:])
        if rebuilt.to_records()[1]["attributes"] != {"energy": 9.0, "cost": 8.0}:
            print("ERROR: Rebuilding from materialised records lost the attributes")
            failed += 1
        else:
            print("✓ Pruning and rebuilding keep the packed attributes")

    # Test 7: string states are shared through a per-store table, not the process-wide intern table, and
    # prune() drops the strings it no longer holds so a sensor with a new string every record cannot grow it
    unique_states = ["".join(["reading-", str(minute)]) for minute in (0, 5, 10)]
    store = EntityHistory.from_records([{"state": state, "last_updated": stamp(minute), "attributes": {}} for state, minute in zip(unique_states, (0, 5, 10))])
    if not hasattr(store, "state_intern") or sorted(store.state_intern) != sorted(unique_states):
        print("ERROR: String states are not held in a per-store intern table")
        failed += 1
    else:
        store.prune((base_time + timedelta(minutes=7)).timestamp())
        if sorted(store.state_intern) != sorted(unique_states[1:]):
            print(f"ERROR: Prune kept strings that no record holds: {sorted(store.state_intern)}")
            failed += 1
        else:
            store.append_record({"state": "".join(["reading-", "10"]), "last_updated": stamp(15), "attributes": {}})
            if store.state_exceptions[store.epochs[-1]] is not store.state_exceptions[store.epochs[-2]]:
                print("ERROR: A string state appended after prune did not share the kept object")
                failed += 1
            else:
                print("✓ String states share a per-store table that prune trims")

    return failed


def test_held_lifetime_counter_history_counts_every_increment():
    """A warm cache of held lifetime readings, each rise one minute after a repeat, still counts every real increment."""
    start = datetime(2026, 12, 3, 23, 40, tzinfo=pytz.UTC)
    values = [100.0] * 10 + [101.8] * 10 + [0.0] * 10 + [2.5] * 10 + [22.5] * 6
    records = [{"state": value, "last_updated": (start + timedelta(minutes=minute)).isoformat()} for minute, value in enumerate(values)]
    now = start + timedelta(minutes=len(records) - 1)
    entity = "sensor.custom_grid_export_lifetime"
    mock_base = MockBase()
    cache = HAHistory(mock_base)
    mock_base.components.register_component("ha_history", cache)
    # Refreshes each retained a sample from the previous reported value.
    cache.add_entity(entity, 1)
    for offset in range(0, len(records), 2):
        cache.update_entity(entity, records[offset : offset + 2])
    base = SimpleNamespace(prefix="custom", components=mock_base.components, ha_interface=object(), get_state_wrapper=lambda *args, **kwargs: "kWh")
    history = PredBat.get_history_wrapper(base, entity, days=1)[0]
    if [row["last_updated"] for row in history] != [row["last_updated"] for row in records]:
        print("ERROR: The history wrapper must return every cached sample unchanged")
        return 1

    # 1.8 kWh over 10 minutes and 2.5 kWh over 10 minutes are real; the midnight reset is handled and 20 kWh over 10 minutes is a spike
    data, _ = minute_data(history, 1, now, "state", "last_updated", backwards=True, smoothing=True, clean_increment=True, required_unit="kWh")
    if abs(data[0] - 4.3) > 0.0001:
        print("ERROR: The history should count both energy increments, handle the reset and reject the spike, got {}".format(data[0]))
        return 1
    return 0


def run_hahistory_tests(my_predbat):
    """Run all HAHistory unit tests"""
    print("\n" + "=" * 80)
    print("HAHistory Unit Tests")
    print("=" * 80)

    failed = 0

    # Basic functionality tests
    failed += test_entity_history_store(my_predbat)
    failed += test_entity_history_packed_attributes(my_predbat)
    failed += test_hahistory_initialize(my_predbat)
    failed += test_hahistory_add_entity(my_predbat)

    # get_history tests
    failed += test_hahistory_get_history_no_interface(my_predbat)
    failed += test_hahistory_get_history_fetch_and_cache(my_predbat)
    failed += test_hahistory_get_history_untracked(my_predbat)
    failed += test_hahistory_expand_from_7_to_30_days(my_predbat)
    failed += test_hahistory_empty_vs_failed_reads(my_predbat)
    failed += test_hahistory_clock(my_predbat)
    failed += test_hahistory_untracked_empty_cache(my_predbat)
    failed += test_hahistory_refresh_window_quiet_store(my_predbat)
    failed += test_held_lifetime_counter_history_counts_every_increment()

    # Data management tests
    failed += test_hahistory_update_entity_filter_attributes(my_predbat)
    failed += test_hahistory_update_entity_merge_new(my_predbat)
    failed += test_hahistory_merge_drops_restamped_anchor(my_predbat)
    failed += test_hahistory_prune_history(my_predbat)
    failed += test_hahistory_prune_empty_history(my_predbat)

    # Async run tests
    failed += test_hahistory_run_first_call(my_predbat)
    failed += test_hahistory_run_no_ha_interface(my_predbat)
    failed += test_hahistory_run_periodic_update(my_predbat)
    failed += test_hahistory_run_hourly_prune(my_predbat)
    failed += test_hahistory_run_no_update_timing(my_predbat)

    print("\n" + "=" * 80)
    if failed == 0:
        print("✅ All HAHistory tests passed!")
    else:
        print(f"❌ {failed} HAHistory test(s) failed")
    print("=" * 80 + "\n")

    return failed
