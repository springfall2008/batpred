# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Unit tests for HAInterface state management operations.

Tests cover get_state, update_state, update_states, set_state, and db_mirror_list tracking.
"""

import tempfile
from datetime import datetime, timezone
from unittest.mock import patch
from db_engine import DatabaseEngine
from inverter import Inverter
from tests.test_hainterface_common import MockBase, MockDatabaseManager, create_mock_requests_response, create_ha_interface


class EngineDatabaseManager:
    """
    The DatabaseManager calls HAInterface makes, run directly on a real DatabaseEngine without the IPC thread.

    MockDatabaseManager reads an id back exactly as it was written, so it can't show the engine's own handling of case.
    """

    def __init__(self, base):
        """Open the database in base.config_root."""
        self.engine = DatabaseEngine(base, 30)

    def get_state_db(self, entity_id):
        """Read the current state of one entity."""
        return self.engine._get_state_db(entity_id)

    def get_all_entities_db(self):
        """List every entity with a current state."""
        return self.engine._get_all_entities_db()

    def set_state_db(self, entity_id, state, attributes, timestamp=None):
        """Write a state and return it in the form the HAInterface caches."""
        now_utc = (timestamp or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
        self.engine._set_state_db(entity_id, state, attributes, now_utc)
        return {"last_changed": now_utc.isoformat(), "state": state, "attributes": attributes}


def test_hainterface_get_state_no_entity(my_predbat=None):
    """Test get_state() with no entity_id returns full state dict"""
    print("\n=== Testing HAInterface get_state() no entity_id ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)

    # Initialize with some state data
    ha_interface.state_data = {"sensor.battery": {"state": "50", "attributes": {"unit": "kWh"}}, "sensor.solar": {"state": "100", "attributes": {}}}

    # Get all state
    result = ha_interface.get_state()

    if result != ha_interface.state_data:
        print("ERROR: Should return full state_data dict")
        failed += 1
    else:
        print("✓ Returned full state_data dict")

    return failed


def test_hainterface_get_state_cached(my_predbat=None):
    """Test get_state() returns cached state"""
    print("\n=== Testing HAInterface get_state() cached ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.state_data = {"sensor.battery": {"state": "50", "attributes": {"unit": "kWh", "friendly_name": "Battery"}}}

    # Test basic state retrieval
    result = ha_interface.get_state("sensor.battery")
    if result != "50":
        print(f"ERROR: Expected '50', got '{result}'")
        failed += 1
    else:
        print("✓ Retrieved cached state value")

    # Test with attribute
    result = ha_interface.get_state("sensor.battery", attribute="unit")
    if result != "kWh":
        print(f"ERROR: Expected 'kWh', got '{result}'")
        failed += 1
    else:
        print("✓ Retrieved cached attribute")

    # Test with default for missing attribute
    result = ha_interface.get_state("sensor.battery", attribute="missing", default="default_value")
    if result != "default_value":
        print(f"ERROR: Expected 'default_value', got '{result}'")
        failed += 1
    else:
        print("✓ Returned default for missing attribute")

    # Test raw mode
    result = ha_interface.get_state("sensor.battery", raw=True)
    if not isinstance(result, dict) or result.get("state") != "50":
        print("ERROR: raw=True should return full state dict")
        failed += 1
    else:
        print("✓ Returned raw state dict")

    return failed


def test_hainterface_get_state_missing_entity(my_predbat=None):
    """Test get_state() with missing entity returns default"""
    print("\n=== Testing HAInterface get_state() missing entity ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.state_data = {}

    result = ha_interface.get_state("sensor.missing", default="default_value")
    if result != "default_value":
        print(f"ERROR: Expected 'default_value', got '{result}'")
        failed += 1
    else:
        print("✓ Returned default for missing entity")

    return failed


def test_hainterface_get_state_case_insensitive(my_predbat=None):
    """Test get_state() is case-insensitive"""
    print("\n=== Testing HAInterface get_state() case sensitivity ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.state_data = {"sensor.battery": {"state": "50", "attributes": {}}}

    # Try mixed case
    result = ha_interface.get_state("Sensor.Battery")
    if result != "50":
        print("ERROR: Should be case-insensitive")
        failed += 1
    else:
        print("✓ Case-insensitive lookup works")

    return failed


def test_hainterface_get_state_db_mirror_tracking(my_predbat=None):
    """Test get_state() adds entity to db_mirror_list"""
    print("\n=== Testing HAInterface get_state() db_mirror_list tracking ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.state_data = {"sensor.battery": {"state": "50", "attributes": {}}}
    ha_interface.db_mirror_list = {}

    # Access entity
    ha_interface.get_state("sensor.battery")

    if "sensor.battery" not in ha_interface.db_mirror_list:
        print("ERROR: Entity should be added to db_mirror_list")
        failed += 1
    else:
        print("✓ Entity tracked in db_mirror_list")

    return failed


def test_hainterface_update_state_item_basic(my_predbat=None):
    """Test update_state_item() stores state in cache"""
    print("\n=== Testing HAInterface update_state_item() basic ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.db_enable = False
    ha_interface.db_mirror_ha = False
    ha_interface.state_data = {}

    item = {"state": "42", "attributes": {"unit": "kWh"}, "last_changed": "2025-12-25T10:00:00Z"}

    ha_interface.update_state_item(item, "sensor.battery", nodb=True)

    if "sensor.battery" not in ha_interface.state_data:
        print("ERROR: State should be cached")
        failed += 1
    elif ha_interface.state_data["sensor.battery"]["state"] != "42":
        print("ERROR: State value incorrect")
        failed += 1
    else:
        print("✓ State cached correctly")

    return failed


def test_hainterface_update_state_item_db_mirror(my_predbat=None):
    """Test update_state_item() calls DatabaseManager when db_mirror_ha enabled"""
    print("\n=== Testing HAInterface update_state_item() DB mirroring ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()
    mock_base.components.register_component("db", mock_db)

    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=True, db_mirror_ha=True, db_primary=False)
    ha_interface.db_enable = True
    ha_interface.db_mirror_ha = True
    ha_interface.db_primary = False
    ha_interface.db_manager = mock_db
    ha_interface.db_mirror_list = {"sensor.battery": True}
    ha_interface.state_data = {}

    item = {"state": "42", "attributes": {"unit": "kWh"}, "last_changed": "2025-12-25T10:00:00.000000+00:00"}

    ha_interface.update_state_item(item, "sensor.battery", nodb=False)

    # Verify DB was called
    if len(mock_db.set_state_calls) == 0:
        print("ERROR: DatabaseManager should be called")
        failed += 1
    else:
        print("✓ DatabaseManager set_state_db called")

    # Verify state still cached
    if "sensor.battery" not in ha_interface.state_data:
        print("ERROR: State should also be cached")
        failed += 1
    else:
        print("✓ State cached alongside DB mirror")

    return failed


def test_hainterface_update_state_item_db_mirror_no_offset(my_predbat=None):
    """Test update_state_item() mirrors a timezone-aware time when last_changed has no UTC offset or is missing"""
    print("\n=== Testing HAInterface update_state_item() DB mirroring without an offset ===")
    failed = 0

    for label, last_changed in [("no offset", "2025-12-25T10:00:00"), ("missing", None)]:
        mock_base = MockBase()
        mock_db = MockDatabaseManager()
        mock_base.components.register_component("db", mock_db)

        ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=True, db_mirror_ha=True, db_primary=False)
        ha_interface.db_enable = True
        ha_interface.db_mirror_ha = True
        ha_interface.db_primary = False
        ha_interface.db_manager = mock_db
        ha_interface.db_mirror_list = {"sensor.battery": True}
        ha_interface.state_data = {}

        item = {"state": "42", "attributes": {"unit": "kWh"}, "last_changed": last_changed}
        ha_interface.update_state_item(item, "sensor.battery", nodb=False)

        # DatabaseManager.set_state_db reads utcoffset() from the timestamp, so a naive one would crash it;
        # the mock formats it with %z, which is empty for a naive datetime
        if len(mock_db.set_state_calls) != 1:
            print("ERROR: last_changed {}: DatabaseManager should be called once, got {}".format(label, len(mock_db.set_state_calls)))
            failed += 1
        elif not mock_db.set_state_calls[0]["timestamp"].endswith("+0000"):
            print("ERROR: last_changed {}: mirrored timestamp should be UTC, got {}".format(label, mock_db.set_state_calls[0]["timestamp"]))
            failed += 1
        else:
            print("✓ last_changed {}: mirrored with a UTC timestamp".format(label))

    return failed


def test_hainterface_update_state_item_shares_long_lists(my_predbat=None):
    """
    Entities whose attributes carry the same long string list (GivTCP's 1440-entry time-slot
    'options') share one stored copy instead of one decoded copy each, without aliasing the
    caller's list or changing the caller's attributes dict.
    """
    print("\n=== Testing HAInterface update_state_item() shares identical long lists ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=False, db_mirror_ha=False, db_primary=False)

    times = ["{:02d}:{:02d}:00".format(hour, minute) for hour in range(24) for minute in range(60)]
    attrs_a = {"options": list(times), "friendly_name": "Slot A"}
    attrs_b = {"options": list(times), "friendly_name": "Slot B"}
    caller_list_a = attrs_a["options"]
    short = {"options": ["on", "off"], "friendly_name": "Short"}
    nested = {"results": [{"minute": minute} for minute in range(200)]}

    ha_interface.update_state_item({"state": "00:00:00", "attributes": attrs_a}, "select.slot_a", nodb=True)
    ha_interface.update_state_item({"state": "00:30:00", "attributes": attrs_b}, "select.slot_b", nodb=True)
    ha_interface.update_state_item({"state": "on", "attributes": short}, "select.short", nodb=True)
    ha_interface.update_state_item({"state": "1", "attributes": nested}, "sensor.nested", nodb=True)

    stored_a = ha_interface.state_data["select.slot_a"]["attributes"]
    stored_b = ha_interface.state_data["select.slot_b"]["attributes"]

    if stored_a["options"] is not stored_b["options"]:
        print("ERROR: identical long option lists should share one stored list")
        failed += 1
    if stored_a["options"] != times or stored_b["options"] != times:
        print("ERROR: shared option list content changed")
        failed += 1
    if stored_a["friendly_name"] != "Slot A" or stored_b["friendly_name"] != "Slot B":
        print("ERROR: other attributes should be kept per entity, got {} / {}".format(stored_a.get("friendly_name"), stored_b.get("friendly_name")))
        failed += 1
    if attrs_a["options"] is not caller_list_a:
        print("ERROR: the caller's attributes dict should not be modified")
        failed += 1
    caller_list_a.append("extra")
    if "extra" in stored_a["options"]:
        print("ERROR: the stored list should not alias the caller's list")
        failed += 1
    if ha_interface.get_state("select.slot_b", attribute="options") != times:
        print("ERROR: get_state should return the shared options")
        failed += 1
    if ha_interface.state_data["select.short"]["attributes"]["options"] != ["on", "off"]:
        print("ERROR: short lists should be stored unchanged")
        failed += 1
    if ha_interface.state_data["sensor.nested"]["attributes"]["results"] != nested["results"]:
        print("ERROR: non-string lists should be stored unchanged")
        failed += 1

    if not failed:
        print("✓ Identical long lists stored once, caller data untouched")
    return failed


def test_hainterface_update_state_with_api(my_predbat=None):
    """Test update_state() fetches from API"""
    print("\n=== Testing HAInterface update_state() with API ===")
    failed = 0

    mock_base = MockBase()
    # Create interface with API mode (ha_key set, no DB)
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.state_data = {}

    mock_response_data = {"state": "50", "attributes": {"unit": "kWh"}, "entity_id": "sensor.battery"}

    with patch("ha.http_get") as mock_get:
        mock_get.return_value = create_mock_requests_response(200, mock_response_data)

        ha_interface.update_state("sensor.battery")

        # Verify API was called
        if not mock_get.called:
            print("ERROR: API should be called")
            failed += 1
        else:
            print("✓ API called")

        # Verify state cached
        if "sensor.battery" not in ha_interface.state_data:
            print("ERROR: State should be cached")
            failed += 1
        elif ha_interface.state_data["sensor.battery"]["state"] != "50":
            print("ERROR: State value incorrect")
            failed += 1
        else:
            print("✓ State cached from API")

    return failed


def test_hainterface_update_state_db_primary(my_predbat=None):
    """Test update_state() routes to DB when db_primary mode"""
    print("\n=== Testing HAInterface update_state() DB primary ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()
    mock_db.state_data["sensor.battery"] = {"state": "75", "attributes": {}, "last_changed": "2025-12-25T10:00:00Z"}

    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=True, db_mirror_ha=False, db_primary=True)
    ha_interface.db_enable = True
    ha_interface.db_primary = True
    ha_interface.ha_key = None
    ha_interface.db_manager = mock_db
    ha_interface.state_data = {}

    ha_interface.update_state("sensor.battery")

    # Verify DB was queried
    if "sensor.battery" not in mock_db.get_state_calls:
        print("ERROR: DatabaseManager should be called")
        failed += 1
    else:
        print("✓ DatabaseManager queried")

    # Verify state cached
    if "sensor.battery" not in ha_interface.state_data:
        print("ERROR: State should be cached")
        failed += 1
    elif ha_interface.state_data["sensor.battery"]["state"] != "75":
        print("ERROR: State value incorrect")
        failed += 1
    else:
        print("✓ State cached from DB")

    return failed


def test_hainterface_update_states_bulk(my_predbat=None):
    """Test update_states() bulk fetches from API"""
    print("\n=== Testing HAInterface update_states() bulk ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.ha_key = "test_key"
    ha_interface.db_enable = False
    ha_interface.state_data = {}

    mock_response_data = [
        {"entity_id": "sensor.battery", "state": "50", "attributes": {"unit": "kWh"}},
        {"entity_id": "sensor.solar", "state": "100", "attributes": {"unit": "W"}},
    ]

    with patch("ha.http_get") as mock_get:
        mock_get.return_value = create_mock_requests_response(200, mock_response_data)

        ha_interface.update_states()

        # Verify API called
        if not mock_get.called:
            print("ERROR: API should be called")
            failed += 1
        else:
            print("✓ API called")

        # Verify both entities cached
        if len(ha_interface.state_data) != 2:
            print(f"ERROR: Expected 2 entities, got {len(ha_interface.state_data)}")
            failed += 1
        elif "sensor.battery" not in ha_interface.state_data or "sensor.solar" not in ha_interface.state_data:
            print("ERROR: Missing entities in cache")
            failed += 1
        else:
            print("✓ All entities cached")

    # A failed read reports it, so a reconnect's refresh can be retried (#6355)
    with patch("ha.http_get") as mock_get:
        mock_get.return_value = create_mock_requests_response(502, None)
        result = ha_interface.update_states()
    if result is not False:
        print("ERROR: a failed update_states() should return False, got {}".format(result))
        failed += 1
    else:
        print("✓ failed read reported")

    return failed


def test_hainterface_update_states_db_primary(my_predbat=None):
    """Test update_states() routes to DB in db_primary mode"""
    print("\n=== Testing HAInterface update_states() DB primary ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()
    mock_db.state_data = {
        "sensor.battery": {"state": "50", "attributes": {}, "last_changed": "2025-12-25T10:00:00Z"},
        "sensor.solar": {"state": "100", "attributes": {}, "last_changed": "2025-12-25T10:00:00Z"},
    }

    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=True, db_mirror_ha=False, db_primary=True)
    ha_interface.db_enable = True
    ha_interface.db_primary = True
    ha_interface.ha_key = None
    ha_interface.db_manager = mock_db
    ha_interface.state_data = {}

    ha_interface.update_states()

    # Verify DB queried
    if len(mock_db.get_state_calls) == 0:
        print("ERROR: DatabaseManager should be called")
        failed += 1
    else:
        print("✓ DatabaseManager queried")

    # Verify entities cached
    if len(ha_interface.state_data) != 2:
        print(f"ERROR: Expected 2 entities, got {len(ha_interface.state_data)}")
        failed += 1
    else:
        print("✓ All entities cached from DB")

    return failed


def test_hainterface_dummy_restored_after_restart_db_primary(my_predbat=None):
    """
    A create_entity() dummy keeps its value over a restart when Predbat's own database is the data source.

    The engine used to write an id as given but read a state back by its lower-case form, so a dummy named with the
    capitals of its inverter type was never restored, and every restart put it back to its default. Lower-case dummy
    ids and the engine ignoring case now each prevent that; the engine's own cases are in test_db_manager.py.
    """
    print("\n=== Testing HAInterface dummy entity restored after a restart, DB primary ===")
    failed = 0

    with tempfile.TemporaryDirectory() as config_root:

        def start():
            """Start Predbat on the database: a fresh HAInterface with its states read in, and an SK inverter using it."""
            base = MockBase()
            base.config_root = config_root
            base.now_utc_real = datetime.now(timezone.utc)
            ha_interface = create_ha_interface(base, ha_key=None, db_enable=True, db_mirror_ha=False, db_primary=True)
            ha_interface.db_manager = EngineDatabaseManager(base)
            ha_interface.state_data = {}
            ha_interface.update_states()
            base.get_state_wrapper = ha_interface.get_state
            base.set_state_wrapper = ha_interface.set_state
            inverter = object.__new__(Inverter)
            inverter.base = base
            inverter.log = base.log
            inverter.id = 0
            inverter.inverter_type = "SK"
            inverter.created_attributes = {}
            return ha_interface, inverter

        ha_interface, inverter = start()
        try:
            entity_id = inverter.create_entity("charge_rate", 0)
            created = ha_interface.get_state(entity_id)
            ha_interface.set_state(entity_id, 2600, {})
        finally:
            ha_interface.db_manager.engine._close()
        if str(created) != "0":
            print("ERROR: A new dummy should start at its default of 0, got {}".format(created))
            failed += 1

        ha_interface, inverter = start()
        try:
            restored = ha_interface.get_state(entity_id)
            entity_id_again = inverter.create_entity("charge_rate", 0)
            kept = ha_interface.get_state(entity_id_again)
        finally:
            ha_interface.db_manager.engine._close()
        if str(restored) != "2600":
            print("ERROR: {} should be restored from the database as 2600, got {}".format(entity_id, restored))
            failed += 1
        if str(kept) != "2600":
            print("ERROR: {} should not be put back to its default on a restart, got {}".format(entity_id_again, kept))
            failed += 1

    if not failed:
        print("✓ Dummy entity kept its value over a restart")
    return failed


def test_hainterface_set_state_basic(my_predbat=None):
    """Test set_state() with API only"""
    print("\n=== Testing HAInterface set_state() basic ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=False, db_mirror_ha=False, db_primary=False)
    ha_interface.ha_key = "test_key"
    ha_interface.db_enable = False
    ha_interface.db_mirror_ha = False
    ha_interface.state_data = {}

    with patch("ha.http_post") as mock_post, patch("ha.http_get") as mock_get:
        mock_post.return_value = create_mock_requests_response(200, {})
        mock_get.return_value = create_mock_requests_response(200, {"state": "75", "attributes": {"unit": "kWh"}, "entity_id": "sensor.battery"})

        ha_interface.set_state("sensor.battery", "75", {"unit": "kWh"})

        # Verify POST called
        if not mock_post.called:
            print("ERROR: POST API should be called")
            failed += 1
        else:
            print("✓ POST API called")

        # Verify GET called (for update_state)
        if not mock_get.called:
            print("ERROR: GET API should be called for refresh")
            failed += 1
        else:
            print("✓ GET API called to refresh state")

    return failed


def test_hainterface_set_state_db_mirror(my_predbat=None):
    """Test set_state() with DB mirroring enabled"""
    print("\n=== Testing HAInterface set_state() DB mirroring ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()

    # DB mirroring requires ha_key (API mode) with db_mirror_ha=True
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=True, db_mirror_ha=True, db_primary=False)
    ha_interface.db_manager = mock_db
    ha_interface.state_data = {}

    # Add entity to db_mirror_list so it will be mirrored
    ha_interface.db_mirror_list["sensor.battery"] = True

    with patch("ha.http_post") as mock_post, patch("ha.http_get") as mock_get:
        mock_post.return_value = create_mock_requests_response(200, {})
        mock_get.return_value = create_mock_requests_response(200, {"state": "80", "attributes": {"unit": "kWh"}})

        ha_interface.set_state("sensor.battery", "80", {"unit": "kWh"})

    # Verify DB called
    if len(mock_db.set_state_calls) == 0:
        print("ERROR: DatabaseManager should be called")
        failed += 1
    else:
        db_call = mock_db.set_state_calls[0]
        if db_call["entity_id"] != "sensor.battery" or db_call["state"] != "80":
            print("ERROR: Wrong parameters to set_state_db")
            failed += 1
        else:
            print("✓ DatabaseManager set_state_db called correctly")

    # Verify state cached
    if "sensor.battery" not in ha_interface.state_data:
        print("ERROR: State should be cached")
        failed += 1
    else:
        print("✓ State cached")

    return failed


def test_hainterface_set_state_db_primary(my_predbat=None):
    """Test set_state() in DB primary mode (no API)"""
    print("\n=== Testing HAInterface set_state() DB primary ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()

    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=True, db_mirror_ha=False, db_primary=True)
    ha_interface.ha_key = None
    ha_interface.db_enable = True
    ha_interface.db_mirror_ha = False
    ha_interface.db_primary = True
    ha_interface.db_manager = mock_db
    ha_interface.state_data = {}

    with patch("ha.http_post") as mock_post:
        ha_interface.set_state("sensor.battery", "90", {})

        # Verify NO API call
        if mock_post.called:
            print("ERROR: API should not be called in DB primary mode")
            failed += 1
        else:
            print("✓ No API call in DB primary mode")

    # Verify DB called
    if len(mock_db.set_state_calls) == 0:
        print("ERROR: DatabaseManager should be called")
        failed += 1
    else:
        print("✓ DatabaseManager called")

    return failed


def test_hainterface_delete_state_db_primary(my_predbat=None):
    """Test delete_state() prevents a DB-primary state from being restored."""
    print("\n=== Testing HAInterface delete_state() DB primary ===")
    failed = 0

    mock_base = MockBase()
    mock_db = MockDatabaseManager()
    mock_db.state_data["sensor.battery"] = {"state": "90", "attributes": {}, "last_changed": "2025-12-25T10:00:00Z"}

    ha_interface = create_ha_interface(mock_base, ha_key=None, db_enable=True, db_mirror_ha=False, db_primary=True)
    ha_interface.db_manager = mock_db
    ha_interface.state_data = {"sensor.battery": {"state": "90", "attributes": {}}}
    ha_interface.db_mirror_list = {"Sensor.Battery": True, "sensor.battery": True}

    result = ha_interface.delete_state("Sensor.Battery")
    ha_interface.update_states()

    if result is not True:
        print("ERROR: Successful state deletion should return True")
        failed += 1
    if mock_db.delete_state_calls != ["sensor.battery"]:
        print("ERROR: DatabaseManager delete_state_db should receive the canonical entity ID")
        failed += 1
    if "sensor.battery" in mock_db.state_data or "sensor.battery" in ha_interface.state_data:
        print("ERROR: Deleted DB-primary state should not be restored")
        failed += 1
    if ha_interface.db_mirror_list:
        print("ERROR: Delete should clear mixed-case and canonical mirror tracking")
        failed += 1
    ha_interface.db_manager.delete_state_db = lambda entity_id: None
    if ha_interface.delete_state("sensor.missing"):
        print("ERROR: Failed persistent deletion should return False")
        failed += 1
    ha_interface.db_manager = None
    if ha_interface.delete_state("sensor.missing"):
        print("ERROR: Missing enabled DatabaseManager should return False")
        failed += 1
    return failed


def test_hainterface_db_mirror_list_tracking(my_predbat=None):
    """Test db_mirror_list is tracked across operations"""
    print("\n=== Testing HAInterface db_mirror_list tracking ===")
    failed = 0

    mock_base = MockBase()
    ha_interface = create_ha_interface(mock_base, ha_key="test_key", db_enable=True, db_mirror_ha=True, db_primary=False)
    ha_interface.ha_key = "test_key"
    ha_interface.db_enable = True
    ha_interface.db_mirror_ha = True
    ha_interface.state_data = {"sensor.battery": {"state": "50", "attributes": {}}}
    ha_interface.db_mirror_list = {}

    # Test get_state adds to list
    ha_interface.get_state("sensor.battery")
    if "sensor.battery" not in ha_interface.db_mirror_list:
        print("ERROR: get_state should add to db_mirror_list")
        failed += 1
    else:
        print("✓ get_state adds to db_mirror_list")

    # Test update_state adds to list
    ha_interface.db_mirror_list = {}
    with patch("ha.http_get"):
        ha_interface.update_state("sensor.solar")
    if "sensor.solar" not in ha_interface.db_mirror_list:
        print("ERROR: update_state should add to db_mirror_list")
        failed += 1
    else:
        print("✓ update_state adds to db_mirror_list")

    # Test set_state adds to list
    ha_interface.db_mirror_list = {}
    mock_db = MockDatabaseManager()
    ha_interface.db_manager = mock_db
    with patch("ha.http_post") as mock_post, patch("ha.http_get") as mock_get:
        mock_post.return_value = create_mock_requests_response(200, {})
        mock_get.return_value = create_mock_requests_response(200, {"state": "100", "attributes": {}})
        ha_interface.set_state("sensor.grid", "100", {})
    if "sensor.grid" not in ha_interface.db_mirror_list:
        print("ERROR: set_state should add to db_mirror_list")
        failed += 1
    else:
        print("✓ set_state adds to db_mirror_list")

    return failed


def run_hainterface_state_tests(my_predbat):
    """Run all HAInterface state management tests"""
    print("\n" + "=" * 80)
    print("HAInterface State Management Tests")
    print("=" * 80)

    failed = 0

    # get_state tests
    failed += test_hainterface_get_state_no_entity(my_predbat)
    failed += test_hainterface_get_state_cached(my_predbat)
    failed += test_hainterface_get_state_missing_entity(my_predbat)
    failed += test_hainterface_get_state_case_insensitive(my_predbat)
    failed += test_hainterface_get_state_db_mirror_tracking(my_predbat)

    # update_state_item tests
    failed += test_hainterface_update_state_item_basic(my_predbat)
    failed += test_hainterface_update_state_item_db_mirror(my_predbat)
    failed += test_hainterface_update_state_item_db_mirror_no_offset(my_predbat)
    failed += test_hainterface_update_state_item_shares_long_lists(my_predbat)

    # update_state tests
    failed += test_hainterface_update_state_with_api(my_predbat)
    failed += test_hainterface_update_state_db_primary(my_predbat)

    # update_states tests
    failed += test_hainterface_update_states_bulk(my_predbat)
    failed += test_hainterface_update_states_db_primary(my_predbat)
    failed += test_hainterface_dummy_restored_after_restart_db_primary(my_predbat)

    # set_state tests
    failed += test_hainterface_set_state_basic(my_predbat)
    failed += test_hainterface_set_state_db_mirror(my_predbat)
    failed += test_hainterface_set_state_db_primary(my_predbat)
    failed += test_hainterface_delete_state_db_primary(my_predbat)

    # db_mirror_list tracking
    failed += test_hainterface_db_mirror_list_tracking(my_predbat)

    print("\n" + "=" * 80)
    if failed == 0:
        print("✅ All HAInterface state tests passed!")
    else:
        print(f"❌ {failed} HAInterface state test(s) failed")
    print("=" * 80 + "\n")

    return failed
