# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test DEYE Cloud API component
# -----------------------------------------------------------------------------

"""Tests for the DEYE Cloud API component (``deye.py``)."""

import predbat  # noqa: F401  (import first - avoids circular import: config.py does `from predbat import THIS_VERSION`)
import copy
import pytz
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from coordinator import validate_report
from deye import DeyeAPI
from deye_const import DEYE_BASE_URLS, DEYE_TELEMETRY_KEYS, CONFIG_BATTERY_KEYS, DEYE_LATEST_BODY_KEY, DEYE_ENERGY_KEYS
from mock_base import CoordinatorHarness, MockBase
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from tests.discovery_config_helpers import assert_matches_legacy, attach_coordinator, checker_warnings, opt_in_only, site_lines
from tests.test_infra import run_async as run_async_local

# Inverter AC rating handed to test doubles. Self-use TOU slots are written at the
# inverter's rating and a serial with no rating fails closed (see _self_use_power), so any
# test that builds a control payload has to give its serials one.
MOCK_RATED_POWER = 5000.0


class MockDeye(DeyeAPI):
    """Test double: build a DeyeAPI without the full component lifecycle."""

    def __init__(self, auth_method="app_credentials", data_center="eu", inverter_sn=None):
        """Set up a minimal DeyeAPI instance for tests, bypassing ComponentBase.__init__."""
        self.prefix = "predbat"
        self.automatic = False
        self.automatic_ignore_pv = False
        self.data_center = data_center
        self.company_id = ""
        self.app_id = ""
        self.app_secret = "test-secret"
        self.username = ""
        self.password = ""
        self.token_hash = ""
        self.inverter_sn_filter = inverter_sn or []
        self.device_list = []
        self.station_ids = []
        self.device_values = {}
        self.device_battery_config = {}
        self.device_tou_config = {}
        self.device_capacity = {}
        self.device_pack_voltage = {}
        self.device_energy = {}
        self.device_rated_power = {}
        self.battery_nominal_voltage = 0.0
        self.local_schedule = {}
        self.pending_orders = {}
        self.order_poll_count = {}
        self.applied_payload = {}
        self.control_active = set()
        self.cached_values = {}
        self._tier_refreshed = {}
        self._cache_restored = False
        self._soc_floor_warned = set()
        self._self_use_power_warned = set()
        self.log_messages = []
        self.local_tz = pytz.timezone("Europe/London")
        self.base = MagicMock()
        self.base.args = {"user_id": "test-deye-1"}
        self.base.oauth_refresh_provider = None  # As on the real base: no host hook
        # A real clock on the mock base, not a MagicMock attribute: ComponentBase.minutes_now
        # derives from base.now_utc (GH#4804), and MagicMock would answer that arithmetic with a
        # value of its own rather than failing. Tests wanting a particular time of day call
        # set_mock_clock(); writing base.minutes_now alone does nothing.
        self.base.now_utc = datetime.now(pytz.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        self.base.midnight_utc = self.base.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.base.minutes_now = 0
        self._init_oauth(auth_method, "test-token", None, "deye")

    def with_rating(self, *serials, watts=MOCK_RATED_POWER):
        """Record an inverter AC rating for each serial and return self, for chaining."""
        for sn in serials:
            self.device_rated_power[sn] = float(watts)
        return self

    def set_mock_clock(self, minutes_now):
        """Move the mock base's clock to minutes_now past midnight.

        ComponentBase.minutes_now is derived from base.now_utc, so a test that wants a particular
        time of day moves the clock rather than writing base.minutes_now (GH#4804). Both are set
        so a direct base.minutes_now read stays honest too.
        """
        self.base.now_utc = self.base.midnight_utc + timedelta(minutes=minutes_now)
        self.base.minutes_now = minutes_now

    def log(self, message):
        """Capture logs."""
        self.log_messages.append(message)

    def update_success_timestamp(self):
        """No-op for tests."""
        pass


def test_deye_base_url():
    """base_url resolves from the data centre."""
    failed = False
    d = MockDeye(data_center="eu")
    if d.base_url != DEYE_BASE_URLS["eu"]:
        print(f"ERROR: base_url {d.base_url}")
        failed = True
    assert not failed, "test_deye_base_url"


def test_get_device_list_filters_inverters():
    """Only INVERTER devices are kept; sn filter is honoured case-insensitively."""
    failed = False
    # Filter is lower-case while the device serial is upper-case: proves case-insensitivity.
    d = MockDeye(inverter_sn=["inv1"])

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return a station list, then a paginated device list."""
        if endpoint_key == "station_list":
            return {"success": True, "stationList": [{"id": 10}]}
        if endpoint_key == "station_device":
            return {
                "success": True,
                "total": 3,
                "deviceListItems": [
                    {"deviceType": "INVERTER", "deviceSn": "INV1"},
                    {"deviceType": "INVERTER", "deviceSn": "INV2"},
                    {"deviceType": "METER", "deviceSn": "MET9"},
                ],
            }
        return {"success": True}

    with patch.object(d, "_post", side_effect=fake_post):
        devices = run_async_local(d.get_device_list())
    # INV2 is a real inverter but not in the filter, so it must be excluded (proves the sn filter runs);
    # INV1 must survive despite the case mismatch between filter ("inv1") and serial ("INV1").
    if devices != ["INV1"]:
        print(f"ERROR: devices {devices}")
        failed = True
    assert not failed, "test_get_device_list_filters_inverters"


def test_fetch_device_data_maps_keys():
    """dataList key/value pairs map to normalised telemetry via the key table."""
    failed = False
    d = MockDeye()
    data_list = [
        {"key": DEYE_TELEMETRY_KEYS["soc"], "value": "57", "unit": "%"},
        {"key": DEYE_TELEMETRY_KEYS["grid_power"], "value": "-1200", "unit": "W"},
    ]

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return a single device/latest dataList payload."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": data_list}]}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_device_data("INV1"))
    if out.get("soc") != 57.0:
        print(f"ERROR: soc {out.get('soc')}")
        failed = True
    # grid_power is negated into Predbat's convention on the way through
    if out.get("grid_power") != 1200.0:
        print(f"ERROR: grid_power {out.get('grid_power')}")
        failed = True
    if d.device_values.get("INV1", {}).get("soc") != 57.0:
        print("ERROR: not cached")
        failed = True
    assert not failed, "test_fetch_device_data_maps_keys"


# Trimmed verbatim from a live device/latest response (3-phase hybrid, productId
# 0_5411_1). Built from the real keys, NOT from DEYE_TELEMETRY_KEYS, so it fails if the
# key table drifts back to guessed spellings — the earlier map missed every one of these
# and published 0.0 across the board.
LIVE_DATA_LIST = [
    {"key": "RatedPower", "value": "8000.00", "unit": "W"},
    {"key": "TotalSolarPower", "value": "1584.00", "unit": "W"},
    {"key": "TotalGridPower", "value": "25", "unit": "W"},
    {"key": "TotalConsumptionPower", "value": "820", "unit": "W"},
    {"key": "TotalEnergyBuy", "value": "13579.10", "unit": "kWh"},
    {"key": "TotalEnergySell", "value": "11.70", "unit": "kWh"},
    {"key": "TotalActiveProduction", "value": "2198.10", "unit": "kWh"},
    {"key": "TotalConsumption", "value": "14326.40", "unit": "kWh"},
    {"key": "DailyActiveProduction", "value": "4.50", "unit": "kWh"},
    {"key": "DailyEnergyPurchased", "value": "7.00", "unit": "kWh"},
    {"key": "DailyGridFeedIn", "value": "0.00", "unit": "kWh"},
    {"key": "DailyConsumption", "value": "12.80", "unit": "kWh"},
    {"key": "DailyChargingEnergy", "value": "2.80", "unit": "kWh"},
    {"key": "DailyDischargingEnergy", "value": "4.10", "unit": "kWh"},
    {"key": "BatteryVoltage", "value": "53.83", "unit": "V"},
    {"key": "BatteryPower", "value": "-603", "unit": "W"},
    {"key": "SOC", "value": "94", "unit": "%"},
    {"key": "BatteryRatedCapacity", "value": "1200", "unit": "Ah"},
    {"key": "BMSChargeVoltage", "value": "57.60", "unit": "V"},
    {"key": "Temperature- Battery", "value": "27.90", "unit": "℃"},
    {"key": "AC Temperature", "value": "51.60", "unit": "℃"},
]


def test_fetch_device_data_against_live_payload():
    """Every telemetry metric resolves against a real DEYE response, in Predbat's sign convention."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return the captured live device/latest payload."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": LIVE_DATA_LIST}]}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_device_data("INV1"))

    expected = {
        "soc": 94.0,
        "battery_power": -603.0,  # DEYE negative while charging == Predbat negative for charge
        "grid_power": -25.0,  # DEYE +25 importing negated to Predbat's negative-for-import
        "pv_power": 1584.0,
        "load_power": 820.0,
        "temperature": 27.9,
    }
    for name, want in expected.items():
        if abs(out.get(name, 0.0) - want) > 0.001:
            print(f"ERROR: {name} expected {want}, got {out.get(name)}")
            failed = True
    if any("missing expected keys" in m for m in d.log_messages):
        print(f"ERROR: unexpected missing-key warning: {d.log_messages}")
        failed = True
    assert not failed, "test_fetch_device_data_against_live_payload"


def _pv_payload_without_total_solar(extra):
    """The live payload with TotalSolarPower swapped for the given PV keys."""
    return [row for row in LIVE_DATA_LIST if row["key"] != "TotalSolarPower"] + extra


def _fetch_pv(data_list):
    """Run fetch_device_data on data_list, return (pv_power, missing-key warnings)."""
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return the given device/latest dataList."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": data_list}]}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_device_data("INV1"))
    return out.get("pv_power"), [m for m in d.log_messages if "missing expected keys" in m]


def test_fetch_device_data_pv_fallback_keys():
    """Models without TotalSolarPower still report PV power (#5016)."""
    failed = False
    strings = [
        {"key": "DCPowerPV1", "value": "1800.00", "unit": "W"},
        {"key": "DCPowerPV2", "value": "1200.00", "unit": "W"},
        {"key": "DCPowerPV3", "value": "420.00", "unit": "W"},
    ]
    cases = [
        ("TotalDCInputPower is used", _pv_payload_without_total_solar([{"key": "TotalDCInputPower", "value": "3420.00", "unit": "W"}] + strings), 3420.0),
        ("per-string sum when there is no total", _pv_payload_without_total_solar(strings), 3420.0),
        ("TotalSolarPower still wins", LIVE_DATA_LIST + [{"key": "TotalDCInputPower", "value": "9999.00", "unit": "W"}] + strings, 1584.0),
        ("0 W at night is a reading, not a miss", _pv_payload_without_total_solar([{"key": "TotalDCInputPower", "value": "0.00", "unit": "W"}, {"key": "DCPowerPV1", "value": "5.00", "unit": "W"}]), 0.0),
        ("empty total falls through to the strings", _pv_payload_without_total_solar([{"key": "TotalDCInputPower", "value": "", "unit": "W"}] + strings), 3420.0),
        ("null string reading is skipped in the sum", _pv_payload_without_total_solar(strings + [{"key": "DCPowerPV4", "value": None, "unit": "W"}]), 3420.0),
    ]
    for label, data_list, want in cases:
        pv, warnings = _fetch_pv(data_list)
        if pv is None or abs(pv - want) > 0.001:
            print(f"ERROR: {label}: pv_power expected {want}, got {pv}")
            failed = True
        if warnings:
            print(f"ERROR: {label}: unexpected missing-key warning: {warnings}")
            failed = True

    # Nothing usable at all: still zero, and still warned about under the primary key name
    no_pv_cases = [
        ("no PV keys", _pv_payload_without_total_solar([{"key": "DCPowerPVx", "value": "50", "unit": "W"}])),
        ("only empty PV values", _pv_payload_without_total_solar([{"key": "TotalDCInputPower", "value": "", "unit": "W"}, {"key": "DCPowerPV1", "value": None, "unit": "W"}])),
    ]
    for label, data_list in no_pv_cases:
        pv, warnings = _fetch_pv(data_list)
        if pv != 0.0:
            print(f"ERROR: {label}: pv_power expected 0.0, got {pv}")
            failed = True
        if not any("TotalSolarPower" in m for m in warnings):
            print(f"ERROR: {label}: expected a missing-key warning naming TotalSolarPower, got {warnings}")
            failed = True
    assert not failed, "test_fetch_device_data_pv_fallback_keys"


def test_derive_battery_capacity_from_live_payload():
    """Battery capacity is derived from the Ah rating and BMS charge voltage."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return the captured live device/latest payload."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": LIVE_DATA_LIST}]}

    with patch.object(d, "_post", side_effect=fake_post):
        run_async_local(d.fetch_device_data("INV1"))

    # 1200 Ah, BMS charge 57.6 V -> 16 cells -> 51.2 V nominal -> 61.44 kWh
    if abs(d.device_capacity.get("INV1", 0) - 61.44) > 0.01:
        print(f"ERROR: expected 61.44 kWh, got {d.device_capacity.get('INV1')}")
        failed = True
    if abs(d.battery_capacity("INV1") - 61.44) > 0.01:
        print(f"ERROR: battery_capacity returned {d.battery_capacity('INV1')}")
        failed = True
    assert not failed, "test_derive_battery_capacity_from_live_payload"


def test_nominal_pack_voltage_variants():
    """Cell count comes from the BMS charge target; there is no guessed default."""
    failed = False
    d = MockDeye()
    cases = [
        (57.6, 51.2, "16S from BMS charge voltage"),
        (28.8, 25.6, "8S from BMS charge voltage"),
        (403.2, 358.4, "112S HV pack scales with no configuration"),
        (0.0, 0.0, "no BMS charge voltage means no safe inference"),
    ]
    for bms, want, label in cases:
        got = d.nominal_pack_voltage(bms)
        if abs(got - want) > 0.01:
            print(f"ERROR: {label}: expected {want}, got {got}")
            failed = True
    # An explicit override wins over everything, including a reported charge voltage
    d.battery_nominal_voltage = 102.4
    if d.nominal_pack_voltage(57.6) != 102.4:
        print(f"ERROR: configured nominal should win, got {d.nominal_pack_voltage(57.6)}")
        failed = True
    if d.nominal_pack_voltage(0.0) != 102.4:
        print(f"ERROR: configured nominal should apply without a charge voltage, got {d.nominal_pack_voltage(0.0)}")
        failed = True
    assert not failed, "test_nominal_pack_voltage_variants"


def test_no_capacity_guessed_without_pack_voltage():
    """Without a BMS charge voltage no capacity is invented, and the warning names the fix.

    A guessed soc_max is worse than none: it becomes nominal_capacity, which sets the
    plausibility band that filters Predbat's own find_battery_size() estimator, so a wrong
    value also rejects every correct sample. Leaving it unset keeps that band disabled.
    """
    failed = False
    d = MockDeye()
    flat = {"BatteryRatedCapacity": "1200", "BatteryVoltage": "58.0"}
    if d.derive_battery_capacity("INV1", flat) != 0.0:
        print("ERROR: capacity must not be derived from the resting pack voltage")
        failed = True
    if "INV1" in d.device_capacity:
        print("ERROR: no capacity should be cached")
        failed = True
    warning = [m for m in d.log_messages if "cannot be derived" in m]
    if not warning:
        print(f"ERROR: expected a warning, got {d.log_messages}")
        failed = True
    elif "deye_battery_nominal_voltage" not in warning[0]:
        print(f"ERROR: the warning should name the setting that fixes it: {warning[0]}")
        failed = True
    # With the override supplied the same payload does resolve
    d.battery_nominal_voltage = 51.2
    if abs(d.derive_battery_capacity("INV1", flat) - 61.44) > 0.01:
        print(f"ERROR: expected 61.44 kWh with the override, got {d.derive_battery_capacity('INV1', flat)}")
        failed = True
    assert not failed, "test_no_capacity_guessed_without_pack_voltage"


def test_battery_capacity_scales_config_battery_amp_hours():
    """config/battery reports battCapacity in Ah and must be scaled, not published as kWh.

    Regression: the live response is {"battCapacity": 1200} for the same pack device/latest
    reports as BatteryRatedCapacity 1200 Ah. Returning it raw told Predbat the battery was
    1200 kWh.
    """
    failed = False
    d = MockDeye()
    d.device_capacity["INV1"] = 61.44
    d.device_pack_voltage["INV1"] = 51.2
    d.device_battery_config["INV1"] = {CONFIG_BATTERY_KEYS["capacity"]: 1200}
    got = d.battery_capacity("INV1")
    if abs(got - 61.44) > 0.01:
        print(f"ERROR: expected 1200Ah scaled to 61.44 kWh, got {got}")
        failed = True
    # A config response that carries no usable capacity falls back to the derived value
    d.device_battery_config["INV1"] = {}
    if abs(d.battery_capacity("INV1") - 61.44) > 0.01:
        print(f"ERROR: expected the derived 61.44, got {d.battery_capacity('INV1')}")
        failed = True
    # Without a known pack voltage there is nothing to scale by, so use the derived value
    d.device_battery_config["INV1"] = {CONFIG_BATTERY_KEYS["capacity"]: 1200}
    d.device_pack_voltage["INV1"] = 0.0
    if abs(d.battery_capacity("INV1") - 61.44) > 0.01:
        print(f"ERROR: expected the derived value without a pack voltage, got {d.battery_capacity('INV1')}")
        failed = True
    assert not failed, "test_battery_capacity_scales_config_battery_amp_hours"


def test_battery_rate_max_from_charge_current():
    """battery_rate_max is maxChargeCurrent scaled to watts by the nominal pack voltage."""
    failed = False
    d = MockDeye()
    d.device_pack_voltage["INV1"] = 51.2
    d.device_battery_config["INV1"] = {CONFIG_BATTERY_KEYS["max_charge_current"]: 185}
    # 185 A at 51.2 V nominal = 9472 W. Higher than the 8000 W AC rating on purpose: this
    # is the DC battery-side limit, and inverter_limit constrains the AC side separately.
    if d.battery_rate_max("INV1") != 9472:
        print(f"ERROR: expected 9472 W, got {d.battery_rate_max('INV1')}")
        failed = True
    # No pack voltage means nothing to scale by
    d.device_pack_voltage["INV1"] = 0.0
    if d.battery_rate_max("INV1") != 0.0:
        print(f"ERROR: expected 0.0 without a pack voltage, got {d.battery_rate_max('INV1')}")
        failed = True
    # No config/battery response at all
    d.device_pack_voltage["INV1"] = 51.2
    d.device_battery_config.pop("INV1")
    if d.battery_rate_max("INV1") != 0.0:
        print(f"ERROR: expected 0.0 without config/battery, got {d.battery_rate_max('INV1')}")
        failed = True
    assert not failed, "test_battery_rate_max_from_charge_current"


def test_rated_power_captured_for_inverter_limit():
    """RatedPower is captured from device/latest for Predbat's inverter_limit, in watts."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return the captured live device/latest payload."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": LIVE_DATA_LIST}]}

    with patch.object(d, "_post", side_effect=fake_post):
        run_async_local(d.fetch_device_data("INV1"))

    if d.device_rated_power.get("INV1") != 8000.0:
        print(f"ERROR: expected 8000.0 W, got {d.device_rated_power.get('INV1')}")
        failed = True
    assert not failed, "test_rated_power_captured_for_inverter_limit"


def test_rated_power_survives_a_payload_that_omits_it():
    """A later payload without RatedPower must not wipe a rating captured earlier.

    Coercing an absent key to 0.0 would stop publish_data() emitting the inverter_limit
    sensor and stop the discovery record binding it, even though the device had reported the
    rating on a previous cycle. DEYE responses are demonstrably not always complete —
    config/battery returned "config point not supported" transiently on this same site.
    """
    failed = False
    d = MockDeye()
    payloads = [LIVE_DATA_LIST, [{"key": "SOC", "value": "50"}]]

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: full payload first, then one missing RatedPower."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": payloads.pop(0)}]}

    with patch.object(d, "_post", side_effect=fake_post):
        run_async_local(d.fetch_device_data("INV1"))
        if d.device_rated_power.get("INV1") != 8000.0:
            print(f"ERROR: first poll should capture 8000.0, got {d.device_rated_power.get('INV1')}")
            failed = True
        run_async_local(d.fetch_device_data("INV1"))

    if d.device_rated_power.get("INV1") != 8000.0:
        print(f"ERROR: rating was clobbered by the incomplete payload, got {d.device_rated_power.get('INV1')}")
        failed = True
    # A device that has never reported it still records nothing, so no bogus sensor
    d2 = MockDeye()

    async def fake_post_never(endpoint_key, body):
        """Fake DEYE POST: a payload that never carries RatedPower."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV2", "dataList": [{"key": "SOC", "value": "50"}]}]}

    with patch.object(d2, "_post", side_effect=fake_post_never):
        run_async_local(d2.fetch_device_data("INV2"))
    if "INV2" in d2.device_rated_power:
        print(f"ERROR: expected no rating recorded, got {d2.device_rated_power.get('INV2')}")
        failed = True
    assert not failed, "test_rated_power_survives_a_payload_that_omits_it"


def test_energy_counters_use_the_daily_registers():
    """The energy counters read the Daily registers, not the drifting lifetime accumulators.

    The lifetime "Total*" accumulators are firmware-derived and drift. On a live capture
    TotalConsumption read 14332.40 kWh where the other lifetime counters implied 15475.00
    (buy 13579.20 + PV 2208.30 - sell 11.80 + discharge 5255.90 - charge 5556.60), a 7.4%
    shortfall that made Predbat's learned load too low and under-sized every charge window.
    The Daily registers balanced exactly on that same payload - see
    test_daily_energy_registers_balance_on_the_live_payload.
    """
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return the captured live device/latest payload."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": LIVE_DATA_LIST}]}

    with patch.object(d, "_post", side_effect=fake_post):
        run_async_local(d.fetch_device_data("INV1"))

    energy = d.device_energy.get("INV1", {})
    # The Daily* values from LIVE_DATA_LIST, not the Total* ones (14326.40, 13579.10, ...).
    expected = {"import_today": 7.0, "export_today": 0.0, "pv_today": 4.5, "load_today": 12.8}
    for name, want in expected.items():
        got = energy.get(name)
        if got is None or abs(got - want) > 0.01:
            print(f"ERROR: {name} expected {want} (daily register), got {got}")
            failed = True
    assert not failed, "test_energy_counters_use_the_daily_registers"


def test_daily_energy_registers_balance_on_the_live_payload():
    """The Daily registers are self-consistent, which is why load_today trusts them.

    Guards the key map as a set: if any of these five names drifts to a wrong spelling the
    balance breaks, which is the same failure that hid the original TotalConsumption bug.
    """
    failed = False
    flat = {item["key"]: float(item["value"]) for item in LIVE_DATA_LIST}

    derived = flat["DailyActiveProduction"] + flat["DailyEnergyPurchased"] - flat["DailyGridFeedIn"] + flat["DailyDischargingEnergy"] - flat["DailyChargingEnergy"]
    if abs(derived - flat["DailyConsumption"]) > 0.01:
        print(f"ERROR: daily energy balance {derived} != DailyConsumption {flat['DailyConsumption']}")
        failed = True
    assert not failed, "test_daily_energy_registers_balance_on_the_live_payload"


def test_energy_counters_absent_are_not_invented():
    """A device that reports no energy counters records none, rather than zeros."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: a payload with telemetry but no energy counters."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": [{"key": "SOC", "value": "50"}]}]}

    with patch.object(d, "_post", side_effect=fake_post):
        run_async_local(d.fetch_device_data("INV1"))

    if d.device_energy.get("INV1"):
        print(f"ERROR: expected no energy counters, got {d.device_energy.get('INV1')}")
        failed = True
    assert not failed, "test_energy_counters_absent_are_not_invented"


def test_derive_battery_capacity_without_rating():
    """No Ah rating means no derived capacity, and no bogus zero-capacity sensor."""
    failed = False
    d = MockDeye()
    if d.derive_battery_capacity("INV1", {"BatteryVoltage": "53.83"}) != 0.0:
        print("ERROR: expected 0.0 without a rated capacity")
        failed = True
    if "INV1" in d.device_capacity:
        print("ERROR: should not cache a capacity that could not be derived")
        failed = True
    if d.battery_capacity("INV1") != 0.0:
        print(f"ERROR: expected 0.0, got {d.battery_capacity('INV1')}")
        failed = True
    assert not failed, "test_derive_battery_capacity_without_rating"


def test_fetch_device_data_warns_on_missing_keys():
    """A response without the expected keys warns instead of silently publishing zeros."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return a payload using the old, wrong key spellings."""
        return {"success": True, "deviceDataList": [{"deviceSn": "INV1", "dataList": [{"key": "batterySOC", "value": "57"}]}]}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_device_data("INV1"))
    if out.get("soc") != 0.0:
        print(f"ERROR: expected 0.0 for an unmatched key, got {out.get('soc')}")
        failed = True
    warning = [m for m in d.log_messages if "missing expected keys" in m]
    if not warning:
        print(f"ERROR: expected a missing-key warning, got {d.log_messages}")
        failed = True
    elif "batterySOC" not in warning[0]:
        print(f"ERROR: warning should name the keys the device did return: {warning[0]}")
        failed = True
    assert not failed, "test_fetch_device_data_warns_on_missing_keys"


def test_fetch_battery_config_caches_on_success():
    """A successful config/battery call caches the payload per serial and returns it."""
    failed = False
    d = MockDeye()
    payload = {"success": True, "battCapacity": 100, "battLowCapacity": 10, "maxChargeCurrent": 25}

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: return a successful battery config payload."""
        return payload

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_battery_config("INV1"))
    if out != payload:
        print(f"ERROR: fetch_battery_config return {out}")
        failed = True
    if d.device_battery_config.get("INV1") != payload:
        print(f"ERROR: not cached: {d.device_battery_config}")
        failed = True
    assert not failed, "test_fetch_battery_config_caches_on_success"


def test_fetch_battery_config_failure_returns_empty():
    """A failed config/battery call returns an empty dict and does not cache."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: report a failed battery config lookup."""
        return {"success": False, "msg": "device offline"}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_battery_config("INV1"))
    if out != {}:
        print(f"ERROR: expected empty dict on failure, got {out}")
        failed = True
    if "INV1" in d.device_battery_config:
        print(f"ERROR: should not cache on failure: {d.device_battery_config}")
        failed = True
    assert not failed, "test_fetch_battery_config_failure_returns_empty"


def test_run_first_cycle_publishes_and_configures():
    """First run discovers, publishes and (when automatic) configures."""
    failed = False
    d = MockDeye(auth_method="oauth")
    d.access_token = "tok"
    d.automatic = True
    seq = {"published": 0, "configured": 0}

    async def fake_dev_list():
        """Fake device discovery returning a single inverter serial."""
        d.device_list = ["INV1"]
        return ["INV1"]

    async def fake_data(sn):
        """Fake telemetry fetch caching a single SoC reading."""
        d.device_values[sn] = {"soc": 55.0}
        return d.device_values[sn]

    async def fake_batt(sn):
        """Fake battery config fetch returning an empty payload."""
        return {}

    async def fake_publish():
        """Fake publish that records the call."""
        seq["published"] += 1

    async def fake_pub_sched(sn):
        """Fake schedule publish that is a no-op."""
        pass

    async def fake_get_sched(sn):
        """Fake schedule read returning an empty payload."""
        return {}

    async def fake_auto():
        """Fake automatic_config that records the call."""
        seq["configured"] += 1
        return True

    from unittest.mock import patch

    with patch.multiple(
        d,
        get_device_list=fake_dev_list,
        fetch_device_data=fake_data,
        fetch_battery_config=fake_batt,
        publish_data=fake_publish,
        publish_schedule_settings_ha=fake_pub_sched,
        get_schedule_settings_ha=fake_get_sched,
        automatic_config=fake_auto,
        # Read on the static and config tiers; without a stub, they post the fake token to the live Deye API
        fetch_measure_points=AsyncMock(return_value={}),
        fetch_tou_config=AsyncMock(return_value=[]),
    ):
        ok = run_async_local(d.run(0, True))
    if not ok:
        print("ERROR: run returned falsy")
        failed = True
    if seq["published"] == 0 or seq["configured"] == 0:
        print(f"ERROR: run did not publish/configure {seq}")
        failed = True
    assert not failed, "test_run_first_cycle_publishes_and_configures"


DEYE_LIVE_BATTERY_CONFIG = {"maxChargeCurrent": 185, "maxDischargeCurrent": 185, "battLowCapacity": 14, "battShutDownCapacity": 9, "battCapacity": 1200}


def _deye_fleet(station_ids=(10,)):
    """A MockDeye holding one inverter populated from the live device/latest and config/battery samples.

    The pack voltage and derived capacity come from the component's own derive_battery_capacity()
    run on LIVE_DATA_LIST - test setup is allowed its side effects; the reporter never calls it.
    """
    d = MockDeye()
    sn = "INV1"
    d.device_list = [sn]
    d.station_ids = list(station_ids)
    flat = d._datalist_to_dict(LIVE_DATA_LIST)
    d.device_rated_power[sn] = d._as_float(flat.get("RatedPower"), 0.0)
    d.device_battery_config[sn] = dict(DEYE_LIVE_BATTERY_CONFIG)
    d.derive_battery_capacity(sn, flat)
    return d


def test_deye_catalogue_describes_each_inverter():
    """Each inverter is a DeyeCloud record with the live sample's own ratings."""
    failed = False
    d = _deye_fleet()
    record = d.build_discovery()["inverters"][0]
    checks = [
        (record["device_id"], "deye:INV1"),
        (record["inverter_type"], "DeyeCloud"),
        (record["composition"], "direct"),
        (record["functions"], ["solar", "battery"]),
        (record["hardware_ids"], {"serial": "INV1"}),
        (record["account_ids"], {"station_id": 10}),
        (
            record["capabilities"],
            {
                "support_charge_freeze": True,
                "support_discharge_freeze": True,
                "support_feedin_first": True,
                "can_span_midnight": False,
                "charge_discharge_with_rate": False,
                "charge_control_immediate": False,
                "target_soc_used_for_discharge": True,
            },
        ),
        (
            record["ratings"],
            {"inverter_limit": 8000.0, "battery_min_soc": 14, "battery_capacity_ah": 1200.0},
        ),
    ]
    for actual, expected in checks:
        if actual != expected:
            print("ERROR: expected {!r}, got {!r}".format(expected, actual))
            failed = True
    # Deye holds no grid export or import cap anywhere (deye.py, deye_const.py), so neither rating may appear;
    # soc_max and battery_rate_max are Predbat derivations (scaled by an inferred pack voltage), so entities only (D14)
    for absent in ("export_limit", "import_limit", "inverter_w", "battery_kwh", "soc_max", "battery_rate_max"):
        if absent in record["ratings"]:
            print("ERROR: rating {} must not be reported: {}".format(absent, record["ratings"]))
            failed = True
    if "info" in record:
        print("ERROR: Deye holds no model or firmware, so info must be absent: {}".format(record["info"]))
        failed = True
    if "hybrid" in record:
        print("ERROR: Deye holds nothing that tells a hybrid from an AC-coupled inverter, so hybrid must be absent: {}".format(record["hybrid"]))
        failed = True
    return failed


def test_deye_catalogue_station_id_only_when_unambiguous():
    """A station ID is attributed only when the account has exactly one station: devices are not held per station."""
    failed = False
    for stations, expect in (((10,), {"station_id": 10}), ((10, 11), None), ((), None)):
        record = _deye_fleet(station_ids=stations).build_discovery()["inverters"][0]
        if record.get("account_ids") != expect:
            print("ERROR: stations {} should give account_ids {!r}, got {!r}".format(stations, expect, record.get("account_ids")))
            failed = True
    return failed


def test_deye_catalogue_does_not_derive_capacity():
    """The reporter reads battery_capacity() and never calls derive_battery_capacity(), which logs and writes state."""
    d = _deye_fleet()
    d.derive_battery_capacity = MagicMock(side_effect=AssertionError("the reporter must not call derive_battery_capacity()"))
    d.log_messages.clear()
    d.build_discovery()
    if d.log_messages:
        print("ERROR: build_discovery() logged: {}".format(d.log_messages))
        return True
    return False


def test_deye_catalogue_none_before_discovery():
    """With no inverters there is nothing to describe."""
    if MockDeye().build_discovery() is not None:
        print("ERROR: an empty device_list must report None")
        return True
    return False


def test_deye_catalogue_round_trips_through_validate_report():
    """validate_report() hands every Deye record back unchanged."""
    report = _deye_fleet().build_discovery()
    warnings = []
    cleaned = validate_report(report, "deye", warnings.append)
    if warnings or cleaned.get("inverters") != report["inverters"]:
        print("ERROR: validation changed or warned on the report: {} {}".format(warnings, cleaned.get("inverters")))
        return True
    return False


def test_deye_catalogue_filed_when_first_cycle_defers():
    """run() files the report even on a first cycle that defers startup because the live poll failed.

    `if first and not live_ok: return False` - and the automatic configuration opt-in after it - would otherwise
    swallow the report on exactly the installs whose dump most needs to say what hardware was found.
    Built on test_run_first_cycle_publishes_and_configures(); only fetch_device_data() differs.
    """
    from unittest.mock import patch

    failed = False
    d = MockDeye(auth_method="oauth")
    d.access_token = "tok"
    d.automatic = True
    seq = {"configured": 0}
    reports = []
    d.report_discovery = reports.append

    async def fake_dev_list():
        """Discover one inverter."""
        d.device_list = ["INV1"]
        return ["INV1"]

    async def fake_data(sn):
        """Fail the live poll: refresh_live() treats a falsy result as no data."""
        return {}

    async def fake_batt(sn):
        """Return no battery config."""
        return {}

    async def fake_publish():
        """Publish nothing."""

    async def fake_pub_sched(sn):
        """Publish no schedule."""

    async def fake_get_sched(sn):
        """Read no schedule."""
        return {}

    async def fake_auto():
        """Record that automatic_config() ran."""
        seq["configured"] += 1
        return True

    with patch.multiple(
        d,
        get_device_list=fake_dev_list,
        fetch_device_data=fake_data,
        fetch_battery_config=fake_batt,
        publish_data=fake_publish,
        publish_schedule_settings_ha=fake_pub_sched,
        get_schedule_settings_ha=fake_get_sched,
        automatic_config=fake_auto,
        # Read on the static and config tiers; without a stub, they post the fake token to the live Deye API
        fetch_measure_points=AsyncMock(return_value={}),
        fetch_tou_config=AsyncMock(return_value=[]),
    ):
        ok = run_async_local(d.run(0, True))
    if ok:
        print("ERROR: run() should defer startup (return False) when the first live poll fails")
        failed = True
    if seq["configured"]:
        print("ERROR: automatic_config() must not run on a deferred first cycle")
        failed = True
    if len(reports) != 1 or reports[0]["inverters"][0]["device_id"] != "deye:INV1":
        print("ERROR: the report must be filed before the deferring return, got {}".format(reports))
        failed = True
    return failed


def _deye_driven_fleet(*serials, station_ids=(10,)):
    """A MockDeye whose inverters were each read from the live device/latest and config/battery samples.

    fetch_device_data() fills telemetry, the daily energy counters, RatedPower and the derived pack
    voltage exactly as a live cycle does, so _legacy_bindings() binds every setting it can - gated
    ones included - and the record has to match all of them.
    """
    d = MockDeye()
    d.device_list = list(serials or ("INV1",))
    d.station_ids = list(station_ids)

    async def fake_post(endpoint_key, body):
        """Answer device/latest with the live sample for whichever serial was asked for."""
        return {"success": True, "deviceDataList": [{"deviceSn": body[DEYE_LATEST_BODY_KEY][0], "dataList": LIVE_DATA_LIST}]}

    with patch.object(d, "_post", side_effect=fake_post):
        for sn in d.device_list:
            run_async_local(d.fetch_device_data(sn))
            d.device_battery_config[sn] = dict(DEYE_LIVE_BATTERY_CONFIG)
    return d


def test_deye_record_rebuilds_inverter_def():
    """Completeness: the record alone, with no INVERTER_DEF row as a base, rebuilds the DeyeCloud row."""
    for record in validated_inverters(_deye_driven_fleet("INV1").build_discovery()):
        assert_definition_complete(record, DeyeAPI.WRITE_AND_POLL_SLEEP)
    return False


def test_deye_record_agrees_with_automatic_config():
    """Agreement both ways: every setting the previous automatic configuration bound is in the record, and the record binds nothing else."""
    d = _deye_driven_fleet("INV1")
    records = validated_inverters(d.build_discovery())
    captured = d._legacy_bindings()
    for index, record in enumerate(records):
        assert_record_agrees(record, captured, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index)
    # The fixture drives every conditional binding, so this proves the full set rather than a subset
    for name in ("pv_power", "pv_today", "load_today", "import_today", "export_today", "soc_max", "battery_min_soc", "battery_rate_max", "inverter_limit", "schedule_write_button"):
        assert name in records[0]["entities"], (name, sorted(records[0]["entities"]))
    return False


def test_deye_two_inverters_give_two_distinct_records():
    """Two inverters give two records binding the same settings to different, per-serial entities."""
    d = _deye_driven_fleet("INV1", "INV2")
    records = validated_inverters(d.build_discovery())
    assert [record["device_id"] for record in records] == ["deye:INV1", "deye:INV2"], records
    captured = d._legacy_bindings()
    for index, record in enumerate(records):
        assert_definition_complete(record, DeyeAPI.WRITE_AND_POLL_SLEEP)
        assert_record_agrees(record, captured, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index)
    first, second = records[0]["entities"], records[1]["entities"]
    assert set(first) == set(second), (sorted(first), sorted(second))
    same = [name for name in first if first[name]["entity_id"] == second[name]["entity_id"]]
    assert not same, "entity ids shared between inverters: {}".format(same)
    return False


def test_deye_record_keeps_pv_when_automatic_ignore_pv():
    """automatic_ignore_pv is the user's opt-out, not a device fact (D11): the record still carries pv_power and pv_today."""
    d = _deye_driven_fleet("INV1")
    d.automatic_ignore_pv = True
    record = validated_inverters(d.build_discovery())[0]
    captured = d._legacy_bindings()
    assert "pv_power" not in captured and "pv_today" not in captured, sorted(captured)
    assert record["entities"]["pv_power"]["entity_id"] == d._sensor_name("INV1", "pv_power"), record["entities"].get("pv_power")
    assert record["entities"]["pv_today"]["entity_id"] == d._sensor_name("INV1", "pv_today"), record["entities"].get("pv_today")
    assert_record_agrees(record, captured)
    assert_record_binds_nothing_extra(record, captured, allowed_extra=("pv_power", "pv_today"))
    return False


def test_deye_record_is_per_device_in_a_mixed_fleet():
    """Each record lists what its own inverter publishes (D10), except an energy total, which every inverter must report.

    The previous automatic configuration bound battery_min_soc, battery_rate_max and each energy counter as ONE list across
    every inverter, so when INV2 has no config/battery it bound the ratings for neither. INV1's record still carries them - its
    sensors are published - and INV2's does not. INV2 has never reported load_today, so neither record binds it.
    """
    d = _deye_driven_fleet("INV1", "INV2")
    d.device_battery_config.pop("INV2")
    d.device_energy["INV2"].pop("load_today")
    records = validated_inverters(d.build_discovery())
    captured = d._legacy_bindings()
    withheld = ("battery_min_soc", "battery_rate_max")
    for name in withheld + ("load_today",):
        assert name not in captured, (name, sorted(captured))
    for index, record in enumerate(records):
        assert_record_agrees(record, captured, index=index)
        assert_record_binds_nothing_extra(record, captured, index=index, allowed_extra=withheld)
    inv1, inv2 = records[0]["entities"], records[1]["entities"]
    for name, leaf in (("battery_min_soc", "battery_reserve_min"), ("battery_rate_max", "battery_rate_max")):
        assert inv1[name]["entity_id"] == d._sensor_name("INV1", leaf), (name, inv1.get(name))
        assert name not in inv2, (name, sorted(inv2))
    assert "load_today" not in inv1 and "load_today" not in inv2, (sorted(inv1), sorted(inv2))
    assert "import_today" in inv1 and "import_today" in inv2, (sorted(inv1), sorted(inv2))
    assert "soc_max" in inv2 and "inverter_limit" in inv2, sorted(inv2)
    assert records[0]["ratings"]["battery_min_soc"] == 14, records[0]["ratings"]
    assert "battery_min_soc" not in records[1]["ratings"], records[1]["ratings"]
    return False


# Automatic configuration through the discovery coordinator

# As long as a real serial: discovery takes a hand-written slot over only by one of MIN_SERIAL_LENGTH characters or more
DY_A, DY_B = "DEYE000111", "DEYE000222"


def test_deye_legacy_bindings():
    """The previous automatic configuration for two inverters: types, count, invert flags and lower-case entity ids."""
    legacy = _deye_driven_fleet(DY_A, DY_B)._legacy_bindings()
    assert legacy["inverter_type"] == ["DeyeCloud", "DeyeCloud"] and legacy["num_inverters"] == 2, legacy
    for flag in ("grid_power_invert", "battery_power_invert", "load_power_invert"):
        assert legacy[flag] == [False, False], (flag, legacy[flag])
    assert legacy["soc_percent"] == ["sensor.predbat_deye_deye000111_soc", "sensor.predbat_deye_deye000222_soc"], legacy["soc_percent"]
    assert legacy["reserve"] == ["number.predbat_deye_deye000111_battery_schedule_reserve", "number.predbat_deye_deye000222_battery_schedule_reserve"], legacy["reserve"]
    assert MockDeye()._legacy_bindings() == {}, "nothing with no inverter"
    return False


def test_deye_legacy_bindings_write_no_none():
    """Drift guard: the previous configuration never wrote None, so Deye needs no reset_settings."""
    for serials in (("INV1",), (DY_A, DY_B)):
        legacy = _deye_driven_fleet(*serials)._legacy_bindings()
        assert legacy
        for setting, value in legacy.items():
            assert value is not None and None not in (value if isinstance(value, list) else [value]), (setting, value)
    return False


def test_deye_record_keeps_total_through_partial_poll():
    """A total an inverter has reported stays in its record when a later poll leaves the counters out."""
    d = _deye_driven_fleet("INV1")
    d.build_discovery()
    d.device_energy["INV1"] = {}
    record = validated_inverters(d.build_discovery())[0]
    assert record["entities"]["load_today"]["entity_id"] == d._sensor_name("INV1", "load_today"), record["entities"].get("load_today")
    return False


def _deye_run_patches(d, telemetry=True):
    """A context manager patching the network calls run() makes: one inverter, its telemetry (or none) and settings."""

    async def fake_dev_list():
        """Discover one inverter."""
        d.device_list = ["INV1"]
        return ["INV1"]

    async def fake_data(sn):
        """A SoC reading, or nothing when the poll fails."""
        if not telemetry:
            return {}
        d.device_values[sn] = {"soc": 55.0}
        return d.device_values[sn]

    return patch.multiple(
        d,
        get_device_list=fake_dev_list,
        fetch_device_data=fake_data,
        fetch_battery_config=AsyncMock(return_value={}),
        publish_data=AsyncMock(),
        publish_schedule_settings_ha=AsyncMock(),
        get_schedule_settings_ha=AsyncMock(return_value={}),
        fetch_measure_points=AsyncMock(return_value={}),
        fetch_tou_config=AsyncMock(return_value=[]),
    )


def test_deye_run_does_not_opt_in_before_live_poll():
    """A first cycle whose live poll fails defers without opting in; a later good one opts in."""
    d = MockDeye(auth_method="oauth")
    d.access_token = "tok"
    d.automatic = True
    opt_ins, _ = opt_in_only(d)
    with _deye_run_patches(d, telemetry=False):
        assert run_async_local(d.run(0, True)) is False
    assert opt_ins == [], opt_ins
    d._tier_refreshed.pop("live", None)
    with _deye_run_patches(d):
        assert run_async_local(d.run(60, True)) is True
    assert len(opt_ins) == 1, opt_ins
    return False


def _deye_site(serials=(DY_A, DY_B), apps_yaml=None, setup=None):
    """_deye_driven_fleet(serials) on a real Coordinator after one cycle of run()'s two calls: (base, d, harness). setup(d) runs before it."""
    d = _deye_driven_fleet(*serials)
    d.automatic = True
    if setup:
        setup(d)
    base, harness = attach_coordinator(d, "deye", apps_yaml)
    d.file_discovery_report()
    run_async_local(d.configure_until_done())
    d.file_discovery_report()
    return base, d, harness


def test_deye_run_configures_through_discovery():
    """run() with automatic on configures args through the coordinator, making no set_arg call of its own."""
    d = MockDeye(auth_method="oauth")
    d.access_token = "tok"
    d.automatic = True
    base, harness = attach_coordinator(d, "deye")
    d.set_arg = MagicMock()
    d.set_arg_auto = MagicMock()
    with _deye_run_patches(d):
        assert run_async_local(d.run(0, True)) is True
    assert not d.set_arg.call_count and not d.set_arg_auto.call_count, (d.set_arg.call_args_list, d.set_arg_auto.call_args_list)
    assert base.args["inverter_type"] == ["DeyeCloud"] and base.args["num_inverters"] == 1, base.args
    return False


def test_accept_deye_one_inverter():
    """Through the real Coordinator: args equal the previous configuration for one inverter and the checker is quiet."""
    base, d, harness = _deye_site((DY_A,))
    lines = site_lines(d, harness)
    assert_matches_legacy(base, d)
    assert checker_warnings(lines, "DEYE") == [], lines
    assert "DEYE: discovery configuration matches the previous automatic configuration" in lines, lines
    return False


def test_accept_deye_two_inverters():
    """Two inverters configure as the previous automatic configuration did and the checker is quiet."""
    base, d, harness = _deye_site()
    lines = site_lines(d, harness)
    assert_matches_legacy(base, d)
    assert checker_warnings(lines, "DEYE") == [], lines
    return False


def test_accept_deye_apps_yaml_holds_old_config():
    """An apps.yaml holding the previous configuration names each serial, so discovery takes both slots over."""
    old = _deye_driven_fleet(DY_A, DY_B)._legacy_bindings()
    base, d, harness = _deye_site(apps_yaml=old)
    lines = site_lines(d, harness)
    assert base.args["num_inverters"] == 2 and base.args["inverter_type"] == ["DeyeCloud", "DeyeCloud"], (base.args.get("num_inverters"), base.args.get("inverter_type"))
    assert len(base.args["load_today"]) == 2, base.args["load_today"]
    assert_matches_legacy(base, d)
    assert checker_warnings(lines, "DEYE") == [], lines
    assert not [line for line in lines if "configured by hand" in line], lines
    return False


def test_accept_deye_manual_slot_kept():
    """A hand-written GivTCP slot stays slot 0 and the two inverters take slots 1 and 2."""
    base, d, harness = _deye_site(apps_yaml={"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]})
    lines = site_lines(d, harness)
    assert base.args["inverter_type"] == ["GE", "DeyeCloud", "DeyeCloud"] and base.args["num_inverters"] == 3, base.args
    assert_matches_legacy(base, d, offset=1)
    assert checker_warnings(lines, "DEYE") == [], lines
    return False


def test_accept_deye_rating_falls_back_per_slot():
    """B reports no RatedPower: A's inverter_limit is bound, B keeps the user's apps.yaml value at its slot."""

    def no_rating_for_b(d):
        """B reports no RatedPower."""
        del d.device_rated_power[DY_B]

    base, d, harness = _deye_site(apps_yaml={"inverter_limit": [5000, 3600]}, setup=no_rating_for_b)
    lines = site_lines(d, harness)
    assert base.args["inverter_limit"] == [d._sensor_name(DY_A, "inverter_limit"), 3600], base.args.get("inverter_limit")
    expected = "Warn: DEYE no RatedPower reported by {}, set inverter_limit in apps.yaml for it, as a list with one entry per inverter".format(DY_B)
    assert lines.count(expected) == 1, lines
    assert checker_warnings(lines, "DEYE") == [], lines
    return False


def _deye_polled(base, harness, energy):
    """A DeyeAPI for two inverters on base's Coordinator whose live poll brings back energy[serial] totals, or nothing for a serial not named.

    Ratings are as restore_state() brings them back from the cache, so only the energy totals depend on the poll.
    """
    d = MockDeye(auth_method="oauth")
    d.access_token = "tok"
    d.automatic = True
    fleet = _deye_driven_fleet(DY_A, DY_B)
    for name in ("device_battery_config", "device_pack_voltage", "device_rated_power", "device_capacity"):
        setattr(d, name, copy.deepcopy(getattr(fleet, name)))
    d.base = base
    d.component_name = "deye"
    harness.register("deye", d)

    async def fake_dev_list():
        """Discover both inverters."""
        d.device_list = [DY_A, DY_B]
        return d.device_list

    async def fake_data(sn):
        """A SoC reading and the totals in energy, or nothing when the poll fails."""
        if sn not in energy:
            return {}
        d.device_energy[sn] = {total: 1.0 for total in energy[sn]}
        d.device_values[sn] = {"soc": 55.0}
        return d.device_values[sn]

    d.patches = patch.multiple(
        d,
        get_device_list=fake_dev_list,
        fetch_device_data=fake_data,
        fetch_battery_config=AsyncMock(return_value={}),
        publish_data=AsyncMock(),
        publish_schedule_settings_ha=AsyncMock(),
        get_schedule_settings_ha=AsyncMock(return_value={}),
        fetch_measure_points=AsyncMock(return_value={}),
        fetch_tou_config=AsyncMock(return_value=[]),
    )
    return d


def _deye_poll(d, first=True):
    """One run() cycle with a live poll."""
    d._tier_refreshed.pop("live", None)
    with d.patches:
        return run_async_local(d.run(0 if first else 60, first))


def _deye_restart(first_poll):
    """Configure two inverters, then restart: a new DeyeAPI on the same Coordinator whose first poll brings back first_poll.

    The totals must be untouched by that cycle and, after a complete poll, bound for both inverters with the checker quiet.
    """
    everything = {DY_A: tuple(DEYE_ENERGY_KEYS), DY_B: tuple(DEYE_ENERGY_KEYS)}
    base = MockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = {}
    base.apps_yaml_override_warned = set()
    assert _deye_poll(_deye_polled(base, harness, everything)) is True
    before = {total: copy.deepcopy(base.args.get(total)) for total in DEYE_ENERGY_KEYS}
    assert all(len(value or []) == 2 for value in before.values()), before

    writes = []
    real_set_arg = base.set_arg

    def set_arg(key, value, index=None):
        """Record the write, then make it."""
        writes.append((key, copy.deepcopy(value)))
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    polled = dict(first_poll)
    d = _deye_polled(base, harness, polled)
    _deye_poll(d)
    assert {total: base.args.get(total) for total in DEYE_ENERGY_KEYS} == before, ({total: base.args.get(total) for total in DEYE_ENERGY_KEYS}, before)

    polled.update(everything)
    assert _deye_poll(d, first=not d.automatic_config_done) is True
    for total in DEYE_ENERGY_KEYS:
        assert base.args.get(total) == [d._sensor_name(sn, total) for sn in (DY_A, DY_B)], (total, base.args.get(total))
    assert not [write for write in writes if write[0] in DEYE_ENERGY_KEYS and write[1] is None], writes
    assert checker_warnings(d.log_messages + harness.log_lines, "DEYE") == [], d.log_messages + harness.log_lines


def test_accept_deye_restart_with_a_failed_first_poll():
    """Case A: the first live poll after a restart returns nothing, and no energy total is lost."""
    _deye_restart({})
    return False


def test_accept_deye_restart_missing_a_total():
    """Case B: one inverter leaves load_today out of the first poll after a restart, and it stays bound."""
    _deye_restart({DY_A: tuple(DEYE_ENERGY_KEYS), DY_B: tuple(total for total in DEYE_ENERGY_KEYS if total != "load_today")})
    return False


def test_accept_deye_record_wins_over_user_rating():
    """An apps.yaml soc_max is replaced by the inverter's own sensor, as the previous configuration did."""
    base, d, harness = _deye_site((DY_A,), apps_yaml={"soc_max": [10]})
    lines = site_lines(d, harness)
    assert base.args["soc_max"] == [d._sensor_name(DY_A, "battery_capacity")], base.args.get("soc_max")
    assert checker_warnings(lines, "DEYE") == [], lines
    return False


def test_get_station_ids_failure_returns_empty():
    """A failed station/list warns and yields no station ids rather than raising."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: every endpoint reports a failure."""
        return {"success": False, "msg": "boom"}

    with patch.object(d, "_post", side_effect=fake_post):
        stations = run_async_local(d.get_station_ids())
    if stations != []:
        print(f"ERROR: stations {stations}")
        failed = True
    if not any("station/list failed" in m for m in d.log_messages):
        print(f"ERROR: no station/list warning: {d.log_messages}")
        failed = True
    assert not failed, "test_get_station_ids_failure_returns_empty"


def test_get_device_list_device_failure_and_pagination():
    """A failed station/device page warns and stops; a full page against a larger total fetches the next page."""
    failed = False
    d = MockDeye()

    # (a) The first page reports a failure: warn and stop with no devices.
    async def fake_post_fail(endpoint_key, body):
        """Fake DEYE POST: stations resolve, devices fail."""
        if endpoint_key == "station_list":
            return {"success": True, "stationList": [{"id": 10}]}
        return {"success": False, "msg": "boom"}

    with patch.object(d, "_post", side_effect=fake_post_fail):
        devices = run_async_local(d.get_device_list())
    if devices != []:
        print(f"ERROR: devices {devices}")
        failed = True
    if not any("station/device failed" in m for m in d.log_messages):
        print(f"ERROR: no station/device warning: {d.log_messages}")
        failed = True

    # (b) Pagination: a full first page (== the fixed page size) against a larger total
    # must fetch the next page before stopping.
    d2 = MockDeye()
    pages = {
        1: {"success": True, "total": 150, "deviceListItems": [{"deviceType": "INVERTER", "deviceSn": f"INV{i:03d}"} for i in range(100)]},
        2: {"success": True, "total": 150, "deviceListItems": [{"deviceType": "INVERTER", "deviceSn": f"INV{i:03d}"} for i in range(100, 150)]},
    }

    async def fake_post_pages(endpoint_key, body):
        """Fake DEYE POST: serve device pages by requested page number."""
        if endpoint_key == "station_list":
            return {"success": True, "stationList": [{"id": 10}]}
        return pages[body["page"]]

    with patch.object(d2, "_post", side_effect=fake_post_pages):
        devices = run_async_local(d2.get_device_list())
    if len(devices) != 150 or devices[0] != "INV000" or devices[-1] != "INV149":
        print(f"ERROR: pagination lost devices: {len(devices)} {devices[:2]} {devices[-2:]}")
        failed = True
    assert not failed, "test_get_device_list_device_failure_and_pagination"


def test_fetch_device_data_empty_rows():
    """A success body with no deviceDataList rows yields no telemetry, not a zeroed one."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: success but no rows."""
        return {"success": True, "deviceDataList": []}

    with patch.object(d, "_post", side_effect=fake_post):
        out = run_async_local(d.fetch_device_data("INV1"))
    if out != {}:
        print(f"ERROR: expected empty telemetry, got {out}")
        failed = True
    if "INV1" in d.device_values:
        print("ERROR: empty rows must not cache device values")
        failed = True
    assert not failed, "test_fetch_device_data_empty_rows"


def test_fetch_measure_points_and_station_latest_failures():
    """The read-only first-cycle reads fail soft: a failure body warns and yields {}."""
    failed = False
    d = MockDeye()

    async def fake_post(endpoint_key, body):
        """Fake DEYE POST: every endpoint reports a failure."""
        return {"success": False, "msg": "boom"}

    with patch.object(d, "_post", side_effect=fake_post):
        measures = run_async_local(d.fetch_measure_points("INV1"))
        latest = run_async_local(d.fetch_station_latest(10))
    if measures != {}:
        print(f"ERROR: measure points {measures}")
        failed = True
    if latest != {}:
        print(f"ERROR: station latest {latest}")
        failed = True
    if not any("device/measurePoints failed" in m for m in d.log_messages):
        print(f"ERROR: no measurePoints warning: {d.log_messages}")
        failed = True
    if not any("station/latest failed" in m for m in d.log_messages):
        print(f"ERROR: no station/latest warning: {d.log_messages}")
        failed = True
    assert not failed, "test_fetch_measure_points_and_station_latest_failures"


def test_run_token_and_oauth_gates():
    """run()'s two credential gates: a failed app-credentials login and an invalid OAuth token both skip the run."""
    failed = False

    # (a) app_credentials with no token: a failing fetch_token skips the run.
    d = MockDeye(auth_method="app_credentials")

    async def fake_fetch_token():
        """Simulate a failed login."""
        return False

    with patch.object(d, "fetch_token", side_effect=fake_fetch_token):
        ok = run_async_local(d.run(0, True))
    if ok:
        print("ERROR: run should skip when the token is unavailable")
        failed = True
    if not any("token unavailable" in m for m in d.log_messages):
        print(f"ERROR: no token warning: {d.log_messages}")
        failed = True

    # (b) OAuth mode with an invalid token: the OAuth check failure skips the run.
    d2 = MockDeye(auth_method="oauth")

    async def fake_oauth_invalid(*args, **kwargs):
        """Simulate an OAuth check that fails."""
        return False

    with patch.object(d2, "check_and_refresh_oauth_token", side_effect=fake_oauth_invalid):
        ok = run_async_local(d2.run(0, True))
    if ok:
        print("ERROR: run should skip when the OAuth token is invalid")
        failed = True
    if not any("OAuth token invalid" in m for m in d2.log_messages):
        print(f"ERROR: no OAuth warning: {d2.log_messages}")
        failed = True
    assert not failed, "test_run_token_and_oauth_gates"


def test_run_reports_no_inverters():
    """Discovery finding nothing ends the run with an error, before any publish."""
    failed = False
    d = MockDeye(auth_method="oauth")

    async def fake_oauth_ok(*args, **kwargs):
        """Simulate a successful OAuth check."""
        return True

    async def fake_dev_list():
        """Simulate discovery finding nothing."""
        d.device_list = []
        return []

    with patch.object(d, "check_and_refresh_oauth_token", side_effect=fake_oauth_ok):
        with patch.object(d, "get_device_list", side_effect=fake_dev_list):
            ok = run_async_local(d.run(0, True))
    if ok:
        print("ERROR: run should fail with no inverters")
        failed = True
    if not any("no inverters found" in m for m in d.log_messages):
        print(f"ERROR: no error log: {d.log_messages}")
        failed = True
    assert not failed, "test_run_reports_no_inverters"


def test_run_survives_schedule_read_failure():
    """A schedule read that explodes is logged per device and the run still completes."""
    failed = False
    d = MockDeye(auth_method="oauth")

    async def fake_oauth_ok(*args, **kwargs):
        """Simulate a successful OAuth check."""
        return True

    async def fake_dev_list():
        """Fake device discovery returning a single inverter serial."""
        d.device_list = ["INV1"]
        return ["INV1"]

    async def fake_data(sn):
        """Fake telemetry fetch caching a single SoC reading."""
        d.device_values[sn] = {"soc": 55.0}
        return d.device_values[sn]

    async def fake_batt(sn):
        """Fake battery config fetch returning an empty payload."""
        return {}

    async def fake_publish():
        """Fake publish that is a no-op."""
        pass

    async def fake_pub_sched(sn):
        """Fake schedule publish that is a no-op."""
        pass

    with patch.object(d, "check_and_refresh_oauth_token", side_effect=fake_oauth_ok):
        with patch.object(d, "get_device_list", side_effect=fake_dev_list):
            with patch.object(d, "fetch_device_data", side_effect=fake_data):
                with patch.object(d, "fetch_battery_config", side_effect=fake_batt):
                    with patch.object(d, "publish_data", side_effect=fake_publish):
                        with patch.object(d, "publish_schedule_settings_ha", side_effect=fake_pub_sched):
                            with patch.object(d, "get_schedule_settings_ha", side_effect=RuntimeError("schedule read exploded")):
                                with patch.object(d, "fetch_measure_points", AsyncMock(return_value={})):
                                    with patch.object(d, "fetch_tou_config", AsyncMock(return_value=[])):
                                        ok = run_async_local(d.run(0, True))
    if not ok:
        print("ERROR: run should complete despite the schedule read failure")
        failed = True
    if not any("schedule read failed" in m for m in d.log_messages):
        print(f"ERROR: no schedule-read warning: {d.log_messages}")
        failed = True
    assert not failed, "test_run_survives_schedule_read_failure"


def test_run_survives_order_poll_exception():
    """An exploding order poll is logged and counted, deferring the order rather than losing it."""
    failed = False
    d = MockDeye(auth_method="oauth")
    d.pending_orders["INV1"] = "ord-1"

    async def fake_oauth_ok(*args, **kwargs):
        """Simulate a successful OAuth check."""
        return True

    async def fake_dev_list():
        """Fake device discovery returning a single inverter serial."""
        d.device_list = ["INV1"]
        return ["INV1"]

    async def fake_data(sn):
        """Fake telemetry fetch caching a single SoC reading."""
        d.device_values[sn] = {"soc": 55.0}
        return d.device_values[sn]

    async def fake_batt(sn):
        """Fake battery config fetch returning an empty payload."""
        return {}

    async def fake_publish():
        """Fake publish that is a no-op."""
        pass

    async def fake_pub_sched(sn):
        """Fake schedule publish that is a no-op."""
        pass

    with patch.object(d, "check_and_refresh_oauth_token", side_effect=fake_oauth_ok):
        with patch.object(d, "get_device_list", side_effect=fake_dev_list):
            with patch.object(d, "fetch_device_data", side_effect=fake_data):
                with patch.object(d, "fetch_battery_config", side_effect=fake_batt):
                    with patch.object(d, "publish_data", side_effect=fake_publish):
                        with patch.object(d, "publish_schedule_settings_ha", side_effect=fake_pub_sched):
                            with patch.object(d, "get_schedule_settings_ha", AsyncMock(return_value={})):
                                with patch.object(d, "fetch_measure_points", AsyncMock(return_value={})):
                                    with patch.object(d, "fetch_tou_config", AsyncMock(return_value=[])):
                                        with patch.object(d, "poll_order", side_effect=RuntimeError("poll exploded")):
                                            ok = run_async_local(d.run(0, True))
    if not ok:
        print("ERROR: run should complete despite the order poll failure")
        failed = True
    if not any("order poll failed" in m for m in d.log_messages):
        print(f"ERROR: no order-poll warning: {d.log_messages}")
        failed = True
    if d.order_poll_count.get("INV1") != 1:
        print(f"ERROR: poll count not incremented: {d.order_poll_count}")
        failed = True
    assert not failed, "test_run_survives_order_poll_exception"


def test_final_logs_shutdown():
    """final() logs the shutdown line and does not raise."""
    failed = False
    d = MockDeye()
    run_async_local(d.final())
    if not any("DeyeAPI shutdown" in m for m in d.log_messages):
        print(f"ERROR: no shutdown log: {d.log_messages}")
        failed = True
    assert not failed, "test_final_logs_shutdown"


def run_deye_api_tests(my_predbat):
    """Run all DEYE API tests."""
    failed = False
    for name, fn in [
        ("base_url", test_deye_base_url),
        ("device_list_filter", test_get_device_list_filters_inverters),
        ("fetch_device_data", test_fetch_device_data_maps_keys),
        ("fetch_device_data_live_payload", test_fetch_device_data_against_live_payload),
        ("fetch_device_data_pv_fallback", test_fetch_device_data_pv_fallback_keys),
        ("fetch_device_data_missing_keys", test_fetch_device_data_warns_on_missing_keys),
        ("derive_battery_capacity", test_derive_battery_capacity_from_live_payload),
        ("nominal_pack_voltage", test_nominal_pack_voltage_variants),
        ("no_capacity_guess", test_no_capacity_guessed_without_pack_voltage),
        ("battery_capacity_amp_hours", test_battery_capacity_scales_config_battery_amp_hours),
        ("battery_rate_max", test_battery_rate_max_from_charge_current),
        ("rated_power_captured", test_rated_power_captured_for_inverter_limit),
        ("rated_power_not_clobbered", test_rated_power_survives_a_payload_that_omits_it),
        ("energy_counters_daily_registers", test_energy_counters_use_the_daily_registers),
        ("daily_energy_balance", test_daily_energy_registers_balance_on_the_live_payload),
        ("energy_counters_absent", test_energy_counters_absent_are_not_invented),
        ("derive_capacity_no_rating", test_derive_battery_capacity_without_rating),
        ("fetch_battery_config_success", test_fetch_battery_config_caches_on_success),
        ("fetch_battery_config_failure", test_fetch_battery_config_failure_returns_empty),
        ("run_first_cycle", test_run_first_cycle_publishes_and_configures),
        ("catalogue_describes_each_inverter", test_deye_catalogue_describes_each_inverter),
        ("catalogue_station_id_only_when_unambiguous", test_deye_catalogue_station_id_only_when_unambiguous),
        ("catalogue_does_not_derive_capacity", test_deye_catalogue_does_not_derive_capacity),
        ("catalogue_none_before_discovery", test_deye_catalogue_none_before_discovery),
        ("catalogue_round_trips", test_deye_catalogue_round_trips_through_validate_report),
        ("catalogue_filed_when_first_cycle_defers", test_deye_catalogue_filed_when_first_cycle_defers),
        ("record_rebuilds_inverter_def", test_deye_record_rebuilds_inverter_def),
        ("record_agrees_with_automatic_config", test_deye_record_agrees_with_automatic_config),
        ("two_inverters_two_records", test_deye_two_inverters_give_two_distinct_records),
        ("record_keeps_pv_when_ignored", test_deye_record_keeps_pv_when_automatic_ignore_pv),
        ("record_is_per_device_in_mixed_fleet", test_deye_record_is_per_device_in_a_mixed_fleet),
        ("legacy_bindings", test_deye_legacy_bindings),
        ("legacy_bindings_write_no_none", test_deye_legacy_bindings_write_no_none),
        ("record_keeps_total_through_partial_poll", test_deye_record_keeps_total_through_partial_poll),
        ("run_does_not_opt_in_before_live_poll", test_deye_run_does_not_opt_in_before_live_poll),
        ("run_configures_through_discovery", test_deye_run_configures_through_discovery),
        ("accept_one_inverter", test_accept_deye_one_inverter),
        ("accept_two_inverters", test_accept_deye_two_inverters),
        ("accept_apps_yaml_holds_old_config", test_accept_deye_apps_yaml_holds_old_config),
        ("accept_manual_slot_kept", test_accept_deye_manual_slot_kept),
        ("accept_rating_falls_back_per_slot", test_accept_deye_rating_falls_back_per_slot),
        ("accept_record_wins_over_user_rating", test_accept_deye_record_wins_over_user_rating),
        ("accept_restart_with_a_failed_first_poll", test_accept_deye_restart_with_a_failed_first_poll),
        ("accept_restart_missing_a_total", test_accept_deye_restart_missing_a_total),
        ("station_ids_failure", test_get_station_ids_failure_returns_empty),
        ("device_list_failure_and_pagination", test_get_device_list_device_failure_and_pagination),
        ("fetch_device_data_empty_rows", test_fetch_device_data_empty_rows),
        ("measure_points_station_latest_failures", test_fetch_measure_points_and_station_latest_failures),
        ("run_token_and_oauth_gates", test_run_token_and_oauth_gates),
        ("run_reports_no_inverters", test_run_reports_no_inverters),
        ("run_survives_schedule_read_failure", test_run_survives_schedule_read_failure),
        ("run_survives_order_poll_exception", test_run_survives_order_poll_exception),
        ("final_logs_shutdown", test_final_logs_shutdown),
    ]:
        try:
            if fn():
                print(f"  FAILED: deye_api.{name}")
                failed = True
        except Exception as e:
            print(f"  EXCEPTION in deye_api.{name}: {e}")
            import traceback

            traceback.print_exc()
            failed = True
    return failed
