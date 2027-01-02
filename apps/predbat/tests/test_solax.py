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
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, AsyncMock
import json
from solax import (
    SolaxAPI,
    SOLAX_MIN_RESERVE_PERCENT,
    SOLAX_COUNTER_DIP_HOLD_HOURS,
    SOLAX_CONTROL_RETRY_BACKOFF,
    SOLAX_CONTROL_RETRY_MAX,
    SOLAX_PLANT_INFO_MAX_AGE,
    SOLAX_DEVICE_INFO_MAX_AGE,
    SOLAX_CACHE_EXPIRY_HOURS,
    SOLAX_INFO_RETRY_MINUTES,
)
from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session
from inverter import Inverter
from const import MINUTE_WATT


class MockSolaxAPI(SolaxAPI):
    """Mock SolaxAPI class for testing without ComponentBase dependencies"""

    def __init__(self, prefix="predbat"):
        # Don't call parent __init__ to avoid ComponentBase
        self.prefix = prefix
        self.controls = {}
        self.plant_inverters = {}
        self.plant_batteries = {}
        self.plant_info = []
        self.device_info = {}
        self.realtime_data = {}
        self.realtime_device_data = {}
        self.realtime_plant_failed = set()  # Plants whose last realtime read failed
        self.realtime_device_failed = set()  # Devices whose last realtime read failed
        self.plant_pv_from_devices = {}  # Last measured sum by plant
        self.counter_last = {}  # Last value published for each lifetime counter
        self.counter_dip_since = {}  # When a lifetime counter first read lower than its last published value
        self.counter_stored = {}  # Last values restored from storage, used when the sensor is gone
        self.counter_save_due = False  # A dip started or ended, save the counter state now
        self.counter_saved = None  # When the counter state was last saved
        self.plant_no_pv_warned = set()  # Plants already warned for having no PV source
        self._storage = None  # No storage cache by default in tests
        self.log_messages = []
        self.dashboard_items = {}
        self.current_mode_hash = None
        self.current_mode_hash_timestamp = None
        self.freeze_charge_min_soc = None  # Held minSoc floor while freeze charge is active
        self.failed_mode_hash = None  # Backoff state for a mode the inverter rejected
        self.failed_mode_retry_time = None
        self.failed_mode_count = 0
        self.args = {}  # Configuration arguments
        self.plant_list = []  # List of plant IDs
        self.automatic = False  # Automatic config flag
        self.enable_controls = False  # Controls enable flag
        self.have_set_default_mode = False  # Track if default mode set

        # Track method calls for testing
        self.self_consume_mode_called = False
        self.soc_target_control_mode_called = False
        self.last_mode_call = None

        # Mock timezone
        self.local_tz = timezone.utc
        self.mock_time = None  # For time mocking in tests

        # Authentication attributes for testing
        self.client_id = "test_client_id"
        self.client_secret = "test_secret"
        self.base_url = "https://openapi-eu.solaxcloud.com"
        self.access_token = None
        self.token_expiry = None
        self.error_count = 0

    @property
    def storage(self):
        """Mock storage component, ComponentBase resolves this from the base object which tests do not have"""
        return self._storage

    @storage.setter
    def storage(self, value):
        """Allow tests to install a mock storage backend"""
        self._storage = value

    def log(self, message):
        """Mock log method"""
        self.log_messages.append(message)
        print(message)

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Mock dashboard_item method"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes}

    def get_state_wrapper(self, entity_id, default=None):
        """Mock get_state_wrapper method"""
        if entity_id in self.dashboard_items:
            return self.dashboard_items[entity_id]["state"]
        return default

    def set_state_wrapper(self, entity_id, state):
        """Mock set_state_wrapper method"""
        self.dashboard_items[entity_id] = {"state": state, "attributes": {}}

    def get_arg(self, key, default=None):
        """Mock get_arg method"""
        return self.args.get(key, default)

    def set_arg(self, key, value):
        """Mock set_arg method"""
        self.args[key] = value

    def update_success_timestamp(self):
        """Mock update_success_timestamp method"""
        pass

    async def set_default_work_mode(self, sn_list, business_type=None, mode="selfuse", min_soc=SOLAX_MIN_RESERVE_PERCENT):
        """Mock set_default_work_mode - calls set_work_mode (which can be mocked in tests)"""
        self.set_default_work_mode_called = True
        self.last_work_mode = mode
        self.last_min_soc = min_soc
        min_soc = max(SOLAX_MIN_RESERVE_PERCENT, min(100, min_soc))
        # Call set_work_mode (tests can mock this)
        success = await self.set_work_mode(mode, sn_list, min_soc, 100, 0, "00:00", "00:00", "00:00", "23:59", business_type=business_type)
        if success:
            self.log(f"SolaX API: Set default work mode to {mode} for device {sn_list}")
        else:
            self.log(f"Warn: SolaX API: Failed to set default work mode to {mode} for device {sn_list}")
        return success

    # Don't override these - let tests call real methods from SolaxAPI and mock send_command_and_wait


# Discovery catalogue reporter

DISCOVERY_PLANT = "1618699116555534337"
DISCOVERY_INVERTER = "H1231231932123"
DISCOVERY_BATTERY = "TP123456123123"


def _discovery_solax(plants=1):
    """A SolaxAPI holding `plants` battery plants, each with one hybrid inverter and one battery."""
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")
    api.automatic = True
    for index in range(plants):
        plant = str(int(DISCOVERY_PLANT) + index)
        inverter = DISCOVERY_INVERTER[:-1] + str(index)
        battery = DISCOVERY_BATTERY[:-1] + str(index)
        api.plant_info.append({"plantId": plant, "plantName": "Smith Family Home", "batteryCapacity": 15.0, "pvCapacity": 8.5})
        api.plant_inverters[plant] = [inverter]
        api.plant_batteries[plant] = [battery]
        api.device_info[inverter] = {"deviceSn": inverter, "deviceType": 1, "plantId": plant, "deviceModel": 14, "ratedPower": 10.0, "armVersion": "1.51", "dspVersion": "1.55", "registerNo": "SY1231321312", "onlineStatus": 1}
        api.device_info[battery] = {"deviceSn": battery, "deviceType": 2, "plantId": plant, "deviceModel": 1, "ratedPower": 5.0, "softwareVersion": "3.16", "onlineStatus": 1}
    return api


def _solax_discovery_tests():
    """Discovery reporter tests; raise AssertionError on failure."""
    import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
    from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase
    from solax import SolaxAPI

    print("\n=== Testing SolaX discovery reporter ===")

    # test_solax_catalogue_none_without_a_battery_plant
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")
    assert api.build_discovery() is None
    api.plant_inverters["p1"] = ["INV001"]
    api.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "p1", "ratedPower": 10.0}
    assert api.build_discovery() is None, "a plant with no battery is not configured, so not reported"
    print("✓ no record without a battery plant")

    # test_solax_record_shape
    report = _discovery_solax().build_discovery()
    record = report["inverters"][0]
    inverter = DISCOVERY_INVERTER[:-1] + "0"
    assert report["automatic"] is True
    assert record["device_id"] == "solax:" + inverter, record
    assert record["inverter_type"] == "SolaxCloud" and record["composition"] == "direct" and record["functions"] == ["solar", "battery"]
    assert record["hardware_ids"] == {"serial": inverter} and record["account_ids"] == {"plant_id": DISCOVERY_PLANT}
    assert record["info"] == {"vendor": "SolaX", "model": "X3-Hybrid-G4", "firmware": "ARM 1.51 DSP 1.55"}, record["info"]
    assert record["ratings"] == {"inverter_limit": 10000.0, "soc_max": 15.0, "battery_rate_max": 5000.0}, record["ratings"]
    assert record["entities"]["battery_min_soc"] == {"value": SOLAX_MIN_RESERVE_PERCENT, "access": "r"}
    assert record["entities"]["battery_power"]["invert"] is True
    assert "Smith" not in str(report) and "SY1231321312" not in str(report), "plant name and dongle serial are not reported"
    print("✓ record shape")

    # test_solax_record_rebuilds_its_inverter_def_row
    assert_definition_complete(validated_inverters(_discovery_solax().build_discovery())[0], SolaxAPI.WRITE_AND_POLL_SLEEP)
    print("✓ record rebuilds the SolaxCloud row")

    # test_solax_record_agrees_with_automatic_config / test_solax_two_plants_two_records
    for plants in (1, 2):
        api = _discovery_solax(plants)
        records = validated_inverters(api.build_discovery())
        assert len(records) == plants
        captured = api._legacy_bindings()
        for index, record in enumerate(records):
            assert_record_agrees(record, captured, index=index)
            assert_record_binds_nothing_extra(record, captured, index=index)
        assert ("battery_temperature_history" in records[0]["entities"]) and all("battery_temperature_history" not in record["entities"] for record in records[1:])
    print("✓ records agree with the legacy bindings, one per plant")

    # test_solax_round_trip_keeps_plant_id_readable
    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("solax", _discovery_solax().build_discovery())
    catalogue = str(coordinator.catalogue())
    assert "sensor.predbat_solax_{}_battery_soc".format(DISCOVERY_PLANT) in catalogue, "the plant id is not secret, and stays readable inside entity ids"
    assert inverter in catalogue
    assert not [line for line in logs if line.startswith("Warn")], logs
    print("✓ round trip keeps the plant id readable")

    # test_solax_record_reports_hybrid_from_the_model_code
    # Each inverter in the plant states its own model's verdict and the plant record combines them as the site rule
    # does: any AC-coupled unit -> False, else any hybrid -> True, else absent. A PV-only or unnamed model says nothing.
    second = DISCOVERY_INVERTER[:-1] + "9"
    cases = [
        ("X3-Hybrid-G4", [14], None, True),
        ("X-Hybrid", [2], None, True),
        ("X1-Hybrid-G3", [3], None, True),
        ("X3-Hybrid-G1/G2", [5], None, True),
        ("A1-Hybrid", [10], None, True),
        ("X1-Hybrid-G4", [15], None, True),
        ("A1-HYB-G2", [19], None, True),
        ("X3-HYB-G4 PRO", [32], None, True),
        ("A1-HYB-G3", [47], None, True),
        ("X1-Hybrid-LV", [102], None, True),
        ("X1-AC", [9], None, False),
        ("A1-AC-G2", [20], None, False),
        ("X3-ULT names no coupling", [25], None, "absent"),
        ("X1-IES names no coupling", [23], None, "absent"),
        ("no model code", [None], None, "absent"),
        ("an unlisted code", [999], None, "absent"),
        ("a commercial code is not the residential table", [14], 4, "absent"),
        ("hybrid beside an AC-coupled unit", [14, 9], None, False),
        ("AC-coupled unit listed first", [9, 14], None, False),
        ("hybrid beside a PV-only string inverter", [4, 14], None, True),
        ("hybrid beside a model that names no coupling", [14, 25], None, True),
    ]
    for label, codes, business_type, expected in cases:
        api = _discovery_solax()
        plant = DISCOVERY_PLANT
        serials = [inverter, second][: len(codes)]
        api.plant_inverters[plant] = list(serials)
        for sn, code in zip(serials, codes):
            device = dict(api.device_info[inverter], deviceSn=sn)
            if code is None:
                device.pop("deviceModel", None)
            else:
                device["deviceModel"] = code
            if business_type is not None:
                device["businessType"] = business_type
            api.device_info[sn] = device
        record = validated_inverters(api.build_discovery())[0]
        actual = record.get("hybrid", "absent")
        assert actual == expected and type(actual) is type(expected), "{}: expected hybrid {!r}, got {!r}".format(label, expected, actual)
    print("✓ hybrid follows the model code table")

    # test_solax_catalogue_filed_before_automatic_config
    api = _discovery_solax()
    filed = []
    api.report_discovery = filed.append
    seen = []

    async def recording_automatic_config():
        """Stand in for automatic_config(): note how many reports were filed when it was asked."""
        seen.append(len(filed))
        return True

    api.automatic_config = recording_automatic_config
    result, _, _ = asyncio.run(run_one_cycle(api, 0, True))
    assert result is True
    assert seen == [1] and filed[0]["inverters"][0]["device_id"] == "solax:" + inverter, (seen, filed)
    print("✓ report filed before automatic_config() is asked")


def _apply_legacy(api):
    """Write api._legacy_bindings() with set_arg, as the previous automatic_config() did; return the bindings."""
    bindings = api._legacy_bindings()
    for setting, value in bindings.items():
        api.set_arg(setting, value)
    return bindings


def _recording_opt_in(api, answer=True):
    """Replace api's coordinator calls and setters with recorders: (opt-in keyword dicts, refresh count list, set_arg calls)."""
    opt_ins, refreshes, writes = [], [], []

    def allow(**kwargs):
        """Record one opt-in and answer as the coordinator would."""
        opt_ins.append(kwargs)
        return answer

    api.allow_automatic_config = allow
    api.refresh_discovery = lambda: refreshes.append(1)
    api.set_arg = lambda *args, **kwargs: writes.append(args)
    api.set_arg_auto = lambda *args, **kwargs: writes.append(args)
    return opt_ins, refreshes, writes


def _solax_site(plants=1, apps_yaml=None, gecloud_records=None):
    """
    A real SolaxAPI on a MockBase with a real Coordinator (CoordinatorHarness), opted in as run() would: (base, api, log lines).

    plants battery plants as _discovery_solax() builds them. apps_yaml is the snapshot (and the starting args);
    gecloud_records, when given, are filed first as an opted-in gecloud report.
    """
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    if gecloud_records is not None:
        harness.coordinator.allow_automatic("gecloud")
        harness.coordinator.report("gecloud", {"automatic": True, "inverters": gecloud_records})
    api = SolaxAPI(base, client_id="c", client_secret="s", region="eu", automatic=True)
    api.component_name = "solax"
    harness.register("solax", api)
    source = _discovery_solax(plants)
    api.plant_info = source.plant_info
    api.plant_inverters = source.plant_inverters
    api.plant_batteries = source.plant_batteries
    api.device_info = source.device_info
    assert asyncio.run(api.automatic_config()) is True
    return base, api, harness.log_lines


def _assert_solax_matches_legacy(base, api, offset=0):
    """Every key the previous automatic configuration bound has the same value in args, SolaX's slots starting at offset.

    Summed settings are compared by what they count, battery_power_invert as a bool, inverter_type and num_inverters
    after the offset manual slots, and the scalar site setting directly.
    """
    from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, slot_value
    from tests.test_discovery_automatic import _summed_ids

    legacy = api._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    for setting, value in legacy.items():
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert _summed_ids(live) == _summed_ids(value), (setting, live, value)
        elif setting == "num_inverters":
            assert live == value + offset, (setting, live, value)
        elif setting == "inverter_type":
            assert list(live)[offset:] == value, (setting, live, value)
        elif not isinstance(value, list):
            assert live == value, (setting, live, value)
        elif setting in INVERT_SETTINGS:
            assert [str(entry).lower() == "true" for entry in value] == [str(slot_value(live, offset + index)).lower() == "true" for index in range(len(value))], (setting, live, value)
        else:
            assert [slot_value(live, offset + index) for index in range(len(value))] == value, (setting, live, value)


def _solax_automatic_tests():
    """Automatic configuration through the discovery coordinator; raise AssertionError on failure."""
    from tests.test_discovery_automatic import _checker_warnings, _ge_record, _ro

    print("\n=== Testing SolaX automatic configuration through discovery ===")

    # test_solax_legacy_bindings_one_and_two_plants
    for plants in (1, 2):
        api = _discovery_solax(plants)
        legacy = api._legacy_bindings()
        first = DISCOVERY_PLANT
        assert legacy["inverter_type"] == ["SolaxCloud"] * plants and legacy["num_inverters"] == plants, legacy
        assert legacy["battery_power_invert"] == ["True"] * plants, legacy["battery_power_invert"]
        assert legacy["battery_min_soc"] == [SOLAX_MIN_RESERVE_PERCENT] * plants, legacy["battery_min_soc"]
        assert legacy["battery_temperature_history"] == "sensor.predbat_solax_{}_battery_temperature".format(first), legacy["battery_temperature_history"]
        assert legacy["reserve"][0] == "number.predbat_solax_{}_setting_reserve".format(first), legacy["reserve"]
        assert not api.args, "pure: nothing written"
    empty = MockSolaxAPI()
    empty.initialize(client_id="test", client_secret="test", region="eu")
    empty.plant_inverters["p1"] = ["INV001"]
    empty.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "p1"}
    assert empty._legacy_bindings() == {}, "no plant with both an inverter and a battery binds nothing"
    print("✓ legacy bindings")

    # test_solax_automatic_config_opts_in
    api = _discovery_solax()
    opt_ins, refreshes, writes = _recording_opt_in(api)
    assert asyncio.run(api.automatic_config()) is True
    # The plant id names SolaX's entities (predbat_solax_<plant>_...), so a hand-written copy of them is taken over by it
    assert opt_ins == [{"match_account_ids": True}], opt_ins
    assert refreshes == [1], refreshes
    assert writes == [], writes
    print("✓ opts in with the defaults and writes nothing itself")

    # test_solax_automatic_config_no_battery_plant
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")
    api.automatic = True
    api.plant_inverters["p1"] = ["INV001"]
    api.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "p1"}
    opt_ins, _, _ = _recording_opt_in(api)
    assert asyncio.run(api.automatic_config()) is False
    assert asyncio.run(api.automatic_config()) is False
    no_plant = [line for line in api.log_messages if line.startswith("Warn: SolaX API: No plants with inverters and batteries found")]
    assert len(no_plant) == 1, api.log_messages
    assert opt_ins == [], "nothing to configure: no opt-in"
    print("✓ no battery plant: False, one Warn, never raises")

    # test_solax_run_without_a_battery_plant_is_an_error
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")
    api.automatic = True
    api.plant_inverters["p1"] = ["INV001"]
    api.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "p1"}
    _recording_opt_in(api)
    filed, stamped = [], []
    api.refresh_discovery = lambda: filed.append(1)
    api.update_success_timestamp = lambda: stamped.append(1)
    result, _, _ = asyncio.run(run_one_cycle(api, 0, True))
    assert result is False, "no plant Predbat can drive is an error"
    assert filed == [1] and stamped == [], (filed, stamped)
    print("✓ run() without a battery plant: report filed, returns False")

    # test_solax_no_coordinator_warns_once
    api = _discovery_solax()
    _recording_opt_in(api, answer=False)
    assert asyncio.run(api.automatic_config()) is False
    assert asyncio.run(api.automatic_config()) is False
    unavailable = [line for line in api.log_messages if line == "Warn: SolaX API: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"]
    assert len(unavailable) == 1, api.log_messages
    print("✓ no coordinator: one Warn")

    # test_solax_run_asks_until_opted_in
    api = _discovery_solax()
    api.plant_list = []
    _recording_opt_in(api)
    api.automatic_config = AsyncMock(side_effect=[False, True])
    for cycle in range(3):
        result, _, _ = asyncio.run(run_one_cycle(api, cycle * 60, cycle == 0))
        assert result is True, cycle
    assert api.automatic_config.await_count == 2, api.automatic_config.await_count
    print("✓ run() asks until opted in")

    # test_accept_solax_one_plant / two plants
    for plants in (1, 2):
        base, api, lines = _solax_site(plants)
        assert base.args["inverter_type"] == ["SolaxCloud"] * plants and base.args["num_inverters"] == plants, (base.args.get("inverter_type"), base.args.get("num_inverters"))
        _assert_solax_matches_legacy(base, api)
        assert not _checker_warnings(lines, "SolaX API"), _checker_warnings(lines, "SolaX API")
        assert "SolaX API: discovery configuration matches the previous automatic configuration" in lines, lines
    print("✓ accept one and two plants")

    # test_accept_solax_manual_slot_kept
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, lines = _solax_site(apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GE", "SolaxCloud"] and base.args["num_inverters"] == 2, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert base.args["charge_rate"][0] == "number.givtcp_charge_rate", base.args.get("charge_rate")
    _assert_solax_matches_legacy(base, api, offset=1)
    assert not _checker_warnings(lines, "SolaX API"), _checker_warnings(lines, "SolaX API")
    assert not [line for line in lines if "configured by hand" in line], lines
    print("✓ accept a manual slot kept")

    # test_accept_solax_leftover_modbus_slot_warns
    apps_yaml = {"num_inverters": 1, "inverter_type": ["SX4"], "charge_rate": ["number.solax_charge_rate"]}
    base, api, lines = _solax_site(apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["SX4", "SolaxCloud"], base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: SolaX API: inverter slot 0 is configured by hand as SX4")]) == 1, lines
    assert not _checker_warnings(lines, "SolaX API"), _checker_warnings(lines, "SolaX API")
    print("✓ accept a leftover Modbus slot: one Warn")

    # test_accept_solax_hand_written_cloud_slot_taken_over
    # The hand configuration docs/apps-yaml-inverter.md describes names the plant id, never the serial: discovery matches the slot by
    # the record's plant id (account_ids) and takes it over, as the previous configuration overwrote it
    stem = "predbat_solax_{}".format(DISCOVERY_PLANT)
    apps_yaml = {
        "num_inverters": 1,
        "inverter_type": ["SolaxCloud"],
        "reserve": ["number.{}_setting_reserve".format(stem)],
        "charge_rate": ["number.{}_battery_schedule_charge_rate".format(stem)],
        "soc_kw": ["sensor.{}_battery_soc".format(stem)],
    }
    base, api, lines = _solax_site(apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["SolaxCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    takeover = "Warn: Coordinator: Inverter slot 0: solax account id {} is also configured manually in apps.yaml - discovery is taking over this slot".format(DISCOVERY_PLANT)
    assert lines.count(takeover) == 1, lines
    assert not [line for line in lines if "configured by hand" in line], lines
    _assert_solax_matches_legacy(base, api)
    assert not _checker_warnings(lines, "SolaX API"), _checker_warnings(lines, "SolaX API")
    print("✓ accept a hand-written SolaxCloud slot: taken over by plant id")

    # test_accept_solax_after_gecloud_checker_quiet
    record = _ge_record("GE00001")
    record["entities"]["battery_temperature_history"] = _ro("sensor.ge_battery_temperature")
    base, api, lines = _solax_site(gecloud_records=[record])
    assert base.args["inverter_type"] == ["GEC", "SolaxCloud"], base.args.get("inverter_type")
    assert base.args["battery_temperature_history"] == "sensor.ge_battery_temperature", base.args.get("battery_temperature_history")
    assert not _checker_warnings(lines, "SolaX API"), _checker_warnings(lines, "SolaX API")
    print("✓ accept after a GE Cloud slot: the site setting is not compared")

    # test_solax_checker_warns_on_difference
    base, api, lines = _solax_site()
    base.args["reserve"] = ["number.somewhere_else"]
    warnings = api.check_automatic_config([0])
    assert len(warnings) == 1 and "reserve[0]" in warnings[0] and warnings[0].startswith("Warn: SolaX API: discovery"), warnings
    print("✓ checker warns on a difference")

    # test_solax_checker_never_raises
    base, api, lines = _solax_site()

    def broken():
        """Stand in for a _legacy_bindings() that fails."""
        raise KeyError("boom")

    api._legacy_bindings = broken
    assert api.check_automatic_config([0]) == []
    assert [line for line in lines if line.startswith("Info: SolaX API: could not compare")], lines
    print("✓ checker never raises")


def run_solax_tests(my_predbat):
    """
    Run all SolaX API tests
    Returns False on success, True on failure
    """
    failed = False

    try:
        # Run tests
        failed |= asyncio.run(test_get_access_token_main(my_predbat))
        failed |= asyncio.run(test_request_wrapper_main(my_predbat))
        failed |= asyncio.run(test_token_refresh_retry_main(my_predbat))
        failed |= asyncio.run(test_request_get_impl_get(my_predbat))
        if failed:
            assert not failed
        failed |= asyncio.run(test_request_get_impl_post(my_predbat))
        failed |= asyncio.run(test_fetch_paginated_data(my_predbat))
        failed |= asyncio.run(test_fetch_single_result(my_predbat))
        failed |= asyncio.run(test_query_plant_info(my_predbat))
        if failed:
            assert not failed
        failed |= asyncio.run(test_query_device_info(my_predbat))
        failed |= asyncio.run(test_query_plant_realtime_data_main())
        failed |= asyncio.run(test_query_device_realtime_data_main())
        failed |= asyncio.run(test_query_device_realtime_data_all_main())
        if failed:
            assert not failed
        failed |= asyncio.run(test_query_plant_statistics_daily_main())
        failed |= asyncio.run(test_send_command_and_wait_main())
        failed |= asyncio.run(test_control_mode_functions_main())
        failed |= asyncio.run(test_publish_device_info_main())
        if failed:
            assert not failed
        failed |= asyncio.run(test_publish_device_realtime_data_main())
        failed |= asyncio.run(test_helper_methods_main())
        failed |= asyncio.run(test_battery_power_models_main())
        failed |= asyncio.run(test_battery_power_config_main(my_predbat))
        failed |= asyncio.run(test_automatic_config_main())
        failed |= asyncio.run(test_publish_controls_main())
        if failed:
            assert not failed
        failed |= asyncio.run(test_run_main())
        failed |= asyncio.run(test_set_default_work_mode_main())
        failed |= asyncio.run(test_positive_or_negative_mode_main())
        failed |= asyncio.run(test_self_consume_charge_only_mode_main())
        if failed:
            assert not failed
        failed |= asyncio.run(test_exit_vpp_mode_main())
        failed |= asyncio.run(test_query_request_result_main())
        failed |= asyncio.run(test_fetch_controls_value_conversion_main())
        if failed:
            assert not failed
        failed |= asyncio.run(test_write_setting_from_event(my_predbat))
        failed |= asyncio.run(test_write_battery_schedule_event_guards(my_predbat))
        failed |= asyncio.run(test_fetch_controls_main(my_predbat))
        failed |= asyncio.run(test_apply_controls_main(my_predbat))
        failed |= asyncio.run(test_apply_controls_min_soc_main(my_predbat))
        failed |= asyncio.run(test_apply_controls_backoff_main(my_predbat))
        failed |= asyncio.run(test_publish_plant_info_main(my_predbat))
        failed |= asyncio.run(test_publish_plant_info_capacity_floor_main(my_predbat))
        failed |= asyncio.run(test_static_info_cache_main(my_predbat))
        failed |= asyncio.run(test_realtime_publish_gating_main(my_predbat))
        failed |= asyncio.run(test_plant_pv_yield_main(my_predbat))
        failed |= asyncio.run(test_counter_dip_main(my_predbat))

        _solax_discovery_tests()
        _solax_automatic_tests()

        if not failed:
            print("**** SolaX API tests: All tests passed ****")
    except AssertionError as e:
        print(f"**** SolaX API tests FAILED: {e} ****")
        failed = True
    except Exception as e:
        print(f"**** SolaX API tests FAILED with exception: {e} ****")
        import traceback

        traceback.print_exc()
        failed = True

    return failed


async def test_fetch_controls_main(my_predbat):
    """
    Wrapper for test_fetch_controls
    """
    # Create mock SolaX API instance
    solax_api = MockSolaxAPI(prefix="predbat")

    # Test plant configuration
    test_plant_id = "1618699116555534337"

    # Set up plant info with inverter
    solax_api.plant_inverters[test_plant_id] = ["H1231231932123"]
    solax_api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "plantId": test_plant_id, "ratedPower": 10.0}

    return await test_fetch_controls(solax_api, test_plant_id)


async def test_apply_controls_main(my_predbat):
    """
    Wrapper for test_apply_controls
    """
    # Create mock SolaX API instance
    solax_api = MockSolaxAPI(prefix="predbat")

    # Test plant configuration
    test_plant_id = "1618699116555534337"

    # Set up plant info with inverter and battery
    solax_api.plant_inverters[test_plant_id] = ["H1231231932123"]
    solax_api.plant_batteries[test_plant_id] = ["TP123456123123"]
    solax_api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "plantId": test_plant_id, "ratedPower": 10.0}
    solax_api.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "plantId": test_plant_id, "ratedPower": 5.0}
    solax_api.plant_info = [{"plantId": test_plant_id, "batteryCapacity": 15.0}]

    # Set up realtime device data for battery SOC (50% = 7.5 kWh out of 15 kWh)
    solax_api.realtime_device_data["TP123456123123"] = {"deviceSn": "TP123456123123", "batterySOC": 50, "batteryRemainings": 7.5}

    return await test_apply_controls(solax_api, test_plant_id)


async def test_apply_controls(solax_api, test_plant_id):
    """
    Test apply_controls method - applies charge/export/eco modes based on schedule
    """
    failed = False

    # Patch datetime.now in the solax module
    from unittest.mock import patch
    from datetime import datetime as dt_class

    # Set up controls dictionary with schedules
    solax_api.controls[test_plant_id] = {
        "reserve": 10,
        "charge": {"start_time": "02:00:00", "end_time": "06:00:00", "enable": True, "target_soc": 95, "rate": 5000},
        "export": {"start_time": "16:00:00", "end_time": "20:00:00", "enable": True, "target_soc": 15, "rate": 4500},
    }

    # Test 1: ECO mode (outside charge/export windows) at 12:00
    print("\n--- Test 1: ECO mode (12:00) ---")
    # Mock current time to 12:00 (outside windows)
    test_time = datetime.now(solax_api.local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for eco mode ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for eco mode, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (batch_set_spontaneity_self_use endpoint)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call hands control back to the inverter (exit_vpp_mode endpoint)
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_spontaneity_self_use" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (selfuse), got {first_call_endpoint} ****")
                failed = True
            elif "exit_vpp_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not exit_vpp_mode, got {second_call_endpoint} ****")
                failed = True
            elif mock_send.call_args_list[0][0][1].get("minSoc") != 10:
                print(f"**** ERROR: Eco mode should write the reserve as minSoc 10, got {mock_send.call_args_list[0][0][1].get('minSoc')} ****")
                failed = True
            else:
                print(f"✓ ECO mode applied correctly at 12:00")

    # Test 2: Charge mode (inside charge window) at 03:00
    print("\n--- Test 2: Charge mode (03:00) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=3, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for charge mode ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for charge mode, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (batch_set_spontaneity_self_use endpoint)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call is soc_target_control_mode
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_spontaneity_self_use" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (selfuse), got {first_call_endpoint} ****")
                failed = True
            elif "soc_target_control_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not soc_target_control_mode, got {second_call_endpoint} ****")
                failed = True
            else:
                # Verify charge parameters (target_soc=95, power=5000W)
                second_call_payload = mock_send.call_args_list[1][0][1]
                target_soc = second_call_payload.get("targetSoc")
                power = second_call_payload.get("chargeDischargPower")  # cSpell:disable-line
                if target_soc != 95:
                    print(f"**** ERROR: Wrong target_soc, expected 95 got {target_soc} ****")
                    failed = True
                elif power != 5000:
                    print(f"**** ERROR: Wrong charge power, expected 5000 got {power} ****")
                    failed = True
                else:
                    print(f"✓ Charge mode applied correctly at 03:00 (power=5000W, target_soc=95%)")

    # Test 3: Export mode (inside export window) at 18:00
    print("\n--- Test 3: Export mode (18:00) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=18, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for export mode ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for export mode, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (batch_set_on_grid_first endpoint for feedin)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call is soc_target_control_mode
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_on_grid_first" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (feedin), got {first_call_endpoint} ****")
                failed = True
            elif "soc_target_control_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not soc_target_control_mode, got {second_call_endpoint} ****")
                failed = True
            else:
                # Verify export parameters (target_soc=15, power=-4500W)
                second_call_payload = mock_send.call_args_list[1][0][1]
                target_soc = second_call_payload.get("targetSoc")
                power = second_call_payload.get("chargeDischargPower")  # cSpell:disable-line
                if target_soc != 15:
                    print(f"**** ERROR: Wrong target_soc, expected 15 got {target_soc} ****")
                    failed = True
                elif power != -4500:
                    print(f"**** ERROR: Wrong export power, expected -4500 got {power} ****")
                    failed = True
                else:
                    print(f"✓ Export mode applied correctly at 18:00 (power=-4500W, target_soc=15%)")

    # Test 4: Hash prevents re-application (same charge mode at 03:00)
    print("\n--- Test 4: Hash caching (repeat charge at 03:00) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=3, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        # Set hash from previous charge call
        solax_api.current_mode_hash = hash(("charge", 5000, 95, 360, 10))  # 06:00 = 360 minutes, minSoc 10
        solax_api.current_mode_hash_timestamp = test_time

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False when hash matched ****")
            failed = True
        elif mock_send.called:
            print(f"**** ERROR: send_command_and_wait called {mock_send.call_count} times when hash should have prevented it ****")
            failed = True
        else:
            print(f"✓ Hash correctly prevented re-application of same mode")

    # Test 5: Hash expires after 15 minutes
    print("\n--- Test 5: Hash expiry (16 minutes later) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=3, minute=16, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        # Hash timestamp is 16 minutes old (> 15 minute threshold)
        old_timestamp = test_time - timedelta(minutes=16)
        solax_api.current_mode_hash = hash(("charge", 5000, 95, 360, 10))
        solax_api.current_mode_hash_timestamp = old_timestamp

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False when hash expired ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls when hash expired, got {mock_send.call_count} ****")
            failed = True
        else:
            print(f"✓ Hash correctly expired after 15 minutes, mode re-applied")

    # Test 6: Charge disabled - should use eco mode
    print("\n--- Test 6: Charge disabled (03:00) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=3, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        solax_api.controls[test_plant_id]["charge"]["enable"] = False
        solax_api.current_mode_hash = None  # Reset hash

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False when charge disabled ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for eco mode when charge disabled, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (selfuse)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call hands control back to the inverter
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_spontaneity_self_use" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (selfuse), got {first_call_endpoint} ****")
                failed = True
            elif "exit_vpp_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not exit_vpp_mode, got {second_call_endpoint} ****")
                failed = True
            else:
                print(f"✓ ECO mode correctly applied when charge disabled at 03:00")

    # Test 7: Freeze charge mode (inside charge window, target_soc == current_soc)
    print("\n--- Test 7: Freeze charge mode (03:00, target_soc == current_soc) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=3, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        # Re-enable charge and set target to current SOC (50%) to trigger freeze_charge
        solax_api.controls[test_plant_id]["charge"]["enable"] = True
        solax_api.controls[test_plant_id]["charge"]["target_soc"] = 50  # Same as battery SOC

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for freeze_charge mode ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for freeze_charge mode, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (batch_set_spontaneity_self_use endpoint)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call hands control back to the inverter, the freeze is held by minSoc
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_spontaneity_self_use" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (selfuse), got {first_call_endpoint} ****")
                failed = True
            elif "exit_vpp_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not exit_vpp_mode, got {second_call_endpoint} ****")
                failed = True
            elif mock_send.call_args_list[0][0][1].get("minSoc") != 50:
                print(f"**** ERROR: Freeze charge should hold minSoc at the current SOC 50, got {mock_send.call_args_list[0][0][1].get('minSoc')} ****")
                failed = True
            else:
                print(f"✓ Freeze charge mode applied correctly at 03:00 (target_soc == current_soc)")

    # Test 8: Freeze export mode (inside export window, target_soc >= current_soc)
    print("\n--- Test 8: Freeze export mode (18:00, target_soc >= current_soc) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=18, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        # Set export target to >= current SOC (50%) to trigger freeze_export
        solax_api.controls[test_plant_id]["export"]["target_soc"] = 60  # Higher than battery SOC

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for freeze_export mode ****")
            failed = True
        elif mock_send.call_count != 2:
            print(f"**** ERROR: Expected 2 API calls for freeze_export mode, got {mock_send.call_count} ****")
            failed = True
        else:
            # Verify first call is set_default_work_mode (batch_set_on_grid_first endpoint for feedin)
            first_call_endpoint = mock_send.call_args_list[0][0][0]
            # Verify second call is exit_vpp_mode
            second_call_endpoint = mock_send.call_args_list[1][0][0]
            if "batch_set_on_grid_first" not in first_call_endpoint:
                print(f"**** ERROR: First call not set_default_work_mode (feedin), got {first_call_endpoint} ****")
                failed = True
            elif "exit_vpp_mode" not in second_call_endpoint:
                print(f"**** ERROR: Second call not exit_vpp_mode, got {second_call_endpoint} ****")
                failed = True
            else:
                print(f"✓ Freeze export mode applied correctly at 18:00 (target_soc >= current_soc)")

    # Test 9: Midnight-spanning charge window - currently after midnight (00:30) inside 23:30-05:30 window
    # This was the bug: charge_start (23:30 today) > now (00:30 today) so the window was missed
    print("\n--- Test 9: Midnight-spanning charge window at 00:30 (window 23:30-05:30) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=0, minute=30, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        solax_api.controls[test_plant_id]["charge"]["start_time"] = "23:30:00"
        solax_api.controls[test_plant_id]["charge"]["end_time"] = "05:30:00"
        solax_api.controls[test_plant_id]["charge"]["enable"] = True
        solax_api.controls[test_plant_id]["charge"]["target_soc"] = 90
        solax_api.controls[test_plant_id]["export"]["enable"] = False

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for midnight-spanning charge window ****")
            failed = True
        elif mock_send.call_count == 0:
            print("**** ERROR: No API calls made - charge window not detected after midnight ****")
            failed = True
        else:
            # Charge mode sends soc_target_control_mode; eco mode sends exit_vpp_mode
            calls_str = " ".join(str(c) for c in mock_send.call_args_list)
            if "soc_target_control_mode" not in calls_str:
                print(f"**** ERROR: Expected soc_target_control_mode (charge mode) after midnight, got: {calls_str} ****")
                failed = True
            else:
                print(f"✓ Midnight-spanning charge window correctly detected at 00:30")

    # Test 10: Midnight-spanning charge window - currently before midnight (23:45) inside 23:30-05:30 window
    print("\n--- Test 10: Midnight-spanning charge window at 23:45 (window 23:30-05:30) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=23, minute=45, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False for midnight-spanning charge window before midnight ****")
            failed = True
        elif mock_send.call_count == 0:
            print("**** ERROR: No API calls made - charge window not detected before midnight ****")
            failed = True
        else:
            calls_str = " ".join(str(c) for c in mock_send.call_args_list)
            if "soc_target_control_mode" not in calls_str:
                print(f"**** ERROR: Expected soc_target_control_mode (charge mode) before midnight, got: {calls_str} ****")
                failed = True
            else:
                print(f"✓ Midnight-spanning charge window correctly detected at 23:45")

    # Test 11: After window end (06:00) should be eco mode, not charge mode
    print("\n--- Test 11: After midnight-spanning window end at 06:00 (window 23:30-05:30) ---")
    test_time = datetime.now(solax_api.local_tz).replace(hour=6, minute=0, second=0, microsecond=0)

    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True
        solax_api.current_mode_hash = None  # Reset hash

        result = await solax_api.apply_controls(test_plant_id)

        if not result:
            print("**** ERROR: apply_controls returned False at 06:00 ****")
            failed = True
        elif mock_send.call_count == 0:
            print("**** ERROR: No API calls made at 06:00 ****")
            failed = True
        else:
            calls_str = " ".join(str(c) for c in mock_send.call_args_list)
            if "soc_target_control_mode" in calls_str:
                print(f"**** ERROR: Expected eco mode at 06:00 (after window end), got charge mode: {calls_str} ****")
                failed = True
            elif "exit_vpp_mode" not in calls_str:
                print(f"**** ERROR: Expected eco mode (exit_vpp_mode) at 06:00, got: {calls_str} ****")
                failed = True
            else:
                print(f"✓ After midnight-spanning window end (06:00) correctly uses eco mode")

    return failed


async def make_apply_controls_api():
    """
    Build a mock SolaX API instance with one inverter and a 15 kWh battery at 50% SOC

    Returns:
        tuple: (solax_api, test_plant_id)
    """
    solax_api = MockSolaxAPI(prefix="predbat")
    test_plant_id = "1618699116555534337"

    solax_api.plant_inverters[test_plant_id] = ["H1231231932123"]
    solax_api.plant_batteries[test_plant_id] = ["TP123456123123"]
    solax_api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "plantId": test_plant_id, "ratedPower": 10.0}
    solax_api.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "plantId": test_plant_id, "ratedPower": 5.0}
    solax_api.plant_info = [{"plantId": test_plant_id, "batteryCapacity": 15.0}]
    solax_api.realtime_device_data["TP123456123123"] = {"deviceSn": "TP123456123123", "batterySOC": 50, "batteryRemainings": 7.5}

    return solax_api, test_plant_id


async def test_apply_controls_min_soc_main(my_predbat):
    """
    Test the minSoc written by each control mode

    Idle and the freeze modes are held by the work mode minSoc rather than a VPP mode, so minSoc must
    follow the configured reserve, and must hold at the current SOC while freeze charge is active
    """
    from datetime import datetime as dt_class

    failed = False
    solax_api, test_plant_id = await make_apply_controls_api()

    # Reserve of 25%, no active windows so that eco mode is selected
    solax_api.controls[test_plant_id] = {
        "reserve": 25,
        "charge": {"start_time": "02:00:00", "end_time": "06:00:00", "enable": False, "target_soc": 95, "rate": 5000},
        "export": {"start_time": "16:00:00", "end_time": "20:00:00", "enable": False, "target_soc": 15, "rate": 4500},
    }
    test_time = datetime.now(solax_api.local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    # Test 1: Eco mode writes the configured reserve as minSoc, it must not be hard coded
    print("\n--- Test 1: Eco mode minSoc follows the reserve ---")
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        work_mode_payload = mock_send.call_args_list[0][0][1]
        if work_mode_payload.get("minSoc") != 25:
            print(f"**** ERROR: Expected minSoc 25 from the reserve, got {work_mode_payload.get('minSoc')} ****")
            failed = True
        elif work_mode_payload.get("chargeFromGridEnable") != 0:
            print(f"**** ERROR: Eco mode must not enable grid charging, got {work_mode_payload.get('chargeFromGridEnable')} ****")
            failed = True
        elif "exit_vpp_mode" not in mock_send.call_args_list[1][0][0]:
            print(f"**** ERROR: Second call not exit_vpp_mode, got {mock_send.call_args_list[1][0][0]} ****")
            failed = True
        else:
            print("✓ Eco mode writes the reserve as minSoc and exits VPP mode")

    # Test 2: A reserve below the SolaX floor is clamped up
    print("\n--- Test 2: minSoc clamped to the SolaX floor ---")
    solax_api.controls[test_plant_id]["reserve"] = 1
    solax_api.current_mode_hash = None
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        min_soc = mock_send.call_args_list[0][0][1].get("minSoc")
        if min_soc != SOLAX_MIN_RESERVE_PERCENT:
            print(f"**** ERROR: Expected minSoc clamped to {SOLAX_MIN_RESERVE_PERCENT}, got {min_soc} ****")
            failed = True
        else:
            print(f"✓ minSoc clamped up to the SolaX floor of {SOLAX_MIN_RESERVE_PERCENT}")

    # Another reserve below the floor sends the same payload, so the mode hash must not change and
    # nothing should be re-sent.  write_setting_from_event does not clamp, so out of range values do reach here
    print("\n--- Test 2b: A different out of range reserve does not re-send ---")
    solax_api.controls[test_plant_id]["reserve"] = 5
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        if mock_send.call_count:
            print(f"**** ERROR: The clamped payload is unchanged so nothing should be re-sent, got {mock_send.call_count} calls ****")
            failed = True
        else:
            print("✓ The mode hash tracks the clamped minSoc, so no needless rewrite")

    # Test 3: Freeze charge holds minSoc at the SOC the window opened at, even as the battery charges
    print("\n--- Test 3: Freeze charge holds the minSoc floor ---")
    # A charge target at the reserve is a freeze charge whatever the SOC does, so the window stays in
    # freeze charge as PV charges the battery
    solax_api.controls[test_plant_id]["reserve"] = 10
    solax_api.controls[test_plant_id]["charge"] = {"start_time": "11:00:00", "end_time": "14:00:00", "enable": True, "target_soc": 10, "rate": 5000}
    solax_api.current_mode_hash = None
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        if mock_send.call_args_list[0][0][1].get("minSoc") != 50:
            print(f"**** ERROR: Expected freeze charge minSoc 50, got {mock_send.call_args_list[0][0][1].get('minSoc')} ****")
            failed = True
        elif "exit_vpp_mode" not in mock_send.call_args_list[1][0][0]:
            print(f"**** ERROR: Freeze charge second call not exit_vpp_mode, got {mock_send.call_args_list[1][0][0]} ****")
            failed = True
        else:
            print("✓ Freeze charge writes the current SOC as minSoc and exits VPP mode")

    # PV charges the battery to 60%, the floor must not be chased upwards and so nothing is re-sent
    solax_api.realtime_device_data["TP123456123123"] = {"deviceSn": "TP123456123123", "batterySOC": 60, "batteryRemainings": 9.0}
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        if mock_send.call_count:
            print(f"**** ERROR: Freeze charge floor should not be rewritten as the battery charges, got {mock_send.call_count} calls ****")
            failed = True
        else:
            print("✓ Freeze charge floor is not chased upwards while the battery charges")

    # Test 4: Leaving freeze charge releases the floor back to the reserve
    print("\n--- Test 4: Leaving freeze charge releases the floor ---")
    solax_api.controls[test_plant_id]["charge"]["enable"] = False
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        min_soc = mock_send.call_args_list[0][0][1].get("minSoc")
        if min_soc != 10:
            print(f"**** ERROR: Expected minSoc released back to the reserve 10, got {min_soc} ****")
            failed = True
        elif solax_api.freeze_charge_min_soc is not None:
            print(f"**** ERROR: Freeze charge floor should be cleared, got {solax_api.freeze_charge_min_soc} ****")
            failed = True
        else:
            print("✓ Leaving freeze charge releases minSoc back to the reserve")

    return failed


async def test_apply_controls_backoff_main(my_predbat):
    """
    Test that a control mode the inverter rejects backs off instead of retrying every cycle
    """
    from datetime import datetime as dt_class

    failed = False
    solax_api, test_plant_id = await make_apply_controls_api()

    solax_api.controls[test_plant_id] = {
        "reserve": 10,
        "charge": {"start_time": "02:00:00", "end_time": "06:00:00", "enable": False, "target_soc": 95, "rate": 5000},
        "export": {"start_time": "16:00:00", "end_time": "20:00:00", "enable": False, "target_soc": 15, "rate": 4500},
    }
    test_time = datetime.now(solax_api.local_tz).replace(hour=12, minute=0, second=0, microsecond=0)

    # Test 1: A failing mode records a retry time rather than caching the mode hash
    print("\n--- Test 1: Failure records a backoff ---")
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = False

        await solax_api.apply_controls(test_plant_id)

        if solax_api.current_mode_hash is not None:
            print("**** ERROR: A failed mode must not be cached as applied ****")
            failed = True
        elif solax_api.failed_mode_count != 1:
            print(f"**** ERROR: Expected failure count 1, got {solax_api.failed_mode_count} ****")
            failed = True
        elif solax_api.failed_mode_retry_time != test_time + timedelta(seconds=SOLAX_CONTROL_RETRY_BACKOFF):
            print(f"**** ERROR: Expected retry time {SOLAX_CONTROL_RETRY_BACKOFF}s ahead, got {solax_api.failed_mode_retry_time} ****")
            failed = True
        else:
            print(f"✓ Failed mode backs off for {SOLAX_CONTROL_RETRY_BACKOFF} seconds")

    # Test 2: The next cycle inside the backoff window issues nothing
    print("\n--- Test 2: No retry inside the backoff window ---")
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time + timedelta(seconds=65)
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = False

        await solax_api.apply_controls(test_plant_id)

        if mock_send.call_count:
            print(f"**** ERROR: Expected no API calls inside the backoff window, got {mock_send.call_count} ****")
            failed = True
        else:
            print("✓ No API calls while backed off")

    # Test 3: A different mode is tried immediately, the inverter may well accept it
    print("\n--- Test 3: A different mode is not held back ---")
    solax_api.controls[test_plant_id]["charge"] = {"start_time": "11:00:00", "end_time": "14:00:00", "enable": True, "target_soc": 95, "rate": 5000}
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time + timedelta(seconds=70)
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = False

        await solax_api.apply_controls(test_plant_id)

        if not mock_send.call_count:
            print("**** ERROR: A different mode should be attempted immediately ****")
            failed = True
        elif solax_api.failed_mode_count != 1:
            print(f"**** ERROR: A different mode should restart the backoff at 1, got {solax_api.failed_mode_count} ****")
            failed = True
        else:
            print("✓ A different mode is attempted immediately and restarts the backoff")

    # Test 4: Repeated failures of the same mode back off exponentially up to the cap
    print("\n--- Test 4: Backoff grows and is capped ---")
    solax_api.failed_mode_count = 20  # Far beyond the cap
    solax_api.failed_mode_retry_time = test_time
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time + timedelta(seconds=75)
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = False

        await solax_api.apply_controls(test_plant_id)

        expected = test_time + timedelta(seconds=75 + SOLAX_CONTROL_RETRY_MAX)
        if solax_api.failed_mode_retry_time != expected:
            print(f"**** ERROR: Expected backoff capped at {SOLAX_CONTROL_RETRY_MAX}s, got {solax_api.failed_mode_retry_time} ****")
            failed = True
        else:
            print(f"✓ Backoff is capped at {SOLAX_CONTROL_RETRY_MAX} seconds")

    # Test 5: Success clears the backoff state
    print("\n--- Test 5: Success clears the backoff ---")
    with patch("solax.datetime") as mock_datetime, patch.object(solax_api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_datetime.now.return_value = test_time + timedelta(seconds=SOLAX_CONTROL_RETRY_MAX + 120)
        mock_datetime.side_effect = lambda *args, **kw: dt_class(*args, **kw)
        mock_send.return_value = True

        await solax_api.apply_controls(test_plant_id)

        if solax_api.failed_mode_hash is not None or solax_api.failed_mode_count:
            print(f"**** ERROR: Success should clear the backoff, got hash {solax_api.failed_mode_hash} count {solax_api.failed_mode_count} ****")
            failed = True
        elif solax_api.current_mode_hash is None:
            print("**** ERROR: Success should cache the applied mode ****")
            failed = True
        else:
            print("✓ Success clears the backoff and caches the applied mode")

    return failed


class MockStorage:
    """Mock storage backend recording saves and serving a configurable per key age"""

    def __init__(self, data=None, ages=None):
        """
        Args:
            data: Dict of cache name to contents
            ages: Dict of cache name to age in minutes
        """
        self.data = data or {}
        self.ages = ages or {}
        self.saved = []

    async def load(self, module, filename):
        """Return the configured cache contents for this key"""
        return self.data.get(filename)

    async def age(self, module, filename):
        """Return the configured cache age in minutes for this key"""
        return self.ages.get(filename)

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Record the saved data and reset its age"""
        self.saved.append({"module": module, "filename": filename, "data": data, "format": format, "expiry": expiry})
        self.data[filename] = data
        self.ages[filename] = 0
        return True


async def run_one_cycle(api, seconds=0, first=True):
    """
    Run a single run() cycle with everything except the static info handling mocked out

    Returns:
        tuple: (result, mock_query_plant_info, mock_query_device_info)
    """
    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_plant:
        with patch.object(api, "query_device_info", new_callable=AsyncMock) as mock_device:
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_plant.return_value = api.plant_info
                                            result = await api.run(seconds=seconds, first=first)
    return result, mock_plant, mock_device


def build_cached_api(plant_age=None, device_age=None):
    """
    Build a mock API with a storage cache holding plant and device info at the given ages

    Args:
        plant_age: Age in minutes of the cached plant info, None for no cache entry
        device_age: Age in minutes of the cached device info, None for no cache entry

    Returns:
        MockSolaxAPI instance with storage installed
    """
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    data = {}
    ages = {}
    if plant_age is not None:
        data["plant_info"] = {"plant_info": [{"plantId": "plant1", "batteryCapacity": 15.0}]}
        ages["plant_info"] = plant_age
    if device_age is not None:
        data["device_info"] = {
            "device_info": {"INV1": {"deviceSn": "INV1", "deviceType": 1, "plantId": "plant1"}},
            "plant_inverters": {"plant1": ["INV1"]},
            "plant_batteries": {"plant1": ["BAT1"]},
        }
        ages["device_info"] = device_age

    api.storage = MockStorage(data=data, ages=ages)
    api.plant_info = [{"plantId": "plant1", "batteryCapacity": 15.0}]
    return api


async def test_static_info_cache_main(my_predbat):
    """
    Test that plant and device info are cached in storage and re-read based on the age of the data

    Re-reading every plant and device on each restart is slow, so the hardware information is cached and
    only re-polled once the data itself is older than its maximum age
    """
    failed = False
    print("\n=== Testing static info storage cache ===")

    # Test 1: Cached data still within its maximum age is restored without polling
    print("Test 1: Fresh cache is restored without polling")
    api = build_cached_api(plant_age=60, device_age=5)

    result, mock_plant, mock_device = await run_one_cycle(api)

    if not result:
        print("**** ERROR: Run failed with a fresh cache ****")
        failed = True
    elif mock_plant.called:
        print("**** ERROR: query_plant_info should not be called when the cached plant info is fresh ****")
        failed = True
    elif mock_device.called:
        print("**** ERROR: query_device_info should not be called when the cached device info is fresh ****")
        failed = True
    elif api.plant_list != ["plant1"]:
        print(f"**** ERROR: Plant list not built from the cache, got {api.plant_list} ****")
        failed = True
    elif api.plant_inverters != {"plant1": ["INV1"]} or api.plant_batteries != {"plant1": ["BAT1"]}:
        print(f"**** ERROR: Device mappings not restored, got {api.plant_inverters} {api.plant_batteries} ****")
        failed = True
    else:
        print("✓ Fresh cache restored without any polling")

    # Test 2: Device info older than its maximum age is re-read even though the plant info is fresh
    print("Test 2: Aged device info is re-read, fresh plant info is not")
    api = build_cached_api(plant_age=60, device_age=SOLAX_DEVICE_INFO_MAX_AGE + 1)

    result, mock_plant, mock_device = await run_one_cycle(api)

    if mock_plant.called:
        print("**** ERROR: Plant info is still fresh and should not be polled ****")
        failed = True
    elif not mock_device.called:
        print("**** ERROR: Device info older than the maximum age should be re-read ****")
        failed = True
    elif [item["filename"] for item in api.storage.saved] != ["device_info"]:
        print(f"**** ERROR: Only device info should be saved, got {[item['filename'] for item in api.storage.saved]} ****")
        failed = True
    elif api.storage.saved[-1]["expiry"] is None:
        print("**** ERROR: Cached data must be saved with an expiry so a stale cache is discarded ****")
        failed = True
    elif not (timedelta(hours=SOLAX_CACHE_EXPIRY_HOURS - 1) < api.storage.saved[-1]["expiry"] - datetime.now(timezone.utc) <= timedelta(hours=SOLAX_CACHE_EXPIRY_HOURS)):
        print(f"**** ERROR: Expected roughly a {SOLAX_CACHE_EXPIRY_HOURS} hour expiry, got {api.storage.saved[-1]['expiry']} ****")
        failed = True
    else:
        print(f"✓ Device info re-read once older than {SOLAX_DEVICE_INFO_MAX_AGE} minutes")

    # Test 3: Plant info older than its maximum age is re-read
    print("Test 3: Aged plant info is re-read")
    api = build_cached_api(plant_age=SOLAX_PLANT_INFO_MAX_AGE + 1, device_age=5)

    result, mock_plant, mock_device = await run_one_cycle(api)

    if not mock_plant.called:
        print("**** ERROR: Plant info older than the maximum age should be re-read ****")
        failed = True
    elif mock_device.called:
        print("**** ERROR: Device info is still fresh and should not be polled ****")
        failed = True
    elif "plant_info" not in [item["filename"] for item in api.storage.saved]:
        print("**** ERROR: Refreshed plant info should be saved ****")
        failed = True
    else:
        print(f"✓ Plant info re-read once older than {SOLAX_PLANT_INFO_MAX_AGE} minutes")

    # Test 4: The age carries over from the cache, a restart does not restart the interval
    print("Test 4: Device info age carries over across a restart")
    api = build_cached_api(plant_age=60, device_age=SOLAX_DEVICE_INFO_MAX_AGE - 2)

    result, mock_plant, mock_device = await run_one_cycle(api)
    if mock_device.called:
        print("**** ERROR: Device info just under the maximum age should not be polled yet ****")
        failed = True
    else:
        # Two more minutes of data age is enough to make it due, without waiting a full interval
        api.device_info_updated = api.device_info_updated - timedelta(minutes=3)
        result, mock_plant, mock_device = await run_one_cycle(api, seconds=5, first=False)
        if not mock_device.called:
            print("**** ERROR: Device info should be re-read once the data ages past the maximum ****")
            failed = True
        else:
            print("✓ The refresh follows the age of the data, not the time since startup")

    # Test 5: No cache at all falls back to polling everything
    print("Test 5: Missing cache polls everything")
    api = build_cached_api()

    result, mock_plant, mock_device = await run_one_cycle(api)

    if not mock_plant.called or not mock_device.called:
        print("**** ERROR: Without a cache both plant and device info must be polled ****")
        failed = True
    elif sorted(item["filename"] for item in api.storage.saved) != ["device_info", "plant_info"]:
        print(f"**** ERROR: Both caches should be written, got {[item['filename'] for item in api.storage.saved]} ****")
        failed = True
    else:
        print("✓ Missing cache falls back to polling and saves both entries")

    # Test 6: With no storage configured the behaviour is unchanged
    print("Test 6: No storage configured")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")
    api.plant_info = [{"plantId": "plant1", "batteryCapacity": 15.0}]

    result, mock_plant, mock_device = await run_one_cycle(api)

    if not result:
        print("**** ERROR: Run failed without storage ****")
        failed = True
    elif not mock_plant.called or not mock_device.called:
        print("**** ERROR: Without storage everything must still be polled ****")
        failed = True
    else:
        print("✓ Without storage the poll behaviour is unchanged")

    # Test 7: A failed refresh keeps the previous data rather than dropping it
    print("Test 7: A failed refresh keeps the previous plant info")
    api = build_cached_api(plant_age=SOLAX_PLANT_INFO_MAX_AGE + 1, device_age=5)

    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_plant:
        with patch.object(api, "query_device_info", new_callable=AsyncMock):
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_plant.return_value = None  # Refresh fails
                                            result = await api.run(seconds=0, first=True)

    if not result:
        print("**** ERROR: A failed refresh should not abort the run when cached data exists ****")
        failed = True
    elif api.plant_list != ["plant1"]:
        print(f"**** ERROR: The cached plant info should be kept on a failed refresh, got {api.plant_list} ****")
        failed = True
    else:
        print("✓ A failed refresh keeps the cached plant info")

    # Test 8: A failed device info read does not mark the data fresh or overwrite a good cache
    print("Test 8: A failed device info read is not treated as a refresh")
    api = build_cached_api(plant_age=60, device_age=SOLAX_DEVICE_INFO_MAX_AGE + 1)
    good_cache = api.storage.data["device_info"]

    with patch.object(api, "query_plant_info", new_callable=AsyncMock):
        with patch.object(api, "query_device_info", new_callable=AsyncMock) as mock_device:
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_device.return_value = None  # API failure
                                            await api.run(seconds=0, first=True)

    if api.device_info_updated is not None:
        print(f"**** ERROR: A failed device read must not mark the data fresh, got {api.device_info_updated} ****")
        failed = True
    elif [item["filename"] for item in api.storage.saved] != []:
        print(f"**** ERROR: A failed device read must not write the cache, got {[item['filename'] for item in api.storage.saved]} ****")
        failed = True
    elif api.storage.data["device_info"] is not good_cache:
        print("**** ERROR: The previous good cache should be left alone ****")
        failed = True
    else:
        print("✓ A failed device read is not marked fresh and does not overwrite the cache")

    # Test 9: A failing read is retried at the retry interval, not on every cycle
    print("Test 9: A failing read is rate limited")
    result, mock_plant, mock_device = await run_one_cycle(api, seconds=5, first=False)

    if mock_device.called:
        print("**** ERROR: A failed read must not be retried on the very next cycle ****")
        failed = True
    else:
        # Once the retry interval has passed the read is attempted again
        api.device_info_attempted = api.device_info_attempted - timedelta(minutes=SOLAX_INFO_RETRY_MINUTES + 1)
        result, mock_plant, mock_device = await run_one_cycle(api, seconds=10, first=False)
        if not mock_device.called:
            print(f"**** ERROR: The read should be retried after {SOLAX_INFO_RETRY_MINUTES} minutes ****")
            failed = True
        else:
            print(f"✓ A failing read is retried every {SOLAX_INFO_RETRY_MINUTES} minutes, not every cycle")

    # Test 10: A failing plant info read is rate limited in the same way
    print("Test 10: A failing plant info read is rate limited")
    api = build_cached_api()
    api.plant_info = [{"plantId": "plant1"}]

    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_plant:
        with patch.object(api, "query_device_info", new_callable=AsyncMock):
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_plant.return_value = None
                                            await api.run(seconds=0, first=True)

    if api.plant_info_updated is not None:
        print("**** ERROR: A failed plant read must not mark the data fresh ****")
        failed = True
    else:
        result, mock_plant, mock_device = await run_one_cycle(api, seconds=5, first=False)
        if mock_plant.called:
            print("**** ERROR: A failed plant read must not be retried on the very next cycle ****")
            failed = True
        else:
            print("✓ A failing plant info read is rate limited too")

    # Test 11: A changed device list makes the plant info suspect and forces a re-read
    print("Test 11: A device change forces a plant info re-read")
    # Start from a restored cache so there is a known device list to compare against, then age it out
    api = build_cached_api(plant_age=60, device_age=5)
    await run_one_cycle(api)
    api.device_info_updated = api.device_info_updated - timedelta(minutes=SOLAX_DEVICE_INFO_MAX_AGE + 1)
    api.storage.saved = []

    async def add_a_device(plant_id, device_type, device_sn=None, business_type=None):
        """Return a battery that was not in the cached device list"""
        if device_type == 2:
            api.device_info["BAT_NEW"] = {"deviceSn": "BAT_NEW", "deviceType": 2, "plantId": "plant1"}
            return [api.device_info["BAT_NEW"]]
        return []

    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_plant:
        with patch.object(api, "query_device_info", side_effect=add_a_device):
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_plant.return_value = api.plant_info
                                            await api.run(seconds=5, first=False)

    if mock_plant.called:
        print("**** ERROR: The cached plant info was fresh, it should not have been read on this cycle ****")
        failed = True
    elif api.plant_info_updated is not None or api.plant_info_attempted is not None:
        print("**** ERROR: A device change should clear the plant info read and attempt times ****")
        failed = True
    else:
        # The next cycle picks the plant info back up, without waiting for the retry interval
        result, mock_plant, mock_device = await run_one_cycle(api, seconds=5, first=False)
        if not mock_plant.called:
            print("**** ERROR: Plant info should be re-read on the cycle after a device change ****")
            failed = True
        else:
            print("✓ A changed device list forces the plant info to be re-read")

    # Test 12: An unchanged device list leaves the fresh plant info alone
    print("Test 12: An unchanged device list does not force a plant re-read")
    api = build_cached_api(plant_age=60, device_age=5)
    await run_one_cycle(api)
    api.device_info_updated = api.device_info_updated - timedelta(minutes=SOLAX_DEVICE_INFO_MAX_AGE + 1)
    plant_updated_before = None

    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_plant:
        with patch.object(api, "query_device_info", new_callable=AsyncMock) as mock_device:
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                            with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                    with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                        with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                            mock_device.return_value = []  # Poll succeeds, nothing new
                                            await api.run(seconds=5, first=False)
                                            plant_updated_before = api.plant_info_updated

    if plant_updated_before is None and api.plant_info_attempted is None:
        print("**** ERROR: An unchanged device list should leave the cached plant info in place ****")
        failed = True
    else:
        result, mock_plant, mock_device = await run_one_cycle(api, seconds=5, first=False)
        if mock_plant.called:
            print("**** ERROR: Plant info should not be re-read when the device list is unchanged ****")
            failed = True
        else:
            print("✓ An unchanged device list leaves the plant info alone")

    return failed


async def test_realtime_publish_gating_main(my_predbat):
    """
    Test that realtime sensors are not published when the read failed

    Publishing on a failed read would push stale values, or defaults of zero before the first successful
    read, which corrupts the energy totals Predbat consumes
    """
    failed = False
    print("\n=== Testing realtime publish gating ===")

    test_plant_id = "1618699116555534337"

    def build_api():
        """Build a mock API with one inverter and one battery holding realtime data"""
        api = MockSolaxAPI(prefix="predbat")
        api.plant_info = [{"plantId": test_plant_id, "plantName": "Test Plant", "batteryCapacity": 15.0, "pvCapacity": 8.5}]
        api.plant_inverters[test_plant_id] = ["H1231231932123"]
        api.plant_batteries[test_plant_id] = ["TP123456123123"]
        api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "plantId": test_plant_id, "ratedPower": 10.0}
        api.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "plantId": test_plant_id, "ratedPower": 5.0}
        api.realtime_data[test_plant_id] = {"totalYield": 3250.5, "totalCharged": 1850.2, "totalDischarged": 1720.8, "totalImported": 4200.3, "totalExported": 2800.7, "totalEarnings": 485.5}
        api.realtime_device_data["TP123456123123"] = {"deviceSn": "TP123456123123", "batterySOC": 75, "batteryRemainings": 11.25, "batteryTemperature": 18.5}
        api.realtime_device_data["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceStatus": 102, "totalYield": 3250.5}
        return api

    yield_entity = f"sensor.predbat_solax_{test_plant_id}_total_yield"
    soc_entity = f"sensor.predbat_solax_{test_plant_id}_battery_soc"

    # Test 1: With no failures everything is published
    print("Test 1: Successful reads publish")
    api = build_api()
    await api.publish_plant_info()

    if yield_entity not in api.dashboard_items:
        print("**** ERROR: Total yield sensor not published on a good read ****")
        failed = True
    elif soc_entity not in api.dashboard_items:
        print("**** ERROR: Battery SOC sensor not published on a good read ****")
        failed = True
    else:
        print("✓ Sensors published when the read succeeded")

    # Test 2: A failed plant read holds back the plant totals but not the static sensors
    print("Test 2: Failed plant read holds back the totals")
    api = build_api()
    api.realtime_plant_failed.add(test_plant_id)
    await api.publish_plant_info()

    if yield_entity in api.dashboard_items:
        print("**** ERROR: Total yield published despite the plant read failing ****")
        failed = True
    elif f"sensor.predbat_solax_{test_plant_id}_pv_capacity" not in api.dashboard_items:
        print("**** ERROR: Static sensors should still be published on a failed realtime read ****")
        failed = True
    else:
        print("✓ Plant totals held back, static sensors still published")

    # Test 3: A failed battery read holds back the battery sensors
    print("Test 3: Failed battery read holds back the battery sensors")
    api = build_api()
    api.realtime_device_failed.add("TP123456123123")
    await api.publish_plant_info()

    if soc_entity in api.dashboard_items:
        print("**** ERROR: Battery SOC published despite the battery read failing ****")
        failed = True
    elif f"sensor.predbat_solax_{test_plant_id}_battery_capacity" not in api.dashboard_items:
        print("**** ERROR: Battery capacity is static and should still be published ****")
        failed = True
    else:
        print("✓ Battery sensors held back on a failed battery read")

    # Test 4: Per-device publishing skips the failed device only
    print("Test 4: Per-device publishing skips only the failed device")
    api = build_api()
    api.realtime_device_data["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceStatus": 102, "gridPower": 100.0, "totalYield": 3250.5}
    api.realtime_device_failed.add("H1231231932123")
    await api.publish_device_realtime_data()

    inverter_entity = f"sensor.predbat_solax_{test_plant_id}_H1231231932123_grid_power"
    battery_entity = f"sensor.predbat_solax_{test_plant_id}_TP123456123123_battery_soc"
    if inverter_entity in api.dashboard_items:
        print("**** ERROR: Failed inverter device was published ****")
        failed = True
    elif battery_entity not in api.dashboard_items:
        print("**** ERROR: The battery read succeeded and should still be published ****")
        failed = True
    else:
        print("✓ Only the failed device is skipped")

    # Test 5: A failing device read is recorded, and a later success clears it
    print("Test 5: Failures are recorded and cleared")
    api = build_api()
    with patch.object(api, "fetch_single_result", new_callable=AsyncMock) as mock_fetch:
        mock_fetch.return_value = (None, None)
        await api.query_device_realtime_data("TP123456123123", 2)

    if "TP123456123123" not in api.realtime_device_failed:
        print("**** ERROR: A failed read should be recorded ****")
        failed = True
    else:
        with patch.object(api, "fetch_single_result", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = ([{"deviceSn": "TP123456123123", "batterySOC": 80, "batteryRemainings": 12.0}], "req1")
            await api.query_device_realtime_data("TP123456123123", 2)

        if "TP123456123123" in api.realtime_device_failed:
            print("**** ERROR: A successful read should clear the failure ****")
            failed = True
        else:
            print("✓ Failures are recorded on a bad read and cleared on a good one")

    return failed


async def test_plant_pv_yield_main(my_predbat):
    """
    Test the plant PV yield is built from the inverters rather than the plant total (GH#5356)

    On a plant with a PV inverter and an AC-coupled battery inverter the plant totalYield includes the
    battery inverter's AC output, so battery discharge was counted as PV and twice in the load
    """
    failed = False
    print("\n=== Testing plant PV yield from inverters ===")

    test_plant_id = "1618699116555534337"
    pv_sn = "XB3000000000001"
    hybrid_sn = "H4000000000001"
    battery_sn = "TP123456123123"
    pv_entity = f"sensor.predbat_solax_{test_plant_id}_pv_yield"
    yield_entity = f"sensor.predbat_solax_{test_plant_id}_total_yield"
    load_entity = f"sensor.predbat_solax_{test_plant_id}_total_load"

    def build_api():
        """Build a plant with a PV-only inverter and an AC-coupled battery inverter that has no panels"""
        api = MockSolaxAPI(prefix="predbat")
        api.plant_info = [{"plantId": test_plant_id, "plantName": "Test Plant", "batteryCapacity": 5.8, "pvCapacity": 3.4}]
        api.plant_inverters[test_plant_id] = [pv_sn, hybrid_sn]
        api.plant_batteries[test_plant_id] = [battery_sn]
        api.device_info[pv_sn] = {"deviceSn": pv_sn, "deviceType": 1, "plantId": test_plant_id, "ratedPower": 3.3}
        api.device_info[hybrid_sn] = {"deviceSn": hybrid_sn, "deviceType": 1, "plantId": test_plant_id, "ratedPower": 3.7}
        api.device_info[battery_sn] = {"deviceSn": battery_sn, "deviceType": 2, "plantId": test_plant_id, "ratedPower": 3.0}
        # The plant yield is well above what the panels produced, as it includes the battery inverter's output
        api.realtime_data[test_plant_id] = {"totalYield": 19569.5, "totalCharged": 10183.5, "totalDischarged": 9016.5, "totalImported": 8000.0, "totalExported": 3000.0, "totalEarnings": 0.0}
        api.realtime_device_data[pv_sn] = {"deviceSn": pv_sn, "deviceStatus": 102, "totalYield": 10269.0, "totalACOutput": 10269.0, "mpptMap": {"MPPT1Power": 500.0}}
        api.realtime_device_data[hybrid_sn] = {"deviceSn": hybrid_sn, "deviceStatus": 102, "totalYield": 0.0, "totalACOutput": 3676.8}
        api.realtime_device_data[battery_sn] = {"deviceSn": battery_sn, "batterySOC": 50, "batteryRemainings": 2.9, "batteryTemperature": 20.0}
        return api

    def state_of(api, entity_id):
        """Return the published state of an entity, or None if it was not published"""
        return api.dashboard_items.get(entity_id, {}).get("state")

    # Test 1: PV yield is the sum of the inverters and the load is built from it
    print("Test 1: PV yield and load use the inverter sum")
    api = build_api()
    await api.publish_plant_info()

    # 8000.0 + 9016.5 - 3000.0 - 10183.5 + 10269.0
    expected_load = 14102.0
    if state_of(api, pv_entity) != 10269.0:
        print(f"**** ERROR: PV yield should be the inverter sum 10269.0, got {state_of(api, pv_entity)} ****")
        failed = True
    elif state_of(api, load_entity) is None or abs(state_of(api, load_entity) - expected_load) > 0.01:
        print(f"**** ERROR: Total load should use the inverter PV yield, expected {expected_load}, got {state_of(api, load_entity)} ****")
        failed = True
    elif state_of(api, yield_entity) != 19569.5:
        print(f"**** ERROR: Total yield should still publish the raw plant figure 19569.5, got {state_of(api, yield_entity)} ****")
        failed = True
    else:
        print("✓ PV yield and load built from the inverters, plant total yield unchanged")

    # Test 2: A failed inverter read uses that inverter's last known yield, a lifetime counter does not go
    # backwards so the sum cannot dip, and the load keeps following the plant counters
    print("Test 2: Failed inverter read uses its last known yield")
    api.realtime_data[test_plant_id]["totalImported"] = 8001.0
    api.realtime_device_failed.add(pv_sn)
    await api.publish_plant_info()

    if state_of(api, pv_entity) != 10269.0:
        print(f"**** ERROR: PV yield should stay at the last known 10269.0 while an inverter read failed, got {state_of(api, pv_entity)} ****")
        failed = True
    elif abs(state_of(api, load_entity) - (expected_load + 1.0)) > 0.01:
        print(f"**** ERROR: Total load should still be published while an inverter read failed, expected {expected_load + 1.0}, got {state_of(api, load_entity)} ****")
        failed = True
    else:
        print("✓ Last known yield used on a failed inverter read, load still published")

    # Test 3: The next good read moves on from the last known value
    print("Test 3: A good read publishes the new yield")
    api.realtime_device_data[pv_sn]["totalYield"] = 10270.0
    api.realtime_device_failed.discard(pv_sn)
    await api.publish_plant_info()

    if state_of(api, pv_entity) != 10270.0:
        print(f"**** ERROR: PV yield should be 10270.0 once the inverter is read again, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ PV yield follows the inverter once it is read again")

    # Test 4: An inverter that should be answering but has never given a yield holds, this is the startup case
    print("Test 4: An unread inverter with no known yield holds")
    for online_status in [None, 1]:
        api = build_api()
        del api.realtime_device_data[pv_sn]
        api.realtime_device_failed.add(pv_sn)
        if online_status is not None:
            api.device_info[pv_sn]["onlineStatus"] = online_status
        await api.publish_plant_info()

        if pv_entity in api.dashboard_items or load_entity in api.dashboard_items:
            print(f"**** ERROR: PV yield and load should not be published before an online inverter is read (onlineStatus {online_status}) ****")
            failed = True
        elif yield_entity not in api.dashboard_items:
            print("**** ERROR: The plant totals do not depend on the inverters and should still be published ****")
            failed = True
        else:
            print(f"✓ PV yield and load not published before an online inverter is read (onlineStatus {online_status})")

    # Test 5: No inverter reports a yield of its own, so the plant figure is used as before
    print("Test 5: Falls back to the plant yield when no inverter reports one")
    api = build_api()
    api.realtime_device_data[pv_sn]["totalYield"] = 0.0
    await api.publish_plant_info()

    if state_of(api, pv_entity) != 19569.5:
        print(f"**** ERROR: PV yield should fall back to the plant figure 19569.5, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ Plant yield used when the inverters report none")

    # Test 6: Once built from the inverters a zero sum is held, the far larger plant figure would read as generation
    print("Test 6: No fallback to the plant yield once the inverters have reported")
    api = build_api()
    await api.publish_plant_info()
    api.realtime_device_data[pv_sn]["totalYield"] = 0.0
    await api.publish_plant_info()

    if state_of(api, pv_entity) != 10269.0:
        print(f"**** ERROR: PV yield should be held at 10269.0 rather than switching to the plant figure, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ PV yield held rather than switching to the plant figure")

    # Test 7: An inverter that reads fine but has no totalYield counts as 0. Alone in a plant, with no PV inputs
    # either, there is no PV figure at all and 0 is published rather than the plant total (GH#5388)
    print("Test 7: An inverter with no totalYield of its own counts as 0")
    api = build_api()
    api.plant_inverters[test_plant_id] = [hybrid_sn]
    del api.realtime_device_data[hybrid_sn]["totalYield"]
    await api.publish_plant_info()
    alone_yield = state_of(api, pv_entity)

    api = build_api()
    del api.realtime_device_data[hybrid_sn]["totalYield"]
    await api.publish_plant_info()

    if alone_yield != 0.0:
        print(f"**** ERROR: PV yield should be 0.0 when the only inverter has no totalYield and no PV inputs, got {alone_yield} ****")
        failed = True
    elif state_of(api, pv_entity) != 10269.0:
        print(f"**** ERROR: PV yield should be 10269.0 from the other inverter when one has no totalYield, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ An inverter with no totalYield counts as 0 rather than holding the plant")

    # Test 8: An offline inverter that has never reported contributes 0 rather than holding the plant
    print("Test 8: An offline inverter that never reported contributes 0")
    api = build_api()
    del api.realtime_device_data[hybrid_sn]
    api.realtime_device_failed.add(hybrid_sn)
    api.device_info[hybrid_sn]["onlineStatus"] = 0
    await api.publish_plant_info()

    if state_of(api, pv_entity) != 10269.0:
        print(f"**** ERROR: PV yield should be 10269.0 with an offline inverter counted as 0, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ Offline inverter with no known yield counted as 0")

    # Test 9: After a restart the last known yield is seeded from the inverter's own sensor, so a dead
    # inverter stays in the sum rather than stepping the total down
    print("Test 9: Last known yield is seeded from the inverter sensor after a restart")
    api = build_api()
    api.realtime_device_data[hybrid_sn] = {}
    api.realtime_device_failed.add(hybrid_sn)
    api.device_info[hybrid_sn]["onlineStatus"] = 0
    api.dashboard_items[f"sensor.predbat_solax_{test_plant_id}_{hybrid_sn}_total_yield"] = {"state": 459.1, "attributes": {}}
    await api.publish_plant_info()

    if state_of(api, pv_entity) is None or abs(state_of(api, pv_entity) - 10728.1) > 0.01:
        print(f"**** ERROR: PV yield should be 10728.1 with the dead inverter seeded from its sensor, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ Dead inverter's yield seeded from its sensor")

    # Test 10: A sensor state that is not a number is not used as a seed
    print("Test 10: A non-numeric sensor state is not a seed")
    api = build_api()
    del api.realtime_device_data[pv_sn]
    api.realtime_device_failed.add(pv_sn)
    api.dashboard_items[f"sensor.predbat_solax_{test_plant_id}_{pv_sn}_total_yield"] = {"state": "unknown", "attributes": {}}
    await api.publish_plant_info()

    if pv_entity in api.dashboard_items:
        print(f"**** ERROR: PV yield should be held when the only seed is not a number, got {state_of(api, pv_entity)} ****")
        failed = True
    else:
        print("✓ Non-numeric sensor state ignored")

    # Test 11: The inverters are stored under the plant ID as SolaX gives it while the entities use a tidied
    # form of it, a plant ID the tidying changes must still find its inverters and its seed sensor
    print("Test 11: A plant ID that is changed for the entity names still finds its inverters")
    raw_plant_id = "Plant A"
    api = build_api()
    api.plant_info[0]["plantId"] = raw_plant_id
    api.plant_inverters[raw_plant_id] = api.plant_inverters.pop(test_plant_id)
    api.plant_batteries[raw_plant_id] = api.plant_batteries.pop(test_plant_id)
    api.realtime_data[raw_plant_id] = api.realtime_data.pop(test_plant_id)
    for device_sn in [pv_sn, hybrid_sn, battery_sn]:
        api.device_info[device_sn]["plantId"] = raw_plant_id
    api.realtime_device_data[hybrid_sn] = {}
    api.realtime_device_failed.add(hybrid_sn)
    api.dashboard_items[f"sensor.predbat_solax_plant_a_{hybrid_sn}_total_yield"] = {"state": 459.1, "attributes": {}}
    await api.publish_plant_info()

    raw_pv_yield = state_of(api, "sensor.predbat_solax_plant_a_pv_yield")
    if raw_pv_yield is None or abs(raw_pv_yield - 10728.1) > 0.01:
        print(f"**** ERROR: PV yield should be 10728.1 from the inverters and the seed sensor, not the plant figure, got {raw_pv_yield} ****")
        failed = True
    else:
        print("✓ Inverters and seed sensor found for a plant ID that is changed for the entity names")

    return failed


async def test_counter_dip_main(my_predbat):
    """
    Test a lifetime counter that dips and recovers is held rather than read as generation (GH#5388)

    SolaX can return a lower value for a plant total for a while and then the right one again. Published as
    received the recovery is counted as energy produced that day
    """
    failed = False
    print("\n=== Testing lifetime counter dips are held ===")

    test_plant_id = "1618699116555534337"
    inv_a = "H4000000000001"
    inv_b = "H4000000000002"
    battery_sn = "TP123456123123"
    totals = {"total_yield": "totalYield", "total_charged": "totalCharged", "total_discharged": "totalDischarged", "total_imported": "totalImported", "total_exported": "totalExported"}

    def entity(name):
        """Return the plant sensor entity for a name"""
        return f"sensor.predbat_solax_{test_plant_id}_{name}"

    def build_api():
        """Build a plant with two hybrid inverters that each have panels"""
        api = MockSolaxAPI(prefix="predbat")
        api.plant_info = [{"plantId": test_plant_id, "plantName": "Test Plant", "batteryCapacity": 5.8, "pvCapacity": 3.4}]
        api.plant_inverters[test_plant_id] = [inv_a, inv_b]
        api.plant_batteries[test_plant_id] = [battery_sn]
        api.device_info[inv_a] = {"deviceSn": inv_a, "deviceType": 1, "plantId": test_plant_id, "ratedPower": 3.7}
        api.device_info[inv_b] = {"deviceSn": inv_b, "deviceType": 1, "plantId": test_plant_id, "ratedPower": 3.7}
        api.device_info[battery_sn] = {"deviceSn": battery_sn, "deviceType": 2, "plantId": test_plant_id, "ratedPower": 3.0}
        api.realtime_data[test_plant_id] = {"totalYield": 4437.8, "totalCharged": 5000.0, "totalDischarged": 4487.66, "totalImported": 6000.0, "totalExported": 3000.0, "totalEarnings": 0.0}
        api.realtime_device_data[inv_a] = {"deviceSn": inv_a, "deviceStatus": 102, "totalYield": 100.0, "mpptMap": {"MPPT1Power": 500.0}}
        api.realtime_device_data[inv_b] = {"deviceSn": inv_b, "deviceStatus": 102, "totalYield": 50.0, "mpptMap": {"MPPT1Power": 200.0}}
        api.realtime_device_data[battery_sn] = {"deviceSn": battery_sn, "batterySOC": 50, "batteryRemainings": 2.9, "batteryTemperature": 20.0}
        return api

    def state_of(api, entity_id):
        """Return the published state of an entity, or None if it was not published"""
        return api.dashboard_items.get(entity_id, {}).get("state")

    # Test 1: A dip in the plant totals is held, so is the load that is built from them
    print("Test 1: A dip in the plant totals is held")
    api = build_api()
    await api.publish_plant_info()
    load_before = state_of(api, entity("total_load"))
    api.realtime_data[test_plant_id].update({"totalYield": 4260.4, "totalDischarged": 4280.26, "totalImported": 5990.0, "totalExported": 2990.0, "totalCharged": 4990.0})
    await api.publish_plant_info()

    expected = {"total_yield": 4437.8, "total_charged": 5000.0, "total_discharged": 4487.66, "total_imported": 6000.0, "total_exported": 3000.0}
    wrong = {name: state_of(api, entity(name)) for name in expected if state_of(api, entity(name)) != expected[name]}
    if wrong:
        print(f"**** ERROR: Plant totals should be held at their previous values on a dip, got {wrong} ****")
        failed = True
    elif state_of(api, entity("total_load")) != load_before:
        print(f"**** ERROR: Total load should be held at {load_before} while the plant totals dip, got {state_of(api, entity('total_load'))} ****")
        failed = True
    elif not any("lower than" in message for message in api.log_messages):
        print("**** ERROR: A held dip should be logged ****")
        failed = True
    else:
        print("✓ Plant totals and load held on a dip")

    # Test 2: The recovery publishes the new value, which is the true change across the dip
    print("Test 2: The recovery publishes the true value")
    api.realtime_data[test_plant_id].update({"totalYield": 4441.7, "totalDischarged": 4491.56, "totalImported": 6000.0, "totalExported": 3000.0, "totalCharged": 5000.0})
    await api.publish_plant_info()

    if state_of(api, entity("total_yield")) != 4441.7 or state_of(api, entity("total_discharged")) != 4491.56:
        print(f"**** ERROR: Plant totals should follow the counter once it recovers, got {state_of(api, entity('total_yield'))}/{state_of(api, entity('total_discharged'))} ****")
        failed = True
    else:
        print("✓ Plant totals follow the counter once it recovers")

    # Test 3: A lower value that stays for the hold period is a genuine reset and is accepted
    print("Test 3: A lower value is accepted once it has lasted the hold period")
    api.realtime_data[test_plant_id]["totalYield"] = 10.0
    await api.publish_plant_info()
    held = state_of(api, entity("total_yield"))
    api.counter_dip_since[entity("total_yield")] -= timedelta(hours=SOLAX_COUNTER_DIP_HOLD_HOURS, minutes=1)
    await api.publish_plant_info()

    if held != 4441.7:
        print(f"**** ERROR: A reset should be held at 4441.7 at first, got {held} ****")
        failed = True
    elif state_of(api, entity("total_yield")) != 10.0:
        print(f"**** ERROR: A lower value should be accepted after the hold period, got {state_of(api, entity('total_yield'))} ****")
        failed = True
    else:
        print("✓ Lower value accepted as a reset after the hold period")

    # Test 4: After a restart the last published value comes from the sensor, so a dip is still held
    print("Test 4: A dip straight after a restart is held against the sensor value")
    api = build_api()
    for name, key in totals.items():
        api.dashboard_items[entity(name)] = {"state": api.realtime_data[test_plant_id][key], "attributes": {}}
    api.realtime_data[test_plant_id]["totalYield"] = 4260.4
    await api.publish_plant_info()

    if state_of(api, entity("total_yield")) != 4437.8:
        print(f"**** ERROR: Total yield should be held at the sensor value 4437.8 after a restart, got {state_of(api, entity('total_yield'))} ****")
        failed = True
    else:
        print("✓ Dip after a restart held against the sensor value")

    # Test 5: An upward step is published as received
    print("Test 5: An upward step is published")
    api = build_api()
    await api.publish_plant_info()
    api.realtime_data[test_plant_id]["totalYield"] = 8318.7
    await api.publish_plant_info()

    if state_of(api, entity("total_yield")) != 8318.7:
        print(f"**** ERROR: An upward step should be published, got {state_of(api, entity('total_yield'))} ****")
        failed = True
    else:
        print("✓ Upward step published")

    # Test 6: An inverter that reads 0.0 for a while keeps its known yield, in the plant sum and its own sensor
    print("Test 6: An inverter reading 0.0 keeps its known yield")
    api = build_api()
    await api.publish_plant_info()
    await api.publish_device_realtime_data()
    api.realtime_device_data[inv_a]["totalYield"] = 0.0
    await api.publish_plant_info()
    await api.publish_device_realtime_data()
    inverter_entity = f"sensor.predbat_solax_{test_plant_id}_{inv_a}_total_yield"

    if state_of(api, entity("pv_yield")) != 150.0:
        print(f"**** ERROR: PV yield should stay at 150.0 while an inverter reads 0.0, got {state_of(api, entity('pv_yield'))} ****")
        failed = True
    elif state_of(api, inverter_entity) != 100.0:
        print(f"**** ERROR: The inverter's own total yield should stay at 100.0 while it reads 0.0, got {state_of(api, inverter_entity)} ****")
        failed = True
    else:
        api.realtime_device_data[inv_a]["totalYield"] = 101.0
        await api.publish_plant_info()
        if state_of(api, entity("pv_yield")) != 151.0:
            print(f"**** ERROR: PV yield should be 151.0 once the inverter reads again, got {state_of(api, entity('pv_yield'))} ****")
            failed = True
        else:
            print("✓ Inverter reading 0.0 keeps its known yield")

    # Test 7: A plant with no PV inputs and no yield counter publishes 0 PV rather than the plant total, which
    # there is the inverter AC output and so battery discharge, and warns once
    print("Test 7: A plant with no PV source publishes 0 PV and warns once")
    api = build_api()
    api.plant_inverters[test_plant_id] = [inv_a]
    api.realtime_device_data[inv_a] = {"deviceSn": inv_a, "deviceStatus": 102, "totalYield": None, "mpptMap": {}, "pvMap": {}}
    await api.publish_plant_info()
    await api.publish_plant_info()
    warnings = [message for message in api.log_messages if "with PV inputs" in message]

    # 6000.0 + 4487.66 - 3000.0 - 5000.0 + 0.0, the battery discharge is counted once
    if state_of(api, entity("pv_yield")) != 0.0:
        print(f"**** ERROR: PV yield should be 0.0 for a plant with no PV source, got {state_of(api, entity('pv_yield'))} ****")
        failed = True
    elif abs(state_of(api, entity("total_load")) - 2487.66) > 0.01:
        print(f"**** ERROR: Total load should be 2487.66 with no PV term, got {state_of(api, entity('total_load'))} ****")
        failed = True
    elif state_of(api, entity("total_yield")) != 4437.8:
        print(f"**** ERROR: Total yield should still publish the plant figure 4437.8, got {state_of(api, entity('total_yield'))} ****")
        failed = True
    elif len(warnings) != 1:
        print(f"**** ERROR: Expected one warning that the plant has no PV source, got {len(warnings)} ****")
        failed = True
    else:
        print("✓ Plant with no PV source publishes 0 PV and warned once")

    # Test 8: Inverters with panels but no yield of their own still use the plant figure, and do not warn
    print("Test 8: Inverters with PV inputs but no yield use the plant figure")
    api = build_api()
    api.realtime_device_data[inv_a]["totalYield"] = 0.0
    api.realtime_device_data[inv_b]["totalYield"] = 0.0
    await api.publish_plant_info()

    if state_of(api, entity("pv_yield")) != 4437.8:
        print(f"**** ERROR: PV yield should fall back to the plant figure 4437.8 when the inverters have PV inputs, got {state_of(api, entity('pv_yield'))} ****")
        failed = True
    elif any("with PV inputs" in message for message in api.log_messages):
        print("**** ERROR: A plant whose inverters have PV inputs should not warn ****")
        failed = True
    else:
        print("✓ Plant figure used and no warning for a plant whose inverters have PV inputs")

    # Test 9: A yield counter that reads 0.0 is still a PV source, as on a newly commissioned inverter
    print("Test 9: An inverter with a yield counter at 0.0 and no PV maps is a PV source")
    api = build_api()
    api.plant_inverters[test_plant_id] = [inv_a]
    api.realtime_device_data[inv_a] = {"deviceSn": inv_a, "deviceStatus": 102, "totalYield": 0.0, "mpptMap": {}, "pvMap": {}}
    await api.publish_plant_info()

    if any("with PV inputs" in message for message in api.log_messages):
        print("**** ERROR: An inverter with a yield counter should not be warned about as having no PV source ****")
        failed = True
    elif state_of(api, entity("pv_yield")) != 4437.8:
        print(f"**** ERROR: PV yield should use the plant figure 4437.8 while the inverter's own counter reads 0.0, got {state_of(api, entity('pv_yield'))} ****")
        failed = True
    else:
        print("✓ Yield counter at 0.0 counts as a PV source")

    # A hybrid used for storage alone still reports a full set of zero-valued panel inputs.
    # The plant counter follows AC output while the inverter's own lifetime PV counter stays at zero.
    def storage_plant():
        """Build a single hybrid with battery throughput but no recorded solar generation"""
        api = build_api()
        api.plant_info[0]["pvCapacity"] = None
        api.plant_inverters[test_plant_id] = [inv_a]
        api.realtime_device_data[inv_a].update({"totalYield": 0.0, "totalACOutput": 34.0, "mpptMap": {"MPPT1Power": 0.0, "MPPT1Voltage": 0.0, "MPPT1Current": 0.0}, "pvMap": {}})
        api.realtime_data[test_plant_id].update({"totalYield": 34.0, "totalImported": 105.0, "totalExported": 12.0, "totalCharged": 37.0, "totalDischarged": 35.0})
        return api

    print("Test 9a: Battery discharge is counted once even with zero-valued panel inputs")
    api = storage_plant()
    await api.publish_plant_info()
    for name, expected in (("pv_yield", 0.0), ("total_load", 91.0), ("total_yield", 34.0)):
        if state_of(api, entity(name)) != expected:
            print(f"**** ERROR: Storage-only {name} should be {expected}, got {state_of(api, entity(name))} ****")
            failed = True

    api.realtime_data[test_plant_id].update({"totalYield": 36.0, "totalDischarged": 37.0})
    api.realtime_device_data[inv_a]["totalACOutput"] = 36.0
    await api.publish_plant_info()
    if state_of(api, entity("total_load")) != 93.0:
        print("**** ERROR: Another 2 kWh of battery discharge should add only 2 kWh to load ****")
        failed = True

    api.realtime_device_failed.add(inv_a)
    api.realtime_data[test_plant_id]["totalYield"] = 38.0
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 0.0 or state_of(api, entity("total_load")) != 93.0:
        print("**** ERROR: Losing the inverter must not restore the AC yield or change the load ****")
        failed = True
    api.realtime_device_failed.clear()
    api.realtime_device_data[inv_a]["totalYield"] = 1.0
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 1.0 or state_of(api, entity("total_load")) != 94.0:
        print("**** ERROR: Actual inverter generation must count as soon as it appears ****")
        failed = True

    print("Test 9b: A restart and sunrise cannot substitute the lifetime AC counter or freeze the load")
    api = storage_plant()
    inverter = api.realtime_device_data[inv_a]
    del inverter["totalACOutput"]
    inverter["dailyYield"] = None
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 0.0 or state_of(api, entity("total_load")) != 91.0:
        print("**** ERROR: Incomplete AC readings on restart must not count as PV ****")
        failed = True
    inverter["totalACOutput"] = 36.0
    inverter["mpptMap"]["MPPT1Voltage"] = 280
    api.realtime_data[test_plant_id].update({"totalYield": 36.0, "totalImported": 107.0})
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 0.0 or state_of(api, entity("total_load")) != 93.0:
        print("**** ERROR: Live voltage before the first generation must not freeze load or add lifetime AC output ****")
        failed = True
    for value in (7.0, 0.0, 7.0):
        inverter["totalYield"] = value
        await api.publish_plant_info()
        if state_of(api, entity("pv_yield")) != 7.0 or state_of(api, entity("total_load")) != 100.0:
            print("**** ERROR: A transient counter dip must not lose genuine generation ****")
            failed = True

    inverter["mpptMap"]["MPPT1Power"] = 500.0
    del inverter["totalYield"]
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 7.0 or any("without a yield counter" in msg for msg in api.log_messages):
        print("**** ERROR: A missing sample on a metered inverter should hold its yield without an unmetered warning ****")
        failed = True

    previous = storage_plant()
    previous.storage = MockStorage()
    await previous.publish_plant_info()
    await previous.save_counter_state()
    for restart in (False, True):
        api = previous
        if restart:
            api = storage_plant()
            api.storage = previous.storage
            await api.load_counter_state()
            api.realtime_device_failed.add(inv_a)
        api.plant_info[0]["pvCapacity"] = 3.4
        api.realtime_data[test_plant_id]["totalImported"] = 107.0
        await api.publish_plant_info()
        if state_of(api, entity("pv_yield")) != 0.0 or state_of(api, entity("total_load")) != 93.0:
            print(f"**** ERROR: Declaring panels before first generation must keep the inverter counter and update load (restart={restart}) ****")
            failed = True

    print("Test 9c: Preserve the plant fallback for declared panels and plants without batteries")
    for case in ("declared capacity", "no battery"):
        api = storage_plant()
        if case == "declared capacity":
            api.plant_info[0]["pvCapacity"] = 3.4
        else:
            api.plant_batteries[test_plant_id] = []
        await api.publish_plant_info()
        if state_of(api, entity("pv_yield")) != 34.0:
            print(f"**** ERROR: {case} should use the existing plant fallback ****")
            failed = True

    # Old versions filled in a missing counter with zero. Neither storage nor a sensor proves the
    # inverter actually reported that zero. Keep the plant fallback on consecutive polls.
    for seed in ("none", "storage", "sensor"):
        api = storage_plant()
        del api.realtime_device_data[inv_a]["totalYield"]
        api.realtime_device_data[inv_a]["mpptMap"]["MPPT1Power"] = 500.0
        counter = entity(f"{inv_a}_total_yield")
        if seed == "storage":
            api.counter_stored[counter] = 0.0
        elif seed == "sensor":
            api.dashboard_items[counter] = {"state": 0.0, "attributes": {}}
        for _ in range(2):
            await api.publish_plant_info()
            await api.publish_device_realtime_data()
            if state_of(api, entity("pv_yield")) != 34.0 or state_of(api, entity("total_load")) != 125.0:
                print(f"**** ERROR: A missing counter must retain the plant fallback (seed={seed}) ****")
                failed = True

    print("Test 9d: Adding or replacing an inverter cannot replay lifetime AC output")
    for replace in (False, True):
        api = storage_plant()
        await api.publish_plant_info()
        api.plant_info[0]["pvCapacity"] = 3.4
        api.plant_inverters[test_plant_id] = [inv_b] if replace else [inv_a, inv_b]
        api.realtime_device_data[inv_b].update({"totalYield": 0.0, "mpptMap": {"MPPT1Power": 0.0}})
        for value in (0.0, 1.0):
            api.realtime_device_data[inv_b]["totalYield"] = value
            await api.publish_plant_info()
            if state_of(api, entity("pv_yield")) != value or state_of(api, entity("total_load")) != 91.0 + value:
                print(f"**** ERROR: Inverter change must keep the counter source (replace={replace}, yield={value}) ****")
                failed = True
        if not replace:
            api.plant_inverters[test_plant_id] = [inv_a]
            api.plant_info[0]["pvCapacity"] = None
            await api.publish_plant_info()
            if state_of(api, entity("pv_yield")) != 1.0 or state_of(api, entity("total_load")) != 92.0:
                print("**** ERROR: A temporarily missing producer must not reset the inverter sum ****")
                failed = True

            api.storage = MockStorage()
            await api.save_counter_state()
            restarted = storage_plant()
            restarted.storage = api.storage
            await restarted.load_counter_state()
            restarted.realtime_data[test_plant_id]["totalImported"] = 107.0
            await restarted.publish_plant_info()
            if state_of(restarted, entity("pv_yield")) != 1.0 or state_of(restarted, entity("total_load")) != 94.0:
                print("**** ERROR: Partial discovery after restart must hold an earlier positive sum ****")
                failed = True

    api = storage_plant()
    await api.publish_plant_info()
    api.plant_inverters[test_plant_id].append(inv_b)
    api.realtime_device_data[inv_b]["totalYield"] = None
    api.realtime_data[test_plant_id]["totalYield"] = 39.0
    await api.publish_plant_info()
    if state_of(api, entity("pv_yield")) != 0.0 or not any("without a yield counter" in msg for msg in api.log_messages):
        print("**** ERROR: Alert on an unmetered producer rather than counting mixed AC output as solar ****")
        failed = True
    for value in (5.0, 6.0):
        api.realtime_device_data[inv_a]["totalYield"] = value
        await api.publish_plant_info()
        if state_of(api, entity("pv_yield")) != value or state_of(api, entity("total_load")) != 91.0 + value:
            print("**** ERROR: An added inverter with no counter must not freeze the other inverter's yield ****")
            failed = True

    # Test 10: The time a dip started is saved, so a restart does not start the hold period again. A system
    # restarted every day would otherwise hold the old total for ever after a genuine reset
    print("Test 10: The dip start time survives a restart")
    storage = MockStorage()
    api = build_api()
    api.storage = storage
    await api.publish_plant_info()
    api.realtime_data[test_plant_id]["totalYield"] = 10.0
    await api.publish_plant_info()
    await api.save_counter_state()
    saved = storage.data.get("counters", {})

    if entity("total_yield") not in saved.get("dip_since", {}):
        print(f"**** ERROR: The dip start time should be saved to storage, got {saved} ****")
        failed = True
    else:
        # The restart: a new instance, the sensor still holding the old value, the dip now over a day old
        saved["dip_since"][entity("total_yield")] = (datetime.now(timezone.utc) - timedelta(hours=SOLAX_COUNTER_DIP_HOLD_HOURS, minutes=1)).isoformat()
        restarted = build_api()
        restarted.storage = storage
        restarted.dashboard_items = {entity_id: dict(item) for entity_id, item in api.dashboard_items.items()}
        restarted.realtime_data[test_plant_id]["totalYield"] = 10.0
        await restarted.load_counter_state()
        await restarted.publish_plant_info()

        if state_of(restarted, entity("total_yield")) != 10.0:
            print(f"**** ERROR: A reset older than the hold period should be accepted after a restart, got {state_of(restarted, entity('total_yield'))} ****")
            failed = True
        else:
            print("✓ Dip start time restored from storage, reset accepted after a restart")

    # Test 11: With the sensors gone after a restart the last values come from storage, so a dip is still held
    print("Test 11: The last values come from storage when the sensors are gone")
    storage = MockStorage()
    api = build_api()
    api.storage = storage
    await api.publish_plant_info()
    await api.save_counter_state()
    restarted = build_api()
    restarted.storage = storage
    restarted.realtime_data[test_plant_id]["totalYield"] = 4260.4
    await restarted.load_counter_state()
    await restarted.publish_plant_info()

    if state_of(restarted, entity("total_yield")) != 4437.8:
        print(f"**** ERROR: Total yield should be held at the stored 4437.8 when the sensor is gone, got {state_of(restarted, entity('total_yield'))} ****")
        failed = True
    else:
        print("✓ Dip held against the stored value when the sensors are gone")

    # Test 12: Nothing is written while nothing has changed, and an unchanged dip is not written every cycle
    print("Test 12: The counter state is only saved when it needs to be")
    saves_before = len(storage.saved)
    await restarted.save_counter_state()
    saves_after_dip = len(storage.saved)
    await restarted.publish_plant_info()
    await restarted.save_counter_state()

    if saves_after_dip != saves_before + 1:
        print(f"**** ERROR: A new dip should be saved straight away, {saves_after_dip - saves_before} saves ****")
        failed = True
    elif len(storage.saved) != saves_after_dip:
        print(f"**** ERROR: An unchanged dip should not be saved again, {len(storage.saved) - saves_after_dip} extra saves ****")
        failed = True
    else:
        print("✓ Counter state saved only when needed")

    return failed


async def test_write_setting_from_event(my_predbat):
    """
    Test event wrapper methods (switch_event, number_event, select_event)
    Tests parsing entity IDs and updating control settings
    """
    failed = False

    # Create mock SolaX API instance
    solax_api = MockSolaxAPI(prefix="predbat")

    # Set up test plant and controls
    test_plant_id = "1618699116555534337"
    solax_api.controls = {
        test_plant_id: {
            "reserve": 10,
            "charge": {"start_time": "00:00:00", "end_time": "06:00:00", "enable": False, "target_soc": 100, "rate": 5000},
            "export": {"start_time": "00:00:00", "end_time": "00:00:00", "enable": False, "target_soc": 10, "rate": 5000},
        }
    }

    # Mock plant_inverters for get_max_power_inverter
    solax_api.plant_inverters = {test_plant_id: ["H1234567890"]}
    solax_api.device_info = {"H1234567890": {"deviceType": 1, "ratedPower": 5.0}}  # 5kW

    # Test 1: Update reserve setting (number type)
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_setting_reserve"
    new_value = 20

    await solax_api.number_event(entity_id, new_value)

    if solax_api.controls[test_plant_id]["reserve"] != new_value:
        print(f"**** ERROR: Reserve not updated. Expected {new_value}, got {solax_api.controls[test_plant_id]['reserve']} ****")
        failed = True
    else:
        print(f"✓ Reserve setting updated to {new_value}")

    # Test 1b: A value outside the range the entity advertises is clamped rather than stored as given,
    # a service call can bypass the min and max that the number entity publishes
    await solax_api.number_event(entity_id, 1)
    if solax_api.controls[test_plant_id]["reserve"] != SOLAX_MIN_RESERVE_PERCENT:
        print(f"**** ERROR: Reserve below the floor should clamp to {SOLAX_MIN_RESERVE_PERCENT}, got {solax_api.controls[test_plant_id]['reserve']} ****")
        failed = True
    else:
        await solax_api.number_event(entity_id, 150)
        if solax_api.controls[test_plant_id]["reserve"] != 100:
            print(f"**** ERROR: Reserve above the maximum should clamp to 100, got {solax_api.controls[test_plant_id]['reserve']} ****")
            failed = True
        else:
            print(f"✓ Out of range reserve clamped to {SOLAX_MIN_RESERVE_PERCENT}-100")
    await solax_api.number_event(entity_id, new_value)  # Restore for the tests below

    # Test 2: Invalid entity ID format
    invalid_entity_id = "number.invalid_format"
    await solax_api.number_event(invalid_entity_id, 30)

    # Should not crash and reserve should remain unchanged
    if solax_api.controls[test_plant_id]["reserve"] != new_value:
        print(f"**** ERROR: Reserve changed on invalid entity ID ****")
        failed = True
    else:
        print(f"✓ Invalid entity ID handled gracefully")

    # Test 3: Plant not in controls
    missing_plant_id = "9999999999999999999"
    entity_id = f"number.{solax_api.prefix}_solax_{missing_plant_id}_setting_reserve"
    await solax_api.number_event(entity_id, 40)

    # Should not crash, just log a warning
    if missing_plant_id in solax_api.controls:
        print(f"**** ERROR: Missing plant incorrectly added to controls ****")
        failed = True
    else:
        print(f"✓ Missing plant handled correctly")

    # Test 4: Invalid number value
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_setting_reserve"
    await solax_api.number_event(entity_id, "invalid")

    # Should not crash and reserve should remain unchanged
    if solax_api.controls[test_plant_id]["reserve"] != new_value:
        print(f"**** ERROR: Reserve changed on invalid number value ****")
        failed = True
    else:
        print(f"✓ Invalid number value handled gracefully")

    # Test 5: Update charge start_time (battery schedule)
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_start_time"
    new_time = "01:30:00"
    await solax_api.select_event(entity_id, new_time)

    if solax_api.controls[test_plant_id]["charge"]["start_time"] != new_time:
        print(f"**** ERROR: Charge start_time not updated. Expected {new_time}, got {solax_api.controls[test_plant_id]['charge']['start_time']} ****")
        failed = True
    else:
        print(f"✓ Charge start_time updated to {new_time}")

    # Test 6: Update charge end_time
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_end_time"
    new_time = "05:30:00"
    await solax_api.select_event(entity_id, new_time)

    if solax_api.controls[test_plant_id]["charge"]["end_time"] != new_time:
        print(f"**** ERROR: Charge end_time not updated. Expected {new_time}, got {solax_api.controls[test_plant_id]['charge']['end_time']} ****")
        failed = True
    else:
        print(f"✓ Charge end_time updated to {new_time}")

    # Test 7: Update charge enable (switch - turn_on service)
    entity_id = f"switch.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_enable"
    await solax_api.switch_event(entity_id, "turn_on")

    if solax_api.controls[test_plant_id]["charge"]["enable"] is not True:
        print(f"**** ERROR: Charge enable not set to True ****")
        failed = True
    else:
        print(f"✓ Charge enable turned on")

    # Test 8: Update charge enable (switch - turn_off service)
    await solax_api.switch_event(entity_id, "turn_off")

    if solax_api.controls[test_plant_id]["charge"]["enable"] is not False:
        print(f"**** ERROR: Charge enable not set to False ****")
        failed = True
    else:
        print(f"✓ Charge enable turned off")

    # Test 9: Update export start_time
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_export_start_time"
    new_time = "16:00:00"
    await solax_api.select_event(entity_id, new_time)

    if solax_api.controls[test_plant_id]["export"]["start_time"] != new_time:
        print(f"**** ERROR: Export start_time not updated. Expected {new_time}, got {solax_api.controls[test_plant_id]['export']['start_time']} ****")
        failed = True
    else:
        print(f"✓ Export start_time updated to {new_time}")

    # Test 10: Update charge target_soc
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_target_soc"
    new_soc = 95
    await solax_api.number_event(entity_id, new_soc)

    if solax_api.controls[test_plant_id]["charge"]["target_soc"] != new_soc:
        print(f"**** ERROR: Charge target_soc not updated. Expected {new_soc}, got {solax_api.controls[test_plant_id]['charge']['target_soc']} ****")
        failed = True
    else:
        print(f"✓ Charge target_soc updated to {new_soc}")

    # Test 11: Update charge rate
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_rate"
    new_rate = 3000
    await solax_api.number_event(entity_id, new_rate)

    if solax_api.controls[test_plant_id]["charge"]["rate"] != new_rate:
        print(f"**** ERROR: Charge rate not updated. Expected {new_rate}, got {solax_api.controls[test_plant_id]['charge']['rate']} ****")
        failed = True
    else:
        print(f"✓ Charge rate updated to {new_rate}")

    # Test 12: Invalid time format (HH:MM instead of HH:MM:SS) - should be auto-fixed
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_start_time"
    new_time_short = "02:00"
    expected_time = "02:00:00"
    await solax_api.select_event(entity_id, new_time_short)

    if solax_api.controls[test_plant_id]["charge"]["start_time"] != expected_time:
        print(f"**** ERROR: Time format conversion failed. Expected {expected_time}, got {solax_api.controls[test_plant_id]['charge']['start_time']} ****")
        failed = True
    else:
        print(f"✓ Time format auto-converted from {new_time_short} to {expected_time}")

    # Test 13: Update export target_soc
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_export_target_soc"
    new_export_soc = 15
    await solax_api.number_event(entity_id, new_export_soc)

    if solax_api.controls[test_plant_id]["export"]["target_soc"] != new_export_soc:
        print(f"**** ERROR: Export target_soc not updated. Expected {new_export_soc}, got {solax_api.controls[test_plant_id]['export']['target_soc']} ****")
        failed = True
    else:
        print(f"✓ Export target_soc updated to {new_export_soc}")

    # Test 14: Update export rate
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_export_rate"
    new_export_rate = 4000
    await solax_api.number_event(entity_id, new_export_rate)

    if solax_api.controls[test_plant_id]["export"]["rate"] != new_export_rate:
        print(f"**** ERROR: Export rate not updated. Expected {new_export_rate}, got {solax_api.controls[test_plant_id]['export']['rate']} ****")
        failed = True
    else:
        print(f"✓ Export rate updated to {new_export_rate}")

    # Test 15: Update export end_time
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_export_end_time"
    new_time = "19:30:00"
    await solax_api.select_event(entity_id, new_time)

    if solax_api.controls[test_plant_id]["export"]["end_time"] != new_time:
        print(f"**** ERROR: Export end_time not updated. Expected {new_time}, got {solax_api.controls[test_plant_id]['export']['end_time']} ****")
        failed = True
    else:
        print(f"✓ Export end_time updated to {new_time}")

    # Test 16: Update export enable (switch - turn_on service)
    entity_id = f"switch.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_export_enable"
    await solax_api.switch_event(entity_id, "turn_on")

    if solax_api.controls[test_plant_id]["export"]["enable"] is not True:
        print(f"**** ERROR: Export enable not set to True ****")
        failed = True
    else:
        print(f"✓ Export enable turned on")

    # Test 17: Update export enable (switch - toggle service)
    await solax_api.switch_event(entity_id, "toggle")

    if solax_api.controls[test_plant_id]["export"]["enable"] is not False:
        print(f"**** ERROR: Export enable not toggled to False ****")
        failed = True
    else:
        print(f"✓ Export enable toggled off")

    return failed


async def test_write_battery_schedule_event_guards(my_predbat):
    """
    Test write_battery_schedule_event's guard branches - every way an entity id or a value can be
    refused before the controls dictionary is touched, each with a named log line and the controls
    left exactly as they were.
    """
    failed = False
    solax_api = MockSolaxAPI(prefix="predbat")

    # Set up test plant and controls
    test_plant_id = "1618699116555534337"
    solax_api.controls = {
        test_plant_id: {
            "reserve": 10,
            "charge": {"start_time": "00:00:00", "end_time": "06:00:00", "enable": False, "target_soc": 100, "rate": 5000},
            "export": {"start_time": "00:00:00", "end_time": "00:00:00", "enable": False, "target_soc": 10, "rate": 5000},
        }
    }

    def logged(fragment):
        """Whether any captured log line contains fragment."""
        return any(fragment in message for message in solax_api.log_messages)

    # Guard 1: an entity id carrying no direction part at all is refused before the controls move.
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_reserve"
    await solax_api.write_battery_schedule_event(entity_id, 20)
    if solax_api.controls[test_plant_id]["reserve"] != 10:
        print("**** ERROR: A direction-less entity id changed the reserve control ****")
        failed = True
    if not logged("Unable to parse direction"):
        print("**** ERROR: The unparseable direction was not logged ****")
        failed = True
    else:
        print(f"✓ Direction-less entity id refused: {entity_id}")

    # Guard 2: an entity id that cannot be split into a plant at all is refused by the parse
    # exception - both shapes that reach it, a missing "solax" part (ValueError) and "solax" as
    # the final part (IndexError on the part after it).
    await solax_api.write_battery_schedule_event("number.invalid_format", 30)
    await solax_api.write_battery_schedule_event(f"select.{solax_api.prefix}_solax", 30)
    if solax_api.controls[test_plant_id]["charge"]["rate"] != 5000:
        print("**** ERROR: An unparseable entity id changed the controls ****")
        failed = True
    parse_logs = [message for message in solax_api.log_messages if "Unable to parse entity_id" in message]
    if len(parse_logs) != 2:
        print(f"**** ERROR: Both unparseable entity ids should have been logged, got {len(parse_logs)} ****")
        failed = True
    else:
        print("✓ Unparseable entity ids refused (ValueError and IndexError shapes)")

    # Guard 3: a plant that is not in controls is refused, and the plant is not invented.
    missing_plant_id = "9999999999999999999"
    result = await solax_api.write_battery_schedule_event(f"number.{solax_api.prefix}_solax_{missing_plant_id}_battery_schedule_charge_rate", 100)
    if result is not False:
        print(f"**** ERROR: A missing plant should refuse with False, got {result!r} ****")
        failed = True
    if missing_plant_id in solax_api.controls:
        print("**** ERROR: The missing plant was incorrectly added to controls ****")
        failed = True
    if not logged(f"No controls found for plant {missing_plant_id}"):
        print("**** ERROR: The missing plant was not logged ****")
        failed = True
    else:
        print("✓ Missing plant refused")

    # Guard 4: a plant that IS in controls but has no entry for the direction is refused. The plant
    # id carries no underscore so the split yields it whole.
    other_plant_id = "9999999999999999998"
    solax_api.controls[other_plant_id] = {"reserve": 10}
    result = await solax_api.write_battery_schedule_event(f"number.{solax_api.prefix}_solax_{other_plant_id}_battery_schedule_charge_rate", 100)
    if result is not False:
        print(f"**** ERROR: A missing direction should refuse with False, got {result!r} ****")
        failed = True
    if set(solax_api.controls[other_plant_id]) != {"reserve"}:
        print(f"**** ERROR: The missing direction was incorrectly added: {solax_api.controls[other_plant_id]} ****")
        failed = True
    if not logged(f"No controls found for plant {other_plant_id} direction charge"):
        print("**** ERROR: The missing direction was not logged ****")
        failed = True
    else:
        print("✓ Missing direction refused")

    # Guard 5: a time value that is not a real time of day is refused, leaving the control as it was.
    entity_id = f"select.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_start_time"
    await solax_api.write_battery_schedule_event(entity_id, "25:00:00")
    if solax_api.controls[test_plant_id]["charge"]["start_time"] != "00:00:00":
        print(f"**** ERROR: An invalid time changed the control: {solax_api.controls[test_plant_id]['charge']['start_time']} ****")
        failed = True
    if not logged("Invalid time value"):
        print("**** ERROR: The invalid time was not logged ****")
        failed = True
    else:
        print("✓ Invalid time refused")

    # Guard 6: a number field whose value will not convert is refused, leaving the control as it was.
    entity_id = f"number.{solax_api.prefix}_solax_{test_plant_id}_battery_schedule_charge_rate"
    await solax_api.write_battery_schedule_event(entity_id, "invalid")
    if solax_api.controls[test_plant_id]["charge"]["rate"] != 5000:
        print(f"**** ERROR: An invalid number changed the control: {solax_api.controls[test_plant_id]['charge']['rate']} ****")
        failed = True
    if not logged("Invalid number value"):
        print("**** ERROR: The invalid number was not logged ****")
        failed = True
    else:
        print("✓ Invalid number refused")

    return failed


async def test_fetch_controls(solax_api, test_plant_id):
    """
    Test fetch_controls method - reads from HA state and populates controls dictionary
    """
    failed = False
    prefix = solax_api.prefix

    # Pre-populate dashboard items with mock HA state (simulating what HA would return)
    # Reserve setting
    solax_api.dashboard_items[f"number.{prefix}_solax_{test_plant_id}_setting_reserve"] = {"state": 25, "attributes": {}}

    # Charge schedule
    solax_api.dashboard_items[f"select.{prefix}_solax_{test_plant_id}_battery_schedule_charge_start_time"] = {"state": "02:30:00", "attributes": {}}
    solax_api.dashboard_items[f"select.{prefix}_solax_{test_plant_id}_battery_schedule_charge_end_time"] = {"state": "06:00:00", "attributes": {}}
    solax_api.dashboard_items[f"switch.{prefix}_solax_{test_plant_id}_battery_schedule_charge_enable"] = {"state": True, "attributes": {}}
    solax_api.dashboard_items[f"number.{prefix}_solax_{test_plant_id}_battery_schedule_charge_target_soc"] = {"state": 90, "attributes": {}}
    solax_api.dashboard_items[f"number.{prefix}_solax_{test_plant_id}_battery_schedule_charge_rate"] = {"state": 5000, "attributes": {}}

    # Export schedule
    solax_api.dashboard_items[f"select.{prefix}_solax_{test_plant_id}_battery_schedule_export_start_time"] = {"state": "16:30:00", "attributes": {}}
    solax_api.dashboard_items[f"select.{prefix}_solax_{test_plant_id}_battery_schedule_export_end_time"] = {"state": "19:00:00", "attributes": {}}
    solax_api.dashboard_items[f"switch.{prefix}_solax_{test_plant_id}_battery_schedule_export_enable"] = {"state": False, "attributes": {}}
    solax_api.dashboard_items[f"number.{prefix}_solax_{test_plant_id}_battery_schedule_export_target_soc"] = {"state": 20, "attributes": {}}
    solax_api.dashboard_items[f"number.{prefix}_solax_{test_plant_id}_battery_schedule_export_rate"] = {"state": 4500, "attributes": {}}

    # Clear controls to ensure fetch_controls populates it
    solax_api.controls = {}

    # Call fetch_controls
    result = await solax_api.fetch_controls(test_plant_id)

    if not result:
        print("**** ERROR: fetch_controls returned False ****")
        failed = True

    # Verify reserve setting
    if solax_api.controls[test_plant_id].get("reserve") != 25:
        print(f"**** ERROR: Reserve not fetched correctly. Expected 25, got {solax_api.controls[test_plant_id].get('reserve')} ****")
        failed = True
    else:
        print("✓ Reserve fetched correctly (25)")

    # Verify charge schedule
    charge_controls = solax_api.controls[test_plant_id]["charge"]
    if charge_controls.get("start_time") != "02:30:00":
        print(f"**** ERROR: Charge start_time not fetched correctly. Expected 02:30:00, got {charge_controls.get('start_time')} ****")
        failed = True
    else:
        print("✓ Charge start_time fetched correctly (02:30:00)")

    if charge_controls.get("end_time") != "06:00:00":
        print(f"**** ERROR: Charge end_time not fetched correctly. Expected 06:00:00, got {charge_controls.get('end_time')} ****")
        failed = True
    else:
        print("✓ Charge end_time fetched correctly (06:00:00)")

    if charge_controls.get("enable") is not True:
        print(f"**** ERROR: Charge enable not fetched correctly. Expected True, got {charge_controls.get('enable')} ****")
        failed = True
    else:
        print("✓ Charge enable fetched correctly (True)")

    if charge_controls.get("target_soc") != 90:
        print(f"**** ERROR: Charge target_soc not fetched correctly. Expected 90, got {charge_controls.get('target_soc')} ****")
        failed = True
    else:
        print("✓ Charge target_soc fetched correctly (90)")

    if charge_controls.get("rate") != 5000:
        print(f"**** ERROR: Charge rate not fetched correctly. Expected 5000, got {charge_controls.get('rate')} ****")
        failed = True
    else:
        print("✓ Charge rate fetched correctly (5000)")

    # Verify export schedule
    export_controls = solax_api.controls[test_plant_id]["export"]
    if export_controls.get("start_time") != "16:30:00":
        print(f"**** ERROR: Export start_time not fetched correctly. Expected 16:30:00, got {export_controls.get('start_time')} ****")
        failed = True
    else:
        print("✓ Export start_time fetched correctly (16:30:00)")

    if export_controls.get("end_time") != "19:00:00":
        print(f"**** ERROR: Export end_time not fetched correctly. Expected 19:00:00, got {export_controls.get('end_time')} ****")
        failed = True
    else:
        print("✓ Export end_time fetched correctly (19:00:00)")

    if export_controls.get("enable") is not False:
        print(f"**** ERROR: Export enable not fetched correctly. Expected False, got {export_controls.get('enable')} ****")
        failed = True
    else:
        print("✓ Export enable fetched correctly (False)")

    if export_controls.get("target_soc") != 20:
        print(f"**** ERROR: Export target_soc not fetched correctly. Expected 20, got {export_controls.get('target_soc')} ****")
        failed = True
    else:
        print("✓ Export target_soc fetched correctly (20)")

    if export_controls.get("rate") != 4500:
        print(f"**** ERROR: Export rate not fetched correctly. Expected 4500, got {export_controls.get('rate')} ****")
        failed = True
    else:
        print("✓ Export rate fetched correctly (4500)")

    return failed


async def test_publish_plant_info_main(my_predbat):
    """
    Wrapper for test_publish_plant_info
    """
    # Create mock SolaX API instance
    solax_api = MockSolaxAPI(prefix="predbat")

    # Test plant configuration
    test_plant_id = "1618699116555534337"
    test_plant_name = "Test Plant"

    # Set up plant info
    solax_api.plant_info = [
        {
            "plantId": test_plant_id,
            "plantName": test_plant_name,
            "pvCapacity": 8.5,
            "batteryCapacity": 15.0,
        }
    ]

    # Set up plant inverters and batteries
    solax_api.plant_inverters[test_plant_id] = ["H1231231932123"]
    solax_api.plant_batteries[test_plant_id] = ["TP123456123123"]

    # Set up device info
    solax_api.device_info["H1231231932123"] = {
        "deviceSn": "H1231231932123",
        "deviceType": 1,
        "plantId": test_plant_id,
        "ratedPower": 10.0,
    }
    solax_api.device_info["TP123456123123"] = {
        "deviceSn": "TP123456123123",
        "deviceType": 2,
        "plantId": test_plant_id,
        "ratedPower": 5.0,
    }

    # Set up realtime data
    solax_api.realtime_data[test_plant_id] = {
        "totalYield": 3250.5,
        "totalCharged": 1850.2,
        "totalDischarged": 1720.8,
        "totalImported": 4200.3,
        "totalExported": 2800.7,
        "totalEarnings": 485.50,
    }

    # Set up realtime device data for battery
    solax_api.realtime_device_data["TP123456123123"] = {
        "batterySOC": 75,
        "batteryTemperature": 18.5,
        "batteryRemainings": 11.25,  # 75% of 15.0 kWh
    }

    # Set up realtime device data for the inverter, the PV yield is built from it
    solax_api.realtime_device_data["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceStatus": 102, "totalYield": 3250.5}

    return await test_publish_plant_info(solax_api, test_plant_id, test_plant_name)


async def test_publish_plant_info_capacity_floor_main(my_predbat):
    """
    Test the published battery capacity is never below the measured energy remaining

    The plant capacity is a nominal figure from the SolaX portal and is often rounded down, so a nearly
    full battery can report more energy remaining than the nominal capacity (soc_kw > soc_max in Predbat)
    """
    failed = False

    # Create mock SolaX API instance
    solax_api = MockSolaxAPI(prefix="predbat")
    test_plant_id = "1618699116555534337"

    # Nominal capacity of 6.0 kWh, but the pack is really 6.16 kWh and is 99% full
    solax_api.plant_info = [{"plantId": test_plant_id, "plantName": "Test Plant", "pvCapacity": 4.0, "batteryCapacity": 6.0}]
    solax_api.plant_inverters[test_plant_id] = ["H4502AI4634062"]
    solax_api.plant_batteries[test_plant_id] = ["TP123456123123"]
    solax_api.device_info["H4502AI4634062"] = {"deviceSn": "H4502AI4634062", "deviceType": 1, "plantId": test_plant_id, "ratedPower": 5.0}
    solax_api.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "plantId": test_plant_id, "ratedPower": 5.0}
    solax_api.realtime_data[test_plant_id] = {}
    solax_api.realtime_device_data["TP123456123123"] = {"batterySOC": 99, "batteryTemperature": 30.0, "batteryRemainings": 6.1}

    await solax_api.publish_plant_info()

    soc_entity = f"sensor.{solax_api.prefix}_solax_{test_plant_id}_battery_soc"
    capacity_entity = f"sensor.{solax_api.prefix}_solax_{test_plant_id}_battery_capacity"
    battery_soc = solax_api.dashboard_items.get(soc_entity, {}).get("state")
    battery_capacity = solax_api.dashboard_items.get(capacity_entity, {}).get("state")

    if battery_soc != 6.1:
        print(f"**** ERROR: Battery SOC incorrect. Expected 6.1, got {battery_soc} ****")
        failed = True
    elif battery_capacity != 6.1:
        print(f"**** ERROR: Battery capacity should be floored at the current SOC 6.1, got {battery_capacity} ****")
        failed = True
    elif solax_api.dashboard_items[soc_entity]["attributes"]["soc_max"] != 6.1:
        print(f"**** ERROR: soc_max attribute should match the published capacity, got {solax_api.dashboard_items[soc_entity]['attributes']['soc_max']} ****")
        failed = True
    else:
        print("✓ Battery capacity floored at the current SOC when the nominal capacity is lower")

    # A nominal capacity above the current SOC must be left alone
    solax_api.realtime_device_data["TP123456123123"]["batteryRemainings"] = 3.0
    solax_api.realtime_device_data["TP123456123123"]["batterySOC"] = 50
    solax_api.dashboard_items = {}
    await solax_api.publish_plant_info()

    battery_capacity = solax_api.dashboard_items.get(capacity_entity, {}).get("state")
    if battery_capacity != 6.0:
        print(f"**** ERROR: Battery capacity should be the nominal 6.0, got {battery_capacity} ****")
        failed = True
    else:
        print("✓ Nominal battery capacity is used when it is above the current SOC")

    return failed


async def test_publish_plant_info(solax_api, test_plant_id, test_plant_name):
    """
    Test publish_plant_info method - publishes plant sensors to dashboard
    """
    failed = False
    prefix = solax_api.prefix

    # Clear dashboard items
    solax_api.dashboard_items = {}

    # Call publish_plant_info
    await solax_api.publish_plant_info()

    # Test 1: Battery SOC sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_battery_soc"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Battery SOC sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        expected_soc = 11.25  # 75% of 15.0 kWh
        if item["state"] != expected_soc:
            print(f"**** ERROR: Battery SOC incorrect. Expected {expected_soc}, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "kWh":
            print(f"**** ERROR: Battery SOC unit incorrect ****")
            failed = True
        else:
            print(f"✓ Battery SOC sensor published correctly ({expected_soc} kWh)")

    # Test 2: Battery capacity sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_battery_capacity"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Battery capacity sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 15.0:
            print(f"**** ERROR: Battery capacity incorrect. Expected 15.0, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Battery capacity sensor published correctly (15.0 kWh)")

    # Test 3: Battery temperature sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_battery_temperature"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Battery temperature sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 18.5:
            print(f"**** ERROR: Battery temperature incorrect. Expected 18.5, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "°C":
            print(f"**** ERROR: Battery temperature unit incorrect ****")
            failed = True
        else:
            print(f"✓ Battery temperature sensor published correctly (18.5°C)")

    # Test 4: Battery max power sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_battery_max_power"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Battery max power sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        expected_power = 5000  # 5.0 kW * 1000
        if item["state"] != expected_power:
            print(f"**** ERROR: Battery max power incorrect. Expected {expected_power}, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "W":
            print(f"**** ERROR: Battery max power unit incorrect ****")
            failed = True
        else:
            print(f"✓ Battery max power sensor published correctly ({expected_power}W)")

    # Test 5: Inverter max power sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_inverter_max_power"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Inverter max power sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        expected_power = 10000  # 10.0 kW * 1000
        if item["state"] != expected_power:
            print(f"**** ERROR: Inverter max power incorrect. Expected {expected_power}, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "W":
            print(f"**** ERROR: Inverter max power unit incorrect ****")
            failed = True
        else:
            print(f"✓ Inverter max power sensor published correctly ({expected_power}W)")

    # Test 6: PV capacity sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_pv_capacity"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: PV capacity sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 8.5:
            print(f"**** ERROR: PV capacity incorrect. Expected 8.5, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "kWp":
            print(f"**** ERROR: PV capacity unit incorrect ****")
            failed = True
        else:
            print(f"✓ PV capacity sensor published correctly (8.5 kWp)")

    # Test 7: Total yield sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_yield"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total yield sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 3250.5:
            print(f"**** ERROR: Total yield incorrect. Expected 3250.5, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "kWh":
            print(f"**** ERROR: Total yield unit incorrect ****")
            failed = True
        else:
            print(f"✓ Total yield sensor published correctly (3250.5 kWh)")

    # Test 8: Total charged sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_charged"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total charged sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 1850.2:
            print(f"**** ERROR: Total charged incorrect. Expected 1850.2, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Total charged sensor published correctly (1850.2 kWh)")

    # Test 9: Total discharged sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_discharged"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total discharged sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 1720.8:
            print(f"**** ERROR: Total discharged incorrect. Expected 1720.8, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Total discharged sensor published correctly (1720.8 kWh)")

    # Test 10: Total imported sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_imported"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total imported sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 4200.3:
            print(f"**** ERROR: Total imported incorrect. Expected 4200.3, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Total imported sensor published correctly (4200.3 kWh)")

    # Test 11: Total exported sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_exported"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total exported sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 2800.7:
            print(f"**** ERROR: Total exported incorrect. Expected 2800.7, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Total exported sensor published correctly (2800.7 kWh)")

    # Test 12: Total load sensor (calculated)
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_load"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total load sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        # Formula: imported + discharged - exported - charged + yield
        # 4200.3 + 1720.8 - 2800.7 - 1850.2 + 3250.5 = 4520.7
        expected_load = 4520.7
        if abs(item["state"] - expected_load) > 0.01:  # Allow small floating point error
            print(f"**** ERROR: Total load incorrect. Expected {expected_load}, got {item['state']} ****")
            failed = True
        else:
            print(f"✓ Total load sensor published correctly ({expected_load} kWh)")

    # Test 13: Total earnings sensor
    entity_id = f"sensor.{prefix}_solax_{test_plant_id}_total_earnings"
    if entity_id not in solax_api.dashboard_items:
        print(f"**** ERROR: Total earnings sensor not published ****")
        failed = True
    else:
        item = solax_api.dashboard_items[entity_id]
        if item["state"] != 485.50:
            print(f"**** ERROR: Total earnings incorrect. Expected 485.50, got {item['state']} ****")
            failed = True
        elif item["attributes"]["unit_of_measurement"] != "currency":
            print(f"**** ERROR: Total earnings unit incorrect ****")
            failed = True
        else:
            print(f"✓ Total earnings sensor published correctly (485.50)")

    return failed


async def test_get_access_token_main(my_predbat):
    """
    Test get_access_token() method with various scenarios
    """
    failed = False
    solax_api = MockSolaxAPI(prefix="predbat")

    # Test 1: Successful authentication
    print("Test 1: Successful authentication")
    solax_api.error_count = 0
    solax_api.access_token = None
    solax_api.token_expiry = None

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "result": {"access_token": "test_token_123", "expires_in": 2592000}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token != "test_token_123":
            print(f"**** ERROR: Expected token 'test_token_123', got '{token}' ****")
            failed = True
        elif solax_api.access_token != "test_token_123":
            print(f"**** ERROR: access_token not set correctly ****")
            failed = True
        elif solax_api.token_expiry is None:
            print(f"**** ERROR: token_expiry not set ****")
            failed = True
        else:
            # Check token expiry is approximately correct (within 5 seconds)
            expected_expiry = datetime.now(timezone.utc) + timedelta(seconds=2592000)
            time_diff = abs((solax_api.token_expiry - expected_expiry).total_seconds())
            if time_diff > 5:
                print(f"**** ERROR: token_expiry time difference too large: {time_diff} seconds ****")
                failed = True
            elif solax_api.error_count != 0:
                print(f"**** ERROR: error_count should be 0, got {solax_api.error_count} ****")
                failed = True
            else:
                print(f"✓ Successful authentication test passed")

    # Test 2: Invalid credentials (10402)
    print("Test 2: Invalid credentials (code 10402)")
    solax_api.error_count = 0
    solax_api.access_token = "old_token"
    solax_api.token_expiry = datetime.now(timezone.utc)

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10402, "message": "Invalid credentials"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.access_token is not None:
            print(f"**** ERROR: access_token should be None, got '{solax_api.access_token}' ****")
            failed = True
        elif solax_api.token_expiry is not None:
            print(f"**** ERROR: token_expiry should be None ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ Invalid credentials test passed")

    # Test 3: Other error codes
    print("Test 3: Other API error codes")
    solax_api.error_count = 0

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10001, "message": "Unknown error"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ Other error codes test passed")

    # Test 4: Network timeout
    print("Test 4: Network timeout")
    solax_api.error_count = 0

    mock_session = create_aiohttp_mock_session(exception=asyncio.TimeoutError("Connection timeout"))

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ Network timeout test passed")

    # Test 5: HTTP errors
    print("Test 5: HTTP 500 error")
    solax_api.error_count = 0

    mock_response = create_aiohttp_mock_response(status=500)
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ HTTP error test passed")

    # Test 6: JSON decode errors
    print("Test 6: JSON decode error")
    solax_api.error_count = 0

    mock_response = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("Invalid JSON", "", 0))
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ JSON decode error test passed")

    # Test 7: Missing access_token
    print("Test 7: Missing access_token in response")
    solax_api.error_count = 0

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "result": {}})  # Empty result
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token is not None:
            print(f"**** ERROR: Expected None, got '{token}' ****")
            failed = True
        elif solax_api.error_count != 1:
            print(f"**** ERROR: error_count should be 1, got {solax_api.error_count} ****")
            failed = True
        else:
            print(f"✓ Missing access_token test passed")

    # Test 8: Default expires_in
    print("Test 8: Default expires_in fallback")
    solax_api.error_count = 0
    solax_api.access_token = None
    solax_api.token_expiry = None

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 0,
            "result": {
                "access_token": "test_token_default"
                # No expires_in field
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        token = await solax_api.get_access_token()

        if token != "test_token_default":
            print(f"**** ERROR: Expected token 'test_token_default', got '{token}' ****")
            failed = True
        elif solax_api.token_expiry is None:
            print(f"**** ERROR: token_expiry not set ****")
            failed = True
        else:
            # Check default expiry is approximately 30 days (2591999 seconds)
            expected_expiry = datetime.now(timezone.utc) + timedelta(seconds=2591999)
            time_diff = abs((solax_api.token_expiry - expected_expiry).total_seconds())
            if time_diff > 5:
                print(f"**** ERROR: token_expiry time difference too large for default: {time_diff} seconds ****")
                failed = True
            else:
                print(f"✓ Default expires_in test passed")

    if not failed:
        print("✓ Authentication tests passed")

    return failed


async def test_request_wrapper_main(my_predbat):
    """
    Test request_wrapper retry logic
    Covers: retry with exponential backoff, ClientError, TimeoutError,
    max retries (SOLAX_RETRIES), unexpected exceptions, successful retry after failures
    """
    print("=" * 60)
    print("Testing request_wrapper()")
    print("=" * 60)

    failed = False
    import aiohttp

    # Test 1: Successful call on first attempt
    print("\n--- Test 1: Successful call on first attempt ---")
    solax_api = MockSolaxAPI()
    call_count = 0

    async def successful_func():
        nonlocal call_count
        call_count += 1
        return {"success": True}

    result = await solax_api.request_wrapper(successful_func)
    if result != {"success": True}:
        print(f"**** ERROR: Expected success result, got {result} ****")
        failed = True
    elif call_count != 1:
        print(f"**** ERROR: Expected 1 call, got {call_count} ****")
        failed = True
    else:
        print(f"✓ Successful call test passed")

    # Test 2: ClientError with retry and eventual success
    print("\n--- Test 2: ClientError with retry and eventual success ---")
    solax_api = MockSolaxAPI()
    call_count = 0

    async def retry_then_succeed():
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise aiohttp.ClientError("Temporary network error")
        return {"success": True}

    result = await solax_api.request_wrapper(retry_then_succeed)
    if result != {"success": True}:
        print(f"**** ERROR: Expected success result after retry, got {result} ****")
        failed = True
    elif call_count != 2:
        print(f"**** ERROR: Expected 2 calls (1 failure + 1 success), got {call_count} ****")
        failed = True
    else:
        print(f"✓ ClientError retry test passed")

    # Test 3: TimeoutError with retry and eventual success
    print("\n--- Test 3: TimeoutError with retry and eventual success ---")
    solax_api = MockSolaxAPI()
    call_count = 0

    async def timeout_then_succeed():
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise asyncio.TimeoutError("Request timeout")
        return {"success": True}

    result = await solax_api.request_wrapper(timeout_then_succeed)
    if result != {"success": True}:
        print(f"**** ERROR: Expected success result after timeout retry, got {result} ****")
        failed = True
    elif call_count != 2:
        print(f"**** ERROR: Expected 2 calls (1 timeout + 1 success), got {call_count} ****")
        failed = True
    else:
        print(f"✓ TimeoutError retry test passed")

    # Test 4: Max retries exceeded (SOLAX_RETRIES)
    print("\n--- Test 4: Max retries exceeded ---")
    from solax import SOLAX_RETRIES
    from unittest.mock import patch

    solax_api = MockSolaxAPI()
    call_count = 0
    initial_error_count = solax_api.error_count

    async def always_fail():
        nonlocal call_count
        call_count += 1
        raise aiohttp.ClientError("Permanent network error")

    # Mock asyncio.sleep to speed up the test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await solax_api.request_wrapper(always_fail)

    if result is not None:
        print(f"**** ERROR: Expected None after max retries, got {result} ****")
        failed = True
    elif call_count != SOLAX_RETRIES:
        print(f"**** ERROR: Expected {SOLAX_RETRIES} calls, got {call_count} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ Max retries test passed (SOLAX_RETRIES={SOLAX_RETRIES})")

    # Test 5: Unexpected exception breaks retry loop
    print("\n--- Test 5: Unexpected exception breaks retry loop ---")
    solax_api = MockSolaxAPI()
    call_count = 0
    initial_error_count = solax_api.error_count

    async def unexpected_error():
        nonlocal call_count
        call_count += 1
        raise ValueError("Unexpected error")

    result = await solax_api.request_wrapper(unexpected_error)
    if result is not None:
        print(f"**** ERROR: Expected None after unexpected exception, got {result} ****")
        failed = True
    elif call_count != 1:
        print(f"**** ERROR: Expected 1 call (no retry on unexpected exception), got {call_count} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ Unexpected exception test passed")

    # Test 6: Verify exponential backoff (retry * 0.5)
    # Note: We mock asyncio.sleep to speed up the test
    print("\n--- Test 6: Multiple retries with exponential backoff pattern ---")
    solax_api = MockSolaxAPI()
    call_count = 0

    async def fail_twice_then_succeed():
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise aiohttp.ClientError("Temporary error")
        return {"success": True}

    # Mock asyncio.sleep to speed up the test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await solax_api.request_wrapper(fail_twice_then_succeed)

    if result != {"success": True}:
        print(f"**** ERROR: Expected success after multiple retries, got {result} ****")
        failed = True
    elif call_count != 3:
        print(f"**** ERROR: Expected 3 calls (2 failures + 1 success), got {call_count} ****")
        failed = True
    else:
        print(f"✓ Multiple retry test passed (exponential backoff pattern verified)")

    if not failed:
        print("✓ request_wrapper tests passed")

    return failed


async def test_token_refresh_retry_main(my_predbat):
    """
    Regression test: if the server rejects the current token mid-request (e.g. it was revoked
    server-side even though our local token_expiry says it's still valid), request_get() must
    refresh the token and retry the SAME logical request immediately, rather than dropping this
    poll's fetch and only recovering on the next poll cycle.
    """
    print("=" * 60)
    print("Testing token refresh retry on auth error")
    print("=" * 60)

    failed = False
    from unittest.mock import MagicMock

    solax_api = MockSolaxAPI()
    # Locally the token looks valid (not expired) but the server will reject it.
    solax_api.access_token = "stale_but_locally_unexpired_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    auth_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "result": {"access_token": "brand_new_token", "expires_in": 2592000}})
    get_fail_response = create_aiohttp_mock_response(status=200, json_data={"code": 10402, "message": "Request access_token authentication failed"})
    get_success_response = create_aiohttp_mock_response(status=200, json_data={"code": 10000, "result": {"plantId": "123"}})

    get_responses = [get_fail_response, get_success_response]

    def get_side_effect(*args, **kwargs):
        response = get_responses.pop(0)
        context = MagicMock()

        async def aenter(*a):
            return response

        async def aexit(*a):
            return None

        context.__aenter__ = aenter
        context.__aexit__ = aexit
        return context

    def post_side_effect(*args, **kwargs):
        context = MagicMock()

        async def aenter(*a):
            return auth_response

        async def aexit(*a):
            return None

        context.__aenter__ = aenter
        context.__aexit__ = aexit
        return context

    mock_session = MagicMock()
    mock_session.get = MagicMock(side_effect=get_side_effect)
    mock_session.post = MagicMock(side_effect=post_side_effect)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        return None

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class, patch("asyncio.sleep", new_callable=AsyncMock):
        mock_session_class.return_value = mock_session
        result = await solax_api.request_get("/openapi/v2/plant/realtime_data", params={"plantId": "123"})

    if result != {"code": 10000, "result": {"plantId": "123"}}:
        print(f"**** ERROR: Expected the retried request to succeed, got {result} ****")
        failed = True
    elif mock_session.get.call_count != 2:
        print(f"**** ERROR: Expected 2 GET attempts (1 failed + 1 retried), got {mock_session.get.call_count} ****")
        failed = True
    elif mock_session.post.call_count != 1:
        print(f"**** ERROR: Expected exactly 1 token refresh, got {mock_session.post.call_count} ****")
        failed = True
    elif solax_api.access_token != "brand_new_token":
        print(f"**** ERROR: Expected access_token to be refreshed, got {solax_api.access_token} ****")
        failed = True
    else:
        print(f"✓ Auth error triggers immediate refresh-and-retry within the same call")

    if not failed:
        print("✓ token refresh retry test passed")

    return failed


async def test_request_get_impl_get(my_predbat):
    """
    Test _request_get_impl() GET requests
    Covers: successful GET with valid token, token expiry/refresh logic,
    HTTP errors (401, 404, 500), query parameter handling, response validation
    """
    print("=" * 60)
    print("Testing _request_get_impl() GET requests")
    print("=" * 60)

    failed = False
    from unittest.mock import patch, MagicMock
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Successful GET with valid token
    print("\n--- Test 1: Successful GET with valid token ---")
    solax_api = MockSolaxAPI()
    # Set valid token
    solax_api.access_token = "valid_token_123"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "data": {"result": "success"}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/path", params={"page": 1, "size": 10})

    if result != {"code": 0, "data": {"result": "success"}}:
        print(f"**** ERROR: Expected success response, got {result} ****")
        failed = True
    else:
        print(f"✓ Successful GET with valid token test passed")

    # Test 2: Token expired - should refresh
    print("\n--- Test 2: Token expired - should refresh ---")
    solax_api = MockSolaxAPI()
    # Set expired token
    solax_api.access_token = "expired_token"
    solax_api.token_expiry = datetime.now(timezone.utc) - timedelta(hours=1)

    # First call will be POST for auth, second will be GET
    # Note: auth response needs result.access_token format
    auth_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "result": {"access_token": "new_refreshed_token", "expires_in": 2592000}})
    get_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "data": {"refreshed": True}})

    mock_session = MagicMock()

    # Mock POST for auth
    auth_context = MagicMock()

    async def auth_aenter(*args, **kwargs):
        return auth_response

    async def auth_aexit(*args):
        pass

    auth_context.__aenter__ = auth_aenter
    auth_context.__aexit__ = auth_aexit
    mock_session.post = MagicMock(return_value=auth_context)

    # Mock GET for data
    get_context = MagicMock()

    async def get_aenter(*args, **kwargs):
        return get_response

    async def get_aexit(*args):
        pass

    get_context.__aenter__ = get_aenter
    get_context.__aexit__ = get_aexit
    mock_session.get = MagicMock(return_value=get_context)

    # Session context manager
    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/path")

    if result != {"code": 0, "data": {"refreshed": True}}:
        print(f"**** ERROR: Expected success after refresh, got {result} ****")
        failed = True
    else:
        print(f"✓ Token expired and refreshed test passed")

    # Test 3: HTTP 404 error
    print("\n--- Test 3: HTTP 404 error ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=404, json_data={})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/nonexistent/path")

    if result is not None:
        print(f"**** ERROR: Expected None for 404 error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ HTTP 404 error test passed")

    # Test 4: HTTP 500 error
    print("\n--- Test 4: HTTP 500 error ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=500, json_data={})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/error/path")

    if result is not None:
        print(f"**** ERROR: Expected None for 500 error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ HTTP 500 error test passed")

    # Test 5: Authentication error in response (code 10401)
    print("\n--- Test 5: Authentication error in response (code 10401) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "invalid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10401, "message": "Invalid token"})
    mock_session = create_aiohttp_mock_session(mock_response)

    from solax import SolaxAuthError

    raised = None
    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        try:
            await solax_api._request_get_impl("/test/path")
        except SolaxAuthError as e:
            raised = e

    if raised is None:
        print(f"**** ERROR: Expected SolaxAuthError to be raised for auth error ****")
        failed = True
    elif solax_api.access_token is not None or solax_api.token_expiry is not None:
        print(f"**** ERROR: Expected token to be cleared, but access_token={solax_api.access_token}, token_expiry={solax_api.token_expiry} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ Authentication error (10401) test passed")

    # Test 6: JSON decode error
    print("\n--- Test 6: JSON decode error ---")
    import json

    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("Invalid JSON", "doc", 0))
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/path")

    if result is not None:
        print(f"**** ERROR: Expected None for JSON decode error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ JSON decode error test passed")

    # Test 7: No token available and refresh fails
    print("\n--- Test 7: No token available and refresh fails ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = None
    solax_api.token_expiry = None

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10402, "message": "Invalid credentials"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/path")

    if result is not None:
        print(f"**** ERROR: Expected None when token refresh fails, got {result} ****")
        failed = True
    else:
        print(f"✓ Failed token refresh test passed")

    if not failed:
        print("✓ _request_get_impl GET tests passed")

    return failed


async def test_request_get_impl_post(my_predbat):
    """
    Test _request_get_impl() POST requests
    Covers: successful POST with body, Content-Type headers, POST-specific error handling, request_wrapper integration
    """
    print("=" * 60)
    print("Testing _request_get_impl() POST requests")
    print("=" * 60)

    failed = False
    from unittest.mock import patch
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Successful POST with JSON body
    print("\n--- Test 1: Successful POST with JSON body ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    post_data = {"setting": "reserve", "value": 20}
    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "message": "Success"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/update", post=True, json_data=post_data)

    if result != {"code": 0, "message": "Success"}:
        print(f"**** ERROR: Expected success response, got {result} ****")
        failed = True
    else:
        print(f"✓ Successful POST with JSON body test passed")

    # Test 2: POST with Content-Type header verification
    print("\n--- Test 2: POST with Content-Type header ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    # The headers are set automatically in _request_get_impl
    # We just verify POST works correctly
    post_data = {"command": "set_mode", "mode": "eco"}
    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "result": {"applied": True}})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/command", post=True, json_data=post_data)

    if result != {"code": 0, "result": {"applied": True}}:
        print(f"**** ERROR: Expected success response, got {result} ****")
        failed = True
    else:
        print(f"✓ POST with Content-Type header test passed")

    # Test 3: POST HTTP 400 error (bad request)
    print("\n--- Test 3: POST HTTP 400 error ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    post_data = {"invalid": "data"}
    mock_response = create_aiohttp_mock_response(status=400, json_data={"error": "Bad request"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/invalid", post=True, json_data=post_data)

    if result is not None:
        print(f"**** ERROR: Expected None for 400 error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ POST HTTP 400 error test passed")

    # Test 4: POST with authentication error in response
    print("\n--- Test 4: POST with authentication error (code 10400) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "invalid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    post_data = {"setting": "mode"}
    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10400, "message": "Token expired"})
    mock_session = create_aiohttp_mock_session(mock_response)

    from solax import SolaxAuthError

    raised = None
    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        try:
            await solax_api._request_get_impl("/test/command", post=True, json_data=post_data)
        except SolaxAuthError as e:
            raised = e

    if raised is None:
        print(f"**** ERROR: Expected SolaxAuthError to be raised for auth error ****")
        failed = True
    elif solax_api.access_token is not None or solax_api.token_expiry is not None:
        print(f"**** ERROR: Expected token to be cleared ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1 ****")
        failed = True
    else:
        print(f"✓ POST authentication error test passed")

    # Test 5: POST with JSON decode error
    print("\n--- Test 5: POST with JSON decode error ---")
    import json

    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    post_data = {"command": "test"}
    mock_response = create_aiohttp_mock_response(status=200, json_exception=json.JSONDecodeError("Invalid JSON", "doc", 0))
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/command", post=True, json_data=post_data)

    if result is not None:
        print(f"**** ERROR: Expected None for JSON decode error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1 ****")
        failed = True
    else:
        print(f"✓ POST JSON decode error test passed")

    # Test 6: POST with empty body
    print("\n--- Test 6: POST with empty body ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 0, "message": "OK"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api._request_get_impl("/test/ping", post=True, json_data={})

    if result != {"code": 0, "message": "OK"}:
        print(f"**** ERROR: Expected success response, got {result} ****")
        failed = True
    else:
        print(f"✓ POST with empty body test passed")

    if not failed:
        print("✓ _request_get_impl POST tests passed")

    return failed


async def test_fetch_paginated_data(my_predbat):
    """
    Test fetch_paginated_data() pagination
    Covers: multi-page scenarios, empty result handling, API error handling during pagination, page count tracking
    """
    print("=" * 60)
    print("Testing fetch_paginated_data() pagination")
    print("=" * 60)

    failed = False
    from unittest.mock import patch, MagicMock
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Single page with records
    print("\n--- Test 1: Single page with records ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"id": 1, "name": "Device 1"}, {"id": 2, "name": "Device 2"}],
                "pages": 1,
                "current": 1,
                "total": 2,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "12345"}, page_size=100)

    if result is None:
        print(f"**** ERROR: Expected records, got None ****")
        failed = True
    elif len(result) != 2:
        print(f"**** ERROR: Expected 2 records, got {len(result)} ****")
        failed = True
    elif result[0]["id"] != 1 or result[1]["id"] != 2:
        print(f"**** ERROR: Record data mismatch ****")
        failed = True
    else:
        print(f"✓ Single page with records test passed")

    # Test 2: Multiple pages (3 pages)
    print("\n--- Test 2: Multiple pages (3 pages) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    # Mock responses for 3 pages
    page1_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"id": 1}, {"id": 2}],
                "pages": 3,
                "current": 1,
                "total": 5,
            },
        },
    )
    page2_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"id": 3}, {"id": 4}],
                "pages": 3,
                "current": 2,
                "total": 5,
            },
        },
    )
    page3_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"id": 5}],
                "pages": 3,
                "current": 3,
                "total": 5,
            },
        },
    )

    # Create mock session that returns different responses for each call
    mock_session = MagicMock()
    call_count = 0
    responses = [page1_response, page2_response, page3_response]

    def get_context(*args, **kwargs):
        nonlocal call_count
        response = responses[call_count]
        call_count += 1

        context = MagicMock()

        async def get_aenter(*args, **kwargs):
            return response

        async def get_aexit(*args):
            pass

        context.__aenter__ = get_aenter
        context.__aexit__ = get_aexit
        return context

    mock_session.get = MagicMock(side_effect=get_context)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "12345"}, page_size=2)

    if result is None:
        print(f"**** ERROR: Expected records from 3 pages, got None ****")
        failed = True
    elif len(result) != 5:
        print(f"**** ERROR: Expected 5 total records across 3 pages, got {len(result)} ****")
        failed = True
    elif [r["id"] for r in result] != [1, 2, 3, 4, 5]:
        print(f"**** ERROR: Records not collected correctly across pages ****")
        failed = True
    else:
        print(f"✓ Multiple pages (3 pages) test passed")

    # Test 3: Empty result (no records)
    print("\n--- Test 3: Empty result (no records) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [],
                "pages": 1,
                "current": 1,
                "total": 0,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "99999"}, page_size=100)

    if result is None:
        print(f"**** ERROR: Expected empty list, got None ****")
        failed = True
    elif len(result) != 0:
        print(f"**** ERROR: Expected 0 records, got {len(result)} ****")
        failed = True
    else:
        print(f"✓ Empty result test passed")

    # Test 4: API error on first page
    print("\n--- Test 4: API error on first page ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10001, "message": "API error"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "12345"}, page_size=100)

    if result is not None:
        print(f"**** ERROR: Expected None for API error, got {result} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ API error on first page test passed")

    # Test 5: Network failure on second page
    print("\n--- Test 5: Network failure on second page ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    # First page succeeds, second page returns None (network failure)
    page1_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"id": 1}],
                "pages": 2,
                "current": 1,
                "total": 2,
            },
        },
    )
    page2_response = create_aiohttp_mock_response(status=500, json_data={})

    mock_session = MagicMock()
    call_count = 0
    responses = [page1_response, page2_response]

    def get_context(*args, **kwargs):
        nonlocal call_count
        response = responses[call_count]
        call_count += 1

        context = MagicMock()

        async def get_aenter(*args, **kwargs):
            return response

        async def get_aexit(*args):
            pass

        context.__aenter__ = get_aenter
        context.__aexit__ = get_aexit
        return context

    mock_session.get = MagicMock(side_effect=get_context)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "12345"}, page_size=1)

    if result is not None:
        print(f"**** ERROR: Expected None when second page fails, got {result} ****")
        failed = True
    else:
        print(f"✓ Network failure on second page test passed")

    # Test 6: Missing result field in response
    print("\n--- Test 6: Missing result field in response ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000
            # Missing "result" field
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.fetch_paginated_data("/api/devices", {"plantId": "12345"}, page_size=100)

    if result is None:
        print(f"**** ERROR: Expected empty list for missing result field, got None ****")
        failed = True
    elif len(result) != 0:
        print(f"**** ERROR: Expected 0 records for missing result field, got {len(result)} ****")
        failed = True
    else:
        print(f"✓ Missing result field test passed")

    if not failed:
        print("✓ fetch_paginated_data tests passed")

    return failed


async def test_fetch_single_result(my_predbat):
    """
    Test fetch_single_result() wrapper
    Covers: single item extraction, empty result handling, error propagation, GET and POST methods
    """
    print("=" * 60)
    print("Testing fetch_single_result() wrapper")
    print("=" * 60)

    failed = False
    from unittest.mock import patch
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Successful GET request with result
    print("\n--- Test 1: Successful GET request with result ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {"plantId": "12345", "plantName": "Test Plant", "pvCapacity": 10.5},
            "requestId": "req-123-456",
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/plant/info", params={"plantId": "12345"})

    if result is None:
        print(f"**** ERROR: Expected result, got None ****")
        failed = True
    elif result.get("plantId") != "12345":
        print(f"**** ERROR: Result data mismatch ****")
        failed = True
    elif request_id != "req-123-456":
        print(f"**** ERROR: Expected requestId 'req-123-456', got {request_id} ****")
        failed = True
    else:
        print(f"✓ Successful GET request test passed")

    # Test 2: Successful POST request with result
    print("\n--- Test 2: Successful POST request with result ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    post_data = {"plantId": "12345", "setting": "reserve", "value": 20}
    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {"success": True, "updated": True},
            "requestId": "req-789",
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/plant/update", post=True, json_data=post_data)

    if result is None:
        print(f"**** ERROR: Expected result, got None ****")
        failed = True
    elif result.get("success") is not True:
        print(f"**** ERROR: Result data mismatch ****")
        failed = True
    elif request_id != "req-789":
        print(f"**** ERROR: Expected requestId 'req-789', got {request_id} ****")
        failed = True
    else:
        print(f"✓ Successful POST request test passed")

    # Test 3: Empty result field
    print("\n--- Test 3: Empty result field ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "requestId": "req-empty",
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/test", params={"id": "123"})

    if result is None:
        print(f"**** ERROR: Expected empty dict, got None ****")
        failed = True
    elif result != {}:
        print(f"**** ERROR: Expected empty dict, got {result} ****")
        failed = True
    elif request_id != "req-empty":
        print(f"**** ERROR: Expected requestId 'req-empty', got {request_id} ****")
        failed = True
    else:
        print(f"✓ Empty result field test passed")

    # Test 4: API error code
    print("\n--- Test 4: API error code (10001) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    initial_error_count = solax_api.error_count

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10001, "message": "Operation failed"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/test", params={"id": "999"})

    if result is not None:
        print(f"**** ERROR: Expected None for error response, got {result} ****")
        failed = True
    elif request_id is not None:
        print(f"**** ERROR: Expected None requestId for error, got {request_id} ****")
        failed = True
    elif solax_api.error_count != initial_error_count + 1:
        print(f"**** ERROR: Expected error_count to increment by 1, got {solax_api.error_count - initial_error_count} ****")
        failed = True
    else:
        print(f"✓ API error code test passed")

    # Test 5: Network failure (response is None)
    print("\n--- Test 5: Network failure (response is None) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(status=500, json_data={})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/test", params={"id": "123"})

    if result is not None:
        print(f"**** ERROR: Expected None for network failure, got {result} ****")
        failed = True
    elif request_id is not None:
        print(f"**** ERROR: Expected None requestId for network failure, got {request_id} ****")
        failed = True
    else:
        print(f"✓ Network failure test passed")

    # Test 6: Missing requestId field
    print("\n--- Test 6: Missing requestId field ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {"data": "test"},
            # Missing requestId
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result, request_id = await solax_api.fetch_single_result("/api/test", params={"id": "123"})

    if result is None:
        print(f"**** ERROR: Expected result, got None ****")
        failed = True
    elif result.get("data") != "test":
        print(f"**** ERROR: Result data mismatch ****")
        failed = True
    elif request_id != "":
        print(f"**** ERROR: Expected empty string for missing requestId, got {request_id} ****")
        failed = True
    else:
        print(f"✓ Missing requestId field test passed")

    if not failed:
        print("✓ fetch_single_result tests passed")

    return failed


async def test_query_plant_info(my_predbat):
    """
    Test query_plant_info() endpoint
    Covers: successful plant queries, plant ID filtering, pagination handling, error responses
    """
    print("=" * 60)
    print("Testing query_plant_info() endpoint")
    print("=" * 60)

    failed = False
    from unittest.mock import patch, MagicMock
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Successful query with multiple plants (no filter)
    print("\n--- Test 1: Successful query with multiple plants (no filter) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    solax_api.plant_id = None  # No filter

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [
                    {"plantId": "plant1", "plantName": "Plant 1", "pvCapacity": 10.5, "batteryCapacity": 15.0},
                    {"plantId": "plant2", "plantName": "Plant 2", "pvCapacity": 8.0, "batteryCapacity": 12.0},
                ],
                "pages": 1,
                "current": 1,
                "total": 2,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_plant_info()

    if result is None:
        print(f"**** ERROR: Expected plant list, got None ****")
        failed = True
    elif len(result) != 2:
        print(f"**** ERROR: Expected 2 plants, got {len(result)} ****")
        failed = True
    elif solax_api.plant_info != result:
        print(f"**** ERROR: plant_info not updated correctly ****")
        failed = True
    else:
        print(f"✓ Successful query with multiple plants test passed")

    # Test 2: Query with plant ID filter
    print("\n--- Test 2: Query with plant ID filter ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    solax_api.plant_id = "specific_plant_123"

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"plantId": "specific_plant_123", "plantName": "My Plant", "pvCapacity": 12.0, "batteryCapacity": 20.0}],
                "pages": 1,
                "current": 1,
                "total": 1,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_plant_info()

    if result is None:
        print(f"**** ERROR: Expected filtered plant, got None ****")
        failed = True
    elif len(result) != 1:
        print(f"**** ERROR: Expected 1 plant, got {len(result)} ****")
        failed = True
    elif result[0]["plantId"] != "specific_plant_123":
        print(f"**** ERROR: Wrong plant returned ****")
        failed = True
    else:
        print(f"✓ Query with plant ID filter test passed")

    # Test 3: Empty result (no plants found)
    print("\n--- Test 3: Empty result (no plants found) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    solax_api.plant_id = None

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [],
                "pages": 1,
                "current": 1,
                "total": 0,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_plant_info()

    if result is None:
        print(f"**** ERROR: Expected empty list, got None ****")
        failed = True
    elif len(result) != 0:
        print(f"**** ERROR: Expected 0 plants, got {len(result)} ****")
        failed = True
    elif solax_api.plant_info != []:
        print(f"**** ERROR: plant_info should be empty list ****")
        failed = True
    else:
        print(f"✓ Empty result test passed")

    # Test 4: API error during query
    print("\n--- Test 4: API error during query (code 10001) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    solax_api.plant_id = None
    solax_api.plant_info = [{"plantId": "old_data"}]  # Pre-existing data

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10001, "message": "Query failed"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_plant_info()

    if result is not None:
        print(f"**** ERROR: Expected None for API error, got {result} ****")
        failed = True
    elif solax_api.plant_info != [{"plantId": "old_data"}]:
        print(f"**** ERROR: plant_info should not be updated on error ****")
        failed = True
    else:
        print(f"✓ API error during query test passed")

    # Test 5: Multi-page plant results
    print("\n--- Test 5: Multi-page plant results ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    solax_api.plant_id = None

    # Mock two pages of results
    page1_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"plantId": "plant1"}, {"plantId": "plant2"}],
                "pages": 2,
                "current": 1,
                "total": 3,
            },
        },
    )
    page2_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"plantId": "plant3"}],
                "pages": 2,
                "current": 2,
                "total": 3,
            },
        },
    )

    mock_session = MagicMock()
    call_count = 0
    responses = [page1_response, page2_response]

    def get_context(*args, **kwargs):
        nonlocal call_count
        response = responses[call_count]
        call_count += 1

        context = MagicMock()

        async def get_aenter(*args, **kwargs):
            return response

        async def get_aexit(*args):
            pass

        context.__aenter__ = get_aenter
        context.__aexit__ = get_aexit
        return context

    mock_session.get = MagicMock(side_effect=get_context)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_plant_info()

    if result is None:
        print(f"**** ERROR: Expected plant list from 2 pages, got None ****")
        failed = True
    elif len(result) != 3:
        print(f"**** ERROR: Expected 3 plants across 2 pages, got {len(result)} ****")
        failed = True
    elif [p["plantId"] for p in result] != ["plant1", "plant2", "plant3"]:
        print(f"**** ERROR: Plants not collected correctly across pages ****")
        failed = True
    else:
        print(f"✓ Multi-page plant results test passed")

    if not failed:
        print("✓ query_plant_info tests passed")

    return failed


async def test_query_device_info(my_predbat):
    """
    Test query_device_info() endpoint
    Covers: device queries, device type filtering, serial number filtering, plant association,
            storing in device_info/plant_inverters/plant_batteries dicts
    """
    print("=" * 60)
    print("Testing query_device_info() endpoint")
    print("=" * 60)

    failed = False
    from unittest.mock import patch, MagicMock
    from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session

    # Test 1: Query inverter devices (device_type=1)
    print("\n--- Test 1: Query inverter devices (device_type=1) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [
                    {
                        "deviceModel": 14,
                        "deviceSn": "H1231231932123",
                        "plantId": "plant1",
                        "ratedPower": 10.0,
                        "onlineStatus": 1,
                    },
                    {
                        "deviceModel": 15,
                        "deviceSn": "H9876543210987",
                        "plantId": "plant1",
                        "ratedPower": 8.5,
                        "onlineStatus": 1,
                    },
                ],
                "pages": 1,
                "current": 1,
                "total": 2,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="plant1", device_type=1)

    if result is None or len(result) != 2:
        print(f"**** ERROR: Expected 2 inverters, got {result} ****")
        failed = True
    elif "H1231231932123" not in solax_api.device_info:
        print(f"**** ERROR: Device H1231231932123 not stored in device_info ****")
        failed = True
    elif "plant1" not in solax_api.plant_inverters or len(solax_api.plant_inverters["plant1"]) != 2:
        print(f"**** ERROR: Inverters not stored in plant_inverters correctly ****")
        failed = True
    elif solax_api.device_info["H1231231932123"].get("deviceType") != 1:
        print(f"**** ERROR: deviceType not set correctly ****")
        failed = True
    else:
        print(f"✓ Inverter devices query test passed")

    # Test 2: Query battery devices (device_type=2)
    print("\n--- Test 2: Query battery devices (device_type=2) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [
                    {
                        "deviceModel": 1,
                        "deviceSn": "TP123456123123",
                        "plantId": "plant2",
                        "ratedCapacity": 15.0,
                        "onlineStatus": 1,
                    }
                ],
                "pages": 1,
                "current": 1,
                "total": 1,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="plant2", device_type=2)

    if result is None or len(result) != 1:
        print(f"**** ERROR: Expected 1 battery, got {result} ****")
        failed = True
    elif "TP123456123123" not in solax_api.device_info:
        print(f"**** ERROR: Battery not stored in device_info ****")
        failed = True
    elif "plant2" not in solax_api.plant_batteries or len(solax_api.plant_batteries["plant2"]) != 1:
        print(f"**** ERROR: Battery not stored in plant_batteries correctly ****")
        failed = True
    elif solax_api.device_info["TP123456123123"].get("deviceType") != 2:
        print(f"**** ERROR: Battery deviceType not set correctly ****")
        failed = True
    else:
        print(f"✓ Battery devices query test passed")

    # Test 3: Query with device serial number filter
    print("\n--- Test 3: Query with device serial number filter ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [
                    {
                        "deviceModel": 14,
                        "deviceSn": "SPECIFIC_SN_123",
                        "plantId": "plant3",
                        "ratedPower": 12.0,
                        "onlineStatus": 1,
                    }
                ],
                "pages": 1,
                "current": 1,
                "total": 1,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="plant3", device_type=1, device_sn="SPECIFIC_SN_123")

    if result is None or len(result) != 1:
        print(f"**** ERROR: Expected 1 device with specific SN, got {result} ****")
        failed = True
    elif result[0]["deviceSn"] != "SPECIFIC_SN_123":
        print(f"**** ERROR: Wrong device returned ****")
        failed = True
    else:
        print(f"✓ Device serial number filter test passed")

    # Test 4: Empty result (no devices found)
    print("\n--- Test 4: Empty result (no devices found) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [],
                "pages": 1,
                "current": 1,
                "total": 0,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="empty_plant", device_type=1)

    if result is None:
        print(f"**** ERROR: Expected empty list, got None ****")
        failed = True
    elif len(result) != 0:
        print(f"**** ERROR: Expected 0 devices, got {len(result)} ****")
        failed = True
    else:
        print(f"✓ Empty result test passed")

    # Test 5: API error during query
    print("\n--- Test 5: API error during query (code 10001) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(status=200, json_data={"code": 10001, "message": "Query failed"})
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="error_plant", device_type=1)

    if result is not None:
        print(f"**** ERROR: Expected None for API error, got {result} ****")
        failed = True
    else:
        print(f"✓ API error during query test passed")

    # Test 6: Multiple device types in same plant
    print("\n--- Test 6: Multiple device types in same plant ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    # First query inverters
    inverter_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"deviceSn": "INV001", "plantId": "plant_mixed", "deviceModel": 14}],
                "pages": 1,
                "current": 1,
                "total": 1,
            },
        },
    )
    # Then query batteries
    battery_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [{"deviceSn": "BAT001", "plantId": "plant_mixed", "deviceModel": 1, "ratedCapacity": 10.0}],
                "pages": 1,
                "current": 1,
                "total": 1,
            },
        },
    )

    mock_session = MagicMock()
    call_count = 0
    responses = [inverter_response, battery_response]

    def get_context(*args, **kwargs):
        nonlocal call_count
        response = responses[call_count]
        call_count += 1

        context = MagicMock()

        async def get_aenter(*args, **kwargs):
            return response

        async def get_aexit(*args):
            pass

        context.__aenter__ = get_aenter
        context.__aexit__ = get_aexit
        return context

    mock_session.get = MagicMock(side_effect=get_context)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        # Query inverters
        await solax_api.query_device_info(plant_id="plant_mixed", device_type=1)
        # Reset session for second call
        call_count = 0
        responses = [battery_response]
        # Query batteries
        await solax_api.query_device_info(plant_id="plant_mixed", device_type=2)

    if "INV001" not in solax_api.device_info or "BAT001" not in solax_api.device_info:
        print(f"**** ERROR: Both devices not stored in device_info ****")
        failed = True
    elif "plant_mixed" not in solax_api.plant_inverters or "INV001" not in solax_api.plant_inverters["plant_mixed"]:
        print(f"**** ERROR: Inverter not in plant_inverters ****")
        failed = True
    elif "plant_mixed" not in solax_api.plant_batteries or "BAT001" not in solax_api.plant_batteries["plant_mixed"]:
        print(f"**** ERROR: Battery not in plant_batteries ****")
        failed = True
    else:
        print(f"✓ Multiple device types in same plant test passed")

    # Test 7: Device without serial number (edge case)
    print("\n--- Test 7: Device without serial number (edge case) ---")
    solax_api = MockSolaxAPI()
    solax_api.access_token = "valid_token"
    solax_api.token_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_response = create_aiohttp_mock_response(
        status=200,
        json_data={
            "code": 10000,
            "result": {
                "records": [
                    {"deviceModel": 14, "plantId": "plant4", "ratedPower": 10.0},  # No deviceSn
                    {"deviceModel": 15, "deviceSn": "HAS_SN_123", "plantId": "plant4", "ratedPower": 8.0},  # Has deviceSn
                ],
                "pages": 1,
                "current": 1,
                "total": 2,
            },
        },
    )
    mock_session = create_aiohttp_mock_session(mock_response)

    with patch("solax.aiohttp.ClientSession") as mock_session_class:
        mock_session_class.return_value = mock_session
        result = await solax_api.query_device_info(plant_id="plant4", device_type=1)

    if result is None or len(result) != 2:
        print(f"**** ERROR: Expected 2 devices returned, got {result} ****")
        failed = True
    elif len(solax_api.device_info) != 1:
        print(f"**** ERROR: Expected only 1 device with SN stored, got {len(solax_api.device_info)} ****")
        failed = True
    elif "HAS_SN_123" not in solax_api.device_info:
        print(f"**** ERROR: Device with SN should be stored ****")
        failed = True
    else:
        print(f"✓ Device without serial number test passed")

    if not failed:
        print("✓ query_device_info tests passed")

    return failed


async def test_query_plant_realtime_data_main():
    """
    Test query_plant_realtime_data() function
    """
    failed = False
    print("\n=== Testing query_plant_realtime_data ===")

    # Test 1: Successful fetch with valid data
    print("Test 1: Successful fetch with valid real-time data")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    mock_realtime_data = {
        "plantLocalTime": "2025-12-28 18:38:24",
        "plantId": "1618699116555534337",
        "dailyYield": 12.5,
        "totalYield": 31927.82,
        "dailyCharged": 8.3,
        "totalCharged": 7498.5,
        "dailyDischarged": 6.1,
        "totalDischarged": 6504.7,
        "dailyImported": 2.4,
        "totalImported": 17567.67,
        "dailyExported": 1.2,
        "totalExported": 15014.4,
        "dailyEarnings": 3.45,
        "totalEarnings": 2797.23,
    }

    # Mock fetch_single_result to return success
    async def mock_fetch_success(path, params=None, post=False, json_data=None):
        return mock_realtime_data.copy(), "req_12345"

    api.fetch_single_result = mock_fetch_success

    result = await api.query_plant_realtime_data("1618699116555534337")

    if result is None:
        print(f"**** ERROR: Expected successful result, got None ****")
        failed = True
    elif result != mock_realtime_data:
        print(f"**** ERROR: Result mismatch. Expected {mock_realtime_data}, got {result} ****")
        failed = True
    elif "1618699116555534337" not in api.realtime_data:
        print(f"**** ERROR: Data not stored in realtime_data dict ****")
        failed = True
    elif api.realtime_data["1618699116555534337"] != mock_realtime_data:
        print(f"**** ERROR: Stored data mismatch ****")
        failed = True
    else:
        print(f"✓ Successful fetch test passed")

    # Test 2: API error response (non-10000 code)
    print("Test 2: API error response")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    # Mock fetch_single_result to return None (API error)
    async def mock_fetch_error(path, params=None, post=False, json_data=None):
        return None, None

    api2.fetch_single_result = mock_fetch_error

    result2 = await api2.query_plant_realtime_data("1618699116555534337")

    if result2 is not None:
        print(f"**** ERROR: Expected None on API error, got {result2} ****")
        failed = True
    elif "1618699116555534337" in api2.realtime_data:
        print(f"**** ERROR: Data should not be stored on error ****")
        failed = True
    else:
        print(f"✓ API error test passed")

    # Test 3: Multiple plants with different data
    print("Test 3: Multiple plants with different data")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    mock_data_plant1 = {
        "plantId": "plant_001",
        "dailyYield": 10.0,
        "totalYield": 5000.0,
    }

    mock_data_plant2 = {
        "plantId": "plant_002",
        "dailyYield": 20.0,
        "totalYield": 8000.0,
    }

    call_count = [0]

    async def mock_fetch_multiple(path, params=None, post=False, json_data=None):
        call_count[0] += 1
        if call_count[0] == 1:
            return mock_data_plant1.copy(), "req_001"
        else:
            return mock_data_plant2.copy(), "req_002"

    api3.fetch_single_result = mock_fetch_multiple

    await api3.query_plant_realtime_data("plant_001")
    result2 = await api3.query_plant_realtime_data("plant_002")

    if "plant_001" not in api3.realtime_data or "plant_002" not in api3.realtime_data:
        print(f"**** ERROR: Both plants should be stored ****")
        failed = True
    elif api3.realtime_data["plant_001"]["dailyYield"] != 10.0:
        print(f"**** ERROR: Plant 1 data mismatch ****")
        failed = True
    elif api3.realtime_data["plant_002"]["dailyYield"] != 20.0:
        print(f"**** ERROR: Plant 2 data mismatch ****")
        failed = True
    else:
        print(f"✓ Multiple plants test passed")

    # Test 4: Custom business_type parameter
    print("Test 4: Custom business_type parameter")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    captured_params = []

    async def mock_fetch_capture_params(path, params=None, post=False, json_data=None):
        captured_params.append(params)
        return {"plantId": "test_plant"}, "req_123"

    api4.fetch_single_result = mock_fetch_capture_params

    # Test with default business_type
    await api4.query_plant_realtime_data("test_plant")

    if len(captured_params) != 1:
        print(f"**** ERROR: Expected 1 call, got {len(captured_params)} ****")
        failed = True
    elif captured_params[0].get("businessType") != 1:  # BUSINESS_TYPE_RESIDENTIAL
        print(f"**** ERROR: Expected business_type 1, got {captured_params[0].get('businessType')} ****")
        failed = True
    else:
        print(f"✓ Default business_type test passed")

    # Test with custom business_type
    captured_params.clear()
    await api4.query_plant_realtime_data("test_plant", business_type=4)

    if len(captured_params) != 1:
        print(f"**** ERROR: Expected 1 call, got {len(captured_params)} ****")
        failed = True
    elif captured_params[0].get("businessType") != 4:
        print(f"**** ERROR: Expected business_type 4, got {captured_params[0].get('businessType')} ****")
        failed = True
    else:
        print(f"✓ Custom business_type test passed")

    # Test 5: Empty result (valid API response but no data)
    print("Test 5: Empty result dictionary")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_empty(path, params=None, post=False, json_data=None):
        return {}, "req_empty"

    api5.fetch_single_result = mock_fetch_empty

    result5 = await api5.query_plant_realtime_data("empty_plant")

    if result5 != {}:
        print(f"**** ERROR: Expected empty dict, got {result5} ****")
        failed = True
    elif "empty_plant" not in api5.realtime_data:
        print(f"**** ERROR: Empty result should still be stored ****")
        failed = True
    else:
        print(f"✓ Empty result test passed")

    # Test 6: Overwrite existing data with new fetch
    print("Test 6: Overwrite existing data with new fetch")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    old_data = {"plantId": "plant_x", "dailyYield": 5.0}
    new_data = {"plantId": "plant_x", "dailyYield": 10.0}

    call_num = [0]

    async def mock_fetch_overwrite(path, params=None, post=False, json_data=None):
        call_num[0] += 1
        if call_num[0] == 1:
            return old_data.copy(), "req_old"
        else:
            return new_data.copy(), "req_new"

    api6.fetch_single_result = mock_fetch_overwrite

    # First fetch
    await api6.query_plant_realtime_data("plant_x")

    if api6.realtime_data["plant_x"]["dailyYield"] != 5.0:
        print(f"**** ERROR: First fetch data incorrect ****")
        failed = True

    # Second fetch (overwrite)
    await api6.query_plant_realtime_data("plant_x")

    if api6.realtime_data["plant_x"]["dailyYield"] != 10.0:
        print(f"**** ERROR: Data not overwritten correctly ****")
        failed = True
    else:
        print(f"✓ Overwrite existing data test passed")

    if not failed:
        print("✓ query_plant_realtime_data tests passed")

    return failed


async def test_query_device_realtime_data_main():
    """
    Test query_device_realtime_data() function
    """
    failed = False
    print("\n=== Testing query_device_realtime_data ===")

    # Test 1: Successful fetch for inverter device (device_type=1)
    print("Test 1: Successful fetch for inverter device")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    mock_inverter_data = [
        {
            "deviceStatus": 130,
            "gridPower": -4254.0,
            "todayImportEnergy": 16.8,
            "totalImportEnergy": 17679.3,
            "todayExportEnergy": 2.6,
            "totalExportEnergy": 15098.6,
            "dataTime": "2025-12-28T18:45:54.000+00:00",
            "plantLocalTime": "2025-12-28 19:45:54",
            "deviceSn": "H1231231932123",
            "acPower1": 15,
            "acPower2": 18,
            "acPower3": 9,
            "inverterTemperature": 45.0,
            "dailyYield": 13.6,
            "totalYield": 33025.8,
        }
    ]

    async def mock_fetch_inverter(path, params=None, post=False, json_data=None):
        return mock_inverter_data.copy(), "req_inv_001"

    api.fetch_single_result = mock_fetch_inverter

    result = await api.query_device_realtime_data("H1231231932123", device_type=1)

    if result is None:
        print(f"**** ERROR: Expected successful result, got None ****")
        failed = True
    elif len(result) != 1:
        print(f"**** ERROR: Expected list with 1 item, got {len(result)} ****")
        failed = True
    elif result[0]["deviceSn"] != "H1231231932123":
        print(f"**** ERROR: Device SN mismatch ****")
        failed = True
    elif "H1231231932123" not in api.realtime_device_data:
        print(f"**** ERROR: Data not stored in realtime_device_data dict ****")
        failed = True
    elif api.realtime_device_data["H1231231932123"]["inverterTemperature"] != 45.0:
        print(f"**** ERROR: Stored data mismatch ****")
        failed = True
    else:
        print(f"✓ Successful inverter fetch test passed")

    # Test 2: Successful fetch for battery device (device_type=2)
    print("Test 2: Successful fetch for battery device")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    mock_battery_data = [
        {
            "dataTime": "2025-12-28T18:45:54.000+00:00",
            "plantLocalTime": "2025-12-28 19:45:54",
            "deviceSn": "TP123456123123",
            "registerNo": "SY1231321312",
            "deviceStatus": 1,
            "batterySOC": 99,
            "batterySOH": 0,
            "chargeDischargePower": 0,
            "batteryVoltage": 426.9,
            "batteryCurrent": 0.0,
            "batteryTemperature": 22.0,
            "batteryCycleTimes": 652,
            "totalDeviceDischarge": 6537.8,
            "totalDeviceCharge": 7534.0,
            "batteryRemainings": 12.2,
        }
    ]

    async def mock_fetch_battery(path, params=None, post=False, json_data=None):
        return mock_battery_data.copy(), "req_bat_001"

    api2.fetch_single_result = mock_fetch_battery

    result2 = await api2.query_device_realtime_data("TP123456123123", device_type=2)

    if result2 is None:
        print(f"**** ERROR: Expected successful result, got None ****")
        failed = True
    elif result2[0]["batterySOC"] != 99:
        print(f"**** ERROR: Battery SOC mismatch ****")
        failed = True
    elif result2[0]["batteryTemperature"] != 22.0:
        print(f"**** ERROR: Battery temperature mismatch ****")
        failed = True
    elif api2.realtime_device_data["TP123456123123"]["chargeDischargePower"] != 0:
        print(f"**** ERROR: Stored battery data mismatch ****")
        failed = True
    else:
        print(f"✓ Successful battery fetch test passed")

    # Test 3: API error response (fetch_single_result returns None)
    print("Test 3: API error response")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_error(path, params=None, post=False, json_data=None):
        return None, None

    api3.fetch_single_result = mock_fetch_error

    result3 = await api3.query_device_realtime_data("ERROR_SN", device_type=1)

    if result3 is not None:
        print(f"**** ERROR: Expected None on API error, got {result3} ****")
        failed = True
    elif "ERROR_SN" in api3.realtime_device_data:
        print(f"**** ERROR: Data should not be stored on error ****")
        failed = True
    else:
        print(f"✓ API error test passed")

    # Test 4: Empty result list
    print("Test 4: Empty result list")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_empty(path, params=None, post=False, json_data=None):
        return [], "req_empty"

    api4.fetch_single_result = mock_fetch_empty

    result4 = await api4.query_device_realtime_data("EMPTY_SN", device_type=1)

    if result4 is not None:
        print(f"**** ERROR: Expected None for empty list, got {result4} ****")
        failed = True
    elif "EMPTY_SN" in api4.realtime_device_data:
        print(f"**** ERROR: Data should not be stored for empty result ****")
        failed = True
    else:
        print(f"✓ Empty result test passed")

    # Test 5: Custom business_type parameter
    print("Test 5: Custom business_type parameter")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    captured_params = []

    async def mock_fetch_capture(path, params=None, post=False, json_data=None):
        captured_params.append(params)
        return [{"deviceSn": "TEST_SN"}], "req_123"

    api5.fetch_single_result = mock_fetch_capture

    # Test with default business_type
    await api5.query_device_realtime_data("TEST_SN", device_type=1)

    if len(captured_params) != 1:
        print(f"**** ERROR: Expected 1 call, got {len(captured_params)} ****")
        failed = True
    elif captured_params[0].get("businessType") != 1:
        print(f"**** ERROR: Expected business_type 1, got {captured_params[0].get('businessType')} ****")
        failed = True
    elif captured_params[0].get("deviceType") != 1:
        print(f"**** ERROR: Expected device_type 1, got {captured_params[0].get('deviceType')} ****")
        failed = True
    elif captured_params[0].get("snList") != ["TEST_SN"]:
        print(f"**** ERROR: Expected snList ['TEST_SN'], got {captured_params[0].get('snList')} ****")
        failed = True
    else:
        print(f"✓ Default business_type test passed")

    # Test with custom business_type
    captured_params.clear()
    await api5.query_device_realtime_data("TEST_SN", device_type=2, business_type=4)

    if len(captured_params) != 1:
        print(f"**** ERROR: Expected 1 call, got {len(captured_params)} ****")
        failed = True
    elif captured_params[0].get("businessType") != 4:
        print(f"**** ERROR: Expected business_type 4, got {captured_params[0].get('businessType')} ****")
        failed = True
    elif captured_params[0].get("deviceType") != 2:
        print(f"**** ERROR: Expected device_type 2, got {captured_params[0].get('deviceType')} ****")
        failed = True
    else:
        print(f"✓ Custom business_type test passed")

    # Test 6: Multiple devices queried separately
    print("Test 6: Multiple devices queried separately")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    call_count = [0]

    async def mock_fetch_multiple(path, params=None, post=False, json_data=None):
        call_count[0] += 1
        sn = params.get("snList")[0]
        return [{"deviceSn": sn, "value": call_count[0] * 10}], f"req_{call_count[0]}"

    api6.fetch_single_result = mock_fetch_multiple

    await api6.query_device_realtime_data("DEV_001", device_type=1)
    await api6.query_device_realtime_data("DEV_002", device_type=1)
    await api6.query_device_realtime_data("DEV_003", device_type=2)

    if len(api6.realtime_device_data) != 3:
        print(f"**** ERROR: Expected 3 devices stored, got {len(api6.realtime_device_data)} ****")
        failed = True
    elif api6.realtime_device_data["DEV_001"]["value"] != 10:
        print(f"**** ERROR: DEV_001 data mismatch ****")
        failed = True
    elif api6.realtime_device_data["DEV_002"]["value"] != 20:
        print(f"**** ERROR: DEV_002 data mismatch ****")
        failed = True
    elif api6.realtime_device_data["DEV_003"]["value"] != 30:
        print(f"**** ERROR: DEV_003 data mismatch ****")
        failed = True
    else:
        print(f"✓ Multiple devices test passed")

    # Test 7: Overwrite existing device data
    print("Test 7: Overwrite existing device data with new fetch")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    call_num = [0]

    async def mock_fetch_overwrite(path, params=None, post=False, json_data=None):
        call_num[0] += 1
        return [{"deviceSn": "OVERWRITE_SN", "temperature": call_num[0] * 5}], f"req_{call_num[0]}"

    api7.fetch_single_result = mock_fetch_overwrite

    # First fetch
    await api7.query_device_realtime_data("OVERWRITE_SN", device_type=1)

    if api7.realtime_device_data["OVERWRITE_SN"]["temperature"] != 5:
        print(f"**** ERROR: First fetch data incorrect ****")
        failed = True

    # Second fetch (overwrite)
    await api7.query_device_realtime_data("OVERWRITE_SN", device_type=1)

    if api7.realtime_device_data["OVERWRITE_SN"]["temperature"] != 10:
        print(f"**** ERROR: Data not overwritten correctly ****")
        failed = True
    else:
        print(f"✓ Overwrite existing device data test passed")

    # Test 8: real_sn != sn (shared Device ID / fake battery suffix)
    # When real_sn differs from sn, snList must use real_sn and requestSnType must be set.
    print("Test 8: real_sn != sn - snList uses real_sn and requestSnType is set")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    captured_params = []

    async def mock_fetch_capture_params(path, params=None, post=False, json_data=None):
        captured_params.append(dict(params) if params else {})
        return [{"deviceSn": "INV001_battery", "batterySOC": 80}], "req_1"

    api8.fetch_single_result = mock_fetch_capture_params

    await api8.query_device_realtime_data("INV001_battery", device_type=2, real_sn="INV001")

    if len(captured_params) != 1:
        print(f"**** ERROR: Expected 1 fetch call, got {len(captured_params)} ****")
        failed = True
    else:
        p = captured_params[0]
        if p.get("snList") != ["INV001"]:
            print(f"**** ERROR: snList should be ['INV001'] (real_sn), got {p.get('snList')} ****")
            failed = True
        elif p.get("requestSnType") != 1:
            print(f"**** ERROR: requestSnType should be 1 when real_sn != sn, got {p.get('requestSnType')} ****")
            failed = True
        elif api8.realtime_device_data.get("INV001_battery", {}).get("batterySOC") != 80:
            print(f"**** ERROR: Result stored under wrong key or data incorrect ****")
            failed = True
        else:
            print(f"✓ real_sn != sn request params test passed")

    # Also verify that when real_sn == sn, requestSnType is NOT added to params
    print("Test 8b: real_sn == sn - requestSnType is absent")
    api8b = MockSolaxAPI()
    api8b.initialize(client_id="test", client_secret="test", region="eu")

    captured_params_b = []

    async def mock_fetch_no_override(path, params=None, post=False, json_data=None):
        captured_params_b.append(dict(params) if params else {})
        return [{"deviceSn": "INV001", "gridPower": -1000}], "req_2"

    api8b.fetch_single_result = mock_fetch_no_override

    await api8b.query_device_realtime_data("INV001", device_type=1)

    if len(captured_params_b) != 1:
        print(f"**** ERROR: Expected 1 fetch call, got {len(captured_params_b)} ****")
        failed = True
    else:
        p = captured_params_b[0]
        if p.get("snList") != ["INV001"]:
            print(f"**** ERROR: snList should be ['INV001'], got {p.get('snList')} ****")
            failed = True
        elif "requestSnType" in p:
            print(f"**** ERROR: requestSnType should not be present when real_sn == sn, got {p.get('requestSnType')} ****")
            failed = True
        else:
            print(f"✓ real_sn == sn no requestSnType test passed")

    if not failed:
        print("✓ query_device_realtime_data tests passed")

    return failed


async def test_query_device_realtime_data_all_main():
    """
    Test query_device_realtime_data_all() function
    """
    failed = False
    print("\n=== Testing query_device_realtime_data_all ===")

    # Test 1: Successful fetch with multiple devices (inverters + batteries)
    print("Test 1: Successful fetch with multiple devices")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Setup device_info with 2 inverters and 1 battery
    api.device_info = {
        "INV001": {"deviceSn": "INV001", "deviceType": 1, "plantId": "plant1"},
        "INV002": {"deviceSn": "INV002", "deviceType": 1, "plantId": "plant1"},
        "BAT001": {"deviceSn": "BAT001", "deviceType": 2, "plantId": "plant1"},
    }

    call_log = []

    async def mock_query_device(sn, device_type, business_type=None, real_sn=None):
        call_log.append({"sn": sn, "device_type": device_type})
        return [{"deviceSn": sn, "deviceType": device_type, "value": len(call_log)}]

    api.query_device_realtime_data = mock_query_device

    result = await api.query_device_realtime_data_all("plant1")

    if result is None:
        print(f"**** ERROR: Expected successful result, got None ****")
        failed = True
    elif len(result) != 3:
        print(f"**** ERROR: Expected 3 results, got {len(result)} ****")
        failed = True
    elif len(call_log) != 3:
        print(f"**** ERROR: Expected 3 calls to query_device_realtime_data, got {len(call_log)} ****")
        failed = True
    elif not all(call["sn"] in ["INV001", "INV002", "BAT001"] for call in call_log):
        print(f"**** ERROR: Unexpected device SNs called ****")
        failed = True
    else:
        print(f"✓ Successful fetch with multiple devices test passed")

    # Test 2: Empty device_info (no devices)
    print("Test 2: Empty device_info (no devices)")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    api2.device_info = {}

    call_count = [0]

    async def mock_query_never_called(sn, device_type, business_type=None, real_sn=None):
        call_count[0] += 1
        return [{"deviceSn": sn}]

    api2.query_device_realtime_data = mock_query_never_called

    result2 = await api2.query_device_realtime_data_all("plant_empty")

    if len(result2) != 0:
        print(f"**** ERROR: Expected empty list, got {len(result2)} results ****")
        failed = True
    elif call_count[0] != 0:
        print(f"**** ERROR: query_device_realtime_data should not be called when no devices ****")
        failed = True
    else:
        print(f"✓ Empty device_info test passed")

    # Test 3: Some devices return None (error handling)
    print("Test 3: Some devices return None (error handling)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    api3.device_info = {
        "GOOD001": {"deviceSn": "GOOD001", "deviceType": 1},
        "ERROR001": {"deviceSn": "ERROR001", "deviceType": 1},
        "GOOD002": {"deviceSn": "GOOD002", "deviceType": 2},
    }

    async def mock_query_with_error(sn, device_type, business_type=None, real_sn=None):
        if sn == "ERROR001":
            return None  # Simulate API error
        return [{"deviceSn": sn, "status": "ok"}]

    api3.query_device_realtime_data = mock_query_with_error

    result3 = await api3.query_device_realtime_data_all("plant3")

    if len(result3) != 2:
        print(f"**** ERROR: Expected 2 results (excluding error), got {len(result3)} ****")
        failed = True
    elif not all(r["status"] == "ok" for r in result3):
        print(f"**** ERROR: Result data mismatch ****")
        failed = True
    else:
        print(f"✓ Error handling test passed")

    # Test 4: Custom business_type parameter
    print("Test 4: Custom business_type parameter")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    api4.device_info = {
        "DEV001": {"deviceSn": "DEV001", "deviceType": 1},
    }

    captured_business_type = []

    async def mock_query_capture_business_type(sn, device_type, business_type=None, real_sn=None):
        captured_business_type.append(business_type)
        return [{"deviceSn": sn}]

    api4.query_device_realtime_data = mock_query_capture_business_type

    # Test with default (None)
    await api4.query_device_realtime_data_all("plant4")

    if len(captured_business_type) != 1:
        print(f"**** ERROR: Expected 1 call ****")
        failed = True
    elif captured_business_type[0] is not None:
        print(f"**** ERROR: Expected business_type None, got {captured_business_type[0]} ****")
        failed = True
    else:
        print(f"✓ Default business_type test passed")

    # Test with custom business_type
    captured_business_type.clear()
    await api4.query_device_realtime_data_all("plant4", business_type=4)

    if captured_business_type[0] != 4:
        print(f"**** ERROR: Expected business_type 4, got {captured_business_type[0]} ****")
        failed = True
    else:
        print(f"✓ Custom business_type test passed")

    # Test 5: Mixed device types (verify deviceType extracted correctly)
    print("Test 5: Mixed device types verification")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    api5.device_info = {
        "INV_A": {"deviceSn": "INV_A", "deviceType": 1},
        "BAT_B": {"deviceSn": "BAT_B", "deviceType": 2},
        "METER_C": {"deviceSn": "METER_C", "deviceType": 3},
    }

    device_type_log = []

    async def mock_query_log_types(sn, device_type, business_type=None, real_sn=None):
        device_type_log.append({"sn": sn, "device_type": device_type})
        return [{"deviceSn": sn, "deviceType": device_type}]

    api5.query_device_realtime_data = mock_query_log_types

    await api5.query_device_realtime_data_all("plant5")

    if len(device_type_log) != 3:
        print(f"**** ERROR: Expected 3 calls, got {len(device_type_log)} ****")
        failed = True
    else:
        # Verify correct device types were passed
        inv_call = next((c for c in device_type_log if c["sn"] == "INV_A"), None)
        bat_call = next((c for c in device_type_log if c["sn"] == "BAT_B"), None)
        meter_call = next((c for c in device_type_log if c["sn"] == "METER_C"), None)

        if inv_call is None or inv_call["device_type"] != 1:
            print(f"**** ERROR: Inverter device_type incorrect ****")
            failed = True
        elif bat_call is None or bat_call["device_type"] != 2:
            print(f"**** ERROR: Battery device_type incorrect ****")
            failed = True
        elif meter_call is None or meter_call["device_type"] != 3:
            print(f"**** ERROR: Meter device_type incorrect ****")
            failed = True
        else:
            print(f"✓ Mixed device types verification test passed")

    # Test 6: Results are aggregated correctly (extend not append)
    print("Test 6: Results aggregation (extend behavior)")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    api6.device_info = {
        "DEV1": {"deviceSn": "DEV1", "deviceType": 1},
        "DEV2": {"deviceSn": "DEV2", "deviceType": 1},
    }

    async def mock_query_multi_records(sn, device_type, business_type=None, real_sn=None):
        # Each device returns 2 records (simulating multiple data points)
        return [{"deviceSn": sn, "record": 1}, {"deviceSn": sn, "record": 2}]

    api6.query_device_realtime_data = mock_query_multi_records

    result6 = await api6.query_device_realtime_data_all("plant6")

    if len(result6) != 4:
        print(f"**** ERROR: Expected 4 total records (2 devices x 2 records), got {len(result6)} ****")
        failed = True
    else:
        print(f"✓ Results aggregation test passed")

    # Test 7: Shared Device ID (battery SN has _battery suffix, real_sn strips it)
    print("Test 7: Shared Device ID - battery uses inverter SN with _battery suffix")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    # Simulate the case where battery and inverter share the same hardware SN.
    # The inverter is stored under "INV001" and the fake battery entry is "INV001_battery".
    api7.device_info = {
        "INV001": {"deviceSn": "INV001", "deviceType": 1, "plantId": "plant7"},
        "INV001_battery": {"deviceSn": "INV001_battery", "deviceType": 2, "plantId": "plant7"},
    }

    real_sn_calls = []

    async def mock_query_capture_real_sn(sn, device_type, business_type=None, real_sn=None):
        real_sn_calls.append({"sn": sn, "real_sn": real_sn, "device_type": device_type})
        return [{"deviceSn": sn, "deviceType": device_type}]

    api7.query_device_realtime_data = mock_query_capture_real_sn

    result7 = await api7.query_device_realtime_data_all("plant7")

    if len(result7) != 2:
        print(f"**** ERROR: Expected 2 results, got {len(result7)} ****")
        failed = True
    else:
        inv_call = next((c for c in real_sn_calls if c["sn"] == "INV001"), None)
        bat_call = next((c for c in real_sn_calls if c["sn"] == "INV001_battery"), None)

        if inv_call is None:
            print(f"**** ERROR: No call made for INV001 ****")
            failed = True
        elif inv_call["real_sn"] != "INV001":
            print(f"**** ERROR: Inverter real_sn should be 'INV001', got '{inv_call['real_sn']}' ****")
            failed = True
        elif bat_call is None:
            print(f"**** ERROR: No call made for INV001_battery ****")
            failed = True
        elif bat_call["real_sn"] != "INV001":
            print(f"**** ERROR: Battery real_sn should be 'INV001' (suffix stripped), got '{bat_call['real_sn']}' ****")
            failed = True
        else:
            print(f"✓ Shared Device ID real_sn test passed")

    if not failed:
        print("✓ query_device_realtime_data_all tests passed")

    return failed


async def test_query_plant_statistics_daily_main():
    """
    Test query_plant_statistics_daily() function
    """
    failed = False
    print("\n=== Testing query_plant_statistics_daily ===")

    # Test 1: Successful fetch for current month
    print("Test 1: Successful fetch for current month")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    mock_stats_data = {
        "plantId": "1618699116555534337",
        "date": "2025-12",
        "currencyCode": "GBP",
        "plantEnergyStatDataList": [
            {"date": "2025-12-01", "pvGeneration": 5.2, "inverterACOutputEnergy": 4.8, "exportEnergy": 1.2, "importEnergy": 3.5, "loadConsumption": 7.1, "batteryCharged": 2.1, "batteryDischarged": 1.8, "earnings": 0.85},
            {"date": "2025-12-02", "pvGeneration": 6.5, "inverterACOutputEnergy": 6.0, "exportEnergy": 2.0, "importEnergy": 2.8, "loadConsumption": 6.8, "batteryCharged": 2.5, "batteryDischarged": 2.2, "earnings": 1.10},
        ],
    }

    captured_calls = []

    async def mock_query_statistics(plant_id, date_type, date, business_type=None):
        captured_calls.append({"plant_id": plant_id, "date_type": date_type, "date": date, "business_type": business_type})
        return mock_stats_data.copy()

    api.query_plant_statistics = mock_query_statistics

    result = await api.query_plant_statistics_daily("1618699116555534337")
    # Get data as string YYYY-MM for current month
    today_date = datetime.now()
    expected_date_str = today_date.strftime("%Y-%m")

    if result is None:
        print(f"**** ERROR: Expected successful result, got None ****")
        failed = True
    elif result["plantId"] != "1618699116555534337":
        print(f"**** ERROR: Plant ID mismatch ****")
        failed = True
    elif len(result["plantEnergyStatDataList"]) != 2:
        print(f"**** ERROR: Expected 2 daily records ****")
        failed = True
    elif len(captured_calls) != 1:
        print(f"**** ERROR: Expected 1 call to query_plant_statistics ****")
        failed = True
    elif captured_calls[0]["date_type"] != "2":
        print(f"**** ERROR: Expected date_type='2' (monthly), got {captured_calls[0]['date_type']} ****")
        failed = True
    elif not captured_calls[0]["date"].startswith(expected_date_str):
        print(f"**** ERROR: Expected date format YYYY-MM, got {captured_calls[0]['date']} ****")
        failed = True
    else:
        print(f"✓ Successful fetch for current month test passed")

    # Test 2: API error response (None returned)
    print("Test 2: API error response")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_query_error(plant_id, date_type, date, business_type=None):
        return None

    api2.query_plant_statistics = mock_query_error

    result2 = await api2.query_plant_statistics_daily("error_plant")

    if result2 is not None:
        print(f"**** ERROR: Expected None on API error, got {result2} ****")
        failed = True
    else:
        print(f"✓ API error response test passed")

    # Test 3: Custom business_type parameter
    print("Test 3: Custom business_type parameter")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    captured_business_type = []

    async def mock_query_capture_business_type(plant_id, date_type, date, business_type=None):
        captured_business_type.append(business_type)
        return {"plantId": plant_id, "plantEnergyStatDataList": []}

    api3.query_plant_statistics = mock_query_capture_business_type

    # Test with default business_type (None)
    await api3.query_plant_statistics_daily("plant_test")

    if len(captured_business_type) != 1:
        print(f"**** ERROR: Expected 1 call ****")
        failed = True
    elif captured_business_type[0] is not None:
        print(f"**** ERROR: Expected business_type None, got {captured_business_type[0]} ****")
        failed = True
    else:
        print(f"✓ Default business_type test passed")

    # Test with custom business_type
    captured_business_type.clear()
    await api3.query_plant_statistics_daily("plant_test", business_type=4)

    if captured_business_type[0] != 4:
        print(f"**** ERROR: Expected business_type 4, got {captured_business_type[0]} ****")
        failed = True
    else:
        print(f"✓ Custom business_type test passed")

    # Test 4: Empty plantEnergyStatDataList (no data for month)
    print("Test 4: Empty plantEnergyStatDataList (no data for month)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_query_empty_data(plant_id, date_type, date, business_type=None):
        return {"plantId": plant_id, "date": date, "plantEnergyStatDataList": []}

    api4.query_plant_statistics = mock_query_empty_data

    result4 = await api4.query_plant_statistics_daily("plant_empty")

    if result4 is None:
        print(f"**** ERROR: Expected empty list result, got None ****")
        failed = True
    elif len(result4["plantEnergyStatDataList"]) != 0:
        print(f"**** ERROR: Expected empty list, got {len(result4['plantEnergyStatDataList'])} records ****")
        failed = True
    else:
        print(f"✓ Empty plantEnergyStatDataList test passed")

    # Test 5: Verify date format passed to query_plant_statistics
    print("Test 5: Verify date format passed to query_plant_statistics")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    import re

    captured_date_formats = []

    async def mock_query_capture_date(plant_id, date_type, date, business_type=None):
        captured_date_formats.append(date)
        return {"plantId": plant_id}

    api5.query_plant_statistics = mock_query_capture_date

    await api5.query_plant_statistics_daily("plant_date_test")

    if len(captured_date_formats) != 1:
        print(f"**** ERROR: Expected 1 call ****")
        failed = True
    elif not re.match(r"^\d{4}-\d{2}$", captured_date_formats[0]):
        print(f"**** ERROR: Expected YYYY-MM format, got {captured_date_formats[0]} ****")
        failed = True
    else:
        print(f"✓ Date format verification test passed")

    if not failed:
        print("✓ query_plant_statistics_daily tests passed")

    return failed


async def test_send_command_and_wait_main():
    """
    Test send_command_and_wait() function
    """
    failed = False
    print("\n=== Testing send_command_and_wait ===")
    from solax import SOLAX_COMMAND_STATUS_OFFLINE, SOLAX_COMMAND_STATUS_ISSUE_SUCCESS, SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS, SOLAX_COMMAND_STATUS_EXECUTION_FAILED
    from unittest.mock import patch

    # Test 1: Successful command execution with immediate success
    print("Test 1: Successful command execution with immediate success")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_success(endpoint, post, json_data):
        return {"H1231231932123": {"status": SOLAX_COMMAND_STATUS_ISSUE_SUCCESS}}, "request_12345"

    async def mock_query_result_immediate_success(request_id):
        return SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS

    api.fetch_single_result = mock_fetch_success
    api.query_request_result = mock_query_result_immediate_success

    # Mock asyncio.sleep to speed up test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result = await api.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if not result:
        print(f"**** ERROR: Expected True for successful execution, got {result} ****")
        failed = True
    else:
        print(f"✓ Immediate success test passed")

    # Test 2: Command issuance failed (device offline)
    print("Test 2: Command issuance failed (device offline)")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_offline(endpoint, post, json_data):
        return {"H1231231932123": {"status": SOLAX_COMMAND_STATUS_OFFLINE}}, "request_12346"

    api2.fetch_single_result = mock_fetch_offline

    result2 = await api2.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if result2:
        print(f"**** ERROR: Expected False for offline device, got {result2} ****")
        failed = True
    else:
        print(f"✓ Device offline test passed")

    # Test 3: fetch_single_result returns None (network error)
    print("Test 3: fetch_single_result returns None (network error)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_none(endpoint, post, json_data):
        return None, None

    api3.fetch_single_result = mock_fetch_none

    result3 = await api3.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if result3:
        print(f"**** ERROR: Expected False for None result, got {result3} ****")
        failed = True
    else:
        print(f"✓ Network error test passed")

    # Test 4: Successful after polling retries
    print("Test 4: Successful after polling retries")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_pending(endpoint, post, json_data):
        return {"H1231231932123": {"status": SOLAX_COMMAND_STATUS_ISSUE_SUCCESS}}, "request_12347"

    poll_count = [0]

    async def mock_query_result_delayed(request_id):
        poll_count[0] += 1
        if poll_count[0] < 3:
            return SOLAX_COMMAND_STATUS_ISSUE_SUCCESS  # Still pending
        return SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS  # Success on 3rd attempt

    api4.fetch_single_result = mock_fetch_pending
    api4.query_request_result = mock_query_result_delayed

    # Mock asyncio.sleep to speed up test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result4 = await api4.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if not result4:
        print(f"**** ERROR: Expected True after retries, got {result4} ****")
        failed = True
    elif poll_count[0] != 3:
        print(f"**** ERROR: Expected 3 polling attempts, got {poll_count[0]} ****")
        failed = True
    else:
        print(f"✓ Polling retry test passed")

    # Test 5: Execution failed after polling
    print("Test 5: Execution failed after polling")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_query_result_exec_failed(request_id):
        return SOLAX_COMMAND_STATUS_EXECUTION_FAILED

    api5.fetch_single_result = mock_fetch_pending
    api5.query_request_result = mock_query_result_exec_failed

    # Mock asyncio.sleep to speed up test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result5 = await api5.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if result5:
        print(f"**** ERROR: Expected False for execution failure, got {result5} ****")
        failed = True
    else:
        print(f"✓ Execution failed test passed")

    # Test 6: Timeout after max retries
    print("Test 6: Timeout after max retries")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    from solax import SOLAX_COMMAND_MAX_RETRIES

    retry_count = [0]

    async def mock_query_result_always_pending(request_id):
        retry_count[0] += 1
        return SOLAX_COMMAND_STATUS_ISSUE_SUCCESS  # Always pending

    api6.fetch_single_result = mock_fetch_pending
    api6.query_request_result = mock_query_result_always_pending

    # Mock asyncio.sleep to speed up test
    with patch("asyncio.sleep", new_callable=AsyncMock):
        result6 = await api6.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if result6:
        print(f"**** ERROR: Expected False for timeout, got {result6} ****")
        failed = True
    elif retry_count[0] != SOLAX_COMMAND_MAX_RETRIES:
        print(f"**** ERROR: Expected {SOLAX_COMMAND_MAX_RETRIES} polling attempts, got {retry_count[0]} ****")
        failed = True
    else:
        print(f"✓ Timeout after max retries test passed")

    # Test 7: No request_id returned (edge case)
    print("Test 7: No request_id returned (edge case)")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_fetch_no_request_id(endpoint, post, json_data):
        return {"H1231231932123": {"status": SOLAX_COMMAND_STATUS_ISSUE_SUCCESS}}, None  # No request_id

    api7.fetch_single_result = mock_fetch_no_request_id

    result7 = await api7.send_command_and_wait("/test/endpoint", {"test": "payload"}, "test_command", ["H1231231932123"])

    if result7:
        print(f"**** ERROR: Expected False for missing request_id, got {result7} ****")
        failed = True
    else:
        print(f"✓ Missing request_id test passed")

    if not failed:
        print("✓ send_command_and_wait tests passed")

    return failed


async def test_control_mode_functions_main():
    """
    Test control mode functions: self_consume_mode(), soc_target_control_mode(), set_work_mode()
    """
    failed = False
    print("\n=== Testing control mode functions ===")

    # Test 1: self_consume_mode() - successful execution
    print("Test 1: self_consume_mode() - successful execution")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls = []

    async def mock_send_command(endpoint, payload, command_name, sn_list):
        captured_calls.append({"endpoint": endpoint, "payload": payload, "command_name": command_name, "sn_list": sn_list})
        return True

    api.send_command_and_wait = mock_send_command

    # Call the parent class method directly to test the real implementation
    result = await SolaxAPI.self_consume_mode(api, ["H1231231932123"], time_of_duration=3600, next_motion=161)

    if not result:
        print(f"**** ERROR: Expected True for successful execution, got {result} ****")
        failed = True
    elif len(captured_calls) != 1:
        print(f"**** ERROR: Expected 1 call, got {len(captured_calls)} ****")
        failed = True
    elif captured_calls[0]["endpoint"] != "/openapi/v2/device/inverter_vpp_mode/self_consume/charge_or_discharge_mode":
        print(f"**** ERROR: Wrong endpoint: {captured_calls[0]['endpoint']} ****")
        failed = True
    elif captured_calls[0]["payload"]["snList"] != ["H1231231932123"]:
        print(f"**** ERROR: Wrong sn_list in payload ****")
        failed = True
    elif captured_calls[0]["payload"]["timeOfDuration"] != 3600:
        print(f"**** ERROR: Wrong timeOfDuration: {captured_calls[0]['payload']['timeOfDuration']} ****")
        failed = True
    elif captured_calls[0]["payload"]["nextMotion"] != 161:
        print(f"**** ERROR: Wrong nextMotion: {captured_calls[0]['payload']['nextMotion']} ****")
        failed = True
    elif captured_calls[0]["command_name"] != "self-consume":
        print(f"**** ERROR: Wrong command_name: {captured_calls[0]['command_name']} ****")
        failed = True
    else:
        print(f"✓ self_consume_mode successful execution test passed")

    # Test 2: self_consume_mode() - command failed
    print("Test 2: self_consume_mode() - command failed")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    async def mock_send_command_failed(endpoint, payload, command_name, sn_list):
        return False

    api2.send_command_and_wait = mock_send_command_failed

    result2 = await SolaxAPI.self_consume_mode(api2, ["H1231231932123"], time_of_duration=3600)

    if result2:
        print(f"**** ERROR: Expected False for failed command, got {result2} ****")
        failed = True
    else:
        print(f"✓ self_consume_mode command failed test passed")

    # Test 3: self_consume_mode() - custom business_type
    print("Test 3: self_consume_mode() - custom business_type")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api3.send_command_and_wait = mock_send_command

    await SolaxAPI.self_consume_mode(api3, ["H1231231932123"], time_of_duration=7200, business_type=4)

    if captured_calls[0]["payload"]["businessType"] != 4:
        print(f"**** ERROR: Expected business_type 4, got {captured_calls[0]['payload']['businessType']} ****")
        failed = True
    else:
        print(f"✓ self_consume_mode custom business_type test passed")

    # Test 4: soc_target_control_mode() - charge mode (positive power)
    print("Test 4: soc_target_control_mode() - charge mode (positive power)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api4.send_command_and_wait = mock_send_command

    result4 = await SolaxAPI.soc_target_control_mode(api4, ["H1231231932123"], target_soc=95, charge_discharge_power=5000)

    if not result4:
        print(f"**** ERROR: Expected True, got {result4} ****")
        failed = True
    elif captured_calls[0]["endpoint"] != "/openapi/v2/device/inverter_vpp_mode/soc_target_control_mode":
        print(f"**** ERROR: Wrong endpoint ****")
        failed = True
    elif captured_calls[0]["payload"]["targetSoc"] != 95:
        print(f"**** ERROR: Expected targetSoc 95, got {captured_calls[0]['payload']['targetSoc']} ****")
        failed = True
    elif captured_calls[0]["payload"]["chargeDischargPower"] != 5000:  # cspell:disable-line
        print(f"**** ERROR: Expected power 5000, got {captured_calls[0]['payload']['chargeDischargPower']} ****")  # cspell:disable-line
        failed = True
    elif captured_calls[0]["command_name"] != "soc-target":
        print(f"**** ERROR: Wrong command_name ****")
        failed = True
    else:
        print(f"✓ soc_target_control_mode charge mode test passed")

    # Test 5: soc_target_control_mode() - discharge mode (negative power)
    print("Test 5: soc_target_control_mode() - discharge mode (negative power)")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api5.send_command_and_wait = mock_send_command

    result5 = await SolaxAPI.soc_target_control_mode(api5, ["H1231231932123"], target_soc=15, charge_discharge_power=-4500)

    if not result5:
        print(f"**** ERROR: Expected True, got {result5} ****")
        failed = True
    elif captured_calls[0]["payload"]["targetSoc"] != 15:
        print(f"**** ERROR: Expected targetSoc 15, got {captured_calls[0]['payload']['targetSoc']} ****")
        failed = True
    elif captured_calls[0]["payload"]["chargeDischargPower"] != -4500:  # cspell:disable-line
        print(f"**** ERROR: Expected power -4500, got {captured_calls[0]['payload']['chargeDischargPower']} ****")  # cspell:disable-line
        failed = True
    else:
        print(f"✓ soc_target_control_mode discharge mode test passed")

    # Test 6: set_work_mode() - selfuse mode
    print("Test 6: set_work_mode() - selfuse mode")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api6.send_command_and_wait = mock_send_command

    result6 = await api6.set_work_mode("selfuse", ["H1231231932123"], min_soc=10, charge_upper_soc=100, charge_from_grid_enable=0, charge_start_time="02:00", charge_end_time="06:00", discharge_start_time="16:00", discharge_end_time="20:00")

    if not result6:
        print(f"**** ERROR: Expected True, got {result6} ****")
        failed = True
    elif captured_calls[0]["endpoint"] != "/openapi/v2/device/inverter_work_mode/batch_set_spontaneity_self_use":
        print(f"**** ERROR: Wrong endpoint for selfuse mode ****")
        failed = True
    elif captured_calls[0]["payload"]["minSoc"] != 10:
        print(f"**** ERROR: Wrong minSoc ****")
        failed = True
    elif captured_calls[0]["payload"]["chargeUpperSoc"] != 100:
        print(f"**** ERROR: Wrong chargeUpperSoc ****")
        failed = True
    elif captured_calls[0]["payload"]["chargeFromGridEnable"] != 0:
        print(f"**** ERROR: Wrong chargeFromGridEnable ****")
        failed = True
    elif captured_calls[0]["payload"]["chargeStartTimePeriod1"] != "02:00":
        print(f"**** ERROR: Wrong charge start time ****")
        failed = True
    elif captured_calls[0]["command_name"] != "selfuse":
        print(f"**** ERROR: Wrong command_name ****")
        failed = True
    else:
        print(f"✓ set_work_mode selfuse mode test passed")

    # Test 7: set_work_mode() - backup mode
    print("Test 7: set_work_mode() - backup mode")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api7.send_command_and_wait = mock_send_command

    result7 = await api7.set_work_mode("backup", ["H1231231932123"], min_soc=50, charge_upper_soc=100, charge_from_grid_enable=1, charge_start_time="00:00", charge_end_time="00:00", discharge_start_time="00:00", discharge_end_time="00:00")

    if not result7:
        print(f"**** ERROR: Expected True, got {result7} ****")
        failed = True
    elif captured_calls[0]["endpoint"] != "/openapi/v2/device/inverter_work_mode/batch_set_peace_mode":
        print(f"**** ERROR: Wrong endpoint for backup mode, got {captured_calls[0]['endpoint']} ****")
        failed = True
    elif captured_calls[0]["command_name"] != "backup":
        print(f"**** ERROR: Wrong command_name ****")
        failed = True
    else:
        print(f"✓ set_work_mode backup mode test passed")

    # Test 8: set_work_mode() - feedin mode
    print("Test 8: set_work_mode() - feedin mode")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api8.send_command_and_wait = mock_send_command

    result8 = await api8.set_work_mode("feedin", ["H1231231932123"], min_soc=10, charge_upper_soc=100, charge_from_grid_enable=0, charge_start_time="00:00", charge_end_time="00:00", discharge_start_time="00:00", discharge_end_time="00:00")

    if not result8:
        print(f"**** ERROR: Expected True, got {result8} ****")
        failed = True
    elif captured_calls[0]["endpoint"] != "/openapi/v2/device/inverter_work_mode/batch_set_on_grid_first":
        print(f"**** ERROR: Wrong endpoint for feedin mode, got {captured_calls[0]['endpoint']} ****")
        failed = True
    elif captured_calls[0]["command_name"] != "feedin":
        print(f"**** ERROR: Wrong command_name ****")
        failed = True
    else:
        print(f"✓ set_work_mode feedin mode test passed")

    # Test 9: set_work_mode() - unknown mode
    print("Test 9: set_work_mode() - unknown mode")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api9.send_command_and_wait = mock_send_command

    result9 = await api9.set_work_mode("invalid_mode", ["H1231231932123"], min_soc=10, charge_upper_soc=100, charge_from_grid_enable=0, charge_start_time="00:00", charge_end_time="00:00", discharge_start_time="00:00", discharge_end_time="00:00")

    if result9:
        print(f"**** ERROR: Expected False for unknown mode, got {result9} ****")
        failed = True
    elif len(captured_calls) != 0:
        print(f"**** ERROR: Expected no calls for unknown mode, got {len(captured_calls)} ****")
        failed = True
    else:
        print(f"✓ set_work_mode unknown mode test passed")

    # Test 10: Multiple devices in sn_list
    print("Test 10: Multiple devices in sn_list")
    api10 = MockSolaxAPI()
    api10.initialize(client_id="test", client_secret="test", region="eu")

    captured_calls.clear()
    api10.send_command_and_wait = mock_send_command

    result10 = await SolaxAPI.soc_target_control_mode(api10, ["H1231231932123", "H9876543210987"], target_soc=80, charge_discharge_power=3000)

    if not result10:
        print(f"**** ERROR: Expected True, got {result10} ****")
        failed = True
    elif captured_calls[0]["payload"]["snList"] != ["H1231231932123", "H9876543210987"]:
        print(f"**** ERROR: Wrong sn_list in payload ****")
        failed = True
    else:
        print(f"✓ Multiple devices test passed")

    if not failed:
        print("✓ control mode functions tests passed")

    return failed


async def test_publish_device_info_main():
    """
    Test publish_device_info() - publishing device sensor entities
    """
    failed = False
    print("\n=== Testing publish_device_info ===")

    # Test 1: Inverter device info publishing
    print("Test 1: Inverter device info publishing")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Setup inverter device info
    api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "deviceModel": 3, "plantId": "1618699116555534337", "onlineStatus": 1, "ratedPower": 10.0}  # Inverter  # X1-Hybrid-G3  # Online  # kW

    await api.publish_device_info()

    # Verify the sensor was created
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_online_status"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != 1:
        print(f"**** ERROR: Expected online status 1, got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        attrs = api.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_type") != 1:
            print(f"**** ERROR: Expected device_type 1, got {attrs.get('device_type')} ****")
            failed = True
        elif attrs.get("device_model") != "X1-Hybrid-G3":
            print(f"**** ERROR: Expected device_model 'X1-Hybrid-G3', got {attrs.get('device_model')} ****")
            failed = True
        elif attrs.get("rated_power") != 10000:
            print(f"**** ERROR: Expected rated_power 10000W, got {attrs.get('rated_power')} ****")
            failed = True
        elif attrs.get("plant_id") != "1618699116555534337":
            print(f"**** ERROR: Expected plant_id '1618699116555534337', got {attrs.get('plant_id')} ****")
            failed = True
        elif "SolaX X1-Hybrid-G3 H1231231932123 Online Status" not in attrs.get("friendly_name", ""):
            print(f"**** ERROR: Incorrect friendly_name: {attrs.get('friendly_name')} ****")
            failed = True
        else:
            print(f"✓ Inverter device info publishing test passed")

    # Test 2: Battery device info publishing
    print("Test 2: Battery device info publishing")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    # Setup battery device info (no device model code in residential mapping)
    api2.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "deviceModel": 999, "plantId": "1618699116555534337", "onlineStatus": 1, "ratedPower": 5.0}  # Battery  # Unknown model code

    await api2.publish_device_info()

    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_online_status"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    else:
        attrs = api2.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_type") != 2:
            print(f"**** ERROR: Expected device_type 2, got {attrs.get('device_type')} ****")
            failed = True
        elif attrs.get("device_model") != "Battery":  # Falls back to "Battery" for unknown model
            print(f"**** ERROR: Expected device_model 'Battery', got {attrs.get('device_model')} ****")
            failed = True
        elif attrs.get("rated_power") != 5000:
            print(f"**** ERROR: Expected rated_power 5000W, got {attrs.get('rated_power')} ****")
            failed = True
        else:
            print(f"✓ Battery device info publishing test passed")

    # Test 3: Meter device info publishing
    print("Test 3: Meter device info publishing")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    api3.device_info["M123456789"] = {"deviceSn": "M123456789", "deviceType": 3, "deviceModel": 50, "plantId": "Test_Plant_123", "onlineStatus": 0, "ratedPower": 0}  # Meter  # Meter X  # Offline

    await api3.publish_device_info()

    sensor_id = "sensor.predbat_solax_test_plant_123_M123456789_online_status"
    if sensor_id not in api3.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    elif api3.dashboard_items[sensor_id]["state"] != 0:
        print(f"**** ERROR: Expected online status 0 (offline), got {api3.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        attrs = api3.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_model") != "Meter X":
            print(f"**** ERROR: Expected device_model 'Meter X', got {attrs.get('device_model')} ****")
            failed = True
        else:
            print(f"✓ Meter device info publishing test passed")

    # Test 4: EV Charger device info publishing
    print("Test 4: EV Charger device info publishing")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    api4.device_info["EVC123456"] = {"deviceSn": "EVC123456", "deviceType": 4, "deviceModel": 1, "plantId": "plant_456", "onlineStatus": 1, "ratedPower": 7.0}  # EV Charger  # X1/X3-EVC

    await api4.publish_device_info()

    sensor_id = "sensor.predbat_solax_plant_456_EVC123456_online_status"
    if sensor_id not in api4.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    else:
        attrs = api4.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_model") != "X1/X3-EVC":
            print(f"**** ERROR: Expected device_model 'X1/X3-EVC', got {attrs.get('device_model')} ****")
            failed = True
        elif attrs.get("rated_power") != 7000:
            print(f"**** ERROR: Expected rated_power 7000W, got {attrs.get('rated_power')} ****")
            failed = True
        else:
            print(f"✓ EV Charger device info publishing test passed")

    # Test 5: Unknown device type
    print("Test 5: Unknown device type")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    api5.device_info["UNKNOWN123"] = {"deviceSn": "UNKNOWN123", "deviceType": 99, "deviceModel": 0, "plantId": "test_plant", "onlineStatus": 1, "ratedPower": 0}  # Unknown type

    await api5.publish_device_info()

    sensor_id = "sensor.predbat_solax_test_plant_UNKNOWN123_online_status"
    if sensor_id not in api5.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    else:
        attrs = api5.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_model") != "Unknown Device":
            print(f"**** ERROR: Expected device_model 'Unknown Device', got {attrs.get('device_model')} ****")
            failed = True
        else:
            print(f"✓ Unknown device type test passed")

    # Test 6: Multiple devices
    print("Test 6: Multiple devices")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    # Add multiple devices
    api6.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "deviceModel": 14, "plantId": "plant_multi", "onlineStatus": 1, "ratedPower": 12.0}  # X3-Hybrid-G4
    api6.device_info["BAT001"] = {"deviceSn": "BAT001", "deviceType": 2, "deviceModel": 0, "plantId": "plant_multi", "onlineStatus": 1, "ratedPower": 8.0}
    api6.device_info["MTR001"] = {"deviceSn": "MTR001", "deviceType": 3, "deviceModel": 176, "plantId": "plant_multi", "onlineStatus": 1, "ratedPower": 0}  # M1-40

    await api6.publish_device_info()

    inv_sensor = "sensor.predbat_solax_plant_multi_INV001_online_status"
    bat_sensor = "sensor.predbat_solax_plant_multi_BAT001_online_status"
    mtr_sensor = "sensor.predbat_solax_plant_multi_MTR001_online_status"

    if inv_sensor not in api6.dashboard_items:
        print(f"**** ERROR: Inverter sensor not found ****")
        failed = True
    elif bat_sensor not in api6.dashboard_items:
        print(f"**** ERROR: Battery sensor not found ****")
        failed = True
    elif mtr_sensor not in api6.dashboard_items:
        print(f"**** ERROR: Meter sensor not found ****")
        failed = True
    else:
        inv_attrs = api6.dashboard_items[inv_sensor]["attributes"]
        bat_attrs = api6.dashboard_items[bat_sensor]["attributes"]
        mtr_attrs = api6.dashboard_items[mtr_sensor]["attributes"]

        if inv_attrs.get("device_model") != "X3-Hybrid-G4":
            print(f"**** ERROR: Wrong inverter model: {inv_attrs.get('device_model')} ****")
            failed = True
        elif bat_attrs.get("device_model") != "Battery":
            print(f"**** ERROR: Wrong battery model: {bat_attrs.get('device_model')} ****")
            failed = True
        elif mtr_attrs.get("device_model") != "M1-40":
            print(f"**** ERROR: Wrong meter model: {mtr_attrs.get('device_model')} ****")
            failed = True
        else:
            print(f"✓ Multiple devices test passed")

    # Test 7: Empty device_info (no devices to publish)
    print("Test 7: Empty device_info")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    # No devices
    api7.device_info = {}

    await api7.publish_device_info()

    # Should not create any sensors
    if len(api7.dashboard_items) != 0:
        print(f"**** ERROR: Expected no sensors, got {len(api7.dashboard_items)} ****")
        failed = True
    else:
        print(f"✓ Empty device_info test passed")

    # Test 8: Missing optional fields (should use defaults)
    print("Test 8: Missing optional fields")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    api8.device_info["MINIMAL123"] = {
        "deviceSn": "MINIMAL123",
        "deviceType": 1,
        # Missing deviceModel, plantId, onlineStatus, ratedPower
    }

    await api8.publish_device_info()

    sensor_id = "sensor.predbat_solax_unknown_MINIMAL123_online_status"
    if sensor_id not in api8.dashboard_items:
        print(f"**** ERROR: Expected sensor {sensor_id} not found ****")
        failed = True
    elif api8.dashboard_items[sensor_id]["state"] != 0:  # Default online status
        print(f"**** ERROR: Expected default online status 0, got {api8.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        attrs = api8.dashboard_items[sensor_id]["attributes"]
        if attrs.get("device_model") != "Inverter":  # Default for unknown model code
            print(f"**** ERROR: Expected default device_model 'Inverter', got {attrs.get('device_model')} ****")
            failed = True
        elif attrs.get("rated_power") != 0:  # Default rated power
            print(f"**** ERROR: Expected default rated_power 0, got {attrs.get('rated_power')} ****")
            failed = True
        elif attrs.get("plant_id") is not None:  # plant_id is None when not provided
            print(f"**** ERROR: Expected plant_id None, got {attrs.get('plant_id')} ****")
            failed = True
        else:
            print(f"✓ Missing optional fields test passed")

    if not failed:
        print("✓ publish_device_info tests passed")

    return failed


async def test_publish_device_realtime_data_main():
    """
    Test publish_device_realtime_data() - publishing real-time sensor data
    """
    failed = False
    print("\n=== Testing publish_device_realtime_data ===")

    # Test 1: Inverter realtime data publishing
    print("Test 1: Inverter realtime data publishing")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Setup inverter device info
    api.device_info["H1231231932123"] = {"deviceSn": "H1231231932123", "deviceType": 1, "deviceModel": 3, "plantId": "1618699116555534337"}  # Inverter  # X1-Hybrid-G3

    # Setup inverter realtime data
    api.realtime_device_data["H1231231932123"] = {
        "deviceSn": "H1231231932123",
        "acPower1": 1000,
        "acPower2": 1500,
        "acPower3": 500,
        "gridPower": -2500,  # Exporting
        "pvMap": {"pv1Power": 2000, "pv2Power": 1500},
        "totalActivePower": 3000,
        "totalReactivePower": 100,
        "totalYield": 12500.5,
        "deviceStatus": 102,  # Normal
    }

    await api.publish_device_realtime_data()

    # Verify device status sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_device_status"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: Device status sensor not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != "Normal":
        print(f"**** ERROR: Expected status 'Normal', got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    elif api.dashboard_items[sensor_id]["attributes"]["status_value"] != 102:
        print(f"**** ERROR: Expected status_value 102, got {api.dashboard_items[sensor_id]['attributes']['status_value']} ****")
        failed = True
    else:
        print(f"✓ Inverter device status sensor correct")

    # Verify AC power sensor (sum of 3 phases)
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_ac_power"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: AC power sensor not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != 3000:  # 1000+1500+500
        print(f"**** ERROR: Expected AC power 3000, got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter AC power sensor correct")

    # Verify PV power sensor (sum from pvMap)
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_pv_power"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: PV power sensor not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != 3500:  # 2000+1500
        print(f"**** ERROR: Expected PV power 3500, got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter PV power sensor correct")

    # Verify grid power sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_grid_power"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: Grid power sensor not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != -2500:
        print(f"**** ERROR: Expected grid power -2500, got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter grid power sensor correct")

    # Verify total yield sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_H1231231932123_total_yield"
    if sensor_id not in api.dashboard_items:
        print(f"**** ERROR: Total yield sensor not found ****")
        failed = True
    elif api.dashboard_items[sensor_id]["state"] != 12500.5:
        print(f"**** ERROR: Expected total yield 12500.5, got {api.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter total yield sensor correct")

    # Test 2: Battery realtime data publishing
    print("Test 2: Battery realtime data publishing")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    # Setup battery device info
    api2.device_info["TP123456123123"] = {"deviceSn": "TP123456123123", "deviceType": 2, "deviceModel": 0, "plantId": "1618699116555534337"}  # Battery

    # Setup battery realtime data
    api2.realtime_device_data["TP123456123123"] = {"deviceSn": "TP123456123123", "batterySOC": 85, "batteryVoltage": 450.5, "chargeDischargePower": 2500, "batteryCurrent": 5.5, "batteryTemperature": 22.5, "deviceStatus": 1}  # Charging  # Work

    await api2.publish_device_realtime_data()

    # Verify battery status sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_device_status"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Battery status sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != "Work":
        print(f"**** ERROR: Expected status 'Work', got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Battery device status sensor correct")

    # Verify battery SOC sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_battery_soc"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Battery SOC sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != 85:
        print(f"**** ERROR: Expected SOC 85%, got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["attributes"]["unit_of_measurement"] != "%":
        print(f"**** ERROR: Wrong SOC unit ****")
        failed = True
    else:
        print(f"✓ Battery SOC sensor correct")

    # Verify battery voltage sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_battery_voltage"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Battery voltage sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != 450.5:
        print(f"**** ERROR: Expected voltage 450.5V, got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Battery voltage sensor correct")

    # Verify charge/discharge power sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_charge_discharge_power"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Charge/discharge power sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != 2500:
        print(f"**** ERROR: Expected power 2500W, got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Battery charge/discharge power sensor correct")

    # Verify battery current sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_battery_current"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Battery current sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != 5.5:
        print(f"**** ERROR: Expected current 5.5A, got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Battery current sensor correct")

    # Verify battery temperature sensor
    sensor_id = "sensor.predbat_solax_1618699116555534337_TP123456123123_battery_temperature"
    if sensor_id not in api2.dashboard_items:
        print(f"**** ERROR: Battery temperature sensor not found ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["state"] != 22.5:
        print(f"**** ERROR: Expected temperature 22.5°C, got {api2.dashboard_items[sensor_id]['state']} ****")
        failed = True
    elif api2.dashboard_items[sensor_id]["attributes"]["unit_of_measurement"] != "°C":
        print(f"**** ERROR: Wrong temperature unit ****")
        failed = True
    else:
        print(f"✓ Battery temperature sensor correct")

    # Test 3: Inverter with mpptMap instead of pvMap
    print("Test 3: Inverter with mpptMap instead of pvMap")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    api3.device_info["INV002"] = {"deviceSn": "INV002", "deviceType": 1, "deviceModel": 5, "plantId": "plant_test"}

    api3.realtime_device_data["INV002"] = {
        "deviceSn": "INV002",
        "acPower1": 500,
        "acPower2": 500,
        "acPower3": 500,
        "gridPower": 0,
        "mpptMap": {"mppt1Power": 800, "mppt2Power": 700},  # Use mpptMap instead of pvMap
        "totalActivePower": 1500,
        "totalReactivePower": 0,
        "totalYield": 5000.0,
        "deviceStatus": 100,  # Waiting
    }

    await api3.publish_device_realtime_data()

    # Verify PV power calculated from mpptMap
    sensor_id = "sensor.predbat_solax_plant_test_INV002_pv_power"
    if sensor_id not in api3.dashboard_items:
        print(f"**** ERROR: PV power sensor not found ****")
        failed = True
    elif api3.dashboard_items[sensor_id]["state"] != 1500:  # 800+700
        print(f"**** ERROR: Expected PV power 1500 from mpptMap, got {api3.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter mpptMap PV power sensor correct")

    # Test 4: Device with no pvMap or mpptMap
    print("Test 4: Device with no pvMap or mpptMap")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    api4.device_info["INV003"] = {"deviceSn": "INV003", "deviceType": 1, "deviceModel": 1, "plantId": "plant_test"}

    api4.realtime_device_data["INV003"] = {
        "deviceSn": "INV003",
        "acPower1": 100,
        "acPower2": 100,
        "acPower3": 100,
        "gridPower": 300,
        # No pvMap or mpptMap
        "totalActivePower": 300,
        "totalReactivePower": 0,
        "totalYield": 1000.0,
        "deviceStatus": 102,
    }

    await api4.publish_device_realtime_data()

    # Verify PV power defaults to 0
    sensor_id = "sensor.predbat_solax_plant_test_INV003_pv_power"
    if sensor_id not in api4.dashboard_items:
        print(f"**** ERROR: PV power sensor not found ****")
        failed = True
    elif api4.dashboard_items[sensor_id]["state"] != 0:
        print(f"**** ERROR: Expected PV power 0 (no map), got {api4.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Inverter with no PV map defaults to 0")

    # Test 5: Unknown device status codes
    print("Test 5: Unknown device status codes")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    api5.device_info["INV999"] = {"deviceSn": "INV999", "deviceType": 1, "deviceModel": 1, "plantId": "plant_test"}

    api5.realtime_device_data["INV999"] = {"deviceSn": "INV999", "acPower1": 0, "acPower2": 0, "acPower3": 0, "gridPower": 0, "totalActivePower": 0, "totalReactivePower": 0, "totalYield": 0, "deviceStatus": 9999}  # Unknown status

    await api5.publish_device_realtime_data()

    sensor_id = "sensor.predbat_solax_plant_test_INV999_device_status"
    if sensor_id not in api5.dashboard_items:
        print(f"**** ERROR: Device status sensor not found ****")
        failed = True
    elif api5.dashboard_items[sensor_id]["state"] != "Unknown Status":
        print(f"**** ERROR: Expected 'Unknown Status', got {api5.dashboard_items[sensor_id]['state']} ****")
        failed = True
    else:
        print(f"✓ Unknown device status handled correctly")

    # Test 6: Empty realtime_device_data
    print("Test 6: Empty realtime_device_data")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    api6.device_info["TEST001"] = {"deviceSn": "TEST001", "deviceType": 1, "deviceModel": 1, "plantId": "plant_test"}
    # No realtime data
    api6.realtime_device_data = {}

    await api6.publish_device_realtime_data()

    # Should not create any sensors
    if len(api6.dashboard_items) != 0:
        print(f"**** ERROR: Expected no sensors, got {len(api6.dashboard_items)} ****")
        failed = True
    else:
        print(f"✓ Empty realtime_device_data test passed")

    # Test 7: Multiple devices (inverter + battery)
    print("Test 7: Multiple devices (inverter + battery)")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    api7.device_info["INV_MULTI"] = {"deviceSn": "INV_MULTI", "deviceType": 1, "deviceModel": 3, "plantId": "multi_plant"}
    api7.device_info["BAT_MULTI"] = {"deviceSn": "BAT_MULTI", "deviceType": 2, "deviceModel": 0, "plantId": "multi_plant"}

    api7.realtime_device_data["INV_MULTI"] = {"acPower1": 100, "acPower2": 100, "acPower3": 100, "gridPower": -200, "totalActivePower": 300, "totalReactivePower": 0, "totalYield": 500.0, "deviceStatus": 102}
    api7.realtime_device_data["BAT_MULTI"] = {"batterySOC": 50, "batteryVoltage": 400.0, "chargeDischargePower": -1000, "batteryCurrent": -2.5, "batteryTemperature": 20.0, "deviceStatus": 1}

    await api7.publish_device_realtime_data()

    inv_sensor = "sensor.predbat_solax_multi_plant_INV_MULTI_ac_power"
    bat_sensor = "sensor.predbat_solax_multi_plant_BAT_MULTI_battery_soc"

    if inv_sensor not in api7.dashboard_items:
        print(f"**** ERROR: Inverter sensor not found ****")
        failed = True
    elif bat_sensor not in api7.dashboard_items:
        print(f"**** ERROR: Battery sensor not found ****")
        failed = True
    elif api7.dashboard_items[inv_sensor]["state"] != 300:
        print(f"**** ERROR: Wrong inverter AC power ****")
        failed = True
    elif api7.dashboard_items[bat_sensor]["state"] != 50:
        print(f"**** ERROR: Wrong battery SOC ****")
        failed = True
    else:
        print(f"✓ Multiple devices test passed")

    # Test 8: load_power is calculated correctly from inverter + battery data
    # load_power = pv - battery_charge_discharge - grid
    # PV=2000, grid=-500 (importing), battery=1000 (charging) => load = 2000 - 1000 - (-500) = 1500W
    print("Test 8: load_power sensor calculated correctly")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    api8.device_info["INV_LOAD"] = {"deviceSn": "INV_LOAD", "deviceType": 1, "deviceModel": 3, "plantId": "load_plant"}
    api8.device_info["BAT_LOAD"] = {"deviceSn": "BAT_LOAD", "deviceType": 2, "deviceModel": 0, "plantId": "load_plant"}

    api8.realtime_device_data["INV_LOAD"] = {
        "deviceSn": "INV_LOAD",
        "acPower1": 500,
        "acPower2": 0,
        "acPower3": 0,
        "gridPower": -500,  # Importing 500W
        "pvMap": {"pv1Power": 2000},
        "totalActivePower": 500,
        "totalReactivePower": 0,
        "totalYield": 1000.0,
        "deviceStatus": 102,
    }
    api8.realtime_device_data["BAT_LOAD"] = {
        "deviceSn": "BAT_LOAD",
        "batterySOC": 60,
        "batteryVoltage": 400.0,
        "chargeDischargePower": 1000,  # Charging at 1000W
        "batteryCurrent": 2.5,
        "batteryTemperature": 21.0,
        "deviceStatus": 1,
    }

    await api8.publish_device_realtime_data()

    load_sensor = "sensor.predbat_solax_load_plant_INV_LOAD_load_power"
    expected_load = 1500  # 2000 pv - 1000 battery - (-500 grid) = 1500
    if load_sensor not in api8.dashboard_items:
        print(f"**** ERROR: load_power sensor not found (expected {load_sensor}) ****")
        failed = True
    elif api8.dashboard_items[load_sensor]["state"] != expected_load:
        print(f"**** ERROR: Expected load_power {expected_load}W, got {api8.dashboard_items[load_sensor]['state']} ****")
        failed = True
    elif api8.dashboard_items[load_sensor]["attributes"]["unit_of_measurement"] != "W":
        print(f"**** ERROR: Wrong load_power unit_of_measurement ****")
        failed = True
    else:
        print(f"✓ load_power sensor calculated correctly ({expected_load}W)")

    # Test 9: load_power with None battery power (API returns None for chargeDischargePower)
    # load_power should treat None as 0: load = pv - 0 - grid
    print("Test 9: load_power with None chargeDischargePower defaults to 0")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    api9.device_info["INV_NOBAT"] = {"deviceSn": "INV_NOBAT", "deviceType": 1, "deviceModel": 3, "plantId": "nobat_plant"}
    api9.device_info["BAT_NOBAT"] = {"deviceSn": "BAT_NOBAT", "deviceType": 2, "deviceModel": 0, "plantId": "nobat_plant"}

    api9.realtime_device_data["INV_NOBAT"] = {
        "deviceSn": "INV_NOBAT",
        "acPower1": 800,
        "acPower2": 0,
        "acPower3": 0,
        "gridPower": 300,  # Exporting 300W
        "pvMap": {"pv1Power": 1100},
        "totalActivePower": 800,
        "totalReactivePower": 0,
        "totalYield": 500.0,
        "deviceStatus": 102,
    }
    api9.realtime_device_data["BAT_NOBAT"] = {
        "deviceSn": "BAT_NOBAT",
        "batterySOC": 100,
        "batteryVoltage": 400.0,
        "chargeDischargePower": None,  # API returned None
        "batteryCurrent": 0,
        "batteryTemperature": 20.0,
        "deviceStatus": 1,
    }

    await api9.publish_device_realtime_data()

    load_sensor9 = "sensor.predbat_solax_nobat_plant_INV_NOBAT_load_power"
    expected_load9 = 800  # 1100 pv - 0 (None->0) - 300 grid = 800
    if load_sensor9 not in api9.dashboard_items:
        print(f"**** ERROR: load_power sensor not found (expected {load_sensor9}) ****")
        failed = True
    elif api9.dashboard_items[load_sensor9]["state"] != expected_load9:
        print(f"**** ERROR: Expected load_power {expected_load9}W with None battery, got {api9.dashboard_items[load_sensor9]['state']} ****")
        failed = True
    else:
        print(f"✓ load_power with None chargeDischargePower treated as 0 ({expected_load9}W)")

    # Test 10: Multi-inverter plant — PV and grid are aggregated; entity SN uses plant_inverters[0]
    # Plant has two inverters: INV_A (PV=1500W, grid=-200W) and INV_B (PV=500W, grid=-100W)
    # Battery charging at 800W; expected load = (1500+500) - 800 - (-200-100) = 2000 - 800 + 300 = 1500W
    print("Test 10: Multi-inverter plant - PV/grid aggregated, entity tied to first inverter SN")
    api10 = MockSolaxAPI()
    api10.initialize(client_id="test", client_secret="test", region="eu")

    api10.plant_inverters["multi_inv_plant"] = ["INV_A", "INV_B"]
    api10.device_info["INV_A"] = {"deviceSn": "INV_A", "deviceType": 1, "deviceModel": 3, "plantId": "multi_inv_plant"}
    api10.device_info["INV_B"] = {"deviceSn": "INV_B", "deviceType": 1, "deviceModel": 3, "plantId": "multi_inv_plant"}
    api10.device_info["BAT_MULTI"] = {"deviceSn": "BAT_MULTI", "deviceType": 2, "deviceModel": 0, "plantId": "multi_inv_plant"}

    api10.realtime_device_data["INV_A"] = {
        "deviceSn": "INV_A",
        "acPower1": 1300,
        "acPower2": 0,
        "acPower3": 0,
        "gridPower": -200,  # Importing 200W
        "pvMap": {"pv1Power": 1500},
        "totalActivePower": 1300,
        "totalReactivePower": 0,
        "totalYield": 1000.0,
        "deviceStatus": 102,
    }
    api10.realtime_device_data["INV_B"] = {
        "deviceSn": "INV_B",
        "acPower1": 400,
        "acPower2": 0,
        "acPower3": 0,
        "gridPower": -100,  # Importing 100W
        "pvMap": {"pv1Power": 500},
        "totalActivePower": 400,
        "totalReactivePower": 0,
        "totalYield": 500.0,
        "deviceStatus": 102,
    }
    api10.realtime_device_data["BAT_MULTI"] = {
        "deviceSn": "BAT_MULTI",
        "batterySOC": 50,
        "batteryVoltage": 400.0,
        "chargeDischargePower": 800,  # Charging 800W
        "batteryCurrent": 2.0,
        "batteryTemperature": 22.0,
        "deviceStatus": 1,
    }

    await api10.publish_device_realtime_data()

    # Entity must be named after INV_A (plant_inverters[0]), not INV_B
    load_sensor10 = "sensor.predbat_solax_multi_inv_plant_INV_A_load_power"
    wrong_sensor10 = "sensor.predbat_solax_multi_inv_plant_INV_B_load_power"
    expected_load10 = 1500  # (1500+500) pv - 800 battery - (-200-100) grid = 2000 - 800 + 300
    if load_sensor10 not in api10.dashboard_items:
        print(f"**** ERROR: load_power sensor not found (expected {load_sensor10}) ****")
        failed = True
    elif wrong_sensor10 in api10.dashboard_items:
        print(f"**** ERROR: load_power incorrectly published under second inverter SN {wrong_sensor10} ****")
        failed = True
    elif api10.dashboard_items[load_sensor10]["state"] != expected_load10:
        print(f"**** ERROR: Expected aggregated load_power {expected_load10}W, got {api10.dashboard_items[load_sensor10]['state']} ****")
        failed = True
    else:
        print(f"✓ Multi-inverter load_power aggregated correctly ({expected_load10}W) and tied to first inverter SN")

    # The plant PV and grid power cover every inverter, not just the first one in the plant
    plant_pv_sensor10 = "sensor.predbat_solax_multi_inv_plant_pv_power"
    plant_grid_sensor10 = "sensor.predbat_solax_multi_inv_plant_grid_power"
    if api10.dashboard_items.get(plant_pv_sensor10, {}).get("state") != 2000:
        print(f"**** ERROR: Expected plant pv_power 2000W summed over both inverters, got {api10.dashboard_items.get(plant_pv_sensor10)} ****")
        failed = True
    elif api10.dashboard_items.get(plant_grid_sensor10, {}).get("state") != -300:
        print(f"**** ERROR: Expected plant grid_power -300W summed over both inverters, got {api10.dashboard_items.get(plant_grid_sensor10)} ****")
        failed = True
    else:
        print("✓ Multi-inverter plant pv_power and grid_power summed over both inverters")

    # A failed inverter read holds the plant powers, a sum with one inverter missing would under-read
    api10.realtime_device_failed.add("INV_B")
    api10.realtime_device_data["INV_A"]["pvMap"] = {"pv1Power": 900}
    await api10.publish_device_realtime_data()
    if api10.dashboard_items[plant_pv_sensor10]["state"] != 2000 or api10.dashboard_items[plant_grid_sensor10]["state"] != -300:
        print(f"**** ERROR: Plant pv_power/grid_power should be held when an inverter failed its read, got {api10.dashboard_items[plant_pv_sensor10]['state']}/{api10.dashboard_items[plant_grid_sensor10]['state']} ****")
        failed = True
    else:
        print("✓ Plant pv_power and grid_power held when an inverter failed its read")

    # Republished on the next good read
    # An offline inverter is not expected to answer, so it counts as 0W rather than holding the plant
    api10.device_info["INV_B"]["onlineStatus"] = 0
    await api10.publish_device_realtime_data()
    if api10.dashboard_items[plant_pv_sensor10]["state"] != 900 or api10.dashboard_items[plant_grid_sensor10]["state"] != -200:
        print(f"**** ERROR: Plant pv_power/grid_power should be 900/-200 with the offline inverter counted as 0, got {api10.dashboard_items[plant_pv_sensor10]['state']}/{api10.dashboard_items[plant_grid_sensor10]['state']} ****")
        failed = True
    else:
        print("✓ Offline inverter counted as 0W in the plant pv_power and grid_power")
    api10.device_info["INV_B"]["onlineStatus"] = 1

    api10.realtime_device_failed.discard("INV_B")
    await api10.publish_device_realtime_data()
    if api10.dashboard_items[plant_pv_sensor10]["state"] != 1400:
        print(f"**** ERROR: Expected plant pv_power 1400W after the inverter recovered, got {api10.dashboard_items[plant_pv_sensor10]['state']} ****")
        failed = True
    else:
        print("✓ Plant pv_power republished once every inverter is read again")

    # The plant powers are held for a plant ID that is changed for the entity names too
    api10c = MockSolaxAPI()
    api10c.initialize(client_id="test", client_secret="test", region="eu")
    api10c.plant_inverters["Plant A"] = ["INV_C", "INV_D"]
    api10c.device_info["INV_C"] = {"deviceSn": "INV_C", "deviceType": 1, "deviceModel": 3, "plantId": "Plant A"}
    api10c.device_info["INV_D"] = {"deviceSn": "INV_D", "deviceType": 1, "deviceModel": 3, "plantId": "Plant A"}
    api10c.realtime_device_data["INV_C"] = {"deviceSn": "INV_C", "gridPower": -200, "pvMap": {"pv1Power": 1500}, "deviceStatus": 102}
    api10c.realtime_device_failed.add("INV_D")
    await api10c.publish_device_realtime_data()
    if "sensor.predbat_solax_plant_a_pv_power" in api10c.dashboard_items:
        print(f"**** ERROR: Plant pv_power should be held while an inverter is unread, got {api10c.dashboard_items['sensor.predbat_solax_plant_a_pv_power']['state']} ****")
        failed = True
    elif "sensor.predbat_solax_plant_a_INV_C_load_power" not in api10c.dashboard_items:
        print("**** ERROR: load_power should still be published under the plant's first inverter ****")
        failed = True
    else:
        print("✓ Plant pv_power held for a plant ID that is changed for the entity names")

    # Test 11: Battery SOH sensor published correctly, including zero-SOH guard and aggregate
    print("Test 11: Battery SOH sensor published correctly")
    api11 = MockSolaxAPI()
    api11.initialize(client_id="test", client_secret="test", region="eu")

    api11.device_info["BAT_SOH"] = {"deviceSn": "BAT_SOH", "deviceType": 2, "deviceModel": 0, "plantId": "soh_plant"}
    api11.device_info["INV_SOH"] = {"deviceSn": "INV_SOH", "deviceType": 1, "deviceModel": 3, "plantId": "soh_plant"}
    api11.plant_inverters["soh_plant"] = ["INV_SOH"]
    api11.realtime_device_data["INV_SOH"] = {"acPower1": 0, "acPower2": 0, "acPower3": 0, "gridPower": 0, "totalActivePower": 0, "totalReactivePower": 0, "totalYield": 0.0, "deviceStatus": 102}
    api11.realtime_device_data["BAT_SOH"] = {"batterySOC": 70, "batterySOH": 92, "batteryVoltage": 400.0, "chargeDischargePower": 0, "batteryCurrent": 0.0, "batteryTemperature": 20.0, "deviceStatus": 0}

    await api11.publish_device_realtime_data()

    soh_sensor = "sensor.predbat_solax_soh_plant_BAT_SOH_battery_soh"
    if soh_sensor not in api11.dashboard_items:
        print(f"**** ERROR: Per-device battery_soh sensor not found ****")
        failed = True
    elif abs(api11.dashboard_items[soh_sensor]["state"] - 0.92) > 0.0001:
        print(f"**** ERROR: Expected battery_soh 0.92, got {api11.dashboard_items[soh_sensor]['state']} ****")
        failed = True
    elif api11.dashboard_items[soh_sensor]["attributes"]["unit_of_measurement"] != "*":
        print(f"**** ERROR: Wrong battery_soh unit ****")
        failed = True
    else:
        print(f"✓ Per-device battery_soh sensor correct (0.92)")

    # Per-inverter aggregate SOH sensor (updated in second pass)
    agg_soh_sensor = "sensor.predbat_solax_soh_plant_INV_SOH_battery_soh"
    if agg_soh_sensor not in api11.dashboard_items:
        print(f"**** ERROR: Aggregate battery_soh sensor not found ****")
        failed = True
    elif abs(api11.dashboard_items[agg_soh_sensor]["state"] - 0.92) > 0.0001:
        print(f"**** ERROR: Expected aggregate battery_soh 0.92, got {api11.dashboard_items[agg_soh_sensor]['state']} ****")
        failed = True
    else:
        print(f"✓ Aggregate battery_soh sensor correct (0.92)")

    # Verify batterySOH=0 is treated as 1.0 (guard against bad API data)
    api11b = MockSolaxAPI()
    api11b.initialize(client_id="test", client_secret="test", region="eu")
    api11b.device_info["BAT_ZERO_SOH"] = {"deviceSn": "BAT_ZERO_SOH", "deviceType": 2, "deviceModel": 0, "plantId": "zero_soh_plant"}
    api11b.device_info["INV_ZERO_SOH"] = {"deviceSn": "INV_ZERO_SOH", "deviceType": 1, "deviceModel": 3, "plantId": "zero_soh_plant"}
    api11b.plant_inverters["zero_soh_plant"] = ["INV_ZERO_SOH"]
    api11b.realtime_device_data["INV_ZERO_SOH"] = {"acPower1": 0, "acPower2": 0, "acPower3": 0, "gridPower": 0, "totalActivePower": 0, "totalReactivePower": 0, "totalYield": 0.0, "deviceStatus": 102}
    api11b.realtime_device_data["BAT_ZERO_SOH"] = {"batterySOC": 50, "batterySOH": 0, "batteryVoltage": 400.0, "chargeDischargePower": 0, "batteryCurrent": 0.0, "batteryTemperature": 20.0, "deviceStatus": 0}

    await api11b.publish_device_realtime_data()

    zero_soh_sensor = "sensor.predbat_solax_zero_soh_plant_BAT_ZERO_SOH_battery_soh"
    if zero_soh_sensor not in api11b.dashboard_items:
        print(f"**** ERROR: Zero-SOH battery_soh sensor not found ****")
        failed = True
    elif api11b.dashboard_items[zero_soh_sensor]["state"] != 1.0:
        print(f"**** ERROR: Expected battery_soh 1.0 for batterySOH=0, got {api11b.dashboard_items[zero_soh_sensor]['state']} ****")
        failed = True
    else:
        print(f"✓ batterySOH=0 correctly guarded to 1.0")

    if not failed:
        print("✓ publish_device_realtime_data tests passed")

    return failed


def battery_power_fixture():
    """A residential hybrid and a separate PV inverter, with no battery ratedPower."""
    api = MockSolaxAPI()
    api.plant_info = [{"plantId": "plant1", "batteryCapacity": 12.0}]
    api.plant_inverters = {"plant1": ["HYBRID", "PV"]}
    api.plant_batteries = {"plant1": ["BATTERY"]}
    api.device_info = {
        "HYBRID": {"deviceSn": "HYBRID", "plantId": "plant1", "deviceType": 1, "deviceModel": 15, "ratedPower": 3.68},
        "PV": {"deviceSn": "PV", "plantId": "plant1", "deviceType": 1, "deviceModel": 4, "ratedPower": 3.68},
        "BATTERY": {"deviceSn": "BATTERY", "plantId": "plant1", "deviceType": 2, "ratedCapacity": 12.0},
    }
    api.realtime_device_data["BATTERY"] = {"batterySOC": 50, "batteryRemainings": 6.0}
    return api


async def test_battery_power_models_main():
    """Exclude known PV-only models without losing explicit ratings or multiple battery inverters."""
    print("Test: SolaX battery capability on mixed plants")
    api = battery_power_fixture()
    assert api.get_max_power_battery("plant1") == 3680, "PV-only inverter must not increase battery capability"
    assert api.get_max_power_inverter("plant1") == 7360, "Aggregate inverter capability must still include PV"

    for rating in (0, "0", None, "invalid", -1, float("nan"), float("inf")):
        api.device_info["BATTERY"]["ratedPower"] = rating
        assert api.get_max_power_battery("plant1") == 3680, f"Unusable battery rating {rating} must use the filtered fallback"
    for model in (4, 16, 18, 22, 26, 27, 28, 29, 44, "4"):
        api.device_info["PV"]["deviceModel"] = model
        assert api.get_max_power_battery("plant1") == 3680, f"Residential PV-only model {model} must be excluded"

    # Device model numbers are scoped to businessType, so commercial model 4 must not be excluded.
    api.device_info["PV"].update(deviceModel=4, businessType=4)
    assert api.get_max_power_battery("plant1") == 7360, "Residential model classification must not apply to commercial devices"
    api.device_info["PV"].pop("businessType")
    for model in (None, 999, "unknown"):
        api.device_info["PV"]["deviceModel"] = model
        assert api.get_max_power_battery("plant1") == 7360, "Unknown models retain the existing inverter fallback"
    api.device_info["PV"].pop("deviceModel")
    assert api.get_max_power_battery("plant1") == 7360, "Missing model metadata retains the existing inverter fallback"

    api = battery_power_fixture()
    for model in (14, 9):  # Another hybrid, or an AC-coupled battery inverter.
        api.device_info["SECOND"] = {"deviceModel": model, "ratedPower": 5.0}
        api.plant_inverters["plant1"] = ["HYBRID", "SECOND", "PV"]
        assert api.get_max_power_battery("plant1") == 8680, "Multiple battery inverters must retain their aggregate capability"
        assert api.get_max_power_inverter("plant1") == 12360

    api.device_info["BATTERY"]["ratedPower"] = "2.5"
    api.device_info["BATTERY2"] = {"ratedPower": 4.0}
    api.plant_batteries["plant1"].append("BATTERY2")
    assert api.get_max_power_battery("plant1") == 6500, "Explicit battery ratings take precedence over inverter ratings"
    api.device_info["BATTERY2"]["ratedPower"] = None
    assert api.get_max_power_battery("plant1") == 2500, "A valid battery rating must survive another battery's missing rating"
    api.device_info["BATTERY"]["ratedPower"] = 15
    assert api.get_max_power_battery("plant1") == 15000
    assert api.control_info("plant1", "charge", "rate")[7] == 12360, "AC controls must retain the aggregate inverter ceiling"

    api = battery_power_fixture()
    api.plant_inverters["plant1"] = ["HYBRID"]
    api.device_info["HYBRID"].pop("deviceModel")
    assert api.get_max_power_battery("plant1") == 3680, "Single inverter fallback must still work without model metadata"
    for rating in (None, 0, "invalid", -1, float("nan"), float("inf")):
        api.device_info["HYBRID"]["ratedPower"] = rating
        assert api.get_max_power_battery("plant1") == 0, f"Unusable inverter rating {rating} must not create battery capability"
    api.plant_inverters["plant1"] = ["PV"]
    assert api.get_max_power_battery("plant1") == 0, "PV-only plant must not create battery capability"
    assert api.get_max_power_battery("missing") == 0
    return False


async def test_battery_power_config_main(my_predbat):
    """Carry corrected watts through discovery, sensors, automatic configuration and control defaults."""
    print("Test: SolaX battery capability reaches automatic configuration and controls")
    api = battery_power_fixture()
    inverters = [api.device_info[sn] for sn in api.plant_inverters["plant1"]]
    batteries = [api.device_info["BATTERY"]]
    with patch.object(api, "fetch_paginated_data", new=AsyncMock(side_effect=[inverters, batteries])):
        await api.query_device_info("plant1", 1)
        await api.query_device_info("plant1", 2)
    assert api.device_info["PV"]["businessType"] == 1, "Discovery must retain the model namespace"

    await api.publish_plant_info()
    _apply_legacy(api)
    battery_sensor = "sensor.predbat_solax_plant1_battery_max_power"
    inverter_sensor = "sensor.predbat_solax_plant1_inverter_max_power"
    assert api.args["battery_rate_max"] == [battery_sensor]
    assert api.args["inverter_limit"] == [inverter_sensor]
    assert api.dashboard_items[battery_sensor]["state"] == 3680
    assert api.dashboard_items[inverter_sensor]["state"] == 7360
    assert api.dashboard_items[battery_sensor]["attributes"]["unit_of_measurement"] == "W"

    saved_args = copy.deepcopy(my_predbat.args)
    saved_items = copy.deepcopy(my_predbat.ha_interface.dummy_items)
    try:
        for key in ("inverter_limit_charge", "inverter_limit_charge_dc", "inverter_limit_discharge", "inverter_limit_export", "inverter_limit_override"):
            my_predbat.args.pop(key, None)
        my_predbat.args.update(api.args)
        for entity_id, item in api.dashboard_items.items():
            my_predbat.ha_interface.dummy_items[entity_id] = {"state": item["state"], **item["attributes"]}
        inv = Inverter(my_predbat, 0, quiet=True)
        assert inv.battery_rate_max_raw == 3680
        for rate in (inv.battery_rate_max_charge, inv.battery_rate_max_charge_dc, inv.battery_rate_max_discharge, inv.battery_rate_max_export):
            assert round(rate * MINUTE_WATT) == 3680, "The model must use 3.68 kW battery limits"
        assert round(inv.inverter_limit * MINUTE_WATT) == 7360
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)

    # Fetching controls on a new installation must use the battery ceiling, not the PV total.
    await api.fetch_controls("plant1")
    for direction in ("charge", "export"):
        info = api.control_info("plant1", direction, "rate")
        assert info[4] == "W" and info[5] == 3680 and info[7] == 3680
        assert api.controls["plant1"][direction]["rate"] == 3680

    # A saved rate from before the correction is also clamped when controls are refreshed.
    api.dashboard_items["number.predbat_solax_plant1_battery_schedule_charge_rate"] = {"state": 7360, "attributes": {}}
    await api.fetch_controls("plant1")
    assert api.controls["plant1"]["charge"]["rate"] == 3680

    for direction, target, expected_power in (("charge", 100, 3680), ("export", 10, -3680)):
        api.controls["plant1"]["charge"]["enable"] = False
        api.controls["plant1"]["export"]["enable"] = False
        api.controls["plant1"][direction].update(enable=True, start_time="00:00:00", end_time="00:00:00", target_soc=target)
        with patch.object(api, "set_default_work_mode", new=AsyncMock(return_value=True)), patch.object(api, "soc_target_control_mode", new=AsyncMock(return_value=True)) as command:
            await api.apply_controls("plant1")
        assert command.call_args.kwargs["charge_discharge_power"] == expected_power

    # Commercial discovery uses another model namespace, even when a response omits businessType.
    with patch.object(api, "fetch_paginated_data", new=AsyncMock(return_value=[{"deviceSn": "COMMERCIAL", "deviceModel": 4, "ratedPower": 50}])):
        await api.query_device_info("commercial", 1, business_type=4)
    assert api.device_info["COMMERCIAL"]["businessType"] == 4
    assert api.get_max_power_battery("commercial") == 50000
    return False


async def test_helper_methods_main():
    """
    Test helper methods: get_max_power_*(), get_current_soc_*(), get_battery_temperature()
    """
    failed = False
    print("\n=== Testing helper methods ===")

    # Test 1: get_max_power_inverter - single inverter
    print("Test 1: get_max_power_inverter - single inverter")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    api.plant_inverters["plant1"] = ["INV001"]
    api.device_info["INV001"] = {"ratedPower": 10.0}  # 10 kW

    result = api.get_max_power_inverter("plant1")
    if result != 10000:  # Should be in Watts
        print(f"**** ERROR: Expected 10000W, got {result}W ****")
        failed = True
    else:
        print(f"✓ Single inverter power calculation correct (10000W)")

    # Test 2: get_max_power_inverter - multiple inverters
    print("Test 2: get_max_power_inverter - multiple inverters")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    api2.plant_inverters["plant2"] = ["INV001", "INV002", "INV003"]
    api2.device_info["INV001"] = {"ratedPower": 5.0}
    api2.device_info["INV002"] = {"ratedPower": 10.0}
    api2.device_info["INV003"] = {"ratedPower": 8.5}

    result2 = api2.get_max_power_inverter("plant2")
    if result2 != 23500:  # 5000 + 10000 + 8500
        print(f"**** ERROR: Expected 23500W, got {result2}W ****")
        failed = True
    else:
        print(f"✓ Multiple inverter power calculation correct (23500W)")

    # Test 3: get_max_power_inverter - no inverters
    print("Test 3: get_max_power_inverter - no inverters")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    result3 = api3.get_max_power_inverter("nonexistent_plant")
    if result3 != 0:
        print(f"**** ERROR: Expected 0W for no inverters, got {result3}W ****")
        failed = True
    else:
        print(f"✓ No inverters returns 0W")

    # Test 4: get_max_power_battery - single battery
    print("Test 4: get_max_power_battery - single battery")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    api4.plant_batteries["plant4"] = ["BAT001"]
    api4.device_info["BAT001"] = {"ratedPower": 5.0}  # 5 kW

    result4 = api4.get_max_power_battery("plant4")
    if result4 != 5000:
        print(f"**** ERROR: Expected 5000W, got {result4}W ****")
        failed = True
    else:
        print(f"✓ Single battery power calculation correct (5000W)")

    # Test 5: get_max_power_battery - multiple batteries
    print("Test 5: get_max_power_battery - multiple batteries")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    api5.plant_batteries["plant5"] = ["BAT001", "BAT002"]
    api5.device_info["BAT001"] = {"ratedPower": 5.0}
    api5.device_info["BAT002"] = {"ratedPower": 5.0}

    result5 = api5.get_max_power_battery("plant5")
    if result5 != 10000:  # 5000 + 5000
        print(f"**** ERROR: Expected 10000W, got {result5}W ****")
        failed = True
    else:
        print(f"✓ Multiple battery power calculation correct (10000W)")

    # Test 6: get_max_power_battery - fallback to inverter power
    print("Test 6: get_max_power_battery - fallback to inverter power")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    api6.plant_inverters["plant6"] = ["INV001"]
    api6.device_info["INV001"] = {"ratedPower": 12.0}
    # No batteries defined

    result6 = api6.get_max_power_battery("plant6")
    if result6 != 12000:  # Falls back to inverter power
        print(f"**** ERROR: Expected 12000W (inverter fallback), got {result6}W ****")
        failed = True
    else:
        print(f"✓ Battery power fallback to inverter correct (12000W)")

    # Test 7: get_max_soc_battery
    print("Test 7: get_max_soc_battery")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    api7.plant_info = [{"plantId": "plant7", "batteryCapacity": 15.0}, {"plantId": "other_plant", "batteryCapacity": 20.0}]

    result7 = api7.get_max_soc_battery("plant7")
    if result7 != 15.0:
        print(f"**** ERROR: Expected 15.0 kWh, got {result7} kWh ****")
        failed = True
    else:
        print(f"✓ Max SOC battery correct (15.0 kWh)")

    # Test 8: get_current_soc_battery_kwh - single battery
    print("Test 8: get_current_soc_battery_kwh - single battery")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    api8.plant_batteries["plant8"] = ["BAT001"]
    api8.plant_info = [{"plantId": "plant8", "batteryCapacity": 15.0}]
    api8.realtime_device_data["BAT001"] = {"batterySOC": 75, "batteryRemainings": 11.25}  # 75%

    result8, result8_max = api8.get_current_soc_battery_kwh("plant8")
    expected8 = 75 * 15.0 / 100.0  # 11.25 kWh
    if abs(result8 - expected8) > 0.01:
        print(f"**** ERROR: Expected {expected8} kWh, got {result8} kWh ****")
        failed = True
    else:
        print(f"✓ Single battery current SOC correct (11.25 kWh)")

    # Test 9: get_current_soc_battery_kwh - multiple batteries (average)
    print("Test 9: get_current_soc_battery_kwh - multiple batteries (average)")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    api9.plant_batteries["plant9"] = ["BAT001", "BAT002"]
    api9.plant_info = [{"plantId": "plant9", "batteryCapacity": 20.0}]
    api9.realtime_device_data["BAT001"] = {"batterySOC": 80, "batteryRemainings": 0.8 * 20.0 / 2}  # 80%
    api9.realtime_device_data["BAT002"] = {"batterySOC": 60, "batteryRemainings": 0.6 * 20.0 / 2}  # 60%

    result9, result9_max = api9.get_current_soc_battery_kwh("plant9")
    expected9 = ((80 + 60) / 2) * 20.0 / 100.0  # Average 70%, then to kWh = 14.0
    if abs(result9 - expected9) > 0.01:
        print(f"**** ERROR: Expected {expected9} kWh, got {result9} kWh ****")
        failed = True
    else:
        print(f"✓ Multiple battery current SOC average correct (14.0 kWh)")

    # Test 10: get_current_soc_battery_kwh - no batteries
    print("Test 10: get_current_soc_battery_kwh - no batteries")
    api10 = MockSolaxAPI()
    api10.initialize(client_id="test", client_secret="test", region="eu")

    result10, result10_max = api10.get_current_soc_battery_kwh("plant10")
    if result10 != 0:
        print(f"**** ERROR: Expected 0 kWh for no batteries, got {result10} kWh ****")
        failed = True
    else:
        print(f"✓ No batteries returns 0 kWh")

    # Test 11: get_battery_temperature - single battery
    print("Test 11: get_battery_temperature - single battery")
    api11 = MockSolaxAPI()
    api11.initialize(client_id="test", client_secret="test", region="eu")

    api11.plant_batteries["plant11"] = ["BAT001"]
    api11.realtime_device_data["BAT001"] = {"batteryTemperature": 22.5}

    result11 = api11.get_battery_temperature("plant11")
    if result11 != 22.5:
        print(f"**** ERROR: Expected 22.5°C, got {result11}°C ****")
        failed = True
    else:
        print(f"✓ Single battery temperature correct (22.5°C)")

    # Test 12: get_battery_temperature - multiple batteries (minimum)
    print("Test 12: get_battery_temperature - multiple batteries (minimum)")
    api12 = MockSolaxAPI()
    api12.initialize(client_id="test", client_secret="test", region="eu")

    api12.plant_batteries["plant12"] = ["BAT001", "BAT002", "BAT003"]
    api12.realtime_device_data["BAT001"] = {"batteryTemperature": 25.0}
    api12.realtime_device_data["BAT002"] = {"batteryTemperature": 18.5}  # Minimum
    api12.realtime_device_data["BAT003"] = {"batteryTemperature": 22.0}

    result12 = api12.get_battery_temperature("plant12")
    if result12 != 18.5:
        print(f"**** ERROR: Expected minimum temperature 18.5°C, got {result12}°C ****")
        failed = True
    else:
        print(f"✓ Multiple battery temperature minimum correct (18.5°C)")

    # Test 13: get_battery_temperature - no temperature data
    print("Test 13: get_battery_temperature - no temperature data")
    api13 = MockSolaxAPI()
    api13.initialize(client_id="test", client_secret="test", region="eu")

    api13.plant_batteries["plant13"] = ["BAT001"]
    api13.realtime_device_data["BAT001"] = {}  # No temperature field

    result13 = api13.get_battery_temperature("plant13")
    if result13 is not None:
        print(f"**** ERROR: Expected None for no temperature data, got {result13}°C ****")
        failed = True
    else:
        print(f"✓ No temperature data returns None")

    # Test 14: get_charge_discharge_power_battery - single battery
    print("Test 14: get_charge_discharge_power_battery - single battery")
    api14 = MockSolaxAPI()
    api14.initialize(client_id="test", client_secret="test", region="eu")

    api14.plant_batteries["plant14"] = ["BAT001"]
    api14.realtime_device_data["BAT001"] = {"chargeDischargePower": 2500}  # Charging

    result14 = api14.get_charge_discharge_power_battery("plant14")
    if result14 != 2500:
        print(f"**** ERROR: Expected 2500W, got {result14}W ****")
        failed = True
    else:
        print(f"✓ Single battery charge/discharge power correct (2500W)")

    # Test 15: get_charge_discharge_power_battery - multiple batteries (sum)
    print("Test 15: get_charge_discharge_power_battery - multiple batteries (sum)")
    api15 = MockSolaxAPI()
    api15.initialize(client_id="test", client_secret="test", region="eu")

    api15.plant_batteries["plant15"] = ["BAT001", "BAT002"]
    api15.realtime_device_data["BAT001"] = {"chargeDischargePower": 1500}
    api15.realtime_device_data["BAT002"] = {"chargeDischargePower": -2000}  # Discharging

    result15 = api15.get_charge_discharge_power_battery("plant15")
    if result15 != -500:  # 1500 + (-2000) = -500
        print(f"**** ERROR: Expected -500W, got {result15}W ****")
        failed = True
    else:
        print(f"✓ Multiple battery charge/discharge power sum correct (-500W)")

    # Test 16: get_charge_discharge_power_battery - one battery reports null power
    print("Test 16: get_charge_discharge_power_battery - one battery reports null power")
    api16 = MockSolaxAPI()
    api16.initialize(client_id="test", client_secret="test", region="eu")

    api16.plant_batteries["plant16"] = ["BAT001", "BAT002"]
    api16.realtime_device_data["BAT001"] = {"chargeDischargePower": 1500}
    api16.realtime_device_data["BAT002"] = {"chargeDischargePower": None}  # SolaX returns an explicit null

    try:
        result16 = api16.get_charge_discharge_power_battery("plant16")
    except TypeError as e:
        result16 = f"TypeError: {e}"
    if result16 != 1500:
        print(f"**** ERROR: Expected 1500W with a null battery treated as 0, got {result16} ****")
        failed = True
    else:
        print(f"✓ Null battery charge/discharge power treated as 0 (1500W)")

    # Test 17: get_current_soc_battery_kwh - null SOC/remainings behave like missing fields
    print("Test 17: get_current_soc_battery_kwh - null SOC/remainings behave like missing fields")
    api17 = MockSolaxAPI()
    api17.initialize(client_id="test", client_secret="test", region="eu")

    api17.plant_batteries["plant17"] = ["BAT001", "BAT002"]
    api17.realtime_device_data["BAT001"] = {"batterySOC": 80, "batteryRemainings": 8.0}
    api17.realtime_device_data["BAT002"] = {}
    expected17 = api17.get_current_soc_battery_kwh("plant17")
    api17.realtime_device_data["BAT002"] = {"batterySOC": None, "batteryRemainings": None}

    try:
        result17 = api17.get_current_soc_battery_kwh("plant17")
    except TypeError as e:
        result17 = f"TypeError: {e}"
    if result17 != expected17:
        print(f"**** ERROR: Expected {expected17} with null SOC/remainings, got {result17} ****")
        failed = True
    else:
        print(f"✓ Null SOC/remainings match the missing-field result {expected17}")

    # Test 18: get_battery_temperature - null temperature behaves like a missing field
    print("Test 18: get_battery_temperature - null temperature behaves like a missing field")
    api18 = MockSolaxAPI()
    api18.initialize(client_id="test", client_secret="test", region="eu")

    api18.plant_batteries["plant18"] = ["BAT001", "BAT002"]
    api18.realtime_device_data["BAT001"] = {"batteryTemperature": 20.0}
    api18.realtime_device_data["BAT002"] = {"batteryTemperature": None}

    try:
        result18 = api18.get_battery_temperature("plant18")
    except TypeError as e:
        result18 = f"TypeError: {e}"
    if result18 != 20.0:
        print(f"**** ERROR: Expected 20.0°C with a null battery temperature, got {result18} ****")
        failed = True
    else:
        print(f"✓ Null battery temperature skipped (20.0°C)")

    if not failed:
        print("✓ helper methods tests passed")

    return failed


async def test_automatic_config_main():
    """
    Test automatic_config() - First-time setup flow
    """
    failed = False
    print("\n=== Testing automatic_config ===")

    # Test 1: Single plant with inverter and battery
    print("Test 1: Single plant with inverter and battery")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Set up plant with inverter and battery
    api.plant_inverters["plant1"] = ["INV001"]
    api.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "plant1", "ratedPower": 10.0}
    api.device_info["BAT001"] = {"deviceSn": "BAT001", "deviceType": 2, "plantId": "plant1", "ratedPower": 5.0}
    api.plant_batteries["plant1"] = ["BAT001"]

    _apply_legacy(api)

    # Verify configuration
    if api.get_arg("num_inverters") != 1:
        print(f"**** ERROR: Expected num_inverters=1, got {api.get_arg('num_inverters')} ****")
        failed = True
    elif api.get_arg("inverter_type") != ["SolaxCloud"]:
        print(f"**** ERROR: Expected inverter_type=['SolaxCloud'], got {api.get_arg('inverter_type')} ****")
        failed = True
    elif api.get_arg("load_today") != ["sensor.predbat_solax_plant1_total_load"]:
        print(f"**** ERROR: load_today config incorrect ****")
        failed = True
    elif api.get_arg("pv_today") != ["sensor.predbat_solax_plant1_pv_yield"]:
        print(f"**** ERROR: pv_today should use the PV yield built from the inverters, got {api.get_arg('pv_today')} ****")
        failed = True
    elif api.get_arg("pv_power") != ["sensor.predbat_solax_plant1_pv_power"]:
        print(f"**** ERROR: pv_power should use the plant PV power summed over the inverters, got {api.get_arg('pv_power')} ****")
        failed = True
    elif api.get_arg("grid_power") != ["sensor.predbat_solax_plant1_grid_power"]:
        print(f"**** ERROR: grid_power should use the plant grid power summed over the inverters, got {api.get_arg('grid_power')} ****")
        failed = True
    elif api.get_arg("battery_scaling") != ["sensor.predbat_solax_plant1_INV001_battery_soh"]:
        print(f"**** ERROR: battery_scaling not set to SOH sensor, got {api.get_arg('battery_scaling')} ****")
        failed = True
    elif api.get_arg("battery_min_soc") != [SOLAX_MIN_RESERVE_PERCENT]:
        print(f"**** ERROR: battery_min_soc should be [{SOLAX_MIN_RESERVE_PERCENT}] so Predbat's reserve logic never targets below what SolaX allows, got {api.get_arg('battery_min_soc')} ****")
        failed = True
    else:
        print(f"✓ Single plant configuration correct")

    # Test 2: Multiple plants with inverters and batteries
    print("Test 2: Multiple plants with inverters and batteries")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    # Set up 2 plants
    api2.plant_inverters["plant_a"] = ["INV_A1", "INV_A2"]
    api2.plant_inverters["plant_b"] = ["INV_B1"]
    api2.device_info["INV_A1"] = {"deviceSn": "INV_A1", "deviceType": 1, "plantId": "plant_a"}
    api2.device_info["INV_A2"] = {"deviceSn": "INV_A2", "deviceType": 1, "plantId": "plant_a"}
    api2.device_info["BAT_A1"] = {"deviceSn": "BAT_A1", "deviceType": 2, "plantId": "plant_a"}
    api2.device_info["INV_B1"] = {"deviceSn": "INV_B1", "deviceType": 1, "plantId": "plant_b"}
    api2.device_info["BAT_B1"] = {"deviceSn": "BAT_B1", "deviceType": 2, "plantId": "plant_b"}
    api2.plant_batteries["plant_a"] = ["BAT_A1"]
    api2.plant_batteries["plant_b"] = ["BAT_B1"]

    _apply_legacy(api2)

    if api2.get_arg("num_inverters") != 2:
        print(f"**** ERROR: Expected num_inverters=2, got {api2.get_arg('num_inverters')} ****")
        failed = True
    elif api2.get_arg("inverter_type") != ["SolaxCloud", "SolaxCloud"]:
        print(f"**** ERROR: Expected 2 SolaxCloud inverters ****")
        failed = True
    elif api2.get_arg("battery_min_soc") != [SOLAX_MIN_RESERVE_PERCENT, SOLAX_MIN_RESERVE_PERCENT]:
        print(f"**** ERROR: battery_min_soc should have one entry per plant, got {api2.get_arg('battery_min_soc')} ****")
        failed = True
    else:
        print(f"✓ Multiple plant configuration correct")

    # Test 3: Plant with inverter but no battery (should be skipped)
    print("Test 3: Plant with inverter but no battery (should be skipped)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    api3.plant_inverters["plant_no_bat"] = ["INV001"]
    api3.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "plant_no_bat"}
    # No battery

    api3.plant_inverters["plant_with_bat"] = ["INV002"]
    api3.device_info["INV002"] = {"deviceSn": "INV002", "deviceType": 1, "plantId": "plant_with_bat"}
    api3.device_info["BAT002"] = {"deviceSn": "BAT002", "deviceType": 2, "plantId": "plant_with_bat"}
    api3.plant_batteries["plant_with_bat"] = ["BAT002"]

    _apply_legacy(api3)

    # Should only configure the plant with battery
    if api3.get_arg("num_inverters") != 1:
        print(f"**** ERROR: Expected num_inverters=1 (only plant with battery), got {api3.get_arg('num_inverters')} ****")
        failed = True
    else:
        print(f"✓ Plant without battery correctly skipped")

    # Test 4: No plants with both inverter and battery (nothing to bind)
    print("Test 4: No plants with both inverter and battery (nothing to bind)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    api4.plant_inverters["plant_only_inv"] = ["INV001"]
    api4.device_info["INV001"] = {"deviceSn": "INV001", "deviceType": 1, "plantId": "plant_only_inv"}

    if api4._legacy_bindings() != {}:
        print(f"**** ERROR: Expected no bindings for no valid plants, got {api4._legacy_bindings()} ****")
        failed = True
    else:
        print(f"✓ No bindings for no valid plants")

    # Test 5: Verify entity name generation
    print("Test 5: Verify entity name generation")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    api5.plant_inverters["Test_Plant_123"] = ["INV_ABC"]
    api5.device_info["INV_ABC"] = {"deviceSn": "INV_ABC", "deviceType": 1, "plantId": "Test_Plant_123"}
    api5.device_info["BAT_ABC"] = {"deviceSn": "BAT_ABC", "deviceType": 2, "plantId": "Test_Plant_123"}
    api5.plant_batteries["Test_Plant_123"] = ["BAT_ABC"]

    _apply_legacy(api5)

    # Entity names should use plant ID directly
    battery_power_entity = api5.get_arg("battery_power")
    if battery_power_entity and "Test_Plant_123" in battery_power_entity[0]:
        print(f"✓ Entity names correctly use plant ID")
    else:
        print(f"**** ERROR: Entity name incorrect: {battery_power_entity} ****")
        failed = True

    if not failed:
        print("✓ automatic_config tests passed")

    return failed


async def test_publish_controls_main():
    """
    Test publish_controls() - Control entity creation
    """
    failed = False
    print("\n=== Testing publish_controls ===")

    # Test 1: Publish controls for single plant
    print("Test 1: Publish controls for single plant")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Set up controls
    api.controls["plant1"] = {
        "charge": {
            "start_time": "02:00",
            "end_time": "06:00",
            "enable": True,
            "target_soc": 100,
            "rate": 5000,
        },
        "export": {
            "start_time": "16:00",
            "end_time": "20:00",
            "enable": False,
            "target_soc": 20,
            "rate": 4500,
        },
        "reserve": 10,
    }

    await api.publish_controls()

    # Check that entities were created
    charge_start = f"select.{api.prefix}_solax_plant1_battery_schedule_charge_start_time"
    charge_enable = f"switch.{api.prefix}_solax_plant1_battery_schedule_charge_enable"
    reserve = f"number.{api.prefix}_solax_plant1_setting_reserve"

    if charge_start not in api.dashboard_items:
        print(f"**** ERROR: Charge start time entity not created ****")
        failed = True
    elif api.dashboard_items[charge_start]["state"] != "02:00":
        print(f"**** ERROR: Charge start time incorrect: {api.dashboard_items[charge_start]['state']} ****")
        failed = True
    elif charge_enable not in api.dashboard_items:
        print(f"**** ERROR: Charge enable entity not created ****")
        failed = True
    elif api.dashboard_items[charge_enable]["state"] != "on":
        print(f"**** ERROR: Charge enable incorrect: {api.dashboard_items[charge_enable]['state']} ****")
        failed = True
    elif reserve not in api.dashboard_items:
        print(f"**** ERROR: Reserve entity not created ****")
        failed = True
    elif api.dashboard_items[reserve]["state"] != 10:
        print(f"**** ERROR: Reserve incorrect: {api.dashboard_items[reserve]['state']} ****")
        failed = True
    else:
        print(f"✓ Control entities created correctly")

    # Test 2: Verify export controls
    print("Test 2: Verify export controls")
    export_enable = f"switch.{api.prefix}_solax_plant1_battery_schedule_export_enable"
    export_rate = f"number.{api.prefix}_solax_plant1_battery_schedule_export_rate"

    if export_enable not in api.dashboard_items:
        print(f"**** ERROR: Export enable entity not created ****")
        failed = True
    elif api.dashboard_items[export_enable]["state"] != "off":
        print(f"**** ERROR: Export enable should be False ****")
        failed = True
    elif export_rate not in api.dashboard_items:
        print(f"**** ERROR: Export rate entity not created ****")
        failed = True
    elif api.dashboard_items[export_rate]["state"] != 4500:
        print(f"**** ERROR: Export rate incorrect: {api.dashboard_items[export_rate]['state']} ****")
        failed = True
    else:
        print(f"✓ Export control entities correct")

    # Test 3: Multiple plants
    print("Test 3: Multiple plants")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    api2.controls["plant_a"] = {
        "charge": {"start_time": "01:00", "end_time": "05:00", "enable": True, "target_soc": 90, "rate": 3000},
        "export": {"start_time": "15:00", "end_time": "19:00", "enable": True, "target_soc": 15, "rate": 3500},
        "reserve": 5,
    }
    api2.controls["plant_b"] = {
        "charge": {"start_time": "02:00", "end_time": "06:00", "enable": False, "target_soc": 100, "rate": 5000},
        "export": {"start_time": "16:00", "end_time": "20:00", "enable": False, "target_soc": 10, "rate": 4000},
        "reserve": 20,
    }

    await api2.publish_controls()

    # Check entities for both plants
    plant_a_reserve = f"number.{api2.prefix}_solax_plant_a_setting_reserve"
    plant_b_reserve = f"number.{api2.prefix}_solax_plant_b_setting_reserve"

    if plant_a_reserve not in api2.dashboard_items:
        print(f"**** ERROR: Plant A reserve entity not created ****")
        failed = True
    elif api2.dashboard_items[plant_a_reserve]["state"] != 5:
        print(f"**** ERROR: Plant A reserve incorrect ****")
        failed = True
    elif plant_b_reserve not in api2.dashboard_items:
        print(f"**** ERROR: Plant B reserve entity not created ****")
        failed = True
    elif api2.dashboard_items[plant_b_reserve]["state"] != 20:
        print(f"**** ERROR: Plant B reserve incorrect ****")
        failed = True
    else:
        print(f"✓ Multiple plant controls correct")

    # Test 4: Verify attributes (min, max, units, options)
    print("Test 4: Verify attributes")
    target_soc = f"number.{api.prefix}_solax_plant1_battery_schedule_charge_target_soc"

    if target_soc not in api.dashboard_items:
        print(f"**** ERROR: Target SOC entity not created ****")
        failed = True
    else:
        attrs = api.dashboard_items[target_soc]["attributes"]
        if attrs.get("min") != 10 or attrs.get("max") != 100:
            print(f"**** ERROR: Target SOC min/max incorrect: min={attrs.get('min')}, max={attrs.get('max')} ****")
            failed = True
        elif attrs.get("unit_of_measurement") != "%":
            print(f"**** ERROR: Target SOC units incorrect: {attrs.get('unit_of_measurement')} ****")
            failed = True
        else:
            print(f"✓ Entity attributes correct")

    # Test 5: Verify time options
    print("Test 5: Verify time options")
    start_time = f"select.{api.prefix}_solax_plant1_battery_schedule_charge_start_time"

    if start_time not in api.dashboard_items:
        print(f"**** ERROR: Start time entity not created ****")
        failed = True
    else:
        attrs = api.dashboard_items[start_time]["attributes"]
        if "options" not in attrs:
            print(f"**** ERROR: Start time missing options ****")
            failed = True
        elif len(attrs["options"]) != 1440:  # 24 hours * 60 (1-minute intervals)
            print(f"**** ERROR: Start time options count incorrect: {len(attrs.get('options', []))} ****")
            failed = True
        else:
            print(f"✓ Time options correct")

    if not failed:
        print("✓ publish_controls tests passed")

    return failed


async def test_run_main():
    """
    Test run() - Main periodic loop
    """
    failed = False
    print("\n=== Testing run loop ===")

    # Test 1: First run initialization
    print("Test 1: First run initialization")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Mock plant info response
    api.plant_info = [
        {"plantId": "plant1", "batteryCapacity": 15.0},
        {"plantId": "plant2", "batteryCapacity": 20.0},
    ]

    # Run first cycle
    with patch.object(api, "query_plant_info", new_callable=AsyncMock) as mock_query:
        with patch.object(api, "query_device_info", new_callable=AsyncMock):
            with patch.object(api, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api, "fetch_controls", new_callable=AsyncMock):
                        with patch.object(api, "set_default_work_mode", new_callable=AsyncMock):
                            with patch.object(api, "publish_plant_info", new_callable=AsyncMock):
                                with patch.object(api, "publish_device_info", new_callable=AsyncMock):
                                    with patch.object(api, "publish_device_realtime_data", new_callable=AsyncMock):
                                        with patch.object(api, "publish_controls", new_callable=AsyncMock):
                                            with patch.object(api, "apply_controls", new_callable=AsyncMock):
                                                result = await api.run(seconds=0, first=True)

    if not result:
        print(f"**** ERROR: First run failed ****")
        failed = True
    elif api.plant_list != ["plant1", "plant2"]:
        print(f"**** ERROR: Plant list incorrect: {api.plant_list} ****")
        failed = True
    elif not mock_query.called:
        print(f"**** ERROR: query_plant_info not called on first run ****")
        failed = True
    else:
        print(f"✓ First run initialization correct")

    # Test 2: Subsequent run (no first-time actions)
    print("Test 2: Subsequent run (no first-time actions)")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")
    api2.plant_info = [{"plantId": "plant1"}]
    api2.plant_list = ["plant1"]
    # Static info was read moments ago, so neither poll is due yet
    api2.plant_info_updated = datetime.now(timezone.utc)
    api2.device_info_updated = datetime.now(timezone.utc)

    with patch.object(api2, "query_plant_info", new_callable=AsyncMock) as mock_query_plant:
        with patch.object(api2, "query_device_info", new_callable=AsyncMock) as mock_query_device:
            with patch.object(api2, "query_plant_realtime_data", new_callable=AsyncMock):
                with patch.object(api2, "query_device_realtime_data_all", new_callable=AsyncMock):
                    with patch.object(api2, "publish_plant_info", new_callable=AsyncMock):
                        with patch.object(api2, "publish_device_info", new_callable=AsyncMock):
                            with patch.object(api2, "publish_device_realtime_data", new_callable=AsyncMock):
                                with patch.object(api2, "publish_controls", new_callable=AsyncMock):
                                    result = await api2.run(seconds=120, first=False)  # 2 minutes in

    if not result:
        print(f"**** ERROR: Subsequent run failed ****")
        failed = True
    elif mock_query_plant.called:
        print(f"**** ERROR: query_plant_info should not be called on subsequent run ****")
        failed = True
    elif mock_query_device.called:
        print(f"**** ERROR: query_device_info should not be called at 2 minutes ****")
        failed = True
    else:
        print(f"✓ Subsequent run correct")

    # Test 3: 60-second cycle (realtime data refresh)
    print("Test 3: 60-second cycle (realtime data refresh)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")
    api3.plant_info = [{"plantId": "plant1"}]
    api3.plant_list = ["plant1"]
    # Read just now, so run() does not re-read it from the live API with the fake credentials
    api3.plant_info_updated = datetime.now(timezone.utc)

    with patch.object(api3, "query_plant_realtime_data", new_callable=AsyncMock) as mock_realtime:
        with patch.object(api3, "query_device_realtime_data_all", new_callable=AsyncMock) as mock_device_realtime:
            with patch.object(api3, "publish_plant_info", new_callable=AsyncMock) as mock_publish:
                with patch.object(api3, "query_device_info", new_callable=AsyncMock):
                    with patch.object(api3, "publish_device_info", new_callable=AsyncMock):
                        with patch.object(api3, "publish_device_realtime_data", new_callable=AsyncMock):
                            with patch.object(api3, "publish_controls", new_callable=AsyncMock):
                                result = await api3.run(seconds=60, first=False)

    if not result:
        print(f"**** ERROR: 60-second cycle failed ****")
        failed = True
    elif not mock_realtime.called:
        print(f"**** ERROR: query_plant_realtime_data not called at 60 seconds ****")
        failed = True
    elif not mock_device_realtime.called:
        print(f"**** ERROR: query_device_realtime_data_all not called at 60 seconds ****")
        failed = True
    elif not mock_publish.called:
        print(f"**** ERROR: publish methods not called at 60 seconds ****")
        failed = True
    else:
        print(f"✓ 60-second cycle correct")

    # Test 4: 30-minute cycle (device info refresh)
    print("Test 4: 30-minute cycle (device info refresh)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")
    api4.plant_info = [{"plantId": "plant1"}]
    api4.plant_list = ["plant1"]
    # Read just now, so run() does not re-read it from the live API with the fake credentials
    api4.plant_info_updated = datetime.now(timezone.utc)

    with patch.object(api4, "query_device_info", new_callable=AsyncMock) as mock_device:
        with patch.object(api4, "query_plant_realtime_data", new_callable=AsyncMock):
            with patch.object(api4, "query_device_realtime_data_all", new_callable=AsyncMock):
                with patch.object(api4, "publish_plant_info", new_callable=AsyncMock):
                    with patch.object(api4, "publish_device_info", new_callable=AsyncMock):
                        with patch.object(api4, "publish_device_realtime_data", new_callable=AsyncMock):
                            with patch.object(api4, "publish_controls", new_callable=AsyncMock):
                                result = await api4.run(seconds=30 * 60, first=False)

    if not result:
        print(f"**** ERROR: 30-minute cycle failed ****")
        failed = True
    elif not mock_device.called:
        print(f"**** ERROR: query_device_info not called at 30 minutes ****")
        failed = True
    elif mock_device.call_count < 2:  # Should be called for both inverter and battery
        print(f"**** ERROR: query_device_info not called enough times (expected 2+, got {mock_device.call_count}) ****")
        failed = True
    else:
        print(f"✓ 30-minute cycle correct")

    # Test 5: Read-only mode (controls disabled)
    print("Test 5: Read-only mode (controls disabled)")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")
    api5.plant_info = [{"plantId": "plant1"}]
    api5.plant_list = ["plant1"]
    # Read just now, so run() does not re-read it from the live API with the fake credentials
    api5.plant_info_updated = datetime.now(timezone.utc)
    api5.device_info_updated = datetime.now(timezone.utc)
    api5.enable_controls = True  # Controls enabled in config

    # Set read-only mode
    api5.set_state_wrapper(f"switch.{api5.prefix}_set_read_only", "on")

    with patch.object(api5, "apply_controls", new_callable=AsyncMock) as mock_apply:
        with patch.object(api5, "query_plant_realtime_data", new_callable=AsyncMock):
            with patch.object(api5, "query_device_realtime_data_all", new_callable=AsyncMock):
                with patch.object(api5, "publish_plant_info", new_callable=AsyncMock):
                    with patch.object(api5, "publish_device_info", new_callable=AsyncMock):
                        with patch.object(api5, "publish_device_realtime_data", new_callable=AsyncMock):
                            with patch.object(api5, "publish_controls", new_callable=AsyncMock):
                                result = await api5.run(seconds=60, first=False)

    if not result:
        print(f"**** ERROR: Read-only run failed ****")
        failed = True
    elif mock_apply.called:
        print(f"**** ERROR: apply_controls called in read-only mode ****")
        failed = True
    else:
        print(f"✓ Read-only mode correct")

    # Test 6: Automatic config on first run
    print("Test 6: Automatic config on first run")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")
    api6.automatic = True
    api6.plant_info = [{"plantId": "plant1"}]

    with patch.object(api6, "query_plant_info", new_callable=AsyncMock):
        with patch.object(api6, "automatic_config", new_callable=AsyncMock) as mock_auto:
            with patch.object(api6, "query_device_info", new_callable=AsyncMock):
                with patch.object(api6, "query_plant_realtime_data", new_callable=AsyncMock):
                    with patch.object(api6, "query_device_realtime_data_all", new_callable=AsyncMock):
                        with patch.object(api6, "fetch_controls", new_callable=AsyncMock):
                            with patch.object(api6, "set_default_work_mode", new_callable=AsyncMock):
                                with patch.object(api6, "publish_plant_info", new_callable=AsyncMock):
                                    with patch.object(api6, "publish_device_info", new_callable=AsyncMock):
                                        with patch.object(api6, "publish_device_realtime_data", new_callable=AsyncMock):
                                            with patch.object(api6, "publish_controls", new_callable=AsyncMock):
                                                with patch.object(api6, "apply_controls", new_callable=AsyncMock):
                                                    result = await api6.run(seconds=0, first=True)

    if not result:
        print(f"**** ERROR: Auto-config run failed ****")
        failed = True
    elif not mock_auto.called:
        print(f"**** ERROR: automatic_config not called when automatic=True on first run ****")
        failed = True
    else:
        print(f"✓ Automatic config triggered correctly")

    # Test 7: Failed plant info fetch
    print("Test 7: Failed plant info fetch")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")
    api7.plant_info = None  # Simulate failure

    with patch.object(api7, "query_plant_info", new_callable=AsyncMock):
        result = await api7.run(seconds=0, first=True)

    if result:
        print(f"**** ERROR: Should return False when plant_info is None ****")
        failed = True
    else:
        print(f"✓ Failed plant info handled correctly")

    if not failed:
        print("✓ run loop tests passed")

    return failed


async def test_set_default_work_mode_main():
    """
    Test set_default_work_mode() - Default work mode initialization
    """
    failed = False
    print("\n=== Testing set_default_work_mode ===")

    # Test 1: Successful call should invoke set_work_mode
    print("Test 1: Successful call should invoke set_work_mode")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    sn_list = ["INV001", "INV002"]

    # Mock set_work_mode to return success
    with patch.object(api, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode:
        mock_set_work_mode.return_value = True

        result = await api.set_default_work_mode(sn_list, business_type=1)

    if not result:
        print(f"**** ERROR: Successful call should return True ****")
        failed = True
    elif not mock_set_work_mode.called:
        print(f"**** ERROR: set_work_mode should be called ****")
        failed = True
    else:
        # Verify the correct parameters were passed
        call_args = mock_set_work_mode.call_args
        if call_args[0][0] != "selfuse":
            print(f"**** ERROR: Expected mode 'selfuse', got {call_args[0][0]} ****")
            failed = True
        elif call_args[0][1] != sn_list:
            print(f"**** ERROR: Expected sn_list {sn_list}, got {call_args[0][1]} ****")
            failed = True
        elif call_args[0][2] != 10:  # min_soc
            print(f"**** ERROR: Expected min_soc 10, got {call_args[0][2]} ****")
            failed = True
        elif call_args[0][3] != 100:  # charge_upper_soc
            print(f"**** ERROR: Expected charge_upper_soc 100, got {call_args[0][3]} ****")
            failed = True
        else:
            print(f"✓ Successful call invokes set_work_mode with correct parameters")

    # Test 2: Failed set_work_mode should not set flag
    print("Test 2: Failed set_work_mode should not set flag")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api2, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode2:
        mock_set_work_mode2.return_value = False  # Simulate failure

        result2 = await api2.set_default_work_mode(["INV004"], business_type=1)

    if result2:
        print(f"**** ERROR: Should return False when set_work_mode fails ****")
        failed = True
    else:
        print(f"✓ Failed set_work_mode correctly does not set flag")

    # Test 3: Verify success log messages
    print("Test 3: Verify success log messages")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api3, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode3:
        mock_set_work_mode3.return_value = True

        await api3.set_default_work_mode(["INV005"], business_type=1, mode="selfuse")

    # Check that success log was generated
    success_logs = [msg for msg in api3.log_messages if "Set default work mode to selfuse" in msg]
    if not success_logs:
        print(f"**** ERROR: Success log message not found ****")
        failed = True
    else:
        print(f"✓ Success log message generated correctly")

    # Test 4: Failed call should generate warning log
    print("Test 4: Failed call should generate warning log")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api4, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode4:
        mock_set_work_mode4.return_value = False

        await api4.set_default_work_mode(["INV006"], business_type=1)

    # Check that warning log was generated
    warning_logs = [msg for msg in api4.log_messages if "Failed to set default work mode" in msg]
    if not warning_logs:
        print(f"**** ERROR: Warning log message not found ****")
        failed = True
    else:
        print(f"✓ Warning log message generated correctly")

    # Test 5: Verify business_type parameter is passed through
    print("Test 5: Verify business_type parameter is passed through")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api5, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode5:
        mock_set_work_mode5.return_value = True

        await api5.set_default_work_mode(["INV007"], business_type=4)  # Commercial

    # Verify business_type was passed correctly
    call_kwargs = mock_set_work_mode5.call_args[1]
    if call_kwargs.get("business_type") != 4:
        print(f"**** ERROR: Expected business_type=4, got {call_kwargs.get('business_type')} ****")
        failed = True
    else:
        print(f"✓ business_type parameter passed through correctly")

    # Test 6: Verify mode parameter is passed through (backup mode)
    print("Test 6: Verify mode parameter is passed through (backup mode)")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api6, "set_work_mode", new_callable=AsyncMock) as mock_set_work_mode6:
        mock_set_work_mode6.return_value = True

        await api6.set_default_work_mode(["INV008"], business_type=1, mode="backup")

    # Verify mode was passed correctly
    call_args6 = mock_set_work_mode6.call_args
    if call_args6[0][0] != "backup":
        print(f"**** ERROR: Expected mode 'backup', got {call_args6[0][0]} ****")
        failed = True
    else:
        print(f"✓ mode parameter passed through correctly")

    if not failed:
        print("✓ set_default_work_mode tests passed")

    return failed


async def test_positive_or_negative_mode_main():
    """
    Test positive_or_negative_mode() - Direct battery power control
    """
    failed = False
    print("\n=== Testing positive_or_negative_mode ===")

    # Test 1: Charge mode (negative battery_power)
    print("Test 1: Charge mode (negative battery_power)")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = True

        result = await api.positive_or_negative_mode(sn="INV001", battery_power=-5000, time_of_duration=7200, next_motion=161, business_type=1)  # Negative = charge  # 2 hours

    if not result:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    elif not mock_send.called:
        print(f"**** ERROR: send_command_and_wait should be called ****")
        failed = True
    else:
        # Verify the parameters passed to send_command_and_wait
        call_args = mock_send.call_args
        endpoint = call_args[0][0]
        payload = call_args[0][1]
        command_name = call_args[0][2]
        call_args[0][3]

        if endpoint != "/openapi/v2/device/inverter_vpp_mode/push_power/positive_or_negative_mode":
            print(f"**** ERROR: Wrong endpoint: {endpoint} ****")
            failed = True
        elif payload.get("batteryPower") != -5000:
            print(f"**** ERROR: Wrong battery_power: {payload.get('batteryPower')} ****")
            failed = True
        elif payload.get("timeOfDuration") != 7200:
            print(f"**** ERROR: Wrong time_of_duration: {payload.get('timeOfDuration')} ****")
            failed = True
        elif payload.get("nextMotion") != 161:
            print(f"**** ERROR: Wrong next_motion: {payload.get('nextMotion')} ****")
            failed = True
        elif payload.get("businessType") != 1:
            print(f"**** ERROR: Wrong business_type: {payload.get('businessType')} ****")
            failed = True
        elif payload.get("snList") != ["INV001"]:
            print(f"**** ERROR: Wrong snList: {payload.get('snList')} ****")
            failed = True
        elif command_name != "positive/negative":
            print(f"**** ERROR: Wrong command_name: {command_name} ****")
            failed = True
        else:
            print(f"✓ Charge mode parameters correct")

    # Test 2: Discharge mode (positive battery_power)
    print("Test 2: Discharge mode (positive battery_power)")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api2, "send_command_and_wait", new_callable=AsyncMock) as mock_send2:
        mock_send2.return_value = True

        result2 = await api2.positive_or_negative_mode(sn="INV002", battery_power=4500, time_of_duration=3600, next_motion=161, business_type=1)  # Positive = discharge  # 1 hour

    if not result2:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args2 = mock_send2.call_args
        payload2 = call_args2[0][1]
        if payload2.get("batteryPower") != 4500:
            print(f"**** ERROR: Wrong battery_power for discharge: {payload2.get('batteryPower')} ****")
            failed = True
        else:
            print(f"✓ Discharge mode parameters correct")

    # Test 3: Default next_motion parameter
    print("Test 3: Default next_motion parameter")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api3, "send_command_and_wait", new_callable=AsyncMock) as mock_send3:
        mock_send3.return_value = True

        # Call without specifying next_motion
        result3 = await api3.positive_or_negative_mode(sn="INV003", battery_power=1000, time_of_duration=1800)

    if not result3:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args3 = mock_send3.call_args
        payload3 = call_args3[0][1]
        if payload3.get("nextMotion") != 161:
            print(f"**** ERROR: Default next_motion should be 161, got {payload3.get('nextMotion')} ****")
            failed = True
        else:
            print(f"✓ Default next_motion (161) correct")

    # Test 4: Custom next_motion parameter (Exit Remote Control)
    print("Test 4: Custom next_motion parameter (Exit Remote Control)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api4, "send_command_and_wait", new_callable=AsyncMock) as mock_send4:
        mock_send4.return_value = True

        result4 = await api4.positive_or_negative_mode(sn="INV004", battery_power=-3000, time_of_duration=5400, next_motion=160)  # Exit Remote Control

    if not result4:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args4 = mock_send4.call_args
        payload4 = call_args4[0][1]
        if payload4.get("nextMotion") != 160:
            print(f"**** ERROR: next_motion should be 160, got {payload4.get('nextMotion')} ****")
            failed = True
        else:
            print(f"✓ Custom next_motion (160) correct")

    # Test 5: Default business_type (residential)
    print("Test 5: Default business_type (residential)")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api5, "send_command_and_wait", new_callable=AsyncMock) as mock_send5:
        mock_send5.return_value = True

        # Call without specifying business_type
        result5 = await api5.positive_or_negative_mode(sn="INV005", battery_power=2000, time_of_duration=3600)

    if not result5:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args5 = mock_send5.call_args
        payload5 = call_args5[0][1]
        if payload5.get("businessType") != 1:  # Default is residential (1)
            print(f"**** ERROR: Default business_type should be 1, got {payload5.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Default business_type (residential) correct")

    # Test 6: Custom business_type (commercial)
    print("Test 6: Custom business_type (commercial)")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api6, "send_command_and_wait", new_callable=AsyncMock) as mock_send6:
        mock_send6.return_value = True

        result6 = await api6.positive_or_negative_mode(sn="INV006", battery_power=-4000, time_of_duration=7200, business_type=4)  # Commercial

    if not result6:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args6 = mock_send6.call_args
        payload6 = call_args6[0][1]
        if payload6.get("businessType") != 4:
            print(f"**** ERROR: business_type should be 4 (commercial), got {payload6.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Custom business_type (commercial) correct")

    # Test 7: Failed command execution
    print("Test 7: Failed command execution")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api7, "send_command_and_wait", new_callable=AsyncMock) as mock_send7:
        mock_send7.return_value = False  # Simulate failure

        result7 = await api7.positive_or_negative_mode(sn="INV007", battery_power=1500, time_of_duration=1800)

    if result7:
        print(f"**** ERROR: Should return False on failure ****")
        failed = True
    else:
        print(f"✓ Failed command execution handled correctly")

    # Test 8: Zero battery power (edge case)
    print("Test 8: Zero battery power (edge case)")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api8, "send_command_and_wait", new_callable=AsyncMock) as mock_send8:
        mock_send8.return_value = True

        result8 = await api8.positive_or_negative_mode(sn="INV008", battery_power=0, time_of_duration=600)  # Zero power

    if not result8:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args8 = mock_send8.call_args
        payload8 = call_args8[0][1]
        if payload8.get("batteryPower") != 0:
            print(f"**** ERROR: Zero battery_power should be preserved, got {payload8.get('batteryPower')} ****")
            failed = True
        else:
            print(f"✓ Zero battery power handled correctly")

    # Test 9: Large duration value
    print("Test 9: Large duration value")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api9, "send_command_and_wait", new_callable=AsyncMock) as mock_send9:
        mock_send9.return_value = True

        result9 = await api9.positive_or_negative_mode(sn="INV009", battery_power=-6000, time_of_duration=43200)  # 12 hours (max typical duration)

    if not result9:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args9 = mock_send9.call_args
        payload9 = call_args9[0][1]
        if payload9.get("timeOfDuration") != 43200:
            print(f"**** ERROR: Duration should be 43200, got {payload9.get('timeOfDuration')} ****")
            failed = True
        else:
            print(f"✓ Large duration value handled correctly")

    if not failed:
        print("✓ positive_or_negative_mode tests passed")

    return failed


async def test_self_consume_charge_only_mode_main():
    """
    Test self_consume_charge_only_mode() - Freeze charge mode (PV charge only, no discharge)
    """
    failed = False
    print("\n=== Testing self_consume_charge_only_mode ===")

    # Test 1: Basic mode with single inverter
    print("Test 1: Basic mode with single inverter")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = True

        result = await api.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=7200, next_motion=161, business_type=1)  # 2 hours

    if not result:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    elif not mock_send.called:
        print(f"**** ERROR: send_command_and_wait should be called ****")
        failed = True
    else:
        # Verify the parameters passed to send_command_and_wait
        call_args = mock_send.call_args
        endpoint = call_args[0][0]
        payload = call_args[0][1]
        command_name = call_args[0][2]
        sn_list = call_args[0][3]

        if endpoint != "/openapi/v2/device/inverter_vpp_mode/self_consume/charge_only_mode":
            print(f"**** ERROR: Wrong endpoint: {endpoint} ****")
            failed = True
        elif payload.get("snList") != ["INV001"]:
            print(f"**** ERROR: Wrong snList: {payload.get('snList')} ****")
            failed = True
        elif payload.get("timeOfDuration") != 7200:
            print(f"**** ERROR: Wrong time_of_duration: {payload.get('timeOfDuration')} ****")
            failed = True
        elif payload.get("nextMotion") != 161:
            print(f"**** ERROR: Wrong next_motion: {payload.get('nextMotion')} ****")
            failed = True
        elif payload.get("businessType") != 1:
            print(f"**** ERROR: Wrong business_type: {payload.get('businessType')} ****")
            failed = True
        elif command_name != "self-consume-charge-only":
            print(f"**** ERROR: Wrong command_name: {command_name} ****")
            failed = True
        elif sn_list != ["INV001"]:
            print(f"**** ERROR: Wrong sn_list passed to send_command_and_wait: {sn_list} ****")
            failed = True
        else:
            print(f"✓ Single inverter parameters correct")

    # Test 2: Multiple inverters
    print("Test 2: Multiple inverters")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api2, "send_command_and_wait", new_callable=AsyncMock) as mock_send2:
        mock_send2.return_value = True

        result2 = await api2.self_consume_charge_only_mode(sn_list=["INV001", "INV002", "INV003"], time_of_duration=3600, next_motion=161, business_type=1)  # 1 hour

    if not result2:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args2 = mock_send2.call_args
        payload2 = call_args2[0][1]
        if payload2.get("snList") != ["INV001", "INV002", "INV003"]:
            print(f"**** ERROR: Wrong snList for multiple inverters: {payload2.get('snList')} ****")
            failed = True
        else:
            print(f"✓ Multiple inverters handled correctly")

    # Test 3: Default next_motion parameter (Back to Self-Consume)
    print("Test 3: Default next_motion parameter (Back to Self-Consume)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api3, "send_command_and_wait", new_callable=AsyncMock) as mock_send3:
        mock_send3.return_value = True

        # Call without specifying next_motion
        result3 = await api3.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=1800)

    if not result3:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args3 = mock_send3.call_args
        payload3 = call_args3[0][1]
        if payload3.get("nextMotion") != 161:
            print(f"**** ERROR: Default next_motion should be 161 (Back to Self-Consume), got {payload3.get('nextMotion')} ****")
            failed = True
        else:
            print(f"✓ Default next_motion (161) correct")

    # Test 4: Custom next_motion (Exit Remote Control)
    print("Test 4: Custom next_motion (Exit Remote Control)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api4, "send_command_and_wait", new_callable=AsyncMock) as mock_send4:
        mock_send4.return_value = True

        result4 = await api4.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=5400, next_motion=160)  # Exit Remote Control

    if not result4:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args4 = mock_send4.call_args
        payload4 = call_args4[0][1]
        if payload4.get("nextMotion") != 160:
            print(f"**** ERROR: next_motion should be 160 (Exit Remote Control), got {payload4.get('nextMotion')} ****")
            failed = True
        else:
            print(f"✓ Custom next_motion (160) correct")

    # Test 5: Default business_type (residential)
    print("Test 5: Default business_type (residential)")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api5, "send_command_and_wait", new_callable=AsyncMock) as mock_send5:
        mock_send5.return_value = True

        # Call without specifying business_type
        result5 = await api5.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=3600)

    if not result5:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args5 = mock_send5.call_args
        payload5 = call_args5[0][1]
        if payload5.get("businessType") != 1:  # Default is residential (1)
            print(f"**** ERROR: Default business_type should be 1 (residential), got {payload5.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Default business_type (residential) correct")

    # Test 6: Custom business_type (commercial)
    print("Test 6: Custom business_type (commercial)")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api6, "send_command_and_wait", new_callable=AsyncMock) as mock_send6:
        mock_send6.return_value = True

        result6 = await api6.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=7200, business_type=4)  # Commercial

    if not result6:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args6 = mock_send6.call_args
        payload6 = call_args6[0][1]
        if payload6.get("businessType") != 4:
            print(f"**** ERROR: business_type should be 4 (commercial), got {payload6.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Custom business_type (commercial) correct")

    # Test 7: Failed command execution
    print("Test 7: Failed command execution")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api7, "send_command_and_wait", new_callable=AsyncMock) as mock_send7:
        mock_send7.return_value = False  # Simulate failure

        result7 = await api7.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=1800)

    if result7:
        print(f"**** ERROR: Should return False on failure ****")
        failed = True
    else:
        print(f"✓ Failed command execution handled correctly")

    # Test 8: Short duration (edge case)
    print("Test 8: Short duration (edge case)")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api8, "send_command_and_wait", new_callable=AsyncMock) as mock_send8:
        mock_send8.return_value = True

        result8 = await api8.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=300)  # 5 minutes

    if not result8:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args8 = mock_send8.call_args
        payload8 = call_args8[0][1]
        if payload8.get("timeOfDuration") != 300:
            print(f"**** ERROR: Short duration should be preserved, got {payload8.get('timeOfDuration')} ****")
            failed = True
        else:
            print(f"✓ Short duration handled correctly")

    # Test 9: Long duration (edge case)
    print("Test 9: Long duration (edge case)")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api9, "send_command_and_wait", new_callable=AsyncMock) as mock_send9:
        mock_send9.return_value = True

        result9 = await api9.self_consume_charge_only_mode(sn_list=["INV001"], time_of_duration=43200)  # 12 hours

    if not result9:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args9 = mock_send9.call_args
        payload9 = call_args9[0][1]
        if payload9.get("timeOfDuration") != 43200:
            print(f"**** ERROR: Long duration should be preserved, got {payload9.get('timeOfDuration')} ****")
            failed = True
        else:
            print(f"✓ Long duration handled correctly")

    # Test 10: Empty inverter list (edge case)
    print("Test 10: Empty inverter list (edge case)")
    api10 = MockSolaxAPI()
    api10.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api10, "send_command_and_wait", new_callable=AsyncMock) as mock_send10:
        mock_send10.return_value = True

        result10 = await api10.self_consume_charge_only_mode(sn_list=[], time_of_duration=3600)

    if not result10:
        print(f"**** ERROR: Should return True even with empty list ****")
        failed = True
    else:
        call_args10 = mock_send10.call_args
        payload10 = call_args10[0][1]
        if payload10.get("snList") != []:
            print(f"**** ERROR: Empty list should be preserved, got {payload10.get('snList')} ****")
            failed = True
        else:
            print(f"✓ Empty inverter list handled correctly")

    if not failed:
        print("✓ self_consume_charge_only_mode tests passed")

    return failed


async def test_query_request_result_main():
    """
    Test query_request_result() - Query the execution result of a control instruction
    """
    failed = False
    print("\n=== Testing query_request_result ===")

    # Test 1: Successful query with single device
    print("Test 1: Successful query with single device")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    # Mock successful response
    with patch.object(api, "request_get", new_callable=AsyncMock) as mock_request:
        mock_request.return_value = {"code": 10000, "result": [{"sn": "X3******01", "status": 4}]}  # Success code  # SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS

        result = await api.query_request_result("req123456")

    if result != 4:  # SOLAX_COMMAND_STATUS_EXECUTION_SUCCESS
        print(f"**** ERROR: Should return status 4, got {result} ****")
        failed = True
    elif not mock_request.called:
        print(f"**** ERROR: request_get should be called ****")
        failed = True
    else:
        # Verify the call parameters
        call_args = mock_request.call_args
        endpoint = call_args[0][0]
        post = call_args[1].get("post")
        json_data = call_args[1].get("json_data")

        if endpoint != "/openapi/apiRequestLog/listByCondition":
            print(f"**** ERROR: Wrong endpoint: {endpoint} ****")
            failed = True
        elif not post:
            print(f"**** ERROR: Should be POST request ****")
            failed = True
        elif json_data.get("requestId") != "req123456":
            print(f"**** ERROR: Wrong requestId: {json_data.get('requestId')} ****")
            failed = True
        else:
            print(f"✓ Single device success status returned correctly")

    # Test 2: Multiple devices - all successful
    print("Test 2: Multiple devices - all successful")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api2, "request_get", new_callable=AsyncMock) as mock_request2:
        mock_request2.return_value = {"code": 10000, "result": [{"sn": "X3******01", "status": 4}, {"sn": "X3******02", "status": 4}, {"sn": "X3******03", "status": 4}]}

        result2 = await api2.query_request_result("req789012")

    if result2 != 4:
        print(f"**** ERROR: Should return status 4 for all successful, got {result2} ****")
        failed = True
    else:
        print(f"✓ Multiple devices all successful")

    # Test 3: Multiple devices - one device offline
    print("Test 3: Multiple devices - one device offline")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api3, "request_get", new_callable=AsyncMock) as mock_request3:
        mock_request3.return_value = {"code": 10000, "result": [{"sn": "X3******01", "status": 4}, {"sn": "X3******02", "status": 2}, {"sn": "X3******03", "status": 4}]}  # Different status (e.g., device offline)

        result3 = await api3.query_request_result("req345678")

    if result3 != 2:
        print(f"**** ERROR: Should return first non-success status 2, got {result3} ****")
        failed = True
    else:
        print(f"✓ Non-success status detected correctly")

    # Test 4: Empty result array
    print("Test 4: Empty result array")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api4, "request_get", new_callable=AsyncMock) as mock_request4:
        mock_request4.return_value = {"code": 10000, "result": []}

        result4 = await api4.query_request_result("req000000")

    if result4 != 4:  # Should return default success status
        print(f"**** ERROR: Should return default status 4 for empty result, got {result4} ****")
        failed = True
    else:
        print(f"✓ Empty result array handled correctly")

    # Test 5: API error response
    print("Test 5: API error response")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api5, "request_get", new_callable=AsyncMock) as mock_request5:
        mock_request5.return_value = {"code": 10001, "message": "Invalid request ID"}  # Error code

        result5 = await api5.query_request_result("req_invalid")

    if result5 is not None:
        print(f"**** ERROR: Should return None on API error, got {result5} ****")
        failed = True
    else:
        print(f"✓ API error handled correctly")

    # Test 6: request_get returns None (network error)
    print("Test 6: request_get returns None (network error)")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api6, "request_get", new_callable=AsyncMock) as mock_request6:
        mock_request6.return_value = None

        result6 = await api6.query_request_result("req111111")

    if result6 is not None:
        print(f"**** ERROR: Should return None on network error, got {result6} ****")
        failed = True
    else:
        print(f"✓ Network error handled correctly")

    # Test 7: Missing result field in response
    print("Test 7: Missing result field in response")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api7, "request_get", new_callable=AsyncMock) as mock_request7:
        mock_request7.return_value = {
            "code": 10000
            # No "result" field
        }

        result7 = await api7.query_request_result("req222222")

    if result7 != 4:  # Should return default success status when result missing
        print(f"**** ERROR: Should return default status 4 when result missing, got {result7} ****")
        failed = True
    else:
        print(f"✓ Missing result field handled correctly")

    # Test 8: First device fails, others succeed
    print("Test 8: First device fails, others succeed")
    api8 = MockSolaxAPI()
    api8.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api8, "request_get", new_callable=AsyncMock) as mock_request8:
        mock_request8.return_value = {"code": 10000, "result": [{"sn": "X3******01", "status": 1}, {"sn": "X3******02", "status": 4}, {"sn": "X3******03", "status": 4}]}  # Failed

        result8 = await api8.query_request_result("req333333")

    if result8 != 1:
        print(f"**** ERROR: Should return first device status 1, got {result8} ****")
        failed = True
    else:
        print(f"✓ First device failure detected correctly")

    # Test 9: Device result with missing fields
    print("Test 9: Device result with missing fields")
    api9 = MockSolaxAPI()
    api9.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api9, "request_get", new_callable=AsyncMock) as mock_request9:
        mock_request9.return_value = {"code": 10000, "result": [{"sn": "X3******01"}, {"status": 4}]}  # Missing status  # Missing sn

        result9 = await api9.query_request_result("req444444")

    # When status is missing (None), it will be returned as the status
    if result9 is not None:
        print(f"**** ERROR: Should return None when device has missing status field ****")
        failed = True
    else:
        print(f"✓ Missing status field returns None correctly")

    # Test 10: Long request ID
    print("Test 10: Long request ID")
    api10 = MockSolaxAPI()
    api10.initialize(client_id="test", client_secret="test", region="eu")

    long_request_id = "req_" + "x" * 100
    with patch.object(api10, "request_get", new_callable=AsyncMock) as mock_request10:
        mock_request10.return_value = {"code": 10000, "result": [{"sn": "X3******01", "status": 4}]}

        result10 = await api10.query_request_result(long_request_id)

    if result10 != 4:
        print(f"**** ERROR: Should handle long request ID, got {result10} ****")
        failed = True
    else:
        call_args10 = mock_request10.call_args
        json_data10 = call_args10[1].get("json_data")
        if json_data10.get("requestId") != long_request_id:
            print(f"**** ERROR: Long request ID not preserved ****")
            failed = True
        else:
            print(f"✓ Long request ID handled correctly")

    if not failed:
        print("✓ query_request_result tests passed")

    return failed


async def test_fetch_controls_value_conversion_main():
    """
    Test fetch_controls() - number conversion, text values, min/max bounding, defaults
    """
    failed = False
    print("\n=== Testing fetch_controls value conversion ===")

    plant_id = "1618699116555534337"

    # Test 1: Text values converted to numbers
    print("Test 1: Text values converted to numbers")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_text(entity_id, default=None):
        if "charge_start_time" in entity_id:
            return "08:00:00"
        elif "charge_end_time" in entity_id:
            return "12:00:00"
        elif "charge_enable" in entity_id:
            return True
        elif "charge_target_soc" in entity_id:
            return "85"  # Text value
        elif "charge_rate" in entity_id:
            return "6000"  # Text value
        elif "export_start_time" in entity_id:
            return "14:00:00"
        elif "export_end_time" in entity_id:
            return "18:00:00"
        elif "export_enable" in entity_id:
            return False
        elif "export_target_soc" in entity_id:
            return "25"  # Text value
        elif "export_rate" in entity_id:
            return "5000"  # Text value
        elif "reserve" in entity_id:
            return "20"  # Text value
        return default

    api.get_state_wrapper = mock_get_state_text
    api.plant_inverters = {plant_id: ["H1231231932123"]}
    api.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    result = await api.fetch_controls(plant_id)

    if not result:
        print(f"**** ERROR: fetch_controls returned False ****")
        failed = True
    elif not isinstance(api.controls[plant_id]["charge"]["target_soc"], int):
        print(f"**** ERROR: target_soc not converted to int, got type {type(api.controls[plant_id]['charge']['target_soc'])} ****")
        failed = True
    elif api.controls[plant_id]["charge"]["target_soc"] != 85:
        print(f"**** ERROR: Expected target_soc 85, got {api.controls[plant_id]['charge']['target_soc']} ****")
        failed = True
    elif api.controls[plant_id]["charge"]["rate"] != 6000:
        print(f"**** ERROR: Expected rate 6000, got {api.controls[plant_id]['charge']['rate']} ****")
        failed = True
    elif api.controls[plant_id]["reserve"] != 20:
        print(f"**** ERROR: Expected reserve 20, got {api.controls[plant_id]['reserve']} ****")
        failed = True
    else:
        print(f"✓ Text values converted to numbers correctly")

    # Test 2: Values bounded by min/max
    print("Test 2: Values bounded by min/max")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_out_of_range(entity_id, default=None):
        if "charge_target_soc" in entity_id:
            return 150  # Above max (100)
        elif "export_target_soc" in entity_id:
            return 5  # Below min (10)
        elif "reserve" in entity_id:
            return 105  # Above max (100)
        elif "charge_rate" in entity_id:
            return -500  # Below min (0)
        elif "export_rate" in entity_id:
            return 99999  # Above max
        return default

    api2.get_state_wrapper = mock_get_state_out_of_range
    api2.plant_inverters = {plant_id: ["H1231231932123"]}
    api2.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api2.fetch_controls(plant_id)

    if api2.controls[plant_id]["charge"]["target_soc"] != 100:
        print(f"**** ERROR: Expected target_soc capped at 100, got {api2.controls[plant_id]['charge']['target_soc']} ****")
        failed = True
    elif api2.controls[plant_id]["export"]["target_soc"] != 10:
        print(f"**** ERROR: Expected export target_soc floored at 10, got {api2.controls[plant_id]['export']['target_soc']} ****")
        failed = True
    elif api2.controls[plant_id]["reserve"] != 100:
        print(f"**** ERROR: Expected reserve capped at 100, got {api2.controls[plant_id]['reserve']} ****")
        failed = True
    elif api2.controls[plant_id]["charge"]["rate"] != 0:
        print(f"**** ERROR: Expected charge_rate floored at 0, got {api2.controls[plant_id]['charge']['rate']} ****")
        failed = True
    else:
        print(f"✓ Out-of-range values bounded correctly")

    # Test 3: Default values used when state not available
    print("Test 3: Default values used when state not available")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_none(entity_id, default=None):
        return default  # Always return default

    api3.get_state_wrapper = mock_get_state_none
    api3.plant_inverters = {plant_id: ["H1231231932123"]}
    api3.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api3.fetch_controls(plant_id)

    if api3.controls[plant_id]["charge"]["start_time"] != "00:00":
        print(f"**** ERROR: Expected default start_time 00:00, got {api3.controls[plant_id]['charge']['start_time']} ****")
        failed = True
    elif api3.controls[plant_id]["charge"]["enable"] is not False:
        print(f"**** ERROR: Expected default enable False, got {api3.controls[plant_id]['charge']['enable']} ****")
        failed = True
    elif api3.controls[plant_id]["charge"]["target_soc"] != 100:
        print(f"**** ERROR: Expected default charge target_soc 100, got {api3.controls[plant_id]['charge']['target_soc']} ****")
        failed = True
    elif api3.controls[plant_id]["export"]["target_soc"] != 10:
        print(f"**** ERROR: Expected default export target_soc 10, got {api3.controls[plant_id]['export']['target_soc']} ****")
        failed = True
    elif api3.controls[plant_id]["reserve"] != 10:
        print(f"**** ERROR: Expected default reserve 10, got {api3.controls[plant_id]['reserve']} ****")
        failed = True
    else:
        print(f"✓ Default values used correctly")

    # Test 4: Invalid text values fall back to defaults
    print("Test 4: Invalid text values fall back to defaults")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_invalid(entity_id, default=None):
        if "target_soc" in entity_id:
            return "invalid_number"
        elif "rate" in entity_id:
            return "not_a_number"
        elif "reserve" in entity_id:
            return "bad_value"
        return default

    api4.get_state_wrapper = mock_get_state_invalid
    api4.plant_inverters = {plant_id: ["H1231231932123"]}
    api4.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api4.fetch_controls(plant_id)

    # Should fall back to defaults since as_int() returns default on ValueError
    if api4.controls[plant_id]["charge"]["target_soc"] != 100:
        print(f"**** ERROR: Expected default charge target_soc 100 for invalid input, got {api4.controls[plant_id]['charge']['target_soc']} ****")
        failed = True
    elif api4.controls[plant_id]["reserve"] != 10:
        print(f"**** ERROR: Expected default reserve 10 for invalid input, got {api4.controls[plant_id]['reserve']} ****")
        failed = True
    else:
        print(f"✓ Invalid text values fall back to defaults")

    # Test 5: Mixed valid numeric and text values
    print("Test 5: Mixed valid numeric and text values")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_mixed(entity_id, default=None):
        if "charge_target_soc" in entity_id:
            return 90  # Numeric
        elif "export_target_soc" in entity_id:
            return "30"  # Text
        elif "charge_rate" in entity_id:
            return "5000"  # Text
        elif "export_rate" in entity_id:
            return 4000  # Numeric
        elif "reserve" in entity_id:
            return 15  # Numeric
        return default

    api5.get_state_wrapper = mock_get_state_mixed
    api5.plant_inverters = {plant_id: ["H1231231932123"]}
    api5.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api5.fetch_controls(plant_id)

    if api5.controls[plant_id]["charge"]["target_soc"] != 90:
        print(f"**** ERROR: Expected charge target_soc 90, got {api5.controls[plant_id]['charge']['target_soc']} ****")
        failed = True
    elif api5.controls[plant_id]["export"]["target_soc"] != 30:
        print(f"**** ERROR: Expected export target_soc 30, got {api5.controls[plant_id]['export']['target_soc']} ****")
        failed = True
    elif api5.controls[plant_id]["charge"]["rate"] != 5000:
        print(f"**** ERROR: Expected charge rate 5000, got {api5.controls[plant_id]['charge']['rate']} ****")
        failed = True
    elif api5.controls[plant_id]["reserve"] != 15:
        print(f"**** ERROR: Expected reserve 15, got {api5.controls[plant_id]['reserve']} ****")
        failed = True
    else:
        print(f"✓ Mixed numeric and text values handled correctly")

    # Test 6: Switch entities return "on"/"off" strings from HA — must be normalised to bool
    print("Test 6: Switch 'on'/'off' strings normalised to bool")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_switch_strings(entity_id, default=None):
        if "charge_enable" in entity_id:
            return "on"
        elif "export_enable" in entity_id:
            return "off"
        return default

    api6.get_state_wrapper = mock_get_state_switch_strings
    api6.plant_inverters = {plant_id: ["H1231231932123"]}
    api6.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api6.fetch_controls(plant_id)

    if api6.controls[plant_id]["charge"]["enable"] is not True:
        print(f"**** ERROR: Expected charge enable True from 'on' string, got {api6.controls[plant_id]['charge']['enable']!r} ****")
        failed = True
    elif api6.controls[plant_id]["export"]["enable"] is not False:
        print(f"**** ERROR: Expected export enable False from 'off' string, got {api6.controls[plant_id]['export']['enable']!r} ****")
        failed = True
    else:
        print("✓ Switch 'on'/'off' strings normalised to bool correctly")

    # Test 7: Switch entities return uppercase "ON"/"OFF" — case-insensitive normalisation
    print("Test 7: Switch uppercase 'ON'/'OFF' strings normalised to bool")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    def mock_get_state_switch_upper(entity_id, default=None):
        if "charge_enable" in entity_id:
            return "ON"
        elif "export_enable" in entity_id:
            return "OFF"
        return default

    api7.get_state_wrapper = mock_get_state_switch_upper
    api7.plant_inverters = {plant_id: ["H1231231932123"]}
    api7.device_info = {"H1231231932123": {"ratedPower": 10.0}}

    await api7.fetch_controls(plant_id)

    if api7.controls[plant_id]["charge"]["enable"] is not True:
        print(f"**** ERROR: Expected charge enable True from 'ON' string, got {api7.controls[plant_id]['charge']['enable']!r} ****")
        failed = True
    elif api7.controls[plant_id]["export"]["enable"] is not False:
        print(f"**** ERROR: Expected export enable False from 'OFF' string, got {api7.controls[plant_id]['export']['enable']!r} ****")
        failed = True
    else:
        print("✓ Uppercase switch strings normalised correctly")

    if not failed:
        print("✓ fetch_controls value conversion tests passed")

    return failed


async def test_exit_vpp_mode_main():
    """
    Test exit_vpp_mode() - Exit remote control mode
    """
    failed = False
    print("\n=== Testing exit_vpp_mode ===")

    # Test 1: Single inverter exit VPP mode
    print("Test 1: Single inverter exit VPP mode")
    api = MockSolaxAPI()
    api.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api, "send_command_and_wait", new_callable=AsyncMock) as mock_send:
        mock_send.return_value = True

        result = await api.exit_vpp_mode(sn_list=["INV001"], business_type=1)

    if not result:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    elif not mock_send.called:
        print(f"**** ERROR: send_command_and_wait should be called ****")
        failed = True
    else:
        call_args = mock_send.call_args
        endpoint = call_args[0][0]
        payload = call_args[0][1]
        command_name = call_args[0][2]
        sn_list = call_args[0][3]

        if endpoint != "/openapi/v2/device/inverter_vpp_mode/exit_vpp_mode":
            print(f"**** ERROR: Wrong endpoint: {endpoint} ****")
            failed = True
        elif payload.get("snList") != ["INV001"]:
            print(f"**** ERROR: Wrong snList: {payload.get('snList')} ****")
            failed = True
        elif payload.get("businessType") != 1:
            print(f"**** ERROR: Wrong business_type: {payload.get('businessType')} ****")
            failed = True
        elif command_name != "exit-vpp-mode":
            print(f"**** ERROR: Wrong command_name: {command_name} ****")
            failed = True
        elif sn_list != ["INV001"]:
            print(f"**** ERROR: Wrong sn_list passed: {sn_list} ****")
            failed = True
        else:
            print(f"✓ Single inverter exit VPP mode correct")

    # Test 2: Multiple inverters
    print("Test 2: Multiple inverters")
    api2 = MockSolaxAPI()
    api2.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api2, "send_command_and_wait", new_callable=AsyncMock) as mock_send2:
        mock_send2.return_value = True

        result2 = await api2.exit_vpp_mode(sn_list=["INV001", "INV002", "INV003"], business_type=1)

    if not result2:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args2 = mock_send2.call_args
        payload2 = call_args2[0][1]
        if payload2.get("snList") != ["INV001", "INV002", "INV003"]:
            print(f"**** ERROR: Wrong snList for multiple inverters: {payload2.get('snList')} ****")
            failed = True
        else:
            print(f"✓ Multiple inverters handled correctly")

    # Test 3: Default business_type (residential)
    print("Test 3: Default business_type (residential)")
    api3 = MockSolaxAPI()
    api3.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api3, "send_command_and_wait", new_callable=AsyncMock) as mock_send3:
        mock_send3.return_value = True

        result3 = await api3.exit_vpp_mode(sn_list=["INV001"])

    if not result3:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args3 = mock_send3.call_args
        payload3 = call_args3[0][1]
        if payload3.get("businessType") != 1:
            print(f"**** ERROR: Default business_type should be 1, got {payload3.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Default business_type (residential) correct")

    # Test 4: Custom business_type (commercial)
    print("Test 4: Custom business_type (commercial)")
    api4 = MockSolaxAPI()
    api4.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api4, "send_command_and_wait", new_callable=AsyncMock) as mock_send4:
        mock_send4.return_value = True

        result4 = await api4.exit_vpp_mode(sn_list=["INV001"], business_type=4)

    if not result4:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args4 = mock_send4.call_args
        payload4 = call_args4[0][1]
        if payload4.get("businessType") != 4:
            print(f"**** ERROR: business_type should be 4 (commercial), got {payload4.get('businessType')} ****")
            failed = True
        else:
            print(f"✓ Custom business_type (commercial) correct")

    # Test 5: Failed command execution
    print("Test 5: Failed command execution")
    api5 = MockSolaxAPI()
    api5.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api5, "send_command_and_wait", new_callable=AsyncMock) as mock_send5:
        mock_send5.return_value = False

        result5 = await api5.exit_vpp_mode(sn_list=["INV001"])

    if result5:
        print(f"**** ERROR: Should return False on failure ****")
        failed = True
    else:
        print(f"✓ Failed command execution handled correctly")

    # Test 6: Maximum 10 devices
    print("Test 6: Maximum 10 devices")
    api6 = MockSolaxAPI()
    api6.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api6, "send_command_and_wait", new_callable=AsyncMock) as mock_send6:
        mock_send6.return_value = True

        ten_devices = [f"INV{i:03d}" for i in range(1, 11)]
        result6 = await api6.exit_vpp_mode(sn_list=ten_devices)

    if not result6:
        print(f"**** ERROR: Should return True on success ****")
        failed = True
    else:
        call_args6 = mock_send6.call_args
        payload6 = call_args6[0][1]
        if len(payload6.get("snList")) != 10:
            print(f"**** ERROR: Expected 10 devices, got {len(payload6.get('snList'))} ****")
            failed = True
        else:
            print(f"✓ Maximum 10 devices handled correctly")

    # Test 7: Empty list (edge case)
    print("Test 7: Empty list (edge case)")
    api7 = MockSolaxAPI()
    api7.initialize(client_id="test", client_secret="test", region="eu")

    with patch.object(api7, "send_command_and_wait", new_callable=AsyncMock) as mock_send7:
        mock_send7.return_value = True

        result7 = await api7.exit_vpp_mode(sn_list=[])

    if not result7:
        print(f"**** ERROR: Should return True even with empty list ****")
        failed = True
    else:
        call_args7 = mock_send7.call_args
        payload7 = call_args7[0][1]
        if payload7.get("snList") != []:
            print(f"**** ERROR: Empty list should be preserved, got {payload7.get('snList')} ****")
            failed = True
        else:
            print(f"✓ Empty list handled correctly")

    if not failed:
        print("✓ exit_vpp_mode tests passed")

    return failed
