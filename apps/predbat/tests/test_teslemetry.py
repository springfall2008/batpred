# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
"""Unit tests for the TeslemetryAPI component (Tesla Powerwall via Teslemetry)."""

import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch, AsyncMock

import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from tests.test_infra import create_aiohttp_mock_response, create_aiohttp_mock_session, run_async
from teslemetry import (
    TeslemetryAPI,
    OPERATION_MODES,
    OPTIONS_TIME_FULL,
    DEFAULT_SCHEDULE,
    FORCED_ASSERT_SECONDS,
    CHARGE_STALL_SECONDS,
    CHARGE_STALL_RETRY_SECONDS,
    EXPORT_RULES,
    SITE_INFO_RECHECK_SECONDS,
    SITE_INFO_BOOT_RECHECK_SECONDS,
    SIGNAL_BASE_TIER,
    HOLD_STATE_MAX_AGE_SECONDS,
    HOLD_STATE_REFRESH_SECONDS,
)


class FakeStorage:
    """In-memory stand-in for the Storage component."""

    def __init__(self):
        """Create the empty in-memory store."""
        self.saved = {}

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Record saved data keyed on (module, filename)."""
        self.saved[(module, filename)] = data
        return True

    async def load(self, module, filename):
        """Return previously saved data or None."""
        return self.saved.get((module, filename))


class MockTeslemetryAPI(TeslemetryAPI):
    """TeslemetryAPI test double that avoids ComponentBase initialisation."""

    mock_storage = None

    def __init__(self):
        """Initialise the mock with captured state instead of ComponentBase wiring."""
        self.api_key = "test_token"
        self.site_id = "123456"
        self.site_filter = []
        self.base_url = "https://api.teslemetry.com"
        self.prefix = "predbat"
        self.api_auth_failed = False
        self.last_live_poll = 0
        self.last_energy_poll = 0
        self._last_forced_assert = 0
        self._live_battery_power = None
        self._charge_stall_since = None
        self._charge_stall_resent_at = None
        self.site_info_done = False
        self.last_soc = None
        self.last_live_status = {}
        self._unplanned_export_since = None
        self._unplanned_export_clear_since = None
        self._unplanned_export_checked = None
        self._unplanned_export_peak_w = 0
        self.soc_max_real = False
        self.reset_soc_estimate()
        self.dashboard_items = {}
        self.log_messages = []
        self.entity_states = {}
        self.mock_responses = {}
        self.requests_made = []
        self._last_sent = {}
        self.api_stop = False
        self.component_loop = None
        self._assert_request = 0
        self._assert_requested_at = None
        self._assert_lock = asyncio.Lock()
        self._mode_changed_at = None
        self._hold_lift = None
        self._charged_since_hold = False
        self.schedule = copy.deepcopy(DEFAULT_SCHEDULE)
        self.pending_schedule = copy.deepcopy(DEFAULT_SCHEDULE)
        self.schedule_loaded = False
        self.automatic = False
        self.automatic_done = False
        # Production defaults this on (GH#5186); the double keeps the real-rate path so the tests
        # written against it still exercise that path, and the TBC tests opt in explicitly.
        self.tbc_control = False
        self.hybrid_override = None
        self.battery_export_override = None
        self.battery_export_permitted = True
        self._battery_export_warned = False
        self._battery_export_reported = None
        self._hybrid_reported = None
        self._last_site_info_check = 0
        self._boot_recheck_done = False
        self._device_drift = {}
        self.battery_type = None
        self.powerwall_3 = False
        self._reserve_band_warned = False
        self._hold_level = None
        self._hold_topping_up = False
        self._hold_kind = None
        self._hold_dirty = False
        self._hold_saved_at = None
        self.args_set = {}
        # OAuth state (production sets these via _init_oauth in initialize, which the mock bypasses).
        self.auth_method = "api_key"
        self.access_token = None
        self.token_expires_at = None
        self.provider_name = "tesla"
        self.oauth_failed = False
        self._refresh_in_progress = False
        self.token_hash = ""
        self.oauth_failed_reason = ""
        self._same_token_count = 0
        self._forced_refresh_after = 0
        # automatic_config drives Predbat's own config switches (e.g. inverter_hybrid) through
        # ComponentBase.set_state_external, which is the only path that updates the matching
        # CONFIG_ITEMS value. Capture those writes rather than plain entity states so tests can
        # tell a real config change from a display-only publish.
        self.external_states = {}
        # get_arg mirrors _rate_base's: the keyword-only "d" never matches the "default=" keyword
        # ComponentBase.get_arg forwards, so it returns None - i.e. not read-only. That preserves
        # the behaviour tests had before this double existed, when _is_read_only()'s missing-base
        # guard returned False.
        # components=None: no discovery coordinator, as on a bare base (ComponentBase._coordinator() reads it directly)
        self.base = SimpleNamespace(ha_interface=SimpleNamespace(set_state_external=self._capture_external), get_arg=lambda a, d=None, **k: d, components=None)

    async def _capture_external(self, entity_id, state, attributes=None):
        """Capture set_state_external calls made against Predbat's own config entities."""
        if attributes is None:
            attributes = {}
        self.external_states[entity_id] = state

    @property
    def storage(self):
        """Return the fake storage component for tests (None by default)."""
        return self.mock_storage

    def log(self, msg):
        """Capture log messages."""
        self.log_messages.append(msg)

    def dashboard_item(self, entity, state, attributes, app=None):
        """Capture dashboard items (mirrors production dashboard_item, which also calls through to
        set_state_wrapper - so entity_states reflects the latest write here too)."""
        self.dashboard_items[entity] = {"state": state, "attributes": attributes}
        self.entity_states[entity] = state

    def set_state_wrapper(self, entity_id, state, attributes=None):
        """Capture entity state updates."""
        if attributes is None:
            attributes = {}
        self.entity_states[entity_id] = state

    def get_state_wrapper(self, entity_id=None, default=None, **kwargs):
        """Return captured entity state."""
        return self.entity_states.get(entity_id, default)

    def update_success_timestamp(self):
        """No-op for tests."""
        pass

    async def _request(self, method, path, json_body=None):
        """Return canned responses instead of real HTTP."""
        self.requests_made.append((method, path, json_body))
        return self.mock_responses.get(path, None)

    def set_arg(self, arg, value):
        """Capture set_arg calls for automatic_config assertions."""
        self.args_set[arg] = value


def _rate_base(import_p, export_p):
    """A minimal base double exposing flat import/export rate dicts and a local clock for build_tariff.

    now_utc, not now: Predbat keeps one clock, in the configured timezone, and _local_today_weekday
    reads it. A double that carries the wrong name still "works" - the helper falls back to the live
    wall clock - so the name matters here.

    get_arg's keyword-only "d" never matches the "default=" keyword ComponentBase.get_arg forwards
    with, so it always falls through to its own None default (never the caller's default) - which
    reads as not read-only since bool(None) is False. This matches how
    test_teslemetry_run_boots_without_reconcile wires its own base double - so _is_read_only() (consulted
    by sync_tariff) can be called against this double without every test needing its own override.
    """
    from types import SimpleNamespace
    from datetime import datetime

    rate_import = {m: import_p for m in range(0, 2880)}
    rate_export = {m: export_p for m in range(0, 2880)}
    return SimpleNamespace(rate_import=rate_import, rate_export=rate_export, minutes_now=0, now_utc=datetime(2026, 7, 20, 12, 0), local_tz=None, get_arg=lambda a, d=None, **k: d)


LIVE_STATUS = {
    "response": {
        "percentage_charged": 55.5,
        "battery_power": 1200,
        "solar_power": 800,
        "load_power": 600,
        "grid_power": -1400,
        "island_status": "on_grid",
    }
}

SITE_INFO = {
    "response": {
        "nameplate_energy": 13500,
        "default_real_mode": "self_consumption",
        "backup_reserve_percent": 20,
        "tariff_content_v2": {"code": "PREDBAT-NORMAL"},
    }
}

SITE_INFO_FULL = {
    "response": {
        "nameplate_energy": 13500,
        "nameplate_power": 11500,
        "max_site_meter_power_ac": 11500,
        "default_real_mode": "self_consumption",
        "backup_reserve_percent": 20,
        "tariff_content_v2": {"code": "PREDBAT-NORMAL"},
    }
}

# A real-world Powerwall 2 site_info (identifiers replaced). Note the nesting: batteries,
# customer_preferred_export_rule and net_meter_mode live under components, NOT at the top level -
# publish_site_info republishes the response wholesale partly so that distinction cannot be got wrong.
# max_site_meter_power_ac carries the 1e9 "unlimited" sentinel.
SITE_INFO_AC_POWERWALL = {
    "response": {
        "site_name": "Home",
        "default_real_mode": "self_consumption",
        "backup_reserve_percent": 4,
        "installation_date": "2023-04-27T14:12:19+01:00",
        "version": "26.18.3 184289b9",
        "battery_count": 1,
        "nameplate_power": 5000,
        "nameplate_energy": 13500,
        "max_site_meter_power_ac": 1000000000,
        "min_site_meter_power_ac": -1000000000,
        "installation_time_zone": "Europe/London",
        "components": {
            "solar": True,
            "solar_type": "pv_panel",
            "battery": True,
            "grid": True,
            "backup": True,
            "gateway": "teg",
            "battery_type": "ac_powerwall",
            "grid_services_enabled": False,
            "customer_preferred_export_rule": "pv_only",
            "net_meter_mode": "battery_ok",
            "gateways": [{"part_name": "Tesla Backup Gateway 2", "serial_number": "CN322313G3J054"}],
            "batteries": [{"part_name": "Powerwall 2", "serial_number": "TG123022000237", "nameplate_max_charge_power": 5000, "nameplate_max_discharge_power": 5000, "nameplate_energy": 13500}],
        },
        "tariff_content": {"code": "PREDBAT-NORMAL"},
        "tariff_content_v2": {"code": "PREDBAT-NORMAL"},
    }
}

# A real Powerwall 3 with one DC expansion pack (identifiers replaced, display-only settings trimmed).
# There is no top-level nameplate_energy: the gateway carries the SYSTEM total (27 kWh, expansion
# included), battery_count counts the expansion, and batteries[] lists only the expansion - with every
# rating zero. min_site_meter_power_ac is the export limit in fractional kW; max_ is the 1e9 sentinel.
SITE_INFO_PW3_EXPANSION = {
    "response": {
        "id": "REDACTED-GATEWAY-DIN",
        "site_name": "Test Site",
        "backup_reserve_percent": 4,
        "default_real_mode": "autonomous",
        "installation_date": "2026-01-01T00:00:00Z",
        "components": {
            "grid": True,
            "solar": True,
            "backup": True,
            "battery": True,
            "gateway": "teg",
            "gateways": [
                {
                    "device_id": "00000000-0000-0000-0000-000000000001",
                    "din": "1707000-30-L--TG000000000000",
                    "serial_number": "TG000000000000",
                    "part_number": "1707000-30-L",
                    "part_type": 4,
                    "part_name": "Powerwall 3",
                    "is_active": True,
                    "firmware_version": "26.34.0 7d707328",
                    "nameplate_power_watts": 11040,
                    "nameplate_energy_watts": 27000,
                }
            ],
            "batteries": [
                {
                    "device_id": "00000000-0000-0000-0000-000000000003",
                    "din": "1807000-20-B--TG000000000001",
                    "serial_number": "TG000000000001",
                    "part_number": "1807000-20-B",
                    "part_name": "Unknown",
                    "nameplate_max_charge_power": 0,
                    "nameplate_max_discharge_power": 0,
                    "nameplate_energy": 0,
                    "is_active": True,
                }
            ],
            "load_meter": True,
            "solar_type": "pv_panel",
            "tou_capable": True,
            "battery_type": "solar_powerwall",
            "net_meter_mode": "battery_ok",
            "customer_preferred_export_rule": "pv_only",
            "disallow_charge_from_grid_with_solar_installed": True,
        },
        "version": "26.34.0 7d707328",
        "battery_count": 2,
        "nameplate_power": 11040,
        "installation_time_zone": "Europe/London",
        "max_site_meter_power_ac": 1000000000,
        "min_site_meter_power_ac": -2.32,
        "island_config": {"low_soe_limit": 0, "max_frequency_shift_hz": 0.2, "jump_start_soe_threshold": 0, "wait_for_solar_retry_soe": 0},
    }
}

# The GH#5275 reporter's single-pack Powerwall 3: a 9 kW commissioned nameplate, an 80 A supply
# (max_site_meter_power_ac 18.4 kW - the site's import limit, not the inverter's) and a 5 kW DNO export limit.
SITE_INFO_PW3_SUPPLY_METER = {
    "response": {
        "nameplate_power": 8999.900000000001,
        "max_site_meter_power_ac": 18.4,
        "min_site_meter_power_ac": -5,
        "battery_count": 1,
        "components": {"battery_type": "solar_powerwall", "gateways": [{"part_name": "Powerwall 3", "nameplate_power_watts": 9000, "nameplate_energy_watts": 13500}]},
    }
}

TARIFF_RATE_NORMAL = {"response": {"tariff_content_v2": {"version": 1, "utility": "Predbat", "code": "PREDBAT-NORMAL", "name": "Predbat (normal)"}}}

ENERGY_HISTORY = {
    "response": {
        "time_series": [
            {
                "solar_energy_exported": 4000,
                "grid_energy_imported": 2500,
                "grid_energy_exported_from_solar": 1000,
                "grid_energy_exported_from_battery": 500,
                "grid_energy_exported_from_generator": 0,
                "consumer_energy_imported_from_grid": 2000,
                "consumer_energy_imported_from_solar": 1500,
                "consumer_energy_imported_from_battery": 700,
                "consumer_energy_imported_from_generator": 0,
            }
        ]
    }
}


def test_teslemetry_entity_names():
    """Entity helper builds prefixed ids."""
    api = MockTeslemetryAPI()
    assert api.entity("soc") == "sensor.predbat_teslemetry_soc"
    assert api.entity("operation_mode", domain="select") == "select.predbat_teslemetry_operation_mode"


def test_teslemetry_live_status_publishes_sensors():
    """live_status data is published as power/SOC sensors."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    run_async(api.fetch_live_status())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc"]["state"] == 55.5
    assert api.dashboard_items["sensor.predbat_teslemetry_battery_power"]["state"] == 1200
    assert api.dashboard_items["sensor.predbat_teslemetry_grid_power"]["state"] == -1400
    assert api.dashboard_items["sensor.predbat_teslemetry_solar_power"]["state"] == 800
    assert api.dashboard_items["sensor.predbat_teslemetry_load_power"]["state"] == 600


def test_teslemetry_site_info_publishes_soc_max():
    """site_info nameplate energy is published as soc_max in kWh."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5


def test_teslemetry_site_info_seeds_control_entity_states():
    """site_info seeds the operation_mode select and backup_reserve number entity states from the device (display only, no commands)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    run_async(api.fetch_site_info())
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "self_consumption"
    assert api.entity_states["number.predbat_teslemetry_backup_reserve"] == 20
    assert api.requests_made == [("GET", "/api/1/energy_sites/123456/site_info", None)]


def test_teslemetry_energy_today_publishes_kwh():
    """calendar_history energy series is aggregated into daily kWh sensors."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    run_async(api.fetch_energy_today())
    assert api.dashboard_items["sensor.predbat_teslemetry_solar_today"]["state"] == 4.0
    assert api.dashboard_items["sensor.predbat_teslemetry_import_today"]["state"] == 2.5
    assert api.dashboard_items["sensor.predbat_teslemetry_export_today"]["state"] == 1.5
    assert api.dashboard_items["sensor.predbat_teslemetry_load_today"]["state"] == 4.2


def test_teslemetry_site_info_publishes_rate_and_limit():
    """site_info nameplate power and site AC limit are published as W sensors for automatic config."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_battery_rate_max"]["state"] == 11500
    assert api.dashboard_items["sensor.predbat_teslemetry_inverter_limit"]["state"] == 11500


def test_teslemetry_site_info_inverter_limit_from_nameplate_not_supply_meter():
    """inverter_limit is the Powerwall's own AC rating (nameplate_power), not max_site_meter_power_ac,
    which is the site's supply limit at the meter - 18.4 kW on an 80 A service against a 9 kW Powerwall (GH#5275)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_inverter_limit"]["state"] == 9000
    # battery_rate_max is rounded the same way, so discharge is not capped 0.1 W below the AC limit
    assert api.dashboard_items["sensor.predbat_teslemetry_battery_rate_max"]["state"] == 9000


def test_teslemetry_site_info_publishes_export_limit():
    """min_site_meter_power_ac is the site's export limit at the meter, in kW and possibly fractional (GH#5275)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_export_limit"]["state"] == 5000

    # Fractional kW survives: converted to W before rounding, not truncated to 2 kW
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_EXPANSION
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_export_limit"]["state"] == 2320


def test_teslemetry_site_info_export_limit_skipped_when_unlimited_or_absent():
    """No export_limit is published for the -1e9 "unlimited" sentinel or an absent field (GH#5275)."""
    for response in (SITE_INFO_AC_POWERWALL["response"], {"nameplate_power": 5000}):
        api = MockTeslemetryAPI()
        api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": response}
        run_async(api.fetch_site_info())
        assert "sensor.predbat_teslemetry_export_limit" not in api.dashboard_items


def test_teslemetry_site_info_export_limit_zero_means_no_export():
    """A min_site_meter_power_ac of 0 is a site that may not export, so export_limit is published as 0 (GH#5275)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 5000, "min_site_meter_power_ac": 0}}
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_export_limit"]["state"] == 0
    # A 0 W limit is still a limit: the configuration must wire it, not skip it as falsy
    api.site_info_done = True
    assert _apply_legacy(api)["export_limit"] == ["sensor.predbat_teslemetry_export_limit"]
    assert api.args_set["export_limit"] == ["sensor.predbat_teslemetry_export_limit"]


def test_teslemetry_site_info_charge_limit_per_unit_capped_at_nameplate():
    """The charge limit is 5 kW per battery unit (expansion packs included), capped at nameplate_power, on every
    Powerwall and control path - fleet data: 5.0 kW on a single Powerwall 3 whatever its nameplate, ~9.8 kW with one
    expansion, the 11 kW nameplate with two, and ~5.04 kW per Powerwall 2 unit against a reported 5.5 kW (GH#5275)."""
    three_packs = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    three_packs["response"]["battery_count"] = 3
    two_pw2_units = copy.deepcopy(SITE_INFO_AC_POWERWALL)
    two_pw2_units["response"]["battery_count"] = 2
    two_pw2_units["response"]["nameplate_power"] = 10000
    two_pw2_units["response"]["components"]["batteries"] = [dict(two_pw2_units["response"]["components"]["batteries"][0], nameplate_max_charge_power=5500) for _ in range(2)]
    cases = (
        (SITE_INFO_PW3_SUPPLY_METER, True, 5000),  # 1 pack, 9 kW nameplate
        (SITE_INFO_PW3_EXPANSION, True, 10000),  # 2 packs, 11.04 kW nameplate
        (three_packs, True, 11040),  # 15 kW capped at the nameplate
        (SITE_INFO_PW3_EXPANSION, False, 10000),  # the reserve-driven path gets the same limit
        (SITE_INFO_AC_POWERWALL, True, 5000),  # Powerwall 2
        (two_pw2_units, True, 10000),  # 5 kW per unit, not the reported 5.5 kW
    )
    for response, tbc_control, expected in cases:
        api = MockTeslemetryAPI()
        api.tbc_control = tbc_control
        api.mock_responses["/api/1/energy_sites/123456/site_info"] = response
        run_async(api.fetch_site_info())
        assert api.dashboard_items["sensor.predbat_teslemetry_inverter_limit_charge"]["state"] == expected

    # The log says which rule set it: the per-unit figure, or the nameplate cap
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_EXPANSION
    run_async(api.fetch_site_info())
    assert any("inverter_limit_charge = 10000 W" in message and "5000 W per battery unit x 2" in message for message in api.log_messages)
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = three_packs
    run_async(api.fetch_site_info())
    assert any("inverter_limit_charge = 11040 W" in message and "capped at the 11040 W nameplate" in message for message in api.log_messages)

    # With no nameplate_power there is no maximum to cap at, and nothing is published
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"battery_count": 1, "nameplate_energy": 13500}}
    run_async(api.fetch_site_info())
    assert "sensor.predbat_teslemetry_inverter_limit_charge" not in api.dashboard_items


def test_teslemetry_soc_max_from_gateway_energy():
    """A Powerwall 3 has no top-level nameplate_energy but reports the system total, expansion packs included,
    on its gateway - a device value, so it is published as real rather than estimated (GH#5275)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_EXPANSION
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 27.0
    assert api.soc_max_real is True

    # Two gateways that each report their own pack add up
    two_gateways = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    two_gateways["response"]["components"]["gateways"] = [dict(two_gateways["response"]["components"]["gateways"][0], nameplate_energy_watts=13500) for _ in range(2)]
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = two_gateways
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 27.0

    # Two gateways that each repeat the system total would double it - more than 1.1 x battery_count x 13.5 kWh,
    # so the largest single entry is used instead, and logged
    duplicated = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    duplicated["response"]["components"]["gateways"] = [dict(duplicated["response"]["components"]["gateways"][0]) for _ in range(2)]
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = duplicated
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 27.0
    assert any("nameplate_energy_watts" in message and "largest" in message for message in api.log_messages)

    # A top-level nameplate_energy (every Powerwall 2) is preferred over the gateways
    both = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    both["response"]["nameplate_energy"] = 13500
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = both
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5


def test_teslemetry_automatic_config_wires_limits_without_overriding_apps_yaml():
    """automatic_config wires the device-derived limits, but a value the user set in apps.yaml wins (GH#5275) -
    set_arg would silently replace it."""
    api = MockTeslemetryAPI()
    api.tbc_control = True
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    _apply_legacy(api)
    for arg in ("soc_max", "battery_rate_max", "inverter_limit", "inverter_limit_charge", "export_limit"):
        assert api.args_set[arg] == ["sensor.predbat_teslemetry_{}".format(arg)], arg

    user_values = {"soc_max": 13.5, "battery_rate_max": 9000, "inverter_limit": 9000, "inverter_limit_charge": 4000, "export_limit": 3680}
    api = MockTeslemetryAPI()
    api.tbc_control = True
    api.base.args_from_apps_yaml = dict(user_values)
    api.base.apps_yaml_override_warned = set()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    _apply_legacy(api)
    for arg in user_values:
        assert arg not in api.args_set, arg
        assert any("keeping your apps.yaml setting" in message and arg in message for message in api.log_messages), arg


def test_teslemetry_automatic_config_binds_zero_battery_min_soc():
    """automatic_config binds battery_min_soc to the Powerwall's 0% floor, so a set_reserve_min below Predbat's
    4% default is not raised back to 4% - but a battery_min_soc the user set in apps.yaml wins."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    _apply_legacy(api)
    assert api.args_set["battery_min_soc"] == [0], api.args_set.get("battery_min_soc")
    # A constant Predbat supplies rather than a figure the device reports, so it is an entity value stand-in
    # (as SolaX's is), not a rating - spec D14 and section 1.3
    record = _discovery_tesla().build_discovery()["inverters"][0]
    assert record["entities"]["battery_min_soc"] == {"value": 0, "access": "r"}, record["entities"].get("battery_min_soc")
    assert "battery_min_soc" not in record["ratings"], record["ratings"]

    api = MockTeslemetryAPI()
    api.base.args_from_apps_yaml = {"battery_min_soc": 10}
    api.base.apps_yaml_override_warned = set()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_SUPPLY_METER
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    _apply_legacy(api)
    assert "battery_min_soc" not in api.args_set
    assert any("keeping your apps.yaml setting" in message and "battery_min_soc" in message for message in api.log_messages)
    print("  ✓ automatic_config binds battery_min_soc to 0% unless apps.yaml sets it")


def test_teslemetry_live_status_tracks_last_soc():
    """fetch_live_status records the live SOC for the scheduler emulator."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    run_async(api.fetch_live_status())
    assert api.last_soc == 55.5


def _make_real_request_api():
    """Build a MockTeslemetryAPI with the REAL TeslemetryAPI._request bound back in place of the canned override."""
    api = MockTeslemetryAPI()
    api._request = TeslemetryAPI._request.__get__(api)
    return api


def test_teslemetry_request_auth_failure():
    """A 401 response makes the real _request return None and latch api_auth_failed."""

    async def test():
        """Drive the real _request against a mocked 401 response."""
        api = _make_real_request_api()
        mock_response = create_aiohttp_mock_response(status=401, json_data={"error": "unauthorised"})
        mock_session = create_aiohttp_mock_session(mock_response)
        mock_session.request = mock_session.get
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("teslemetry.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                result = await api._request("GET", "/api/1/energy_sites/123456/live_status")
        assert result is None
        assert api.api_auth_failed is True
        assert mock_session.request.call_count == 1  # No retries on auth failure
        assert any("auth failed" in msg for msg in api.log_messages)

    run_async(test())


def test_teslemetry_request_auth_failure_message_by_mode():
    """The 401 warning names the Tesla Fleet API in oauth mode and keeps the Teslemetry wording for api_key mode (GH#6284)."""

    async def test():
        """Drive the real _request against a 401 in each auth mode and compare the warning."""
        messages = {}
        for mode in ("oauth", "api_key"):
            api = _make_real_request_api()
            api.auth_method = mode
            api.access_token = "DEAD"
            api.check_and_refresh_oauth_token = AsyncMock(return_value=True)
            api.handle_oauth_401 = AsyncMock(return_value=False)  # the refresh brought no new token
            mock_session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=401, json_data={}))
            mock_session.request = mock_session.get
            with patch("aiohttp.ClientSession") as mock_session_class:
                mock_session_class.return_value = mock_session
                assert await api._request("GET", "/api/1/energy_sites/123456/live_status") is None
            messages[mode] = [msg for msg in api.log_messages if "(401)" in msg]
        assert any("Tesla Fleet API rejected the OAuth token" in msg for msg in messages["oauth"]), messages
        assert not any("subscription lapsed" in msg for msg in messages["oauth"]), messages
        assert any("Teslemetry auth failed" in msg and "subscription lapsed" in msg for msg in messages["api_key"]), messages

    run_async(test())


def test_teslemetry_request_rate_limit_retry():
    """A 429 response is retried with backoff and the follow-up 200 JSON is returned."""

    async def test():
        """Drive the real _request against a mocked 429-then-200 response sequence."""
        api = _make_real_request_api()
        resp_429 = create_aiohttp_mock_response(status=429, json_data={"error": "rate limited"})
        resp_200 = create_aiohttp_mock_response(status=200, json_data={"response": {"ok": 1}})
        mock_session = create_aiohttp_mock_session(resp_200)
        mock_session.request = MagicMock(side_effect=[resp_429, resp_200])
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("teslemetry.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
                mock_session_class.return_value = mock_session
                result = await api._request("GET", "/api/1/energy_sites/123456/site_info")
        assert result == {"response": {"ok": 1}}
        assert mock_session.request.call_count == 2
        assert mock_sleep.await_count == 1
        assert api.api_auth_failed is False

    run_async(test())


def test_teslemetry_request_success_clears_auth_flag():
    """A 200 response clears a previously latched api_auth_failed flag."""

    async def test():
        """Drive the real _request against a mocked 200 response with the auth flag pre-latched."""
        api = _make_real_request_api()
        api.api_auth_failed = True
        mock_response = create_aiohttp_mock_response(status=200, json_data={"response": {"percentage_charged": 50}})
        mock_session = create_aiohttp_mock_session(mock_response)
        mock_session.request = mock_session.get
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("teslemetry.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                result = await api._request("GET", "/api/1/energy_sites/123456/live_status")
        assert result == {"response": {"percentage_charged": 50}}
        assert api.api_auth_failed is False
        # Raw response is logged for live cross-checking.
        assert any('"percentage_charged": 50' in msg and "response:" in msg for msg in api.log_messages)

    run_async(test())


def _make_run_api_with_fetch_capture(site_info=True, live_status=True, energy_today=True):
    """Build a MockTeslemetryAPI whose fetch methods are stubbed to record calls, returning (api, calls list)."""
    api = MockTeslemetryAPI()
    calls = []

    async def fake_site_info():
        """Record a site_info fetch."""
        calls.append("site_info")
        return site_info

    async def fake_live_status():
        """Record a live_status fetch."""
        calls.append("live_status")
        return live_status

    async def fake_energy_today():
        """Record an energy_today fetch."""
        calls.append("energy_today")
        return energy_today

    api.fetch_site_info = fake_site_info
    api.fetch_live_status = fake_live_status
    api.fetch_energy_today = fake_energy_today
    return api, calls


def test_teslemetry_run_unconfigured_returns_false():
    """run() returns False (not None) when the key is missing or a site cannot be resolved, so ComponentBase treats it as a failed cycle."""
    api, calls = _make_run_api_with_fetch_capture()
    api.api_key = ""
    assert run_async(api.run(0, True)) is False
    assert calls == []
    # No site resolved and /api/1/products returns nothing (no mock registered) -> discovery fails -> run() False.
    api = MockTeslemetryAPI()
    api.site_id = ""
    assert run_async(api.run(0, True)) is False


def test_teslemetry_run_first_success_returns_true():
    """A successful first run fetches everything and returns True; a gated-out steady-state cycle is a successful no-op."""
    api, calls = _make_run_api_with_fetch_capture()
    assert run_async(api.run(0, True)) is True
    assert calls == ["site_info", "live_status", "energy_today"]
    # Gated-out 60s tick: nothing due yet, but the cycle itself is healthy
    calls.clear()
    assert run_async(api.run(60, False)) is True
    assert calls == []
    # Failed live_status poll propagates as a failed cycle
    api, calls = _make_run_api_with_fetch_capture(live_status=False)
    assert run_async(api.run(0, True)) is False


def test_teslemetry_run_auth_failed_only_probes_live_status():
    """While auth-failed, run() probes ONLY live_status on the poll cadence (no site_info/energy, even when first)."""
    api, calls = _make_run_api_with_fetch_capture()
    api.api_auth_failed = True
    # Gated-out tick: no API traffic at all, cycle reports failure to keep backoff
    assert run_async(api.run(60, False)) is False
    assert calls == []
    # Poll due (first=True must NOT sneak in site_info while auth-failed)
    assert run_async(api.run(120, True)) is True
    assert calls == ["live_status"]


def test_teslemetry_run_boots_without_reconcile():
    """A healthy first cycle asserts device state directly, with no tariff-read reconcile call."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.base.get_arg = lambda a, d=None, **k: d  # not read-only
    api.mock_responses["/api/1/products"] = {"response": [{"energy_site_id": 123456}]}
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    api.mock_responses["/api/1/energy_sites/123456/backup"] = {"response": {"code": 201}}
    api.mock_responses["/api/1/energy_sites/123456/grid_import_export"] = {"response": {"code": 201}}
    run_async(api.run(seconds=0, first=True))
    assert not hasattr(api, "reconcile_done")
    assert not any("reconcile" in m.lower() for m in api.log_messages)


def test_teslemetry_boot_resumes_from_persisted_schedule():
    """With a persisted mid-discharge schedule and empty dedupe cache, the first cycle asserts autonomous export."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.base.get_arg = lambda a, d=None, **k: d
    api.schedule = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0},
        "discharge": {"start_time": "00:00:00", "end_time": "23:59:00", "soc": 10, "enable": 1},
    }
    api.schedule_loaded = True
    api.last_soc = 80
    for path in ("operation", "backup", "grid_import_export", "time_of_use_settings"):
        api.mock_responses["/api/1/energy_sites/123456/" + path] = {"response": {"code": 201}}
    run_async(api.assert_device_state(api.evaluate_schedule(12 * 60, 80)))
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "autonomous"
    assert api.entity_states["select.predbat_teslemetry_allow_export"] == "battery_ok"


def test_teslemetry_run_exports_with_aligned_tariff_boost():
    """A committed discharge window active NOW with soc > target fires both per-cycle levers in
    agreement within one cycle: the mode/export-rule commands go autonomous/battery_ok AND the
    synced tariff carries an ON_PEAK sell boost that strictly dominates every real band.

    Drives sync_tariff() followed by assert_device_state(evaluate_schedule(...)) - exactly what
    run() does each healthy cycle - rather than the full run() path, so this does not also need to
    mock the site_info/live_status/energy_today fetch endpoints that are irrelevant here.
    """
    api = MockTeslemetryAPI()
    api.base = _rate_base(28.0, 15.0)  # import 28p, export 15p
    api.base.get_arg = lambda a, d=None, **k: d  # not read-only
    api.schedule = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0},
        "discharge": {"start_time": "00:00:00", "end_time": "23:59:00", "soc": 10, "enable": 1},
    }
    api.schedule_loaded = True
    api.last_soc = 80
    api.get_minutes_now = lambda: 12 * 60  # inside the window, which ends at 23:59
    for path in ("operation", "backup", "grid_import_export", "time_of_use_settings"):
        api.mock_responses["/api/1/energy_sites/123456/" + path] = {"response": {"code": 201}}

    run_async(api.sync_tariff())
    run_async(api.assert_device_state(api.evaluate_schedule(api.get_minutes_now(), api.last_soc)))

    # Lever 1: mode/export-rule commands agree on an active export window (soc 80 > target 10).
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "autonomous"
    assert api.entity_states["select.predbat_teslemetry_allow_export"] == "battery_ok"

    # Lever 2: the synced tariff's sell side carries an ON_PEAK boost, non-empty and strictly above
    # every non-ON_PEAK sell price - proving the boost is present and aligned with the export window.
    tariff_posts = [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/time_of_use_settings")]
    assert len(tariff_posts) == 1
    tariff = tariff_posts[0][2]["tou_settings"]["tariff_content_v2"]
    sell_periods = tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]
    assert sell_periods.get("ON_PEAK", {}).get("periods")
    sell_rates = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]
    boost = sell_rates["ON_PEAK"]
    assert all(boost > price for tier, price in sell_rates.items() if tier != "ON_PEAK")


def test_teslemetry_select_operation_mode():
    """select_event on operation_mode POSTs /operation and updates entity state on success."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    assert ("POST", "/api/1/energy_sites/123456/operation", {"default_real_mode": "backup"}) in api.requests_made
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "backup"


def test_teslemetry_select_failure_keeps_state():
    """Failed command does not update entity state (write_and_poll will retry)."""
    api = MockTeslemetryAPI()
    # No mock response registered -> _request returns None -> command fails
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    assert "select.predbat_teslemetry_operation_mode" not in api.entity_states


def test_teslemetry_command_success_on_low_response_code():
    """_command treats a response.code below 400 as success."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    assert run_async(api._command("operation", {"default_real_mode": "backup"})) is True


def test_teslemetry_command_failure_on_application_error_key():
    """_command treats a body carrying an "error" key as a failure even though _request returned parsed JSON."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"error": "invalid_argument"}
    assert run_async(api._command("operation", {"default_real_mode": "backup"})) is False
    assert any("failed" in msg for msg in api.log_messages)


def test_teslemetry_command_failure_on_high_response_code():
    """_command treats an application-level response.code >= 400 as a failure despite a 2xx transport status."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 401}}
    assert run_async(api._command("operation", {"default_real_mode": "backup"})) is False
    assert any("failed" in msg for msg in api.log_messages)


def test_teslemetry_command_none_response_is_failure():
    """_command returns False when _request itself returns None (unchanged transport-failure behaviour)."""
    api = MockTeslemetryAPI()
    # No mock response registered -> _request returns None
    assert run_async(api._command("operation", {"default_real_mode": "backup"})) is False


def test_teslemetry_number_backup_reserve():
    """number_event on backup_reserve POSTs /backup with an integer percent."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/backup"] = {"response": {"code": 201}}
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", 100))
    assert ("POST", "/api/1/energy_sites/123456/backup", {"backup_reserve_percent": 100}) in api.requests_made
    assert api.entity_states["number.predbat_teslemetry_backup_reserve"] == 100


def test_teslemetry_switch_grid_charging():
    """switch_event maps turn_off to disallow grid charging."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/grid_import_export"] = {"response": {"code": 201}}
    run_async(api.switch_event("switch.predbat_teslemetry_allow_charging_from_grid", "turn_off"))
    assert ("POST", "/api/1/energy_sites/123456/grid_import_export", {"disallow_charge_from_grid_with_solar_installed": True}) in api.requests_made
    assert api.entity_states["switch.predbat_teslemetry_allow_charging_from_grid"] == "off"


def test_teslemetry_select_export_rule():
    """select_event on allow_export POSTs the customer_preferred_export_rule."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/grid_import_export"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_allow_export", "battery_ok"))
    assert ("POST", "/api/1/energy_sites/123456/grid_import_export", {"customer_preferred_export_rule": "battery_ok"}) in api.requests_made
    assert api.entity_states["select.predbat_teslemetry_allow_export"] == "battery_ok"


def test_teslemetry_site_info_latch():
    """site_info fetch is retried on every cycle until success; latch prevents redundant calls once successful."""
    api, calls = _make_run_api_with_fetch_capture(site_info=False, live_status=True, energy_today=True)
    # First cycle: site_info missing, fetch returns False, latch stays False
    assert run_async(api.run(0, True)) is True
    assert calls == ["site_info", "live_status", "energy_today"]
    assert api.site_info_done is False
    # Now provide the site_info mock and unbind fetch_site_info so the real one runs
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    api.fetch_site_info = TeslemetryAPI.fetch_site_info.__get__(api)
    # Re-create the fake live_status/energy_today so they still record and return True
    api.fetch_live_status = _make_run_api_with_fetch_capture(live_status=True)[0].fetch_live_status
    api.fetch_energy_today = _make_run_api_with_fetch_capture(energy_today=True)[0].fetch_energy_today
    # Run again: site_info_done latch should trigger fetch_site_info and succeed
    assert run_async(api.run(300, False)) is True
    # site_info_done should now be True and soc_max should be published
    assert api.site_info_done is True
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5


def test_teslemetry_build_tariff_single_code_real_bands():
    """build_tariff() with no window yields one PREDBAT tariff, GBP, with real bands and no ON_PEAK."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)  # helper below
    tariff = api.build_tariff(None)
    assert tariff["code"] == "PREDBAT"
    assert tariff["currency"] == "GBP"
    assert "ON_PEAK" not in tariff["seasons"]["AllYear"]["tou_periods"]
    assert "ON_PEAK" not in tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]


def test_teslemetry_build_tariff_boost_is_strict_max_on_today_dow():
    """A discharge window adds ON_PEAK above every real band, on today's DOW only (both sides)."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_tariff((1020, 1080), now_min=600)  # 17:00-18:00 window, now 10:00 -> today
    sell_periods = tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]
    # Absolute, independent expectation (GH#4610): Tesla's fromDayOfWeek uses Monday=0, the same
    # convention as plain datetime.weekday() - deliberately NOT routed through _tesla_dow, the
    # function under test, so a wrong mapping there cannot make this assertion trivially pass.
    today_dow = api.base.now_utc.weekday()
    assert set(p["fromDayOfWeek"] for p in sell_periods["ON_PEAK"]["periods"]) == {today_dow}
    boost = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]["ON_PEAK"]
    real = [v for t, v in tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"].items() if t != "ON_PEAK"]
    assert all(boost > v for v in real)
    assert tariff["energy_charges"]["AllYear"]["rates"]["ON_PEAK"] == boost  # buy mirror


def test_teslemetry_build_tariff_fallback_flat_when_no_rates():
    """No base/rates -> flat tariff via the ALL field, still schema-valid, boost still overlays."""
    api = MockTeslemetryAPI()
    api.base = None
    tariff = api.build_tariff(None)
    assert tariff["energy_charges"]["ALL"]["rates"]["ALL"] >= 0


def test_teslemetry_build_tariff_boost_clamps_above_high_rates():
    """Boost is 2x the highest real band when that exceeds the static EXPORT_SELL_RATE floor, and the
    buy-side ON_PEAK mirrors the sell-side boost so grid-charging is discouraged during the window."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=30.0, export_p=60.0)
    tariff = api.build_tariff((1020, 1080), now_min=600)
    sell = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]
    assert sell["SUPER_OFF_PEAK"] == 0.6
    assert sell["ON_PEAK"] == 1.2
    assert tariff["energy_charges"]["AllYear"]["rates"]["ON_PEAK"] == sell["ON_PEAK"]


def test_teslemetry_build_tariff_periods_partition_each_day():
    """Every day-of-week's rendered periods (buy and sell) partition [0, 1440) exactly, boost included."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_tariff((1020, 1080), now_min=600)
    for tou_periods in (tariff["seasons"]["AllYear"]["tou_periods"], tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]):
        for day in range(7):
            # fromDayOfWeek/toDayOfWeek may now span a range (days sharing an identical pattern are
            # consolidated, see _day_runs), so membership is a range check, not exact equality.
            day_periods = {tier: {"periods": [p for p in block["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]]} for tier, block in tou_periods.items()}
            _assert_tou_periods_partition_day(day_periods)


def test_teslemetry_build_tariff_export_window_ending_at_midnight_spares_tomorrow():
    """An export window ending exactly at midnight must not price the whole of the next day at peak.

    _boost_segments splits a midnight-wrapping window into a head on today and a tail on tomorrow. When
    the window ends at 00:00 that tail is empty, and an empty [0, 0) segment renders as
    fromHour/fromMinute/toHour/toMinute all zero - the same encoding _render_side uses for a period
    running to the end of the day. Tomorrow would then carry a full-day ON_PEAK band, priced by
    _boost_price at twice the highest real band, on top of its real bands."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_tariff((1380, 0), now_min=600)  # 23:00 -> 00:00, now 10:00
    today_dow = api.base.now_utc.weekday()
    tomorrow_dow = (today_dow + 1) % 7
    for tou_periods in (tariff["seasons"]["AllYear"]["tou_periods"], tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]):
        boost_days = {day for day in range(7) for p in tou_periods.get("ON_PEAK", {"periods": []})["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]}
        assert boost_days == {today_dow}, "the boost belongs only to today's 23:00-24:00, not to tomorrow"
        for day in range(7):
            day_periods = {tier: {"periods": [p for p in block["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]]} for tier, block in tou_periods.items()}
            _assert_tou_periods_partition_day(day_periods)


def test_teslemetry_build_tariff_consolidates_replicated_days():
    """Days sharing tomorrow's replicated pattern (issue #4346) collapse into ranged periods, not one
    per individual day - 6 near-identical days should render as at most 2 contiguous-day periods per
    tier/time, not 6, and every day must still resolve to exactly one period per tier via range lookup."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_tariff(None)
    for tou_periods in (tariff["seasons"]["AllYear"]["tou_periods"], tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]):
        for tier, block in tou_periods.items():
            for period in block["periods"]:
                assert period["fromDayOfWeek"] <= period["toDayOfWeek"], "period {} for tier {} should not wrap".format(period, tier)
            # Today's own day and the 6 replicated days can span at most 2 runs each (removing one day
            # from a linear 0-6 range leaves at most 2 contiguous remainders) plus today's own entry -
            # so no single tier should ever need more than 3 period entries for a flat rate.
            assert len(block["periods"]) <= 3, "tier {} has {} period entries, expected consolidated ranges (<=3): {}".format(tier, len(block["periods"]), block["periods"])


def test_teslemetry_saving_session_spike_keeps_daily_shape():
    """A scheduled-export/saving-session spike (issue #4346 follow-up) must not flatten the rest of the
    day's rate shape when quantised into Tesla tiers.

    The spike lives in the reserved ON_PEAK boost band, so it is excluded from the 3 real-tier band
    definition. Before the fix, the outlier blew up the [min,max] range and collapsed overnight AND
    the evening peak into one bottom tier - the Powerwall then saw a flat price outside the session
    and lost its normal charge/export signal. Here overnight, midday and the evening peak must each
    resolve to a distinct, monotonically increasing sell tier, while the boosted session sits in
    ON_PEAK above them all.
    """
    from types import SimpleNamespace
    from datetime import datetime

    def agile(offset):
        """An Agile-like export day: overnight 5p, midday 12p, evening peak 25p, half-hourly."""
        day = {}
        for slot in range(48):
            hour = slot // 2
            price = 5.0 if hour < 6 else (25.0 if 16 <= hour < 19 else 12.0)
            for minute in range(slot * 30, slot * 30 + 30):
                day[offset + minute] = price
        return day

    rate_export = {**agile(0), **agile(1440)}
    for minute in range(17 * 60, 18 * 60 + 30):  # 17:00-18:30 saving session already folded into rate_export
        rate_export[minute] = 175.0

    api = MockTeslemetryAPI()
    api.base = SimpleNamespace(rate_import={m: 15.0 for m in range(2880)}, rate_export=rate_export, minutes_now=0, now_utc=datetime(2026, 7, 20, 12, 0), local_tz=None, get_arg=lambda a, d=None, **k: d)
    # Predbat scheduled an export over the session, so build_tariff is called with that window.
    tariff = api.build_tariff((17 * 60, 18 * 60 + 30), now_min=12 * 60)
    sell = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]
    periods = tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]
    # Absolute, independent expectation (GH#4610) - see test_teslemetry_build_tariff_boost_is_strict_max_on_today_dow.
    today = api._local_today_weekday()

    def sell_price_at(minute):
        """Return the sell tier price applying on today's day at the given minute-of-day."""
        for tier, block in periods.items():
            for period in block["periods"]:
                if period["fromDayOfWeek"] <= today <= period["toDayOfWeek"]:
                    start = period["fromHour"] * 60 + period["fromMinute"]
                    end = (period["toHour"] * 60 + period["toMinute"]) or 1440
                    if start <= minute < end:
                        return sell[tier]
        return None

    overnight = sell_price_at(3 * 60)  # real 5p
    midday = sell_price_at(12 * 60)  # real 12p
    eve_peak = sell_price_at(16 * 60)  # real 25p, outside the boosted session
    session = sell_price_at(17 * 60 + 30)  # boosted session
    assert overnight < midday < eve_peak, "daily shape lost: overnight={} midday={} peak={}".format(overnight, midday, eve_peak)
    assert session > eve_peak, "boosted session {} must price above the real peak {}".format(session, eve_peak)


def test_teslemetry_quantise_in_range_excluded_price_no_keyerror():
    """Regression (Copilot review of #4367): in the <=3-distinct branch, an excluded scheduled-export
    slot whose underlying price is WITHIN [min,max] but is not one of the non-excluded distinct prices
    must not KeyError - its tier is overwritten by the boost, so it maps to the nearest distinct tier."""
    from types import SimpleNamespace
    from datetime import datetime

    rate_export = {}
    for minute in range(2880):
        hour = (minute % 1440) // 60
        rate_export[minute] = 5.0 if hour < 7 else 25.0  # only 2 distinct non-excluded prices -> small branch
    for minute in range(17 * 60, 17 * 60 + 30):  # scheduled-export window: in-range unique price 15p
        rate_export[minute] = 15.0

    api = MockTeslemetryAPI()
    api.base = SimpleNamespace(rate_import={m: 15.0 for m in range(2880)}, rate_export=rate_export, minutes_now=0, now_utc=datetime(2026, 7, 20, 12, 0), local_tz=None, get_arg=lambda a, d=None, **k: d)
    tariff = api.build_tariff((17 * 60, 17 * 60 + 30), now_min=12 * 60)  # must not raise
    sell = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]
    periods = tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]
    # Absolute, independent expectation (GH#4610) - see test_teslemetry_build_tariff_boost_is_strict_max_on_today_dow.
    today = api._local_today_weekday()

    def tier_at(minute):
        """Return the sell tier applying on today at the given minute-of-day."""
        for tier, block in periods.items():
            for period in block["periods"]:
                if period["fromDayOfWeek"] <= today <= period["toDayOfWeek"]:
                    start = period["fromHour"] * 60 + period["fromMinute"]
                    end = (period["toHour"] * 60 + period["toMinute"]) or 1440
                    if start <= minute < end:
                        return tier
        return None

    assert sell[tier_at(3 * 60)] < sell[tier_at(12 * 60)]  # overnight 5p still below daytime 25p
    assert tier_at(17 * 60 + 10) == "ON_PEAK"  # the scheduled-export slot is boosted


def _signal_tier_at(tariff, day, minute, sell=False):
    """Return the tier name covering a minute on a day-of-week in a rendered signal tariff."""
    seasons = tariff["sell_tariff"]["seasons"] if sell else tariff["seasons"]
    for tier, block in seasons["AllYear"]["tou_periods"].items():
        for period in block["periods"]:
            if not (period["fromDayOfWeek"] <= day <= period["toDayOfWeek"]):
                continue
            start = period["fromHour"] * 60 + period["fromMinute"]
            end = period["toHour"] * 60 + period["toMinute"]
            if end == 0:
                end = 1440
            if start <= minute < end:
                return tier
    return None


async def _record_tariff(pushed, tariff):
    """Stand in for set_tariff, capturing the tariff that would have been sent."""
    pushed["tariff"] = tariff
    return True


def test_teslemetry_signal_tariff_mirrors_every_day():
    """The signal tariff writes one shape to all seven days, so no day-of-week logic is needed."""
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff((120, 300), (1020, 1140))  # charge 02:00-05:00, export 17:00-19:00
    for day in range(7):
        assert _signal_tier_at(tariff, day, 180) == "SUPER_OFF_PEAK"  # 03:00, inside the charge window
        assert _signal_tier_at(tariff, day, 1080) == "ON_PEAK"  # 18:00, inside the export window
        assert _signal_tier_at(tariff, day, 600) == "PARTIAL_PEAK"  # 10:00, outside both


def test_teslemetry_signal_tariff_fixed_band_prices():
    """Bands carry the fixed signal prices, with buy and sell equal inside both windows."""
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff((120, 300), (1020, 1140))
    assert tariff["energy_charges"]["AllYear"]["rates"] == {"SUPER_OFF_PEAK": 0.0, "PARTIAL_PEAK": 0.5, "ON_PEAK": 1.0}
    assert tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"] == {"SUPER_OFF_PEAK": 0.0, "PARTIAL_PEAK": 0.0, "ON_PEAK": 1.0}


def test_teslemetry_signal_tariff_midnight_wrap_is_two_intervals():
    """A window crossing midnight becomes two ranges on every day and still partitions the day."""
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff((1380, 300), None)  # charge 23:00 -> 05:00
    for day in range(7):
        assert _signal_tier_at(tariff, day, 1410) == "SUPER_OFF_PEAK"  # 23:30, before midnight
        assert _signal_tier_at(tariff, day, 60) == "SUPER_OFF_PEAK"  # 01:00, after midnight
        assert _signal_tier_at(tariff, day, 600) == "PARTIAL_PEAK"  # 10:00, outside
        day_periods = {tier: {"periods": [p for p in block["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]]} for tier, block in tariff["seasons"]["AllYear"]["tou_periods"].items()}
        _assert_tou_periods_partition_day(day_periods)


def test_teslemetry_signal_tariff_charge_window_ending_at_midnight_is_one_interval():
    """A charge window ending exactly at midnight must carve only itself, not a spurious all-day band.

    _window_intervals used to turn a (1380, 0) window into [(1380, 1440), (0, 0)]; the zero-length
    (0, 0) tail renders as fromHour/fromMinute/toHour/toMinute 0,0,0,0, which is byte-identical to
    this module's own end-of-day encoding, so it carved SUPER_OFF_PEAK across the whole day on every
    day of the week (GH#4892 review). This guards both the partition invariant and the actual bands.
    """
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff((1380, 0), None)  # charge 23:00 -> 00:00
    for day in range(7):
        assert _signal_tier_at(tariff, day, 1380) == "SUPER_OFF_PEAK"  # 23:00, inside the charge window
        assert _signal_tier_at(tariff, day, 600) == "PARTIAL_PEAK"  # 10:00, outside - must stay base
        day_periods = {tier: {"periods": [p for p in block["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]]} for tier, block in tariff["seasons"]["AllYear"]["tou_periods"].items()}
        _assert_tou_periods_partition_day(day_periods)


def test_teslemetry_signal_tariff_export_window_ending_at_midnight_is_one_interval():
    """The same midnight-tail bug on the export side must not carve a spurious all-day ON_PEAK band."""
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff(None, (1320, 0))  # export 22:00 -> 00:00
    for day in range(7):
        assert _signal_tier_at(tariff, day, 1320) == "ON_PEAK"  # 22:00, inside the export window
        assert _signal_tier_at(tariff, day, 600) == "PARTIAL_PEAK"  # 10:00, outside - must stay base
        day_periods = {tier: {"periods": [p for p in block["periods"] if p["fromDayOfWeek"] <= day <= p["toDayOfWeek"]]} for tier, block in tariff["seasons"]["AllYear"]["tou_periods"].items()}
        _assert_tou_periods_partition_day(day_periods)


def test_teslemetry_signal_tariff_is_independent_of_the_clock_and_rates():
    """Same windows -> byte-identical tariff whatever the day, time or real rates.

    This is the property that stops a re-push firing at every midnight rollover: the real-rate path
    re-serialises differently once the day index moves, and the signal path must not.
    """
    import json
    from datetime import datetime

    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    first = json.dumps(api.build_signal_tariff((120, 300), (1020, 1140)), sort_keys=True)
    api.base.now_utc = datetime(2026, 7, 23, 3, 30)  # different weekday and time of day
    api.base.rate_import = {minute: 9.0 for minute in range(0, 2880)}  # and different real rates
    second = json.dumps(api.build_signal_tariff((120, 300), (1020, 1140)), sort_keys=True)
    assert first == second


def test_teslemetry_signal_tariff_without_windows_is_flat_base():
    """With neither window committed there is nothing cheap and nothing at peak - only the base band."""
    api = MockTeslemetryAPI()
    tariff = api.build_signal_tariff(None, None)
    assert set(tariff["seasons"]["AllYear"]["tou_periods"]) == {"PARTIAL_PEAK"}
    assert tariff["energy_charges"]["AllYear"]["rates"] == {"PARTIAL_PEAK": 0.5}
    assert tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"] == {"PARTIAL_PEAK": 0.0}


def test_teslemetry_charge_window_accessor():
    """_charge_window mirrors _discharge_window: None unless enabled with a non-empty span."""
    api = MockTeslemetryAPI()
    api.schedule = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, "discharge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0}}
    assert api._charge_window() == (120, 300)
    api.schedule["charge"]["enable"] = 0
    assert api._charge_window() is None
    api.schedule["charge"].update({"enable": 1, "end_time": "02:00:00"})
    assert api._charge_window() is None


def _tbc_api(charge=None, discharge=None, reserve=15):
    """Build a mock API with a committed schedule for the signal-tariff state tests."""
    api = MockTeslemetryAPI()
    api.schedule = {
        "reserve": reserve,
        "charge": charge or {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0},
        "discharge": discharge or {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0},
    }
    return api


def test_teslemetry_tbc_charging_below_target_enables_grid_at_the_real_reserve():
    """Below the charge target the tariff does the work: grid charging on, reserve left where Predbat set it."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1})
    assert api.evaluate_schedule_tbc(3 * 60, 40) == {"export_rule": "pv_only", "grid_charging": True, "reserve": 15, "mode": "autonomous"}


def test_teslemetry_tbc_at_target_holds_on_the_target_with_no_grid():
    """At target it holds on the reserve with grid charging off. Below the 81-99 band the target itself is
    the reserve; it is never 100, which the Powerwall would fill from the grid whatever the grid flag says
    (GH#6046)."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 70, "enable": 1})
    assert api.evaluate_schedule_tbc(3 * 60, 70) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 70, "mode": "autonomous"}


def test_teslemetry_tbc_at_target_in_the_band_holds_at_80():
    """A hold at a charge target in 81-96 uses 80, the highest reserve Tesla honours below the band, not 100 (GH#6046)."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1})
    assert api.evaluate_schedule_tbc(3 * 60, 90) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 80, "mode": "autonomous"}


def test_teslemetry_tbc_hold_deadband_survives_a_one_percent_sag():
    """A freeze charge whose SOC has sagged 1% below the written target still holds, rather than importing; two
    points below is a real shortfall, and charging resumes. Pins both sides of SIGNAL_HOLD_DEADBAND_PERCENT."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 85, "enable": 1})
    assert api.evaluate_schedule_tbc(3 * 60, 84)["grid_charging"] is False
    assert api.evaluate_schedule_tbc(3 * 60, 84)["reserve"] == 80
    # Two points below the target is a real shortfall, not sensor sag, so charging resumes.
    assert api.evaluate_schedule_tbc(3 * 60, 83)["grid_charging"] is True


def test_teslemetry_tbc_export_uses_the_real_reserve_not_the_export_target():
    """Exporting leaves reserve at the real reserve; the export target is advisory under this mode.

    Reserve is not overloaded as an export floor here: Tesla decides how much to move, and window
    length is the lever for the target, so writing the target as a floor would second-guess that.
    """
    api = _tbc_api(discharge={"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}, reserve=5)
    state = api.evaluate_schedule_tbc(18 * 60, 60)
    assert state == {"export_rule": "battery_ok", "grid_charging": False, "reserve": 5, "mode": "autonomous"}


def test_teslemetry_tbc_export_stops_at_the_target():
    """Once down to the target the export rule drops back to pv_only, reserve still the real reserve."""
    api = _tbc_api(discharge={"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}, reserve=5)
    assert api.evaluate_schedule_tbc(18 * 60, 20) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 5, "mode": "autonomous"}


def test_teslemetry_tbc_demand_is_self_consumption_when_the_tariff_is_flat():
    """With no window in the signal tariff it is one flat band, which gives Tesla's optimiser no price
    reason to cover house load, so the idle state uses self_consumption instead (GH#6020)."""
    api = _tbc_api()
    assert api.evaluate_schedule_tbc(12 * 60, 50) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 15, "mode": "self_consumption"}


def test_teslemetry_tbc_demand_is_autonomous_once_a_charge_window_is_committed():
    """A charge window committed ahead of its start is already a 0p band in the tariff, so the mode
    moves to autonomous then rather than at the start, and the charge begins under TBC (GH#6020)."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1})
    assert api.evaluate_schedule_tbc(1 * 60 + 55, 50) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 15, "mode": "autonomous"}


def test_teslemetry_tbc_demand_is_self_consumption_until_the_export_window_starts():
    """The export band is only pushed once the window starts (GH#5960), so until then the tariff is
    flat and the mode is self_consumption; both change together at the start (GH#6020)."""
    api = _tbc_api(discharge={"start_time": "18:10:00", "end_time": "18:30:00", "soc": 13, "enable": 1}, reserve=4)
    assert api.evaluate_schedule_tbc(18 * 60 + 9, 60)["mode"] == "self_consumption"
    assert api.evaluate_schedule_tbc(18 * 60 + 10, 60)["mode"] == "autonomous"
    assert api.evaluate_schedule_tbc(18 * 60 + 30, 60)["mode"] == "self_consumption"


def test_teslemetry_tbc_export_tail_after_a_rounded_end_is_idle():
    """A clock-skewed 18:12-18:33 export has its band end rounded to 18:30 (GH#4887). From then on the
    state is idle, not exporting, so the device is never autonomous over a flat tariff (GH#6020)."""
    api = _tbc_api(discharge={"start_time": "18:12:00", "end_time": "18:33:00", "soc": 13, "enable": 1}, reserve=4)
    exporting = api.evaluate_schedule_tbc(18 * 60 + 20, 60)
    assert exporting["mode"] == "autonomous"
    assert exporting["export_rule"] == "battery_ok"
    tail = api.evaluate_schedule_tbc(18 * 60 + 31, 60)
    assert tail["mode"] == "self_consumption"
    assert tail["export_rule"] == "pv_only"


def test_teslemetry_tbc_midnight_recommit_minute_stays_autonomous():
    """TESLA cannot span midnight, so a 23:30-05:30 charge commits as 23:30-23:59 and re-commits after
    midnight (GH#5748). In the 23:59 minute the window is still committed, so the tariff still has its
    0p band and the mode must not drop to self_consumption for that one cycle."""
    api = _tbc_api(charge={"start_time": "23:30:00", "end_time": "23:59:00", "soc": 90, "enable": 1})
    assert api.evaluate_schedule_tbc(23 * 60 + 59, 50)["mode"] == "autonomous"


def test_teslemetry_tbc_mode_matches_the_pushed_tariff():
    """Minute by minute, the mode is self_consumption exactly when the tariff sync_tariff pushes is flat.

    The two are built from the same committed windows, and this is the property that makes the idle
    mode safe: autonomous is only ever paired with a tariff that has a band in it to act on.
    """
    no_window = {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0}
    schedules = [
        (None, None),
        ({"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, None),
        (None, {"start_time": "18:10:00", "end_time": "18:30:00", "soc": 13, "enable": 1}),
        ({"start_time": "23:30:00", "end_time": "05:30:00", "soc": 90, "enable": 1}, {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}),
        (None, {"start_time": "23:00:00", "end_time": "01:00:00", "soc": 20, "enable": 1}),
        (None, {"start_time": "18:12:00", "end_time": "18:33:00", "soc": 13, "enable": 1}),  # clock-skewed edges
    ]
    for charge, discharge in schedules:
        api = _tbc_api(charge=charge or dict(no_window, soc=100), discharge=discharge or no_window)
        api.base = _rate_base(import_p=28.0, export_p=15.0)
        api.tbc_control = True
        pushed = {}
        api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
        for minute in range(0, 1440):
            api.get_minutes_now = lambda minute=minute: minute
            run_async(api.sync_tariff())
            flat = set(pushed["tariff"]["energy_charges"]["AllYear"]["rates"]) == {SIGNAL_BASE_TIER}
            mode = api.evaluate_schedule_tbc(minute, 50)["mode"]
            assert mode == ("self_consumption" if flat else "autonomous"), "schedule {} {} at minute {}: mode {} with a {} tariff".format(charge, discharge, minute, mode, "flat" if flat else "banded")


def test_teslemetry_tbc_charge_wins_over_an_overlapping_export():
    """Charge is tested first, matching execute.py and the real-rate path's own precedence."""
    api = _tbc_api(
        charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1},
        discharge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 20, "enable": 1},
    )
    assert api.evaluate_schedule_tbc(3 * 60, 40)["grid_charging"] is True


def test_teslemetry_tbc_reserve_hold_in_the_band_holds_at_80_with_grid_off():
    """A hold request in 81-96 is held at 80 with grid charging off, so the battery may drift down for house
    load rather than fill to 100 from the grid (GH#6046)."""
    api = _tbc_api(reserve=86)
    assert api.evaluate_schedule_tbc(12 * 60, 86) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 80, "mode": "self_consumption"}


def test_teslemetry_tbc_reserve_hold_tops_up_once_soc_falls_3_below_the_hold():
    """Once the SOC falls more than SIGNAL_HOLD_TOP_UP_PERCENT below the hold level, reserve 100 with grid
    charging on tops it back up."""
    api = _tbc_api(reserve=86)
    assert api.evaluate_schedule_tbc(12 * 60, 86)["reserve"] == 80
    assert api.evaluate_schedule_tbc(12 * 60, 83.1)["reserve"] == 80
    assert api.evaluate_schedule_tbc(12 * 60, 82.9) == {"export_rule": "pv_only", "grid_charging": True, "reserve": 100, "mode": "self_consumption"}


def test_teslemetry_tbc_reserve_hold_top_up_stops_at_the_hold_level():
    """A top-up runs until the SOC is back at the hold level and no further, then returns to 80 with grid
    charging off - hysteresis, so it does not flip between 80 and 100 just below the trigger."""
    api = _tbc_api(reserve=86)
    api.evaluate_schedule_tbc(12 * 60, 86)
    assert api.evaluate_schedule_tbc(12 * 60, 82.5)["reserve"] == 100
    assert api.evaluate_schedule_tbc(12 * 60, 83.5)["reserve"] == 100
    assert api.evaluate_schedule_tbc(12 * 60, 85.9)["reserve"] == 100
    assert api.evaluate_schedule_tbc(12 * 60, 86.0) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 80, "mode": "self_consumption"}


def test_teslemetry_tbc_reserve_hold_level_survives_the_request_drifting_down():
    """execute rewrites a freeze's reserve as the live SOC each cycle, so the request drifts down with the
    battery. The hold level is the highest request since the hold began, or the top-up would never come."""
    api = _tbc_api(reserve=86)
    api.evaluate_schedule_tbc(12 * 60, 86.4)
    for request, soc in ((85, 85.6), (84, 84.4), (83, 83.2)):
        api.schedule["reserve"] = request
        assert api.evaluate_schedule_tbc(12 * 60, soc)["reserve"] == 80
    api.schedule["reserve"] = 82
    assert api.evaluate_schedule_tbc(12 * 60, 82.9)["reserve"] == 100


def test_teslemetry_tbc_reserve_hold_level_resets_once_the_request_leaves_the_band():
    """A request of 80 or below ends the hold, so the next hold in the band starts from its own level."""
    api = _tbc_api(reserve=90)
    api.evaluate_schedule_tbc(12 * 60, 90)
    api.schedule["reserve"] = 4
    assert api.evaluate_schedule_tbc(12 * 60, 88)["reserve"] == 4
    api.schedule["reserve"] = 84
    assert api.evaluate_schedule_tbc(12 * 60, 82)["reserve"] == 80


def test_teslemetry_tbc_reserve_hold_near_full_uses_100_with_grid_on():
    """A hold request of SIGNAL_HOLD_ROUND_UP_PERCENT or more uses 100: the top-up to full is at most a few
    percent, the smaller deviation from the plan. Grid charging is left on, as a 100% reserve imports anyway."""
    api = _tbc_api(reserve=97)
    assert api.evaluate_schedule_tbc(12 * 60, 97) == {"export_rule": "pv_only", "grid_charging": True, "reserve": 100, "mode": "self_consumption"}


def test_teslemetry_tbc_reserve_band_warning_logs_once():
    """The 81-99 reserve-band diagnostic fires once per instance, not on every cycle, so a trial user
    can see why grid charging is off without the log filling up with a repeat every 5 minutes."""
    api = _tbc_api(reserve=86)
    api.evaluate_schedule_tbc(12 * 60, 50)
    api.evaluate_schedule_tbc(12 * 60, 50)
    warnings = [msg for msg in api.log_messages if "81-99 band" in msg]
    assert len(warnings) == 1
    assert "86%" in warnings[0]


def test_teslemetry_tbc_reserve_of_exactly_100_is_not_reported_as_the_rejected_band():
    """A reserve of exactly 100 is honoured by the device, so it must neither log nor burn the one-shot
    flag - doing so would both misreport 100 as rejected and silence the real 81-99 case afterwards,
    which is the only case the diagnostic exists for. Predbat reaches 100 on its own: execute.py writes
    adjust_reserve(min(soc_percent + 1, 100)), which is exactly 100 on a full battery."""
    api = _tbc_api(reserve=100)
    assert api.evaluate_schedule_tbc(12 * 60, 100)["reserve"] == 100
    assert [msg for msg in api.log_messages if "81-99 band" in msg] == []
    # The genuine band case must still be reported on the same instance afterwards.
    api.schedule["reserve"] = 86
    api.evaluate_schedule_tbc(12 * 60, 85)
    warnings = [msg for msg in api.log_messages if "81-99 band" in msg]
    assert len(warnings) == 1
    assert "86%" in warnings[0]


def test_teslemetry_tbc_reserve_hold_in_a_charge_window_charges_with_grid_on():
    """A band reserve inside a charge window never turns the charge off: the charge itself needs grid
    charging on, and the reserve follows the same hold rule (here a top-up, the SOC being far below it)."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 95, "enable": 1}, reserve=86)
    state = api.evaluate_schedule_tbc(3 * 60, 40)
    assert state["reserve"] == 100
    assert state["grid_charging"] is True


def test_teslemetry_tbc_reserve_band_warning_says_which_way():
    """The one-shot band diagnostic says what was done with the request instead, not only that it was rejected."""
    api = _tbc_api(reserve=86)
    api.evaluate_schedule_tbc(12 * 60, 86)
    warnings = [msg for msg in api.log_messages if "81-99 band" in msg]
    assert len(warnings) == 1
    assert "80%" in warnings[0] and "86%" in warnings[0] and "3%" in warnings[0]


HOLD_T0 = datetime(2026, 11, 8, 3, 0, tzinfo=timezone.utc)


def _hold_api(storage, reserve=86, now=HOLD_T0):
    """A TBC mock with a shared storage and a settable wall clock, for the hold-state persistence tests."""
    api = _tbc_api(reserve=reserve)
    api.mock_storage = storage
    api.clock_now = now
    api._wall_clock = lambda: api.clock_now
    return api


def test_teslemetry_tbc_hold_level_resets_when_the_kind_of_hold_changes():
    """A freeze's hold level must not carry into a hold at a charge target: a freeze at 90 followed directly by
    a hold at target 85 holds near 85, rather than topping up towards the old 90."""
    api = _tbc_api(reserve=90)
    api.evaluate_schedule_tbc(12 * 60, 90)
    api.schedule["reserve"] = 4
    api.schedule["charge"] = {"start_time": "12:00:00", "end_time": "14:00:00", "soc": 85, "enable": 1}
    assert api.evaluate_schedule_tbc(12 * 60 + 5, 88)["reserve"] == 80
    # Within 3% of the new 85 hold, though more than 3% below the freeze's old 90
    assert api.evaluate_schedule_tbc(12 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_tbc_hold_level_resets_when_the_charge_target_changes():
    """A hold at one charge target does not lend its level to a hold at a lower one."""
    api = _tbc_api(charge={"start_time": "12:00:00", "end_time": "14:00:00", "soc": 92, "enable": 1})
    api.evaluate_schedule_tbc(12 * 60 + 5, 92)
    api.schedule["charge"]["soc"] = 85
    assert api.evaluate_schedule_tbc(12 * 60 + 5, 85)["reserve"] == 80
    # Still a hold (within the 1% deadband of 85) and within 3% of it, though far below the old 92
    assert api.evaluate_schedule_tbc(12 * 60 + 5, 84.5)["reserve"] == 80


def test_teslemetry_tbc_hold_survives_a_restart_mid_drift():
    """A restart keeps the hold level: a freeze that began at 86 and has drifted to 84 still tops up below 83,
    not 3% below wherever the battery was when the process came back."""
    storage = FakeStorage()
    api = _hold_api(storage)
    api.evaluate_schedule_tbc(12 * 60, 86)
    api.schedule["reserve"] = 84
    api.evaluate_schedule_tbc(12 * 60, 84.2)
    run_async(api.save_hold_state())
    restarted = _hold_api(storage, reserve=84, now=HOLD_T0 + timedelta(minutes=5))
    run_async(restarted.load_schedule())
    restarted.schedule["reserve"] = 82
    assert restarted.evaluate_schedule_tbc(12 * 60, 82.9)["reserve"] == 100


def test_teslemetry_tbc_hold_survives_a_restart_mid_top_up():
    """A restart part way through a top-up carries on topping up to the hold level."""
    storage = FakeStorage()
    api = _hold_api(storage)
    api.evaluate_schedule_tbc(12 * 60, 86)
    api.schedule["reserve"] = 82
    assert api.evaluate_schedule_tbc(12 * 60, 82.5)["reserve"] == 100
    run_async(api.save_hold_state())
    restarted = _hold_api(storage, reserve=83, now=HOLD_T0 + timedelta(minutes=5))
    run_async(restarted.load_schedule())
    assert restarted.evaluate_schedule_tbc(12 * 60, 83.5)["reserve"] == 100
    assert restarted.evaluate_schedule_tbc(12 * 60, 86.0)["reserve"] == 80


def test_teslemetry_tbc_hold_state_older_than_30_minutes_is_ignored():
    """Saved hold state more than HOLD_STATE_MAX_AGE_SECONDS old is not restored: the hold starts afresh from the
    first request after the restart."""
    storage = FakeStorage()
    api = _hold_api(storage)
    api.evaluate_schedule_tbc(12 * 60, 86)
    run_async(api.save_hold_state())
    restarted = _hold_api(storage, reserve=84, now=HOLD_T0 + timedelta(seconds=HOLD_STATE_MAX_AGE_SECONDS + 60))
    run_async(restarted.load_schedule())
    assert restarted.evaluate_schedule_tbc(12 * 60, 82.9)["reserve"] == 80


def test_teslemetry_tbc_hold_state_from_another_kind_of_hold_is_not_used():
    """Restored state applies only to the same kind of hold: a saved freeze does not set the level of a hold at a
    charge target after the restart."""
    storage = FakeStorage()
    api = _hold_api(storage, reserve=90)
    api.evaluate_schedule_tbc(12 * 60, 90)
    run_async(api.save_hold_state())
    restarted = _hold_api(storage, reserve=4, now=HOLD_T0 + timedelta(minutes=5))
    run_async(restarted.load_schedule())
    restarted.schedule["charge"] = {"start_time": "12:00:00", "end_time": "14:00:00", "soc": 85, "enable": 1}
    assert restarted.evaluate_schedule_tbc(12 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_tbc_hold_state_is_saved_on_change_and_refreshed_while_held():
    """The state is saved when it changes, and re-saved every HOLD_STATE_REFRESH_SECONDS while a hold runs, so a
    long steady hold is still fresh when a restart comes; nothing is written while there is no hold to keep."""
    storage = FakeStorage()
    api = _hold_api(storage, reserve=4)
    api.evaluate_schedule_tbc(12 * 60, 50)
    run_async(api.save_hold_state())
    assert ("teslemetry", "hold") not in storage.saved
    api.schedule["reserve"] = 86
    api.evaluate_schedule_tbc(12 * 60, 86)
    run_async(api.save_hold_state())
    first = storage.saved[("teslemetry", "hold")]
    assert first["level"] == 86 and first["kind"] == "idle" and first["topping_up"] is False
    api.clock_now = HOLD_T0 + timedelta(seconds=HOLD_STATE_REFRESH_SECONDS - 60)
    api.evaluate_schedule_tbc(12 * 60, 85.5)
    run_async(api.save_hold_state())
    assert storage.saved[("teslemetry", "hold")] == first
    api.clock_now = HOLD_T0 + timedelta(seconds=HOLD_STATE_REFRESH_SECONDS + 60)
    api.evaluate_schedule_tbc(12 * 60, 85.2)
    run_async(api.save_hold_state())
    assert storage.saved[("teslemetry", "hold")]["saved_at"] == (HOLD_T0 + timedelta(seconds=HOLD_STATE_REFRESH_SECONDS + 60)).timestamp()


def test_teslemetry_tbc_hold_state_is_cleared_when_the_hold_ends():
    """When the hold ends the saved state is cleared, so a restart afterwards cannot bring the old level back."""
    storage = FakeStorage()
    api = _hold_api(storage)
    api.evaluate_schedule_tbc(12 * 60, 86)
    run_async(api.save_hold_state())
    api.schedule["reserve"] = 4
    api.evaluate_schedule_tbc(12 * 60, 85)
    run_async(api.save_hold_state())
    assert not storage.saved[("teslemetry", "hold")]
    restarted = _hold_api(storage, reserve=84, now=HOLD_T0 + timedelta(minutes=5))
    run_async(restarted.load_schedule())
    assert restarted.evaluate_schedule_tbc(12 * 60, 82.9)["reserve"] == 80


def test_teslemetry_tbc_hold_restarts_when_the_control_state_changes():
    """A change of control state ends the hold, even when the request stays in the band. Here set_reserve_min is
    85, so execute's reset after a freeze at 90 still asks for 85; once the charge is over the hold is 85's, not
    the freeze's 90."""
    W = {"start_time": "12:00:00", "end_time": "13:00:00", "soc": 95, "enable": 1}
    api = _tbc_api(reserve=90)
    api.evaluate_schedule_tbc(11 * 60, 90)
    api.schedule["reserve"] = 85
    api.schedule["charge"] = dict(W)
    api.evaluate_schedule_tbc(12 * 60 + 5, 70)
    api.schedule["charge"]["enable"] = 0
    assert api.evaluate_schedule_tbc(13 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_tbc_hold_restarts_after_an_export():
    """An export between two holds in the band ends the first: the second is held near its own level."""
    api = _tbc_api(reserve=90)
    api.evaluate_schedule_tbc(11 * 60, 90)
    api.schedule["reserve"] = 85
    api.schedule["discharge"] = {"start_time": "12:00:00", "end_time": "13:00:00", "soc": 20, "enable": 1}
    api.evaluate_schedule_tbc(12 * 60 + 5, 88)
    api.schedule["discharge"]["enable"] = 0
    assert api.evaluate_schedule_tbc(13 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_real_rate_charge_window_ends_the_hold():
    """The real-rate charge window sends its target as asked rather than through the hold rule, so it ends the
    hold itself: a later hold at 88 is held near 88, not topped up towards the freeze's 90 before it."""
    api = _tbc_api(reserve=90)
    api.tbc_control = False
    api.evaluate_schedule(11 * 60, 90)
    api.schedule["charge"] = {"start_time": "12:00:00", "end_time": "13:00:00", "soc": 95, "enable": 1}
    api.evaluate_schedule(12 * 60 + 5, 70)
    api.schedule["charge"]["enable"] = 0
    api.schedule["reserve"] = 88
    assert api.evaluate_schedule(13 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_real_rate_export_window_ends_the_hold():
    """The real-rate export window ends the hold the same way."""
    api = _tbc_api(reserve=90)
    api.tbc_control = False
    api.evaluate_schedule(11 * 60, 90)
    api.schedule["discharge"] = {"start_time": "12:00:00", "end_time": "13:00:00", "soc": 20, "enable": 1}
    api.evaluate_schedule(12 * 60 + 5, 88)
    api.schedule["discharge"]["enable"] = 0
    api.schedule["reserve"] = 88
    assert api.evaluate_schedule(13 * 60 + 5, 86.5)["reserve"] == 80


def test_teslemetry_real_rate_charge_window_clears_the_saved_hold():
    """Ending the hold in a real-rate window also clears the saved copy, so a restart cannot bring it back."""
    storage = FakeStorage()
    api = _hold_api(storage, reserve=90)
    api.tbc_control = False
    api.evaluate_schedule(11 * 60, 90)
    run_async(api.save_hold_state())
    api.schedule["charge"] = {"start_time": "12:00:00", "end_time": "13:00:00", "soc": 95, "enable": 1}
    api.evaluate_schedule(12 * 60 + 5, 70)
    run_async(api.save_hold_state())
    assert not storage.saved[("teslemetry", "hold")]


def test_teslemetry_real_rate_reserve_hold_in_the_band_uses_the_same_rule():
    """The real-rate path holds a band reserve the same way, never leaving the device to snap it."""
    api = _tbc_api(reserve=86)
    api.tbc_control = False
    assert api.evaluate_schedule(12 * 60, 86)["reserve"] == 80
    assert api.evaluate_schedule(12 * 60, 82.9)["reserve"] == 100


def test_teslemetry_real_rate_charge_target_in_the_band_is_not_rounded_down():
    """A real-rate charge window sends its target as the reserve. That is a charge, not a hold, and must not
    be rounded down to 80, which would stop the charge short."""
    api = _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1})
    api.tbc_control = False
    assert api.evaluate_schedule(3 * 60, 50)["reserve"] == 90


def test_teslemetry_tbc_never_writes_a_reserve_in_the_invalid_band():
    """Tesla snaps 81-99 to 80, so no state may ask for a reserve in that band, whatever is committed.

    Sweeps every reserve Predbat could write, in each of the three states, since the reserve is now
    the single value that reaches the device from all of them.
    """
    for reserve in range(0, 101):
        states = [
            _tbc_api(charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, reserve=reserve).evaluate_schedule_tbc(3 * 60, 40),
            _tbc_api(discharge={"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}, reserve=reserve).evaluate_schedule_tbc(18 * 60, 60),
            _tbc_api(reserve=reserve).evaluate_schedule_tbc(12 * 60, 50),
        ]
        for state in states:
            assert state["reserve"] <= 80 or state["reserve"] == 100


def test_teslemetry_day_runs_groups_replicated_days():
    """_day_runs() itself: 6 identical days plus 1 different day collapse to 2 runs, not 7 singletons."""
    api = MockTeslemetryAPI()
    same = [(0, 1440, "SUPER_OFF_PEAK")]
    different = [(0, 600, "SUPER_OFF_PEAK"), (600, 1440, "MID_PEAK")]
    layout = {day: list(same) for day in range(7)}
    layout[3] = list(different)  # Wednesday differs from every other day
    runs = api._day_runs(layout)
    # Day 3 isolated -> its own run; days 0-2 and 4-6 are the two remaining contiguous blocks
    assert sorted(runs) == sorted([(0, 2, tuple(same)), (3, 3, tuple(different)), (4, 6, tuple(same))])


def test_teslemetry_day_runs_all_identical_single_run():
    """_day_runs() with every day identical (no boost, flat week) collapses to exactly one run."""
    api = MockTeslemetryAPI()
    same = [(0, 1440, "SUPER_OFF_PEAK")]
    layout = {day: list(same) for day in range(7)}
    runs = api._day_runs(layout)
    assert runs == [(0, 6, tuple(same))]


def test_teslemetry_set_tariff_posts_tou_settings():
    """set_tariff wraps a prebuilt tariff in tou_settings and POSTs it."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    t = api.build_tariff(None)
    result = run_async(api.set_tariff(t))
    assert result is True
    method, path, body = api.requests_made[-1]
    assert path == "/api/1/energy_sites/123456/time_of_use_settings"
    assert "tariff_content_v2" in body["tou_settings"]


def test_teslemetry_set_tariff_asserts_optimization_strategy_economics():
    """set_tariff must assert optimization_strategy=economics on every push (GH#4600).

    Without this, the Fleet API tou_settings.optimization_strategy dial is left untouched (whatever
    the customer's Tesla app happens to hold), so Time-Based Control can silently stay in Balanced
    mode - which only offsets house load and never exports stored energy, no matter how high the
    pushed sell price is. "economics" is the strategy that actually exports for price.
    """
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    t = api.build_tariff(None)
    result = run_async(api.set_tariff(t))
    assert result is True
    method, path, body = api.requests_made[-1]
    assert body["tou_settings"]["optimization_strategy"] == "economics"


def test_teslemetry_sync_tariff_dedupes_unchanged():
    """Two syncs with identical inputs push the tariff exactly once (monthly API-call budget)."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    run_async(api.sync_tariff())
    run_async(api.sync_tariff())
    posts = [r for r in api.requests_made if r[0] == "POST" and r[1].endswith("/time_of_use_settings")]
    assert len(posts) == 1


def test_teslemetry_sync_tariff_pushes_on_window_change():
    """Enabling a discharge window changes the tariff and triggers a second push."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    run_async(api.sync_tariff())
    api.schedule["discharge"] = {"start_time": "17:00:00", "end_time": "18:00:00", "soc": 30, "enable": 1}
    run_async(api.sync_tariff())
    posts = [r for r in api.requests_made if r[0] == "POST" and r[1].endswith("/time_of_use_settings")]
    assert len(posts) == 2


def test_teslemetry_sync_tariff_read_only_no_push():
    """Read-only mode sends no tariff command."""
    from types import SimpleNamespace

    api = MockTeslemetryAPI()
    api.base = SimpleNamespace(rate_import={m: 28.0 for m in range(2880)}, rate_export={m: 15.0 for m in range(2880)}, minutes_now=0, now=None, local_tz=None, get_arg=lambda a, d=None, **k: True if a == "set_read_only" else d)
    run_async(api.sync_tariff())
    assert not [r for r in api.requests_made if r[0] == "POST"]


def test_teslemetry_tbc_control_off_uses_the_real_rate_tariff():
    """With teslemetry_tbc_control set False the opt-out holds: the real-rate builder is still what gets pushed."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.schedule = {"reserve": 15, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, "discharge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0}}
    api.tbc_control = False
    pushed = {}
    api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
    run_async(api.sync_tariff())
    # The real-rate path prices from rate_import, so a 28p flat import cannot render as the 0p/50p
    # signal bands - asserting the absence of the signal shape rather than an exact legacy body.
    assert pushed["tariff"]["energy_charges"]["AllYear"]["rates"] != {"SUPER_OFF_PEAK": 0.0, "PARTIAL_PEAK": 0.5, "ON_PEAK": 1.0}
    assert api.evaluate_schedule(3 * 60, 40)["mode"] == "backup"


def test_teslemetry_tbc_control_on_pushes_the_signal_tariff():
    """With the trial setting on, the committed windows drive the signal bands and autonomous mode."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.tbc_control = True
    api.schedule = {"reserve": 15, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, "discharge": {"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}}
    api.get_minutes_now = lambda: 18 * 60  # inside the export window, so its band is due
    pushed = {}
    api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
    run_async(api.sync_tariff())
    assert pushed["tariff"]["energy_charges"]["AllYear"]["rates"] == {"SUPER_OFF_PEAK": 0.0, "PARTIAL_PEAK": 0.5, "ON_PEAK": 1.0}
    assert _signal_tier_at(pushed["tariff"], 0, 180) == "SUPER_OFF_PEAK"
    assert _signal_tier_at(pushed["tariff"], 0, 1080) == "ON_PEAK"
    assert api.evaluate_schedule(3 * 60, 40)["mode"] == "autonomous"


def test_teslemetry_export_band_rolls_30_minutes_ahead():
    """A running export window is pushed at most 30 minutes ahead and extended 20 minutes at a time (GH#4887).

    Fails if the whole window is pushed at once (the end would be 19:00 from 16:00) or if the band is
    shown before the window starts (GH#5960).
    """
    band = TeslemetryAPI._export_band
    window = (16 * 60, 19 * 60)  # 16:00-19:00
    assert band(window, 15 * 60 + 59) is None  # not started
    assert band(window, 16 * 60) == (960, 990)  # 16:00-16:30
    assert band(window, 16 * 60 + 19) == (960, 990)  # still more than 10 minutes left
    assert band(window, 16 * 60 + 20) == (960, 1010)  # 10 minutes left: extended to 16:50
    assert band(window, 18 * 60 + 40) == (960, 1140)  # capped at the window end
    assert band(window, 18 * 60 + 59) == (960, 1140)
    assert band(window, 19 * 60) is None  # ended
    assert band(None, 0) is None


def test_teslemetry_export_band_short_window_is_whole_window():
    """A window of 30 minutes or less goes in whole, exactly as before the rolling band."""
    window = (18 * 60 + 10, 18 * 60 + 30)  # 18:10-18:30
    assert TeslemetryAPI._export_band(window, 18 * 60 + 9) is None
    assert TeslemetryAPI._export_band(window, 18 * 60 + 10) == window
    assert TeslemetryAPI._export_band(window, 18 * 60 + 29) == window
    assert TeslemetryAPI._export_band(window, 18 * 60 + 30) is None


def test_teslemetry_export_band_wraps_midnight():
    """The rolling band end steps across midnight, and a window running to midnight ends there."""
    band = TeslemetryAPI._export_band
    window = (23 * 60 + 40, 60)  # 23:40-01:00
    assert band(window, 23 * 60 + 39) is None
    assert band(window, 23 * 60 + 40) == (1420, 10)  # 23:40-00:10
    assert band(window, 0) == (1420, 30)  # 23:40-00:30
    assert band(window, 50) == (1420, 60)  # capped at 01:00
    assert band(window, 60) is None
    assert band((23 * 60, 0), 23 * 60 + 59) == (1380, 0)  # runs to midnight
    assert band((23 * 60, 0), 0) is None


def test_teslemetry_export_band_keeps_the_minutes_before_midnight():
    """TESLA cannot span midnight, so execute.py commits an export reaching midnight as ending 23:59. That
    end is midnight, not a skewed 23:59: rounding it down to 23:55 would stop every such export 4 minutes
    early and drop the mode to self_consumption until the re-commit."""
    assert TeslemetryAPI._export_band((23 * 60, 23 * 60 + 59), 23 * 60 + 57) == (1380, 0)
    api = _tbc_api(discharge={"start_time": "23:00:00", "end_time": "23:59:00", "soc": 13, "enable": 1}, reserve=4)
    state = api.evaluate_schedule_tbc(23 * 60 + 57, 60)
    assert state["mode"] == "autonomous"
    assert state["export_rule"] == "battery_ok"


def test_teslemetry_export_band_snaps_skewed_edges():
    """Edges off a 5-minute boundary (inverter clock skew) are rounded down to one, and the band still
    appears only once the real window has started."""
    band = TeslemetryAPI._export_band
    window = (18 * 60 + 12, 18 * 60 + 33)  # 18:12-18:33
    assert band(window, 18 * 60 + 11) is None  # before the real start
    assert band(window, 18 * 60 + 12) == (1090, 1110)  # 18:10-18:30
    assert band(window, 18 * 60 + 29) == (1090, 1110)
    assert band(window, 18 * 60 + 30) is None  # rounded end reached
    assert band(window, 18 * 60 + 32) is None
    assert band((18 * 60 + 11, 18 * 60 + 14), 18 * 60 + 12) is None  # nothing left once rounded


def test_teslemetry_export_band_follows_an_extended_window():
    """When the planner moves a running window's end later the band keeps stepping from the same start."""
    band = TeslemetryAPI._export_band
    assert band((960, 1020), 16 * 60 + 45) == (960, 1020)  # 16:00-17:00, capped
    assert band((960, 1080), 16 * 60 + 45) == (960, 1030)  # extended to 18:00: 16:00-17:10, not reset to 30


def _signal_export_api(discharge):
    """A signal-tariff mock with one committed export window and the tariff push captured."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.tbc_control = True
    api.schedule = {"reserve": 4, "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0}, "discharge": discharge}
    pushed = {}
    api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
    return api, pushed


def _signal_body_at(api, pushed, minute):
    """Run sync_tariff at a minute and return the tariff it would push, serialised."""
    api.get_minutes_now = lambda: minute
    run_async(api.sync_tariff())
    return json.dumps(pushed["tariff"], sort_keys=True)


def test_teslemetry_tbc_export_band_pushes_once_per_step():
    """Over a 3-hour export the tariff changes once per 20-minute step and is otherwise identical, so the
    write-on-change dedupe pushes 9 times; a fresh instance (restart) builds the same body (GH#4887)."""
    discharge = {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}
    api, pushed = _signal_export_api(discharge)
    bodies = {minute: _signal_body_at(api, pushed, minute) for minute in range(15 * 60 + 55, 19 * 60 + 5)}
    assert len({bodies[minute] for minute in range(16 * 60, 19 * 60)}) == 9
    assert bodies[16 * 60 + 19] == bodies[16 * 60]
    assert bodies[16 * 60 + 20] != bodies[16 * 60]
    restarted, restarted_pushed = _signal_export_api(dict(discharge))
    assert _signal_body_at(restarted, restarted_pushed, 17 * 60 + 25) == bodies[17 * 60 + 25]
    tariff = json.loads(bodies[17 * 60 + 25])
    assert _signal_tier_at(tariff, 0, 17 * 60 + 49, sell=True) == "ON_PEAK"  # 85 minutes in: band 16:00-17:50
    assert _signal_tier_at(tariff, 0, 17 * 60 + 50, sell=True) == "PARTIAL_PEAK"


def test_teslemetry_tbc_holds_back_the_export_band_until_the_start():
    """Ahead of an export window the signal tariff keeps the base band over it, so Tesla's optimiser
    has no peak sale to hold the battery for while Predbat's plan has it covering the house (GH#5960)."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.tbc_control = True
    api.schedule = {"reserve": 4, "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0}, "discharge": {"start_time": "18:10:00", "end_time": "18:30:00", "soc": 13, "enable": 1}}
    pushed = {}
    api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
    api.get_minutes_now = lambda: 18 * 60 + 9
    run_async(api.sync_tariff())
    assert _signal_tier_at(pushed["tariff"], 0, 18 * 60 + 15, sell=True) == "PARTIAL_PEAK"
    api.get_minutes_now = lambda: 18 * 60 + 10
    run_async(api.sync_tariff())
    assert _signal_tier_at(pushed["tariff"], 0, 18 * 60 + 15, sell=True) == "ON_PEAK"
    api.get_minutes_now = lambda: 18 * 60 + 30
    run_async(api.sync_tariff())
    assert _signal_tier_at(pushed["tariff"], 0, 18 * 60 + 15, sell=True) == "PARTIAL_PEAK"


def test_teslemetry_real_rate_tariff_keeps_the_whole_export_window():
    """The real-rate path is not gated (GH#5960): it still carves the committed window ahead of its
    start, which also keeps the export slots out of the real-band quantisation."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.tbc_control = False
    api.schedule = {"reserve": 4, "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": 0}, "discharge": {"start_time": "18:10:00", "end_time": "18:30:00", "soc": 13, "enable": 1}}
    pushed = {}
    api.set_tariff = lambda tariff, force=False: _record_tariff(pushed, tariff)
    api.get_minutes_now = lambda: 18 * 60 + 9
    run_async(api.sync_tariff())
    assert "ON_PEAK" in pushed["tariff"]["sell_tariff"]["energy_charges"]["AllYear"]["rates"]


def test_teslemetry_initialize_sets_tbc_control_from_component_arg():
    """The component registry constructs the class as initialize(**arg_dict) with tbc_control taken
    from apps.yaml; initialize must store that onto self, or the trial setting can be turned on in
    apps.yaml and still have no effect, because getattr(self, "tbc_control", False) would never see it."""
    api = MockTeslemetryAPI()
    assert api.tbc_control is False
    api.initialize(tbc_control=True)
    assert api.tbc_control is True
    # The opt-out must survive too, now that the setting is on by default (GH#5186).
    api.initialize(tbc_control=False)
    assert api.tbc_control is False


def test_teslemetry_tbc_control_defaults_on_via_the_registry():
    """An apps.yaml that never sets teslemetry_tbc_control takes the Time-Based Control path (GH#5186).

    Components.start() resolves an unset key to the registry default and constructs the class with
    it, so this feeds that default through initialize() and asserts the path it selects (what that
    path pushes is test_teslemetry_tbc_control_on_pushes_the_signal_tariff's job). The registry
    default and initialize()'s own default must agree, or a direct construction (the CLI test run)
    would take a different path from production.
    """
    from components import COMPONENT_LIST

    api = MockTeslemetryAPI()
    api.initialize(tbc_control=COMPONENT_LIST["teslemetry"]["args"]["tbc_control"]["default"])
    assert api.tbc_control is True
    api.schedule = {"reserve": 15, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, "discharge": {"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}}
    assert api.evaluate_schedule(3 * 60, 40)["mode"] == "autonomous"

    direct = MockTeslemetryAPI()
    direct.initialize()
    assert direct.tbc_control is True


def test_teslemetry_tbc_control_fallback_matches_the_documented_default():
    """With no tbc_control attribute at all, the defensive getattr fallbacks take the default path.

    evaluate_schedule and sync_tariff both read getattr(self, "tbc_control", ...), which is unreachable
    in production because initialize() always sets the attribute. Both encoded a literal False, so if
    initialize() ever failed before that line - or a future path skipped it - the fallback would have
    silently selected the *non-default* path rather than failing visibly. They now read the same class
    constant initialize() defaults to, so the two cannot drift apart.
    """
    api = MockTeslemetryAPI()
    del api.tbc_control
    assert not hasattr(api, "tbc_control"), "the fallback is only reached with the attribute absent"
    api.schedule = {"reserve": 15, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}, "discharge": {"start_time": "17:00:00", "end_time": "19:00:00", "soc": 20, "enable": 1}}
    # autonomous mode in a charge window is the TBC path; the real-rate path asserts a charge directly.
    assert api.evaluate_schedule(3 * 60, 40)["mode"] == "autonomous", "the fallback must select the documented default path"
    assert TeslemetryAPI.DEFAULT_TBC_CONTROL is True, "and that default is on (GH#5186)"


def _assert_tou_periods_partition_day(tou_periods):
    """Assert the tou_periods cover every minute of the (circular) day exactly once — no overlaps, no gaps."""
    covered = [0] * (24 * 60)
    for group in tou_periods.values():
        for period in group["periods"]:
            from_min = period["fromHour"] * 60 + period["fromMinute"]
            to_min = period["toHour"] * 60 + period["toMinute"]
            if to_min <= from_min:
                to_min += 24 * 60
            for minute in range(from_min, to_min):
                covered[minute % (24 * 60)] += 1
    assert max(covered) <= 1, "tou_periods overlap"
    assert min(covered) >= 1, "tou_periods leave a gap"


def test_teslemetry_emulator_failure_does_not_fail_run():
    """A healthy data path with every command endpoint failing must still let run() return True:
    the scheduler emulator's writes are best-effort and self-retrying, and must never fail the
    data-fetch cycle that ComponentBase's health monitoring depends on."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    # Deliberately NOT calling command_ok_responses(api): every emulator POST (operation, backup,
    # grid_import_export) has no mock response registered, so _command's `result is None` branch
    # makes every one of them fail.
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    api.get_minutes_now = lambda: 12 * 60
    assert run_async(api.run(seconds=0, first=True)) is True
    # export_rule/grid_charging have no drift-correction cache pre-seed (unlike operation_mode/
    # backup_reserve, which SITE_INFO_FULL happens to already match the idle target for, so those
    # two would be deduped away with no POST at all) - so the emulator's grid_import_export write is
    # always attempted on a fresh boot, confirming it really tried and failed rather than being
    # silently skipped.
    posts = [req[1] for req in api.requests_made if req[0] == "POST"]
    assert "/api/1/energy_sites/123456/grid_import_export" in posts


def test_teslemetry_site_info_latches_without_nameplate_soc_max_from_live_status():
    """fetch_site_info returns True on any response (so site_info_done latches and auto-config is not
    blocked) even when nameplate_energy is absent; soc_max instead comes from live_status
    total_pack_energy - the reliable capacity source on PW3, whose site_info omits nameplate_energy."""
    api = MockTeslemetryAPI()
    site_info_no_nameplate = {"response": {"nameplate_energy": 0, "nameplate_power": 11500, "default_real_mode": "self_consumption", "backup_reserve_percent": 20}}
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = site_info_no_nameplate
    assert run_async(api.fetch_site_info()) is True
    assert "sensor.predbat_teslemetry_soc_max" not in api.dashboard_items
    # Control-entity seeding still happens even though soc_max was not published from site_info.
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "self_consumption"

    # soc_max is published from live_status total_pack_energy (Wh -> kWh).
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": 50, "total_pack_energy": 13500}}
    run_async(api.fetch_live_status())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5


def test_teslemetry_run_site_info_latches_on_any_response():
    """At the run() level, a site_info response latches site_info_done True even without nameplate_energy:
    soc_max no longer gates the latch (it comes from live_status), so automatic_config is not blocked."""
    api = MockTeslemetryAPI()
    api.fetch_site_info = TeslemetryAPI.fetch_site_info.__get__(api)
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_energy": 0}}
    run_async(api.run(0, True))
    assert api.site_info_done is True


def test_teslemetry_energy_today_requests_kind_and_period():
    """fetch_energy_today must query calendar_history with kind=energy&period=day - the Fleet/Teslemetry
    endpoint requires both, and omitting them (the previous bare-path request) produces an invalid or
    empty response."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    run_async(api.fetch_energy_today())
    assert api.requests_made == [("GET", "/api/1/energy_sites/123456/calendar_history?kind=energy&period=day", None)]
    assert api.dashboard_items["sensor.predbat_teslemetry_solar_today"]["state"] == 4.0


def test_teslemetry_select_event_preserves_control_attributes():
    """select_event must not wipe the options/min/max/friendly_name attributes that
    register_control_entities set at init - every control write must re-apply them via
    publish_control, verified here through the dashboard_items capture (which records attributes,
    unlike the bare entity_states mirror)."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    item = api.dashboard_items["select.predbat_teslemetry_operation_mode"]
    assert item["state"] == "backup"
    assert item["attributes"].get("options") == OPERATION_MODES


def test_teslemetry_number_event_guards_null_value():
    """number_event must not crash on a null value (e.g. forwarded from a number.increment/decrement
    service call without an explicit value) - it should log a warning and post no command."""
    api = MockTeslemetryAPI()
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", None))
    assert api.requests_made == []
    assert "number.predbat_teslemetry_backup_reserve" not in api.entity_states
    assert any("invalid" in msg.lower() for msg in api.log_messages)


def test_teslemetry_dedupe_operation_mode_skips_repeat_post():
    """Sending the same operation_mode value twice via select_event posts only once (write-on-change)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 1
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "backup"


def test_teslemetry_dedupe_operation_mode_resends_on_change():
    """A changed operation_mode value must still POST (dedupe only skips an unchanged value)."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "autonomous"))
    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 2
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "autonomous"


def test_teslemetry_dedupe_failed_post_not_cached_so_retries():
    """A failed POST must NOT update the dedupe cache, so the identical value is re-sent next cycle
    (failure-retry survives the write-on-change dedupe)."""
    api = MockTeslemetryAPI()
    # No mock response registered for /operation -> _request returns None -> command fails.
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    assert api.requests_made == [("POST", "/api/1/energy_sites/123456/operation", {"default_real_mode": "backup"})]
    assert "select.predbat_teslemetry_operation_mode" not in api.entity_states
    assert "operation_mode" not in api._last_sent
    # API recovers; the SAME value must still be sent - the cache was never populated on failure.
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 2
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "backup"


def _make_forced_assert_api():
    """Build a run()-driveable API whose control branch is reachable, for the forced re-assert tests."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.base.get_arg = lambda a, d=None, **k: d  # not read-only
    api.mock_responses["/api/1/products"] = {"response": [{"energy_site_id": 123456}]}
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    for path in ("operation", "backup", "grid_import_export", "time_of_use_settings"):
        api.mock_responses["/api/1/energy_sites/123456/" + path] = {"response": {"code": 201}}
    return api


def _control_posts(api):
    """Return the device-tuple POSTs made so far (the tariff push is not part of the asserted tuple)."""
    return [req[1].rsplit("/", 1)[-1] for req in api.requests_made if req[0] == "POST" and not req[1].endswith("/time_of_use_settings")]


def test_teslemetry_forced_assert_resends_unchanged_tuple_after_interval():
    """An unchanged desired tuple is deduped away every cycle until FORCED_ASSERT_SECONDS, then re-sent in full.

    This is the GH#5157 stall: a Powerwall silently stops honouring a standing state while still
    reading it back correctly, so nothing detects the drift and the transition-based self-heal never
    fires. The periodic forced re-assert is the only correction, so it must actually re-POST the
    whole tuple rather than being skipped by the write-on-change cache.
    """
    api = _make_forced_assert_api()
    run_async(api.run(seconds=0, first=True))
    assert _control_posts(api), "boot cycle should assert the tuple onto the device"
    # Steady state: the desired tuple never changes, so every cycle short of the interval is deduped away.
    api.requests_made.clear()
    for seconds in range(60, FORCED_ASSERT_SECONDS, 60):
        run_async(api.run(seconds=seconds, first=False))
    assert _control_posts(api) == [], "an unchanged tuple must not cost commands before the forced re-assert is due"
    # Interval reached: the full tuple is re-asserted despite nothing having changed.
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS, first=False))
    assert sorted(_control_posts(api)) == ["backup", "grid_import_export", "operation"]
    assert api._last_forced_assert == FORCED_ASSERT_SECONDS
    # ...and the timer resets, so the next cycle is deduped again rather than re-sending every cycle.
    api.requests_made.clear()
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS + 60, first=False))
    assert _control_posts(api) == []


def test_teslemetry_forced_assert_failure_retries_next_cycle():
    """A forced re-assert that fails must not advance the timer, so it retries next cycle rather than waiting another interval.

    This is _apply_command's failure-retry invariant carried up to the forced assert: the dedupe cache
    is only refreshed on a confirmed send, and the forced-assert timer must behave the same way.
    """
    api = _make_forced_assert_api()
    run_async(api.run(seconds=0, first=True))
    # Break the /operation endpoint so the forced assert cannot complete (returns None -> command fails).
    del api.mock_responses["/api/1/energy_sites/123456/operation"]
    api.requests_made.clear()
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS, first=False))
    assert "operation" in _control_posts(api)
    assert api._last_forced_assert == 0, "a failed forced assert must not advance the timer"
    # Next cycle retries immediately instead of waiting another FORCED_ASSERT_SECONDS.
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    api.requests_made.clear()
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS + 60, first=False))
    assert "operation" in _control_posts(api)
    assert api._last_forced_assert == FORCED_ASSERT_SECONDS + 60


def _tariff_posts(api):
    """Return the time_of_use_settings POSTs made so far."""
    return [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/time_of_use_settings")]


def test_teslemetry_forced_assert_resends_an_unchanged_tariff():
    """The forced re-assert re-sends the tariff too, not just the device tuple (GH#6020).

    Under signal-tariff control the tariff is what steers Tesla's optimiser, so a tariff the device
    has silently dropped is the same GH#5157 stall as a dropped reserve, and would otherwise never be
    corrected until a window changed it.
    """
    api = _make_forced_assert_api()
    api.tbc_control = True
    run_async(api.run(seconds=0, first=True))
    assert _tariff_posts(api), "boot cycle should push the tariff"
    api.requests_made.clear()
    for seconds in range(60, FORCED_ASSERT_SECONDS, 60):
        run_async(api.run(seconds=seconds, first=False))
    assert _tariff_posts(api) == [], "an unchanged tariff must stay deduped before the forced re-assert is due"
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS, first=False))
    assert len(_tariff_posts(api)) == 1
    assert api._last_forced_assert == FORCED_ASSERT_SECONDS


def test_teslemetry_forced_assert_tariff_failure_retries_next_cycle():
    """A forced re-assert whose tariff push fails must not advance the timer, the same as a failed tuple write."""
    api = _make_forced_assert_api()
    api.tbc_control = True
    run_async(api.run(seconds=0, first=True))
    del api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"]
    api.requests_made.clear()
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS, first=False))
    assert _tariff_posts(api)
    assert api._last_forced_assert == 0, "a failed forced tariff push must not advance the timer"
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.requests_made.clear()
    run_async(api.run(seconds=FORCED_ASSERT_SECONDS + 60, first=False))
    assert len(_tariff_posts(api)) == 1
    assert api._last_forced_assert == FORCED_ASSERT_SECONDS + 60


def _make_charge_stall_api(battery_power=0, soc=30, window_open=True):
    """Build a run()-driveable API in an open 02:00-05:30 charge window to 100%, with live_status reporting battery_power and soc."""
    api = _make_forced_assert_api()
    api.tbc_control = True
    api.schedule = {
        "reserve": 4,
        "charge": {"start_time": "02:00:00", "end_time": "05:30:00", "soc": 100, "enable": 1},
        "discharge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 10, "enable": 0},
    }
    api.pending_schedule = copy.deepcopy(api.schedule)
    api.get_minutes_now = lambda: 3 * 60 if window_open else 12 * 60
    # The device reads back what Predbat asserts, as on the stalled nights, so the boot site_info re-read sends nothing
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_energy": 13500, "default_real_mode": "autonomous", "backup_reserve_percent": 4}}
    _set_live(api, battery_power, soc)
    return api


def _set_live(api, battery_power, soc=30):
    """Make the next live_status poll report this battery power (W, negative = charging) and SoC."""
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": soc, "battery_power": battery_power, "solar_power": 0, "load_power": 300, "grid_power": 300}}


def _run_cycles(api, start, end):
    """Run one cycle a minute for start <= seconds < end."""
    for seconds in range(start, end, 60):
        run_async(api.run(seconds=seconds, first=False))


def test_teslemetry_charge_stall_resends_after_stall_interval():
    """A charge the Powerwall sits idle through is re-sent in full CHARGE_STALL_SECONDS after the stall began.

    This is the export-then-charge stall: the device accepts the charge tuple and reads it back correctly, yet does
    not charge, and before this the only re-send was the forced re-assert up to two hours later.
    """
    api = _make_charge_stall_api(battery_power=0)
    run_async(api.run(seconds=0, first=True))
    assert api._charge_stall_since == 0
    api.requests_made.clear()
    _run_cycles(api, 60, CHARGE_STALL_SECONDS)
    assert _control_posts(api) == [] and _tariff_posts(api) == [], "nothing is re-sent before the stall interval"
    run_async(api.run(seconds=CHARGE_STALL_SECONDS, first=False))
    assert sorted(_control_posts(api)) == ["backup", "grid_import_export", "operation"]
    assert len(_tariff_posts(api)) == 1
    assert api._charge_stall_resent_at == CHARGE_STALL_SECONDS
    assert any("has not charged for 10 minutes" in message for message in api.log_messages)
    assert api._last_forced_assert == 0, "a stall re-send is not the forced re-assert, whose timer is left alone"


def test_teslemetry_charge_stall_retries_while_still_idle():
    """After a re-send that did not help, the next one waits CHARGE_STALL_RETRY_SECONDS, not one cycle."""
    api = _make_charge_stall_api(battery_power=0)
    run_async(api.run(seconds=0, first=True))
    _run_cycles(api, 60, CHARGE_STALL_SECONDS + 60)
    api.requests_made.clear()
    _run_cycles(api, CHARGE_STALL_SECONDS + 60, CHARGE_STALL_SECONDS + CHARGE_STALL_RETRY_SECONDS)
    assert _control_posts(api) == [], "a stall is not re-sent every cycle"
    run_async(api.run(seconds=CHARGE_STALL_SECONDS + CHARGE_STALL_RETRY_SECONDS, first=False))
    assert sorted(_control_posts(api)) == ["backup", "grid_import_export", "operation"]


def test_teslemetry_charge_stall_not_raised_while_charging():
    """A battery charging at the full rate is never treated as stalled."""
    api = _make_charge_stall_api(battery_power=-5000)
    run_async(api.run(seconds=0, first=True))
    api.requests_made.clear()
    _run_cycles(api, 60, 3 * CHARGE_STALL_SECONDS)
    assert _control_posts(api) == [] and _tariff_posts(api) == []
    assert api._charge_stall_since is None


def test_teslemetry_charge_stall_resets_when_charging_starts():
    """Charging ends the stall, so a later idle spell is timed afresh from its own start."""
    api = _make_charge_stall_api(battery_power=0)
    run_async(api.run(seconds=0, first=True))
    _set_live(api, -5000)
    run_async(api.run(seconds=300, first=False))
    assert api._charge_stall_since is None
    _set_live(api, 0)
    run_async(api.run(seconds=420, first=False))
    assert api._charge_stall_since == 420
    api.requests_made.clear()
    _run_cycles(api, 480, 420 + CHARGE_STALL_SECONDS)
    assert _control_posts(api) == [], "the earlier idle spell does not count towards the new one"
    run_async(api.run(seconds=420 + CHARGE_STALL_SECONDS, first=False))
    assert _control_posts(api)


def test_teslemetry_charge_stall_only_inside_a_wanted_charge():
    """Idle outside the charge window, or at the charge target, is not a stall."""
    api = _make_charge_stall_api(battery_power=0, window_open=False)
    run_async(api.run(seconds=0, first=True))
    api.requests_made.clear()
    _run_cycles(api, 60, 3 * CHARGE_STALL_SECONDS)
    assert api._charge_stall_since is None
    assert not any("has not charged" in message for message in api.log_messages)

    api = _make_charge_stall_api(battery_power=0, soc=99.5)
    run_async(api.run(seconds=0, first=True))
    api.requests_made.clear()
    _run_cycles(api, 60, 3 * CHARGE_STALL_SECONDS)
    assert api._charge_stall_since is None
    assert not any("has not charged" in message for message in api.log_messages)


def test_teslemetry_charge_stall_failed_write_retries_alone():
    """A write that fails in a stall re-send is retried alone on the next cycle; the writes that succeeded are not re-sent."""
    api = _make_charge_stall_api(battery_power=0)
    run_async(api.run(seconds=0, first=True))
    _run_cycles(api, 60, CHARGE_STALL_SECONDS)
    del api.mock_responses["/api/1/energy_sites/123456/operation"]
    api.requests_made.clear()
    run_async(api.run(seconds=CHARGE_STALL_SECONDS, first=False))
    assert sorted(_control_posts(api)) == ["backup", "grid_import_export", "operation"]
    assert api._charge_stall_resent_at == CHARGE_STALL_SECONDS, "the attempt is recorded even though one write failed"
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    api.requests_made.clear()
    run_async(api.run(seconds=CHARGE_STALL_SECONDS + 60, first=False))
    assert _control_posts(api) == ["operation"], "only the failed write is retried"
    assert _tariff_posts(api) == []
    api.requests_made.clear()
    _run_cycles(api, CHARGE_STALL_SECONDS + 120, CHARGE_STALL_SECONDS + CHARGE_STALL_RETRY_SECONDS)
    assert _control_posts(api) == [] and _tariff_posts(api) == [], "nothing more until the retry interval"
    assert sum("has not charged" in message for message in api.log_messages) == 1


def test_teslemetry_charge_stall_failed_tariff_does_not_resend_the_tuple():
    """A tariff push that fails in a stall re-send is retried on its own, not with the whole device tuple every cycle."""
    api = _make_charge_stall_api(battery_power=0)
    run_async(api.run(seconds=0, first=True))
    _run_cycles(api, 60, CHARGE_STALL_SECONDS)
    del api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"]
    api.requests_made.clear()
    run_async(api.run(seconds=CHARGE_STALL_SECONDS, first=False))
    assert len(_tariff_posts(api)) == 1 and _control_posts(api)
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.requests_made.clear()
    _run_cycles(api, CHARGE_STALL_SECONDS + 60, CHARGE_STALL_SECONDS + 5 * 60)
    assert len(_tariff_posts(api)) == 1, "the tariff is retried once, then deduped again"
    assert _control_posts(api) == []


def test_teslemetry_charge_stall_forced_assert_counts_as_a_resend():
    """A forced re-assert that lands during a stall restarts the retry interval, so the two do not fire back to back."""
    api = _make_charge_stall_api(battery_power=0)
    api._last_forced_assert = -FORCED_ASSERT_SECONDS + 5 * 60
    run_async(api.run(seconds=0, first=True))
    _run_cycles(api, 60, 5 * 60)
    api.requests_made.clear()
    run_async(api.run(seconds=5 * 60, first=False))
    assert _control_posts(api), "the forced re-assert fires"
    assert api._charge_stall_resent_at == 5 * 60
    api.requests_made.clear()
    _run_cycles(api, 6 * 60, 5 * 60 + CHARGE_STALL_RETRY_SECONDS)
    assert _control_posts(api) == [], "the stall re-send waits a full retry interval after the forced re-assert"


def test_teslemetry_dedupe_tariff_identical_body_skips_repeat_post():
    """Two identical prebuilt tariff pushes POST only once."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_tariff(None)
    run_async(api.set_tariff(tariff))
    run_async(api.set_tariff(tariff))
    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 1


def test_teslemetry_dedupe_tariff_resends_when_rates_change():
    """A tariff rebuild whose sell/buy price actually changed must re-POST rather than be deduped."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    run_async(api.set_tariff(api.build_tariff(None)))
    api.base = _rate_base(import_p=28.0, export_p=60.0)  # Export rate jumps, so the sell-side signature changes.
    run_async(api.set_tariff(api.build_tariff(None)))
    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 2


def test_teslemetry_drift_correction_refreshes_cache_and_reasserts():
    """A site_info poll reporting a device mode that differs from what Predbat last sent must refresh
    the dedupe cache to the ACTUAL device value, so the next assertion of Predbat's desired mode is not
    skipped - this is how externally-changed (Tesla app) drift gets corrected rather than silently kept."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    assert api._last_sent["operation_mode"] == "backup"
    # SITE_INFO reports default_real_mode = self_consumption, i.e. the user changed it externally.
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    run_async(api.fetch_site_info())
    assert api._last_sent["operation_mode"] == "self_consumption"
    # Predbat's desired mode is still "backup" - the drifted cache means this must re-POST.
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "backup"))
    posts = [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/operation")]
    assert len(posts) == 2


def test_teslemetry_drift_correction_no_spurious_resend_when_matching():
    """When site_info reports the SAME mode Predbat last sent, the dedupe cache is unchanged and the
    next assertion of that mode is still skipped - no spurious re-send from the drift-refresh itself."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/operation"] = {"response": {"code": 201}}
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "self_consumption"))
    assert api._last_sent["operation_mode"] == "self_consumption"
    # SITE_INFO's default_real_mode is also self_consumption - no drift.
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    run_async(api.fetch_site_info())
    assert api._last_sent["operation_mode"] == "self_consumption"
    run_async(api.select_event("select.predbat_teslemetry_operation_mode", "self_consumption"))
    posts = [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/operation")]
    assert len(posts) == 1


def test_teslemetry_dedupe_tariff_resends_on_window_advance():
    """A tariff rebuild whose live rate is UNCHANGED but whose boost window has rolled from today to
    tomorrow (now_min has passed the window's end) must still re-POST - the dedupe signature is the
    full built tariff body (which embeds the boost's day-of-week placement), not just the rates, so a
    window-only roll is not silently skipped.

    Would be RED under a hypothetical rate-only signature: if `set_tariff` deduped on just the
    energy_charges values, both builds below have identical rates (same base throughout), so a naive
    signature would match on the second call and the POST would be skipped even though the boost
    moved from today's day-of-week to tomorrow's - the customer would be left exporting on the wrong
    day. GREEN as-built: the signature is the full `json.dumps(tariff, sort_keys=True)`, which differs
    between the two builds purely because the ON_PEAK periods' fromDayOfWeek moved, so both calls POST.
    """
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    window = (1020, 1080)  # 17:00-18:00
    run_async(api.set_tariff(api.build_tariff(window, now_min=600)))  # 10:00 -> window still today
    run_async(api.set_tariff(api.build_tariff(window, now_min=1100)))  # 18:20 -> window rolled to tomorrow

    posts = [req for req in api.requests_made if req[0] == "POST"]
    assert len(posts) == 2
    first_tariff = posts[0][2]["tou_settings"]["tariff_content_v2"]
    second_tariff = posts[1][2]["tou_settings"]["tariff_content_v2"]
    first_dow = first_tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]["ON_PEAK"]["periods"][0]["fromDayOfWeek"]
    second_dow = second_tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]["ON_PEAK"]["periods"][0]["fromDayOfWeek"]
    assert first_dow != second_dow
    # Confirm the live rate really was constant - only the boost's day-of-week placement differs.
    first_rate = first_tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]["ON_PEAK"]
    second_rate = second_tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]["ON_PEAK"]
    assert first_rate == second_rate


def test_teslemetry_backup_reserve_drift_correction_refreshes_cache_and_reasserts():
    """A site_info poll reporting a device backup_reserve_percent that differs from what Predbat
    last sent must refresh the dedupe cache to the ACTUAL device value, so the next assertion of
    Predbat's desired reserve is not skipped - mirrors
    test_teslemetry_drift_correction_refreshes_cache_and_reasserts (operation_mode) but exercises
    the backup_reserve refresh path in fetch_site_info, which previously had no direct test."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/backup"] = {"response": {"code": 201}}
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", 20))
    assert api._last_sent["backup_reserve"] == 20
    # Device now reports backup_reserve_percent = 50, i.e. the user changed it externally.
    drifted_site_info = {"response": {"nameplate_energy": 13500, "default_real_mode": "self_consumption", "backup_reserve_percent": 50}}
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = drifted_site_info
    run_async(api.fetch_site_info())
    assert api._last_sent["backup_reserve"] == 50
    # Predbat's desired reserve is still 20 - the drifted cache means this must re-POST.
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", 20))
    posts = [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/backup")]
    assert len(posts) == 2


def test_teslemetry_backup_reserve_drift_correction_no_spurious_resend_when_matching():
    """When site_info reports the SAME backup_reserve Predbat last sent, the dedupe cache is
    unchanged and the next assertion of that value is still skipped - no spurious re-send from the
    drift-refresh itself."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/backup"] = {"response": {"code": 201}}
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", 20))
    assert api._last_sent["backup_reserve"] == 20
    # SITE_INFO's backup_reserve_percent is also 20 - no drift.
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO
    run_async(api.fetch_site_info())
    assert api._last_sent["backup_reserve"] == 20
    run_async(api.number_event("number.predbat_teslemetry_backup_reserve", 20))
    posts = [req for req in api.requests_made if req[0] == "POST" and req[1].endswith("/backup")]
    assert len(posts) == 1


def test_teslemetry_inverter_def_tesla():
    """TESLA inverter type is registered with window control, no rate control and no export freeze."""
    from config import INVERTER_DEF

    tesla = INVERTER_DEF.get("TESLA")
    assert tesla is not None
    assert tesla["name"] == "Tesla Powerwall"
    assert tesla["has_charge_enable_time"] is True
    assert tesla["has_discharge_enable_time"] is True
    assert tesla["has_target_soc"] is True
    assert tesla["has_reserve_soc"] is True
    assert tesla["charge_time_entity_is_option"] is True
    assert tesla["charge_time_format"] == "HH:MM:SS"
    assert tesla["time_button_press"] is True
    assert tesla["output_charge_control"] == "none"
    assert tesla["support_charge_freeze"] is True
    assert tesla["support_discharge_freeze"] is False
    assert tesla["can_span_midnight"] is False
    assert tesla["target_soc_used_for_discharge"] is True
    # inverter.py reads the FoxCloud key set unconditionally - TESLA must not miss any of them.
    # Exempt are the keys inverter.py reads through .get() with a default: those are opt-in
    # capabilities a type is meant to omit, so requiring them here would force every inverter to
    # spell out a capability it does not have.
    optional_keys = {"support_feedin_first"}
    for key in INVERTER_DEF["FoxCloud"]:
        if key in optional_keys:
            continue
        assert key in tesla, "TESLA INVERTER_DEF missing key {}".format(key)


def test_teslemetry_component_registry_config():
    """Component registry exposes the automatic and tbc_control args, can_restart, and the schema accepts both.

    tbc_control is asserted here, not just exercised behaviourally, because MockTeslemetryAPI.__init__
    sets self.tbc_control directly - every behavioural test on this branch would still pass even if
    components.py declared the arg under a different key, the same "fixture encodes the bug" shape
    that already bit this branch once (GH#4892).
    """
    from components import COMPONENT_LIST
    from tests.test_apps_schema_descriptions import validation_spec

    entry = COMPONENT_LIST["teslemetry"]
    assert entry["args"]["automatic"]["config"] == "teslemetry_automatic"
    assert entry["args"]["automatic"]["default"] is False
    assert entry["args"]["automatic"]["required"] is False
    assert entry["args"]["tbc_control"]["config"] == "teslemetry_tbc_control"
    assert entry["args"]["tbc_control"]["default"] is True  # on by default since GH#5186
    # The registry holds a literal because components.py imports component modules lazily, so nothing
    # else keeps it in step with the class constant initialize() and the getattr fallbacks read.
    assert entry["args"]["tbc_control"]["default"] is TeslemetryAPI.DEFAULT_TBC_CONTROL
    assert entry.get("can_restart") is True
    assert validation_spec("teslemetry_automatic") == {"type": "boolean"}
    assert validation_spec("teslemetry_tbc_control") == {"type": "boolean"}


def test_teslemetry_time_to_minutes():
    """HH:MM:SS strings convert to minutes since midnight; garbage converts to 0."""
    assert TeslemetryAPI.time_to_minutes("00:00:00") == 0
    assert TeslemetryAPI.time_to_minutes("05:30:00") == 330
    assert TeslemetryAPI.time_to_minutes("23:59:00") == 1439
    assert TeslemetryAPI.time_to_minutes("garbage") == 0


def test_teslemetry_in_window():
    """Window membership: inclusive start, exclusive end, disabled and midnight-wrap cases."""
    window = {"enable": 1, "start_time": "01:00:00", "end_time": "05:00:00"}
    assert TeslemetryAPI.in_window(60, window) is True
    assert TeslemetryAPI.in_window(299, window) is True
    assert TeslemetryAPI.in_window(300, window) is False
    assert TeslemetryAPI.in_window(0, window) is False
    assert TeslemetryAPI.in_window(60, {**window, "enable": 0}) is False
    assert TeslemetryAPI.in_window(60, {**window, "end_time": "01:00:00"}) is False
    wrap = {"enable": 1, "start_time": "23:00:00", "end_time": "01:00:00"}
    assert TeslemetryAPI.in_window(23 * 60 + 30, wrap) is True
    assert TeslemetryAPI.in_window(30, wrap) is True
    assert TeslemetryAPI.in_window(12 * 60, wrap) is False


def test_teslemetry_evaluate_schedule_states():
    """The five reachable device states without the removed tariff_mode lever."""
    api = MockTeslemetryAPI()
    api.schedule = {
        "reserve": 20,
        "charge": {"start_time": "01:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1},
        "discharge": {"start_time": "17:00:00", "end_time": "19:00:00", "soc": 30, "enable": 1},
    }
    assert api.evaluate_schedule(2 * 60, 50) == {"export_rule": "pv_only", "grid_charging": True, "reserve": 90, "mode": "backup"}
    assert api.evaluate_schedule(2 * 60, 90) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 90, "mode": "backup"}
    assert api.evaluate_schedule(18 * 60, 80) == {"export_rule": "battery_ok", "grid_charging": False, "reserve": 30, "mode": "autonomous"}
    assert api.evaluate_schedule(18 * 60, 30) == {"export_rule": "pv_only", "grid_charging": False, "reserve": 30, "mode": "self_consumption"}
    assert api.evaluate_schedule(12 * 60, 60) == {"export_rule": "pv_only", "grid_charging": True, "reserve": 20, "mode": "self_consumption"}
    # Invariant: export_rule is pv_only in every state except the active grid-export window (battery_ok),
    # so the rule is only rewritten on entry/exit of an export window - never on an ordinary charge cycle.
    non_export_states = [api.evaluate_schedule(2 * 60, 50), api.evaluate_schedule(2 * 60, 90), api.evaluate_schedule(18 * 60, 30), api.evaluate_schedule(12 * 60, 60)]
    assert all(state["export_rule"] == "pv_only" for state in non_export_states)


def test_teslemetry_evaluate_schedule_charge_precedence():
    """When charge and discharge windows overlap, charge wins (matches execute.py ordering)."""
    api = MockTeslemetryAPI()
    api.schedule = {
        "reserve": 20,
        "charge": {"start_time": "01:00:00", "end_time": "05:00:00", "soc": 100, "enable": 1},
        "discharge": {"start_time": "01:00:00", "end_time": "05:00:00", "soc": 10, "enable": 1},
    }
    assert api.evaluate_schedule(2 * 60, 50)["mode"] == "backup"


def test_teslemetry_schedule_entities_published():
    """Schedule entities are published with option lists, ranges and safe defaults."""
    api = MockTeslemetryAPI()
    api.publish_schedule_entities()
    assert api.dashboard_items["select.predbat_teslemetry_schedule_charge_start_time"]["attributes"]["options"] == OPTIONS_TIME_FULL
    assert api.dashboard_items["select.predbat_teslemetry_schedule_discharge_end_time"]["state"] == "00:00:00"
    assert api.dashboard_items["number.predbat_teslemetry_schedule_reserve"]["state"] == 20
    assert api.dashboard_items["number.predbat_teslemetry_schedule_charge_soc"]["state"] == 100
    assert api.dashboard_items["number.predbat_teslemetry_schedule_discharge_soc"]["state"] == 10
    assert api.dashboard_items["switch.predbat_teslemetry_schedule_charge_enable"]["state"] == "off"
    assert api.dashboard_items["switch.predbat_teslemetry_schedule_write"]["state"] == "off"


def test_teslemetry_schedule_edits_stage_without_device_writes():
    """Entity writes accumulate in pending_schedule, mirror into entity state, and send nothing to the device."""
    api = MockTeslemetryAPI()
    run_async(api.select_event("select.predbat_teslemetry_schedule_charge_start_time", "01:30:00"))
    run_async(api.select_event("select.predbat_teslemetry_schedule_charge_end_time", "05:00:00"))
    run_async(api.number_event("number.predbat_teslemetry_schedule_charge_soc", 90))
    run_async(api.switch_event("switch.predbat_teslemetry_schedule_charge_enable", "turn_on"))
    assert api.pending_schedule["charge"] == {"start_time": "01:30:00", "end_time": "05:00:00", "soc": 90, "enable": 1}
    assert api.schedule["charge"]["enable"] == 0
    assert api.requests_made == []
    assert api.entity_states["select.predbat_teslemetry_schedule_charge_start_time"] == "01:30:00"
    assert api.entity_states["switch.predbat_teslemetry_schedule_charge_enable"] == "on"


def test_teslemetry_schedule_write_button_commits():
    """The write button copies pending to committed and leaves the button off."""
    api = MockTeslemetryAPI()
    run_async(api.switch_event("switch.predbat_teslemetry_schedule_discharge_enable", "turn_on"))
    run_async(api.switch_event("switch.predbat_teslemetry_schedule_write", "turn_on"))
    assert api.schedule["discharge"]["enable"] == 1
    assert api.entity_states["switch.predbat_teslemetry_schedule_write"] == "off"


def test_teslemetry_schedule_invalid_values_rejected():
    """Garbage times and non-numeric SOC values are rejected or clamped without corrupting the schedule."""
    api = MockTeslemetryAPI()
    run_async(api.select_event("select.predbat_teslemetry_schedule_charge_start_time", "25:99:00"))
    assert api.pending_schedule["charge"]["start_time"] == "00:00:00"
    run_async(api.number_event("number.predbat_teslemetry_schedule_charge_soc", "banana"))
    assert api.pending_schedule["charge"]["soc"] == 100
    run_async(api.number_event("number.predbat_teslemetry_schedule_reserve", 150))
    assert api.pending_schedule["reserve"] == 100


def test_teslemetry_schedule_reserve_applies_immediately():
    """Reserve edits commit without the write button (fox parity) and persist into both schedules."""
    api = MockTeslemetryAPI()
    run_async(api.number_event("number.predbat_teslemetry_schedule_reserve", 35))
    assert api.pending_schedule["reserve"] == 35
    assert api.schedule["reserve"] == 35


def test_teslemetry_schedule_persistence_roundtrip():
    """apply_schedule persists the committed schedule; load_schedule restores it and resets pending."""
    api = MockTeslemetryAPI()
    api.mock_storage = FakeStorage()
    api.pending_schedule["charge"]["enable"] = 1
    api.pending_schedule["charge"]["start_time"] = "02:00:00"
    run_async(api.apply_schedule())
    assert api.mock_storage.saved[("teslemetry", "schedule")]["charge"]["enable"] == 1
    api2 = MockTeslemetryAPI()
    api2.mock_storage = api.mock_storage
    run_async(api2.load_schedule())
    assert api2.schedule["charge"]["start_time"] == "02:00:00"
    assert api2.pending_schedule == api2.schedule


def test_teslemetry_schedule_load_without_storage_is_safe():
    """With no storage component available, load_schedule keeps the safe defaults."""
    api = MockTeslemetryAPI()
    run_async(api.load_schedule())
    assert api.schedule == DEFAULT_SCHEDULE


def command_ok_responses(api):
    """Register success responses for all four Powerwall command endpoints."""
    for path in ["operation", "backup", "grid_import_export", "time_of_use_settings"]:
        api.mock_responses["/api/1/energy_sites/123456/{}".format(path)] = {"response": {}}


def test_teslemetry_assert_device_state_posts_commands():
    """assert_device_state issues THREE device commands (export-rule + grid-charging share one grid_import_export POST; tariff is synced separately) and mirrors success into the diagnostic entities."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    desired = {"export_rule": "pv_only", "grid_charging": True, "reserve": 20, "mode": "self_consumption"}
    assert run_async(api.assert_device_state(desired)) is True
    posts = [(req[1], req[2]) for req in api.requests_made if req[0] == "POST"]
    paths = [path for path, _body in posts]
    assert len(paths) == 3
    assert "/api/1/energy_sites/123456/time_of_use_settings" not in paths
    assert "/api/1/energy_sites/123456/backup" in paths
    assert "/api/1/energy_sites/123456/operation" in paths
    # Exactly ONE grid_import_export POST, carrying BOTH fields (not two single-field POSTs).
    grid_posts = [body for path, body in posts if path.endswith("/grid_import_export")]
    assert len(grid_posts) == 1
    assert grid_posts[0] == {"customer_preferred_export_rule": "pv_only", "disallow_charge_from_grid_with_solar_installed": False}
    assert api.entity_states["select.predbat_teslemetry_operation_mode"] == "self_consumption"
    assert api.entity_states["number.predbat_teslemetry_backup_reserve"] == 20
    assert api.entity_states["select.predbat_teslemetry_allow_export"] == "pv_only"
    assert api.entity_states["switch.predbat_teslemetry_allow_charging_from_grid"] == "on"


def test_teslemetry_set_grid_import_export_single_post_and_coherent():
    """The combined setter writes both fields in one POST, dedupes on the pair, and shares the per-field caches."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/grid_import_export"] = {"response": {"code": 201}}
    # Entering an export window changes BOTH fields -> exactly one POST carrying both.
    assert run_async(api.set_grid_import_export("battery_ok", False)) is True
    grid_posts = [req[2] for req in api.requests_made if req[0] == "POST" and req[1].endswith("/grid_import_export")]
    assert grid_posts == [{"customer_preferred_export_rule": "battery_ok", "disallow_charge_from_grid_with_solar_installed": True}]
    assert api._last_sent["export_rule"] == "battery_ok" and api._last_sent["grid_charging"] is False
    # Unchanged pair -> deduped, no second POST.
    run_async(api.set_grid_import_export("battery_ok", False))
    assert len([r for r in api.requests_made if r[0] == "POST"]) == 1
    # Cache coherence: a manual single-field setter sees the pair the combined setter left behind.
    assert run_async(api.set_export_rule("battery_ok")) is True  # matches cached export_rule -> deduped
    assert len([r for r in api.requests_made if r[0] == "POST"]) == 1
    # Changing only grid charging via the combined setter re-POSTs (one call) and updates both caches.
    assert run_async(api.set_grid_import_export("battery_ok", True)) is True
    assert len([r for r in api.requests_made if r[0] == "POST"]) == 2
    assert api._last_sent["grid_charging"] is True


def test_teslemetry_assert_device_state_dedupes_repeat():
    """Asserting an unchanged desired state issues no further REST commands (write-on-change)."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    desired = {"export_rule": "pv_only", "grid_charging": True, "reserve": 20, "mode": "self_consumption"}
    run_async(api.assert_device_state(desired))
    first_count = len(api.requests_made)
    run_async(api.assert_device_state(desired))
    assert len(api.requests_made) == first_count


def settle_commits(api):
    """Let the latest commit's settle wait run out, as it does on the component's own loop a few seconds after the commit."""
    with patch("asyncio.sleep", AsyncMock()):
        run_async(api._assert_when_settled(api._assert_request))


def test_teslemetry_apply_schedule_asserts_once_settled():
    """Committing a schedule mid-window asserts the device state once the commits settle, without waiting for the next run cycle."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.last_soc = 50
    api.get_minutes_now = lambda: 2 * 60
    api.pending_schedule["charge"] = {"start_time": "01:00:00", "end_time": "05:00:00", "soc": 90, "enable": 1}
    run_async(api.switch_event("switch.predbat_teslemetry_schedule_write", "turn_on"))
    assert api.requests_made == [], "nothing is sent until the commit has settled"
    settle_commits(api)
    posts = [(req[1], req[2]) for req in api.requests_made if req[0] == "POST"]
    assert ("/api/1/energy_sites/123456/operation", {"default_real_mode": "backup"}) in posts
    assert ("/api/1/energy_sites/123456/backup", {"backup_reserve_percent": 90}) in posts


def test_teslemetry_run_asserts_schedule_each_cycle():
    """A healthy run cycle evaluates the committed schedule and asserts the device state."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    # Deliberately out of sync with the idle-state default schedule (mode/reserve), unlike
    # SITE_INFO_FULL: fetch_site_info's drift-correction (see fetch_site_info) refreshes the
    # dedupe cache from whatever site_info reports, and if that already matched the emulator's
    # desired idle tuple ("self_consumption"/20, as SITE_INFO_FULL happens to), the subsequent
    # emulator assert would be correctly deduped away with no POST at all - a true negative that
    # would make this test pass for the wrong reason (or fail) regardless of whether run() actually
    # wires the emulator in. Using values that differ guarantees the assert has real work to do.
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_energy": 13500, "nameplate_power": 11500, "max_site_meter_power_ac": 11500, "default_real_mode": "backup", "backup_reserve_percent": 5}}
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.get_minutes_now = lambda: 12 * 60
    assert run_async(api.run(seconds=0, first=True)) is True
    posts = [req[1] for req in api.requests_made if req[0] == "POST"]
    assert "/api/1/energy_sites/123456/operation" in posts


def test_teslemetry_run_skips_assert_when_read_only():
    """Read-only mode gates all emulator device writes."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    api._is_read_only = lambda: True
    run_async(api.run(seconds=0, first=True))
    assert [req for req in api.requests_made if req[0] == "POST"] == []


def test_teslemetry_run_skips_assert_without_soc():
    """The emulator never asserts before a live SOC reading exists (no blind mode changes)."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    # live_status has no mock response -> fetch fails -> last_soc stays None
    run_async(api.run(seconds=0, first=True))
    assert [req for req in api.requests_made if req[0] == "POST"] == []


def _teslemetry_hybrid_record(site_info, override=None):
    """Read site_info, then return (the record's hybrid value or "absent", the component)."""
    api = MockTeslemetryAPI()
    api.hybrid_override = override
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = site_info
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    record = api.build_discovery()["inverters"][0]
    return record.get("hybrid", "absent"), api


def _hybrid_reason_lines(api):
    """The log lines that give the record's hybrid value and its reason."""
    return [message for message in api.log_messages if "inverter_hybrid" in message]


def test_teslemetry_hybrid_reason_logged_once():
    """The reason is logged when site_info first decides the value, not again on a later read that keeps it."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_EXPANSION
    assert run_async(api.fetch_site_info()) is True
    assert run_async(api.fetch_site_info()) is True
    assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid on to discovery (auto: Powerwall 3)"], api.log_messages


def test_teslemetry_record_hybrid_off_for_an_ac_powerwall():
    """An AC-coupled Powerwall 2 (battery_type ac_powerwall) reports hybrid False, so discovery turns inverter_hybrid off.

    With hybrid on, inverter_limit is modelled as a cap on battery + PV combined (see get_total_inverted
    in prediction.py), so the Powerwall's own 5 kW rating clips a separately inverted PV array that it has
    no bearing on - inventing solar clipping and, with it, phantom export windows. The switch itself is
    discovery's to write: Teslemetry never writes it.
    """
    hybrid, api = _teslemetry_hybrid_record(SITE_INFO_AC_POWERWALL)
    assert hybrid is False, hybrid
    assert "switch.predbat_inverter_hybrid" not in api.external_states, api.external_states
    assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid off to discovery (auto: AC-coupled Powerwall)"], api.log_messages


def test_teslemetry_record_hybrid_on_for_powerwall_3():
    """A Powerwall 3 (battery_type solar_powerwall) is a hybrid inverter - solar on its own DC inputs shares
    the one AC nameplate with the battery - so its record reports hybrid True (GH#5275)."""
    hybrid, api = _teslemetry_hybrid_record(SITE_INFO_PW3_EXPANSION)
    assert hybrid is True, hybrid
    assert "switch.predbat_inverter_hybrid" not in api.external_states, api.external_states
    assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid on to discovery (auto: Powerwall 3)"], api.log_messages


def test_teslemetry_record_hybrid_needs_a_powerwall_3_gateway():
    """battery_type solar_powerwall without a "Powerwall 3" gateway reports hybrid False: a Powerwall+ (a Powerwall 2
    with a built-in solar inverter) might report it too, and hybrid on would clip that inverter's output at the
    Powerwall's AC rating (GH#5276 review)."""
    powerwall_plus = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    powerwall_plus["response"]["components"]["gateways"] = [{"part_name": "Tesla Backup Gateway 2", "nameplate_energy_watts": 13500}]
    hybrid, api = _teslemetry_hybrid_record(powerwall_plus)
    assert hybrid is False, hybrid
    assert "switch.predbat_inverter_hybrid" not in api.external_states, api.external_states
    assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid off to discovery (auto: solar_powerwall without a Powerwall 3 gateway)"], api.log_messages


def test_teslemetry_record_hybrid_off_when_the_model_is_unknown():
    """With the Powerwall model unknown (site_info carries no battery_type) the record still says hybrid False -
    the safe setting for an AC-coupled Powerwall, which is what a wrongly-on hybrid would clip - rather than
    leaving it out. Before site_info is read there is no record at all, and no previous configuration either."""
    unknown = copy.deepcopy(SITE_INFO_AC_POWERWALL)
    del unknown["response"]["components"]["battery_type"]
    hybrid, api = _teslemetry_hybrid_record(unknown)
    assert api.battery_type is None and api.powerwall_3 is False, "the fixture must leave the model unknown"
    assert hybrid is False, hybrid
    assert "switch.predbat_inverter_hybrid" not in api.external_states, api.external_states
    assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid off to discovery (auto: Powerwall model unknown)"], api.log_messages
    unread = MockTeslemetryAPI()
    assert unread.build_discovery() is None
    assert unread._legacy_bindings() == {}


def test_teslemetry_hybrid_override_from_apps_yaml():
    """teslemetry_hybrid overrides the model default either way - e.g. a Powerwall 3 beside an existing
    string inverter, whose solar never passes through the Powerwall (GH#5275) - in the record's hybrid value."""
    for site_info, override in ((SITE_INFO_PW3_EXPANSION, False), (SITE_INFO_AC_POWERWALL, True)):
        hybrid, api = _teslemetry_hybrid_record(site_info, override=override)
        assert hybrid is override, (hybrid, override)
        assert "switch.predbat_inverter_hybrid" not in api.external_states, api.external_states
        assert _hybrid_reason_lines(api) == ["Info: Teslemetry reports inverter_hybrid {} to discovery (teslemetry_hybrid in apps.yaml)".format("on" if override else "off")], api.log_messages


def test_teslemetry_initialize_sets_hybrid_override():
    """initialize stores teslemetry_hybrid as True/False; anything else - unset (None), or a string the boolean
    schema rejects - is None, which means "decide from the model"."""
    api = MockTeslemetryAPI()
    for value, expected in ((True, True), (False, False), (None, None), ("true", None), ("off", None), ("auto", None)):
        api.initialize(hybrid=value)
        assert api.hybrid_override is expected, value


def test_teslemetry_hybrid_unset_reaches_the_component_as_none(my_predbat):
    """Through the real registry path (Components.initialize on a Predbat fixture), an unset or empty
    teslemetry_hybrid reaches TeslemetryAPI.initialize() as None, not False, so the model decides; an explicit
    value arrives as given."""
    from components import Components

    saved_args = dict(my_predbat.args)
    try:
        for extra, expected in (({}, None), ({"teslemetry_hybrid": None}, None), ({"teslemetry_hybrid": False}, False), ({"teslemetry_hybrid": True}, True)):
            my_predbat.args.clear()
            my_predbat.args.update(saved_args)
            my_predbat.args.pop("teslemetry_hybrid", None)
            my_predbat.args["teslemetry_key"] = "test-token"
            my_predbat.args.update(extra)
            components = Components(my_predbat)
            components.initialize(only="teslemetry", phase=1)
            api = components.components.get("teslemetry")
            assert api is not None, extra
            assert api.hybrid_override is expected, extra
    finally:
        my_predbat.args.clear()
        my_predbat.args.update(saved_args)


def test_teslemetry_hybrid_registered_as_an_optional_apps_yaml_key():
    """teslemetry_hybrid is a registry arg with no default (unset must reach the component as None, not
    False) and a boolean in the apps.yaml schema."""
    from components import COMPONENT_LIST
    from tests.test_apps_schema_descriptions import validation_spec

    arg = COMPONENT_LIST["teslemetry"]["args"]["hybrid"]
    assert arg["config"] == "teslemetry_hybrid"
    assert arg["required"] is False
    assert "default" not in arg
    assert validation_spec("teslemetry_hybrid") == {"type": "boolean"}


def _site_info_without_net_meter_mode(net_meter_mode=None):
    """A Powerwall 3 site_info with net_meter_mode removed, or set to the given value (GH#5710)."""
    site_info = copy.deepcopy(SITE_INFO_PW3_EXPANSION)
    site_info["response"]["components"].pop("net_meter_mode")
    if net_meter_mode is not None:
        site_info["response"]["components"]["net_meter_mode"] = net_meter_mode
    return site_info


def _export_warnings(api):
    """Return the logged warnings about the battery export permission."""
    return [message for message in api.log_messages if message.startswith("Warn:") and "not permitted to export battery energy" in message]


def test_teslemetry_battery_export_permitted_from_net_meter_mode():
    """net_meter_mode battery_ok means the Powerwall may export battery energy; missing, or any other value, means the
    installer left the site at Solar Only, so the binary sensor reads off and one warning says what to do (GH#5710)."""
    sensor = "binary_sensor.predbat_teslemetry_battery_export_permitted"

    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_PW3_EXPANSION
    assert run_async(api.fetch_site_info()) is True
    assert api.dashboard_items[sensor]["state"] == "on"
    assert api.dashboard_items[sensor]["attributes"]["net_meter_mode"] == "battery_ok"
    assert api.battery_export_permitted is True
    assert _export_warnings(api) == []

    for net_meter_mode, named in ((None, "not set"), ("pv_only", "pv_only")):
        api = MockTeslemetryAPI()
        api.mock_responses["/api/1/energy_sites/123456/site_info"] = _site_info_without_net_meter_mode(net_meter_mode)
        assert run_async(api.fetch_site_info()) is True
        assert api.dashboard_items[sensor]["state"] == "off", net_meter_mode
        assert api.battery_export_permitted is False
        warnings = _export_warnings(api)
        assert len(warnings) == 1, warnings
        assert "site export permission is {}".format(named) in warnings[0]
        assert "Solar and Battery" in warnings[0] and "teslemetry_battery_export" in warnings[0]
        # Once per boot, not once per read
        api.update_battery_export_permitted(api.mock_responses["/api/1/energy_sites/123456/site_info"]["response"]["components"])
        assert len(_export_warnings(api)) == 1


def test_teslemetry_battery_export_override_from_apps_yaml():
    """teslemetry_battery_export overrides the detection either way, and an override is a choice, not a fault to warn about."""
    sensor = "binary_sensor.predbat_teslemetry_battery_export_permitted"
    for site_info, override in ((_site_info_without_net_meter_mode(), True), (SITE_INFO_PW3_EXPANSION, False)):
        api = MockTeslemetryAPI()
        api.battery_export_override = override
        api.mock_responses["/api/1/energy_sites/123456/site_info"] = site_info
        assert run_async(api.fetch_site_info()) is True
        assert api.dashboard_items[sensor]["state"] == ("on" if override else "off")
        assert api.battery_export_permitted is override
        assert _export_warnings(api) == []
        assert any("teslemetry_battery_export in apps.yaml" in message for message in api.log_messages)


def test_teslemetry_battery_export_rechecked_until_permitted():
    """run() re-reads site_info SITE_INFO_BOOT_RECHECK_SECONDS after boot and every SITE_INFO_RECHECK_SECONDS after that,
    so a site left at Solar Only has the restriction lifted once net_meter_mode reads battery_ok - the installer usually
    fixes it while Predbat is running (GH#5710)."""
    sensor = "binary_sensor.predbat_teslemetry_battery_export_permitted"
    path = "/api/1/energy_sites/123456/site_info"
    api, calls = _make_run_api_with_fetch_capture()
    api.fetch_site_info = TeslemetryAPI.fetch_site_info.__get__(api)
    api.mock_responses[path] = _site_info_without_net_meter_mode()

    def site_info_reads():
        """Count the site_info requests made so far."""
        return sum(1 for request in api.requests_made if request[1] == path)

    assert run_async(api.run(0, True)) is True
    assert api.dashboard_items[sensor]["state"] == "off"
    assert site_info_reads() == 1
    boot = SITE_INFO_BOOT_RECHECK_SECONDS
    # Not yet due
    assert run_async(api.run(boot - 60, False)) is True
    assert site_info_reads() == 1
    # Due, still blocked: the restriction stays and the warning is not repeated
    assert run_async(api.run(boot, False)) is True
    assert site_info_reads() == 2
    assert api.dashboard_items[sensor]["state"] == "off"
    assert len(_export_warnings(api)) == 1
    # Hourly from then on
    assert run_async(api.run(boot + SITE_INFO_RECHECK_SECONDS - 60, False)) is True
    assert site_info_reads() == 2
    # The installer fixes it
    api.mock_responses[path] = SITE_INFO_PW3_EXPANSION
    assert run_async(api.run(boot + SITE_INFO_RECHECK_SECONDS, False)) is True
    assert site_info_reads() == 3
    assert api.dashboard_items[sensor]["state"] == "on"
    assert any("battery export permitted" in message for message in api.log_messages)
    # A permitted site keeps being re-read on the same timer, for its reserve and mode
    assert run_async(api.run(boot + 2 * SITE_INFO_RECHECK_SECONDS, False)) is True
    assert site_info_reads() == 4
    assert api.dashboard_items[sensor]["state"] == "on"


def test_teslemetry_battery_export_override_survives_the_site_info_recheck():
    """teslemetry_battery_export: false is the user's choice: site_info is still re-read, but the re-read cannot undo it."""
    path = "/api/1/energy_sites/123456/site_info"
    api, calls = _make_run_api_with_fetch_capture()
    api.fetch_site_info = TeslemetryAPI.fetch_site_info.__get__(api)
    api.battery_export_override = False
    api.mock_responses[path] = SITE_INFO_PW3_EXPANSION
    assert run_async(api.run(0, True)) is True
    assert run_async(api.run(SITE_INFO_BOOT_RECHECK_SECONDS, False)) is True
    assert sum(1 for request in api.requests_made if request[1] == path) == 2
    assert api.battery_export_permitted is False


def _site_info_with_device_settings(reserve=None, mode=None, export_rule=None, grid_charging=None):
    """SITE_INFO with the device's backup reserve, mode, export rule and/or grid charging replaced."""
    site_info = copy.deepcopy(SITE_INFO)
    if reserve is not None:
        site_info["response"]["backup_reserve_percent"] = reserve
    if mode is not None:
        site_info["response"]["default_real_mode"] = mode
    components = site_info["response"].setdefault("components", {})
    if export_rule is not None:
        components["customer_preferred_export_rule"] = export_rule
    if grid_charging is not None:
        components["disallow_charge_from_grid_with_solar_installed"] = not grid_charging
    return site_info


def _device_drift_warnings(api):
    """Return the logged warnings about a device setting changed outside Predbat."""
    return [message for message in api.log_messages if message.startswith("Warn:") and "but Predbat last set" in message]


def _booted_recheck_api():
    """A run()-driveable API that has booted and asserted its tuple, with the request log cleared.

    The site_info mock is set to the reserve, mode, export rule and grid charging Predbat has just written, so a
    recheck that reads it finds the device agreeing with Predbat. The two-hourly forced re-assert is pushed out of
    the way, so any command a test sees comes from a recheck. Returns (api, reserve, mode).
    """
    api = _make_forced_assert_api()
    run_async(api.run(seconds=0, first=True))
    api._last_forced_assert = 10 * FORCED_ASSERT_SECONDS
    reserve = api._last_sent["backup_reserve"]
    mode = api._last_sent["operation_mode"]
    api._device_settings = {"export_rule": api._last_sent["export_rule"], "grid_charging": api._last_sent["grid_charging"]}
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=reserve, mode=mode)
    api.requests_made.clear()
    api.log_messages.clear()
    return api, reserve, mode


def _device_site_info(api, **changes):
    """site_info for a booted recheck api: the export rule and grid charging Predbat sent, plus the given changes."""
    settings = dict(api._device_settings)
    settings.update(changes)
    return _site_info_with_device_settings(**settings)


def _site_info_reads(api):
    """Count the site_info requests made so far."""
    return sum(1 for request in api.requests_made if request[1] == "/api/1/energy_sites/123456/site_info")


def test_teslemetry_recheck_resends_a_reserve_changed_outside_predbat():
    """A backup reserve written by the previous Predbat process just after this one booted is re-sent 5 minutes in.

    This is the rolling-restart race: the new process reads the device at boot, then the old process (still
    running) writes a hold reserve at the live SoC. The new process's dedupe cache holds the boot value, so
    without a re-read it never re-sends its own reserve until the forced re-assert, and the reserve blocks the
    export in the meantime. The recheck runs before the cycle's assert, so the correction lands the same cycle.
    """
    api, reserve, mode = _booted_recheck_api()
    stale = reserve + 32
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=stale, mode=mode)
    # Not due yet: nothing is read, so nothing is corrected
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS - 60, first=False))
    assert _site_info_reads(api) == 0
    assert _control_posts(api) == []
    # Due: the device's reserve is read, found changed, and Predbat's own reserve is sent again in the same cycle
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS, first=False))
    assert _site_info_reads(api) == 1
    assert _control_posts(api) == ["backup"]
    backup_posts = [request for request in api.requests_made if request[0] == "POST" and request[1].endswith("/backup")]
    assert backup_posts[-1][2] == {"backup_reserve_percent": reserve}
    assert api._last_sent["backup_reserve"] == reserve
    warnings = _device_drift_warnings(api)
    assert len(warnings) == 1 and "backup reserve on the Powerwall is {} but Predbat last set {}".format(stale, reserve) in warnings[0]


def test_teslemetry_recheck_hourly_after_the_boot_recheck():
    """After the boot recheck site_info is read hourly, and a reserve changed in between (the Tesla app) is put back then."""
    api, reserve, mode = _booted_recheck_api()
    boot = SITE_INFO_BOOT_RECHECK_SECONDS
    run_async(api.run(seconds=boot, first=False))
    assert _site_info_reads(api) == 1
    stale = reserve + 32
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=stale, mode=mode)
    for seconds in range(boot + 60, boot + SITE_INFO_RECHECK_SECONDS, 60):
        run_async(api.run(seconds=seconds, first=False))
    assert _site_info_reads(api) == 1
    assert _control_posts(api) == []
    run_async(api.run(seconds=boot + SITE_INFO_RECHECK_SECONDS, first=False))
    assert _site_info_reads(api) == 2
    assert _control_posts(api) == ["backup"]


def test_teslemetry_recheck_resends_a_mode_changed_outside_predbat():
    """The same recheck corrects the operation mode, which the outgoing process can also have written."""
    api, reserve, mode = _booted_recheck_api()
    other = next(option for option in OPERATION_MODES if option != mode)
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=reserve, mode=other)
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS, first=False))
    assert _control_posts(api) == ["operation"]
    assert api._last_sent["operation_mode"] == mode
    assert len(_device_drift_warnings(api)) == 1


def test_teslemetry_recheck_resends_an_export_rule_changed_outside_predbat():
    """The recheck corrects the export rule too: an outgoing process's idle pv_only written after this one's battery_ok
    would otherwise be deduped away every cycle and hold the export window at solar only until the forced re-assert."""
    api, reserve, mode = _booted_recheck_api()
    sent = api._last_sent["export_rule"]
    other = next(rule for rule in EXPORT_RULES if rule != sent)
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=reserve, mode=mode, export_rule=other)
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS, first=False))
    assert _control_posts(api) == ["grid_import_export"]
    posts = [request[2] for request in api.requests_made if request[0] == "POST" and request[1].endswith("/grid_import_export")]
    assert posts[-1]["customer_preferred_export_rule"] == sent
    assert api._last_sent["export_rule"] == sent
    warnings = _device_drift_warnings(api)
    assert len(warnings) == 1 and "export rule on the Powerwall is {} but Predbat last set {}".format(other, sent) in warnings[0]


def test_teslemetry_recheck_resends_grid_charging_changed_outside_predbat():
    """The recheck corrects the grid-charging permission, read from disallow_charge_from_grid_with_solar_installed."""
    api, reserve, mode = _booted_recheck_api()
    sent = api._last_sent["grid_charging"]
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=reserve, mode=mode, grid_charging=not sent)
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS, first=False))
    assert _control_posts(api) == ["grid_import_export"]
    posts = [request[2] for request in api.requests_made if request[0] == "POST" and request[1].endswith("/grid_import_export")]
    assert posts[-1]["disallow_charge_from_grid_with_solar_installed"] is (not sent)
    assert api._last_sent["grid_charging"] == sent
    assert len(_device_drift_warnings(api)) == 1


def test_teslemetry_recheck_ignores_missing_or_unknown_export_fields():
    """A site_info without the export fields, or with a rule Predbat does not know, leaves the cache alone and sends nothing."""
    api, reserve, mode = _booted_recheck_api()
    site_info = _device_site_info(api, reserve=reserve, mode=mode)
    site_info["response"]["components"].pop("disallow_charge_from_grid_with_solar_installed", None)
    site_info["response"]["components"]["customer_preferred_export_rule"] = "something_new"
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = site_info
    run_async(api.run(seconds=SITE_INFO_BOOT_RECHECK_SECONDS, first=False))
    assert _site_info_reads(api) == 1
    assert _control_posts(api) == []
    assert _device_drift_warnings(api) == []


def test_teslemetry_recheck_matching_device_sends_nothing():
    """When the device agrees with what Predbat last sent, a recheck costs one read and no command or warning."""
    api, reserve, mode = _booted_recheck_api()
    for seconds in range(60, SITE_INFO_BOOT_RECHECK_SECONDS + 2 * SITE_INFO_RECHECK_SECONDS + 60, 60):
        run_async(api.run(seconds=seconds, first=False))
    assert _site_info_reads(api) == 3
    assert _control_posts(api) == []
    assert _device_drift_warnings(api) == []


def test_teslemetry_recheck_does_not_resend_every_time_to_a_device_that_ignores_it():
    """A device that keeps reporting the same different value after Predbat re-sent its own is not fought every recheck.

    The Powerwall may clamp or round a value, or a home automation may keep setting its own. Predbat re-sends once,
    then leaves it to the forced re-assert, so a mismatch that never clears does not cost a command every recheck.
    A new mismatch, or the device agreeing again, resets it.
    """
    api, reserve, mode = _booted_recheck_api()
    boot, hour = SITE_INFO_BOOT_RECHECK_SECONDS, SITE_INFO_RECHECK_SECONDS
    stale = reserve + 32
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=stale, mode=mode)
    run_async(api.run(seconds=boot, first=False))
    assert _control_posts(api) == ["backup"]
    # The device still shows the same value after the re-send: no second command and no second warning
    api.requests_made.clear()
    for seconds in (boot + hour, boot + 2 * hour):
        run_async(api.run(seconds=seconds, first=False))
    assert _site_info_reads(api) == 2
    assert _control_posts(api) == []
    assert len(_device_drift_warnings(api)) == 1
    # The device takes Predbat's value, then is changed again: that is a new change, so it is re-sent
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=reserve, mode=mode)
    run_async(api.run(seconds=boot + 3 * hour, first=False))
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = _device_site_info(api, reserve=stale, mode=mode)
    run_async(api.run(seconds=boot + 4 * hour, first=False))
    assert _control_posts(api) == ["backup"]
    assert len(_device_drift_warnings(api)) == 2


def test_teslemetry_boot_read_logs_no_drift():
    """The boot site_info read seeds the cache silently: nothing has been sent yet, so nothing has drifted."""
    api = _make_forced_assert_api()
    run_async(api.run(seconds=0, first=True))
    assert _device_drift_warnings(api) == []


def test_teslemetry_initialize_sets_battery_export_override():
    """initialize stores teslemetry_battery_export as True/False; anything else is None, meaning "decide from site_info"."""
    api = MockTeslemetryAPI()
    for value, expected in ((True, True), (False, False), (None, None), ("true", None), ("auto", None)):
        api.initialize(battery_export=value)
        assert api.battery_export_override is expected, value
        assert api.battery_export_permitted is True


def test_teslemetry_battery_export_registered_as_an_optional_apps_yaml_key():
    """teslemetry_battery_export has no registry default, so unset reaches the component as None, and both it and the
    inverter-side battery_export_permitted arg are in the apps.yaml schema."""
    from components import COMPONENT_LIST
    from config import APPS_SCHEMA
    from tests.test_apps_schema_descriptions import validation_spec

    arg = COMPONENT_LIST["teslemetry"]["args"]["battery_export"]
    assert arg["config"] == "teslemetry_battery_export"
    assert arg["required"] is False
    assert "default" not in arg
    assert validation_spec("teslemetry_battery_export") == {"type": "boolean"}
    assert APPS_SCHEMA["battery_export_permitted"]["sensor_type"] == "boolean"


def test_teslemetry_site_info_publishes_site_info_entity():
    """site_info is republished wholesale as a review entity, nesting intact."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_AC_POWERWALL
    assert run_async(api.fetch_site_info()) is True
    item = api.dashboard_items["sensor.predbat_teslemetry_site_info"]
    assert item["state"] == "Home"
    attributes = item["attributes"]
    assert attributes["friendly_name"] == "Powerwall Site Info"
    assert attributes["state_class"] is None
    assert attributes["nameplate_power"] == 5000
    assert attributes["nameplate_energy"] == 13500
    assert attributes["max_site_meter_power_ac"] == 1000000000
    # The fields that decide how Predbat models the site are all nested under components.
    assert attributes["components"]["battery_type"] == "ac_powerwall"
    assert attributes["components"]["solar_type"] == "pv_panel"
    assert attributes["components"]["customer_preferred_export_rule"] == "pv_only"
    assert attributes["components"]["batteries"][0]["part_name"] == "Powerwall 2"
    assert attributes["components"]["batteries"][0]["nameplate_max_discharge_power"] == 5000


def test_teslemetry_site_info_entity_omits_tariff_blobs():
    """The tariff structures are dropped - large, nested, and already hidden from the debug log."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_AC_POWERWALL
    assert run_async(api.fetch_site_info()) is True
    attributes = api.dashboard_items["sensor.predbat_teslemetry_site_info"]["attributes"]
    assert "tariff_content" not in attributes
    assert "tariff_content_v2" not in attributes


def test_teslemetry_site_info_entity_does_not_mutate_response():
    """Filtering builds a new dict, so the response the rest of fetch_site_info reads is untouched."""
    api = MockTeslemetryAPI()
    site_info = copy.deepcopy(SITE_INFO_AC_POWERWALL)
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = site_info
    assert run_async(api.fetch_site_info()) is True
    assert site_info["response"]["tariff_content_v2"] == {"code": "PREDBAT-NORMAL"}
    assert api.entity_states["sensor.predbat_teslemetry_soc_max"] == 13.5


def test_teslemetry_site_info_entity_survives_minimal_response():
    """A site_info carrying almost nothing still publishes the entity rather than raising."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_energy": 13500}}
    assert run_async(api.fetch_site_info()) is True
    item = api.dashboard_items["sensor.predbat_teslemetry_site_info"]
    assert item["state"] == "unknown"
    assert item["attributes"]["nameplate_energy"] == 13500


def test_teslemetry_automatic_config_sets_args():
    """automatic_config wires every inverter arg to this component's published entities.

    battery_rate_max/inverter_limit are wired only once fetch_site_info has actually published
    those sensors (see test_teslemetry_automatic_config_skips_unpublished_rate_sensors for the
    absent-fields case), so this test seeds them via SITE_INFO_FULL first.
    """
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    _apply_legacy(api)
    assert api.args_set["inverter_type"] == ["TESLA"]
    assert api.args_set["num_inverters"] == 1
    assert "inverter_reserve_max" not in api.args_set  # not overridden: Predbat's default (100) allows the full reserve range
    assert api.args_set["soc_percent"] == ["sensor.predbat_teslemetry_soc"]
    assert api.args_set["soc_max"] == ["sensor.predbat_teslemetry_soc_max"]
    assert api.args_set["battery_power"] == ["sensor.predbat_teslemetry_battery_power"]
    assert api.args_set["battery_power_invert"] == [False]
    assert api.args_set["grid_power"] == ["sensor.predbat_teslemetry_grid_power"]
    assert api.args_set["grid_power_invert"] == [True]
    assert api.args_set["load_power"] == ["sensor.predbat_teslemetry_load_power"]
    assert api.args_set["pv_power"] == ["sensor.predbat_teslemetry_solar_power"]
    assert api.args_set["load_today"] == ["sensor.predbat_teslemetry_load_today"]
    assert api.args_set["import_today"] == ["sensor.predbat_teslemetry_import_today"]
    assert api.args_set["export_today"] == ["sensor.predbat_teslemetry_export_today"]
    assert api.args_set["pv_today"] == ["sensor.predbat_teslemetry_solar_today"]
    assert api.args_set["battery_rate_max"] == ["sensor.predbat_teslemetry_battery_rate_max"]
    assert api.args_set["inverter_limit"] == ["sensor.predbat_teslemetry_inverter_limit"]
    assert api.args_set["reserve"] == ["number.predbat_teslemetry_schedule_reserve"]
    assert api.args_set["charge_start_time"] == ["select.predbat_teslemetry_schedule_charge_start_time"]
    assert api.args_set["charge_end_time"] == ["select.predbat_teslemetry_schedule_charge_end_time"]
    assert api.args_set["charge_limit"] == ["number.predbat_teslemetry_schedule_charge_soc"]
    assert api.args_set["scheduled_charge_enable"] == ["switch.predbat_teslemetry_schedule_charge_enable"]
    assert api.args_set["discharge_start_time"] == ["select.predbat_teslemetry_schedule_discharge_start_time"]
    assert api.args_set["discharge_end_time"] == ["select.predbat_teslemetry_schedule_discharge_end_time"]
    assert api.args_set["discharge_target_soc"] == ["number.predbat_teslemetry_schedule_discharge_soc"]
    assert api.args_set["scheduled_discharge_enable"] == ["switch.predbat_teslemetry_schedule_discharge_enable"]
    assert api.args_set["schedule_write_button"] == ["switch.predbat_teslemetry_schedule_write"]
    assert api.args_set["battery_export_permitted"] == ["binary_sensor.predbat_teslemetry_battery_export_permitted"]


def test_teslemetry_automatic_config_skips_unpublished_rate_sensors():
    """automatic_config must not wire battery_rate_max/inverter_limit args when fetch_site_info
    never published those sensors (site missing nameplate_power) - doing
    so unconditionally would point Predbat at entities that never exist. Other args (e.g. soc_max)
    must still be wired normally."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    # Only nameplate_energy present -> soc_max is published but neither battery_rate_max nor
    # inverter_limit is (see fetch_site_info: both are conditional on nameplate_power).
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_energy": 13500, "default_real_mode": "self_consumption", "backup_reserve_percent": 20}}
    assert run_async(api.fetch_site_info()) is True
    assert "sensor.predbat_teslemetry_battery_rate_max" not in api.entity_states
    assert "sensor.predbat_teslemetry_inverter_limit" not in api.entity_states
    api.site_info_done = True
    _apply_legacy(api)
    assert "battery_rate_max" not in api.args_set
    assert "inverter_limit" not in api.args_set
    assert api.args_set["soc_max"] == ["sensor.predbat_teslemetry_soc_max"]


def test_teslemetry_automatic_config_references_published_entities():
    """Every entity automatic_config references is actually published by the component."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.register_control_entities()
    run_async(api.fetch_live_status())
    run_async(api.fetch_site_info())
    run_async(api.fetch_energy_today())
    api.site_info_done = True
    _apply_legacy(api)
    published = set(api.dashboard_items.keys())
    for arg, value in api.args_set.items():
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and "." in item:
                    assert item in published, "automatic_config references unpublished entity {} (arg {})".format(item, arg)


def test_teslemetry_run_triggers_automatic_config_once_after_site_info():
    """run() calls automatic_config exactly once, only when automatic is enabled and site_info succeeded."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    api.automatic = True
    opt_ins, _, writes = _tesla_recording_opt_in(api)
    run_async(api.run(seconds=0, first=True))
    assert len(opt_ins) == 1, opt_ins
    run_async(api.run(seconds=120, first=False))
    assert len(opt_ins) == 1, "asked once: it opted in on the first cycle"
    assert writes == [], writes

    api_off = MockTeslemetryAPI()
    api_off.register_control_entities()
    command_ok_responses(api_off)
    api_off.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api_off.mock_responses["/api/1/energy_sites/123456/site_info"] = SITE_INFO_FULL
    api_off.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api_off.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    off_opt_ins, _, _ = _tesla_recording_opt_in(api_off)
    run_async(api_off.run(seconds=0, first=True))
    assert off_opt_ins == [] and api_off.args_set == {}


def test_teslemetry_mock_base_get_arg_consults_args():
    """The CLI harness MockBase.get_arg reflects configured args so set_read_only defaults the standalone test to read-only (controls unchanged)."""
    from teslemetry import MockBase

    base = MockBase()
    # Default (no set_read_only configured): the CLI harness sets this itself, but the raw default must be False.
    assert base.get_arg("set_read_only", False) is False
    # Read-only test mode: set_read_only True must be reflected back so _is_read_only() gates control writes.
    base.args["set_read_only"] = True
    assert base.get_arg("set_read_only", False) is True


def test_teslemetry_discover_site_uses_first_and_filters():
    """discover_site reads /api/1/products, ignores non-energy products, applies the site_id filter and picks the first match."""
    products = {"response": [{"vehicle_id": 900}, {"energy_site_id": 111, "resource_type": "battery"}, {"energy_site_id": 222, "resource_type": "battery"}]}

    # No filter: first energy site is used, vehicle ignored.
    api = MockTeslemetryAPI()
    api.site_id = ""
    api.mock_responses["/api/1/products"] = products
    assert run_async(api.discover_site()) is True
    assert api.site_id == "111"

    # Filter selects a specific site (as a string id).
    api = MockTeslemetryAPI()
    api.site_id = ""
    api.site_filter = ["222"]
    api.mock_responses["/api/1/products"] = products
    assert run_async(api.discover_site()) is True
    assert api.site_id == "222"


def test_teslemetry_discover_site_no_match_returns_false():
    """discover_site returns False and leaves site_id empty when the filter matches nothing or the read fails."""
    products = {"response": [{"energy_site_id": 111, "resource_type": "battery"}]}

    api = MockTeslemetryAPI()
    api.site_id = ""
    api.site_filter = ["999"]
    api.mock_responses["/api/1/products"] = products
    assert run_async(api.discover_site()) is False
    assert api.site_id == ""

    # products read fails (no mock response) -> False.
    api = MockTeslemetryAPI()
    api.site_id = ""
    assert run_async(api.discover_site()) is False
    assert api.site_id == ""


def test_teslemetry_run_discovers_site_before_polling():
    """run() resolves the site via /api/1/products when none is configured, then proceeds to poll and report."""
    api = MockTeslemetryAPI()
    api.site_id = ""
    api.site_filter = []
    api.mock_responses["/api/1/products"] = {"response": [{"energy_site_id": 777, "resource_type": "battery"}]}
    api.mock_responses["/api/1/energy_sites/777/site_info"] = SITE_INFO_FULL
    api.mock_responses["/api/1/energy_sites/777/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/777/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/777/tariff_rate"] = TARIFF_RATE_NORMAL
    assert run_async(api.run(0, True)) is True
    assert api.site_id == "777"
    assert any(req[1] == "/api/1/products" for req in api.requests_made)
    assert api.dashboard_items["sensor.predbat_teslemetry_soc"]["state"] == LIVE_STATUS["response"]["percentage_charged"]


def test_teslemetry_summarize_for_log_hides_bulk():
    """The log summariser hides the history time_series and tariff blocks (which are huge) while
    keeping small fields and reporting counts/codes so the endpoint output stays readable."""
    data = {
        "response": {
            "serial_number": "TG123",
            "period": "day",
            "time_series": [{"x": 1}, {"x": 2}, {"x": 3}],
            "SmartBreakerEnergyLogs": [{"a": 1}],
            "tariff_content_v2": {"code": "PREDBAT-NORMAL", "energy_charges": {"lots": "of data"}},
            "tariff_content": {"code": "CUSTOMER-TARIFF", "energy_charges": {"lots": "of data"}},
        }
    }
    summary = TeslemetryAPI._summarize_for_log(data)["response"]
    assert summary["serial_number"] == "TG123"
    assert summary["period"] == "day"
    assert summary["time_series"] == "[3 entries hidden]"
    assert summary["SmartBreakerEnergyLogs"] == "[1 entries hidden]"
    assert summary["tariff_content_v2"] == "[hidden, code=PREDBAT-NORMAL]"
    assert summary["tariff_content"] == "[hidden, code=CUSTOMER-TARIFF]"
    # Small responses (e.g. live_status) pass through unchanged.
    small = {"response": {"percentage_charged": 50}}
    assert TeslemetryAPI._summarize_for_log(small) == small


def test_teslemetry_soc_rounded_to_2dp():
    """The published SoC is rounded to 2 decimal places rather than the raw high-precision device value."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": 51.58628278012103}}
    run_async(api.fetch_live_status())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc"]["state"] == 51.59


def test_teslemetry_soc_max_estimated_from_battery_count_when_no_capacity_field():
    """When the API exposes no capacity field (observed on PW3), soc_max is estimated from battery_count,
    and a later real value from live_status (total_pack_energy) upgrades the estimate."""
    api = MockTeslemetryAPI()
    # site_info like the real PW3: nameplate_power + battery_count, but no nameplate_energy/total_pack_energy.
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 11500, "battery_count": 1, "default_real_mode": "autonomous", "backup_reserve_percent": 0}}
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5
    assert api.soc_max_real is False

    # A real total_pack_energy from live_status upgrades the estimate.
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": 50, "total_pack_energy": 14000}}
    run_async(api.fetch_live_status())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 14.0
    assert api.soc_max_real is True


def test_teslemetry_soc_max_estimate_distinguishes_powerwall_1():
    """A Powerwall 1 (low ~3.3 kW inverter) is estimated at 6.4 kWh; a Powerwall 2/3 at 13.5 kWh - told
    apart by per-unit nameplate power, and scaled by battery_count."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 3300, "battery_count": 1, "components": {"gateways": [{"part_name": "Powerwall"}]}}}
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 6.4

    # Two Powerwall 2 units (5 kW each) -> 2 x 13.5 = 27 kWh.
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 10000, "battery_count": 2, "components": {"gateways": [{"part_name": "Powerwall 2"}]}}}
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 27.0


def test_teslemetry_soc_max_derived_from_energy_left():
    """soc_max is derived from energy_left / percentage_charged when total_pack_energy is absent but energy_left is present."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": 50, "energy_left": 6750}}
    run_async(api.fetch_live_status())
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5


def test_teslemetry_inverter_limit_sentinel_clamped_to_nameplate():
    """An 'unlimited' max_site_meter_power_ac sentinel (e.g. 1e9) has no effect; inverter_limit is nameplate_power."""
    api = MockTeslemetryAPI()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 11500, "max_site_meter_power_ac": 1000000000}}
    run_async(api.fetch_site_info())
    assert api.dashboard_items["sensor.predbat_teslemetry_inverter_limit"]["state"] == 11500


def test_teslemetry_run_auto_config_fires_with_soc_max_from_live_status():
    """automatic_config fires even when site_info lacks nameplate_energy, because soc_max is published
    from live_status total_pack_energy before the (reordered) auto-config gate is evaluated."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    api.automatic = True
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 11500, "default_real_mode": "self_consumption", "backup_reserve_percent": 20, "tariff_content_v2": {"code": "PREDBAT-NORMAL"}}}
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": {"percentage_charged": 42, "total_pack_energy": 13500}}
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    opt_ins, _, _ = _tesla_recording_opt_in(api)
    run_async(api.run(0, True))
    assert api.dashboard_items["sensor.predbat_teslemetry_soc_max"]["state"] == 13.5
    assert len(opt_ins) == 1, opt_ins
    assert api._legacy_bindings()["soc_max"] == ["sensor.predbat_teslemetry_soc_max"]


def test_teslemetry_cli_harness_signals_failure_on_auth_error():
    """The standalone CLI harness returns False on an auth failure (so main() exits non-zero) and True on a healthy run - a broken connection must not look like a pass."""
    import io
    import contextlib
    import teslemetry

    async def auth_fail_request(self, method, path, json_body=None):
        """Simulate every request 401ing (bad token)."""
        self.api_auth_failed = True
        return None

    async def healthy_request(self, method, path, json_body=None):
        """Simulate a healthy, connected Powerwall for every endpoint."""
        if method == "POST":
            return {"response": {}}
        if "products" in path:
            return {"response": [{"energy_site_id": "site123", "resource_type": "battery"}]}
        if "site_info" in path:
            return {"response": {"nameplate_energy": 13500, "nameplate_power": 11500, "max_site_meter_power_ac": 11500, "default_real_mode": "self_consumption", "backup_reserve_percent": 20}}
        if "live_status" in path:
            return {"response": {"percentage_charged": 50}}
        if "calendar_history" in path:
            return {"response": {"time_series": []}}
        if "tariff_rate" in path:
            return {"response": {"tariff_content_v2": {"code": "PREDBAT-NORMAL"}}}
        return None

    original = teslemetry.TeslemetryAPI._request
    try:
        teslemetry.TeslemetryAPI._request = auth_fail_request
        with contextlib.redirect_stdout(io.StringIO()):
            failed = run_async(teslemetry.test_teslemetry_api("bad-token", "site123"))
        assert failed is False

        teslemetry.TeslemetryAPI._request = healthy_request
        with contextlib.redirect_stdout(io.StringIO()):
            ok = run_async(teslemetry.test_teslemetry_api("good-token", "site123"))
        assert ok is True
    finally:
        teslemetry.TeslemetryAPI._request = original


def test_teslemetry_cli_harness_wires_oauth_args():
    """test_teslemetry_api must forward auth_method/token_expires_at/token_hash/user_id through to
    the component (and user_id into MockBase.args, where OAuthMixin's refresh reads instance_id from)
    so the standalone CLI harness can exercise OAuth mode, not just the default static api_key mode.
    A live end-to-end refresh still needs SUPABASE_URL/SUPABASE_KEY and a real refresh token server-side
    (GH#4600 follow-up) - this only confirms the harness plumbs the arguments through correctly."""
    import io
    import contextlib
    from datetime import datetime
    import teslemetry

    captured = {}
    original_run = teslemetry.TeslemetryAPI.run

    async def capturing_run(self, seconds=0, first=False):
        """Capture OAuth wiring instead of performing a real run."""
        captured["auth_method"] = self.auth_method
        captured["token_expires_at"] = self.token_expires_at
        captured["token_hash"] = self.token_hash
        captured["user_id"] = self.base.args.get("user_id")
        self.api_auth_failed = True
        return False

    teslemetry.TeslemetryAPI.run = capturing_run
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            run_async(
                teslemetry.test_teslemetry_api(
                    "oauth-access-token",
                    "site123",
                    auth_method="oauth",
                    token_expires_at="2026-08-17T03:02:31+00:00",
                    token_hash="abc123",
                    user_id="user-456",
                )
            )
    finally:
        teslemetry.TeslemetryAPI.run = original_run

    assert captured["auth_method"] == "oauth"
    assert captured["token_expires_at"] == datetime.fromisoformat("2026-08-17T03:02:31+00:00").timestamp()
    assert captured["token_hash"] == "abc123"
    assert captured["user_id"] == "user-456"


def test_teslemetry_api_sets_supabase_env_vars_for_oauth_refresh():
    """test_teslemetry_api must export SUPABASE_URL/SUPABASE_KEY into the environment when given
    (mirrors fox.py's test_fox_api), because OAuthMixin._do_refresh reads them via os.environ rather
    than through any argument the component itself accepts. Without this, supabase_url/supabase_key
    loaded from --apps (or passed directly) had no way to actually reach the refresh call - the exact
    gap that surfaced testing the CLI harness live against a real oauth apps.yaml (GH#4600 follow-up)."""
    import io
    import contextlib
    import os
    import teslemetry

    original_run = teslemetry.TeslemetryAPI.run
    captured = {}

    async def capturing_run(self, seconds=0, first=False):
        """Capture the environment instead of performing a real run."""
        captured["SUPABASE_URL"] = os.environ.get("SUPABASE_URL")
        captured["SUPABASE_KEY"] = os.environ.get("SUPABASE_KEY")
        self.api_auth_failed = True
        return False

    saved_url = os.environ.pop("SUPABASE_URL", None)
    saved_key = os.environ.pop("SUPABASE_KEY", None)
    teslemetry.TeslemetryAPI.run = capturing_run
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            run_async(
                teslemetry.test_teslemetry_api(
                    "oauth-access-token",
                    "site123",
                    auth_method="oauth",
                    supabase_url="https://example.supabase.co",
                    supabase_key="service-key",
                )
            )
    finally:
        teslemetry.TeslemetryAPI.run = original_run
        if saved_url is None:
            os.environ.pop("SUPABASE_URL", None)
        else:
            os.environ["SUPABASE_URL"] = saved_url
        if saved_key is None:
            os.environ.pop("SUPABASE_KEY", None)
        else:
            os.environ["SUPABASE_KEY"] = saved_key

    assert captured["SUPABASE_URL"] == "https://example.supabase.co"
    assert captured["SUPABASE_KEY"] == "service-key"


def test_teslemetry_load_args_from_apps_yaml_extracts_teslemetry_section():
    """load_teslemetry_args_from_apps_yaml pulls the teslemetry_* keys (plus the top-level user_id)
    out of a real Predbat apps.yaml's pred_bat: section, so the CLI harness can be pointed at a config
    file (--apps path) instead of pasting a long OAuth token on the command line (GH#4600 follow-up)."""
    import tempfile
    import os
    import teslemetry

    content = """
pred_bat:
  supabase_url: https://example.supabase.co
  supabase_key: the-supabase-service-key
  teslemetry_auth_method: oauth
  teslemetry_automatic: true
  teslemetry_base_url: https://fleet-api.prd.eu.vn.cloud.tesla.com
  teslemetry_key: the-access-token
  teslemetry_site_id: '1689257309996718'
  teslemetry_token_expires_at: '2026-08-17T03:02:31.016+00:00'
  teslemetry_token_hash: the-token-hash
  user_id: 80e510e4-8f58-4b66-b6ca-10f08ba16682
  some_other_unrelated_key: ignored
"""
    fd, path = tempfile.mkstemp(suffix=".yaml")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        result = teslemetry.load_teslemetry_args_from_apps_yaml(path)
    finally:
        os.remove(path)

    assert result == {
        "key": "the-access-token",
        "site_id": "1689257309996718",
        "base_url": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
        "auth_method": "oauth",
        "token_expires_at": "2026-08-17T03:02:31.016+00:00",
        "token_hash": "the-token-hash",
        "user_id": "80e510e4-8f58-4b66-b6ca-10f08ba16682",
        "supabase_url": "https://example.supabase.co",
        "supabase_key": "the-supabase-service-key",
    }


def test_teslemetry_load_args_from_apps_yaml_omits_missing_keys():
    """Absent teslemetry_* items (e.g. a static api_key setup with no oauth fields) must be omitted
    from the result entirely, not defaulted to None/empty - so main() falls through to its own
    argparse defaults / --key requirement rather than being overridden with a null."""
    import tempfile
    import os
    import teslemetry

    content = """
pred_bat:
  teslemetry_key: the-access-token
  teslemetry_site_id: '12345'
"""
    fd, path = tempfile.mkstemp(suffix=".yaml")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
        result = teslemetry.load_teslemetry_args_from_apps_yaml(path)
    finally:
        os.remove(path)

    assert result == {"key": "the-access-token", "site_id": "12345"}


def test_teslemetry_quantise_flat_single_tier():
    """A flat rate collapses to one tier priced in GBP whole pence, all 48 slots the same."""
    rates = {m: 28.0 for m in range(0, 2880)}  # 28p flat
    prices, today, tomorrow = TeslemetryAPI._quantise_side(rates, 28.0)
    assert prices == {"SUPER_OFF_PEAK": 0.28}
    assert today == ["SUPER_OFF_PEAK"] * 48
    assert tomorrow == ["SUPER_OFF_PEAK"] * 48


def test_teslemetry_quantise_two_distinct_exact():
    """Economy-7 (two distinct rates) uses two tiers, cheapest -> SUPER_OFF_PEAK, exact prices."""
    rates = {}
    for m in range(0, 2880):
        local = m % 1440
        rates[m] = 8.0 if (0 <= local < 300) else 30.0  # cheap 00:00-05:00, else dear
    prices, today, tomorrow = TeslemetryAPI._quantise_side(rates, 30.0)
    assert prices == {"SUPER_OFF_PEAK": 0.08, "OFF_PEAK": 0.30}
    assert today[0] == "SUPER_OFF_PEAK" and today[10] == "OFF_PEAK"  # slot 10 = 05:00


def test_teslemetry_quantise_agile_three_bands_clamped_rounded():
    """A series with >3 distinct prices drives the equal-width BANDING branch (not exact-mapping): the
    [min,max] range splits into 3 bands, each priced at its members' mean, with negatives clamped to 0.

    Six equally-sized price steps (8 of the 48 slots each), one negative, give six distinct post-round
    GBP values {0.00, 0.10, 0.20, 0.30, 0.40, 0.60} -> 6 > 3 -> the else branch runs. Range 0.00..0.60,
    width 0.20, so the bands and their exact means are:
      band 0 [0.00,0.20): {0.00, 0.10} -> mean 0.05  (0.00 is the clamped -5p, proving the clamp)
      band 1 [0.20,0.40): {0.20, 0.30} -> mean 0.25
      band 2 [0.40,0.60]: {0.40, 0.60} -> mean 0.50
    """
    steps_pence = [-5.0, 10.0, 20.0, 30.0, 40.0, 60.0]  # incl. a negative that must clamp to 0
    rates = {}
    for m in range(0, 2880):
        slot = (m % 1440) // 30  # 0..47
        rates[m] = steps_pence[slot // 8]  # 6 equal groups of 8 slots
    prices, today, tomorrow = TeslemetryAPI._quantise_side(rates, 20.0)
    # (a) exactly the 3 real tier names present
    assert set(prices) == {"SUPER_OFF_PEAK", "OFF_PEAK", "PARTIAL_PEAK"}
    # (b) lowest band price is the MEAN of its members mean(0.00, 0.10) = 0.05 (mean-of-bucket, not just membership)
    assert prices["SUPER_OFF_PEAK"] == 0.05
    assert prices["OFF_PEAK"] == 0.25  # mean(0.20, 0.30)
    assert prices["PARTIAL_PEAK"] == 0.50  # mean(0.40, 0.60)
    # (c) strictly increasing across the bands
    assert prices["SUPER_OFF_PEAK"] < prices["OFF_PEAK"] < prices["PARTIAL_PEAK"]
    # (d) every price is whole pence (2dp)
    assert all(p == round(p, 2) for p in prices.values())
    # (e) the negative-priced slot 0 clamped to 0 and landed in the lowest band
    assert today[0] == "SUPER_OFF_PEAK"
    # matched sets: every slot tier is priced, both days sized to 48 slots
    assert set(today) <= set(prices) and set(tomorrow) <= set(prices)
    assert len(today) == 48 and len(tomorrow) == 48


def test_teslemetry_local_weekday_follows_the_base_clock():
    """The tariff weekday comes from Predbat's clock, not the machine's.

    _local_today_weekday() falls back to the live wall clock when the base has no clock, which is
    what makes this worth pinning: it read base.now until Predbat's second, host-timezone clock was
    removed, and the fallback meant the rename showed up as a silently different weekday - ignoring
    clock_skew and any pinned clock - rather than an error. The pinned date below is a Thursday, so
    a fallback to the real clock fails this on six days out of seven.
    """
    from datetime import datetime

    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.base.now_utc = datetime(2026, 7, 23, 3, 30)  # a Thursday

    assert api._local_today_weekday() == 3, f"Expected Thursday (3), got {api._local_today_weekday()}"

    # No base at all: the live clock, rather than an exception.
    api.base = None
    assert api._local_today_weekday() == datetime.now().weekday()


def test_teslemetry_tesla_dow_matches_python_weekday():
    """Tesla's tariff_content_v2 fromDayOfWeek/toDayOfWeek use Monday=0..Sunday=6, the same convention
    as datetime.weekday() (GH#4610) - so _tesla_dow must be the identity function. The previous
    (Sunday=0) mapping shifted every boost band one day late: during the actual export window the
    Powerwall saw only the ordinary off-peak tariff and had no reason to export."""
    for python_weekday in range(7):
        assert TeslemetryAPI._tesla_dow(python_weekday) == python_weekday


def test_teslemetry_build_tariff_boost_resolves_at_the_real_tesla_day_index():
    """Resolver-style regression for GH#4610: independently resolve the built tariff's sell price at a
    moment inside the boost window using Tesla's real day convention (Monday=0, i.e. plain
    datetime.weekday(), never routed through _tesla_dow) and assert the boosted ON_PEAK price applies.
    This is the property that actually matters - a real Powerwall evaluating fromDayOfWeek against its
    own Monday=0 clock must land on the boosted band, not the ordinary off-peak one next to it. Before
    the fix this failed: the boost was carved onto (weekday+1)%7, one day away from where a real
    Powerwall would look for it, so the device saw only off-peak rates during the actual window."""
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)  # now = 2026-07-20 12:00, a Monday
    window = (17 * 60, 18 * 60)  # 17:00-18:00, still ahead of now (12:00) -> lands on today
    tariff = api.build_tariff(window, now_min=12 * 60)
    sell = tariff["sell_tariff"]["energy_charges"]["AllYear"]["rates"]
    periods = tariff["sell_tariff"]["seasons"]["AllYear"]["tou_periods"]

    real_dow = api.base.now_utc.weekday()  # Tesla's actual day index for "today" - independent of _tesla_dow
    minute = 17 * 60 + 30  # inside the window

    def resolve_tiers(dow, minute):
        """Mimic how a real Powerwall would resolve which tier(s) apply at (dow, minute).

        Collects every match rather than returning the first: a real device faced with overlapping
        periods would be ambiguous too, and returning only the first match here would let a future
        partitioning regression (overlapping tiers) pass silently depending on dict insertion order.
        """
        matches = []
        for tier, block in periods.items():
            for period in block["periods"]:
                if period["fromDayOfWeek"] <= dow <= period["toDayOfWeek"]:
                    start = period["fromHour"] * 60 + period["fromMinute"]
                    end = (period["toHour"] * 60 + period["toMinute"]) or 1440
                    if start <= minute < end:
                        matches.append(tier)
        return matches

    matches = resolve_tiers(real_dow, minute)
    assert matches == ["ON_PEAK"], 'a real Powerwall resolving fromDayOfWeek={} at minute={} would see tier(s)={}, expected exactly ["ON_PEAK"]'.format(real_dow, minute, matches)
    # Not just present - genuinely the boosted (highest) price, so this also validates magnitude,
    # not merely that day-indexing happened to land on a tier named ON_PEAK.
    other_prices = [price for tier, price in sell.items() if tier != "ON_PEAK"]
    assert sell["ON_PEAK"] > max(other_prices)


def test_teslemetry_boost_price_floor_wins_on_low_rates():
    """When 2x the highest real band is below the static EXPORT_SELL_RATE floor, the floor wins."""
    boost = TeslemetryAPI._boost_price({"SUPER_OFF_PEAK": 0.05, "OFF_PEAK": 0.10}, {"SUPER_OFF_PEAK": 0.08})
    assert boost == 0.50


def test_teslemetry_side_layout_partitions_every_day():
    """Every day-of-week's intervals tile [0,1440) with no gaps or overlaps."""
    today = ["SUPER_OFF_PEAK"] * 10 + ["OFF_PEAK"] * 38
    tomorrow = ["OFF_PEAK"] * 48
    layout = TeslemetryAPI._side_layout(today, tomorrow, today_dow=2)
    assert set(layout) == set(range(7))
    for _day, intervals in layout.items():
        covered = 0
        for frm, to, _tier in sorted(intervals):
            assert frm == covered  # no gap/overlap
            covered = to
        assert covered == 1440
    # today's shape only on dow 2; the rest carry tomorrow's flat shape
    assert layout[2][0] == (0, 300, "SUPER_OFF_PEAK")
    assert layout[3] == [(0, 1440, "OFF_PEAK")]


def test_teslemetry_render_side_matched_sets_and_day_end():
    """Rendered rates name exactly the tiers used in periods; day-end shows 00:00."""
    layout = {day: [(0, 1440, "OFF_PEAK")] for day in range(7)}
    charges, periods = TeslemetryAPI._render_side(layout, {"OFF_PEAK": 0.30, "SUPER_OFF_PEAK": 0.08})
    assert set(charges["AllYear"]["rates"]) == {"OFF_PEAK"}  # SUPER_OFF_PEAK unused -> dropped (matched sets)
    assert set(periods) == {"OFF_PEAK"}
    assert charges["ALL"] == {"rates": {"ALL": 0}}
    sample = periods["OFF_PEAK"]["periods"][0]
    assert (sample["fromHour"], sample["fromMinute"], sample["toHour"], sample["toMinute"]) == (0, 0, 0, 0)


def test_teslemetry_carve_interval_splits_and_partitions():
    """Carving a mid-day window splits the covering interval and still partitions the day."""
    day = [(0, 1440, "OFF_PEAK")]
    out = TeslemetryAPI._carve_interval(day, 1020, 1080, "ON_PEAK")  # 17:00-18:00
    assert out == [(0, 1020, "OFF_PEAK"), (1020, 1080, "ON_PEAK"), (1080, 1440, "OFF_PEAK")]


def test_teslemetry_boost_segments_today_vs_tomorrow():
    """A same-day window ending in the future is today; one already ended is tomorrow; wrap splits."""
    assert TeslemetryAPI._boost_segments((1020, 1080), now_min=600) == [(0, 1020, 1080)]  # 10:00, 17-18 upcoming -> today
    assert TeslemetryAPI._boost_segments((540, 660), now_min=600) == [(0, 540, 660)]  # in progress (09-11 @10:00) -> today
    assert TeslemetryAPI._boost_segments((300, 420), now_min=600) == [(1, 300, 420)]  # 05-07 ended by 10:00 -> tomorrow
    assert TeslemetryAPI._boost_segments((1380, 60), now_min=720) == [(0, 1380, 1440), (1, 0, 60)]  # 23-01 upcoming -> today+tomorrow
    assert TeslemetryAPI._boost_segments((1380, 60), now_min=30) == [(0, 0, 60)]  # 00:30 inside the 23-01 tail -> today head


def test_teslemetry_apply_boost_places_segments_on_offset_days():
    """Each (offset, from, to) segment carves BOOST_TIER onto (today_dow + offset) % 7, both sides."""
    buy = {d: [(0, 1440, "OFF_PEAK")] for d in range(7)}
    sell = {d: [(0, 1440, "SUPER_OFF_PEAK")] for d in range(7)}
    TeslemetryAPI._apply_boost(buy, sell, [(0, 1020, 1080)], today_dow=3)  # today = Tesla dow 3
    assert (1020, 1080, "ON_PEAK") in buy[3]
    assert (1020, 1080, "ON_PEAK") in sell[3]
    assert all(seg[2] != "ON_PEAK" for d in range(7) if d != 3 for seg in buy[d])


def test_teslemetry_apply_boost_wrap_segments_span_two_days():
    """A two-segment wrap carves the tail on today's DOW and the head on tomorrow's DOW."""
    buy = {d: [(0, 1440, "OFF_PEAK")] for d in range(7)}
    sell = {d: [(0, 1440, "OFF_PEAK")] for d in range(7)}
    TeslemetryAPI._apply_boost(buy, sell, [(0, 1380, 1440), (1, 0, 60)], today_dow=6)  # tomorrow = (6+1)%7 = 0
    assert (1380, 1440, "ON_PEAK") in buy[6]  # today
    assert (0, 60, "ON_PEAK") in buy[0]  # tomorrow
    assert (1380, 1440, "ON_PEAK") in sell[6]  # today, sell mirrors buy
    assert (0, 60, "ON_PEAK") in sell[0]  # tomorrow, sell mirrors buy
    assert all(seg[2] != "ON_PEAK" for seg in buy[1])  # an unrelated day untouched


def test_teslemetry_bearer_token_selects_by_auth_method():
    """_bearer_token returns the refreshable OAuth access token in oauth mode and the static key otherwise."""
    api = MockTeslemetryAPI()
    api.api_key = "STATIC"
    assert api._bearer_token() == "STATIC"  # default api_key mode
    api.auth_method = "oauth"
    api.access_token = "ACCESS"
    assert api._bearer_token() == "ACCESS"


def test_teslemetry_init_oauth_sets_state():
    """_init_oauth wires auth_method/access_token/provider for oauth and stays inert for api_key."""
    api = MockTeslemetryAPI()
    TeslemetryAPI._init_oauth(api, "oauth", "ACCESS", None, "tesla")
    assert api.auth_method == "oauth"
    assert api.access_token == "ACCESS"
    assert api.provider_name == "tesla"
    api2 = MockTeslemetryAPI()
    TeslemetryAPI._init_oauth(api2, None, "STATIC", None, "tesla")
    assert api2.auth_method == "api_key"
    assert api2.access_token is None


def test_teslemetry_request_skips_when_oauth_refresh_fails():
    """A failed pre-call OAuth refresh aborts the request before any HTTP and flags auth failure."""

    async def test():
        """Drive the real _request in oauth mode with a refresh that fails, asserting no HTTP is attempted."""
        api = _make_real_request_api()
        api.auth_method = "oauth"
        api.check_and_refresh_oauth_token = AsyncMock(return_value=False)
        mock_session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200))
        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session_class.return_value = mock_session
            result = await api._request("GET", "/api/1/products")
        assert result is None
        assert api.api_auth_failed is True
        api.check_and_refresh_oauth_token.assert_awaited_once()
        mock_session.request.assert_not_called()  # aborted before any HTTP was attempted

    run_async(test())


def test_teslemetry_request_401_refreshes_and_retries_once():
    """A 401 in oauth mode triggers exactly one refresh and retries with the new access token."""

    async def test():
        """Drive the real _request: first attempt 401, refresh swaps the token, the single retry succeeds with it."""
        api = _make_real_request_api()
        api.auth_method = "oauth"
        api.access_token = "OLD"
        api.check_and_refresh_oauth_token = AsyncMock(return_value=True)  # pre-call token still valid

        async def refresh_401():
            """Simulate a successful 401 refresh by swapping in a new access token."""
            api.access_token = "NEW"
            return True

        api.handle_oauth_401 = AsyncMock(side_effect=refresh_401)
        resp_401 = create_aiohttp_mock_response(status=401, json_data={})
        resp_200 = create_aiohttp_mock_response(status=200, json_data={"response": {"ok": True}})
        mock_session = create_aiohttp_mock_session(resp_200)
        mock_session.request = MagicMock(side_effect=[resp_401, resp_200])
        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session_class.return_value = mock_session
            result = await api._request("GET", "/api/1/products")
        assert result == {"response": {"ok": True}}
        api.handle_oauth_401.assert_awaited_once()
        bearers = [call.kwargs["headers"]["Authorization"] for call in mock_session.request.call_args_list]
        assert bearers == ["Bearer OLD", "Bearer NEW"]  # the retry used the refreshed token

    run_async(test())


def test_teslemetry_request_api_key_mode_does_not_refresh():
    """api_key mode never calls the OAuth refresh and sends the static token."""

    async def test():
        """Drive the real _request in api_key mode, asserting no refresh is attempted and the static bearer is sent."""
        api = _make_real_request_api()
        api.auth_method = "api_key"
        api.api_key = "STATIC"
        api.check_and_refresh_oauth_token = AsyncMock(return_value=True)
        resp_200 = create_aiohttp_mock_response(status=200, json_data={"response": {"ok": True}})
        mock_session = create_aiohttp_mock_session(resp_200)
        mock_session.request = MagicMock(side_effect=[resp_200])
        with patch("aiohttp.ClientSession") as mock_session_class:
            mock_session_class.return_value = mock_session
            result = await api._request("GET", "/api/1/products")
        assert result == {"response": {"ok": True}}
        api.check_and_refresh_oauth_token.assert_not_awaited()
        assert mock_session.request.call_args.kwargs["headers"]["Authorization"] == "Bearer STATIC"

    run_async(test())


# Discovery catalogue reporter

DISCOVERY_SITE_ID = "1689274400123"


def _discovery_tesla(site_info=None):
    """A Teslemetry component that has completed a first cycle against this site_info and LIVE_STATUS."""
    api = MockTeslemetryAPI()
    api.automatic = True
    api.site_id = DISCOVERY_SITE_ID
    api.mock_responses["/api/1/energy_sites/{}/site_info".format(DISCOVERY_SITE_ID)] = copy.deepcopy(site_info or SITE_INFO_AC_POWERWALL)
    api.mock_responses["/api/1/energy_sites/{}/live_status".format(DISCOVERY_SITE_ID)] = copy.deepcopy(LIVE_STATUS)
    api.filed_reports = []
    api.report_discovery = api.filed_reports.append
    assert run_async(api.run(0, True)) is True
    return api


def test_teslemetry_catalogue_none_before_site_info():
    """Nothing is reported until site_info has been read."""
    api = MockTeslemetryAPI()
    assert api.build_discovery() is None
    print("  ✓ Discovery reports nothing before site_info")


def test_teslemetry_record_ac_powerwall():
    """A Powerwall 2 is AC coupled: battery only, its Backup Gateway fronting the Powerwall, the site id an account id."""
    api = _discovery_tesla()
    report = api.build_discovery()
    record = report["inverters"][0]
    assert report["automatic"] is True
    assert record["device_id"] == "teslemetry:CN322313G3J054", record
    assert record["inverter_type"] == "TESLA"
    assert record["functions"] == ["battery"], record
    assert record["composition"] == "gateway" and record["serials"] == ["TG123022000237"], record
    assert record["hardware_ids"] == {"serial": "CN322313G3J054"}
    assert record["account_ids"] == {"energy_site_id": DISCOVERY_SITE_ID}
    assert record["info"] == {"vendor": "Tesla", "model": "Tesla Backup Gateway 2", "firmware": "26.18.3 184289b9"}, record["info"]
    assert record["capabilities"]["reserve_above_soc_charges_from_grid"] is True
    assert record["ratings"]["soc_max"] == 13.5 and record["ratings"]["inverter_limit"] == 5000, record["ratings"]
    assert "export_limit" not in record["ratings"], "the unlimited sentinel is not a rating"
    assert len(api.filed_reports) == 1
    print("  ✓ Discovery describes an AC-coupled Powerwall")


def test_teslemetry_record_pw3():
    """A Powerwall 3 is a hybrid: solar and battery, firmware from its gateway entry, its export limit a rating."""
    record = _discovery_tesla(SITE_INFO_PW3_EXPANSION).build_discovery()["inverters"][0]
    assert record["functions"] == ["solar", "battery"], record
    assert record["device_id"] == "teslemetry:TG000000000000"
    assert record["info"] == {"vendor": "Tesla", "model": "Powerwall 3", "firmware": "26.34.0 7d707328"}, record["info"]
    assert record["ratings"]["soc_max"] == 27.0 and record["ratings"]["inverter_limit"] == 11040, record["ratings"]
    assert "export_limit" in record["ratings"], record["ratings"]
    assert "00000000-0000-0000-0000-000000000001" not in str(record) and "1707000-30-L--TG000000000000" not in str(record), "device UUIDs and DINs are not reported"
    print("  ✓ Discovery describes a Powerwall 3")


def test_teslemetry_record_rebuilds_its_inverter_def_row():
    """The record alone rebuilds the TESLA row - no base, no exceptions."""
    for site_info in (SITE_INFO_AC_POWERWALL, SITE_INFO_PW3_EXPANSION):
        record = validated_inverters(_discovery_tesla(site_info).build_discovery())[0]
        assert_definition_complete(record, TeslemetryAPI.WRITE_AND_POLL_SLEEP)
    print("  ✓ Discovery record rebuilds the TESLA row")


def test_teslemetry_record_agrees_with_automatic_config():
    """The record binds exactly what the previous automatic configuration bound (_legacy_bindings()), for both Powerwall generations."""
    for site_info in (SITE_INFO_AC_POWERWALL, SITE_INFO_PW3_EXPANSION):
        api = _discovery_tesla(site_info)
        record = validated_inverters(api.build_discovery())[0]
        captured = api._legacy_bindings()
        assert_record_agrees(record, captured)
        assert_record_binds_nothing_extra(record, captured)
    print("  ✓ Discovery record agrees with the previous automatic configuration")


def test_teslemetry_conditional_ratings_follow_entity_presence():
    """A limit the previous configuration skipped because its entity is missing is missing from the record too."""
    api = _discovery_tesla()
    assert api.get_state_wrapper(api.entity("export_limit")) is None, "the AC fixture publishes no export limit"
    record = validated_inverters(api.build_discovery())[0]
    assert "export_limit" not in record["entities"]
    captured = api._legacy_bindings()
    assert "export_limit" not in captured
    assert_record_agrees(record, captured)
    assert_record_binds_nothing_extra(record, captured)
    print("  ✓ Discovery conditional bindings follow entity presence")


def test_teslemetry_round_trip_keeps_site_id_readable():
    """Through the real Coordinator: the energy site id stays readable, the full firmware string survives, the site name is never reported."""
    from coordinator import Coordinator
    from mock_base import MockBase

    report = _discovery_tesla().build_discovery()
    assert "Home" not in str(report) and "Europe/London" not in str(report), "site name and timezone are never reported"
    logs = []
    coordinator = Coordinator(MockBase())
    coordinator.log = logs.append
    coordinator.report("teslemetry", report)
    catalogue = str(coordinator.catalogue())
    assert DISCOVERY_SITE_ID in catalogue, "the energy site id is not secret, and stays readable"
    assert "CN322313G3J054" in catalogue
    assert "26.18.3 184289b9" in catalogue, "the firmware build hash is no longer mistaken for an identifier"
    assert not [line for line in logs if line.startswith("Warn")], logs
    print("  ✓ Discovery report round-trips with the site id readable")


# The live_status shape of GH#6381: a Powerwall 3 at nameplate output into the grid, no solar, a small house load.
UNPLANNED_EXPORT_LIVE = {"percentage_charged": 90.0, "battery_power": 8023, "solar_power": 0, "load_power": 351, "grid_power": -7672}


def _make_unplanned_export_api(device_mode="autonomous", device_tariff=None, windows=(None, None)):
    """Build an API whose last-sent tuple is the GH#6381 idle state (pv_only, self_consumption, reserve 15, a signal tariff pushed).

    The pushed signal tariff is built over windows (charge, export), flat by default. site_info reads back
    device_mode and device_tariff (the pushed tariff when None), so a test can make the device disagree with
    what was sent.
    """
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    api.tbc_control = True
    api.mock_responses["/api/1/energy_sites/123456/time_of_use_settings"] = {"response": {"code": 201}}
    pushed = api.build_signal_tariff(*windows)
    assert run_async(api.set_tariff(pushed))
    api._last_sent.update({"export_rule": "pv_only", "grid_charging": False, "backup_reserve": 15, "operation_mode": "self_consumption"})
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {
        "response": {
            "default_real_mode": device_mode,
            "backup_reserve_percent": 15,
            "components": {"customer_preferred_export_rule": "pv_only", "disallow_charge_from_grid_with_solar_installed": True, "net_meter_mode": "battery_ok"},
            "tariff_content_v2": copy.deepcopy(pushed) if device_tariff is None else device_tariff,
        }
    }
    api.requests_made.clear()
    return api, pushed


class _FakeMonitor:
    """Stand in for the control-failure monitor: the failure it reports for inverter 0, or None."""

    def __init__(self, mode=None):
        """Report a confirmed failure in mode, or none when mode is None."""
        self.mode = mode

    def failing_event(self, inverter_id, now):
        """The failing event for inverter 0, as ControlMonitor.failing_event returns it."""
        return {"inverter": inverter_id, "mode": self.mode} if self.mode is not None and inverter_id == 0 else None


def _poll(api, seconds, live, failing="Demand"):
    """Feed one live_status reading to check_unplanned_export at run() time `seconds`, the monitor reporting a failure in mode `failing` (None: none)."""
    api.last_live_status = dict(live)
    api.base.control_monitor = _FakeMonitor(failing)
    run_async(api.check_unplanned_export(seconds))


IDLE_LIVE = {"percentage_charged": 32.0, "battery_power": 244, "solar_power": 0, "load_power": 244, "grid_power": 0}


def test_teslemetry_battery_export_w_counts_only_battery_energy_beyond_solar_surplus():
    """battery_export_w is the battery's share of the export: pv_only may export surplus solar, which must not count."""
    assert TeslemetryAPI.battery_export_w(UNPLANNED_EXPORT_LIVE) == 7672
    # Solar export with the battery idle, and the battery covering the house while solar exports: neither is the battery's export.
    assert TeslemetryAPI.battery_export_w({"battery_power": 0, "solar_power": 4000, "load_power": 500, "grid_power": -3500}) == 0
    assert TeslemetryAPI.battery_export_w({"battery_power": 800, "solar_power": 3000, "load_power": 1300, "grid_power": -2500}) == 800
    assert TeslemetryAPI.battery_export_w({"battery_power": 800, "solar_power": 3000, "load_power": 1300, "grid_power": -1700}) == 0
    # Charging, importing, or an unreadable response is never an export.
    assert TeslemetryAPI.battery_export_w({"battery_power": -5000, "grid_power": 5400, "load_power": 400}) == 0
    assert TeslemetryAPI.battery_export_w({"battery_power": "unknown", "grid_power": None}) == 0
    assert TeslemetryAPI.battery_export_w(None) == 0


def test_teslemetry_unplanned_export_reads_the_device_back():
    """GH#6381: while the control-failure monitor has the Powerwall in a Demand failure, the device's own settings are read back.

    The device here reports autonomous where self_consumption was sent, so the read-back names the mode as
    differing. The episode is timed from the first poll the monitor reported it on, and its peak includes that
    poll. While it lasts the device is re-read only every UNPLANNED_EXPORT_RECHECK_SECONDS, and its end is logged
    with its length and peak. Nothing is POSTed at any point: the check is evidence only.
    """
    from teslemetry import UNPLANNED_EXPORT_END_SECONDS, UNPLANNED_EXPORT_RECHECK_SECONDS

    api, _ = _make_unplanned_export_api(device_mode="autonomous")
    _poll(api, 0, UNPLANNED_EXPORT_LIVE, failing=None)
    assert _site_info_reads(api) == 0 and not api.log_messages, "nothing happens until the monitor confirms a failure"
    _poll(api, 120, {**UNPLANNED_EXPORT_LIVE, "battery_power": 9000, "grid_power": -8649})
    warns = [msg for msg in api.log_messages if msg.startswith("Warn:")]
    assert any("sending 8649 W to the grid in Demand" in msg and "pv_only" in msg and "mode self_consumption, reserve 15%" in msg for msg in warns), warns
    assert _site_info_reads(api) == 1
    readback = [msg for msg in warns if "device reports" in msg]
    assert len(readback) == 1 and "differs in mode" in readback[0] and "matches the one last pushed" in readback[0], readback
    # Within the recheck interval nothing more is read; at it, the device is read again.
    for seconds in range(240, 120 + UNPLANNED_EXPORT_RECHECK_SECONDS, 120):
        _poll(api, seconds, UNPLANNED_EXPORT_LIVE)
    assert _site_info_reads(api) == 1
    _poll(api, 120 + UNPLANNED_EXPORT_RECHECK_SECONDS, UNPLANNED_EXPORT_LIVE)
    assert _site_info_reads(api) == 2
    assert any("still running after 30 minutes" in msg for msg in api.log_messages), api.log_messages
    # A gap shorter than UNPLANNED_EXPORT_END_SECONDS (the monitor's grace at a new slot) does not end the episode.
    _poll(api, 240 + UNPLANNED_EXPORT_RECHECK_SECONDS, IDLE_LIVE, failing=None)
    _poll(api, 360 + UNPLANNED_EXPORT_RECHECK_SECONDS, UNPLANNED_EXPORT_LIVE)
    assert not any("episode ended" in msg for msg in api.log_messages) and _site_info_reads(api) == 2
    # The monitor clears it for good: the episode ends once that has lasted UNPLANNED_EXPORT_END_SECONDS, timed to when
    # it cleared, with its peak, and the state resets.
    _poll(api, 480 + UNPLANNED_EXPORT_RECHECK_SECONDS, IDLE_LIVE, failing=None)
    _poll(api, 480 + UNPLANNED_EXPORT_RECHECK_SECONDS + UNPLANNED_EXPORT_END_SECONDS - 120, IDLE_LIVE, failing=None)
    assert not any("episode ended" in msg for msg in api.log_messages)
    _poll(api, 480 + UNPLANNED_EXPORT_RECHECK_SECONDS + UNPLANNED_EXPORT_END_SECONDS, IDLE_LIVE, failing=None)
    assert any("episode ended after 36 minutes (peak 8649 W)" in msg for msg in api.log_messages), api.log_messages
    assert api._unplanned_export_since is None and api._unplanned_export_checked is None and api._unplanned_export_peak_w == 0
    assert not any(method == "POST" for method, _, _ in api.requests_made), "the check must never write to the device"


def test_teslemetry_unplanned_export_follows_only_a_demand_failure():
    """Only a Demand failure is an unplanned export: another mode's failure, or no monitor at all, reads nothing back."""
    api, _ = _make_unplanned_export_api()
    for seconds in (0, 120, 240):
        _poll(api, seconds, UNPLANNED_EXPORT_LIVE, failing="Exporting")
    assert _site_info_reads(api) == 0 and not api.log_messages

    api, _ = _make_unplanned_export_api()
    api.last_live_status = dict(UNPLANNED_EXPORT_LIVE)
    api.base.control_monitor = None
    run_async(api.check_unplanned_export(0))
    assert _site_info_reads(api) == 0 and not api.log_messages


def test_teslemetry_unplanned_export_ends_on_a_planned_export_with_the_measured_power():
    """An episode the monitor stops reporting because Predbat starts an export reports the battery's measured export, not 0 W."""
    from teslemetry import UNPLANNED_EXPORT_END_SECONDS

    api, _ = _make_unplanned_export_api()
    _poll(api, 0, UNPLANNED_EXPORT_LIVE)
    assert _site_info_reads(api) == 1
    api._last_sent["export_rule"] = "battery_ok"
    _poll(api, 360, UNPLANNED_EXPORT_LIVE, failing=None)
    _poll(api, 360 + UNPLANNED_EXPORT_END_SECONDS, UNPLANNED_EXPORT_LIVE, failing=None)
    assert any("episode ended after 6 minutes" in msg and "now sending 7672 W" in msg and "export rule last sent battery_ok" in msg for msg in api.log_messages), api.log_messages


def test_teslemetry_unplanned_export_read_back_failure_is_contained():
    """A site_info read-back of an odd shape is logged as such, and an exception in it never escapes into run()."""
    api, _ = _make_unplanned_export_api()
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": []}
    assert not run_async(api.log_device_settings())
    assert any("had no settings to check" in msg for msg in api.log_messages)

    async def explode():
        """Stand in for a read-back that raises."""
        raise RuntimeError("boom")

    api.log_device_settings = explode
    _poll(api, 0, UNPLANNED_EXPORT_LIVE)
    assert any("could not log the device settings read back: boom" in msg for msg in api.log_messages), api.log_messages


def test_teslemetry_unplanned_export_compares_the_tariff_by_content():
    """The read-back tariff matches the pushed one when it prices the same periods the same way, and differs when it does not.

    Tesla may store a tariff in another order, with fields of its own, or with whole prices as integers, so such a copy
    must still match; a tariff with a sell price the pushed one does not have must be reported with both summaries.
    """
    api, pushed = _make_unplanned_export_api(device_mode="self_consumption", windows=((120, 300), (1020, 1140)))
    assert sum(len(tier["periods"]) for season in pushed["sell_tariff"]["seasons"].values() for tier in season["tou_periods"].values()) > 1
    reordered = copy.deepcopy(pushed)
    reordered["tesla_added"] = True
    for block in (reordered, reordered["sell_tariff"]):
        for season in block["seasons"].values():
            for tier in season["tou_periods"].values():
                tier["periods"].reverse()
        for season in block["energy_charges"].values():
            season["rates"] = {tier: int(value) if float(value).is_integer() else value for tier, value in season["rates"].items()}
    api.mock_responses["/api/1/energy_sites/123456/site_info"]["response"]["tariff_content_v2"] = reordered
    assert run_async(api.log_device_settings())
    assert any("no setting differs" in msg and "matches the one last pushed" in msg for msg in api.log_messages), api.log_messages

    stale = copy.deepcopy(pushed)
    stale["sell_tariff"]["energy_charges"]["AllYear"]["rates"] = {tier: 0.75 for tier in stale["sell_tariff"]["energy_charges"]["AllYear"]["rates"]}
    api.mock_responses["/api/1/energy_sites/123456/site_info"]["response"]["tariff_content_v2"] = stale
    api.log_messages.clear()
    assert run_async(api.log_device_settings())
    assert any("DIFFERS from the one last pushed" in msg and "device holds" in msg and "last pushed" in msg for msg in api.log_messages), api.log_messages

    api.mock_responses["/api/1/energy_sites/123456/site_info"] = None
    api.log_messages.clear()
    assert not run_async(api.log_device_settings())
    assert any("could not read site_info back" in msg for msg in api.log_messages)


def test_teslemetry_run_checks_for_unplanned_export_after_each_live_poll():
    """run() feeds each live poll to check_unplanned_export, so a Demand failure the monitor reports reaches a site_info read-back."""
    api = _make_forced_assert_api()
    run_async(api.run(seconds=0, first=True))
    assert api._last_sent.get("export_rule") == "pv_only", "the boot assert of the idle state sends pv_only"
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = {"response": dict(UNPLANNED_EXPORT_LIVE)}
    api.base.control_monitor = _FakeMonitor("Demand")
    api.requests_made.clear()
    run_async(api.run(seconds=120, first=False))
    assert _site_info_reads(api) == 1
    assert any("a Powerwall calibration cycle, a Tesla grid-services event, or the Powerwall not following its settings" in msg for msg in api.log_messages)


def test_teslemetry_request_logs_the_command_body():
    """GH#6381: a command's body is logged with its response, so a log shows what the device was told; a pushed tariff as its summary."""
    assert TeslemetryAPI._body_for_log(None) == ""
    assert TeslemetryAPI._body_for_log({"default_real_mode": "self_consumption"}) == ' body: {"default_real_mode": "self_consumption"}'
    api = MockTeslemetryAPI()
    api.base = _rate_base(import_p=28.0, export_p=15.0)
    tariff = api.build_signal_tariff(None, None)
    logged = TeslemetryAPI._body_for_log({"tou_settings": {"optimization_strategy": "economics", "tariff_content_v2": tariff}})
    summary = TeslemetryAPI.tariff_summary(tariff)
    assert summary["buy"] and summary["sell"], summary
    assert '"optimization_strategy": "economics"' in logged and summary["sell"][0] in logged and "sell_tariff" not in logged, logged

    async def test():
        """Drive the real _request with a POST body against a mocked 200 response."""
        api = _make_real_request_api()
        mock_response = create_aiohttp_mock_response(status=200, json_data={"response": {}})
        mock_session = create_aiohttp_mock_session(mock_response)
        mock_session.request = mock_session.get
        with patch("aiohttp.ClientSession") as mock_session_class:
            with patch("teslemetry.asyncio.sleep", new_callable=AsyncMock):
                mock_session_class.return_value = mock_session
                await api._request("POST", "/api/1/energy_sites/123456/backup", json_body={"backup_reserve_percent": 100})
        assert any('backup body: {"backup_reserve_percent": 100} status 200' in msg for msg in api.log_messages), api.log_messages

    run_async(test())


TESLA_LIMIT_ARGS = ("battery_rate_max", "inverter_limit", "inverter_limit_charge", "export_limit")


def _teslemetry_read(site_info=None):
    """A MockTeslemetryAPI with automatic on that has read site_info, as run() leaves it before the auto-config gate."""
    api = MockTeslemetryAPI()
    api.automatic = True
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = copy.deepcopy(site_info or SITE_INFO_PW3_SUPPLY_METER)
    assert run_async(api.fetch_site_info()) is True
    api.site_info_done = True
    return api


def _apply_legacy(api):
    """Write api._legacy_bindings() as the previous automatic_config() did: set_arg_auto, overwrite=False where it used that; return the bindings."""
    from teslemetry import TESLEMETRY_KEEP_USER_SETTINGS

    bindings = api._legacy_bindings()
    for setting, value in bindings.items():
        api.set_arg_auto(setting, value, overwrite=setting not in TESLEMETRY_KEEP_USER_SETTINGS + ("inverter_limit_charge",))
    return bindings


def _tesla_recording_opt_in(api, answer=True):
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


def _teslemetry_site(apps_yaml=None, site_info=None, automatic=True):
    """A Teslemetry component on a MockBase with a real Coordinator (CoordinatorHarness), opted in as run() would: (base, api, harness).

    apps_yaml is the snapshot and the starting args. The component's own lines are in api.log_messages, the
    coordinator's in harness.log_lines - _tesla_site_lines() joins them.
    """
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    api = _teslemetry_read(site_info)
    api.automatic = automatic
    api.base = base
    api.component_name = "teslemetry"
    harness.register("teslemetry", api)
    if automatic:
        assert run_async(api.automatic_config()) is True
    return base, api, harness


def _tesla_site_lines(api, harness):
    """Every line the site logged: the coordinator's and the component's."""
    return list(harness.log_lines) + list(api.log_messages)


def _assert_tesla_matches_legacy(base, api, offset=0, skip=()):
    """Every key the previous automatic configuration bound has the same value in args, Teslemetry's slot at offset (skip: settings the user's value replaced)."""
    from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, slot_value
    from tests.test_discovery_automatic import _summed_ids

    legacy = api._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    for setting, value in legacy.items():
        if setting in skip:
            continue
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert _summed_ids(live) == _summed_ids(value), (setting, live, value)
        elif setting == "num_inverters":
            assert live == value + offset, (setting, live, value)
        elif setting == "inverter_type":
            assert list(live)[offset:] == value, (setting, live, value)
        elif setting in INVERT_SETTINGS:
            assert (str(value[0]).lower() == "true") == (str(slot_value(live, offset)).lower() == "true"), (setting, live, value)
        else:
            assert slot_value(live, offset) == value[0], (setting, live, value)


def test_teslemetry_legacy_bindings():
    """_legacy_bindings() is the previous automatic configuration, pure; the four limits only where their sensor is published."""
    api = _teslemetry_read()
    legacy = api._legacy_bindings()
    assert legacy["inverter_type"] == ["TESLA"] and legacy["num_inverters"] == 1, legacy
    assert legacy["grid_power_invert"] == [True] and legacy["battery_power_invert"] == [False], legacy
    assert legacy["battery_min_soc"] == [0], legacy["battery_min_soc"]
    assert legacy["battery_export_permitted"] == ["binary_sensor.predbat_teslemetry_battery_export_permitted"], legacy["battery_export_permitted"]
    assert legacy["soc_max"] == ["sensor.predbat_teslemetry_soc_max"], legacy["soc_max"]
    for arg in TESLA_LIMIT_ARGS:
        assert legacy[arg] == ["sensor.predbat_teslemetry_{}".format(arg)], (arg, legacy.get(arg))
    assert api.args_set == {}, "pure: nothing written"
    for arg in TESLA_LIMIT_ARGS:
        api.entity_states.pop(api.entity(arg), None)
    assert not set(TESLA_LIMIT_ARGS) & set(api._legacy_bindings()), api._legacy_bindings()
    assert MockTeslemetryAPI()._legacy_bindings() == {}, "nothing before site_info is read"
    print("  ✓ legacy bindings")


def test_teslemetry_legacy_bindings_write_no_none():
    """Drift guard: the previous configuration never wrote None, so Teslemetry needs no reset_settings."""
    for site_info in (SITE_INFO_PW3_SUPPLY_METER, SITE_INFO_AC_POWERWALL, SITE_INFO_FULL):
        legacy = _teslemetry_read(site_info)._legacy_bindings()
        assert legacy
        for setting, value in legacy.items():
            assert value is not None and None not in (value if isinstance(value, list) else [value]), (setting, value)
    print("  ✓ legacy bindings write no None")


def test_teslemetry_automatic_config_opts_in():
    """automatic_config() opts in keeping the user's values where the previous configuration did, files the report, writes nothing."""
    from teslemetry import TESLEMETRY_KEEP_USER_SETTINGS

    assert TESLEMETRY_KEEP_USER_SETTINGS == ("soc_max", "battery_rate_max", "inverter_limit", "export_limit", "battery_min_soc")
    api = _teslemetry_read()
    opt_ins, refreshes, writes = _tesla_recording_opt_in(api)
    assert run_async(api.automatic_config()) is True
    assert opt_ins == [{"keep_user_settings": TESLEMETRY_KEEP_USER_SETTINGS, "match_own_entities": True}], opt_ins
    assert refreshes == [1], refreshes
    assert writes == [], writes
    print("  ✓ opts in and writes nothing itself")


def test_teslemetry_no_coordinator_warns_once():
    """With no coordinator automatic_config() returns False and warns once, however often it is asked."""
    api = _teslemetry_read()
    _tesla_recording_opt_in(api, answer=False)
    assert run_async(api.automatic_config()) is False
    assert run_async(api.automatic_config()) is False
    warned = [line for line in api.log_messages if line == "Warn: Teslemetry: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"]
    assert len(warned) == 1, api.log_messages
    # A bare test base with no components at all is the same: no coordinator
    bare = _teslemetry_read()
    assert run_async(bare.automatic_config()) is False
    print("  ✓ no coordinator: one Warn")


def _teslemetry_run_api():
    """A MockTeslemetryAPI with every response run() polls, automatic on and control entities registered."""
    api = MockTeslemetryAPI()
    api.register_control_entities()
    command_ok_responses(api)
    api.mock_responses["/api/1/energy_sites/123456/live_status"] = LIVE_STATUS
    api.mock_responses["/api/1/energy_sites/123456/calendar_history?kind=energy&period=day"] = ENERGY_HISTORY
    api.mock_responses["/api/1/energy_sites/123456/tariff_rate"] = TARIFF_RATE_NORMAL
    api.automatic = True
    return api


def test_teslemetry_run_asks_until_opted_in():
    """run() asks only once soc_max is published, then every cycle until automatic_config() answers True, and never after."""
    api = _teslemetry_run_api()
    # No nameplate_energy and no total_pack_energy: soc_max is not published, so the gate stays shut
    api.mock_responses["/api/1/energy_sites/123456/site_info"] = {"response": {"nameplate_power": 11500, "default_real_mode": "self_consumption", "backup_reserve_percent": 20, "tariff_content_v2": {"code": "PREDBAT-NORMAL"}}}
    answers = [False, True]
    calls = []

    async def fake_automatic_config():
        """Record the call and answer False, then True."""
        calls.append(1)
        return answers.pop(0) if answers else True

    api.automatic_config = fake_automatic_config
    assert run_async(api.run(seconds=0, first=True)) is True
    assert calls == [], "not asked before soc_max is published"
    api.entity_states[api.entity("soc_max")] = 13.5
    for seconds in (60, 120, 180):
        assert run_async(api.run(seconds=seconds, first=False)) is True
    assert len(calls) == 2, calls
    assert api.automatic_done is True
    print("  ✓ run() asks until opted in")


def test_teslemetry_automatic_off_writes_nothing():
    """With automatic off nothing opts in and nothing is written, but the report is still filed."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, harness = _teslemetry_site(apps_yaml=apps_yaml, automatic=False)
    assert run_async(api.automatic_config()) is False
    api.refresh_discovery()
    assert base.args["inverter_type"] == ["GE"] and base.args["num_inverters"] == 1, base.args
    assert "soc_percent" not in base.args, base.args
    assert "123456" in str(harness.coordinator.catalogue()), "the report is filed: the energy site id is in the catalogue"
    print("  ✓ automatic off writes nothing")


def test_accept_teslemetry_site():
    """Through the real Coordinator: args equal the previous configuration and the checker is quiet."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, harness = _teslemetry_site()
    lines = _tesla_site_lines(api, harness)
    _assert_tesla_matches_legacy(base, api)
    assert base.args["grid_power_invert"][0] in (True, "True", "true"), base.args.get("grid_power_invert")
    assert not _checker_warnings(lines, "Teslemetry"), _checker_warnings(lines, "Teslemetry")
    assert "Teslemetry: discovery configuration matches the previous automatic configuration" in lines, lines
    print("  ✓ accept a Teslemetry site")


def test_accept_teslemetry_apps_yaml_holds_old_config():
    """An apps.yaml holding the previous configuration names no serial, but binds Teslemetry's own predbat_teslemetry_* entities: taken over (match_own_entities), so the Powerwall is one slot, not two."""
    old = _teslemetry_read()._legacy_bindings()
    base, api, harness = _teslemetry_site(apps_yaml=old)
    lines = _tesla_site_lines(api, harness)
    assert base.args["inverter_type"] == ["TESLA"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    takeover = [line for line in lines if "Inverter slot 0: teslemetry inverter with entity number.predbat_teslemetry_schedule_charge_soc is also configured manually" in line and "discovery is taking over this slot" in line]
    assert takeover, lines
    hand = [line for line in lines if line.startswith("Warn: Teslemetry: inverter slot 0 is configured by hand as TESLA")]
    assert not hand, hand
    _assert_tesla_matches_legacy(base, api)
    print("  ✓ accept an apps.yaml holding the old configuration: taken over, one slot")


def test_accept_teslemetry_user_values_win():
    """soc_max, export_limit and battery_min_soc from apps.yaml are kept, each with one Info line and no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"soc_max": [13.5], "export_limit": [5000], "battery_min_soc": [10]}
    base, api, harness = _teslemetry_site(apps_yaml=apps_yaml)
    lines = _tesla_site_lines(api, harness)
    for setting, value in apps_yaml.items():
        assert base.args[setting][0] == value[0], (setting, base.args.get(setting))
        info = [line for line in lines if line.startswith("Info: Teslemetry: {}[0] keeps your apps.yaml value".format(setting))]
        assert len(info) == 1, (setting, lines)
    _assert_tesla_matches_legacy(base, api, skip=tuple(apps_yaml))
    assert not _checker_warnings(lines, "Teslemetry"), _checker_warnings(lines, "Teslemetry")
    print("  ✓ accept user values winning")


def test_accept_teslemetry_user_export_permitted_wins():
    """A battery_export_permitted in apps.yaml is now used instead of the Powerwall's: one Info line, no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, harness = _teslemetry_site(apps_yaml={"battery_export_permitted": [False]})
    lines = _tesla_site_lines(api, harness)
    assert base.args["battery_export_permitted"][0] is False, base.args.get("battery_export_permitted")
    info = [line for line in lines if line.startswith("Info: Teslemetry: battery_export_permitted[0] keeps your apps.yaml value")]
    assert len(info) == 1, lines
    assert not _checker_warnings(lines, "Teslemetry"), _checker_warnings(lines, "Teslemetry")
    print("  ✓ accept a user battery_export_permitted")


def test_accept_teslemetry_manual_slot_kept():
    """A hand-written GivTCP slot stays slot 0 and Teslemetry takes slot 1, with no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, harness = _teslemetry_site(apps_yaml=apps_yaml)
    lines = _tesla_site_lines(api, harness)
    assert base.args["inverter_type"] == ["GE", "TESLA"] and base.args["num_inverters"] == 2, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert base.args["charge_rate"][0] == "number.givtcp_charge_rate", base.args.get("charge_rate")
    _assert_tesla_matches_legacy(base, api, offset=1)
    assert not _checker_warnings(lines, "Teslemetry"), _checker_warnings(lines, "Teslemetry")
    assert not [line for line in lines if "configured by hand" in line], lines
    print("  ✓ accept a manual slot kept")


def test_accept_teslemetry_leftover_tesla_slot_warns():
    """A TESLA slot left over from a template (HA Tesla integration entities, a service per command) is kept, with one Warn naming it."""
    apps_yaml = {
        "num_inverters": 1,
        "inverter_type": ["TESLA"],
        "soc_percent": ["sensor.my_home_charge"],
        "charge_start_service": "switch.turn_on",
    }
    base, api, harness = _teslemetry_site(apps_yaml=apps_yaml)
    lines = _tesla_site_lines(api, harness)
    assert base.args["num_inverters"] == 2, base.args.get("num_inverters")
    hand = [line for line in lines if line.startswith("Warn: Teslemetry: inverter slot 0 is configured by hand as TESLA")]
    assert len(hand) == 1, lines
    assert "almost certainly the same Powerwall" in hand[0] and "remove that slot from apps.yaml" in hand[0], hand[0]
    print("  ✓ accept a leftover TESLA slot: one Warn")


def test_accept_teslemetry_scalar_tuning_is_slot_zero_only():
    """Behind a hand-written slot 0, a single apps.yaml inverter_limit_charge is that slot's only (the coordinator's rule for reported tuning): the checker warns at the Powerwall's slot rather than claiming it was kept."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"], "inverter_limit_charge": 4000}
    base, api, harness = _teslemetry_site(apps_yaml=apps_yaml)
    lines = _tesla_site_lines(api, harness)
    assert base.args["inverter_limit_charge"] == [4000, api.entity("inverter_limit_charge")], base.args.get("inverter_limit_charge")
    assert not [line for line in lines if line.startswith("Info: Teslemetry: inverter_limit_charge[1] keeps your apps.yaml value")], lines
    assert len([line for line in lines if line.startswith("Warn: Teslemetry: discovery set inverter_limit_charge[1]")]) == 1, lines
    print("  ✓ accept a single tuning value as slot 0's only")


def test_accept_teslemetry_limit_published_later():
    """A limit published after the opt-in is bound on the next report, which the previous one-shot configuration never did."""
    site_info = copy.deepcopy(SITE_INFO_PW3_SUPPLY_METER)
    base, api, harness = _teslemetry_site(site_info=site_info)
    export_entity = api.entity("export_limit")
    assert base.args["export_limit"] == [export_entity], base.args.get("export_limit")
    # Opt in without the export limit published, then publish it and file the next report
    base, api, harness = _teslemetry_site(site_info=site_info, automatic=False)
    published = api.entity_states.pop(export_entity)
    api.automatic = True
    assert run_async(api.automatic_config()) is True
    assert "export_limit" not in base.args, base.args.get("export_limit")
    api.entity_states[export_entity] = published
    api.refresh_discovery()
    assert base.args["export_limit"] == [export_entity], base.args.get("export_limit")
    print("  ✓ accept a limit published later")


def test_teslemetry_checker_warns_on_difference():
    """A setting changed after configuring is one Warn naming it at the slot."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, harness = _teslemetry_site()
    base.args["reserve"][0] = "number.someone_else"
    warnings = api.check_automatic_config([])
    assert len(warnings) == 1 and "reserve[0]" in warnings[0], warnings
    assert len(_checker_warnings(api.log_messages, "Teslemetry")) == 1, api.log_messages
    print("  ✓ checker warns on a difference")


def test_teslemetry_checker_never_raises():
    """A checker failure is one Info line and no warnings."""
    base, api, harness = _teslemetry_site()

    def broken():
        """Fail as a bug in the legacy bindings would."""
        raise ValueError("boom")

    api._legacy_bindings = broken
    assert api.check_automatic_config([]) == []
    assert api.check_automatic_config([]) == []
    info = [line for line in api.log_messages if line.startswith("Info: Teslemetry: could not compare")]
    assert len(info) == 1, api.log_messages
    print("  ✓ checker never raises")


def test_teslemetry(my_predbat=None):
    """Run all Teslemetry component tests (registry entry point).

    Args:
        my_predbat: The shared Predbat fixture from unit_test.py, used by the registry resolution test; None when run standalone, which skips that test.
    """
    test_teslemetry_entity_names()
    test_teslemetry_live_status_publishes_sensors()
    test_teslemetry_site_info_publishes_soc_max()
    test_teslemetry_site_info_seeds_control_entity_states()
    test_teslemetry_energy_today_publishes_kwh()
    test_teslemetry_request_auth_failure()
    test_teslemetry_request_rate_limit_retry()
    test_teslemetry_request_success_clears_auth_flag()
    test_teslemetry_run_unconfigured_returns_false()
    test_teslemetry_run_first_success_returns_true()
    test_teslemetry_run_auth_failed_only_probes_live_status()
    test_teslemetry_run_boots_without_reconcile()
    test_teslemetry_boot_resumes_from_persisted_schedule()
    test_teslemetry_run_exports_with_aligned_tariff_boost()
    test_teslemetry_select_operation_mode()
    test_teslemetry_select_failure_keeps_state()
    test_teslemetry_command_success_on_low_response_code()
    test_teslemetry_command_failure_on_application_error_key()
    test_teslemetry_command_failure_on_high_response_code()
    test_teslemetry_command_none_response_is_failure()
    test_teslemetry_number_backup_reserve()
    test_teslemetry_switch_grid_charging()
    test_teslemetry_select_export_rule()
    test_teslemetry_site_info_latch()
    test_teslemetry_build_tariff_single_code_real_bands()
    test_teslemetry_build_tariff_boost_is_strict_max_on_today_dow()
    test_teslemetry_build_tariff_fallback_flat_when_no_rates()
    test_teslemetry_build_tariff_boost_clamps_above_high_rates()
    test_teslemetry_build_tariff_periods_partition_each_day()
    test_teslemetry_build_tariff_export_window_ending_at_midnight_spares_tomorrow()
    test_teslemetry_build_tariff_consolidates_replicated_days()
    test_teslemetry_saving_session_spike_keeps_daily_shape()
    test_teslemetry_quantise_in_range_excluded_price_no_keyerror()
    test_teslemetry_signal_tariff_mirrors_every_day()
    test_teslemetry_signal_tariff_fixed_band_prices()
    test_teslemetry_signal_tariff_midnight_wrap_is_two_intervals()
    test_teslemetry_signal_tariff_charge_window_ending_at_midnight_is_one_interval()
    test_teslemetry_signal_tariff_export_window_ending_at_midnight_is_one_interval()
    test_teslemetry_signal_tariff_is_independent_of_the_clock_and_rates()
    test_teslemetry_signal_tariff_without_windows_is_flat_base()
    test_teslemetry_charge_window_accessor()
    test_teslemetry_tbc_charging_below_target_enables_grid_at_the_real_reserve()
    test_teslemetry_tbc_at_target_holds_on_the_target_with_no_grid()
    test_teslemetry_tbc_at_target_in_the_band_holds_at_80()
    test_teslemetry_tbc_hold_deadband_survives_a_one_percent_sag()
    test_teslemetry_tbc_export_uses_the_real_reserve_not_the_export_target()
    test_teslemetry_tbc_export_stops_at_the_target()
    test_teslemetry_tbc_demand_is_self_consumption_when_the_tariff_is_flat()
    test_teslemetry_tbc_demand_is_autonomous_once_a_charge_window_is_committed()
    test_teslemetry_tbc_demand_is_self_consumption_until_the_export_window_starts()
    test_teslemetry_tbc_export_tail_after_a_rounded_end_is_idle()
    test_teslemetry_tbc_midnight_recommit_minute_stays_autonomous()
    test_teslemetry_tbc_mode_matches_the_pushed_tariff()
    test_teslemetry_tbc_charge_wins_over_an_overlapping_export()
    test_teslemetry_tbc_reserve_hold_in_the_band_holds_at_80_with_grid_off()
    test_teslemetry_tbc_reserve_hold_tops_up_once_soc_falls_3_below_the_hold()
    test_teslemetry_tbc_reserve_hold_top_up_stops_at_the_hold_level()
    test_teslemetry_tbc_reserve_hold_level_survives_the_request_drifting_down()
    test_teslemetry_tbc_reserve_hold_level_resets_once_the_request_leaves_the_band()
    test_teslemetry_tbc_reserve_hold_near_full_uses_100_with_grid_on()
    test_teslemetry_tbc_reserve_band_warning_logs_once()
    test_teslemetry_tbc_reserve_of_exactly_100_is_not_reported_as_the_rejected_band()
    test_teslemetry_tbc_reserve_hold_in_a_charge_window_charges_with_grid_on()
    test_teslemetry_tbc_reserve_band_warning_says_which_way()
    test_teslemetry_real_rate_reserve_hold_in_the_band_uses_the_same_rule()
    test_teslemetry_real_rate_charge_target_in_the_band_is_not_rounded_down()
    test_teslemetry_tbc_hold_level_resets_when_the_kind_of_hold_changes()
    test_teslemetry_tbc_hold_level_resets_when_the_charge_target_changes()
    test_teslemetry_tbc_hold_survives_a_restart_mid_drift()
    test_teslemetry_tbc_hold_survives_a_restart_mid_top_up()
    test_teslemetry_tbc_hold_state_older_than_30_minutes_is_ignored()
    test_teslemetry_tbc_hold_state_from_another_kind_of_hold_is_not_used()
    test_teslemetry_tbc_hold_state_is_saved_on_change_and_refreshed_while_held()
    test_teslemetry_tbc_hold_state_is_cleared_when_the_hold_ends()
    test_teslemetry_tbc_hold_restarts_when_the_control_state_changes()
    test_teslemetry_tbc_hold_restarts_after_an_export()
    test_teslemetry_real_rate_charge_window_ends_the_hold()
    test_teslemetry_real_rate_export_window_ends_the_hold()
    test_teslemetry_real_rate_charge_window_clears_the_saved_hold()
    test_teslemetry_tbc_never_writes_a_reserve_in_the_invalid_band()
    test_teslemetry_day_runs_groups_replicated_days()
    test_teslemetry_day_runs_all_identical_single_run()
    test_teslemetry_set_tariff_posts_tou_settings()
    test_teslemetry_set_tariff_asserts_optimization_strategy_economics()
    test_teslemetry_sync_tariff_dedupes_unchanged()
    test_teslemetry_sync_tariff_pushes_on_window_change()
    test_teslemetry_tbc_control_off_uses_the_real_rate_tariff()
    test_teslemetry_tbc_control_on_pushes_the_signal_tariff()
    test_teslemetry_export_band_rolls_30_minutes_ahead()
    test_teslemetry_export_band_short_window_is_whole_window()
    test_teslemetry_export_band_wraps_midnight()
    test_teslemetry_export_band_keeps_the_minutes_before_midnight()
    test_teslemetry_export_band_snaps_skewed_edges()
    test_teslemetry_export_band_follows_an_extended_window()
    test_teslemetry_tbc_export_band_pushes_once_per_step()
    test_teslemetry_tbc_holds_back_the_export_band_until_the_start()
    test_teslemetry_real_rate_tariff_keeps_the_whole_export_window()
    test_teslemetry_initialize_sets_tbc_control_from_component_arg()
    test_teslemetry_tbc_control_defaults_on_via_the_registry()
    test_teslemetry_tbc_control_fallback_matches_the_documented_default()
    test_teslemetry_sync_tariff_read_only_no_push()
    test_teslemetry_site_info_latches_without_nameplate_soc_max_from_live_status()
    test_teslemetry_run_site_info_latches_on_any_response()
    test_teslemetry_energy_today_requests_kind_and_period()
    test_teslemetry_select_event_preserves_control_attributes()
    test_teslemetry_number_event_guards_null_value()
    test_teslemetry_dedupe_operation_mode_skips_repeat_post()
    test_teslemetry_dedupe_operation_mode_resends_on_change()
    test_teslemetry_dedupe_failed_post_not_cached_so_retries()
    test_teslemetry_forced_assert_resends_unchanged_tuple_after_interval()
    test_teslemetry_forced_assert_failure_retries_next_cycle()
    test_teslemetry_forced_assert_resends_an_unchanged_tariff()
    test_teslemetry_forced_assert_tariff_failure_retries_next_cycle()
    test_teslemetry_charge_stall_resends_after_stall_interval()
    test_teslemetry_charge_stall_retries_while_still_idle()
    test_teslemetry_charge_stall_not_raised_while_charging()
    test_teslemetry_charge_stall_resets_when_charging_starts()
    test_teslemetry_charge_stall_only_inside_a_wanted_charge()
    test_teslemetry_charge_stall_failed_write_retries_alone()
    test_teslemetry_charge_stall_failed_tariff_does_not_resend_the_tuple()
    test_teslemetry_charge_stall_forced_assert_counts_as_a_resend()
    test_teslemetry_dedupe_tariff_identical_body_skips_repeat_post()
    test_teslemetry_dedupe_tariff_resends_when_rates_change()
    test_teslemetry_drift_correction_refreshes_cache_and_reasserts()
    test_teslemetry_drift_correction_no_spurious_resend_when_matching()
    test_teslemetry_dedupe_tariff_resends_on_window_advance()
    test_teslemetry_backup_reserve_drift_correction_refreshes_cache_and_reasserts()
    test_teslemetry_backup_reserve_drift_correction_no_spurious_resend_when_matching()
    test_teslemetry_inverter_def_tesla()
    test_teslemetry_component_registry_config()
    test_teslemetry_site_info_publishes_rate_and_limit()
    test_teslemetry_site_info_inverter_limit_from_nameplate_not_supply_meter()
    test_teslemetry_site_info_publishes_export_limit()
    test_teslemetry_site_info_export_limit_skipped_when_unlimited_or_absent()
    test_teslemetry_site_info_export_limit_zero_means_no_export()
    test_teslemetry_site_info_charge_limit_per_unit_capped_at_nameplate()
    test_teslemetry_soc_max_from_gateway_energy()
    test_teslemetry_automatic_config_wires_limits_without_overriding_apps_yaml()
    test_teslemetry_automatic_config_binds_zero_battery_min_soc()
    test_teslemetry_live_status_tracks_last_soc()
    test_teslemetry_time_to_minutes()
    test_teslemetry_in_window()
    test_teslemetry_evaluate_schedule_states()
    test_teslemetry_evaluate_schedule_charge_precedence()
    test_teslemetry_schedule_entities_published()
    test_teslemetry_schedule_edits_stage_without_device_writes()
    test_teslemetry_schedule_write_button_commits()
    test_teslemetry_schedule_invalid_values_rejected()
    test_teslemetry_schedule_reserve_applies_immediately()
    test_teslemetry_schedule_persistence_roundtrip()
    test_teslemetry_schedule_load_without_storage_is_safe()
    test_teslemetry_assert_device_state_posts_commands()
    test_teslemetry_set_grid_import_export_single_post_and_coherent()
    test_teslemetry_assert_device_state_dedupes_repeat()
    test_teslemetry_apply_schedule_asserts_once_settled()
    test_teslemetry_run_asserts_schedule_each_cycle()
    test_teslemetry_run_skips_assert_when_read_only()
    test_teslemetry_run_skips_assert_without_soc()
    test_teslemetry_automatic_config_sets_args()
    test_teslemetry_record_hybrid_off_for_an_ac_powerwall()
    test_teslemetry_record_hybrid_on_for_powerwall_3()
    test_teslemetry_record_hybrid_needs_a_powerwall_3_gateway()
    test_teslemetry_record_hybrid_off_when_the_model_is_unknown()
    test_teslemetry_hybrid_reason_logged_once()
    test_teslemetry_hybrid_override_from_apps_yaml()
    test_teslemetry_initialize_sets_hybrid_override()
    test_teslemetry_hybrid_registered_as_an_optional_apps_yaml_key()
    test_teslemetry_battery_export_permitted_from_net_meter_mode()
    test_teslemetry_battery_export_override_from_apps_yaml()
    test_teslemetry_battery_export_rechecked_until_permitted()
    test_teslemetry_battery_export_override_survives_the_site_info_recheck()
    test_teslemetry_recheck_resends_a_reserve_changed_outside_predbat()
    test_teslemetry_recheck_hourly_after_the_boot_recheck()
    test_teslemetry_recheck_resends_a_mode_changed_outside_predbat()
    test_teslemetry_recheck_resends_an_export_rule_changed_outside_predbat()
    test_teslemetry_recheck_resends_grid_charging_changed_outside_predbat()
    test_teslemetry_recheck_ignores_missing_or_unknown_export_fields()
    test_teslemetry_recheck_matching_device_sends_nothing()
    test_teslemetry_recheck_does_not_resend_every_time_to_a_device_that_ignores_it()
    test_teslemetry_boot_read_logs_no_drift()
    test_teslemetry_initialize_sets_battery_export_override()
    test_teslemetry_battery_export_registered_as_an_optional_apps_yaml_key()
    if my_predbat is not None:
        test_teslemetry_hybrid_unset_reaches_the_component_as_none(my_predbat)
    test_teslemetry_site_info_publishes_site_info_entity()
    test_teslemetry_site_info_entity_omits_tariff_blobs()
    test_teslemetry_site_info_entity_does_not_mutate_response()
    test_teslemetry_site_info_entity_survives_minimal_response()
    test_teslemetry_automatic_config_references_published_entities()
    test_teslemetry_run_triggers_automatic_config_once_after_site_info()
    test_teslemetry_emulator_failure_does_not_fail_run()
    test_teslemetry_automatic_config_skips_unpublished_rate_sensors()
    test_teslemetry_mock_base_get_arg_consults_args()
    test_teslemetry_cli_harness_signals_failure_on_auth_error()
    test_teslemetry_cli_harness_wires_oauth_args()
    test_teslemetry_api_sets_supabase_env_vars_for_oauth_refresh()
    test_teslemetry_load_args_from_apps_yaml_extracts_teslemetry_section()
    test_teslemetry_load_args_from_apps_yaml_omits_missing_keys()
    test_teslemetry_discover_site_uses_first_and_filters()
    test_teslemetry_discover_site_no_match_returns_false()
    test_teslemetry_run_discovers_site_before_polling()
    test_teslemetry_summarize_for_log_hides_bulk()
    test_teslemetry_soc_rounded_to_2dp()
    test_teslemetry_soc_max_estimated_from_battery_count_when_no_capacity_field()
    test_teslemetry_soc_max_estimate_distinguishes_powerwall_1()
    test_teslemetry_soc_max_derived_from_energy_left()
    test_teslemetry_inverter_limit_sentinel_clamped_to_nameplate()
    test_teslemetry_run_auto_config_fires_with_soc_max_from_live_status()
    test_teslemetry_quantise_flat_single_tier()
    test_teslemetry_quantise_two_distinct_exact()
    test_teslemetry_quantise_agile_three_bands_clamped_rounded()
    test_teslemetry_tesla_dow_matches_python_weekday()
    test_teslemetry_local_weekday_follows_the_base_clock()
    test_teslemetry_build_tariff_boost_resolves_at_the_real_tesla_day_index()
    test_teslemetry_boost_price_floor_wins_on_low_rates()
    test_teslemetry_side_layout_partitions_every_day()
    test_teslemetry_render_side_matched_sets_and_day_end()
    test_teslemetry_carve_interval_splits_and_partitions()
    test_teslemetry_boost_segments_today_vs_tomorrow()
    test_teslemetry_apply_boost_places_segments_on_offset_days()
    test_teslemetry_apply_boost_wrap_segments_span_two_days()
    test_teslemetry_bearer_token_selects_by_auth_method()
    test_teslemetry_init_oauth_sets_state()
    test_teslemetry_request_skips_when_oauth_refresh_fails()
    test_teslemetry_request_401_refreshes_and_retries_once()
    test_teslemetry_request_auth_failure_message_by_mode()
    test_teslemetry_request_api_key_mode_does_not_refresh()
    test_teslemetry_catalogue_none_before_site_info()
    test_teslemetry_record_ac_powerwall()
    test_teslemetry_record_pw3()
    test_teslemetry_record_rebuilds_its_inverter_def_row()
    test_teslemetry_record_agrees_with_automatic_config()
    test_teslemetry_conditional_ratings_follow_entity_presence()
    test_teslemetry_round_trip_keeps_site_id_readable()
    test_teslemetry_battery_export_w_counts_only_battery_energy_beyond_solar_surplus()
    test_teslemetry_unplanned_export_reads_the_device_back()
    test_teslemetry_unplanned_export_follows_only_a_demand_failure()
    test_teslemetry_unplanned_export_ends_on_a_planned_export_with_the_measured_power()
    test_teslemetry_unplanned_export_read_back_failure_is_contained()
    test_teslemetry_unplanned_export_compares_the_tariff_by_content()
    test_teslemetry_run_checks_for_unplanned_export_after_each_live_poll()
    test_teslemetry_request_logs_the_command_body()
    test_teslemetry_legacy_bindings()
    test_teslemetry_legacy_bindings_write_no_none()
    test_teslemetry_automatic_config_opts_in()
    test_teslemetry_no_coordinator_warns_once()
    test_teslemetry_run_asks_until_opted_in()
    test_teslemetry_automatic_off_writes_nothing()
    test_accept_teslemetry_site()
    test_accept_teslemetry_apps_yaml_holds_old_config()
    test_accept_teslemetry_user_values_win()
    test_accept_teslemetry_user_export_permitted_wins()
    test_accept_teslemetry_manual_slot_kept()
    test_accept_teslemetry_leftover_tesla_slot_warns()
    test_accept_teslemetry_limit_published_later()
    test_accept_teslemetry_scalar_tuning_is_slot_zero_only()
    test_teslemetry_checker_warns_on_difference()
    test_teslemetry_checker_never_raises()
    print("**** Teslemetry tests passed ****")
    return 0
