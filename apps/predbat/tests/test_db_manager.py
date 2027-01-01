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
import sqlite3
import tempfile
import shutil
import asyncio
import threading
import time
import pytz
from datetime import datetime, timedelta, timezone
import db_manager as db_manager_module
from db_manager import DatabaseManager
from db_engine import DatabaseEngine, TIME_FORMAT_DB, db_utc

# How long a test waits for DatabaseManager.start() to return after stop(), so a lost wakeup fails the test instead of hanging the run
STOP_WAIT_SECONDS = 10


def run_async(coro):
    """Helper function to run async coroutines in sync test functions"""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


class MockBase:
    """Mock base class for DatabaseManager testing"""

    def __init__(self):
        self.config_root = tempfile.mkdtemp()
        self.log_messages = []
        # Use GMT+2 timezone for testing timezone conversion
        self.local_tz = pytz.timezone("Etc/GMT-2")  # GMT+2
        self.now_utc = datetime(2025, 12, 25, 14, 30, 0, tzinfo=self.local_tz)
        self.now_utc_exact = self.now_utc
        self.now_utc_real = datetime.now(timezone.utc)
        self.prefix = "predbat"

    def log(self, message):
        """Log messages for test verification"""
        self.log_messages.append(message)
        print(f"[TEST LOG] {message}")

    def call_notify(self, message):
        """Mock notify method"""
        self.log_messages.append("Alert: " + message)


class MockDatabaseManager(DatabaseManager):
    """Mock DatabaseManager that bypasses ComponentBase"""

    def __init__(self):
        # Don't call parent __init__ to avoid ComponentBase
        pass

    @property
    def now_utc_exact(self):
        """Override property to return value from mock base"""
        return self.base.now_utc_exact

    @property
    def local_tz(self):
        """Override property to return value from mock base"""
        return self.base.local_tz


class StopRaceDatabaseManager(MockDatabaseManager):
    """
    Forces the bridge thread to read api_stop after stop() has set it but before stop() signals.

    Once armed, the bridge thread's next read of api_stop waits until stop() sets the flag, and stop()'s
    setter waits until the bridge has read it. The bridge thread therefore exits without ever passing
    on stop()'s signal, which is the interleaving that left start() waiting forever in CI.
    """

    def __init__(self):
        super().__init__()
        self._api_stop = False
        self.loop_thread = None
        self.race_armed = False
        self.bridge_ready = threading.Event()
        self.hold_bridge = threading.Event()
        self.stop_flag_set = threading.Event()
        self.bridge_saw_stop = threading.Event()

    @property
    def api_stop(self):
        """Hold the bridge thread's first read after arming until stop() has set the flag"""
        if threading.get_ident() == self.loop_thread:
            return self._api_stop
        if not self.hold_bridge.is_set():
            self.bridge_ready.set()
            return self._api_stop
        self.hold_bridge.clear()
        self.stop_flag_set.wait(STOP_WAIT_SECONDS)
        value = self._api_stop
        self.bridge_saw_stop.set()
        return value

    @api_stop.setter
    def api_stop(self, value):
        """When armed, let the held bridge thread see the flag before stop() goes on to signal"""
        self._api_stop = value
        if value and self.race_armed:
            self.stop_flag_set.set()
            self.bridge_saw_stop.wait(STOP_WAIT_SECONDS)


def test_db_manager(my_predbat=None):
    """
    DATABASE MANAGER TEST SUITE

    Comprehensive test suite for DatabaseManager component covering:
    - State operations: set/get state with attributes
    - Entities and history: entity registration, history queries with time windows
    - Error handling: database errors, corrupted files, missing directories
    - Persistence: data survival across restarts, state recovery
    - Commit throttling: 5-second interval enforcement

    Total: 10 sub-tests
    """

    # Registry of all Database Manager tests
    sub_tests = [
        ("set_get_state", _test_db_manager_set_get_state, "Set/get state operations with attributes"),
        ("entities_history", _test_db_manager_entities_and_history, "Entities and history queries"),
        ("history_from_time", _test_db_manager_history_from_time, "History from a given start time"),
        ("history_engine_compat", _test_db_manager_history_engine_without_from_time, "Engine without from_time support"),
        ("error_handling", _test_db_manager_error_handling, "Error handling (corrupted files, missing dirs)"),
        ("persistence", _test_db_manager_persistence, "Data persistence across restarts"),
        ("commit_throttle", _test_db_manager_commit_throttling, "Commit throttling (5 second interval)"),
        ("retention", _test_db_engine_retention, "Retention pruning (db_days boundary and db_days_daily)"),
        ("maintenance", _test_db_engine_maintenance, "Nightly prune and vacuum reclaims space"),
        ("corruption", _test_db_engine_corruption_recovery, "Quarantine only on a positive corruption verdict"),
        ("maintenance_schedule", _test_db_manager_maintenance_schedule, "Nightly maintenance runs once per night"),
        ("page_cache", _test_db_engine_page_cache, "SQLite page cache capped, results unchanged"),
        ("stop_race", _test_db_manager_stop_race, "Stop returns when the bridge thread exits before stop's signal"),
        ("bridge_closed_loop", _test_db_manager_bridge_closed_loop, "The bridge thread's last wake is safe once start()'s loop is closed"),
        ("failure_paths", _test_db_manager_failure_paths, "Engine start failure, request errors, connection rebuild, reply timeout"),
        ("engine_edge_cases", _test_db_engine_edge_cases, "Engine fallbacks when SQLite gives no answer or a close fails"),
    ]

    print("\n" + "=" * 70)
    print("DATABASE MANAGER TEST SUITE")
    print("=" * 70)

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

    print("\n" + "=" * 70)
    print(f"RESULTS: {passed} passed, {failed} failed out of {len(sub_tests)} tests")
    print("=" * 70)

    return failed > 0


def _test_db_engine_page_cache(my_predbat=None):
    """The engine caps SQLite's page cache at 256 KiB (the default is 2 MiB) and still stores and returns the same history"""
    print("\n=== Testing DatabaseEngine page cache ===")
    from db_engine import DatabaseEngine

    mock_base = MockBase()
    engine = None
    try:
        engine = DatabaseEngine(mock_base, 30)
        cache_size = engine.db_cursor.execute("PRAGMA cache_size").fetchone()[0]
        assert cache_size == -256, "Expected a 256 KiB page cache (cache_size -256), got {}".format(cache_size)
        print("✓ Page cache capped at {} KiB".format(-cache_size))

        # A history bigger than the cache must read back complete and in order
        now = mock_base.now_utc_real
        engine.db_cursor.execute("CREATE TABLE IF NOT EXISTS cache_probe (datetime TEXT KEY, state TEXT, attributes TEXT)")
        engine.db_cursor.executemany("INSERT INTO cache_probe VALUES (?, ?, ?)", [((now - timedelta(minutes=minute)).strftime(TIME_FORMAT_DB), str(minute), "x" * 400) for minute in range(2000)])
        engine.db.commit()
        read = engine.db_cursor.execute("SELECT state FROM cache_probe ORDER BY datetime ASC").fetchall()
        assert [int(state[0]) for state in read] == list(range(1999, -1, -1)), "History read back in the wrong order or incomplete"
        print("✓ {} rows larger than the cache read back complete and in order".format(len(read)))
    finally:
        if engine is not None:
            engine._close()
        shutil.rmtree(mock_base.config_root, ignore_errors=True)
    return False


def _test_db_manager_stop_race(my_predbat=None):
    """start() returns after stop() even when the bridge thread sees api_stop before stop()'s signal"""
    print("\n=== Testing DatabaseManager stop with the bridge thread exiting first ===")

    async def run_test():
        mock_base = MockBase()
        db_mgr = StopRaceDatabaseManager()
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)
        db_mgr.loop_thread = threading.get_ident()
        task = None

        try:
            task = asyncio.create_task(db_mgr.start())
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1
            assert db_mgr.api_started, "DatabaseManager failed to start"

            # Arm only once the bridge thread has made its first check, so the read held is the one after the write
            assert db_mgr.bridge_ready.wait(STOP_WAIT_SECONDS), "The bridge thread never checked api_stop"

            # One write wakes the bridge thread, which then waits at its next api_stop check
            db_mgr.race_armed = True
            db_mgr.hold_bridge.set()
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.stop_race", "1", {})

            # Let start() process the write and go back to waiting for the next signal
            timeout = 0
            while (db_mgr.db_queue or db_mgr.last_success_timestamp is None) and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1
            await asyncio.sleep(0.1)
            assert db_mgr.last_success_timestamp is not None, "The write was not processed"

            await db_mgr.stop()
            assert db_mgr.bridge_saw_stop.is_set(), "The bridge thread was not held at its api_stop check"
            await asyncio.wait_for(task, STOP_WAIT_SECONDS)
            print("✓ start() returned after stop() although the bridge thread exited first")
        finally:
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if getattr(db_mgr, "db_engine", None) is not None:
                db_mgr.db_engine._close()
            shutil.rmtree(mock_base.config_root, ignore_errors=True)

    run_async(run_test())
    print("=== test_db_manager_stop_race PASSED ===\n")


def _test_db_manager_bridge_closed_loop(my_predbat=None):
    """
    The bridge thread's final wake returns quietly when start() has already returned and asyncio.run() has closed its
    loop - the other order from stop_race, where the bridge thread exits first.
    """
    print("\n=== Testing DatabaseManager bridge wake on a closed loop ===")
    mock_base = MockBase()
    db_mgr = MockDatabaseManager()
    db_mgr.base = mock_base
    db_mgr.log = mock_base.log
    db_mgr.initialize(db_enable=True, db_days=30)
    loop = asyncio.new_event_loop()
    try:
        # With api_stop already set the while loop is skipped, leaving only the final wake on the closed loop
        db_mgr.api_stop = True
        loop.close()
        db_mgr.bridge_event(loop)
        assert not db_mgr.async_event.is_set(), "A closed loop cannot have been woken"
        print("✓ The final wake on a closed loop returned without raising")
    finally:
        if not loop.is_closed():
            loop.close()
        shutil.rmtree(mock_base.config_root, ignore_errors=True)
    return False


def _test_db_manager_set_get_state(my_predbat=None):
    """Test DatabaseManager set_state_db and get_state_db operations with attributes"""
    print("\n=== Testing DatabaseManager set/get state operations ===")

    async def run_test():
        # Create mock base with temp directory
        mock_base = MockBase()

        # Create DatabaseManager using our mock class
        db_mgr = MockDatabaseManager()
        db_mgr.api_stop = False
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)

        try:
            # Start the async component
            task = asyncio.create_task(db_mgr.start())

            # Wait for startup
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr.api_started, "DatabaseManager failed to start"
            print("✓ DatabaseManager started successfully")

            # Test 1: Set state with attributes
            entity_id = "sensor.test_battery"
            state = "42.5"
            attributes = {"unit_of_measurement": "kWh", "friendly_name": "Test Battery", "device_class": "energy"}

            # Run blocking IPC calls in thread executor to avoid blocking event loop
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(None, db_mgr.set_state_db, entity_id, state, attributes)

            # Verify returned item has correct structure
            assert "last_changed" in result, "set_state_db should return last_changed"
            assert result["state"] == state, "Returned state doesn't match"
            assert result["attributes"] == attributes, "Returned attributes don't match"
            print(f"✓ set_state_db returned correct structure: {result}")

            # Test 2: Get state back and verify
            retrieved = await loop.run_in_executor(None, db_mgr.get_state_db, entity_id)
            assert retrieved is not None, "get_state_db returned None"
            assert retrieved["state"] == state, f"Expected state {state}, got {retrieved['state']}"
            assert "attributes" in retrieved, "Retrieved state missing attributes"
            assert retrieved["attributes"]["unit_of_measurement"] == "kWh", "Attribute unit_of_measurement mismatch"
            assert retrieved["attributes"]["friendly_name"] == "Test Battery", "Attribute friendly_name mismatch"
            assert retrieved["attributes"]["device_class"] == "energy", "Attribute device_class mismatch"
            print(f"✓ get_state_db retrieved correct state and attributes: {retrieved}")

            # Test 3: Set state with custom timestamp (test timezone conversion)
            # GMT+2 10:00 should be stored as GMT+0 08:00 in the database
            custom_timestamp = datetime(2025, 12, 25, 10, 0, 0, tzinfo=mock_base.local_tz)
            entity_id2 = "sensor.test_solar"
            state2 = "15.3"
            attributes2 = {"unit_of_measurement": "kW"}

            await loop.run_in_executor(None, db_mgr.set_state_db, entity_id2, state2, attributes2, custom_timestamp)
            retrieved2 = await loop.run_in_executor(None, db_mgr.get_state_db, entity_id2)
            assert retrieved2 is not None, "get_state_db returned None for entity2"
            assert retrieved2["state"] == state2, f"Expected state {state2}, got {retrieved2['state']}"
            assert retrieved2["attributes"]["unit_of_measurement"] == "kW", "Attribute mismatch for entity2"

            # Verify timezone conversion: GMT+2 10:00 -> GMT+0 08:00
            timestamp_field = "last_changed" if "last_changed" in retrieved2 else "last_updated"
            assert timestamp_field in retrieved2, f"Retrieved state missing timestamp field"
            timestamp_str = retrieved2[timestamp_field]
            # Parse timestamp (format: "2025-12-25T08:00:00.000000Z" or similar)
            parsed_ts = datetime.strptime(timestamp_str.rstrip("Z"), TIME_FORMAT_DB)
            expected_gmt0_time = datetime(2025, 12, 25, 8, 0, 0)  # GMT+2 10:00 -> GMT+0 08:00
            assert parsed_ts.hour == expected_gmt0_time.hour, f"Timezone conversion failed: expected hour {expected_gmt0_time.hour} (GMT+0), got {parsed_ts.hour}"
            assert parsed_ts.day == expected_gmt0_time.day, f"Timezone conversion failed: expected day {expected_gmt0_time.day}, got {parsed_ts.day}"
            print(f"✓ Timezone conversion verified: GMT+2 10:00 -> GMT+0 {parsed_ts.strftime('%H:%M:%S')}")

            # Test 3b: Negative, half-hour and quarter-hour offsets must convert exactly (issue #5693)
            offset_cases = [
                ("sensor.test_tz_minus5", datetime(2025, 12, 25, 10, 0, 0, tzinfo=timezone(timedelta(hours=-5))), datetime(2025, 12, 25, 15, 0, 0)),
                ("sensor.test_tz_plus0530", datetime(2025, 12, 25, 10, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))), datetime(2025, 12, 25, 4, 30, 0)),
                ("sensor.test_tz_minus0330", datetime(2025, 12, 25, 22, 0, 0, tzinfo=timezone(timedelta(hours=-3, minutes=-30))), datetime(2025, 12, 26, 1, 30, 0)),
                ("sensor.test_tz_plus0545", datetime(2025, 12, 25, 0, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=45))), datetime(2025, 12, 24, 18, 45, 0)),
            ]
            for case_entity, case_timestamp, expected_utc in offset_cases:
                result_case = await loop.run_in_executor(None, db_mgr.set_state_db, case_entity, "1", {}, case_timestamp)
                assert result_case["last_changed"] == expected_utc.strftime(TIME_FORMAT_DB), f"{case_timestamp.isoformat()} returned last_changed {result_case['last_changed']}, expected {expected_utc.strftime(TIME_FORMAT_DB)}"
                retrieved_case = await loop.run_in_executor(None, db_mgr.get_state_db, case_entity)
                assert retrieved_case is not None, f"get_state_db returned None for {case_entity}"
                stored_ts = datetime.strptime(retrieved_case[timestamp_field].rstrip("Z"), TIME_FORMAT_DB)
                assert stored_ts == expected_utc, f"{case_timestamp.isoformat()} stored as {stored_ts}, expected {expected_utc}"
            print("✓ Negative and fractional-hour offsets convert to the exact UTC time")

            # Test 3c: A naive timestamp is refused rather than silently assumed to be host-local time
            try:
                await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.test_tz_naive", "1", {}, datetime(2025, 12, 25, 10, 0, 0))
                assert False, "set_state_db accepted a naive timestamp"
            except ValueError:
                print("✓ Naive timestamp rejected")

            # Test 4: Update existing entity with new state
            state3 = "50.0"
            await loop.run_in_executor(None, db_mgr.set_state_db, entity_id, state3, attributes)
            retrieved3 = await loop.run_in_executor(None, db_mgr.get_state_db, entity_id)
            assert retrieved3["state"] == state3, f"Expected updated state {state3}, got {retrieved3['state']}"
            print(f"✓ State update works correctly: {retrieved3['state']}")

            # Stop the component and verify thread exits
            await db_mgr.stop()

            # Wait for thread to fully exit (api_started should become False)
            timeout = 0
            while db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert not db_mgr.api_started, "DatabaseManager thread did not exit after stop command"
            print("✓ DatabaseManager thread exited after stop command")
            await asyncio.wait_for(task, STOP_WAIT_SECONDS)

            print("✓ DatabaseManager stopped successfully")

        finally:
            # Cleanup temp directory
            shutil.rmtree(mock_base.config_root)
            print(f"✓ Cleaned up temp directory: {mock_base.config_root}")

    run_async(run_test())
    print("=== test_db_manager_set_get_state PASSED ===\n")


def _test_db_manager_entities_and_history(my_predbat=None):
    """Test DatabaseManager get_all_entities_db and get_history_db operations"""
    print("\n=== Testing DatabaseManager entities and history operations ===")

    async def run_test():
        mock_base = MockBase()

        # Create DatabaseManager using our mock class
        db_mgr = MockDatabaseManager()
        db_mgr.api_stop = False
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)

        try:
            # Start the component
            task = asyncio.create_task(db_mgr.start())

            # Wait for startup
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr.api_started, "DatabaseManager failed to start"
            print("✓ DatabaseManager started successfully")

            # Test 1: Create multiple entities
            entities_to_create = [
                ("sensor.battery_soc", "85.5", {"unit_of_measurement": "%"}),
                ("sensor.solar_power", "3.2", {"unit_of_measurement": "kW"}),
                ("sensor.grid_import", "0.5", {"unit_of_measurement": "kW"}),
                ("sensor.home_load", "2.1", {"unit_of_measurement": "kW"}),
            ]

            loop = asyncio.get_event_loop()
            for entity_id, state, attributes in entities_to_create:
                await loop.run_in_executor(None, db_mgr.set_state_db, entity_id, state, attributes)

            # Test 2: Get all entities
            all_entities = await loop.run_in_executor(None, db_mgr.get_all_entities_db)
            assert all_entities is not None, "get_all_entities_db returned None"
            assert isinstance(all_entities, list), "get_all_entities_db should return a list"
            assert len(all_entities) >= 4, f"Expected at least 4 entities, got {len(all_entities)}"

            for entity_id, _, _ in entities_to_create:
                assert entity_id in all_entities, f"Entity {entity_id} not in returned list"

            print(f"✓ get_all_entities_db returned correct entities: {all_entities}")

            # Test 3: Create historical data for one entity
            history_entity = "sensor.battery_soc"
            base_timestamp = datetime(2025, 12, 25, 0, 0, 0, tzinfo=mock_base.local_tz)
            historical_states = []

            # Create 10 hourly data points
            for i in range(10):
                timestamp = base_timestamp + timedelta(hours=i)
                state_value = str(50.0 + i * 3.5)  # 50.0, 53.5, 57.0, ...
                attributes = {"unit_of_measurement": "%"}
                await loop.run_in_executor(None, db_mgr.set_state_db, history_entity, state_value, attributes, timestamp)
                historical_states.append({"timestamp": timestamp, "state": state_value, "attributes": attributes})

            # Test 4: Get history data
            now = datetime(2025, 12, 25, 12, 0, 0, tzinfo=mock_base.local_tz)
            history = await loop.run_in_executor(None, db_mgr.get_history_db, history_entity, now, 30)

            assert history is not None, "get_history_db returned None"
            assert isinstance(history, list), "get_history_db should return a list"
            assert len(history) > 0, "get_history_db returned empty list"

            # History should be wrapped in double list (matching HA format)
            if isinstance(history[0], list):
                history_data = history[0]
            else:
                history_data = history

            print(f"✓ get_history_db returned {len(history_data)} history entries")

            # Verify history entries have correct structure
            for entry in history_data[:3]:  # Check first 3 entries
                assert "state" in entry, "History entry missing 'state'"
                assert "last_changed" in entry or "last_updated" in entry, "History entry missing timestamp"
                print(f"  History entry: state={entry.get('state')}, timestamp={entry.get('last_changed', entry.get('last_updated'))}")

            # Verify at least some of our historical states are present
            history_states = [entry.get("state") for entry in history_data]
            found_count = sum(1 for hs in historical_states if hs["state"] in history_states)
            assert found_count > 0, f"None of the historical states found in returned history"
            print(f"✓ Found {found_count} of {len(historical_states)} expected historical states")

            # Test 5: Verify timestamp format
            for entry in history_data[:3]:
                timestamp_str = entry.get("last_changed", entry.get("last_updated", ""))
                if timestamp_str:
                    # Should be in TIME_FORMAT_DB format
                    try:
                        # Remove 'Z' suffix if present
                        ts = timestamp_str.rstrip("Z")
                        datetime.strptime(ts, TIME_FORMAT_DB)
                        print(f"✓ Timestamp format correct: {timestamp_str}")
                        break
                    except ValueError as e:
                        print(f"Warning: Timestamp format issue: {timestamp_str} - {e}")

            # Test 6: History for an entity whose only state change is older than
            # the window should return that state clamped to the window start
            # (mirrors the HA history API initial-state injection)
            stale_entity = "input_number.stale_slider"
            stale_timestamp = now - timedelta(days=60)
            await loop.run_in_executor(None, db_mgr.set_state_db, stale_entity, "18.0", {}, stale_timestamp)
            stale_history = await loop.run_in_executor(None, db_mgr.get_history_db, stale_entity, now, 7)
            assert stale_history is not None, "get_history_db returned None for stale entity"
            stale_data = stale_history[0] if isinstance(stale_history[0], list) else stale_history
            assert len(stale_data) == 1, f"Expected 1 injected entry for stale entity, got {len(stale_data)}"
            assert stale_data[0]["state"] == "18.0", f"Injected state wrong: {stale_data[0]}"
            injected_ts = stale_data[0].get("last_updated", "").rstrip("Z")
            expected_start = now - timedelta(days=7)
            # Stamps come back as UTC ("Z"), and now is GMT+2 here, so the window start must be in UTC too
            assert datetime.strptime(injected_ts, TIME_FORMAT_DB) == expected_start.astimezone(timezone.utc).replace(tzinfo=None), f"Injected timestamp {injected_ts} not clamped to window start {expected_start}"
            print("✓ Stale entity state injected at window start")

            # Test 7: an incremental refresh (from_time) - what HAHistory does for every tracked entity every two
            # minutes - returns only the changes since from_time. Rows are written in UTC here, as live ones are.
            utc_base = datetime(2025, 12, 26, 0, 0, 0, tzinfo=timezone.utc)
            inc_entity = "sensor.incremental"
            for i in range(10):
                await loop.run_in_executor(None, db_mgr.set_state_db, inc_entity, str(i), {}, utc_base + timedelta(hours=i))
            inc_now = utc_base + timedelta(hours=12)
            inc_history = await loop.run_in_executor(None, db_mgr.get_history_db, inc_entity, inc_now, 1, utc_base + timedelta(hours=6))
            inc_states = [entry["state"] for entry in inc_history[0]]
            assert inc_states == ["6", "7", "8", "9"], f"from_time refresh should return only the rows from 06:00, got {inc_states}"
            print("✓ from_time limits the window to the changes since then")

            # Test 8: with no change since from_time, the read reports the state in effect at from_time, stamped
            # there. The cached refresh drops it (HAHistory.update_entity() discards records at or before
            # window_start); it matters for the un-cached read, where a quiet entity used to come back empty
            quiet_entity = "input_number.quiet_slider"
            await loop.run_in_executor(None, db_mgr.set_state_db, quiet_entity, "18.0", {}, utc_base - timedelta(days=60))
            quiet_from = inc_now - timedelta(minutes=2)
            quiet_history = await loop.run_in_executor(None, db_mgr.get_history_db, quiet_entity, inc_now, 1, quiet_from)
            quiet_data = quiet_history[0]
            assert len(quiet_data) == 1, f"Expected the one state in effect at from_time, got {quiet_data}"
            quiet_ts = datetime.strptime(quiet_data[0]["last_updated"].rstrip("Z"), TIME_FORMAT_DB)
            assert quiet_ts == quiet_from.replace(tzinfo=None), f"Injected state should sit at from_time {quiet_from}, not {quiet_ts}"
            print("✓ A quiet entity's refresh reports its state at from_time, not a day back")

            # Test 9: an entity whose first change is part way through the window opens with the state in force at
            # the window start, and a row stored exactly at the start is not reported twice
            late_entity = "input_number.late_slider"
            late_change = utc_base - timedelta(days=3)
            await loop.run_in_executor(None, db_mgr.set_state_db, late_entity, "18.0", {"unit": "C"}, utc_base - timedelta(days=20))
            await loop.run_in_executor(None, db_mgr.set_state_db, late_entity, "21.0", {}, late_change)
            late_start = utc_base - timedelta(days=7)
            late_history = await loop.run_in_executor(None, db_mgr.get_history_db, late_entity, utc_base, 7)
            late_rows = [(entry["state"], entry["last_updated"]) for entry in late_history[0]]
            assert late_rows == [("18.0", late_start.strftime(TIME_FORMAT_DB) + "Z"), ("21.0", late_change.strftime(TIME_FORMAT_DB) + "Z")], f"Window should open with the state in force at its start, got {late_rows}"
            assert late_history[0][0]["attributes"] == {"unit": "C"}, f"Opening state should keep its attributes, got {late_history[0][0]}"
            edge_history = await loop.run_in_executor(None, db_mgr.get_history_db, late_entity, utc_base, 3)
            edge_states = [entry["state"] for entry in edge_history[0]]
            assert edge_states == ["21.0"], f"A row exactly at the window start should be reported once, on its own, got {edge_states}"
            print("✓ The window opens with the state in force at its start")

            # Stop the component and verify thread exits
            await db_mgr.stop()

            # Wait for thread to fully exit
            timeout = 0
            while db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert not db_mgr.api_started, "DatabaseManager thread did not exit after stop command"
            print("✓ DatabaseManager thread exited after stop command")

            await asyncio.wait_for(task, STOP_WAIT_SECONDS)

            print("✓ DatabaseManager stopped successfully")

        finally:
            # Cleanup
            shutil.rmtree(mock_base.config_root)
            print(f"✓ Cleaned up temp directory: {mock_base.config_root}")

    run_async(run_test())
    print("=== test_db_manager_entities_and_history PASSED ===\n")


def _test_db_manager_history_from_time(my_predbat=None):
    """get_history_db with from_time returns only the states from that instant on (as HAHistory's refresh asks)"""
    print("\n=== Testing DatabaseManager get_history_db with from_time ===")

    async def run_test():
        mock_base = MockBase()
        db_mgr = MockDatabaseManager()
        db_mgr.api_stop = False
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)

        try:
            task = asyncio.create_task(db_mgr.start())
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1
            assert db_mgr.api_started, "DatabaseManager failed to start"

            loop = asyncio.get_event_loop()
            entity = "sensor.battery_soc"
            # Hourly states written in the local zone (GMT+2), stored as UTC
            base_timestamp = datetime(2025, 12, 25, 0, 0, 0, tzinfo=mock_base.local_tz)
            for i in range(10):
                await loop.run_in_executor(None, db_mgr.set_state_db, entity, str(50.0 + i * 3.5), {}, base_timestamp + timedelta(hours=i))

            now = datetime(2025, 12, 25, 12, 0, 0, tzinfo=mock_base.local_tz)
            full = await loop.run_in_executor(None, db_mgr.get_history_db, entity, now, 30)
            full_states = [entry["state"] for entry in full[0]]
            assert full_states == [str(50.0 + i * 3.5) for i in range(10)], f"full window should return all 10 states, got {full_states}"

            # from_time as HAHistory builds it: aware UTC at the 7th state (05:00 UTC = 07:00 GMT+2), inclusive
            from_time = datetime.fromtimestamp((base_timestamp + timedelta(hours=7)).timestamp(), timezone.utc)
            recent = await loop.run_in_executor(None, db_mgr.get_history_db, entity, now, 1, from_time)
            recent_states = [entry["state"] for entry in recent[0]]
            assert recent_states == [str(50.0 + i * 3.5) for i in range(7, 10)], f"from_time should return states 7-9, got {recent_states}"
            print("✓ get_history_db with from_time returned only the states from that instant on")

            await db_mgr.stop()
            timeout = 0
            while db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1
            await asyncio.wait_for(task, STOP_WAIT_SECONDS)
        finally:
            shutil.rmtree(mock_base.config_root)

    run_async(run_test())
    print("=== test_db_manager_history_from_time PASSED ===\n")


def _test_db_manager_history_engine_without_from_time(my_predbat=None):
    """An engine whose _get_history_db predates from_time is called without it, not with a TypeError"""
    print("\n=== Testing DatabaseManager with an engine that has no from_time ===")

    class OldEngine:
        """A database engine written before from_time existed"""

        def __init__(self):
            self.calls = []

        def _get_history_db(self, sensor, now, days=30):
            """Record the request"""
            self.calls.append((sensor, now, days))
            return [[]]

    class NewEngine:
        """A database engine that accepts from_time"""

        def __init__(self):
            self.calls = []

        def _get_history_db(self, sensor, now, days=30, from_time=None):
            """Record the request"""
            self.calls.append((sensor, now, days, from_time))
            return [[]]

    db_mgr = MockDatabaseManager()
    now = datetime(2025, 12, 25, 12, 0, 0, tzinfo=timezone.utc)
    from_time = now - timedelta(minutes=2)
    info = {"sensor": "sensor.x", "now": now, "days": 1, "from_time": from_time}

    db_mgr.db_engine = OldEngine()
    assert db_mgr.get_history_from_engine(info) == [[]]
    assert db_mgr.db_engine.calls == [("sensor.x", now, 1)], db_mgr.db_engine.calls

    # The check follows the engine object, so a different engine is re-checked
    db_mgr.db_engine = NewEngine()
    db_mgr.get_history_from_engine(info)
    db_mgr.get_history_from_engine({"sensor": "sensor.x", "now": now, "days": 3, "from_time": None})
    assert db_mgr.db_engine.calls == [("sensor.x", now, 1, from_time), ("sensor.x", now, 3, None)], db_mgr.db_engine.calls
    print("✓ from_time passed only to an engine that accepts it")
    print("=== test_db_manager_history_engine_without_from_time PASSED ===\n")


def _test_db_manager_error_handling(my_predbat=None):
    """Test DatabaseManager error handling for non-existent entities"""
    print("\n=== Testing DatabaseManager error handling ===")

    async def run_test():
        mock_base = MockBase()

        # Create DatabaseManager using our mock class
        db_mgr = MockDatabaseManager()
        db_mgr.api_stop = False
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)

        try:
            # Start the component
            task = asyncio.create_task(db_mgr.start())

            # Wait for startup
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr.api_started, "DatabaseManager failed to start"
            print("✓ DatabaseManager started successfully")

            # Test 1: Get state for non-existent entity
            loop = asyncio.get_event_loop()
            non_existent = "sensor.does_not_exist"
            result = await loop.run_in_executor(None, db_mgr.get_state_db, non_existent)
            assert result is None, f"Expected None for non-existent entity, got {result}"
            print(f"✓ get_state_db correctly returned None for non-existent entity")

            # Test 2: Get history for non-existent entity (run in executor)
            now = datetime(2025, 12, 25, 12, 0, 0, tzinfo=mock_base.local_tz)
            history = await loop.run_in_executor(None, db_mgr.get_history_db, non_existent, now, 30)
            # History should return empty list or [[]]
            if history:
                assert len(history) == 0 or (len(history) == 1 and len(history[0]) == 0), f"Expected empty history for non-existent entity, got {history}"
            print(f"✓ get_history_db correctly returned empty for non-existent entity")

            # Test 3: Verify IPC queue is still working after errors
            # Set a valid entity to confirm queue isn't broken
            entity_id = "sensor.test_after_error"
            state = "123"
            attributes = {"test": "value"}
            await loop.run_in_executor(None, db_mgr.set_state_db, entity_id, state, attributes)

            retrieved = await loop.run_in_executor(None, db_mgr.get_state_db, entity_id)
            assert retrieved is not None, "IPC queue broken after error handling"
            assert retrieved["state"] == state, "State mismatch after error handling"
            print(f"✓ IPC queue still functional after error handling")

            # Test 4: Get all entities should work even if empty initially
            all_entities = await loop.run_in_executor(None, db_mgr.get_all_entities_db)
            assert isinstance(all_entities, list), "get_all_entities_db should always return a list"
            assert entity_id in all_entities, "Entity should be in entities list"
            print(f"✓ get_all_entities_db returned valid list: {len(all_entities)} entities")

            # Stop the component and verify thread exits
            # Send stop command via IPC to cover the queue processing path
            # Stop the component and verify thread exits
            await db_mgr.stop()

            # Wait for thread to fully exit
            timeout = 0
            while db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert not db_mgr.api_started, "DatabaseManager thread did not exit after stop command"
            print("✓ DatabaseManager thread exited after stop command")

            await asyncio.wait_for(task, STOP_WAIT_SECONDS)

            print("✓ DatabaseManager stopped successfully")

        finally:
            # Cleanup
            shutil.rmtree(mock_base.config_root)
            print(f"✓ Cleaned up temp directory: {mock_base.config_root}")

    run_async(run_test())
    print("=== test_db_manager_error_handling PASSED ===\n")


def _test_db_manager_persistence(my_predbat=None):
    """Test DatabaseManager data persistence across restarts"""
    print("\n=== Testing DatabaseManager persistence across restarts ===")

    async def run_test():
        mock_base = MockBase()

        # Create first DatabaseManager instance
        db_mgr1 = MockDatabaseManager()
        db_mgr1.api_stop = False
        db_mgr1.base = mock_base
        db_mgr1.log = mock_base.log
        db_mgr1.initialize(db_enable=True, db_days=30)

        try:
            # Start the component
            task1 = asyncio.create_task(db_mgr1.start())

            # Wait for startup
            timeout = 0
            while not db_mgr1.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr1.api_started, "DatabaseManager failed to start"
            print("✓ DatabaseManager started successfully (first instance)")

            # Store test data
            loop = asyncio.get_event_loop()
            test_data = [
                ("sensor.persistent_battery", "75.5", {"unit_of_measurement": "%", "friendly_name": "Battery SOC"}),
                ("sensor.persistent_solar", "2.3", {"unit_of_measurement": "kW", "device_class": "power"}),
                ("sensor.persistent_grid", "1.5", {"unit_of_measurement": "kW", "friendly_name": "Grid Import"}),
            ]

            for entity_id, state, attributes in test_data:
                await loop.run_in_executor(None, db_mgr1.set_state_db, entity_id, state, attributes)

            # Verify data is stored, then delete one current state before restart
            all_entities = await loop.run_in_executor(None, db_mgr1.get_all_entities_db)
            assert len(all_entities) >= 3, f"Expected at least 3 entities before restart, got {len(all_entities)}"
            print(f"✓ Stored {len(all_entities)} entities: {all_entities}")

            deleted_entity = test_data[0][0]
            deleted = await loop.run_in_executor(None, db_mgr1.delete_state_db, deleted_entity.upper())
            assert deleted, f"Expected {deleted_entity} current state to be deleted"
            assert await loop.run_in_executor(None, db_mgr1.get_state_db, deleted_entity) is None, f"Deleted entity {deleted_entity} should have no current state"
            remaining_entities = await loop.run_in_executor(None, db_mgr1.get_all_entities_db)
            assert deleted_entity not in remaining_entities, f"Deleted entity {deleted_entity} should not be enumerated"
            print(f"✓ Deleted {deleted_entity} current state before restart")

            # Stop the first instance and verify thread exits
            await db_mgr1.stop()

            # Wait for thread to fully exit
            timeout = 0
            while db_mgr1.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert not db_mgr1.api_started, "DatabaseManager thread did not exit after stop command"

            await asyncio.wait_for(task1, STOP_WAIT_SECONDS)
            print("✓ DatabaseManager stopped and thread exited (first instance)")

            # Wait a bit to ensure everything is closed
            await asyncio.sleep(0.1)

            # Create second DatabaseManager instance with SAME config_root
            db_mgr2 = MockDatabaseManager()
            db_mgr2.api_stop = False
            db_mgr2.base = mock_base  # Same base means same config_root/database file
            db_mgr2.log = mock_base.log
            db_mgr2.initialize(db_enable=True, db_days=30)

            # Start the second instance
            task2 = asyncio.create_task(db_mgr2.start())

            # Wait for startup
            timeout = 0
            while not db_mgr2.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr2.api_started, "DatabaseManager failed to start (second instance)"
            print("✓ DatabaseManager restarted successfully (second instance)")

            # Verify remaining current states are present and deletion persisted
            all_entities_after = await loop.run_in_executor(None, db_mgr2.get_all_entities_db)
            assert len(all_entities_after) == len(remaining_entities), f"Entity count mismatch: {len(all_entities_after)} after restart vs {len(remaining_entities)} before"
            assert deleted_entity not in all_entities_after, f"Deleted entity {deleted_entity} returned after restart"
            assert await loop.run_in_executor(None, db_mgr2.get_state_db, deleted_entity) is None, f"Deleted entity {deleted_entity} state returned after restart"

            for entity_id, _, _ in test_data[1:]:
                assert entity_id in all_entities_after, f"Entity {entity_id} not found after restart"

            print(f"✓ All {len(all_entities_after)} entities persisted after restart")

            # Verify state and attributes are preserved
            for entity_id, expected_state, expected_attributes in test_data[1:]:
                retrieved = await loop.run_in_executor(None, db_mgr2.get_state_db, entity_id)
                assert retrieved is not None, f"Entity {entity_id} returned None after restart"
                assert retrieved["state"] == expected_state, f"State mismatch for {entity_id}: expected {expected_state}, got {retrieved['state']}"

                # Verify all attributes are preserved
                for attr_key, attr_value in expected_attributes.items():
                    assert attr_key in retrieved["attributes"], f"Attribute {attr_key} missing for {entity_id} after restart"
                    assert retrieved["attributes"][attr_key] == attr_value, f"Attribute {attr_key} mismatch for {entity_id}: expected {attr_value}, got {retrieved['attributes'][attr_key]}"

                print(f"✓ Entity {entity_id}: state={retrieved['state']}, attributes preserved")

            # Stop the second instance and verify thread exits
            await db_mgr2.stop()

            # Wait for thread to fully exit
            timeout = 0
            while db_mgr2.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert not db_mgr2.api_started, "DatabaseManager thread did not exit after stop command"
            await asyncio.wait_for(task2, STOP_WAIT_SECONDS)
            print("✓ DatabaseManager stopped and thread exited (second instance)")

        finally:
            # Cleanup
            shutil.rmtree(mock_base.config_root)
            print(f"✓ Cleaned up temp directory: {mock_base.config_root}")

    run_async(run_test())
    print("=== test_db_manager_persistence PASSED ===\n")


def _test_db_manager_commit_throttling(my_predbat=None):
    """Test DatabaseManager commit throttling - commits should only happen every 5 seconds when queue is empty"""
    print("\n=== Testing DatabaseManager commit throttling ===")

    async def run_test():
        mock_base = MockBase()

        # Create DatabaseManager using our mock class
        db_mgr = MockDatabaseManager()
        db_mgr.api_stop = False
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.initialize(db_enable=True, db_days=30)

        try:
            # Start the component
            task = asyncio.create_task(db_mgr.start())

            # Wait for startup
            timeout = 0
            while not db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1

            assert db_mgr.api_started, "DatabaseManager failed to start"
            print("✓ DatabaseManager started successfully")

            loop = asyncio.get_event_loop()

            # Test 1: Verify first commit happens and updates last_commit_time
            entity_id1 = "sensor.test1"
            await loop.run_in_executor(None, db_mgr.set_state_db, entity_id1, "10", {})

            # Give time for queue to be processed
            await asyncio.sleep(0.2)

            first_commit_time = db_mgr.last_commit_time
            assert first_commit_time is not None, "First commit should have happened (last_commit_time should be set)"
            print(f"✓ First commit happened at {first_commit_time}")

            # Test 2: Rapid writes within 5 seconds should NOT trigger additional commits
            await asyncio.sleep(0.1)
            await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.test2", "20", {})
            await asyncio.sleep(0.1)
            await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.test3", "30", {})
            await asyncio.sleep(0.1)
            await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.test4", "40", {})
            await asyncio.sleep(0.1)

            second_check_time = db_mgr.last_commit_time
            assert second_check_time == first_commit_time, "No commit should happen within 5 seconds of last commit"
            print(f"✓ Rapid writes within 5 seconds did not trigger new commits (last_commit_time unchanged)")

            # Test 3: Push back commit time to 6 seconds ago, then write - should trigger a new commit
            print("  Pushing last_commit_time back to 6 seconds ago to test throttle expiry...")
            db_mgr.last_commit_time = datetime.now(timezone.utc) - timedelta(seconds=6)
            pushed_back_time = db_mgr.last_commit_time

            await loop.run_in_executor(None, db_mgr.set_state_db, "sensor.test5", "50", {})
            await asyncio.sleep(0.1)  # Give time for processing

            third_commit_time = db_mgr.last_commit_time
            assert third_commit_time is not None, "Commit time should still be set"
            assert third_commit_time > pushed_back_time, "New commit should have happened after throttle expired"
            assert third_commit_time > first_commit_time, "New commit time should be later than first commit"
            time_diff = (third_commit_time - pushed_back_time).total_seconds()
            assert time_diff >= 5.0, f"Time difference should show commit happened after 5+ second gap, got {time_diff}"
            print(f"✓ After pushing time back 6s, new commit triggered at {third_commit_time}")

            # Test 4: Verify all data was persisted despite throttling
            retrieved1 = await loop.run_in_executor(None, db_mgr.get_state_db, "sensor.test1")
            retrieved2 = await loop.run_in_executor(None, db_mgr.get_state_db, "sensor.test2")
            retrieved3 = await loop.run_in_executor(None, db_mgr.get_state_db, "sensor.test3")
            retrieved4 = await loop.run_in_executor(None, db_mgr.get_state_db, "sensor.test4")
            retrieved5 = await loop.run_in_executor(None, db_mgr.get_state_db, "sensor.test5")

            assert retrieved1 is not None and retrieved1["state"] == "10", "sensor.test1 data should be persisted"
            assert retrieved2 is not None and retrieved2["state"] == "20", "sensor.test2 data should be persisted"
            assert retrieved3 is not None and retrieved3["state"] == "30", "sensor.test3 data should be persisted"
            assert retrieved4 is not None and retrieved4["state"] == "40", "sensor.test4 data should be persisted"
            assert retrieved5 is not None and retrieved5["state"] == "50", "sensor.test5 data should be persisted"
            print("✓ All data persisted correctly despite commit throttling")

            # Stop and cleanup
            await db_mgr.stop()
            timeout = 0
            while db_mgr.api_started and timeout < 50:
                await asyncio.sleep(0.1)
                timeout += 1
            await asyncio.wait_for(task, STOP_WAIT_SECONDS)

            print("✓ DatabaseManager stopped successfully")

        finally:
            # Cleanup temp directory
            shutil.rmtree(mock_base.config_root)
            print(f"✓ Cleaned up temp directory: {mock_base.config_root}")

    run_async(run_test())
    print("=== test_db_manager_commit_throttling PASSED ===\n")


def _seed_states(db_path, rows, now):
    """Create a states table containing (days_ago, keep) rows for retention tests"""
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE IF NOT EXISTS entities (entity_index INTEGER PRIMARY KEY AUTOINCREMENT, entity_name TEXT KEY UNIQUE)")
    con.execute("CREATE TABLE IF NOT EXISTS states (id INTEGER PRIMARY KEY AUTOINCREMENT, datetime TEXT KEY, entity_index INTEGER KEY, state TEXT, attributes TEXT, system TEXT, keep TEXT KEY)")
    con.execute("CREATE TABLE IF NOT EXISTS latest (entity_index INTEGER PRIMARY KEY, datetime TEXT KEY, state TEXT, attributes TEXT, system TEXT, keep TEXT KEY)")
    con.execute("INSERT OR IGNORE INTO entities (entity_index, entity_name) VALUES (1, 'sensor.test')")
    for days_ago, keep in rows:
        stamp = (now - timedelta(days=days_ago)).strftime(TIME_FORMAT_DB)
        con.execute("INSERT INTO states (datetime, entity_index, state, attributes, system, keep) VALUES (?,1,'1','{}','',?)", (stamp, keep))
    con.commit()
    con.close()


def _count_states(db_path, keep=None):
    """Count rows in the states table, optionally filtered by keep level"""
    con = sqlite3.connect(db_path)
    if keep:
        count = con.execute("SELECT COUNT(*) FROM states WHERE keep=?", (keep,)).fetchone()[0]
    else:
        count = con.execute("SELECT COUNT(*) FROM states").fetchone()[0]
    con.close()
    return count


def _corrupt_db_pages(db_path, pages=4):
    """Damage a database's b-tree pages, leaving page 1 readable so quick_check can still grade it"""
    with open(db_path, "r+b") as handle:
        handle.seek(16)
        page_size = int.from_bytes(handle.read(2), "big")
        if page_size == 1:
            page_size = 65536
        # Page 1 holds the header and the schema, so start at page 3 to keep the file openable
        handle.seek(page_size * 2)
        handle.write(b"\xa5" * (page_size * pages))


def _quarantined_files(config_root):
    """List the files quarantine has moved aside, the database itself sorting before its sidecars"""
    return sorted(f for f in os.listdir(config_root) if f.startswith("predbat.db.corrupt"))


def _test_db_engine_retention(my_predbat=None):
    """Test that db_days prunes at the right boundary and db_days_daily bounds daily rows"""
    print("\n=== Testing DatabaseEngine retention ===")
    mock_base = MockBase()
    db_path = os.path.join(mock_base.config_root, "predbat.db")
    now = mock_base.now_utc_real
    try:
        # 20/15/14.1 days old must go, 13.9/1 must stay. The 14.1 day row is the
        # regression guard: binding a datetime gave SQLite "2026-07-13 07:00:00",
        # which does not sort against the stored "2026-07-13T07:00:00.000000" form.
        _seed_states(db_path, [(20, "I"), (15, "I"), (14.1, "I"), (13.9, "I"), (1, "I"), (5, "H"), (20, "H")], now)
        engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
        assert _count_states(db_path) == 3, f"Expected 3 rows to survive the 14 day prune, got {_count_states(db_path)}"

        con = sqlite3.connect(db_path)
        oldest = con.execute("SELECT MIN(datetime) FROM states").fetchone()[0]
        con.close()
        cutoff = (now - timedelta(days=14)).strftime(TIME_FORMAT_DB)
        assert oldest >= cutoff, f"Row older than the cutoff survived: {oldest} < {cutoff}"
        print("✓ Intra-hour and hourly rows pruned at the correct day boundary")
        engine._close()

        # Daily rows are exempt from db_days but must be bounded by db_days_daily
        os.remove(db_path)
        _seed_states(db_path, [(400, "D"), (200, "D"), (30, "D"), (30, "I")], now)
        engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
        assert _count_states(db_path, "D") == 2, f"Expected 2 daily rows to survive, got {_count_states(db_path, 'D')}"
        assert _count_states(db_path, "I") == 0, "Old intra-hour row should still be pruned"
        print("✓ Daily rows survive db_days but are pruned at db_days_daily")
        engine._close()

        # now_utc_real is local-time aware in Predbat. Rows are naive UTC, so the cut-off
        # must be converted first: in GMT+2 a row 13.95 days old (inside db_days) was
        # pruned because the local wall clock reads two hours ahead of UTC.
        os.remove(db_path)
        _seed_states(db_path, [(13.95, "I"), (14.05, "I")], now)
        mock_base.now_utc_real = now.astimezone(mock_base.local_tz)
        engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
        assert _count_states(db_path, "I") == 1, f"Expected only the 14.05 day row pruned with a local-time clock, got {_count_states(db_path, 'I')} rows left"
        print("✓ Prune cut-off is taken in UTC when the clock is local-time aware")
        engine._close()
    finally:
        shutil.rmtree(mock_base.config_root)
    print("=== test_db_engine_retention PASSED ===\n")
    return False


def _test_db_engine_maintenance(my_predbat=None):
    """Test that nightly maintenance prunes and vacuums, reclaiming file space"""
    print("\n=== Testing DatabaseEngine nightly maintenance ===")
    import db_engine as db_engine_module

    original_threshold = db_engine_module.VACUUM_MIN_FREE_BYTES
    mock_base = MockBase()
    db_path = os.path.join(mock_base.config_root, "predbat.db")
    try:
        _seed_states(db_path, [(20, "I")] * 4000 + [(1, "I")] * 200, mock_base.now_utc_real)
        engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
        size_before = os.path.getsize(db_path)

        # A small free list must not trigger a vacuum - rewriting the file evicts a
        # database-sized amount of page cache, which is what pushes small machines to swap
        engine._maintenance_db()
        assert os.path.getsize(db_path) == size_before, "Vacuum should be skipped below the reclaim threshold"
        assert any("skipping vacuum" in m for m in mock_base.log_messages), "Skipped vacuum should be logged"
        assert not any("is vacuuming" in m for m in mock_base.log_messages), "No stall warning when the vacuum is skipped"
        print("✓ Vacuum skipped when there is little to reclaim")

        # Above the threshold it runs and the file shrinks
        db_engine_module.VACUUM_MIN_FREE_BYTES = 0
        try:
            engine._maintenance_db()
        finally:
            db_engine_module.VACUUM_MIN_FREE_BYTES = original_threshold

        size_after = os.path.getsize(db_path)
        assert size_after < size_before, f"VACUUM should shrink the file, {size_before} -> {size_after}"
        assert _count_states(db_path) == 200, f"Surviving rows should be intact, got {_count_states(db_path)}"
        assert any("vacuumed" in m for m in mock_base.log_messages), "Maintenance should log a summary"
        assert any(m.startswith("Warn: db_engine: Nightly maintenance is vacuuming") for m in mock_base.log_messages), "A vacuum should warn before it starts that history reads will stall"
        print(f"✓ Maintenance vacuumed {size_before} -> {size_after} bytes with 200 rows intact")
        engine._close()
    finally:
        shutil.rmtree(mock_base.config_root)
    print("=== test_db_engine_maintenance PASSED ===\n")
    return False


def _test_db_engine_corruption_recovery(my_predbat=None):
    """Test that the database is quarantined on a positive corruption verdict and kept otherwise

    Quarantine destroys history, so it takes proof of damage: either a quick_check verdict that
    grades the image bad, or a SQLite result code saying the file is not a readable database at
    all. Every other failure to open - contention, a clean verdict, a bug of our own - keeps the
    file, because the absence of a verdict is not evidence of damage.
    """
    print("\n=== Testing DatabaseEngine corruption recovery ===")
    import db_engine as db_engine_module

    original_wait = db_engine_module.DB_OPEN_RETRY_WAIT
    db_engine_module.DB_OPEN_RETRY_WAIT = 0
    real_cleanup = DatabaseEngine._cleanup_db
    real_connect = DatabaseEngine._connect

    try:
        # A transient malformed error must not kill the engine or discard the database
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")
        calls = {"count": 0}

        def flaky_cleanup(self):
            calls["count"] += 1
            if calls["count"] == 1:
                raise sqlite3.DatabaseError("database disk image is malformed")
            return real_cleanup(self)

        try:
            _seed_states(db_path, [(1, "I")], mock_base.now_utc_real)
            DatabaseEngine._cleanup_db = flaky_cleanup
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            assert _count_states(db_path) == 1, "Data should survive a transient error"
            assert not _quarantined_files(mock_base.config_root), "Database should not be quarantined after a transient error"
            print("✓ Transient malformed error retried, database preserved")
            engine._close()
        finally:
            DatabaseEngine._cleanup_db = real_cleanup
            shutil.rmtree(mock_base.config_root)

        # Contention is not damage. OperationalError is a subclass of DatabaseError, so the retry
        # loop catches it like any other - three "database is locked" errors during a restart
        # overlap were enough to quarantine a working 1.3 GB database on 2026-08-05.
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")

        def locked_cleanup(self):
            raise sqlite3.OperationalError("database is locked")

        try:
            _seed_states(db_path, [(1, "I")], mock_base.now_utc_real)
            DatabaseEngine._cleanup_db = locked_cleanup
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            assert _count_states(db_path) == 1, "A locked database must keep its data"
            assert not _quarantined_files(mock_base.config_root), "A locked database must never be quarantined"
            assert any("not corruption" in m for m in mock_base.log_messages), "Giving up on a locked database should be logged as contention"
            print("✓ Repeated lock contention left the database alone")
            engine._close()
        finally:
            DatabaseEngine._cleanup_db = real_cleanup
            shutil.rmtree(mock_base.config_root)

        # A file that grades "ok" is not a file to throw away, however stuck the cleanup is
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")

        def malformed_cleanup(self):
            raise sqlite3.DatabaseError("database disk image is malformed")

        try:
            _seed_states(db_path, [(1, "I")], mock_base.now_utc_real)
            DatabaseEngine._cleanup_db = malformed_cleanup
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            assert _count_states(db_path) == 1, "A database that grades ok must keep its data"
            assert not _quarantined_files(mock_base.config_root), "A database that grades ok must never be quarantined"
            assert any("Cleanup still failing after a clean quick_check" in m for m in mock_base.log_messages), "A cleanup still failing after a clean verdict should be logged"
            print("✓ Clean quick_check verdict kept the database despite a failing cleanup")
            engine._close()
        finally:
            DatabaseEngine._cleanup_db = real_cleanup
            shutil.rmtree(mock_base.config_root)

        # A DatabaseError carrying no SQLite result code is a bug of ours, not a verdict on the
        # file. ProgrammingError is a DatabaseError too, so quarantining on the exception class
        # alone would answer a coding mistake by destroying the user's history.
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")

        class DeadCursor:
            """A cursor that fails the way a closed connection does, with no SQLite result code"""

            def execute(self, *args):
                """Fail every statement, quick_check included"""
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

        def connect_with_dead_cursor(self):
            real_connect(self)
            self.db_cursor = DeadCursor()

        try:
            _seed_states(db_path, [(1, "I")], mock_base.now_utc_real)
            DatabaseEngine._connect = connect_with_dead_cursor
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            assert _count_states(db_path) == 1, "An error with no corruption code must keep its data"
            assert not _quarantined_files(mock_base.config_root), "An error with no corruption code must never quarantine"
            assert any("keeping the database" in m for m in mock_base.log_messages), "Keeping the database should be logged"
            print("✓ A DatabaseError with no corruption code kept the database")
            engine._close()
        finally:
            DatabaseEngine._connect = real_connect
            shutil.rmtree(mock_base.config_root)

        # A file that still opens but grades bad is the positive verdict quarantine exists for
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")
        try:
            _seed_states(db_path, [(20, "I")] * 4000, mock_base.now_utc_real)
            _corrupt_db_pages(db_path)
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            quarantined = _quarantined_files(mock_base.config_root)
            assert any("quick_check reports the image is damaged" in m for m in mock_base.log_messages), "Quarantine should follow a positive quick_check verdict"
            assert len(quarantined) == 1, f"Damaged database should be moved aside, found {quarantined}"
            assert _count_states(db_path) == 0, "A fresh database should have been created"
            assert any("Alert:" in m for m in mock_base.log_messages), "User should be notified about the data loss"
            print(f"✓ Positively damaged database quarantined as {quarantined[0]} and a fresh one started")
            engine._close()
        finally:
            shutil.rmtree(mock_base.config_root)

        # A hot journal belongs to the file it was written against - left beside the replacement
        # it would be replayed into it on the next open, damaging that one too. Driven directly
        # because SQLite tidies stale sidecars away as it opens and closes the file, so one
        # cannot be staged through the constructor.
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")
        try:
            _seed_states(db_path, [(1, "I")], mock_base.now_utc_real)
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            engine.db.close()
            for suffix in ("-journal", "-wal", "-shm"):
                with open(db_path + suffix, "wb") as handle:
                    handle.write(b"stale sidecar")
            engine._quarantine_db()
            quarantined = _quarantined_files(mock_base.config_root)
            assert len(quarantined) == 4, f"The database and its three sidecars should all move aside, found {quarantined}"
            leftovers = [f for f in os.listdir(mock_base.config_root) if f.startswith("predbat.db-")]
            assert not leftovers, f"A sidecar left beside the new database would be replayed into it, found {leftovers}"
            print("✓ Quarantine took the journal, wal and shm sidecars with the database")
            engine._close()
        finally:
            shutil.rmtree(mock_base.config_root)

        # An image SQLite cannot recognise never reaches a verdict, but it will never open
        # either. Keeping it would leave Predbat running with no history for the life of the
        # process and no notification, so an unreadable file counts as proof of damage.
        mock_base = MockBase()
        db_path = os.path.join(mock_base.config_root, "predbat.db")
        try:
            with open(db_path, "wb") as handle:
                handle.write(b"SQLite format 3\x00" + os.urandom(60000))
            engine = DatabaseEngine(mock_base, 14, db_days_daily=365)
            quarantined = _quarantined_files(mock_base.config_root)
            assert any("the image is unreadable" in m for m in mock_base.log_messages), "Quarantine should record that the image could not be read"
            assert len(quarantined) == 1, f"Unreadable database should be moved aside, found {quarantined}"
            assert _count_states(db_path) == 0, "A fresh database should have been created"
            assert any("Alert:" in m for m in mock_base.log_messages), "User should be notified about the data loss"
            print(f"✓ Unreadable database quarantined as {quarantined[0]} and a fresh one started")
            engine._close()
        finally:
            shutil.rmtree(mock_base.config_root)
    finally:
        DatabaseEngine._cleanup_db = real_cleanup
        DatabaseEngine._connect = real_connect
        db_engine_module.DB_OPEN_RETRY_WAIT = original_wait
    print("=== test_db_engine_corruption_recovery PASSED ===\n")
    return False


def _test_db_manager_maintenance_schedule(my_predbat=None):
    """Test that nightly maintenance runs once per day, in the maintenance hour"""
    print("\n=== Testing DatabaseManager maintenance schedule ===")

    class FakeEngine:
        def __init__(self):
            self.runs = 0

        def _maintenance_db(self):
            self.runs += 1

    mock_base = MockBase()
    try:
        db_mgr = MockDatabaseManager()
        db_mgr.base = mock_base
        db_mgr.log = mock_base.log
        db_mgr.last_maintenance_date = None
        db_mgr.db_engine = FakeEngine()

        real_datetime = db_manager_module.datetime

        class FrozenDatetime(real_datetime):
            frozen = None

            @classmethod
            def now(cls, tz=None):
                return cls.frozen

        db_manager_module.datetime = FrozenDatetime
        try:
            tz = mock_base.local_tz
            FrozenDatetime.frozen = real_datetime(2026, 7, 27, 14, 0, 0, tzinfo=tz)
            for _ in range(5):
                db_mgr.run_maintenance()
            assert db_mgr.db_engine.runs == 0, "Maintenance must not run outside the maintenance hour"

            FrozenDatetime.frozen = real_datetime(2026, 7, 27, db_manager_module.MAINTENANCE_HOUR, 5, 0, tzinfo=tz)
            for _ in range(20):
                db_mgr.run_maintenance()
            assert db_mgr.db_engine.runs == 1, f"Maintenance should run exactly once a night, ran {db_mgr.db_engine.runs}"

            FrozenDatetime.frozen = real_datetime(2026, 7, 28, db_manager_module.MAINTENANCE_HOUR, 5, 0, tzinfo=tz)
            db_mgr.run_maintenance()
            assert db_mgr.db_engine.runs == 2, "Maintenance should run again the following night"
            print("✓ Maintenance runs once per night, in the maintenance hour")

            # A failing vacuum must be logged rather than killing the database thread
            class BoomEngine(FakeEngine):
                def _maintenance_db(self):
                    raise RuntimeError("disk full")

            db_mgr.db_engine = BoomEngine()
            db_mgr.last_maintenance_date = None
            FrozenDatetime.frozen = real_datetime(2026, 7, 29, db_manager_module.MAINTENANCE_HOUR, 5, 0, tzinfo=tz)
            db_mgr.run_maintenance()
            assert any("Nightly maintenance failed" in m for m in mock_base.log_messages), "A failing vacuum should be logged"
            print("✓ A failing vacuum is logged, not raised")
        finally:
            db_manager_module.datetime = real_datetime
    finally:
        shutil.rmtree(mock_base.config_root)
    print("=== test_db_manager_maintenance_schedule PASSED ===\n")
    return False


def _make_db_manager(mock_base, manager_class=None):
    """Return an initialised DatabaseManager that bypasses ComponentBase, wired to mock_base"""
    db_mgr = (manager_class or MockDatabaseManager)()
    db_mgr.api_stop = False
    db_mgr.base = mock_base
    db_mgr.log = mock_base.log
    db_mgr.initialize(db_enable=True, db_days=30)
    return db_mgr


def _test_db_manager_failure_paths(my_predbat=None):
    """Test the manager when its engine can't be built, a request fails, the connection needs rebuilding or a reply never comes"""
    print("\n=== Testing DatabaseManager failure paths ===")
    mock_base = MockBase()
    real_engine_class = db_manager_module.DatabaseEngine
    real_ipc_timeout = db_manager_module.IPC_TIMEOUT
    try:
        # Test 1: an engine that can't be built marks the manager failed. start() returns without serving, and
        # a request returns None at once instead of waiting out IPC_TIMEOUT for a reply that will never come
        class BrokenEngine:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("unable to open database file")

        db_manager_module.DatabaseEngine = BrokenEngine
        db_mgr = _make_db_manager(mock_base)
        run_async(db_mgr.start())
        db_manager_module.DatabaseEngine = real_engine_class
        assert db_mgr.engine_failed, "A failed engine build should mark the manager failed"
        assert not db_mgr.api_started, "start() should not start serving without an engine"
        assert any("Failed to start database engine" in m for m in mock_base.log_messages), "The engine failure should be logged"
        started = time.monotonic()
        assert db_mgr.get_state_db("sensor.anything") is None, "A request to a failed manager should return None"
        assert time.monotonic() - started < 1.0, "A request to a failed manager should not wait for a reply"
        print("✓ An engine that can't be built fails the manager, and requests return at once")

        # Test 2: only corruption-type errors count towards a rebuild, and the fifth in a row rebuilds the connection
        class RecoveringEngine:
            def __init__(self):
                self.connects = 0
                self.cleanups = 0
                self.still_broken = False

            def _connect(self):
                self.connects += 1

            def _cleanup_db_retry(self):
                self.cleanups += 1
                if self.still_broken:
                    raise sqlite3.DatabaseError("database disk image is malformed")

        db_mgr = _make_db_manager(mock_base)
        engine = RecoveringEngine()
        db_mgr.db_engine = engine
        db_mgr.recover_from_error(RuntimeError("a bug of our own"))
        db_mgr.recover_from_error(sqlite3.OperationalError("database is locked"))
        assert db_mgr.db_error_count == 0, "Neither a non-database error nor a lock should count towards a rebuild"
        for _ in range(db_manager_module.DB_ERROR_RECOVER_AFTER - 1):
            db_mgr.recover_from_error(sqlite3.DatabaseError("database disk image is malformed"))
        assert engine.connects == 0, "The connection should not be rebuilt before DB_ERROR_RECOVER_AFTER errors"
        db_mgr.recover_from_error(sqlite3.DatabaseError("database disk image is malformed"))
        assert engine.connects == 1 and engine.cleanups == 1, f"The connection should be rebuilt once, got {engine.connects} connects, {engine.cleanups} cleanups"
        assert db_mgr.db_error_count == 0, "A rebuild should reset the error count"
        assert any("Database connection rebuilt" in m for m in mock_base.log_messages), "A rebuild should be logged"
        print("✓ Only corruption errors count, and the fifth in a row rebuilds the connection")

        # Test 3: a rebuild that fails is logged, not raised, so the database thread keeps running
        engine.still_broken = True
        for _ in range(db_manager_module.DB_ERROR_RECOVER_AFTER):
            db_mgr.recover_from_error(sqlite3.DatabaseError("database disk image is malformed"))
        assert any("Unable to recover the database" in m for m in mock_base.log_messages), "A failed rebuild should be logged"
        print("✓ A failed rebuild is logged, not raised")

        # Test 4: a request that raises in the database thread is logged and counted, and the thread goes on to
        # serve the next request, which clears the count
        class FailingWriteEngine:
            def __init__(self):
                self.closed = False

            def _set_state_db(self, *args, **kwargs):
                raise sqlite3.DatabaseError("database disk image is malformed")

            def _get_state_db(self, entity_id):
                if entity_id == "sensor.broken_read":
                    raise sqlite3.DatabaseError("database disk image is malformed")
                if entity_id == "sensor.slow_read":
                    time.sleep(0.8)
                return {"state": "on"}

            def _commit_db(self):
                pass

            def _close(self):
                self.closed = True

            def _maintenance_db(self):
                pass

        failing_engine = FailingWriteEngine()

        class FailingWriteManager(MockDatabaseManager):
            def start_engine(self):
                self.db_engine = failing_engine
                return True

        async def run_thread_test():
            thread_mgr = _make_db_manager(mock_base, FailingWriteManager)
            task = asyncio.create_task(thread_mgr.start())
            try:
                for _ in range(50):
                    if thread_mgr.api_started:
                        break
                    await asyncio.sleep(0.1)
                assert thread_mgr.api_started, "The manager should start with the fake engine"
                loop = asyncio.get_event_loop()
                await loop.run_in_executor(None, thread_mgr.set_state_db, "sensor.bad_write", "1", {}, None)
                for _ in range(50):
                    if thread_mgr.db_error_count:
                        break
                    await asyncio.sleep(0.1)
                assert thread_mgr.db_error_count == 1, f"The failed write should count one error, got {thread_mgr.db_error_count}"
                assert any("Error in database thread" in m for m in mock_base.log_messages), "The failed write should be logged"
                state = await loop.run_in_executor(None, thread_mgr.get_state_db, "sensor.good")
                assert state == {"state": "on"}, f"The thread should still serve requests after an error, got {state}"
                assert thread_mgr.db_error_count == 0, "A successful request should clear the error count"

                # A read that fails answers its caller at once with None, rather than leaving it to wait out IPC_TIMEOUT
                started = time.monotonic()
                state = await loop.run_in_executor(None, thread_mgr.get_state_db, "sensor.broken_read")
                assert state is None, f"A failed read should return None, got {state}"
                assert time.monotonic() - started < 5.0, "A failed read should not wait for IPC_TIMEOUT"
                assert not thread_mgr.queue_abandoned and not thread_mgr.queue_results, "A failed read should leave nothing behind"

                # A read that finishes after its caller gave up: the thread drops the late reply rather than keep it
                db_manager_module.IPC_TIMEOUT = 0.2
                try:
                    state = await loop.run_in_executor(None, thread_mgr.get_state_db, "sensor.slow_read")
                finally:
                    db_manager_module.IPC_TIMEOUT = real_ipc_timeout
                assert state is None, f"A read that outlives IPC_TIMEOUT should return None, got {state}"
                # Requests are served in order, so once this one is answered the slow one has been posted
                state = await loop.run_in_executor(None, thread_mgr.get_state_db, "sensor.good")
                assert state == {"state": "on"}, f"The thread should serve the next request, got {state}"
                assert not thread_mgr.queue_results, f"The late reply should have been dropped, got {thread_mgr.queue_results}"
                assert not thread_mgr.queue_abandoned, "Dropping the late reply should clear its abandoned mark"
            finally:
                await thread_mgr.stop()
                await asyncio.wait_for(task, STOP_WAIT_SECONDS)
            assert failing_engine.closed, "Stopping should close the engine"

        run_async(run_thread_test())
        print("✓ A request that fails in the database thread is logged and counted, answered at once, and the thread keeps serving")
        print("✓ A reply that arrives after its caller gave up is dropped by the database thread")

        # Test 5: with nothing serving the queue, a request that expects a reply gives up after IPC_TIMEOUT
        db_manager_module.IPC_TIMEOUT = 0.3
        db_mgr = _make_db_manager(mock_base)
        started = time.monotonic()
        assert db_mgr.send_via_ipc("get_state", {"entity_id": "sensor.unanswered"}, expect_response=True) is None, "An unanswered request should return None"
        assert time.monotonic() - started < 5.0, "An unanswered request should give up after the patched IPC_TIMEOUT, not the default"
        assert any("No response received for command 'get_state'" in m for m in mock_base.log_messages), "An unanswered request should be logged"
        print("✓ An unanswered request gives up after IPC_TIMEOUT")

        # Test 5b: the reply to a request whose caller gave up is dropped when the database thread gets to it, rather than
        # kept in queue_results for the life of the process. A reply someone is waiting for is still delivered
        abandoned_id = db_mgr.queue_id - 1
        assert abandoned_id in db_mgr.queue_abandoned, "A timed-out request should be marked abandoned"
        db_mgr.post_result(abandoned_id, [[{"state": "late"}]])
        assert abandoned_id not in db_mgr.queue_results, "A reply nobody is waiting for should be dropped"
        assert not db_mgr.queue_abandoned, "Dropping the reply should clear its abandoned mark"
        db_mgr.post_result(abandoned_id + 1, {"state": "on"})
        assert db_mgr.queue_results.get(abandoned_id + 1) == {"state": "on"}, "A reply for a waiting caller should be kept"
        print("✓ A reply that arrives after its caller gave up is dropped")

        # Test 6: an engine whose _get_history_db signature can't be read is called without from_time
        class UnreadableSignature:
            __signature__ = "not a signature"

            def __init__(self):
                self.calls = []

            def __call__(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return [[]]

        class OpaqueEngine:
            _get_history_db = UnreadableSignature()

        db_mgr.db_engine = OpaqueEngine()
        assert db_mgr.engine_accepts_from_time() is False, "An unreadable signature should be treated as not taking from_time"
        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        db_mgr.get_history_from_engine({"sensor": "sensor.x", "now": now, "days": 1, "from_time": now - timedelta(hours=1)})
        assert OpaqueEngine._get_history_db.calls == [(("sensor.x", now, 1), {})], f"from_time should not be passed, got {OpaqueEngine._get_history_db.calls}"
        print("✓ An engine with an unreadable signature is called without from_time")
    finally:
        db_manager_module.DatabaseEngine = real_engine_class
        db_manager_module.IPC_TIMEOUT = real_ipc_timeout
        shutil.rmtree(mock_base.config_root, ignore_errors=True)


def _test_db_engine_edge_cases(my_predbat=None):
    """Test the engine's fallbacks when SQLite gives no usable answer, a close fails or a notification can't be sent"""
    print("\n=== Testing DatabaseEngine edge cases ===")
    import db_engine as db_engine_module

    class NoAnswerCursor:
        """A cursor whose every query returns no row"""

        def execute(self, *args):
            return self

        def fetchone(self):
            return None

    class VerdictCursor(NoAnswerCursor):
        """A cursor whose every query returns the given single-column row"""

        def __init__(self, verdict):
            self.verdict = verdict

        def fetchone(self):
            return (self.verdict,)

    class UnclosableDb:
        """A connection whose close fails, as an already-broken one can"""

        def close(self):
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")

        def commit(self):
            pass

    # db_utc leaves a naive time alone (it is already UTC) and converts an aware one
    naive = datetime(2026, 1, 1, 12, 0, 0)
    assert db_utc(naive) is naive, "A naive time should be returned unchanged"
    assert db_utc(datetime(2026, 1, 1, 12, 0, 0, tzinfo=pytz.timezone("Etc/GMT-2"))) == datetime(2026, 1, 1, 10, 0, 0), "An aware time should be converted to naive UTC"
    print("✓ db_utc keeps naive times and converts aware ones")

    original_wait = db_engine_module.DB_OPEN_RETRY_WAIT
    db_engine_module.DB_OPEN_RETRY_WAIT = 0
    mock_base = MockBase()
    engine = None
    real_db = None
    try:
        engine = DatabaseEngine(mock_base, 14)
        real_db = engine.db

        # _freelist_bytes and _db_size report 0 rather than raising when there is nothing to read
        real_cursor = engine.db_cursor
        engine.db_cursor = NoAnswerCursor()
        assert engine._freelist_bytes() == 0, "No PRAGMA answer should count as nothing to reclaim"
        engine.db_cursor = real_cursor
        real_path = engine.db_path
        engine.db_path = os.path.join(mock_base.config_root, "missing.db")
        assert engine._db_size() == 0, "A missing file should report a size of 0"
        engine.db_path = real_path
        print("✓ Free-page and file-size checks report 0 when there is nothing to read")

        # Cleanup that keeps failing, with a quick_check that gives no verdict, keeps the database. A close that
        # fails between attempts is ignored
        attempts = {"count": 0}

        def failing_cleanup():
            attempts["count"] += 1
            raise sqlite3.DatabaseError("database disk image is malformed")

        engine._cleanup_db = failing_cleanup
        engine._connect = lambda: None
        engine.db = UnclosableDb()
        engine.db_cursor = NoAnswerCursor()
        engine._cleanup_db_retry()
        assert attempts["count"] == db_engine_module.DB_OPEN_RETRIES, f"Cleanup should be tried {db_engine_module.DB_OPEN_RETRIES} times, got {attempts['count']}"
        assert any("quick_check returned no verdict" in m for m in mock_base.log_messages), "No verdict should be logged"
        assert os.path.exists(real_path), "No verdict must keep the database"
        print("✓ No quick_check verdict keeps the database, and a failing close is ignored")

        # A clean quick_check followed by a cleanup that now works recovers in place
        def recovering_cleanup():
            attempts["count"] += 1
            if attempts["count"] <= db_engine_module.DB_OPEN_RETRIES:
                raise sqlite3.DatabaseError("database disk image is malformed")

        attempts["count"] = 0
        engine._cleanup_db = recovering_cleanup
        engine.db_cursor = VerdictCursor("ok")
        engine._cleanup_db_retry()
        assert any("Database recovered after quick_check" in m for m in mock_base.log_messages), "Recovery after a clean quick_check should be logged"
        assert os.path.exists(real_path), "A clean quick_check must keep the database"
        print("✓ A clean quick_check followed by a working cleanup recovers in place")

        # Quarantine carries on when the old connection won't close and the notification can't be sent
        del engine._cleanup_db
        del engine._connect
        real_db.close()
        engine.db = UnclosableDb()

        def failing_notify(message):
            raise RuntimeError("notify service not loaded yet")

        mock_base.call_notify = failing_notify
        engine._quarantine_db()
        assert any("Unable to send corruption notification" in m for m in mock_base.log_messages), "A failed notification should be logged"
        assert any(name.startswith("predbat.db.corrupt-") for name in os.listdir(mock_base.config_root)), "The database should be moved aside"
        assert os.path.exists(real_path) and isinstance(engine.db, sqlite3.Connection), "A fresh database should be opened"
        assert engine.db_cursor.execute("SELECT count(*) FROM states").fetchone() == (0,), "The fresh database should be empty and usable"
        print("✓ Quarantine carries on when the close and the notification fail")
    finally:
        db_engine_module.DB_OPEN_RETRY_WAIT = original_wait
        if engine is not None and not isinstance(engine.db, UnclosableDb):
            engine._close()
        if real_db is not None:
            # Closing a sqlite3 connection twice is harmless, and an assertion that fails part-way must not leave it open
            real_db.close()
        shutil.rmtree(mock_base.config_root, ignore_errors=True)
