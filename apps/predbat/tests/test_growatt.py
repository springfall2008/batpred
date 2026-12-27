# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Tests for the Growatt public OpenAPI component."""

# cspell:ignore echarge edischarge

import contextlib
import io
import json
import os
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import predbat  # noqa: F401  (import first - config.py imports THIS_VERSION)
import pytz

from components import COMPONENT_LIST
from config import APPS_SCHEMA, INVERTER_DEF
from growatt import (
    GROWATT_ENERGY_COUNTERS,
    GrowattAPI,
    _build_cli_client,
    _cli_print_device,
    _cli_read_baseline,
    _cli_sample,
    _parse_utc_time,
    build_cli_test_slots,
    classify_cli_reading,
    cli_slot_end,
    growatt_write_test,
    judge_cli_window,
    load_cli_snapshot,
    merge_growatt_cli_args,
    restore_growatt_snapshot,
    save_cli_snapshot,
    test_growatt_api as growatt_cli_run,
)
from growatt_const import (
    GROWATT_BASE_URL,
    GROWATT_ENDPOINTS,
    GROWATT_SET_ENABLE_CONTROL,
    GROWATT_SET_EXPORT_LIMIT,
    GROWATT_EXPORT_OPEN_ATTEMPTS,
    GROWATT_EXPORT_OPEN_RETRY,
    GROWATT_SET_TIME_SLOTS,
    GROWATT_SET_TIMED_COMMAND,
    GROWATT_STOP_COMMAND,
    GROWATT_EXPORT_COMMAND_MINUTES,
    GROWATT_CONTROL_ON,
    GROWATT_UNUSED_SLOT,
    GROWATT_READ_ATTEMPTS,
    GROWATT_WRITE_ATTEMPTS,
    GROWATT_WRITE_BACKOFF_MAX,
    GROWATT_EXPORT_LIMIT_NONE_W,
    GROWATT_WRITE_CONFIRMED,
    GROWATT_WRITE_MISMATCH,
    GROWATT_WRITE_UNKNOWN,
    dispatch_slot_payload,
    export_command_payload,
    export_limit_watts,
    local_window_minutes_left,
    local_window_to_utc_slots,
    parse_dispatch_slots,
    parse_export_limit,
    parse_timed_command,
)
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters
from tests.test_infra import run_async as run_async_local


class FakeStorage:
    """In-memory stand-in for the Storage component."""

    def __init__(self):
        """Start empty."""
        self.data = {}

    async def load(self, module, name):
        """Return a saved entry, or None as the real Storage component does when absent."""
        return self.data.get((module, name))

    async def save(self, module, name, payload, format="yaml", expiry=None, indent=None):
        """Record a copy taken through JSON, as a real save serialises the payload."""
        self.data[(module, name)] = json.loads(json.dumps(payload))


class MockGrowatt(GrowattAPI):
    """Small Growatt component double without the lifecycle thread."""

    def __init__(self, automatic=False, store=None):
        self._store = store
        self.prefix = "predbat"
        self.local_tz = pytz.timezone("Europe/London")
        # A fixed clock at local noon today, outside _schedule()'s 17:00-19:00 export window, so a
        # test only exports when it moves the clock into the window
        self.fixed_now = datetime.now(self.local_tz).replace(hour=12, minute=0, second=0, microsecond=0)
        self.log_messages = []
        self.state = {}
        self.published = {}
        self.base = MagicMock()
        self.base.args = {"user_id": "growatt-test-instance"}
        self.base.now_utc = datetime.now(pytz.utc)
        self.base.midnight_utc = self.base.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.initialize(
            key="access-token",
            auth_method="oauth",
            token_expires_at=(datetime.now(pytz.utc) + timedelta(days=1)).isoformat(),
            token_hash="token-hash",
            automatic=automatic,
            api_delay=0,
            min_write_interval=5,
        )

    def log(self, message):
        self.log_messages.append(message)

    def dashboard_item(self, entity, state, attributes, app=None):
        self.published[entity] = {"state": state, "attributes": attributes, "app": app}
        self.state[entity] = state

    def get_state_wrapper(self, entity_id=None, default=None, attribute=None, refresh=False, required_unit=None, raw=False):
        return self.state.get(entity_id, default)

    def set_arg_auto(self, arg, value, overwrite=True):
        self.base.args[arg] = value
        self.overwrite_flags = dict(getattr(self, "overwrite_flags", {}), **{arg: overwrite})

    def update_success_timestamp(self):
        return None

    async def _sleep(self, seconds):
        """Record the pacing and back-off waits instead of sleeping."""
        self.slept = getattr(self, "slept", []) + [seconds]

    def _now_local(self):
        """Return the test's fixed local time."""
        return self.fixed_now

    @property
    def storage(self):
        """Return the fake store, or None for no Storage component."""
        return self._store


def _ready_client(automatic=False, store=None):
    client = MockGrowatt(automatic=automatic, store=store)
    sn = "SPH123"
    client.device_list = [sn]
    client.device_detail[sn] = {
        "deviceSn": sn,
        "model": "SPH 6000TL",
        "nominalPower": 6000,
        "existBattery": True,
        "batteryCapacity": 10000,
        "batteryNominalPower": 5000,
        "dischargeCutOffSOC": 10,
    }
    client.device_values[sn] = {"soc": 50.0}
    client.device_energy[sn] = {"load_today": 8.0, "import_today": 2.0, "export_today": 1.0, "pv_today": 10.0}
    # Read as disabled, so an export does not first raise it; the export limit tests set their own
    client.export_limit_setting[sn] = (False, 0.0)
    return client, sn


def _schedule():
    return {
        "charge": {"enable": True, "soc": 80, "power": 2500, "start": "01:00:00", "end": "03:00:00"},
        "export": {"enable": True, "soc": 20, "power": 1000, "start": "17:00:00", "end": "19:00:00"},
    }


def test_growatt_constants_and_utc_conversion():
    assert GROWATT_BASE_URL == "https://opencloud.growatt.com/prod-api"
    assert GROWATT_ENDPOINTS["dispatch"] == "/oauth2/deviceDispatch"
    london = pytz.timezone("Europe/London")
    winter = london.localize(datetime(2026, 1, 15, 12, 0))
    summer = london.localize(datetime(2026, 7, 15, 12, 0))
    assert local_window_to_utc_slots("01:00:00", "03:00:00", 50, winter) == [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    assert local_window_to_utc_slots("01:00:00", "03:00:00", 50, summer) == [{"startTime": "00:00", "endTime": "02:00", "percentage": 50}]
    assert local_window_to_utc_slots("00:00:00", "00:00:00", 50, summer) == []


class _RecordingResponse:
    """A 200 response with an empty successful Growatt answer."""

    status = 200

    async def __aenter__(self):
        """Enter the response context."""
        return self

    async def __aexit__(self, *exc):
        """Leave the response context."""
        return False

    async def json(self):
        """Return a successful, empty Growatt answer."""
        return {"code": 0, "data": []}


class _RecordingSession:
    """Stands in for the HTTP session _request() opens, recording each URL it posts to."""

    def __init__(self, urls):
        """Record into the given list."""
        self.urls = urls

    async def __aenter__(self):
        """Enter the session context."""
        return self

    async def __aexit__(self, *exc):
        """Leave the session context."""
        return False

    def post(self, url, headers=None, json=None):
        """Record the URL and answer with a successful response."""
        self.urls.append(url)
        return _RecordingResponse()


def test_growatt_request_url_includes_prod_api():
    """Requests built from the default base reach /prod-api/oauth2/..., with or without a trailing slash."""
    registry_default = COMPONENT_LIST["growatt"]["args"]["base_url"]["default"]
    assert registry_default == GROWATT_BASE_URL
    for base_url in (None, registry_default, GROWATT_BASE_URL + "/"):
        client = MockGrowatt()
        if base_url is not None:
            client.initialize(key="access-token", auth_method="oauth", token_expires_at=(datetime.now(pytz.utc) + timedelta(days=1)).isoformat(), base_url=base_url, api_delay=0)
        urls = []
        client.http_session = lambda **kwargs: _RecordingSession(urls)
        code, _ = run_async_local(client._request("device_info", {"deviceSn": "SPH123"}))
        assert code == 0
        assert urls == ["https://opencloud.growatt.com/prod-api/oauth2/getDeviceInfo"], (base_url, urls)
        assert urls[0].startswith("https://opencloud.growatt.com/prod-api/oauth2/")


def test_growatt_utc_midnight_split():
    eastern = pytz.timezone("US/Eastern")
    winter = eastern.localize(datetime(2026, 1, 15, 12, 0))
    # 18:00-19:00 EST is 23:00-00:00 UTC: no after-midnight portion, so no 00:00-00:00 slot.
    assert local_window_to_utc_slots("18:00:00", "19:00:00", 50, winter) == [{"startTime": "23:00", "endTime": "23:59", "percentage": 50}]
    # 18:00-21:00 EST is 23:00-02:00 UTC, split at UTC midnight.
    assert local_window_to_utc_slots("18:00:00", "21:00:00", -30, winter) == [
        {"startTime": "23:00", "endTime": "23:59", "percentage": -30},
        {"startTime": "00:00", "endTime": "02:00", "percentage": -30},
    ]


def test_growatt_stale_telemetry_withholds_slots():
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    payload = {"soc": 50, "utcTime": "2026-01-15 12:00:00"}
    with patch("growatt.time.time", return_value=1_000_000):
        assert client._apply_telemetry(sn, payload)
        assert len(client.build_time_slots(sn, client.local_schedule[sn])) == 1
    # Growatt uploads about every five minutes, so one late upload (6 minutes) is not stale...
    with patch("growatt.time.time", return_value=1_000_000 + 6 * 60):
        assert client._apply_telemetry(sn, dict(payload))
        assert not client.telemetry_stale(sn)
        assert len(client.build_time_slots(sn, client.local_schedule[sn])) == 1
    # ...but two missed uploads (13 minutes of the same sample) are, and the charge slot is withheld.
    with patch("growatt.time.time", return_value=1_000_000 + 13 * 60):
        assert client._apply_telemetry(sn, dict(payload))
        assert client.telemetry_stale(sn)
        assert client.build_time_slots(sn, client.local_schedule[sn]) == []
        assert any("telemetry has not updated" in message for message in client.log_messages)
    # A new sample restores it.
    with patch("growatt.time.time", return_value=1_000_000 + 14 * 60):
        assert client._apply_telemetry(sn, {"soc": 50, "utcTime": "2026-01-15 12:14:00"})
        assert not client.telemetry_stale(sn)
        assert len(client.build_time_slots(sn, client.local_schedule[sn])) == 1


def test_growatt_device_info_failure_keeps_known_device():
    client, sn = _ready_client()

    async def post(endpoint_key, body=None):
        if endpoint_key == "devices":
            return 0, [{"deviceSn": sn}]
        return -1, None

    client._post = post
    assert run_async_local(client.refresh_static())
    assert client.device_list == [sn]
    # A device never seen usable before is still dropped when its details cannot be read.
    client.device_list = []
    assert not run_async_local(client.refresh_static())
    assert client.device_list == []


def test_growatt_telemetry_signs_and_energy_balance():
    client, sn = _ready_client()
    payload = {
        "soc": 67,
        "batPower": 500,
        "meterPower": 300,
        "ppv": 2100,
        "payLoadPower": 1900,
        "maxChargePower": 4800,
        "maxDischargePower": 5000,
        "etoUserToday": 3.0,
        "etoGridToday": 2.0,
        "epvToday": 10.0,
        "batteryList": [{"echargeToday": 4.0, "edischargeToday": 1.0}],
    }
    assert client._apply_telemetry(sn, payload)
    assert client.device_values[sn]["battery_power"] == -500
    assert client.device_values[sn]["grid_power"] == -300
    assert client.device_values[sn]["pv_power"] == 2100
    # PV + import + discharge - export - charge = 8 kWh load.
    assert client.device_energy[sn]["load_today"] == 8.0
    assert client.battery_rate_max(sn) == 4800


def test_growatt_time_slots_use_power_percentages_and_soc_gates():
    """The table holds only the charge slot; the export is a command, gated by window time and SoC floor."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    slots = client.build_time_slots(sn, client.local_schedule[sn])
    # The export window is never a slot, even while it is active
    assert [slot["percentage"] for slot in slots] == [50]
    client.fixed_now = client.fixed_now.replace(hour=17, minute=30)
    assert [slot["percentage"] for slot in client.build_time_slots(sn, client.local_schedule[sn])] == [50]

    # At the charge target the charge slot is kept at 0% power, so the battery holds
    client.device_values[sn]["soc"] = 80
    slots = client.build_time_slots(sn, client.local_schedule[sn])
    assert [slot["percentage"] for slot in slots] == [0]
    assert (slots[0]["startTime"], slots[0]["endTime"]) in (("01:00", "03:00"), ("00:00", "02:00"))
    assert any("holding the charge slot at 0% power" in message for message in client.log_messages)

    # Inside the export window: 1000 W of a 5000 W battery is 20%, with 90 minutes left
    assert client.export_command_target(sn, client.local_schedule[sn]) == (20, 90)
    # Outside it, or disabled, there is no export
    client.fixed_now = client.fixed_now.replace(hour=19, minute=0)
    assert client.export_command_target(sn, client.local_schedule[sn]) is None
    client.fixed_now = client.fixed_now.replace(hour=18, minute=59, second=30)
    assert client.export_command_target(sn, client.local_schedule[sn]) == (20, 1)

    # At the export floor the export is withheld
    client.device_values[sn]["soc"] = 15
    assert client.export_command_target(sn, client.local_schedule[sn]) is None
    assert any("withholding export command" in message and "public API has no writable SoC limit" in message for message in client.log_messages)
    # The inverter's own cut-off is a floor too
    client.device_values[sn]["soc"] = 50
    client.device_detail[sn]["dischargeCutOffSOC"] = 60
    assert client.export_command_target(sn, client.local_schedule[sn]) is None
    client.device_detail[sn]["dischargeCutOffSOC"] = 10
    assert client.export_command_target(sn, client.local_schedule[sn]) == (20, 1)
    assert any("restoring export command" in message for message in client.log_messages)


def test_growatt_charge_hold_hysteresis():
    """The 0% hold lasts until SoC falls more than one point below target, then full power resumes."""
    client, sn = _ready_client()
    schedule = _schedule()
    schedule["export"]["enable"] = False
    client.local_schedule[sn] = schedule

    def charge_percent(soc):
        """Build the table at this SoC and return the charge slot's percentage."""
        client.device_values[sn]["soc"] = soc
        return [slot["percentage"] for slot in client.build_time_slots(sn, schedule)]

    assert charge_percent(79.5) == [50]
    assert charge_percent(80) == [0]
    # Inside the band the hold stays, so the table (and the device) is not rewritten
    assert charge_percent(79.5) == [0]
    assert charge_percent(79) == [0]
    assert charge_percent(78.5) == [50]
    assert any("resuming the charge" in message for message in client.log_messages)
    # Back below target without having held: charging, not holding
    assert charge_percent(79.5) == [50]
    assert charge_percent(81) == [0]
    # A disabled window forgets the hold, so the next window starts by charging
    schedule["charge"]["enable"] = False
    assert charge_percent(79.5) == []
    schedule["charge"]["enable"] = True
    assert charge_percent(79.5) == [50]


def test_growatt_hold_slot_is_written_once():
    """Reaching the target rewrites the table once, to the 0% slot; holding there sends nothing more."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_enabled.add(sn)
    calls = _recording_dispatch(client)
    assert run_async_local(client.apply_schedule(sn))
    client.device_values[sn]["soc"] = 80
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [slot["percentage"] for slot in calls[-1][2]] == [0]
    client.device_values[sn]["soc"] = 79.4
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 2


def test_growatt_control_entities_round_trip():
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    run_async_local(client.publish_schedule_settings_ha(sn))
    read_back = run_async_local(client.get_schedule_settings_ha(sn))
    assert read_back == _schedule()
    # No reserve control: GrowattCloud does not claim has_reserve_soc
    assert not any("reserve" in entity for entity in client.published)


def test_growatt_apply_schedule_enables_control_then_deduplicates():
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    calls = _recording_dispatch(client)
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_TIME_SLOTS]
    # Each write is read back before the next request, paced at the five-second limit
    assert calls.reads == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_TIME_SLOTS]
    # Same payload is accepted as a no-op, without a third API call.
    assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 2


def test_growatt_automatic_config_and_publish():
    client, sn = _ready_client(automatic=True)
    client.device_values[sn].update({"battery_power": 100, "grid_power": -50, "pv_power": 700, "load_power": 550})
    run_async_local(client.publish_data())
    _apply_legacy(client)
    assert client.base.args["inverter_type"] == ["GrowattCloud"]
    assert client.base.args["soc_percent"] == ["sensor.predbat_growatt_sph123_soc"]
    assert client.base.args["grid_power_invert"] == [False]
    assert client.base.args["charge_limit"] == ["number.predbat_growatt_sph123_battery_schedule_charge_soc"]
    assert "sensor.predbat_growatt_sph123_battery_capacity" in client.published


def test_growatt_registration_and_schema():
    entry = COMPONENT_LIST["growatt"]
    assert entry["class"] == "growatt.GrowattAPI"
    assert entry["required_or"] == ["key", "token_hash"]
    assert entry["args"]["key"]["secret"] is True
    assert entry["args"]["token_hash"]["secret"] is True
    assert entry["args"]["control_enable"]["default"] is True
    for key, kind in {
        "growatt_key": "string",
        "growatt_token_hash": "string",
        "growatt_inverter_sn": "string|string_list",
        "growatt_automatic": "boolean",
        "growatt_control_enable": "boolean",
        "growatt_base_url": "string",
        "growatt_battery_rate_max": "float",
        "growatt_min_write_interval": "integer",
    }.items():
        assert APPS_SCHEMA[key]["type"] == kind


def test_growatt_inverter_definition_is_complete():
    entry = INVERTER_DEF["GrowattCloud"]
    reference = set(INVERTER_DEF["HanchuCloud"])
    assert not (reference - set(entry))
    assert entry["output_charge_control"] == "power"
    assert entry["has_target_soc"] is True
    # The inverter's own self-consumption ignores any reserve outside a slot, so none is claimed
    assert entry["has_reserve_soc"] is False
    assert entry["support_charge_freeze"] is False
    assert entry["support_discharge_freeze"] is False
    # One dispatch per five seconds per device is documented; 6 leaves a second of margin
    assert entry["write_and_poll_sleep"] == 6


def test_growatt_discovery_matches_definition_and_automatic_config():
    client, _ = _ready_client(automatic=True)
    records = validated_inverters(client.build_discovery())
    captured = client._legacy_bindings()
    assert len(records) == 1
    assert_definition_complete(records[0], GrowattAPI.WRITE_AND_POLL_SLEEP)
    assert_record_agrees(records[0], captured)
    assert_record_binds_nothing_extra(records[0], captured)


def test_growatt_discovery_reports_hybrid_from_the_model():
    """hybrid is True for an SPH model, False for an SPA (AC coupled), absent for any other model or none.

    The model is device_info's static model string, kept through a failed refresh; MIN, MIC, MOD and the rest
    are PV-only or name no coupling, so they say nothing.
    """
    cases = [
        ("SPH as captured", "SPH 6000TL", True),
        ("three-phase SPH", "SPH 10000TL3 BH-UP", True),
        ("lower case with leading space", " sph 3600tl", True),
        ("SPA", "SPA 3000TL BL", False),
        ("MIN", "MIN 3600TL-XH", "absent"),
        ("MOD", "MOD 10KTL3-XH", "absent"),
        ("SP only", "SP 5000", "absent"),
        ("empty", "", "absent"),
        ("missing", None, "absent"),
    ]
    for label, model, expected in cases:
        client, sn = _ready_client(automatic=True)
        if model is None:
            client.device_detail[sn].pop("model", None)
        else:
            client.device_detail[sn]["model"] = model
        record = validated_inverters(client.build_discovery())[0]
        actual = record.get("hybrid", "absent")
        assert actual == expected and type(actual) is type(expected), "{}: expected hybrid {!r}, got {!r}".format(label, expected, actual)


def test_growatt_request_ids_are_unique_32_character_hex():
    first = GrowattAPI.request_id()
    second = GrowattAPI.request_id()
    assert len(first) == 32
    assert int(first, 16) >= 0
    assert first != second


def test_growatt_refresh_threshold_fits_two_hour_tokens():
    client = MockGrowatt()
    with patch("growatt.time.time", return_value=1_000_000):
        client.token_expires_at = 1_000_000 + 11 * 60
        assert client._token_needs_refresh() is False
        client.token_expires_at = 1_000_000 + 9 * 60
        assert client._token_needs_refresh() is True


class _DeviceCalls(list):
    """The (serial, set_type, value) writes a simulated device received, with its state and reads."""


def _recording_dispatch(client, result=True, applies=None, enable=0):
    """Put a simulated device behind client.dispatch/read_dispatch; return the list of writes it received.

    result is each write's answer, and applies (default: result) whether the device takes it, so
    a write can answer failure yet apply, as a live SPH did. Reads return what the device holds:
    the slot table as all 16 entries, unused ones 00:00-00:00, or the enable_control value. An
    empty list is refused like the live device (WRONG_PARAMETER_VALUE) and changes nothing.
    """
    calls = _DeviceCalls()
    calls.reads = []
    calls.enable = enable
    calls.table = [dict(GROWATT_UNUSED_SLOT) for _ in range(16)]
    calls.export_limit = {"exportLimitEnabled": 1, "percentage": 0}
    # The timed command as a live SPH reads it back when none is running
    calls.timed = {"duration": 0, "percentage": -100, "acChargingEnabled": 0, "remotePowerControlEnable": 0}
    calls.refuse_export_limit = False
    # The percentage a device reads back for a limit it was told to disable (None: as written)
    calls.disabled_percentage = None
    calls.refuse_enable_control = False
    calls.refuse_timed = False
    # Reads that fail as a busy device's do (READ_DEVICE_PARAM_FAIL): every read, or the export limit's
    calls.fail_reads = False
    calls.fail_export_limit_read = False
    applies = result if applies is None else applies

    async def dispatch(serial, set_type, value):
        """Record a write, and apply it unless the device is set to ignore writes or it is an empty list."""
        calls.append((serial, set_type, value))
        if set_type == GROWATT_SET_TIME_SLOTS and value == []:
            return False
        if set_type == GROWATT_SET_EXPORT_LIMIT:
            if applies and not calls.refuse_export_limit:
                calls.export_limit = dict(value)
                if not value["exportLimitEnabled"] and calls.disabled_percentage is not None:
                    calls.export_limit["percentage"] = calls.disabled_percentage
            return result and not calls.refuse_export_limit
        if set_type == GROWATT_SET_ENABLE_CONTROL and calls.refuse_enable_control:
            return False
        if set_type == GROWATT_SET_TIMED_COMMAND:
            if applies and not calls.refuse_timed:
                # Read back as a live SPH does: the duration as sent, a discharge as a negative percentage
                running = value.get("type") == "dischargeCommand"
                calls.timed = {"duration": value["duration"] if running else 0, "percentage": -value["percentage"] if running else -100, "acChargingEnabled": 0, "remotePowerControlEnable": 1 if running else 0}
            return result and not calls.refuse_timed
        if applies:
            if set_type == GROWATT_SET_ENABLE_CONTROL:
                calls.enable = value
            else:
                active = [dict(slot) for slot in value if slot["startTime"] != slot["endTime"]]
                calls.table = active + [dict(GROWATT_UNUSED_SLOT) for _ in range(16 - len(active))]
        return result

    async def read_dispatch(serial, set_type):
        """Answer a read with what the device holds."""
        calls.reads.append(set_type)
        if calls.fail_reads or (set_type == GROWATT_SET_EXPORT_LIMIT and calls.fail_export_limit_read):
            return False, None
        if set_type == GROWATT_SET_ENABLE_CONTROL:
            return True, calls.enable
        if set_type == GROWATT_SET_EXPORT_LIMIT:
            return True, dict(calls.export_limit)
        if set_type == GROWATT_SET_TIMED_COMMAND:
            return True, dict(calls.timed)
        return True, [dict(slot) for slot in calls.table]

    client.dispatch = dispatch
    client.read_dispatch = read_dispatch
    return calls


def test_growatt_empty_table_payload():
    """An empty table is sent as 16 unused slots, which the device accepts; a real table is sent as it is."""
    assert dispatch_slot_payload([]) == [dict(GROWATT_UNUSED_SLOT) for _ in range(16)]
    assert dispatch_slot_payload(None) == [dict(GROWATT_UNUSED_SLOT) for _ in range(16)]
    # The device's own empty read-back normalises to [] and is sent back the same way
    assert dispatch_slot_payload([dict(GROWATT_UNUSED_SLOT) for _ in range(16)]) == [dict(GROWATT_UNUSED_SLOT) for _ in range(16)]
    table = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    assert dispatch_slot_payload(table) == table
    # And the placeholders read back as an empty table
    assert parse_dispatch_slots(dispatch_slot_payload([])) == []


def test_growatt_write_answering_failure_but_applied_is_confirmed():
    """A write that answers failure but reads back as written counts as done, without a second write."""
    client, sn = _ready_client()
    calls = _recording_dispatch(client, result=False, applies=True)
    table = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    assert run_async_local(client.write_slots_verified(sn, table))
    assert len(calls) == 1
    assert any("but the read-back shows it applied" in message for message in client.log_messages)


def test_growatt_write_never_applied_is_retried_then_fails():
    """A write the device never takes is retried with back-off, and the known table becomes unknown."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_enabled.add(sn)
    client.applied_slots[sn] = []
    calls = _recording_dispatch(client, result=True, applies=False)
    assert not run_async_local(client.apply_schedule(sn))
    assert len(calls) == GROWATT_WRITE_ATTEMPTS
    assert len(calls.reads) == GROWATT_WRITE_ATTEMPTS
    # A 5 s back-off between the attempts, on top of the pacing waits
    assert 5 in client.slept
    assert sn not in client.applied_slots
    # The device read back a different table: a mismatch, so enable_control is sent again first next time
    assert client.last_write_outcome == GROWATT_WRITE_MISMATCH
    assert sn not in client.control_enabled
    assert sn not in client.unverified_slots
    assert client.write_failures[sn] == 1
    assert any("not confirmed after" in message and "retrying in 1 minute(s)" in message for message in client.log_messages)


def test_growatt_reads_retry_while_the_device_is_busy():
    """READ_DEVICE_PARAM_FAIL is retried with back-off, so one busy answer is not taken as the result."""
    client, sn = _ready_client()
    answers = [(False, None), (True, 1)]
    client.read_dispatch = AsyncMock(side_effect=answers)
    assert run_async_local(client.read_dispatch_retry(sn, GROWATT_SET_ENABLE_CONTROL)) == (True, 1)
    assert client.read_dispatch.await_count == 2
    # A device that keeps failing is given up on after GROWATT_READ_ATTEMPTS, not retried indefinitely
    client.read_dispatch = AsyncMock(return_value=(False, None))
    assert run_async_local(client.read_dispatch_retry(sn, GROWATT_SET_ENABLE_CONTROL)) == (False, None)
    assert client.read_dispatch.await_count == GROWATT_READ_ATTEMPTS == 2


def test_growatt_dispatch_is_not_resent_after_a_transport_failure():
    """A dispatch write is sent once and confirmed by reading back; a read is retried on transport failure."""
    import aiohttp

    for endpoint, expected_posts in (("dispatch", 1), ("device_info", 3)):
        client = MockGrowatt()
        posts = []

        class _FailingSession(_RecordingSession):
            """A session whose every post times out."""

            def post(self, url, headers=None, json=None):
                """Record the URL, then fail like a timeout."""
                self.urls.append(url)
                raise aiohttp.ClientError("timed out")

        client.http_session = lambda **kwargs: _FailingSession(posts)
        with patch("growatt.asyncio.sleep", new=AsyncMock()):
            code, _ = run_async_local(client._request(endpoint, {"deviceSn": "SPH123"}))
        assert code == -1
        assert len(posts) == expected_posts, (endpoint, posts)


def _idle_schedule():
    """A schedule with both windows disabled, so Predbat wants an empty slot table."""
    schedule = _schedule()
    schedule["charge"]["enable"] = False
    schedule["export"]["enable"] = False
    return schedule


def test_growatt_unknown_table_is_written_even_when_empty():
    """With no known table, an empty one is still written, clearing slots a previous run left behind."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _idle_schedule()
    calls = _recording_dispatch(client)
    assert run_async_local(client.apply_schedule(sn))
    # Growatt refuses an empty list, so the empty table goes out as 16 unused slots
    assert calls == [(sn, GROWATT_SET_ENABLE_CONTROL, GROWATT_CONTROL_ON), (sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]
    # Now the empty table is known, so it is not sent again
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 2


def test_growatt_control_state_survives_restart():
    """The last written table and who holds control are restored, so a restart neither rewrites nor forgets them."""
    store = FakeStorage()
    first, sn = _ready_client(store=store)
    first.local_schedule[sn] = _schedule()
    first.control_active.add(sn)
    _recording_dispatch(first)
    with patch("growatt.asyncio.sleep", new=AsyncMock()):
        assert run_async_local(first.apply_schedule(sn))
    written = first.applied_slots[sn]
    assert written

    second, _ = _ready_client(store=store)
    run_async_local(second.restore_state())
    assert second._state_restored
    assert second.applied_slots[sn] == written
    assert second.control_active == {sn}
    assert second.control_claimed == {sn}
    # The table is known again, so the same plan sends nothing
    second.local_schedule[sn] = _schedule()
    calls = _recording_dispatch(second)
    assert run_async_local(second.apply_schedule(sn))
    assert calls == []
    # enable_control was confirmed before the restart and is restored, so a changed plan sends only the table
    assert second.control_enabled == {sn}
    second.local_schedule[sn] = _idle_schedule()
    with patch("growatt.asyncio.sleep", new=AsyncMock()):
        assert run_async_local(second.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_TIME_SLOTS]


def test_growatt_all_control_state_survives_restart():
    """The export limit, an unconfirmed write and its back-off, the charge hold and the retry clocks all survive a restart."""
    store = FakeStorage()
    first, sn = _ready_client(store=store)
    table = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    first.export_limit_setting[sn] = (True, 100.0)
    first.export_limit_read_failed.add(sn)
    first.unverified_slots[sn] = list(table)
    first.write_failures[sn] = 3
    first.failed_slots[sn] = list(table)
    first.write_retry_at[sn] = time.monotonic() + 240
    first._charge_hold.add(sn)
    first.mark_refreshed("export_limit:{}".format(sn))
    first.mark_refreshed("release:{}".format(sn))
    first.mark_refreshed("live")
    run_async_local(first.save_state())

    second, _ = _ready_client(store=store)
    second.export_limit_setting.pop(sn)
    run_async_local(second.restore_state())
    assert second.export_limit_setting[sn] == (True, 100.0)
    assert second.export_limit_read_failed == {sn}
    assert second.unverified_slots[sn] == table
    assert second.write_failures[sn] == 3
    assert second.failed_slots[sn] == table
    # The back-off resumes with the time it still had, not a fresh or an expired one
    assert 200 < second.write_retry_at[sn] - time.monotonic() <= 240
    assert second._write_backing_off(sn, table)
    assert second._charge_hold == {sn}
    assert not second.tier_expired("release:{}".format(sn), 10)
    assert not second.tier_expired("export_limit:{}".format(sn), 10)
    # Telemetry is read straight away by a new process
    assert "live" not in second._tier_refreshed

    # A restart with an exporting plan neither re-reads nor writes the export limit it knows is open
    second.local_schedule[sn] = _schedule()
    second.unverified_slots.pop(sn)
    second._clear_write_failure(sn)
    calls = _recording_dispatch(second)
    assert run_async_local(second.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert GROWATT_SET_EXPORT_LIMIT not in calls.reads


def test_growatt_restore_without_storage_is_a_no_op():
    """No Storage component means nothing to restore, and it is not retried every run."""
    client, _ = _ready_client()
    run_async_local(client.restore_state())
    assert client._state_restored
    assert client.applied_slots == {}


def test_growatt_parse_dispatch_slots_shapes():
    """The read-back parser accepts the plausible envelopes and refuses to guess on anything else."""
    slot = {"startTime": "01:00", "endTime": "03:00", "percentage": 50}
    expected = [slot]
    assert parse_dispatch_slots([slot]) == expected
    assert parse_dispatch_slots(json.dumps([slot])) == expected
    assert parse_dispatch_slots({"setType": GROWATT_SET_TIME_SLOTS, "value": json.dumps([slot])}) == expected
    assert parse_dispatch_slots({"result": {"timeSlots": [slot]}}) == expected
    # Seconds are dropped to match the write format
    assert parse_dispatch_slots([{"startTime": "01:00:00", "endTime": "03:00:00", "percentage": 50}]) == expected
    # An empty table is only believed under "value"
    assert parse_dispatch_slots({"value": []}) == []
    assert parse_dispatch_slots([]) == []
    assert parse_dispatch_slots({"errors": []}) is None
    for unknown in (None, "", "not json", 5, {"value": "1"}, [{"start": "01:00"}]):
        assert parse_dispatch_slots(unknown) is None, unknown


def test_growatt_readback_live_empty_table():
    """A live SPH answers with all 16 slots, unused ones as 00:00-00:00 at 0%: that is an empty table, equal to Predbat's []."""
    unused = {"percentage": 0, "startTime": "00:00", "endTime": "00:00"}
    live_empty = [dict(unused) for _ in range(16)]
    assert parse_dispatch_slots(live_empty) == []
    used = [{"percentage": 50, "startTime": "01:00", "endTime": "03:00"}] + [dict(unused) for _ in range(15)]
    assert parse_dispatch_slots(used) == [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]

    # Read back as empty while Predbat also wants nothing: no mismatch and no rewrite
    client, sn = _ready_client()
    client.local_schedule[sn] = _idle_schedule()
    client.applied_slots[sn] = []
    client.read_dispatch = AsyncMock(return_value=(True, live_empty))
    assert run_async_local(client.refresh_readback(sn))
    assert not any("differ from the" in message for message in client.log_messages)
    calls = _recording_dispatch(client)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert calls == []


def test_growatt_readback_adopts_device_table():
    """A read-back replaces the known table, so a table changed on the device is rewritten on the next apply."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.applied_slots[sn] = client.build_time_slots(sn, client.local_schedule[sn])
    client.control_enabled.add(sn)
    device_table = [{"startTime": "10:00", "endTime": "11:00", "percentage": 100}]
    client.read_dispatch = AsyncMock(return_value=(True, {"value": device_table}))
    assert run_async_local(client.refresh_readback(sn))
    assert client.applied_slots[sn] == device_table
    assert any("differ from the" in message for message in client.log_messages)
    run_async_local(client.publish_data())
    sensor = client.published["sensor.predbat_growatt_sph123_dispatch_slots"]
    assert sensor["state"] == 1
    assert sensor["attributes"]["slots"] == device_table
    assert not client.tier_expired("readback:{}".format(sn), 10)

    calls = _recording_dispatch(client)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_TIME_SLOTS]
    assert client.applied_slots[sn] == calls[0][2]


def test_growatt_readback_unknown_answer_keeps_written_table():
    """An answer the parser does not understand, or a failed read, leaves the last written table in place."""
    client, sn = _ready_client()
    written = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    client.applied_slots[sn] = list(written)
    client.read_dispatch = AsyncMock(return_value=(True, {"something": "else"}))
    assert not run_async_local(client.refresh_readback(sn))
    assert client.applied_slots[sn] == written
    assert any("read-back was not understood" in message for message in client.log_messages)
    assert sn not in client.readback_slots

    client.last_write_time[sn] = 0
    client.read_dispatch = AsyncMock(return_value=(False, None))
    assert not run_async_local(client.refresh_readback(sn))
    assert client.applied_slots[sn] == written


def test_growatt_readback_waits_for_dispatch_pacing():
    """A read straight after a write waits for the next run instead of breaking the per-device limit."""
    client, sn = _ready_client()
    client.read_dispatch = AsyncMock(return_value=(True, {"value": []}))
    client.last_write_time[sn] = time.monotonic()
    assert not run_async_local(client.refresh_readback(sn))
    client.read_dispatch.assert_not_called()
    assert client.tier_expired("readback:{}".format(sn), 10)


def test_growatt_release_control():
    """Releasing clears the slot table once - enable_control 0 is never sent - and backs off a refused release."""
    store = FakeStorage()
    client, sn = _ready_client(store=store)
    client.control_claimed.add(sn)
    client.control_enabled.add(sn)
    held = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    client.applied_slots[sn] = list(held)

    # The device refuses and still holds its slot, so the release is not confirmed
    calls = _recording_dispatch(client, result=False, enable=1)
    calls.table = [dict(slot) for slot in held] + [dict(GROWATT_UNUSED_SLOT) for _ in range(15)]
    assert not run_async_local(client.release_control(sn))
    assert client.control_claimed == {sn}
    # A refused release waits GROWATT_RELEASE_RETRY minutes before trying again
    attempts = len(calls)
    client.last_write_time[sn] = 0
    assert not run_async_local(client.release_control(sn))
    assert len(calls) == attempts

    client._tier_refreshed.pop("release:{}".format(sn))
    client.last_write_time[sn] = 0
    calls = _recording_dispatch(client)
    assert run_async_local(client.release_control(sn))
    assert calls == [(sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]
    assert not any(call[1] == GROWATT_SET_ENABLE_CONTROL for call in calls)
    assert client.control_claimed == set()
    assert client.control_enabled == set()
    # The device is now known to hold no slots
    assert client.applied_slots[sn] == []
    assert store.data[("growatt", "control")]["control_claimed"] == []
    # Nothing left to release
    assert run_async_local(client.release_control(sn))
    assert len(calls) == 1


def test_growatt_run_releases_control_when_read_only():
    """run() releases control while read-only, and resumes writing (re-enabling first) once it is turned off."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_active.add(sn)
    client.control_claimed.add(sn)
    client.control_enabled.add(sn)
    client.refresh_discovery = MagicMock()
    now = time.time()
    client._tier_refreshed = {"static": now, "live": now, "readback:{}".format(sn): now}
    run_async_local(client.publish_schedule_settings_ha(sn))
    calls = _recording_dispatch(client)

    client.state["switch.predbat_set_read_only"] = "on"
    assert run_async_local(client.run(60, False))
    # Released by clearing the slot table
    assert calls == [(sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]
    assert client.control_claimed == set()
    # Still read-only: nothing further is sent
    client.last_write_time[sn] = 0
    assert run_async_local(client.run(60, False))
    assert len(calls) == 1
    assert client.export_limit_setting[sn] == (True, 0.0)

    client.state["switch.predbat_set_read_only"] = "off"
    client.last_write_time[sn] = 0
    with patch("growatt.asyncio.sleep", new=AsyncMock()):
        assert run_async_local(client.run(60, False))
    # The read-only runs read the device's 0% export limit, untouched; back in control outside the
    # export window, only the charge table goes out and the limit is still left alone
    assert client.export_limit_setting[sn] == (True, 0.0)
    assert [call[1] for call in calls[1:]] == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_TIME_SLOTS]
    assert client.control_claimed == {sn}
    # Inside it, the export limit is disabled and the export command sent
    client.fixed_now = client.fixed_now.replace(hour=17, minute=30)
    client.last_write_time[sn] = 0
    assert run_async_local(client.run(60, False))
    assert [call[1] for call in calls[3:]] == [GROWATT_SET_EXPORT_LIMIT, GROWATT_SET_TIMED_COMMAND]
    assert client.export_limit_setting[sn] == (False, 100.0)
    # Read-only again: the running command is stopped before the table is cleared
    client.state["switch.predbat_set_read_only"] = "on"
    client.last_write_time[sn] = 0
    assert run_async_local(client.run(60, False))
    assert calls[5:] == [(sn, GROWATT_SET_TIMED_COMMAND, GROWATT_STOP_COMMAND), (sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]
    assert client.export_command == {}
    assert client.control_claimed == set()


def test_growatt_monitoring_only_releases_claimed_control():
    """growatt_control_enable false releases control Predbat still holds from before, as read-only does."""
    client, sn = _ready_client()
    client.control_enable = False
    client.control_claimed.add(sn)
    client.refresh_discovery = MagicMock()
    now = time.time()
    client._tier_refreshed = {"static": now, "live": now, "readback:{}".format(sn): now}
    calls = _recording_dispatch(client)
    assert run_async_local(client.run(60, False))
    assert calls == [(sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]


def test_growatt_zero_capacity_leaves_soc_max_unset():
    """A device reporting batteryCapacity 0 (as a live SPH does) binds no soc_max, so Predbat estimates the size."""
    client, sn = _ready_client(automatic=True)
    client.device_detail[sn]["batteryCapacity"] = 0
    client.device_detail[sn]["batteryList"] = [{"batteryCapacity": 0, "batteryNominalPower": 3680}]
    client.device_values[sn].update({"battery_power": 0, "grid_power": 0, "pv_power": 0, "load_power": 0})
    run_async_local(client.publish_data())
    _apply_legacy(client)
    assert "soc_max" not in client.base.args
    assert "sensor.predbat_growatt_sph123_battery_capacity" not in client.published
    # automatic_config() logs the previous configuration's line on opting in
    run_async_local(client.automatic_config())
    assert any("otherwise Predbat estimates the battery size" in message for message in client.log_messages)
    # The discovery record carries no capacity either, and still agrees with automatic_config()
    records = validated_inverters(client.build_discovery())
    assert "soc_max" not in records[0].get("ratings", {})
    assert "soc_max" not in records[0].get("entities", {})
    captured = client._legacy_bindings()
    assert_record_agrees(records[0], captured)
    assert_record_binds_nothing_extra(records[0], captured)


def test_growatt_cli_merge_args():
    """apps.yaml fills only what the command line left out, and a parsed timestamp becomes ISO text."""
    config = {
        "growatt_key": "file-token",
        "growatt_token_hash": "file-hash",
        "growatt_token_expires_at": datetime(2026, 11, 11, 20, 0, tzinfo=pytz.utc),
        "growatt_inverter_sn": ["SPH1", "SPH2"],
        "growatt_base_url": "",
        "growatt_battery_rate_max": 4800,
        "user_id": "instance-1",
        "supabase_url": "https://example.invalid",
        "supabase_key": "file-service-key",
        "unrelated": "ignored",
    }
    merged, used = merge_growatt_cli_args({"key": "cli-token", "inverter_sn": None, "base_url": None, "supabase_key": "cli-service-key"}, config)
    assert merged["key"] == "cli-token"
    assert merged["token_hash"] == "file-hash"
    # Unquoted ISO timestamps load from YAML as datetimes; OAuthMixin parses only strings and numbers
    assert merged["token_expires_at"] == "2026-11-11T20:00:00+00:00"
    assert merged["inverter_sn"] == ["SPH1", "SPH2"]
    assert merged["battery_rate_max"] == 4800
    assert merged["user_id"] == "instance-1"
    # The refresh settings come from the file too, and the command line still wins
    assert merged["supabase_url"] == "https://example.invalid"
    assert merged["supabase_key"] == "cli-service-key"
    # An empty apps.yaml value fills nothing
    assert merged["base_url"] is None
    assert "growatt_key" not in used and "growatt_base_url" not in used
    assert sorted(used) == ["growatt_battery_rate_max", "growatt_inverter_sn", "growatt_token_expires_at", "growatt_token_hash", "supabase_url", "user_id"]
    assert "unrelated" not in merged


def _cli_fake_post(calls, devices_code=0):
    """Return a GrowattAPI._post replacement answering one battery inverter, recording each endpoint."""

    async def fake_post(self, endpoint_key, body=None):
        """Answer like the Growatt cloud for the read endpoints a read-only cycle uses."""
        calls.append((endpoint_key, body, dict(self.base.args)))
        if endpoint_key == "devices":
            return (0, [{"deviceSn": "SPH123", "deviceType": "sph"}]) if devices_code == 0 else (devices_code, None)
        if endpoint_key == "device_info":
            return 0, {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True, "batteryCapacity": 10000, "batteryNominalPower": 5000, "dischargeCutOffSOC": 10}
        if endpoint_key == "device_data":
            return 0, {
                "soc": 55,
                "batPower": 1200,
                "meterPower": 300,
                "ppv": 0,
                "payLoadPower": 900,
                "etoUserToday": 3.0,
                "etoGridToday": 0.0,
                "epvToday": 0.0,
                "batteryList": [{"echargeToday": 2.0, "edischargeToday": 1.0}],
                "utcTime": "2026-11-11 20:00:00",
            }
        if endpoint_key == "read_dispatch":
            return 0, {"value": [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]}
        return -1, None

    return fake_post


def test_growatt_cli_single_cycle():
    """One read-only run() with automatic config: binds Predbat's settings, reads the slot table back, writes nothing."""
    calls = []
    output = io.StringIO()
    with patch.object(GrowattAPI, "_post", _cli_fake_post(calls)), patch.dict(os.environ, {}, clear=False), contextlib.redirect_stdout(output):
        ok = run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", token_hash="hash", user_id="instance-1", supabase_url="https://example.invalid", supabase_key="service", trace=False))
        assert os.environ["SUPABASE_URL"] == "https://example.invalid"
        assert os.environ["SUPABASE_KEY"] == "service"
    text = output.getvalue()
    assert ok, text
    endpoints = [call[0] for call in calls]
    assert endpoints[:3] == ["devices", "device_info", "device_data"]
    assert "read_dispatch" in endpoints
    assert "dispatch" not in endpoints, "the CLI must not write to the inverter"
    # user_id reaches the base args, where OAuthMixin's refresh reads the instance id
    assert calls[0][2]["user_id"] == "instance-1"
    # The discovery coordinator binds the settings, slot by slot
    assert "Set arg inverter_type[0] = GrowattCloud" in text, text
    assert "Set arg soc_percent[0] = sensor.predbat_growatt_sph123_soc" in text, text
    assert "=== SPH123 ===" in text
    assert "SoC 55.0%" in text
    assert "01:00-03:00 +50%" in text
    assert "PASSED" in text


def test_growatt_cli_failures_are_explained():
    """A run that cannot complete returns False and says which step failed."""
    # No token and no refresh route: nothing is requested at all
    calls = []
    output = io.StringIO()
    environ = {key: value for key, value in os.environ.items() if key not in ("SUPABASE_URL", "SUPABASE_KEY")}
    with patch.object(GrowattAPI, "_post", _cli_fake_post(calls)), patch.dict(os.environ, environ, clear=True), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key=None, trace=False))
    assert calls == []
    assert "no OAuth access token" in output.getvalue()

    # The device list call is refused
    calls = []
    output = io.StringIO()
    with patch.object(GrowattAPI, "_post", _cli_fake_post(calls, devices_code=2)), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", trace=False))
    assert "device list call failed" in output.getvalue()


class FakeGrowattDevice:
    """A Growatt inverter behind the OpenAPI, for the write-test driver.

    Holds enable_control and a 16-entry slot table (unused entries 00:00-00:00, as a live SPH
    reads), records every request, and reports battery power from the table: a slot's
    percentage of a 5000 W rating, Growatt's sign (positive = charging), or a 250 W discharge
    with no slot. hold_works=False makes a 0% slot behave like no slot at all. An empty slot list
    is refused (WRONG_PARAMETER_VALUE, 14) as the live device does. Telemetry carries a utcTime:
    the first stale_polls polls of a test repeat a sample taken before the write (the 250 W
    discharge), as the five-minute upload interval does; later polls are new uploads.
    """

    UNUSED = {"percentage": 0, "startTime": "00:00", "endTime": "00:00"}

    def __init__(self, enable=0, hold_works=True, fail_reads=False, raise_on_sample=None, stale_polls=0):
        """Start with the given enable_control value and an empty 16-slot table."""
        self.enable = enable
        self.table = [dict(self.UNUSED) for _ in range(16)]
        self.hold_works = hold_works
        self.fail_reads = fail_reads
        self.raise_on_sample = raise_on_sample
        self.stale_polls = stale_polls
        self.polls_since_write = 0
        self.clock = datetime.now(pytz.utc)
        self.samples = 0
        self.requests = []

    async def post(self, endpoint_key, body=None):
        """Answer one OpenAPI request the way the device would."""
        body = body or {}
        self.requests.append((endpoint_key, body.get("setType"), body.get("value")))
        if endpoint_key == "dispatch":
            if body["setType"] == GROWATT_SET_ENABLE_CONTROL:
                self.enable = body["value"]
            else:
                if body["value"] == []:
                    return 14, None
                active = [slot for slot in body["value"] if slot["startTime"] != slot["endTime"]]
                self.table = [dict(slot) for slot in active] + [dict(self.UNUSED) for _ in range(16 - len(active))]
                self.polls_since_write = 0
            return 0, None
        if endpoint_key == "read_dispatch":
            if self.fail_reads:
                return 18, None
            return 0, (self.enable if body["setType"] == GROWATT_SET_ENABLE_CONTROL else [dict(slot) for slot in self.table])
        if endpoint_key == "device_data":
            self.samples += 1
            self.polls_since_write += 1
            if self.raise_on_sample == self.samples:
                raise RuntimeError("connection dropped")
            if self.polls_since_write <= self.stale_polls:
                # The last upload, from before the write: the old 250 W discharge
                sample_time = self.clock - timedelta(minutes=1)
                bat_power = -250.0
            else:
                # A new upload each poll, 20 s apart, so every one lands inside even a short test slot
                sample_time = self.clock + timedelta(seconds=20 * self.samples)
                active = [slot for slot in self.table if slot["startTime"] != slot["endTime"]]
                percentage = active[0]["percentage"] if active else None
                if percentage is None or (percentage == 0 and not self.hold_works):
                    bat_power = -250.0
                else:
                    bat_power = percentage / 100.0 * 5000
            return 0, {"soc": 60, "batPower": bat_power, "meterPower": 0, "ppv": 0, "payLoadPower": 300, "utcTime": sample_time.strftime("%Y-%m-%d %H:%M:%S")}
        return -1, None

    def writes(self):
        """Return the (setType, value) of every dispatch write, in order."""
        return [(set_type, value) for endpoint, set_type, value in self.requests if endpoint == "dispatch"]


def _cli_clock(start):
    """
    Return a datetime class for growatt.datetime whose now() runs from start at the real clock's pace.

    growatt_write_test() skips any slot with under five minutes left before UTC midnight, so on the
    real clock the write tests fail whenever they run between 23:55 and 00:00 UTC.
    """
    real_start = datetime.now(pytz.utc)

    class CliClock(datetime):
        """A datetime whose now() is start plus the real time elapsed since the clock was made."""

        @classmethod
        def now(cls, tz=None):
            """Return the shifted time in tz, or as naive local time when no timezone is given, as datetime.now() does."""
            moment = start + (datetime.now(pytz.utc) - real_start)
            return moment.astimezone(tz) if tz else moment.astimezone().replace(tzinfo=None)

    return CliClock


# The write tests run at UTC noon, well clear of the midnight cut-off in build_cli_test_slots()
CLI_TEST_NOON = datetime(2026, 11, 11, 12, 0, tzinfo=pytz.utc)


def _write_test(device, scenarios, tmp_dir, confirm=None, minutes=2):
    """Run growatt_write_test() against a fake device with sleeps skipped and a noon UTC clock, returning (result, client)."""
    client, sn = _ready_client()
    client._post = device.post
    # Move the device's readings by the same amount, so a test that dated them in the past keeps that gap
    device.clock += CLI_TEST_NOON - datetime.now(pytz.utc)
    with patch("growatt.datetime", new=_cli_clock(CLI_TEST_NOON)), patch("growatt.asyncio.sleep", new=AsyncMock()), contextlib.redirect_stdout(io.StringIO()) as output:
        result = run_async_local(growatt_write_test(client, sn, scenarios, 1000, minutes, confirm or (lambda prompt: True), tmp_dir, settle_seconds=0))
    client.cli_output = output.getvalue()
    return result, client


def test_growatt_cli_test_slots():
    """Each scenario writes one slot from this UTC minute, cut at 23:59, and none at all near midnight."""
    now = datetime(2026, 11, 11, 20, 47, 33, tzinfo=pytz.utc)
    assert build_cli_test_slots("charge", now, 3, 20) == [{"startTime": "20:47", "endTime": "20:52", "percentage": 20}]
    assert build_cli_test_slots("export", now, 3, 20) == [{"startTime": "20:47", "endTime": "20:52", "percentage": -20}]
    assert build_cli_test_slots("hold", now, 3, 20) == [{"startTime": "20:47", "endTime": "20:52", "percentage": 0}]
    late = datetime(2026, 11, 11, 23, 50, tzinfo=pytz.utc)
    assert build_cli_test_slots("charge", late, 10, 20) == [{"startTime": "23:50", "endTime": "23:59", "percentage": 20}]
    assert build_cli_test_slots("charge", datetime(2026, 11, 11, 23, 57, tzinfo=pytz.utc), 3, 20) is None


def test_growatt_cli_readings_judged_only_inside_the_slot():
    """A slot cut at 23:59 ends before the watch would: readings after its end are shown but not judged."""
    built = datetime(2026, 11, 11, 23, 52, 10, tzinfo=pytz.utc)
    slots = build_cli_test_slots("charge", built, 10, 28)
    assert slots == [{"startTime": "23:52", "endTime": "23:59", "percentage": 28}]
    slot_end = cli_slot_end(built, slots)
    assert slot_end == datetime(2026, 11, 11, 23, 59, tzinfo=pytz.utc)
    written = built + timedelta(seconds=20)
    seen = set()
    # Inside the slot: judged
    assert classify_cli_reading(-1000, datetime(2026, 11, 11, 23, 57, 0, tzinfo=pytz.utc), written, slot_end, seen)[0]
    # After the cut slot has ended (the review's t=480-600 s readings): not judged, and labelled as such
    judged, label = classify_cli_reading(20, datetime(2026, 11, 12, 0, 1, 0, tzinfo=pytz.utc), written, slot_end, seen)
    assert not judged and "after the slot ended" in label
    # Before the write, a repeat, or no reading at all: not judged
    assert not classify_cli_reading(250, datetime(2026, 11, 11, 23, 50, tzinfo=pytz.utc), written, slot_end, seen)[0]
    seen.add(datetime(2026, 11, 11, 23, 57, 0, tzinfo=pytz.utc))
    assert classify_cli_reading(-1000, datetime(2026, 11, 11, 23, 57, 0, tzinfo=pytz.utc), written, slot_end, seen) == (False, "same reading as the last poll")
    assert classify_cli_reading(None, None, written, slot_end, seen) == (False, "no reading")
    # A normal, uncut slot ends minutes + 2 after its start minute
    normal = datetime(2026, 11, 11, 21, 40, 30, tzinfo=pytz.utc)
    assert cli_slot_end(normal, build_cli_test_slots("hold", normal, 12, 28)) == datetime(2026, 11, 11, 21, 54, tzinfo=pytz.utc)


def test_growatt_cli_judge_window():
    """Settled readings decide each verdict; earlier ones are ignored."""
    assert judge_cli_window("charge", [(0, 300), (60, -900), (120, -950)])[0] == "PASS"
    assert judge_cli_window("charge", [(60, -900), (120, 20)])[0] == "FAIL"
    assert judge_cli_window("export", [(60, 950)])[0] == "PASS"
    assert judge_cli_window("export", [(60, -50)])[0] == "FAIL"
    assert judge_cli_window("hold", [(0, 250), (60, 30), (120, -40)])[0] == "PASS"
    assert judge_cli_window("hold", [(60, 250)])[0] == "FAIL"
    assert judge_cli_window("hold", [(0, 0), (30, 0)])[0] == "INCONCLUSIVE"


def test_growatt_cli_write_test_restores_each_time():
    """All three tests run, each is cleared back to the saved table, and enable_control ends as it started."""
    import tempfile

    device = FakeGrowattDevice(enable=0)
    original = [dict(slot) for slot in device.table]
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["charge", "export", "hold"], tmp_dir)
        snapshots = os.listdir(tmp_dir)
        assert len(snapshots) == 1
        assert load_cli_snapshot(os.path.join(tmp_dir, snapshots[0])) == ("SPH123", 0, original)
    assert result, client.cli_output
    writes = device.writes()
    assert writes[0] == (GROWATT_SET_ENABLE_CONTROL, GROWATT_CONTROL_ON)
    percentages = [value[0]["percentage"] for set_type, value in writes if set_type == GROWATT_SET_TIME_SLOTS and value and value[0]["startTime"] != value[0]["endTime"]]
    # 1000 W of a 5000 W rating is 20%
    assert percentages == [20, -20, 0]
    # Every test is followed by a restore of the table exactly as read, placeholders included
    restores = [value for set_type, value in writes if set_type == GROWATT_SET_TIME_SLOTS and value == original]
    assert len(restores) == 3
    assert writes[-1] == (GROWATT_SET_ENABLE_CONTROL, 0)
    assert device.table == original and device.enable == 0
    assert "PASSED" in client.cli_output


def test_growatt_cli_write_test_ignores_old_readings():
    """Readings uploaded before the write are shown but never judged; the verdict waits for new uploads."""
    import tempfile

    # The old reading is a 250 W discharge, which would fail a charge test if it were judged
    device = FakeGrowattDevice(enable=1, stale_polls=3)
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["charge"], tmp_dir, minutes=12)
    assert result, client.cli_output
    assert client.cli_output.count("old reading from") == 3
    assert "PASS: battery charging" in client.cli_output
    # Stops once two new readings are in: the pre-flight check, three old polls, then two new ones
    assert device.samples == 6

    # Only old readings within the 12-minute watch (13 polls): no verdict either way
    device = FakeGrowattDevice(enable=1, stale_polls=20)
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["charge"], tmp_dir, minutes=12)
    assert not result
    assert "INCONCLUSIVE" in client.cli_output
    assert device.table == [dict(FakeGrowattDevice.UNUSED) for _ in range(16)]


def test_growatt_cli_write_test_refuses_when_telemetry_has_stopped():
    """A device whose last upload is over ten minutes old is not written to at all."""
    import tempfile

    # The only reading the device has is 31 minutes old, as in the live run whose datalogger stopped
    device = FakeGrowattDevice(enable=0, stale_polls=99)
    device.clock = datetime.now(pytz.utc) - timedelta(minutes=30)
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["charge"], tmp_dir)
        assert os.listdir(tmp_dir) == []
    assert not result
    assert "not reporting to Growatt, so nothing was written" in client.cli_output
    assert device.writes() == []
    assert all(endpoint == "device_data" for endpoint, _, _ in device.requests)


def test_growatt_cli_write_test_failed_hold_still_restores():
    """A 0% slot that does not hold fails the hold test, and the device is still put back."""
    import tempfile

    device = FakeGrowattDevice(enable=1, hold_works=False)
    original = [dict(slot) for slot in device.table]
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["hold"], tmp_dir)
    assert not result
    assert "FAIL: battery not within" in client.cli_output
    assert device.table == original and device.enable == 1
    # enable_control was already on, so it is never written
    assert all(set_type != GROWATT_SET_ENABLE_CONTROL for set_type, _ in device.writes())


def test_growatt_cli_write_test_restores_after_an_exception():
    """An exception between a write and its restore still restores the table and enable_control."""
    import tempfile

    device = FakeGrowattDevice(enable=0, raise_on_sample=2)
    original = [dict(slot) for slot in device.table]
    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            _write_test(device, ["charge", "export"], tmp_dir)
            raised = False
        except RuntimeError:
            raised = True
    assert raised
    assert device.table == original and device.enable == 0


def test_growatt_cli_write_test_refuses_without_a_baseline():
    """When the current settings cannot be read there is nothing to restore, so nothing is written."""
    import tempfile

    device = FakeGrowattDevice(fail_reads=True)
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, client = _write_test(device, ["charge"], tmp_dir)
        assert os.listdir(tmp_dir) == []
    assert not result
    assert device.writes() == []
    # Declining the prompt writes nothing either
    device = FakeGrowattDevice()
    with tempfile.TemporaryDirectory() as tmp_dir:
        result, _ = _write_test(device, ["charge"], tmp_dir, confirm=lambda prompt: False)
    assert result
    assert device.writes() == []


def test_growatt_cli_restore_snapshot():
    """A saved snapshot is written back by --restore; a file that is not one is refused."""
    import tempfile

    device = FakeGrowattDevice(enable=1)
    saved = [{"percentage": 50, "startTime": "01:00", "endTime": "03:00"}] + [dict(FakeGrowattDevice.UNUSED) for _ in range(15)]
    with tempfile.TemporaryDirectory() as tmp_dir:
        path = save_cli_snapshot(tmp_dir, "SPH123", 0, saved)
        client, _ = _ready_client()
        client._post = device.post
        with patch("growatt.asyncio.sleep", new=AsyncMock()), contextlib.redirect_stdout(io.StringIO()):
            assert run_async_local(restore_growatt_snapshot(client, path))
        assert device.table == saved and device.enable == 0
        bad = os.path.join(tmp_dir, "bad.json")
        with open(bad, "w") as handle:
            json.dump({"something": "else"}, handle)
        try:
            load_cli_snapshot(bad)
            refused = False
        except ValueError:
            refused = True
        assert refused


def _unreadable_dispatch(client):
    """A device that takes every write but answers READ_DEVICE_PARAM_FAIL to every read, as a busy live SPH did."""
    calls = _recording_dispatch(client)

    async def read_dispatch(serial, set_type):
        """Fail every read."""
        calls.reads.append(set_type)
        return False, None

    client.read_dispatch = read_dispatch
    return calls


def test_growatt_write_backoff_doubles_and_caps():
    """Each consecutive unconfirmed table doubles the wait before the same table is tried again, up to the cap."""
    client, sn = _ready_client()
    table = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    waits = [client._note_write_failure(sn, table) for _ in range(7)]
    assert waits == [1, 2, 4, 8, GROWATT_WRITE_BACKOFF_MAX, GROWATT_WRITE_BACKOFF_MAX, GROWATT_WRITE_BACKOFF_MAX]
    assert client._write_backing_off(sn, table)
    # A different table never waits
    assert not client._write_backing_off(sn, [{"startTime": "04:00", "endTime": "05:00", "percentage": 50}])
    client._clear_write_failure(sn)
    assert not client._write_backing_off(sn, table)
    assert client._write_backoff_minutes(sn) == 0


def test_growatt_unreadable_write_reads_first_then_confirms():
    """A write whose read-back failed is not re-sent blind: after the back-off the device is read first, and a table it holds is adopted."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_enabled.add(sn)
    client.applied_slots[sn] = []
    calls = _unreadable_dispatch(client)
    assert not run_async_local(client.apply_schedule(sn))
    assert client.last_write_outcome == GROWATT_WRITE_UNKNOWN
    target = client.build_time_slots(sn, client.local_schedule[sn])
    assert client.unverified_slots[sn] == target
    # Unknown is not taken as the device dropping control
    assert sn in client.control_enabled
    assert any("read-back failed, it may have applied" in message for message in client.log_messages)
    writes = len(calls)

    # Within the back-off the same plan sends nothing at all
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert len(calls) == writes

    # Once it expires the device answers reads again and holds the table: confirmed with a read, no write
    client.write_retry_at[sn] = 0
    client.last_write_time[sn] = 0
    reread = _recording_dispatch(client)
    reread.table = [dict(slot) for slot in target] + [dict(GROWATT_UNUSED_SLOT) for _ in range(16 - len(target))]
    assert run_async_local(client.apply_schedule(sn))
    assert reread == []
    assert reread.reads == [GROWATT_SET_TIME_SLOTS]
    assert client.applied_slots[sn] == target
    assert sn not in client.unverified_slots
    assert sn not in client.write_failures
    assert any("holds the" in message and "written earlier" in message for message in client.log_messages)


def test_growatt_unreadable_write_rewrites_when_the_device_lacks_it():
    """If the read-first shows the device does not hold the table, it is written again."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_enabled.add(sn)
    target = client.build_time_slots(sn, client.local_schedule[sn])
    client.unverified_slots[sn] = list(target)
    calls = _recording_dispatch(client)
    assert run_async_local(client.apply_schedule(sn))
    # One read (the table is not there), then the write and its confirming read
    assert calls.reads[0] == GROWATT_SET_TIME_SLOTS
    assert [call[1] for call in calls] == [GROWATT_SET_TIME_SLOTS]
    assert client.applied_slots[sn] == target
    assert client.last_write_outcome == GROWATT_WRITE_CONFIRMED


def test_growatt_changed_plan_skips_the_backoff():
    """A new plan is written straight away even while an older table is backing off."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_enabled.add(sn)
    old_table = [{"startTime": "04:00", "endTime": "05:00", "percentage": 10}]
    for _ in range(3):
        client._note_write_failure(sn, old_table)
    calls = _recording_dispatch(client)
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_TIME_SLOTS]
    assert sn not in client.write_failures
    # force also bypasses the back-off of the same table
    client.local_schedule[sn] = _schedule()
    target = client.build_time_slots(sn, client.local_schedule[sn])
    client._note_write_failure(sn, target)
    client.applied_slots.pop(sn)
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn, force=True))


def test_growatt_rate_limit_wait_parsing():
    """The wait comes from the 105 answer's "retry after Nms", plus half a second, capped; a dispatch interval otherwise."""
    live = "Endpoint rate limited for clientId=c88737*** deviceSn=EGM4E4N08S, retry after 3551ms"
    assert abs(GrowattAPI.rate_limit_wait(live) - 4.051) < 1e-6
    assert GrowattAPI.rate_limit_wait("retry after 60000ms") == 10
    assert GrowattAPI.rate_limit_wait("") == 6
    assert GrowattAPI.rate_limit_wait(None) == 6


class _ScriptedSession(_RecordingSession):
    """A session answering each post with the next Growatt answer from a script, recording the bodies."""

    def __init__(self, urls, answers, bodies):
        """Answer from answers, recording each JSON body into bodies."""
        super().__init__(urls)
        self.answers = answers
        self.bodies = bodies

    def post(self, url, headers=None, json=None):
        """Record the URL and body, then answer with the next scripted result."""
        self.urls.append(url)
        self.bodies.append(dict(json or {}))
        answer = self.answers.pop(0)

        class _Response(_RecordingResponse):
            """A response carrying the scripted answer."""

            async def json(self):
                """Return the scripted answer."""
                return answer

        return _Response()


class _ScriptedStatusSession(_RecordingSession):
    """A session answering each post with the next scripted (HTTP status, answer) pair."""

    def __init__(self, script):
        """Start with the scripted answers, in order."""
        super().__init__([])
        self.script = list(script)
        self.bodies = []

    def post(self, url, headers=None, json=None):
        """Record the URL and body, then answer with the next scripted status and answer."""
        self.urls.append(url)
        self.bodies.append(dict(json or {}))
        status, answer = self.script.pop(0)

        class _Response(_RecordingResponse):
            """A response carrying the scripted status and answer."""

            async def json(self):
                """Return the scripted answer."""
                return answer

        response = _Response()
        response.status = status
        return response


def test_growatt_rate_limited_request_is_retried_once_with_a_new_request_id():
    """A 105 is retried once after the wait it gives, under a new requestId; a second 105 is returned."""
    limited = {"code": 105, "message": "Endpoint rate limited for clientId=x deviceSn=SPH123, retry after 1500ms"}
    client = MockGrowatt()
    urls, bodies = [], []
    answers = [limited, {"code": 0, "data": None}]
    client.http_session = lambda **kwargs: _ScriptedSession(urls, answers, bodies)
    body = {"deviceSn": "SPH123", "setType": GROWATT_SET_TIME_SLOTS, "value": [], "requestId": GrowattAPI.request_id()}
    code, _ = run_async_local(client._request("dispatch", body))
    assert code == 0
    assert len(bodies) == 2
    assert bodies[0]["requestId"] != bodies[1]["requestId"]
    assert client.slept == [2.0]
    assert any("rate limited, retrying once" in message for message in client.log_messages)

    client = MockGrowatt()
    urls, bodies = [], []
    answers = [limited, limited]
    client.http_session = lambda **kwargs: _ScriptedSession(urls, answers, bodies)
    code, _ = run_async_local(client._request("dispatch", dict(body)))
    assert code == 105
    assert len(bodies) == 2

    # A wait longer than the cap (getDeviceData: one request a minute) is not worth retrying
    client = MockGrowatt()
    urls, bodies = [], []
    answers = [{"code": 105, "message": "Endpoint rate limited for clientId=x deviceSn=SPH123, retry after 42000ms"}]
    client.http_session = lambda **kwargs: _ScriptedSession(urls, answers, bodies)
    code, _ = run_async_local(client._request("device_data", {"deviceSn": "SPH123"}))
    assert code == 105
    assert len(bodies) == 1
    assert not any("rate limited, retrying" in message for message in client.log_messages)


def test_growatt_control_event_runs_on_the_component_loop():
    """A write button pressed from another thread's loop applies the schedule on the loop that owns the write lock.

    Predbat presses the button through ha.py's run_async(), on a throwaway loop of its own. Taking the
    write lock there failed with "is bound to a different event loop" whenever run() held it.
    """
    import asyncio
    import threading

    client, sn = _ready_client()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    ran_on = []
    try:
        client.component_loop = loop

        async def apply_schedule(serial, force=False):
            """Record which loop the schedule is applied on, holding the lock as the real one does."""
            async with client._write_lock:
                ran_on.append(asyncio.get_running_loop())
            return True

        client.apply_schedule = apply_schedule

        # Hold the lock on the component's loop, as run() would mid-write, so the press has to wait for it
        async def hold_lock():
            """Take the write lock on the component's loop for a moment."""
            async with client._write_lock:
                await asyncio.sleep(0.2)

        held = asyncio.run_coroutine_threadsafe(hold_lock(), loop)
        time.sleep(0.05)
        # Pressed on a throwaway loop in another thread, as ha.py does; bounded, as a press waiting
        # on another loop's lock is never woken and would otherwise hang the test
        press = threading.Thread(target=lambda: asyncio.run(client.switch_event("switch.predbat_growatt_sph123_battery_schedule_charge_write", "turn_on")), daemon=True)
        press.start()
        press.join(timeout=5)
        held.result(timeout=5)
        assert not press.is_alive(), "the press never completed"
        assert ran_on == [loop]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()

    # With no component loop running, the press still applies in place
    client.component_loop = None
    ran_on.clear()
    run_async_local(client.switch_event("switch.predbat_growatt_sph123_battery_schedule_charge_write", "turn_on"))
    assert len(ran_on) == 1


def test_growatt_export_limit_parsing():
    """The live answer, its JSON-string form, and anything else as unknown; only an enabled 0..100% is a limit."""
    assert parse_export_limit({"percentage": 0, "exportLimitEnabled": 1}) == (True, 0.0)
    assert parse_export_limit(json.dumps({"percentage": 20, "exportLimitEnabled": 0})) == (False, 20.0)
    # The undocumented envelope is walked the way parse_dispatch_slots() walks it
    assert parse_export_limit({"value": {"percentage": 30, "exportLimitEnabled": 1}}) == (True, 30.0)
    assert parse_export_limit({"data": json.dumps({"percentage": 40, "exportLimitEnabled": 1})}) == (True, 40.0)
    assert parse_export_limit({"a": {"b": {"c": {"d": {"e": {"percentage": 0, "exportLimitEnabled": 1}}}}}}) is None
    for unknown in (None, "", "not json", [], {"percentage": 0}, {"exportLimitEnabled": 1}, {"percentage": "x", "exportLimitEnabled": 1}):
        assert parse_export_limit(unknown) is None, unknown
    assert export_limit_watts(True, 0, 3600) == 0
    assert export_limit_watts(True, 50, 3600) == 1800
    assert export_limit_watts(False, 50, 3600) is None
    assert export_limit_watts(True, -20, 3600) is None
    assert export_limit_watts(True, 50, 0) is None


def _export_limit_client(answer, automatic=True):
    """A ready client whose device answers export_limit reads with answer (None: the read fails)."""
    client, sn = _ready_client(automatic=automatic)
    client.export_limit_setting.pop(sn)

    async def read_dispatch(serial, set_type):
        """Answer the export limit read."""
        assert set_type == GROWATT_SET_EXPORT_LIMIT
        return (answer is not None), answer

    client.read_dispatch = read_dispatch
    return client, sn


def test_growatt_zero_export_limit_is_planned_only_once_it_holds():
    """A live SPH's 0% export limit: no limit to plan within while Predbat will disable it; the inverter's 0 W while read-only or once locked. export_limit is bound to it, an apps.yaml value winning."""
    sensor_name = "sensor.predbat_growatt_sph123_export_limit"
    client, sn = _export_limit_client({"percentage": 0, "exportLimitEnabled": 1})
    assert run_async_local(client.refresh_export_limit(sn))
    assert client.export_limit_w(sn) == 0
    assert any("export limit is enabled at 0% (0 W)" in message and "disables it before an export" in message for message in client.log_messages)
    run_async_local(client.publish_data())
    sensor = client.published[sensor_name]
    assert sensor["state"] == GROWATT_EXPORT_LIMIT_NONE_W
    assert sensor["attributes"]["unit_of_measurement"] == "W"
    assert sensor["attributes"]["enabled"] is True
    assert sensor["attributes"]["device_limit_w"] == 0
    assert sensor["attributes"]["locked"] is False
    _apply_legacy(client)
    assert client.base.args["export_limit"] == [sensor_name]
    assert client.overwrite_flags["export_limit"] is False
    assert client._automatic_options()["keep_user_settings"] == ("export_limit",)
    records = validated_inverters(client.build_discovery())
    captured = client._legacy_bindings()
    assert records[0]["entities"]["export_limit"]["entity_id"] == sensor_name
    assert_record_agrees(records[0], captured)
    assert_record_binds_nothing_extra(records[0], captured)

    # Read-only: Predbat will not touch it, so the limit holds
    client.state["switch.predbat_set_read_only"] = "on"
    run_async_local(client.publish_data())
    assert client.published[sensor_name]["state"] == 0
    client.state["switch.predbat_set_read_only"] = "off"
    # Locked: likewise
    client.export_limit_locked.add(sn)
    run_async_local(client.publish_data())
    assert client.published[sensor_name]["state"] == 0
    assert client.published[sensor_name]["attributes"]["locked"] is True


def test_growatt_partial_export_limit_scales_nominal_power():
    """An enabled limit of 25% on a 6000 W inverter is 1500 W."""
    client, sn = _export_limit_client({"percentage": 25, "exportLimitEnabled": 1})
    assert run_async_local(client.refresh_export_limit(sn))
    assert client.export_limit_w(sn) == 1500


def test_growatt_disabled_or_unknown_export_limit_publishes_no_limit():
    """A disabled limit, or one that could not be read, publishes no limit (GROWATT_EXPORT_LIMIT_NONE_W) rather than a stale one, and a failed read is retried sooner."""
    client, sn = _export_limit_client({"percentage": 0, "exportLimitEnabled": 0})
    assert run_async_local(client.refresh_export_limit(sn))
    assert client.export_limit_w(sn) is None
    assert any("export limit is disabled" in message for message in client.log_messages)
    run_async_local(client.publish_data())
    run_async_local(client.automatic_config())
    sensor = client.published["sensor.predbat_growatt_sph123_export_limit"]
    assert sensor["state"] == GROWATT_EXPORT_LIMIT_NONE_W
    assert sensor["attributes"]["enabled"] is False
    # Disabled even while read-only: still no limit
    client.state["switch.predbat_set_read_only"] = "on"
    run_async_local(client.publish_data())
    assert client.published["sensor.predbat_growatt_sph123_export_limit"]["state"] == GROWATT_EXPORT_LIMIT_NONE_W
    # Known, so the next read is hours away
    assert not client._export_limit_due(sn)

    client, sn = _export_limit_client(None)
    assert not run_async_local(client.refresh_export_limit(sn))
    assert sn not in client.export_limit_setting
    run_async_local(client.publish_data())
    assert client.published["sensor.predbat_growatt_sph123_export_limit"]["state"] == GROWATT_EXPORT_LIMIT_NONE_W
    assert client.published["sensor.predbat_growatt_sph123_export_limit"]["attributes"]["enabled"] is None
    # Unknown: retried after GROWATT_TTL_EXPORT_LIMIT_RETRY minutes, not hours
    client._tier_refreshed["export_limit:{}".format(sn)] = time.time() - 11 * 60
    assert client._export_limit_due(sn)


def test_growatt_failed_export_limit_read_after_a_good_one_is_retried_sooner():
    """A failed read keeps the known setting, is retried once in the same run, and is due again in minutes, not hours."""
    client, sn = _export_limit_client({"percentage": 0, "exportLimitEnabled": 1})
    assert run_async_local(client.refresh_export_limit(sn))
    assert not client._export_limit_due(sn)

    reads = []

    async def read_dispatch(serial, set_type):
        """The device is busy (READ_DEVICE_PARAM_FAIL)."""
        reads.append(set_type)
        return False, None

    client.read_dispatch = read_dispatch
    client.last_write_time[sn] = 0
    assert not run_async_local(client.refresh_export_limit(sn))
    assert len(reads) == GROWATT_READ_ATTEMPTS
    assert client.export_limit_w(sn) == 0
    assert any("export limit read failed" in message for message in client.log_messages)
    client._tier_refreshed["export_limit:{}".format(sn)] = time.time() - 11 * 60
    assert client._export_limit_due(sn)

    # A good read restores the long TTL
    client.read_dispatch = AsyncMock(return_value=(True, {"percentage": 0, "exportLimitEnabled": 1}))
    client.last_write_time[sn] = 0
    assert run_async_local(client.refresh_export_limit(sn))
    client._tier_refreshed["export_limit:{}".format(sn)] = time.time() - 11 * 60
    assert not client._export_limit_due(sn)


def test_growatt_reclaimed_control_releases_without_waiting_out_an_old_back_off():
    """A release that failed, then a successful write when read-only was turned off, does not delay the next release."""
    client, sn = _ready_client()
    client.control_claimed.add(sn)
    client.control_enabled.add(sn)
    # A table other than the plan's, so turning read-only off writes a new one
    held = [{"startTime": "10:00", "endTime": "11:00", "percentage": 50}]
    client.applied_slots[sn] = list(held)
    calls = _recording_dispatch(client, result=False, enable=1)
    calls.table = [dict(slot) for slot in held] + [dict(GROWATT_UNUSED_SLOT) for _ in range(15)]
    assert not run_async_local(client.release_control(sn))
    assert not client.tier_expired("release:{}".format(sn), 10)

    # Read-only off: Predbat writes its table again
    client.local_schedule[sn] = _schedule()
    _recording_dispatch(client, enable=1)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))

    # Read-only back on: released at once, not after the old back-off
    client.last_write_time[sn] = 0
    calls = _recording_dispatch(client, enable=1)
    assert run_async_local(client.release_control(sn))
    assert calls == [(sn, GROWATT_SET_TIME_SLOTS, [dict(GROWATT_UNUSED_SLOT) for _ in range(16)])]
    assert client.control_claimed == set()


def _closed_export_client():
    """A ready client in control, inside the export window, whose device holds the export limit at 0%, as a live SPH did."""
    client, sn = _ready_client()
    client.export_limit_setting[sn] = (True, 0.0)
    client.local_schedule[sn] = _schedule()
    client.fixed_now = client.fixed_now.replace(hour=17, minute=30)
    calls = _recording_dispatch(client)
    return client, sn, calls


def test_growatt_export_disables_a_closed_export_limit_first():
    """An export claims control, writes the charge table, disables a 0% export limit, then sends the command - and leaves the limit disabled."""
    client, sn, calls = _closed_export_client()
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_TIME_SLOTS, GROWATT_SET_EXPORT_LIMIT, GROWATT_SET_TIMED_COMMAND]
    assert calls[2][2] == {"exportLimitEnabled": 0, "percentage": 100}
    assert calls.export_limit == {"exportLimitEnabled": 0, "percentage": 100}
    assert client.export_limit_setting[sn] == (False, 100.0)
    assert any("export limit disabled before exporting (it was enabled at 0%)" in message for message in client.log_messages)
    # Disabled now: the same plan sends nothing more, and the limit is never set back
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 4


def test_growatt_enabled_export_limit_at_100_is_not_open():
    """Enabled at 100% still held a live SPH's battery export back, so it is disabled before an export too."""
    client, sn, calls = _closed_export_client()
    client.export_limit_setting[sn] = (True, 100.0)
    calls.export_limit = {"exportLimitEnabled": 1, "percentage": 100}
    assert run_async_local(client.apply_schedule(sn))
    assert calls.export_limit == {"exportLimitEnabled": 0, "percentage": 100}


def test_growatt_disabled_export_limit_confirms_whatever_percentage_it_reads():
    """A device that reads a disabled limit back at 0% rather than the 100% written has still disabled it: confirmed once, not retried."""
    client, sn, calls = _closed_export_client()
    calls.disabled_percentage = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls].count(GROWATT_SET_EXPORT_LIMIT) == 1
    assert client.export_limit_setting[sn] == (False, 0.0)
    assert sn in client.control_enabled
    assert not any("could not confirm the export limit" in message for message in client.log_messages)
    run_async_local(client.publish_data())
    assert client.published["sensor.predbat_growatt_sph123_export_limit"]["state"] == GROWATT_EXPORT_LIMIT_NONE_W


def test_growatt_table_without_export_leaves_the_export_limit():
    """No export never touches the export limit; an unread one is read first and written only if enabled."""
    client, sn, calls = _closed_export_client()
    client.local_schedule[sn]["export"]["enable"] = False
    assert run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert GROWATT_SET_EXPORT_LIMIT not in calls.reads
    # Nor does an enabled export window outside its time
    client, sn, calls = _closed_export_client()
    client.fixed_now = client.fixed_now.replace(hour=12)
    assert run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert GROWATT_SET_TIMED_COMMAND not in [call[1] for call in calls]

    # Unread and actually disabled: read, found open, left exactly as it is
    client, sn, calls = _closed_export_client()
    client.export_limit_setting.pop(sn)
    calls.export_limit = {"exportLimitEnabled": 0, "percentage": 0}
    assert run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT in calls.reads
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert calls.export_limit == {"exportLimitEnabled": 0, "percentage": 0}
    assert client.export_limit_setting[sn] == (False, 0.0)

    # Unread and at 0%: read, then disabled
    client, sn, calls = _closed_export_client()
    client.export_limit_setting.pop(sn)
    assert run_async_local(client.apply_schedule(sn))
    assert calls.reads[0] == GROWATT_SET_ENABLE_CONTROL
    assert GROWATT_SET_EXPORT_LIMIT in calls.reads
    assert calls.export_limit == {"exportLimitEnabled": 0, "percentage": 100}


def test_growatt_unreadable_export_limit_is_never_written_blind():
    """An unread limit whose read fails is not written; the command still goes out and the change is retried later, reading first."""
    client, sn, calls = _closed_export_client()
    client.export_limit_setting.pop(sn)
    calls.export_limit = {"exportLimitEnabled": 0, "percentage": 0}
    calls.fail_export_limit_read = True
    assert run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert calls[-1][1] == GROWATT_SET_TIMED_COMMAND
    assert calls.export_limit == {"exportLimitEnabled": 0, "percentage": 0}
    assert sn in client.export_limit_read_failed
    assert not client.tier_expired("export_open:{}".format(sn), GROWATT_EXPORT_OPEN_RETRY)
    assert any("could not read the export limit before raising it" in message for message in client.log_messages)

    # Once the read works, a disabled limit is left exactly as it is
    calls.fail_export_limit_read = False
    client._tier_refreshed.pop("export_open:{}".format(sn))
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_EXPORT_LIMIT not in [call[1] for call in calls]
    assert client.export_limit_setting[sn] == (False, 0.0)


def test_growatt_repeated_unknown_writes_reclaim_enable_control():
    """A device that dropped enable_control and refuses reads too is sent enable_control again from the second unknown write."""
    client, sn, calls = _closed_export_client()
    client.local_schedule[sn]["export"]["enable"] = False
    client.control_enabled.add(sn)
    client.control_claimed.add(sn)
    calls.fail_reads = True
    # First unknown outcome: enable_control is still trusted
    assert not run_async_local(client.apply_schedule(sn))
    assert GROWATT_SET_ENABLE_CONTROL not in [call[1] for call in calls]
    assert sn in client.control_enabled
    # Second: no longer trusted
    client.write_retry_at[sn] = 0
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert sn not in client.control_enabled
    # So the next attempt claims control - even though the read-back now shows the table applied,
    # since a device at enable_control 0 holds a table without acting on it
    written = len(calls)
    calls.fail_reads = False
    calls.enable = 0
    client.write_retry_at[sn] = 0
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls[written:]] == [GROWATT_SET_ENABLE_CONTROL]
    assert calls.enable == 1
    assert sn in client.control_enabled


def test_growatt_corrupt_saved_state_does_not_break_restore():
    """Fields of the wrong type are skipped, the rest is restored, and a bad file does not fail every run."""
    store = FakeStorage()
    store.data[("growatt", "control")] = {
        "applied_slots": {"SPH123": [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]},
        "control_claimed": ["SPH123"],
        "control_enabled": "SPH123",
        "write_failures": {"SPH123": "nan"},
        "write_retry_until": {"SPH123": "soon"},
        "export_limit_setting": {"SPH123": "open", "OTHER": [True]},
        "unverified_slots": ["not", "a", "dict"],
        "tiers": {"release:SPH123": "x"},
    }
    client, sn = _ready_client(store=store)
    client.export_limit_setting.pop(sn)
    run_async_local(client.restore_state())
    assert client._state_restored
    assert client.applied_slots[sn] == [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    assert client.control_claimed == {sn}
    assert client.control_enabled == set()
    assert client.write_failures == {}
    assert client.write_retry_at == {}
    assert client.export_limit_setting == {}
    assert client.unverified_slots == {}
    assert "release:{}".format(sn) not in client._tier_refreshed

    # Something unforeseen still leaves the component restored rather than failing every run
    client, sn = _ready_client(store=store)
    client._restore_state_from = MagicMock(side_effect=RuntimeError("bad"))
    run_async_local(client.restore_state())
    assert client._state_restored
    assert any("could not restore part of the saved control state" in message for message in client.log_messages)


def test_growatt_export_limit_waits_for_enable_control():
    """A device that will not take enable_control 1 is sent neither the export limit, the table nor the command."""
    client, sn, calls = _closed_export_client()
    calls.refuse_enable_control = True
    assert not run_async_local(client.apply_schedule(sn))
    assert set(call[1] for call in calls) == {GROWATT_SET_ENABLE_CONTROL}
    assert calls.export_limit == {"exportLimitEnabled": 1, "percentage": 0}
    assert client.export_command == {}

    # Same with a table the device already holds and a command running: only the limit was pending
    client, sn, calls = _closed_export_client()
    assert run_async_local(client.apply_schedule(sn))
    client.export_limit_setting[sn] = (True, 0.0)
    # The device dropped enable_control by itself, as a live SPH did, and now refuses it
    client.control_enabled.discard(sn)
    calls.enable = 0
    calls.refuse_enable_control = True
    written = len(calls)
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert set(call[1] for call in calls[written:]) == {GROWATT_SET_ENABLE_CONTROL}


def test_growatt_unchanged_table_opens_an_export_limit_found_closed():
    """A limit set back to 0% (in the Growatt app, say) is disabled again without rewriting the table or a running command."""
    client, sn, calls = _closed_export_client()
    assert run_async_local(client.apply_schedule(sn))
    written = len(calls)
    client.export_limit_setting[sn] = (True, 0.0)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls[written:]] == [GROWATT_SET_EXPORT_LIMIT]


def test_growatt_unconfirmed_export_limit_still_sends_the_command_and_backs_off():
    """A refused export limit change is logged and retried after GROWATT_EXPORT_OPEN_RETRY minutes; the command goes out regardless."""
    client, sn, calls = _closed_export_client()
    calls.refuse_export_limit = True
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls].count(GROWATT_SET_EXPORT_LIMIT) == GROWATT_WRITE_ATTEMPTS
    assert calls[-1][1] == GROWATT_SET_TIMED_COMMAND
    assert client.export_limit_setting[sn] == (True, 0.0)
    assert any("could not confirm the export limit was disabled" in message for message in client.log_messages)
    # Within the back-off nothing is sent for an unchanged plan
    written = len(calls)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == written
    # After it, the change is tried again
    calls.refuse_export_limit = False
    client._tier_refreshed["export_open:{}".format(sn)] = time.time() - (GROWATT_EXPORT_OPEN_RETRY + 1) * 60
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    # The refused change also stopped trusting enable_control, so it is claimed again first
    assert [call[1] for call in calls[written:]] == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_EXPORT_LIMIT]
    assert client.export_limit_setting[sn] == (False, 100.0)


def test_growatt_export_limit_that_stays_enabled_is_taken_as_locked():
    """A limit read back still enabled GROWATT_EXPORT_OPEN_ATTEMPTS times is locked: published as the limit, never retried, until a read finds it changed."""
    sensor_name = "sensor.predbat_growatt_sph123_export_limit"
    client, sn, calls = _closed_export_client()
    # Answers success but keeps the limit, so every read-back is a mismatch
    calls.refuse_export_limit = True
    for attempt in range(GROWATT_EXPORT_OPEN_ATTEMPTS):
        client._tier_refreshed.pop("export_open:{}".format(sn), None)
        client.last_write_time[sn] = 0
        run_async_local(client.apply_schedule(sn))
        assert client.export_open_failures[sn] == attempt + 1
    assert sn in client.export_limit_locked
    assert any("looks locked" in message for message in client.log_messages)
    run_async_local(client.publish_data())
    assert client.published[sensor_name]["state"] == 0
    # Locked: not tried again, however long it waits
    written = [call[1] for call in calls].count(GROWATT_SET_EXPORT_LIMIT)
    client._tier_refreshed.pop("export_open:{}".format(sn), None)
    client.last_write_time[sn] = 0
    run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls].count(GROWATT_SET_EXPORT_LIMIT) == written
    # The lock survives a restart
    store = FakeStorage()
    client._store = store
    run_async_local(client.save_state())
    restored = MockGrowatt(store=store)
    run_async_local(restored.restore_state())
    assert restored.export_limit_locked == {sn}
    assert restored.export_open_failures == {sn: GROWATT_EXPORT_OPEN_ATTEMPTS}

    # A read finding the setting changed (in the Growatt app, say) clears the lock, so it is tried again
    calls.export_limit = {"exportLimitEnabled": 1, "percentage": 50}
    client.last_write_time[sn] = 0
    assert run_async_local(client.refresh_export_limit(sn))
    assert sn not in client.export_limit_locked and sn not in client.export_open_failures
    calls.refuse_export_limit = False
    client._tier_refreshed.pop("export_open:{}".format(sn), None)
    client.last_write_time[sn] = 0
    run_async_local(client.apply_schedule(sn))
    assert client.export_limit_setting[sn] == (False, 100.0)
    run_async_local(client.publish_data())
    assert client.published[sensor_name]["state"] == GROWATT_EXPORT_LIMIT_NONE_W


def test_growatt_unreadable_export_limit_change_is_never_taken_as_locked():
    """A device whose read-backs fail is only unreachable, not locked: it is retried every GROWATT_EXPORT_OPEN_RETRY minutes."""
    client, sn, calls = _closed_export_client()
    calls.fail_export_limit_read = True
    for _ in range(GROWATT_EXPORT_OPEN_ATTEMPTS + 1):
        client._tier_refreshed.pop("export_open:{}".format(sn), None)
        client.last_write_time[sn] = 0
        run_async_local(client.apply_schedule(sn))
    assert sn not in client.export_limit_locked
    assert client.export_open_failures.get(sn, 0) == 0


def _exporting_client(store=None):
    """A ready client in control, inside the 17:00-19:00 export window, with the export limit disabled."""
    client, sn = _ready_client(store=store)
    client.local_schedule[sn] = _schedule()
    client.fixed_now = client.fixed_now.replace(hour=17, minute=30)
    client.control_enabled.add(sn)
    client.control_claimed.add(sn)
    client.applied_slots[sn] = client.build_time_slots(sn, client.local_schedule[sn])
    calls = _recording_dispatch(client, enable=1)
    calls.export_limit = {"exportLimitEnabled": 0, "percentage": 100}
    return client, sn, calls


def test_growatt_export_command_lifecycle():
    """An export window is a timed command: sent once, renewed before it runs out, and stopped when the window ends."""
    client, sn, calls = _exporting_client()
    with patch("growatt.time.time", return_value=1_000_000):
        assert run_async_local(client.apply_schedule(sn))
    # 1000 W of a 5000 W battery, for GROWATT_EXPORT_COMMAND_MINUTES of the 90 minutes left
    assert calls == [(sn, GROWATT_SET_TIMED_COMMAND, {"duration": GROWATT_EXPORT_COMMAND_MINUTES, "percentage": 20, "type": "dischargeCommand"})]
    assert client.export_command[sn] == {"percentage": 20, "until": 1_000_000 + GROWATT_EXPORT_COMMAND_MINUTES * 60}
    assert any("export command sent: discharge at 20% for 10 minute(s)" in message for message in client.log_messages)

    # Running, with more than GROWATT_EXPORT_COMMAND_RENEW minutes left: nothing is sent
    client.fixed_now = client.fixed_now.replace(minute=35)
    client.last_write_time[sn] = 0
    with patch("growatt.time.time", return_value=1_000_000 + 5 * 60):
        assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 1
    # Four minutes left: renewed for another ten
    client.fixed_now = client.fixed_now.replace(minute=36)
    with patch("growatt.time.time", return_value=1_000_000 + 6 * 60):
        assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 2
    assert client.export_command[sn]["until"] == 1_000_000 + 16 * 60

    # A new export power is sent straight away
    client.local_schedule[sn]["export"]["power"] = 2500
    client.last_write_time[sn] = 0
    with patch("growatt.time.time", return_value=1_000_000 + 7 * 60):
        assert run_async_local(client.apply_schedule(sn))
    assert calls[-1][2]["percentage"] == 50

    # The window ends early (the plan moved its end): the command is stopped
    client.local_schedule[sn]["export"]["end"] = "17:30:00"
    client.last_write_time[sn] = 0
    with patch("growatt.time.time", return_value=1_000_000 + 8 * 60):
        assert run_async_local(client.apply_schedule(sn))
    assert calls[-1] == (sn, GROWATT_SET_TIMED_COMMAND, GROWATT_STOP_COMMAND)
    assert client.export_command == {}
    assert calls.timed["remotePowerControlEnable"] == 0
    assert any("export command stopped" in message for message in client.log_messages)
    # Nothing more to stop
    sent = len(calls)
    client.last_write_time[sn] = 0
    with patch("growatt.time.time", return_value=1_000_000 + 9 * 60):
        assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == sent


def test_growatt_export_command_fits_the_window():
    """A window ending sooner than GROWATT_EXPORT_COMMAND_MINUTES gets a shorter command, not renewed past its end."""
    client, sn, calls = _exporting_client()
    client.fixed_now = client.fixed_now.replace(hour=18, minute=57)
    with patch("growatt.time.time", return_value=1_000_000):
        assert run_async_local(client.apply_schedule(sn))
    assert calls[-1][2]["duration"] == 3
    client.fixed_now = client.fixed_now.replace(minute=58)
    client.last_write_time[sn] = 0
    with patch("growatt.time.time", return_value=1_000_000 + 60):
        assert run_async_local(client.apply_schedule(sn))
    assert len(calls) == 1


def test_growatt_expired_export_command_needs_no_stop():
    """A command that has run out on its own is forgotten without a stop being sent."""
    client, sn, calls = _exporting_client()
    client.export_command[sn] = {"percentage": 20, "until": 1_000_000}
    client.fixed_now = client.fixed_now.replace(hour=20)
    with patch("growatt.time.time", return_value=1_000_000 + 1):
        assert run_async_local(client.apply_schedule(sn))
    assert calls == []
    assert client.export_command == {}


def test_growatt_unconfirmed_export_command_is_retried():
    """A command the device does not take is not recorded as running, and is sent again once its back-off has passed."""
    client, sn, calls = _exporting_client()
    calls.refuse_timed = True
    assert not run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_TIMED_COMMAND] * GROWATT_WRITE_ATTEMPTS
    assert client.export_command == {}
    # The device answered with no command running: a mismatch, so control is claimed again first
    assert sn not in client.control_enabled
    assert any("export command not confirmed" in message and "retrying in 1 minute(s)" in message for message in client.log_messages)
    # Within the back-off the same command is not sent again
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert len(calls) == GROWATT_WRITE_ATTEMPTS
    calls.refuse_timed = False
    client.export_retry_at[sn] = (20, 0)
    client.last_write_time[sn] = 0
    assert run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls[GROWATT_WRITE_ATTEMPTS:]] == [GROWATT_SET_ENABLE_CONTROL, GROWATT_SET_TIMED_COMMAND]
    assert client.export_command[sn]["percentage"] == 20
    assert client.export_failures == {} and client.export_retry_at == {}

    # A stop that is not confirmed keeps the command known, so it is stopped on a later run
    client.fixed_now = client.fixed_now.replace(hour=19, minute=30)
    calls.refuse_timed = True
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert sn in client.export_command
    assert any("export command stop not confirmed" in message for message in client.log_messages)


def test_growatt_failing_export_command_backs_off():
    """A device refusing the command - or enable_control for it - backs off 1, 2, 4, 8, then GROWATT_WRITE_BACKOFF_MAX minutes; a changed command is sent straight away."""
    client, sn, calls = _exporting_client()
    calls.refuse_timed = True
    waits = []
    for _ in range(6):
        if sn in client.export_retry_at:
            client.export_retry_at[sn] = (client.export_retry_at[sn][0], 0)
        client.last_write_time[sn] = 0
        with patch("growatt.time.monotonic", return_value=5000):
            assert not run_async_local(client.apply_schedule(sn))
        waits.append(round((client.export_retry_at[sn][1] - 5000) / 60))
    assert waits == [1, 2, 4, 8, GROWATT_WRITE_BACKOFF_MAX, GROWATT_WRITE_BACKOFF_MAX]
    # A new export power is not held back by the old command's back-off
    sent = len(calls)
    client.local_schedule[sn]["export"]["power"] = 2500
    client.last_write_time[sn] = 0
    with patch("growatt.time.monotonic", return_value=5000):
        assert not run_async_local(client.apply_schedule(sn))
    assert [call[2]["percentage"] for call in calls[sent:] if call[1] == GROWATT_SET_TIMED_COMMAND][0] == 50

    # A device refusing enable_control for the command backs off too, rather than retrying every run
    client, sn, calls = _exporting_client()
    client.control_enabled.discard(sn)
    calls.enable = 0
    calls.refuse_enable_control = True
    assert not run_async_local(client.apply_schedule(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_ENABLE_CONTROL] * GROWATT_WRITE_ATTEMPTS
    assert any("could not confirm enable_control 1 for the export command" in message and "retrying in 1 minute(s)" in message for message in client.log_messages)
    client.last_write_time[sn] = 0
    assert not run_async_local(client.apply_schedule(sn))
    assert len(calls) == GROWATT_WRITE_ATTEMPTS


def test_growatt_export_command_survives_restart():
    """A running command is restored, so a restart mid-window neither re-sends it nor forgets to stop it."""
    store = FakeStorage()
    first, sn, _ = _exporting_client(store=store)
    assert run_async_local(first.apply_schedule(sn))
    running = dict(first.export_command[sn])

    second, _ = _ready_client(store=store)
    run_async_local(second.restore_state())
    assert second.export_command[sn] == running
    second.local_schedule[sn] = _schedule()
    second.fixed_now = first.fixed_now
    calls = _recording_dispatch(second, enable=1)
    assert run_async_local(second.apply_schedule(sn))
    assert calls == []
    # Read-only after the restart: the restored command is stopped before the table is cleared
    second.state["switch.predbat_set_read_only"] = "on"
    second.last_write_time[sn] = 0
    assert run_async_local(second.release_control(sn))
    assert [call[1] for call in calls] == [GROWATT_SET_TIMED_COMMAND, GROWATT_SET_TIME_SLOTS]
    assert second.export_command == {}


def test_growatt_release_waits_for_the_export_command_stop():
    """A release whose stop is not confirmed leaves the table and control in place, and backs off like a refused release."""
    client, sn, calls = _exporting_client()
    assert run_async_local(client.apply_schedule(sn))
    calls.refuse_timed = True
    client.last_write_time[sn] = 0
    assert not run_async_local(client.release_control(sn))
    assert GROWATT_SET_TIME_SLOTS not in [call[1] for call in calls]
    assert client.control_claimed == {sn}
    assert sn in client.export_command
    assert not client.tier_expired("release:{}".format(sn), 10)
    assert any("could not confirm its export command was stopped" in message for message in client.log_messages)


def test_growatt_timed_command_helpers():
    """The command payload, its read-back parser and the local window clock."""
    assert export_command_payload(10, 100) == {"duration": 10, "percentage": 100, "type": "dischargeCommand"}
    assert export_command_payload(3, 0)["percentage"] == 1
    assert export_command_payload(3, 150)["percentage"] == 100
    live_running = {"duration": 10, "percentage": -100, "acChargingEnabled": 0, "remotePowerControlEnable": 1}
    live_stopped = {"duration": 0, "percentage": -100, "acChargingEnabled": 0, "remotePowerControlEnable": 0}
    assert parse_timed_command(live_running) == (True, 10, -100)
    assert parse_timed_command(live_stopped) == (False, 0, -100)
    assert parse_timed_command(json.dumps(live_running)) == (True, 10, -100)
    assert parse_timed_command({"value": live_running}) == (True, 10, -100)
    for unknown in (None, "", "not json", 5, {"duration": 10}, {"remotePowerControlEnable": "x", "duration": 1, "percentage": 1}):
        assert parse_timed_command(unknown) is None, unknown

    london = pytz.timezone("Europe/London")
    at = lambda hour, minute, second=0: london.localize(datetime(2026, 1, 15, hour, minute, second))
    assert local_window_minutes_left("17:00:00", "19:00:00", at(17, 30)) == 90
    assert local_window_minutes_left("17:00:00", "19:00:00", at(16, 59)) == 0
    assert local_window_minutes_left("17:00:00", "19:00:00", at(19, 0)) == 0
    assert local_window_minutes_left("17:00:00", "19:00:00", at(18, 59, 45)) == 1
    # Over midnight, either side of it
    assert local_window_minutes_left("23:30:00", "01:00:00", at(23, 45)) == 75
    assert local_window_minutes_left("23:30:00", "01:00:00", at(0, 30)) == 30
    assert local_window_minutes_left("23:30:00", "01:00:00", at(12, 0)) == 0
    assert local_window_minutes_left("00:00:00", "00:00:00", at(12, 0)) == 0
    assert local_window_minutes_left("bad", "01:00:00", at(0, 30)) == 0


def test_growatt_read_only_never_touches_the_export_limit():
    """While read-only, an exporting plan neither raises the export limit nor writes a table."""
    client, sn, calls = _closed_export_client()
    client.state["switch.predbat_set_read_only"] = "on"
    assert not run_async_local(client.apply_schedule(sn))
    assert calls == []


def test_growatt_soc_cutoffs_are_published():
    """The inverter's discharge and backup cut-off SoCs from getDeviceInfo are published as % sensors."""
    client, sn = _ready_client()
    client.device_detail[sn].update({"dischargeCutOffSOC": 100, "backupCutOffSOC": 0})
    run_async_local(client.publish_data())
    cutoff = client.published["sensor.predbat_growatt_sph123_discharge_cutoff_soc"]
    assert cutoff["state"] == 100.0
    assert cutoff["attributes"]["unit_of_measurement"] == "%"
    assert client.published["sensor.predbat_growatt_sph123_backup_cutoff_soc"]["state"] == 0.0
    # Not reported: not published
    client, sn = _ready_client()
    client.device_detail[sn].pop("dischargeCutOffSOC")
    run_async_local(client.publish_data())
    assert "sensor.predbat_growatt_sph123_discharge_cutoff_soc" not in client.published
    assert "sensor.predbat_growatt_sph123_backup_cutoff_soc" not in client.published


def test_growatt_request_auth_and_transport_failures():
    """_request gates on the OAuth state before sending, and reports a latched failure, a missing token, an HTTP error and a non-numeric code."""
    # A latched OAuth failure stops the request before anything is sent
    client = MockGrowatt()
    client.oauth_failed = True
    client.oauth_failed_reason = "needs_reauth"
    client.http_session = lambda **kwargs: _ScriptedStatusSession([])
    code, data = run_async_local(client._request("device_info", {"deviceSn": "SPH123"}))
    assert code == -1 and data is None
    assert client.last_api_error == "OAuth token refresh failed"

    # With no access token, even a passing token check cannot send
    client = MockGrowatt()
    client.access_token = None
    client.http_session = lambda **kwargs: _ScriptedStatusSession([])
    code, _ = run_async_local(client._post("device_info", {"deviceSn": "SPH123"}))
    assert code == -1
    assert client.last_api_error == "No OAuth access token"

    # An HTTP error is retried GROWATT_RETRIES times, with growing sleeps between them, then reported
    client = MockGrowatt()
    client.http_session = lambda **kwargs: _ScriptedStatusSession([(500, {})] * 3)
    with patch("growatt.asyncio.sleep", new=AsyncMock()) as fake_sleep:
        code, _ = run_async_local(client._post("device_info", {"deviceSn": "SPH123"}))
    assert code == -1
    assert client.last_api_error == "HTTP 500"
    assert fake_sleep.call_count == 2

    # A non-numeric response code is taken as -1 and described as unknown
    client = MockGrowatt()
    session = _ScriptedStatusSession([(200, {"code": "abc", "message": ""})])
    client.http_session = lambda **kwargs: session
    code, _ = run_async_local(client._post("device_info", {"deviceSn": "SPH123"}))
    assert code == -1
    assert client.last_api_error == "Unknown Growatt response code -1"

    # A non-OAuth auth method never needs a refresh
    client = MockGrowatt()
    client.initialize(key="api-key", auth_method="app_credentials", token_expires_at=None, api_delay=0)
    assert client._token_needs_refresh() is False


def test_growatt_request_reauth_on_401_and_invalid_token():
    """A 401 and a token-invalid answer each trigger exactly one refresh and one retry, with the fresh token."""
    refreshed = {"success": True, "access_token": "fresh-token", "expires_at": "2099-01-01T00:00:00Z"}
    for first in ((401, {}), (200, {"code": 2, "message": "Token is invalid"})):
        client = MockGrowatt()
        provider = AsyncMock(return_value=refreshed)
        client.base.oauth_refresh_provider = provider
        session = _ScriptedStatusSession([first, (200, {"code": 0, "data": None})])
        client.http_session = lambda **kwargs: session
        code, _ = run_async_local(client._request("device_info", {"deviceSn": "SPH123"}))
        assert code == 0, first
        assert client.access_token == "fresh-token"
        assert provider.await_count == 1


def test_growatt_device_list_filter_and_malformed_items():
    """get_device_list skips items that are not devices and serials the configured filter excludes."""
    client = MockGrowatt()
    client.inverter_sn_filter = ["SPH123"]
    client.http_session = lambda **kwargs: _ScriptedStatusSession([(200, {"code": 0, "data": ["not-a-dict", {"noSn": 1}, {"deviceSn": "SPH123"}, {"deviceSn": "OTHER"}]})])
    found = run_async_local(client.get_device_list())
    assert found == ["SPH123"]
    assert client.device_list == ["SPH123"]
    assert client.discovery_ok is True


def test_growatt_refresh_static_no_devices_and_missing_battery():
    """refresh_static reports an empty account both ways, sleeps between devices when asked, and drops a device with no battery."""
    # An empty account, no filter configured
    client = MockGrowatt()
    client.http_session = lambda **kwargs: _ScriptedStatusSession([(200, {"code": 0, "data": []})])
    assert not run_async_local(client.refresh_static())
    assert any("found no authorised devices" in message for message in client.log_messages)

    # An empty account with a filter configured
    client = MockGrowatt()
    client.inverter_sn_filter = ["SPH123"]
    client.http_session = lambda **kwargs: _ScriptedStatusSession([(200, {"code": 0, "data": []})])
    assert not run_async_local(client.refresh_static())
    assert any("matched no authorised battery inverter" in message for message in client.log_messages)

    # A device reporting no battery is not registered
    client = MockGrowatt()
    session = _ScriptedStatusSession([(200, {"code": 0, "data": [{"deviceSn": "SPH1"}]}), (200, {"code": 0, "data": {"model": "SPA 3000", "existBattery": False}})])
    client.http_session = lambda **kwargs: session
    assert not run_async_local(client.refresh_static())
    assert any("has no battery and will not be registered" in message for message in client.log_messages)
    assert client.device_list == []

    # The gap between devices is slept when an api delay is configured
    client = MockGrowatt()
    client.api_delay = 0.25
    info = {"code": 0, "data": {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True}}
    session = _ScriptedStatusSession([(200, {"code": 0, "data": [{"deviceSn": "SPH1"}, {"deviceSn": "SPH2"}]}), (200, info), (200, info)])
    client.http_session = lambda **kwargs: session
    with patch("growatt.asyncio.sleep", new=AsyncMock()) as fake_sleep:
        assert run_async_local(client.refresh_static())
    fake_sleep.assert_awaited_once_with(0.25)


def test_growatt_refresh_live_delay_and_unusable_telemetry():
    """refresh_live sleeps between devices when asked and warns for one that reports nothing usable."""
    client = MockGrowatt()
    client.device_list = ["SPH1", "SPH2"]
    client.api_delay = 0.25
    session = _ScriptedStatusSession([(200, {"code": 0, "data": {"soc": 50}}), (200, {"code": 0, "data": {}})])
    client.http_session = lambda **kwargs: session
    with patch("growatt.asyncio.sleep", new=AsyncMock()) as fake_sleep:
        assert run_async_local(client.refresh_live())
    fake_sleep.assert_awaited_once_with(0.25)
    assert "SPH1" in client.telemetry_time
    assert "SPH2" not in client.telemetry_time
    assert any("SPH2 returned no usable telemetry" in message for message in client.log_messages)


def test_growatt_export_limit_read_back_paths():
    """A read-back that cannot be understood is flagged for a sooner retry, and an enabled limit of an unrated inverter logs without a wattage."""
    # The read succeeds but the answer is not understood
    client, sn = _ready_client()
    client.read_dispatch_retry = AsyncMock(return_value=(True, {"unexpected": True}))
    assert not run_async_local(client.refresh_export_limit(sn))
    assert sn in client.export_limit_read_failed
    assert any("read-back was not understood" in message for message in client.log_messages)

    # An enabled limit of an inverter with no usable rating logs without a wattage
    client, sn = _ready_client()
    client.device_detail[sn].pop("nominalPower")
    client.read_dispatch_retry = AsyncMock(return_value=(True, {"exportLimitEnabled": 1, "percentage": 50}))
    assert run_async_local(client.refresh_export_limit(sn))
    assert client.export_limit_setting[sn] == (True, 50.0)
    assert any("export limit is enabled at 50%; Predbat disables" in message for message in client.log_messages)


def test_growatt_battery_rate_max_override():
    """A configured battery_rate_max replaces the device's own ratings."""
    client = MockGrowatt()
    client.initialize(key="access-token", auth_method="oauth", token_expires_at=(datetime.now(pytz.utc) + timedelta(days=1)).isoformat(), battery_rate_max=3000, api_delay=0)
    assert client.battery_rate_max("SPH1") == 3000.0


def test_growatt_automatic_config_gates():
    """automatic_config binds nothing with no devices, and skips the PV arguments when PV is ignored."""
    client = MockGrowatt()
    run_async_local(client.automatic_config())
    assert "inverter_type" not in client.base.args

    client, sn = _ready_client(automatic=True)
    client.automatic_ignore_pv = True
    legacy = client._legacy_bindings()
    assert "pv_power" not in legacy
    assert "pv_today" not in legacy
    assert "load_today" in legacy


def test_growatt_control_event_helpers():
    """The entity helpers resolve a serial, coerce a switch value and update the local schedule."""
    client, sn = _ready_client()
    assert client._sn_from_entity("select.unknown_thing") is None
    assert GrowattAPI._to_bool(True) is True
    assert GrowattAPI._to_bool("off") is False
    assert GrowattAPI._to_bool("toggle", current=True) is False
    assert GrowattAPI._to_bool("nonsense", current=True) is True

    client.update_local_schedule(sn, "select.predbat_growatt_sph123_battery_schedule_charge_start_time", "02:00:00")
    client.update_local_schedule(sn, "number.predbat_growatt_sph123_battery_schedule_charge_soc", "75")
    client.update_local_schedule(sn, "switch.predbat_growatt_sph123_battery_schedule_charge_enable", "on")
    client.update_local_schedule(sn, "switch.predbat_growatt_sph123_battery_schedule_charge_enable", "toggle")
    client.update_local_schedule(sn, "select.predbat_growatt_sph123_battery_schedule_mystery", "x")
    schedule = client.local_schedule[sn]
    assert schedule["charge"]["start"] == "02:00:00"
    assert schedule["charge"]["soc"] == 75
    assert schedule["charge"]["enable"] is False

    run_async_local(client.number_event("number.predbat_growatt_sph123_battery_schedule_charge_soc", "60"))
    assert client.local_schedule[sn]["charge"]["soc"] == 60
    assert client.published["number.predbat_growatt_sph123_battery_schedule_charge_soc"]["state"] == 60
    run_async_local(client.select_event("select.predbat_growatt_sph123_battery_schedule_charge_start_time", "03:00:00"))
    assert client.local_schedule[sn]["charge"]["start"] == "03:00:00"

    client.log_messages.clear()
    run_async_local(client.switch_event("switch.unknown_entity", "turn_on"))
    assert any("could not resolve a device" in message for message in client.log_messages)


def test_growatt_gate_reasons_and_unrated_device():
    """The SoC gate explains itself, the clock is the component's own, and an unrated device gets no slots and no export command."""
    client, sn = _ready_client()
    client.device_values.pop(sn)
    assert client._gate_reason(sn, "charge", {"soc": 50}) is None
    client.device_values[sn] = {"soc": 50.0}
    assert client._gate_reason(sn, "charge", {"soc": 0}) == "charge target is not ready"
    assert client._gate_reason(sn, "export", {"soc": 60}) == "SoC 50.0% reached discharge floor 60%"

    now = GrowattAPI._now_local(client)
    assert abs((now - datetime.now(pytz.utc)).total_seconds()) < 5

    bare = MockGrowatt()
    bare.device_list = ["SPH1"]
    schedule = _schedule()
    assert bare.build_time_slots("SPH1", schedule) == []
    assert any("no battery power rating" in message for message in bare.log_messages)
    assert bare.export_command_target("SPH1", schedule) is None


def test_growatt_sleep_and_unreadable_readbacks():
    """The production sleep waits; a read-back that cannot be parsed never confirms anything."""
    client, sn = _ready_client()
    with patch("growatt.asyncio.sleep", new=AsyncMock()) as fake_sleep:
        run_async_local(GrowattAPI._sleep(client, 3))
        fake_sleep.assert_awaited_once_with(3)

    client.unverified_slots[sn] = [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]
    client.read_dispatch_retry = AsyncMock(return_value=(True, "not json"))
    assert not run_async_local(client._confirm_unverified(sn, client.unverified_slots[sn]))

    calls = _recording_dispatch(client)
    calls.refuse_timed = True
    calls.timed = {"duration": 0}
    assert not run_async_local(client._send_timed_command(sn, export_command_payload(10, 50), active=True))


def test_growatt_apply_slot_table_and_release_gates():
    """A serial with no schedule writes nothing, and pacing defers both a table write and a release."""
    client, sn = _ready_client()
    client.local_schedule[sn] = _schedule()
    client.control_active.add(sn)
    calls = _recording_dispatch(client)

    # No schedule for the serial: nothing is written
    assert not run_async_local(client._apply_slot_table("SPH999"))
    assert calls == []

    # Pacing defers the write
    client.last_write_time[sn] = time.monotonic()
    assert not run_async_local(client._apply_slot_table(sn))
    assert any("deferred" in message and "dispatch rate limit" in message for message in client.log_messages)

    # Pacing also defers a release
    client.control_claimed.add(sn)
    assert not run_async_local(client.release_control(sn))


def test_growatt_storage_failures_warn_and_continue():
    """A storage that raises neither kills a save nor pretends a restore happened."""

    class FailingStorage:
        """A Storage component that raises on every access."""

        async def load(self, module, name):
            """Raise, as a broken store would."""
            raise RuntimeError("storage down")

        async def save(self, module, name, payload, format="yaml", expiry=None, indent=None):
            """Raise, as a broken store would."""
            raise RuntimeError("storage down")

    client, sn = _ready_client(store=FailingStorage())
    run_async_local(client.save_state())
    assert any("could not save control state" in message for message in client.log_messages)
    run_async_local(client.restore_state())
    assert any("could not load control state" in message for message in client.log_messages)
    assert not client._state_restored


def test_growatt_restore_skips_malformed_export_command():
    """A saved export command of the wrong type is skipped; the valid one is restored."""
    client, sn = _ready_client()
    client._restore_state_from({"export_command": {sn: {"percentage": 50, "until": time.time() + 600}, "OTHER": "not-a-dict"}})
    assert set(client.export_command) == {sn}
    assert client.export_command[sn]["percentage"] == 50


def test_growatt_reconcile_control_gates():
    """Reconciling an inactive serial does nothing, and a failed apply is logged."""
    client, sn = _ready_client()
    client.apply_schedule = AsyncMock(return_value=True)
    run_async_local(client._reconcile_control(sn))
    client.apply_schedule.assert_not_awaited()

    client.control_active.add(sn)
    client.apply_schedule = AsyncMock(side_effect=RuntimeError("boom"))
    run_async_local(client._reconcile_control(sn))
    assert any("schedule apply failed" in message for message in client.log_messages)


def test_growatt_health_message_and_empty_discovery():
    """health_message names what is missing, and an empty device list builds no discovery."""
    client = MockGrowatt()
    client.access_token = None
    assert client.health_message() == "Growatt has no OAuth access token"
    client.access_token = "token"
    assert client.health_message() == "Growatt found no authorised battery inverter"
    assert client.build_discovery() is None
    client.device_list = ["SPH1"]
    assert client.health_message() is None
    assert client.build_discovery() is not None


def test_growatt_run_failure_paths():
    """run() stops on a dead OAuth token, survives a failed schedule read or control update, and defers startup after an empty first poll."""
    # A latched OAuth failure stops the run
    client, sn = _ready_client()
    client.oauth_failed = True
    client.oauth_failed_reason = "needs_reauth"
    assert not run_async_local(client.run(60, False))

    # A schedule read failure is logged and the run continues
    client, sn = _ready_client()
    client.refresh_discovery = MagicMock()
    client._tier_refreshed = {"static": time.time(), "live": time.time()}
    _recording_dispatch(client)
    client.local_schedule[sn] = _schedule()
    with patch.object(client, "get_schedule_settings_ha", new=AsyncMock(side_effect=RuntimeError("boom"))):
        assert run_async_local(client.run(60, False))
    assert any("schedule read failed" in message for message in client.log_messages)

    # A control update failure is logged and the run continues
    client, sn = _ready_client()
    client.refresh_discovery = MagicMock()
    client._tier_refreshed = {"static": time.time(), "live": time.time()}
    _recording_dispatch(client)
    client.control_active.add(sn)
    with patch.object(client, "_reconcile_control", new=AsyncMock(side_effect=RuntimeError("boom"))):
        assert run_async_local(client.run(60, False))
    assert any("control update failed" in message for message in client.log_messages)

    # An empty first telemetry poll defers startup
    client = MockGrowatt()
    client.refresh_discovery = MagicMock()
    session = _ScriptedStatusSession(
        [
            (200, {"code": 0, "data": [{"deviceSn": "SPH123"}]}),
            (200, {"code": 0, "data": {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True, "batteryCapacity": 10000, "batteryNominalPower": 5000}}),
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"value": [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]}}),
            (200, {"code": 0, "data": {"exportLimitEnabled": 0, "percentage": 0}}),
        ]
    )
    client.http_session = lambda **kwargs: session
    assert not run_async_local(client.run(0, True))
    assert any("first telemetry poll returned nothing" in message for message in client.log_messages)


def test_growatt_cli_print_device_handles_missing_telemetry():
    """The CLI device summary copes with a device that has no telemetry and no read-back yet."""
    client, sn = _ready_client()
    client.device_values.pop(sn)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        _cli_print_device(client, sn)
    text = output.getvalue()
    assert "no telemetry" in text
    assert "not read back" in text


def test_growatt_cli_client_builder_passes_overrides():
    """The CLI client builder forwards base_url and battery_rate_max, and leaves control off."""
    client = _build_cli_client(key="k", base_url="https://example.invalid/prod-api", battery_rate_max=4800, user_id="instance-1", trace=False)
    assert client.base_url == "https://example.invalid/prod-api"
    assert client.battery_rate_max_override == 4800.0
    assert client.control_enable is False
    assert client.base.args["user_id"] == "instance-1"


def test_growatt_cli_run_failure_branches():
    """The CLI explains each failed cycle: a dead OAuth token, an empty account, an empty first poll, and a write test on several devices."""

    # A latched OAuth failure
    async def dead_token(self):
        """Latch the OAuth failure, as a refused refresh does."""
        self.oauth_failed = True
        self.oauth_failed_reason = "needs_reauth"
        return False

    output = io.StringIO()
    with patch.object(GrowattAPI, "check_and_refresh_oauth_token", new=dead_token), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key="token", trace=False))
    assert "needs re-authorising" in output.getvalue()

    # An empty account
    calls = []
    output = io.StringIO()

    async def empty_account_post(self, endpoint_key, body=None):
        """Answer an account with no authorised devices."""
        calls.append(endpoint_key)
        if endpoint_key == "devices":
            return 0, []
        return -1, None

    with patch.object(GrowattAPI, "_post", new=empty_account_post), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", trace=False))
    assert "no authorised battery inverter found" in output.getvalue()

    # An empty first telemetry poll
    calls = []
    output = io.StringIO()

    async def empty_poll_post(self, endpoint_key, body=None):
        """Answer an empty device list, usable details, and telemetry with no SoC."""
        calls.append(endpoint_key)
        if endpoint_key == "devices":
            return 0, [{"deviceSn": "SPH123", "deviceType": "sph"}]
        if endpoint_key == "device_info":
            return 0, {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True, "batteryCapacity": 10000, "batteryNominalPower": 5000, "dischargeCutOffSOC": 10}
        if endpoint_key == "device_data":
            return 0, {"batPower": 0}
        if endpoint_key == "read_dispatch":
            return 0, {"value": [{"startTime": "01:00", "endTime": "03:00", "percentage": 50}]}
        return -1, None

    with patch.object(GrowattAPI, "_post", new=empty_poll_post), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", trace=False))
    assert "first telemetry poll came back empty" in output.getvalue()

    # A write test on several devices is refused
    calls = []
    output = io.StringIO()

    async def two_device_post(self, endpoint_key, body=None):
        """Answer two inverters."""
        calls.append(endpoint_key)
        if endpoint_key == "devices":
            return 0, [{"deviceSn": "SPH1", "deviceType": "sph"}, {"deviceSn": "SPH2", "deviceType": "sph"}]
        if endpoint_key == "device_info":
            return 0, {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True, "batteryCapacity": 10000, "batteryNominalPower": 5000, "dischargeCutOffSOC": 10}
        if endpoint_key == "device_data":
            return 0, {"soc": 55, "batPower": 0, "utcTime": "2026-11-11 20:00:00"}
        return -1, None

    with patch.object(GrowattAPI, "_post", new=two_device_post), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", write_test="charge", trace=False))
    assert "choose one with --serial" in output.getvalue()


def test_growatt_cli_write_test_runs_through_the_cli():
    """--write-test drives the one inverter end to end through the CLI and returns its verdict."""
    import tempfile

    device = FakeGrowattDevice(enable=0)
    far_future = datetime(2999, 1, 1, tzinfo=pytz.utc)

    async def post(self, endpoint_key, body=None):
        """Answer the read endpoints the CLI cycle uses, delegating the device's own endpoints."""
        if endpoint_key == "devices":
            return 0, [{"deviceSn": "SPH123", "deviceType": "sph"}]
        if endpoint_key == "device_info":
            return 0, {"model": "SPH 6000TL", "nominalPower": 6000, "existBattery": True, "batteryCapacity": 10000, "batteryNominalPower": 5000, "dischargeCutOffSOC": 10}
        return await device.post(endpoint_key, body)

    with tempfile.TemporaryDirectory() as tmp_dir:
        with (
            patch.object(GrowattAPI, "_post", new=post),
            patch("growatt.build_cli_test_slots", new=lambda scenario, now_utc, minutes, percentage: [{"startTime": "00:00", "endTime": "23:59", "percentage": 20}]),
            patch("growatt.cli_slot_end", new=lambda built_utc, slots: far_future),
            patch("growatt.asyncio.sleep", new=AsyncMock()),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            ok = run_async_local(growatt_cli_run(key="token", token_expires_at="2099-01-01T00:00:00Z", write_test="charge", minutes=2, settle_seconds=0, snapshot_dir=tmp_dir, trace=False))
    text = output.getvalue()
    assert ok, text
    assert "PASSED" in text
    assert device.enable == 0
    assert device.table == [dict(FakeGrowattDevice.UNUSED) for _ in range(16)]


def test_growatt_cli_read_helpers():
    """The CLI read helpers: a UTC timestamp parse, a failed telemetry poll, and an unparseable slot table."""
    assert _parse_utc_time("2026-11-11 21:06:37") == datetime(2026, 11, 11, 21, 6, 37, tzinfo=pytz.utc)
    assert _parse_utc_time("garbage") is None
    assert _parse_utc_time(None) is None

    client, sn = _ready_client()

    async def failing_post(endpoint_key, body=None):
        """Refuse every read."""
        return 18, None

    client._post = failing_post
    assert run_async_local(_cli_sample(client, sn)) == (None, None)

    client.read_dispatch_retry = AsyncMock(side_effect=[(True, 0), (False, None)])
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        assert run_async_local(_cli_read_baseline(client, sn)) == (None, None)
    assert "Could not read the slot table" in output.getvalue()


def test_growatt_write_test_refusals():
    """growatt_write_test refuses an unrated device, an enable_control that cannot be confirmed, and a slot that would cross UTC midnight."""
    import tempfile

    # No battery power rating: a power cannot become a percentage
    client = MockGrowatt()
    output = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp_dir, contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_write_test(client, "SPH1", ["charge"], 1000, 2, lambda prompt: True, tmp_dir))
    assert "reports no battery power rating" in output.getvalue()

    # enable_control 1 cannot be confirmed: nothing is written
    device = FakeGrowattDevice(enable=0)
    client, sn = _ready_client()
    client._post = device.post
    client.set_control_verified = AsyncMock(return_value=False)
    output = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp_dir, patch("growatt.asyncio.sleep", new=AsyncMock()), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_write_test(client, sn, ["charge"], 1000, 2, lambda prompt: True, tmp_dir, settle_seconds=0))
    assert "enable_control 1 could not be confirmed by read-back" in output.getvalue()
    assert device.writes() == []

    # Too close to UTC midnight for a slot that does not cross it: the test is skipped, not failed
    device = FakeGrowattDevice(enable=0)
    client, sn = _ready_client()
    client._post = device.post
    output = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp_dir, patch("growatt.asyncio.sleep", new=AsyncMock()), patch("growatt.build_cli_test_slots", new=lambda scenario, now_utc, minutes, percentage: None), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_write_test(client, sn, ["charge"], 1000, 2, lambda prompt: True, tmp_dir, settle_seconds=0))
    assert "too close to UTC midnight" in output.getvalue()
    assert "INCONCLUSIVE" in output.getvalue()


def test_growatt_write_test_unconfirmed_writes():
    """growatt_write_test reports and restores through every unconfirmed-write path: table, restore, final restore, slot ended and enable_control."""
    import tempfile

    far_future = datetime(2999, 1, 1, tzinfo=pytz.utc)
    fixed_slots = lambda scenario, now_utc, minutes, percentage: [{"startTime": "00:00", "endTime": "23:59", "percentage": 20}]

    # The table write is never confirmed: the scenario fails, the restore fails, and the finally block tries once more
    device = FakeGrowattDevice(enable=0)
    client, sn = _ready_client()
    client._post = device.post
    client.write_slots_verified = AsyncMock(return_value=False)
    output = io.StringIO()
    # A fixed slot, as on the real clock near UTC midnight no slot is built and nothing is written
    with tempfile.TemporaryDirectory() as tmp_dir, patch("growatt.asyncio.sleep", new=AsyncMock()), patch("growatt.build_cli_test_slots", new=fixed_slots), contextlib.redirect_stdout(output):
        assert not run_async_local(growatt_write_test(client, sn, ["charge"], 1000, 2, lambda prompt: True, tmp_dir, settle_seconds=0))
    text = output.getvalue()
    assert "could not be confirmed by read-back after 2 attempts" in text
    assert "restore after charge" in text
    assert "final slot table restore" in text

    # The slot has ended by the time the watch would run: watching stops, and the verdict is inconclusive
    device = FakeGrowattDevice(enable=1)
    client, sn = _ready_client()
    client._post = device.post
    output = io.StringIO()
    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        patch("growatt.asyncio.sleep", new=AsyncMock()),
        patch("growatt.build_cli_test_slots", new=fixed_slots),
        patch("growatt.cli_slot_end", new=lambda built_utc, slots: datetime(2000, 1, 1, tzinfo=pytz.utc)),
        contextlib.redirect_stdout(output),
    ):
        assert not run_async_local(growatt_write_test(client, sn, ["charge"], 1000, 2, lambda prompt: True, tmp_dir, settle_seconds=0))
    text = output.getvalue()
    assert "the slot has ended, so watching stops here" in text
    assert "INCONCLUSIVE" in text

    # The enable_control restore fails in the finally block
    device = FakeGrowattDevice(enable=0)
    client, sn = _ready_client()
    client._post = device.post

    def claim_only_enable_one(serial, value):
        """Accept the enable claim but refuse its disable, as a stuck control switch would."""
        if value == GROWATT_CONTROL_ON:
            device.enable = value
        return value == GROWATT_CONTROL_ON

    client.set_control_verified = AsyncMock(side_effect=claim_only_enable_one)
    output = io.StringIO()
    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        patch("growatt.asyncio.sleep", new=AsyncMock()),
        patch("growatt.build_cli_test_slots", new=fixed_slots),
        patch("growatt.cli_slot_end", new=lambda built_utc, slots: far_future),
        contextlib.redirect_stdout(output),
    ):
        assert not run_async_local(growatt_write_test(client, sn, ["charge"], 1000, 2, lambda prompt: True, tmp_dir, settle_seconds=0))
    text = output.getvalue()
    assert "restore enable_control: FAILED" in text
    assert "enable_control restore" in text


# ---------------------------------------------------------------------------
# Automatic configuration through the discovery coordinator
# ---------------------------------------------------------------------------

GROWATT_COORDINATOR_UNAVAILABLE = "Warn: Growatt: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"


def _apply_legacy(client):
    """Write client._legacy_bindings() with set_arg_auto as the previous automatic_config() did (export_limit with overwrite=False); return the bindings."""
    bindings = client._legacy_bindings()
    for setting, value in bindings.items():
        client.set_arg_auto(setting, value, overwrite=setting != "export_limit")
    return bindings


def _recording_opt_in(client, answer=True):
    """Replace client's opt-in and setters with recorders: (opt-in keyword dicts, refresh count list, set_arg calls)."""
    opt_ins, refreshes, writes = [], [], []

    def allow(**kwargs):
        """Record one opt-in and answer as the coordinator would."""
        opt_ins.append(kwargs)
        return answer

    client.allow_automatic_config = allow
    client.refresh_discovery = lambda: refreshes.append(1)
    client.set_arg = lambda *args, **kwargs: writes.append(args)
    client.set_arg_auto = lambda *args, **kwargs: writes.append(args)
    return opt_ins, refreshes, writes


def _two_device_client():
    """A ready client with a second device, SPH456, as the first; both report every energy counter."""
    client, sn = _ready_client(automatic=True)
    other = "SPH456"
    client.device_list = [sn, other]
    client.device_detail[other] = dict(client.device_detail[sn], deviceSn=other)
    client.device_values[other] = {"soc": 40.0}
    client.device_energy[other] = dict(client.device_energy[sn])
    client.export_limit_setting[other] = (False, 0.0)
    return client, sn, other


def _record_entities(client):
    """{serial: the entities its discovery record binds}."""
    return {record["hardware_ids"]["serial"]: record["entities"] for record in validated_inverters(client.build_discovery())}


def test_growatt_record_counters_all_or_none():
    """An energy counter is bound in the records only when every device reports it, as the previous configuration did."""
    client, sn, other = _two_device_client()
    del client.device_energy[other]["load_today"]
    entities = _record_entities(client)
    assert all("load_today" not in entities[serial] for serial in (sn, other)), entities
    assert all("import_today" in entities[serial] for serial in (sn, other)), entities


def test_growatt_record_counters_bound_once_every_device_reports():
    """The second device's load_today arrives a poll later: unbound in both records until then, bound in both after."""
    client, sn, other = _two_device_client()
    del client.device_energy[other]["load_today"]
    assert all("load_today" not in entities for entities in _record_entities(client).values())
    client.device_energy[other]["load_today"] = 3.0
    entities = _record_entities(client)
    assert all("load_today" in entities[serial] for serial in (sn, other)), entities


def test_growatt_automatic_config_opts_in():
    """automatic_config() opts in with _automatic_options(), files the report and writes nothing itself."""
    client, _ = _ready_client(automatic=True)
    opt_ins, refreshes, writes = _recording_opt_in(client)
    assert run_async_local(client.automatic_config()) is True
    assert opt_ins == [{"skip_settings": (), "keep_user_settings": ("export_limit",)}], opt_ins
    assert refreshes == [1] and writes == [], (refreshes, writes)
    client.automatic_ignore_pv = True
    assert client._automatic_options() == {"skip_settings": ("pv_today", "pv_power"), "keep_user_settings": ("export_limit",)}
    # No devices yet: nothing to opt in for, and no error
    empty = MockGrowatt(automatic=True)
    opt_ins, _, _ = _recording_opt_in(empty)
    assert run_async_local(empty.automatic_config()) is False and opt_ins == []


def test_growatt_no_coordinator_warns_once():
    """With no coordinator to opt in to, one Warn and False."""
    client, _ = _ready_client(automatic=True)
    _recording_opt_in(client, answer=False)
    assert run_async_local(client.automatic_config()) is False and run_async_local(client.automatic_config()) is False
    assert client.log_messages.count(GROWATT_COORDINATOR_UNAVAILABLE) == 1, client.log_messages


def test_growatt_run_asks_until_opted_in():
    """run() asks automatic_config() every cycle until it has opted in, then stops asking."""
    client, _ = _ready_client(automatic=True)
    client.refresh_discovery = MagicMock()
    client._tier_refreshed = {"static": time.time(), "live": time.time()}
    _recording_dispatch(client)
    client.automatic_config = AsyncMock(side_effect=[False, True])
    for seconds in (60, 120, 180):
        assert run_async_local(client.run(seconds, False))
    assert client.automatic_config.await_count == 2, client.automatic_config.await_count


def _growatt_site(devices=None, apps_yaml=None, ignore_pv=False, missing=None):
    """
    A real GrowattAPI on a MockBase with a real Coordinator (CoordinatorHarness), opted in as run() would: (base, client, log lines).

    devices: serials (default SPH123 and SPH456), each set up as _ready_client() sets SPH123 up. missing maps a serial to
    the energy counters or ratings ("battery_capacity") it does not report. apps_yaml is the snapshot (and the starting args).
    """
    import copy

    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    client = GrowattAPI(
        base,
        key="access-token",
        auth_method="oauth",
        token_expires_at=(datetime.now(pytz.utc) + timedelta(days=1)).isoformat(),
        token_hash="token-hash",
        automatic=True,
        automatic_ignore_pv=ignore_pv,
        api_delay=0,
        min_write_interval=5,
    )
    client.component_name = "growatt"
    harness.register("growatt", client)
    source, sn = _ready_client(automatic=True)
    client.device_list = list(devices or [sn, "SPH456"])
    for serial in client.device_list:
        client.device_detail[serial] = dict(source.device_detail[sn], deviceSn=serial)
        client.device_values[serial] = dict(source.device_values[sn])
        client.device_energy[serial] = dict(source.device_energy[sn])
        client.export_limit_setting[serial] = (False, 0.0)
        for leaf in (missing or {}).get(serial, ()):
            if leaf == "battery_capacity":
                client.device_detail[serial]["batteryCapacity"] = 0
            else:
                client.device_energy[serial].pop(leaf, None)
    client.refresh_discovery()
    assert run_async_local(client.automatic_config()) is True
    return base, client, harness.log_lines


def _assert_growatt_matches_legacy(base, client, apps_yaml=None, offset=0):
    """Every key the previous automatic configuration bound has the same value in args, Growatt's slots starting at offset.

    Summed settings are compared by what they count, invert flags as bools, export_limit only where apps.yaml gives the
    slot none (the user's then, as with overwrite=False), inverter_type and num_inverters after the offset manual slots.
    """
    from bindings import INVERT_SETTINGS, SUMMED_SETTINGS, slot_value
    from tests.test_discovery_automatic import _summed_ids

    apps_yaml = apps_yaml or {}
    legacy = client._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    for setting, value in legacy.items():
        live = base.args.get(setting)
        if setting in SUMMED_SETTINGS:
            assert _summed_ids(live) == _summed_ids(value), (setting, live, value)
        elif setting == "num_inverters":
            assert live == value + offset, (setting, live, value)
        elif setting == "inverter_type":
            assert list(live)[offset:] == value, (setting, live, value)
        else:
            for index, entry in enumerate(value):
                if setting == "export_limit" and slot_value(apps_yaml.get(setting), offset + index) is not None:
                    continue
                actual = slot_value(live, offset + index)
                if setting in INVERT_SETTINGS:
                    actual, entry = str(actual).lower() == "true", str(entry).lower() == "true"
                assert actual == entry, (setting, index, live, value)


def test_accept_growatt_two_devices():
    """[Growatt] Two devices: the same configuration as before, checker quiet."""
    from tests.test_discovery_automatic import _checker_warnings

    base, client, lines = _growatt_site()
    assert base.args["inverter_type"] == ["GrowattCloud", "GrowattCloud"] and base.args["num_inverters"] == 2, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    _assert_growatt_matches_legacy(base, client)
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")
    assert "Growatt: discovery configuration matches the previous automatic configuration" in lines, lines


def test_accept_growatt_rating_falls_back_per_slot():
    """[Growatt] SPH456 reports no battery size: SPH123's soc_max is its sensor, SPH456's the apps.yaml value; checker quiet."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"soc_max": [5.0, 9.5]}
    base, client, lines = _growatt_site(apps_yaml=apps_yaml, missing={"SPH456": ["battery_capacity"]})
    assert base.args["soc_max"] == ["sensor.predbat_growatt_sph123_battery_capacity", 9.5], base.args.get("soc_max")
    _assert_growatt_matches_legacy(base, client, apps_yaml)
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_mixed_ratings_no_apps_yaml():
    """[Growatt] The last device reports no battery size and apps.yaml gives none: soc_max still has an entry per inverter, None for SPH456.

    The list was one short (["...sph123_battery_capacity"] for two inverters), so inverter 1 read past its end and
    logged "Out of range index" every cycle. A later pass writes nothing.
    """
    from tests.test_discovery_automatic import _checker_warnings

    base, client, lines = _growatt_site(missing={"SPH456": ["battery_capacity"]})
    assert base.args["num_inverters"] == 2 and base.args["soc_max"] == ["sensor.predbat_growatt_sph123_battery_capacity", None], base.args.get("soc_max")
    before = len(lines)
    client.refresh_discovery()
    assert not [line for line in lines[before:] if line.startswith("Set arg")], lines[before:]
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_user_export_limit_wins():
    """[Growatt] An apps.yaml export_limit is kept, as before (overwrite=False): an Info line, no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"export_limit": [3000]}
    base, client, lines = _growatt_site(devices=["SPH123"], apps_yaml=apps_yaml)
    assert base.args["export_limit"] == [3000], base.args.get("export_limit")
    _assert_growatt_matches_legacy(base, client, apps_yaml)
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")
    assert [line for line in lines if line.startswith("Info: Growatt: export_limit[0] keeps your apps.yaml value")], lines


def test_accept_growatt_ignore_pv():
    """[Growatt] growatt_automatic_ignore_pv: the apps.yaml pv_today and pv_power are kept."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"pv_today": ["sensor.my_pv_today"], "pv_power": ["sensor.my_pv_power"]}
    base, client, lines = _growatt_site(devices=["SPH123"], apps_yaml=apps_yaml, ignore_pv=True)
    assert base.args["pv_today"] == ["sensor.my_pv_today"] and base.args["pv_power"] == ["sensor.my_pv_power"], (base.args.get("pv_today"), base.args.get("pv_power"))
    _assert_growatt_matches_legacy(base, client, apps_yaml)
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_partial_counters_not_summed():
    """[Growatt] SPH456 reports no load_today: load_today is left as apps.yaml has it (absent stays absent), never a partial total."""
    from tests.test_discovery_automatic import _checker_warnings

    base, client, lines = _growatt_site(missing={"SPH456": ["load_today"]})
    assert "load_today" not in base.args, base.args.get("load_today")
    assert base.args["import_today"] == ["sensor.predbat_growatt_sph123_import_today", "sensor.predbat_growatt_sph456_import_today"], base.args.get("import_today")
    _assert_growatt_matches_legacy(base, client)
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_user_total_kept_when_a_device_lacks_it():
    """[Growatt] SPH456 reports no load_today and apps.yaml names the house's own load_today: it is kept, as before, not deleted."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"load_today": ["sensor.house_load_today"]}
    base, client, lines = _growatt_site(apps_yaml=apps_yaml, missing={"SPH456": ["load_today"]})
    assert base.args.get("load_today") == ["sensor.house_load_today"], base.args.get("load_today")
    assert "load_today" in client._automatic_options()["skip_settings"], client._automatic_options()
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_bound_total_kept_through_a_poll_that_omits_it():
    """[Growatt] load_today bound for both devices stays bound through a poll where SPH456 omits it, at every step, and is no longer skipped once it returns.

    run() adds a skip before filing the report and removes one only after the report that binds the counter again is
    filed: removing it first would let the coordinator configure from the previous report, which binds it for no
    device, and delete the total in between.
    """
    from tests.test_discovery_automatic import _checker_warnings

    base, client, lines = _growatt_site()
    bound = ["sensor.predbat_growatt_sph123_load_today", "sensor.predbat_growatt_sph456_load_today"]
    assert base.args["load_today"] == bound, base.args.get("load_today")
    # A poll without batteryList: SPH456's load_today goes missing, and run() goes through its three steps
    del client.device_energy["SPH456"]["load_today"]
    for step in (lambda: client._refresh_automatic_options(before_report=True), client.refresh_discovery, client._refresh_automatic_options):
        step()
        assert base.args.get("load_today") == bound, base.args.get("load_today")
    assert "load_today" in client.automatic_options_sent["skip_settings"], client.automatic_options_sent
    # It comes back: never deleted on the way, and no longer skipped at the end
    client.device_energy["SPH456"]["load_today"] = 3.0
    for step in (lambda: client._refresh_automatic_options(before_report=True), client.refresh_discovery, client._refresh_automatic_options):
        step()
        assert base.args.get("load_today") == bound, base.args.get("load_today")
    assert "load_today" not in client.automatic_options_sent["skip_settings"], client.automatic_options_sent
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def _growatt_restart(first_poll):
    """Configure two devices, then restart: a new client on the same Coordinator whose first poll brings back first_poll ({serial: counters}; empty for a failed poll).

    No energy counter may change in that cycle, and after a complete poll all are bound for both devices with the checker quiet.
    """
    from tests.test_discovery_automatic import _checker_warnings

    base, old, lines = _growatt_site()
    before = {counter: list(base.args.get(counter) or []) for counter in GROWATT_ENERGY_COUNTERS}
    assert all(len(value) == 2 for value in before.values()), before
    expires = (datetime.now(pytz.utc) + timedelta(days=1)).isoformat()
    client = GrowattAPI(base, key="access-token", auth_method="oauth", token_expires_at=expires, token_hash="token-hash", automatic=True, api_delay=0, min_write_interval=5, control_enable=False)
    client.component_name = "growatt"
    base.components.register("growatt", client)
    polled = dict(first_poll)

    async def fake_static():
        """Find the same devices."""
        client.device_list = list(old.device_list)
        client.device_detail = dict(old.device_detail)

    async def fake_live():
        """The telemetry polled holds, or a failed poll."""
        for sn, counters in polled.items():
            client.device_values[sn] = dict(old.device_values[sn])
            client.device_energy[sn] = {counter: 1.0 for counter in counters}
        return bool(polled)

    def poll(first):
        """One run() cycle with a live poll."""
        client._tier_refreshed.pop("live", None)
        network = {name: AsyncMock(return_value=None) for name in ("restore_state", "refresh_readback", "refresh_export_limit", "release_control", "publish_data", "publish_schedule_settings_ha", "get_schedule_settings_ha")}
        with patch.multiple(client, refresh_static=fake_static, refresh_live=fake_live, **network):
            return run_async_local(client.run(0 if first else 60, first))

    writes = []
    with patch.object(base, "set_arg", side_effect=lambda key, value, index=None, real=base.set_arg: (writes.append((key, value)), real(key, value, index=index))):
        assert poll(True) is bool(first_poll)
        after = {counter: base.args.get(counter) for counter in GROWATT_ENERGY_COUNTERS}
        assert after == before, (after, before)
        polled.update({sn: GROWATT_ENERGY_COUNTERS for sn in old.device_list})
        assert poll(not client.automatic_config_done) is True
    for counter in GROWATT_ENERGY_COUNTERS:
        assert base.args.get(counter) == before[counter], (counter, base.args.get(counter))
    assert client.automatic_options_sent["skip_settings"] == (), client.automatic_options_sent
    assert not [write for write in writes if write[0] in GROWATT_ENERGY_COUNTERS and write[1] is None], writes
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_restart_with_a_failed_first_poll():
    """[Growatt] The first poll after a component restart fails: no energy counter is lost (#6899)."""
    _growatt_restart({})


def test_accept_growatt_restart_missing_a_total():
    """[Growatt] One device leaves load_today out of the first poll after a component restart: it stays bound (#6899)."""
    _growatt_restart({"SPH123": GROWATT_ENERGY_COUNTERS, "SPH456": tuple(counter for counter in GROWATT_ENERGY_COUNTERS if counter != "load_today")})


def test_accept_growatt_total_kept_when_the_report_fails():
    """[Growatt] SPH456's load_today arrives in a cycle whose report fails to build: the user's total stays until a report that binds it is filed (#6899)."""
    base, client, lines = _growatt_site(apps_yaml={"load_today": ["sensor.house_load_today"]}, missing={"SPH456": ["load_today"]})
    client.device_energy["SPH456"]["load_today"] = 3.0
    with patch.object(client, "build_discovery", side_effect=RuntimeError("build failed")):
        client._refresh_automatic_options(before_report=True)
        client.refresh_discovery()
        client._refresh_automatic_options()
    assert base.args.get("load_today") == ["sensor.house_load_today"], base.args.get("load_today")
    client._refresh_automatic_options(before_report=True)
    client.refresh_discovery()
    client._refresh_automatic_options()
    assert base.args.get("load_today") == ["sensor.predbat_growatt_sph123_load_today", "sensor.predbat_growatt_sph456_load_today"], base.args.get("load_today")


def test_accept_growatt_single_export_limit_two_devices_checker_quiet():
    """[Growatt] A single export_limit value in apps.yaml is the user's for every inverter: kept whole, and no Warn for the second slot."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"export_limit": 3000}
    base, client, lines = _growatt_site(apps_yaml=apps_yaml)
    assert base.args["export_limit"] == 3000, base.args.get("export_limit")
    assert not _checker_warnings(lines, "Growatt"), _checker_warnings(lines, "Growatt")


def test_accept_growatt_hand_written_cloud_slot_warns():
    """[Growatt] A hand-written GrowattCloud slot naming no serial of these devices is kept, and one Warn names it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GrowattCloud"], "charge_limit": ["number.my_growatt_charge_soc"]}
    base, client, lines = _growatt_site(devices=["SPH123"], apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GrowattCloud", "GrowattCloud"], base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: Growatt: inverter slot 0 is configured by hand as GrowattCloud")]) == 1, lines


def test_accept_growatt_hand_written_slot_naming_the_serial_taken_over():
    """[Growatt] A hand-written slot whose entities name the device serial is the same inverter: discovery takes it over."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GrowattCloud"], "charge_limit": ["number.predbat_growatt_sph123_battery_schedule_charge_soc"]}
    base, client, lines = _growatt_site(devices=["SPH123"], apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GrowattCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert not [line for line in lines if "configured by hand" in line], lines


def test_growatt_checker_warns_on_difference():
    """A setting that no longer matches the previous automatic configuration is one Warn."""
    base, client, lines = _growatt_site(devices=["SPH123"])
    base.args["charge_limit"] = ["number.somewhere_else"]
    warnings = client.check_automatic_config([0])
    assert len(warnings) == 1 and "charge_limit[0]" in warnings[0] and warnings[0].startswith("Warn: Growatt: discovery"), warnings


def test_growatt_checker_never_raises():
    """A failing comparison is one Info line and no warnings."""
    base, client, lines = _growatt_site(devices=["SPH123"])

    def broken(log=None):
        """Stand in for a _legacy_bindings() that fails."""
        raise KeyError("boom")

    client._legacy_bindings = broken
    assert client.check_automatic_config([0]) == []
    assert [line for line in lines if line.startswith("Info: Growatt: could not compare")], lines


def run_growatt_tests(my_predbat):
    """Run the Growatt component tests in Predbat's custom test harness."""
    failed = False
    tests = [
        ("constants_utc", test_growatt_constants_and_utc_conversion),
        ("utc_midnight_split", test_growatt_utc_midnight_split),
        ("request_url_prod_api", test_growatt_request_url_includes_prod_api),
        ("stale_telemetry", test_growatt_stale_telemetry_withholds_slots),
        ("device_info_failure", test_growatt_device_info_failure_keeps_known_device),
        ("telemetry", test_growatt_telemetry_signs_and_energy_balance),
        ("slots_soc_gates", test_growatt_time_slots_use_power_percentages_and_soc_gates),
        ("charge_hold_hysteresis", test_growatt_charge_hold_hysteresis),
        ("hold_slot_written_once", test_growatt_hold_slot_is_written_once),
        ("control_round_trip", test_growatt_control_entities_round_trip),
        ("write_dedup", test_growatt_apply_schedule_enables_control_then_deduplicates),
        ("automatic_publish", test_growatt_automatic_config_and_publish),
        ("registration", test_growatt_registration_and_schema),
        ("inverter_definition", test_growatt_inverter_definition_is_complete),
        ("discovery_contract", test_growatt_discovery_matches_definition_and_automatic_config),
        ("discovery_hybrid", test_growatt_discovery_reports_hybrid_from_the_model),
        ("request_id", test_growatt_request_ids_are_unique_32_character_hex),
        ("refresh_threshold", test_growatt_refresh_threshold_fits_two_hour_tokens),
        ("unknown_table_written", test_growatt_unknown_table_is_written_even_when_empty),
        ("empty_table_payload", test_growatt_empty_table_payload),
        ("write_failed_but_applied", test_growatt_write_answering_failure_but_applied_is_confirmed),
        ("write_never_applied", test_growatt_write_never_applied_is_retried_then_fails),
        ("reads_retry_busy", test_growatt_reads_retry_while_the_device_is_busy),
        ("dispatch_not_resent", test_growatt_dispatch_is_not_resent_after_a_transport_failure),
        ("state_survives_restart", test_growatt_control_state_survives_restart),
        ("all_state_survives_restart", test_growatt_all_control_state_survives_restart),
        ("restore_without_storage", test_growatt_restore_without_storage_is_a_no_op),
        ("parse_dispatch_slots", test_growatt_parse_dispatch_slots_shapes),
        ("readback_live_empty_table", test_growatt_readback_live_empty_table),
        ("readback_adopts_device", test_growatt_readback_adopts_device_table),
        ("readback_unknown_answer", test_growatt_readback_unknown_answer_keeps_written_table),
        ("readback_pacing", test_growatt_readback_waits_for_dispatch_pacing),
        ("release_control", test_growatt_release_control),
        ("run_read_only_release", test_growatt_run_releases_control_when_read_only),
        ("monitoring_only_release", test_growatt_monitoring_only_releases_claimed_control),
        ("write_backoff", test_growatt_write_backoff_doubles_and_caps),
        ("unreadable_write_reads_first", test_growatt_unreadable_write_reads_first_then_confirms),
        ("unreadable_write_rewrites", test_growatt_unreadable_write_rewrites_when_the_device_lacks_it),
        ("changed_plan_skips_backoff", test_growatt_changed_plan_skips_the_backoff),
        ("rate_limit_wait", test_growatt_rate_limit_wait_parsing),
        ("rate_limit_retry", test_growatt_rate_limited_request_is_retried_once_with_a_new_request_id),
        ("control_event_component_loop", test_growatt_control_event_runs_on_the_component_loop),
        ("export_limit_parsing", test_growatt_export_limit_parsing),
        ("zero_export_limit_planned_once_it_holds", test_growatt_zero_export_limit_is_planned_only_once_it_holds),
        ("partial_export_limit", test_growatt_partial_export_limit_scales_nominal_power),
        ("export_limit_disabled_sensor", test_growatt_disabled_or_unknown_export_limit_publishes_no_limit),
        ("export_disables_closed_limit", test_growatt_export_disables_a_closed_export_limit_first),
        ("export_limit_100_not_open", test_growatt_enabled_export_limit_at_100_is_not_open),
        ("no_export_leaves_limit", test_growatt_table_without_export_leaves_the_export_limit),
        ("export_limit_after_enable", test_growatt_export_limit_waits_for_enable_control),
        ("export_limit_no_blind_write", test_growatt_unreadable_export_limit_is_never_written_blind),
        ("unknown_writes_reclaim_control", test_growatt_repeated_unknown_writes_reclaim_enable_control),
        ("corrupt_saved_state", test_growatt_corrupt_saved_state_does_not_break_restore),
        ("unchanged_table_opens_limit", test_growatt_unchanged_table_opens_an_export_limit_found_closed),
        ("export_open_backoff", test_growatt_unconfirmed_export_limit_still_sends_the_command_and_backs_off),
        ("read_only_export_limit", test_growatt_read_only_never_touches_the_export_limit),
        ("disabled_export_limit_any_percentage", test_growatt_disabled_export_limit_confirms_whatever_percentage_it_reads),
        ("failing_export_command_backs_off", test_growatt_failing_export_command_backs_off),
        ("export_limit_locked", test_growatt_export_limit_that_stays_enabled_is_taken_as_locked),
        ("export_limit_unreadable_not_locked", test_growatt_unreadable_export_limit_change_is_never_taken_as_locked),
        ("export_command_lifecycle", test_growatt_export_command_lifecycle),
        ("export_command_fits_window", test_growatt_export_command_fits_the_window),
        ("export_command_expired", test_growatt_expired_export_command_needs_no_stop),
        ("export_command_retried", test_growatt_unconfirmed_export_command_is_retried),
        ("export_command_restart", test_growatt_export_command_survives_restart),
        ("release_waits_for_stop", test_growatt_release_waits_for_the_export_command_stop),
        ("timed_command_helpers", test_growatt_timed_command_helpers),
        ("soc_cutoff_sensors", test_growatt_soc_cutoffs_are_published),
        ("export_limit_failed_reread", test_growatt_failed_export_limit_read_after_a_good_one_is_retried_sooner),
        ("reclaim_resets_release_backoff", test_growatt_reclaimed_control_releases_without_waiting_out_an_old_back_off),
        ("zero_capacity_soc_max", test_growatt_zero_capacity_leaves_soc_max_unset),
        ("cli_merge_args", test_growatt_cli_merge_args),
        ("cli_single_cycle", test_growatt_cli_single_cycle),
        ("cli_failures", test_growatt_cli_failures_are_explained),
        ("cli_test_slots", test_growatt_cli_test_slots),
        ("cli_readings_inside_slot", test_growatt_cli_readings_judged_only_inside_the_slot),
        ("cli_judge_window", test_growatt_cli_judge_window),
        ("cli_write_test_restores", test_growatt_cli_write_test_restores_each_time),
        ("cli_write_test_old_readings", test_growatt_cli_write_test_ignores_old_readings),
        ("cli_write_test_stale_telemetry", test_growatt_cli_write_test_refuses_when_telemetry_has_stopped),
        ("cli_write_test_failed_hold", test_growatt_cli_write_test_failed_hold_still_restores),
        ("cli_write_test_exception", test_growatt_cli_write_test_restores_after_an_exception),
        ("cli_write_test_no_baseline", test_growatt_cli_write_test_refuses_without_a_baseline),
        ("cli_restore_snapshot", test_growatt_cli_restore_snapshot),
        ("request_failures", test_growatt_request_auth_and_transport_failures),
        ("request_reauth", test_growatt_request_reauth_on_401_and_invalid_token),
        ("device_list_filter", test_growatt_device_list_filter_and_malformed_items),
        ("refresh_static_gates", test_growatt_refresh_static_no_devices_and_missing_battery),
        ("refresh_live_gates", test_growatt_refresh_live_delay_and_unusable_telemetry),
        ("export_limit_read_paths", test_growatt_export_limit_read_back_paths),
        ("rate_max_override", test_growatt_battery_rate_max_override),
        ("automatic_config_gates", test_growatt_automatic_config_gates),
        ("record_counters_all_or_none", test_growatt_record_counters_all_or_none),
        ("record_counters_once_every_device", test_growatt_record_counters_bound_once_every_device_reports),
        ("automatic_config_opts_in", test_growatt_automatic_config_opts_in),
        ("no_coordinator_warns_once", test_growatt_no_coordinator_warns_once),
        ("run_asks_until_opted_in", test_growatt_run_asks_until_opted_in),
        ("accept_two_devices", test_accept_growatt_two_devices),
        ("accept_rating_falls_back", test_accept_growatt_rating_falls_back_per_slot),
        ("accept_mixed_ratings_no_apps_yaml", test_accept_growatt_mixed_ratings_no_apps_yaml),
        ("accept_user_export_limit", test_accept_growatt_user_export_limit_wins),
        ("accept_ignore_pv", test_accept_growatt_ignore_pv),
        ("accept_partial_counters", test_accept_growatt_partial_counters_not_summed),
        ("accept_user_total_kept", test_accept_growatt_user_total_kept_when_a_device_lacks_it),
        ("accept_bound_total_kept_through_poll", test_accept_growatt_bound_total_kept_through_a_poll_that_omits_it),
        ("accept_restart_failed_first_poll", test_accept_growatt_restart_with_a_failed_first_poll),
        ("accept_restart_missing_a_total", test_accept_growatt_restart_missing_a_total),
        ("accept_total_kept_when_report_fails", test_accept_growatt_total_kept_when_the_report_fails),
        ("accept_single_export_limit_quiet", test_accept_growatt_single_export_limit_two_devices_checker_quiet),
        ("accept_hand_written_slot_warns", test_accept_growatt_hand_written_cloud_slot_warns),
        ("accept_hand_slot_serial_taken_over", test_accept_growatt_hand_written_slot_naming_the_serial_taken_over),
        ("checker_warns_on_difference", test_growatt_checker_warns_on_difference),
        ("checker_never_raises", test_growatt_checker_never_raises),
        ("control_event_helpers", test_growatt_control_event_helpers),
        ("gate_reasons", test_growatt_gate_reasons_and_unrated_device),
        ("unreadable_readbacks", test_growatt_sleep_and_unreadable_readbacks),
        ("apply_table_gates", test_growatt_apply_slot_table_and_release_gates),
        ("storage_failures", test_growatt_storage_failures_warn_and_continue),
        ("restore_malformed_command", test_growatt_restore_skips_malformed_export_command),
        ("reconcile_gates", test_growatt_reconcile_control_gates),
        ("health_message", test_growatt_health_message_and_empty_discovery),
        ("run_failure_paths", test_growatt_run_failure_paths),
        ("cli_print_device", test_growatt_cli_print_device_handles_missing_telemetry),
        ("cli_client_builder", test_growatt_cli_client_builder_passes_overrides),
        ("cli_run_failures", test_growatt_cli_run_failure_branches),
        ("cli_write_test_via_cli", test_growatt_cli_write_test_runs_through_the_cli),
        ("cli_read_helpers", test_growatt_cli_read_helpers),
        ("write_test_refusals", test_growatt_write_test_refusals),
        ("write_test_unconfirmed", test_growatt_write_test_unconfirmed_writes),
    ]
    for name, test in tests:
        try:
            test()
        except Exception as error:
            print("  EXCEPTION in growatt.{}: {}".format(name, error))
            import traceback

            traceback.print_exc()
            failed = True
    return failed
