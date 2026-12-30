# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

import tempfile
import shutil
import asyncio
import threading
import pytz
from datetime import datetime, timedelta, timezone
from db_manager import DatabaseManager
from db_engine import TIME_FORMAT_DB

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
    - Entity id case: one entity whatever capitals its id is given with

    Total: 11 sub-tests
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
        ("page_cache", _test_db_engine_page_cache, "SQLite page cache capped, results unchanged"),
        ("entity_id_case", _test_db_engine_entity_id_case, "Entity ids match whatever their case, including rows from older versions"),
        ("stop_race", _test_db_manager_stop_race, "Stop returns when the bridge thread exits before stop's signal"),
        ("bridge_closed_loop", _test_db_manager_bridge_closed_loop, "The bridge thread's last wake is safe once start()'s loop is closed"),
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


def _test_db_engine_entity_id_case(my_predbat=None):
    """
    An id with capitals (a capitalised prefix, or an entity named so in apps.yaml) is one entity for every read and write.

    Older versions stored such an id as given and read its state back by the lower-case id, so the state was never restored.
    Rows they left behind must still be found, or upgrading would lose the history kept under them.
    """
    print("\n=== Testing DatabaseEngine entity id case ===")
    from db_engine import DatabaseEngine

    mock_base = MockBase()
    engine = None
    try:
        engine = DatabaseEngine(mock_base, 30)
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        def history(entity_id):
            """The states recorded for an entity, oldest first."""
            result = engine._get_history_db(entity_id, now, days=2)
            return [item["state"] for item in result[0]] if result else None

        def add_old_row(entity_name, state, hours_ago):
            """Store a state under the name exactly as given, as older versions did."""
            when = (now - timedelta(hours=hours_ago)).strftime(TIME_FORMAT_DB)
            engine.db_cursor.execute("INSERT INTO entities (entity_name) VALUES (?)", (entity_name,))
            entity_index = engine.db_cursor.lastrowid
            engine.db_cursor.execute("INSERT INTO states (datetime, entity_index, state, attributes, system, keep) VALUES (?, ?, ?, '{}', '{}', 'D')", (when, entity_index, state))
            engine.db_cursor.execute("INSERT INTO latest (entity_index, datetime, state, attributes, system, keep) VALUES (?, ?, ?, '{}', '{}', 'D')", (entity_index, when, state))

        # A new entity is stored in lower case, and read by either form
        engine._set_state_db("sensor.House_status", "Idle", {}, now - timedelta(hours=2))
        engine._set_state_db("sensor.house_status", "Charging", {}, now - timedelta(hours=1))
        assert engine._get_all_entities_db() == ["sensor.house_status"], "Expected one lower-case entity, got {}".format(engine._get_all_entities_db())
        for entity_id in ("sensor.House_status", "sensor.house_status"):
            state = engine._get_state_db(entity_id)
            assert state and state["state"] == "Charging", "Expected {} to read back Charging, got {}".format(entity_id, state)
            assert history(entity_id) == ["Idle", "Charging"], "Expected both states in the history of {}, got {}".format(entity_id, history(entity_id))
        print("✓ An id with capitals is stored in lower case and read by either form")

        # A row from an older version is still found, and carries on in place
        add_old_row("sensor.House_soc", "40", 3)
        state = engine._get_state_db("sensor.House_soc")
        assert state and state["state"] == "40", "Expected the older row's state 40 to be restored, got {}".format(state)
        engine._set_state_db("sensor.House_soc", "50", {}, now - timedelta(hours=1))
        for entity_id in ("sensor.House_soc", "sensor.house_soc"):
            assert history(entity_id) == ["40", "50"], "Expected {} to keep its older history, got {}".format(entity_id, history(entity_id))
        assert engine._delete_state_db("sensor.house_soc"), "Expected the older row's current state to be deleted"
        assert engine._get_state_db("sensor.House_soc") is None, "Expected no state after the delete"
        print("✓ A row stored with capitals by an older version keeps its state and history")

        # With both forms stored, the lower-case one is used, whichever came first
        add_old_row("select.My_Mode", "Old", 3)
        add_old_row("select.my_mode", "Current", 2)
        add_old_row("select.other_mode", "Current", 2)
        add_old_row("select.Other_Mode", "Old", 1)
        for entity_id in ("select.My_Mode", "select.Other_Mode"):
            state = engine._get_state_db(entity_id)
            assert state and state["state"] == "Current", "Expected the lower-case row for {}, got {}".format(entity_id, state)
        print("✓ The lower-case row is preferred when both exist")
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
