# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt: off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Unit tests for the Sigenergy Cloud API integration component."""

import asyncio
import contextlib
import json
import os
import ssl
import time
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sigenergy import (
    SigenergyAPI,
    SIGENERGY_ACTIVE_MODE_CHARGE,
    SIGENERGY_HOLD_DURATION_MIN,
    SIGENERGY_ACTIVE_MODE_DISCHARGE,
    SIGENERGY_ACTIVE_MODE_SELF,
    SIGENERGY_ACTIVE_MODE_SELF_GRID,
    SIGENERGY_CODE_IN_OTHER_VPP,
    SIGENERGY_CODE_NO_PERMISSION_STATION,
    SIGENERGY_CODE_SOFTWARE_NO_VPP,
    SIGENERGY_CODE_STATION_INFO_NOT_FOUND,
    SIGENERGY_CODE_STATION_INFO_NOT_FOUND_TOP,
    SIGENERGY_CODE_STATION_NOT_FOUND,
    SIGENERGY_CODE_STATION_NOT_PERMITTED,
    SIGENERGY_CODE_SYSTEM_PENDING_REVIEW,
    SIGENERGY_TOKEN_EXPIRY_BUFFER,
    SIGENERGY_LOG_REDACT_KEYS,
    SIGENERGY_MAX_RETRIES,
    SIGENERGY_MODE_MSC,
    SIGENERGY_MODE_NBI,
    SIGENERGY_MODE_VPP,
    SIGENERGY_MQTT_RESUBSCRIBE_DELAY,
    SIGENERGY_MQTT_TOPIC_MODE,
    SIGENERGY_VPP_RECLAIM_INTERVAL,
    SIGENERGY_OPTIONS_TIME,
    _SIGENERGY_OK,
    _mqtt_properties_text,
    _safe_float,
    _safe_int,
)
from tests.test_infra import run_async as _infra_run_async


class _MqttTripwire(BaseException):
    """Raised by the aiomqtt.Client tripwire. A BaseException so no `except Exception` in the component swallows it."""


class _SleepBudgetExceeded(BaseException):
    """Raised when a test clock is asked to sleep too many times, so a reconnect loop that never ends fails."""


SLEEP_BUDGET = 1000
WATCHDOG_SECONDS = 5


def _base_run_async(coro):
    """Run a coroutine with a tripwire on aiomqtt.Client, so a site that skips mqtt_client() fails fast.

    Each instance's MQTT client comes from its own base.mqtt_client_factory. Building the default
    aiomqtt.Client means some site bypassed self.mqtt_client() and would try a real connection, so
    the tripwire turns that into an AssertionError (and a runaway sleep loop into one too).
    """
    with patch("aiomqtt.Client", side_effect=_MqttTripwire()):
        try:
            return _infra_run_async(asyncio.wait_for(coro, timeout=WATCHDOG_SECONDS))
        except asyncio.TimeoutError:
            raise AssertionError("still running after {}s: a sleep bypassed the base clock and is really waiting".format(WATCHDOG_SECONDS)) from None
        except _MqttTripwire:
            raise AssertionError("aiomqtt.Client built: a site bypasses mqtt_client()") from None
        except _SleepBudgetExceeded:
            raise AssertionError("the test clock was asked to sleep more than {} times: a loop never ended".format(SLEEP_BUDGET)) from None


def run_async(coro):
    """Like test_infra.run_async but makes all sleeps in sigenergy instant.

    Patches the retry/rate-limit delay constants to 0 so that the component's sleeps
    complete in a single event loop tick.  MockSigenergyAPI also carries an instant
    clock on its base, so no sleep reaches asyncio.sleep.
    """
    with patch("sigenergy.SIGENERGY_COMMAND_RETRY_DELAY", 0):
        with patch("sigenergy.SIGENERGY_MIN_REQUEST_INTERVAL", 0):
            return _base_run_async(coro)


class InstantClock:
    """Clock for base.component_clock whose sleep returns at once, so a test never waits."""

    def __init__(self):
        """Start with no recorded sleeps."""
        self.sleeps = []

    def monotonic(self):
        """Real monotonic time."""
        return time.monotonic()

    def time(self):
        """Real wall-clock time."""
        return time.time()

    async def sleep(self, seconds):
        """Record the request and return without waiting, after yielding once so the sleeper can be cancelled."""
        self.sleeps.append(seconds)
        if len(self.sleeps) > SLEEP_BUDGET:
            raise _SleepBudgetExceeded()
        await asyncio.sleep(0)


class VirtualClock:
    """Clock for base.component_clock with a monotonic and a wall-clock reading of its own.

    sleep() advances both readings by the requested seconds and returns at once; jump_wall()
    moves only the wall clock, as an NTP step or a manual change would.
    """

    def __init__(self, monotonic=1000.0, wall=1_700_000_000.0):
        """Start at the given readings with no recorded sleeps."""
        self.mono = monotonic
        self.wall = wall
        self.sleeps = []

    def monotonic(self):
        """Virtual monotonic reading."""
        return self.mono

    def time(self):
        """Virtual wall-clock reading."""
        return self.wall

    async def sleep(self, seconds):
        """Record the request and advance both readings, after yielding once so the sleeper can be cancelled."""
        self.sleeps.append(seconds)
        if len(self.sleeps) > SLEEP_BUDGET:
            raise _SleepBudgetExceeded()
        await asyncio.sleep(0)
        self.mono += seconds
        self.wall += seconds

    def jump_wall(self, seconds):
        """Move the wall clock alone, forwards or backwards."""
        self.wall += seconds


@contextlib.contextmanager
def _base_attr(api, name, value):
    """Set an attribute on api.base for the duration of the block, then put it back.

    Restores the previous value, or removes the attribute if there was none, so a base shared
    between tests (my_predbat) is left as it was found.
    """
    missing = object()
    previous = getattr(api.base, name, missing)
    setattr(api.base, name, value)
    try:
        yield
    finally:
        if previous is missing:
            delattr(api.base, name)
        else:
            setattr(api.base, name, previous)


def _api_mqtt_factory(api, factory):
    """Make api build its MQTT clients with factory(**kwargs) instead of aiomqtt.Client."""
    return _base_attr(api, "mqtt_client_factory", factory)


def _api_clock(api, clock):
    """Make api use clock for monotonic(), wall_time() and sleep()."""
    return _base_attr(api, "component_clock", clock)


run_async_real = _base_run_async


def _make_mock_response(status=200, json_data=None):
    """Create a mock aiohttp response that accepts json(content_type=...) kwargs."""
    mock_resp = MagicMock()
    mock_resp.status = status

    async def return_json(*args, **kwargs):
        return json_data or {}

    mock_resp.json = return_json

    async def aenter(*args, **kwargs):
        return mock_resp

    async def aexit(*args, **kwargs):
        pass

    mock_resp.__aenter__ = aenter
    mock_resp.__aexit__ = aexit
    return mock_resp


def _make_mock_session(mock_response):
    """Create a mock aiohttp ClientSession for sigenergy tests (supports get/post/put)."""
    mock_ctx = MagicMock()

    async def ctx_aenter(*args, **kwargs):
        return mock_response

    async def ctx_aexit(*args, **kwargs):
        pass

    mock_ctx.__aenter__ = ctx_aenter
    mock_ctx.__aexit__ = ctx_aexit

    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=mock_ctx)
    mock_session.post = MagicMock(return_value=mock_ctx)
    mock_session.put = MagicMock(return_value=mock_ctx)

    async def session_aenter(*args):
        return mock_session

    async def session_aexit(*args):
        pass

    mock_session.__aenter__ = session_aenter
    mock_session.__aexit__ = session_aexit
    return mock_session


class FakeStorage:
    """In-memory fake of the Storage component, for _save_cache/_load_cache/load_cached_data tests."""

    def __init__(self):
        """Initialise an empty in-memory store keyed by (module, filename)."""
        self.data = {}
        self.expiry = {}

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Store data under (module, filename), mirroring StorageBase.save's signature and return value."""
        self.data[(module, filename)] = data
        self.expiry[(module, filename)] = expiry
        return True

    async def load(self, module, filename):
        """Return previously saved data for (module, filename), or None if absent."""
        return self.data.get((module, filename))

    async def age(self, module, filename):
        """Return 0 (fresh) if data exists for (module, filename), else None."""
        return 0 if (module, filename) in self.data else None


# ---------------------------------------------------------------------------
# Mock class
# ---------------------------------------------------------------------------


class MockSigenergyAPI(SigenergyAPI):
    """Minimal SigenergyAPI subclass that bypasses ComponentBase initialisation."""

    def __init__(self, prefix="predbat"):
        # Manually initialise attributes that ComponentBase would provide
        self.prefix = prefix
        self.local_tz = timezone.utc
        self.log_messages = []
        self.dashboard_items = {}
        self.set_args = {}
        self.args = {}
        # The parts of PredBat that ComponentBase.set_arg_auto() reads: the apps.yaml snapshot and its one-time warning set
        self.base = SimpleNamespace(args_from_apps_yaml={}, apps_yaml_override_warned=set(), component_clock=InstantClock(), components=None, car_plan_published=None)

        # Now call the SigenergyAPI initialize directly
        self.initialize(
            app_key="test_app_key",
            app_secret="test_app_secret",
            system_id=None,
            automatic=False,
            enable_controls=True,
            mqtt_host="mqtt.invalid",  # never resolves, so a connection that bypasses the fake can never reach a real broker
        )
        # ComponentBase attributes not set by initialize() — wire them manually
        self.api_started = False
        self.api_stop = False
        # Skip mode-switch → command delay in unit tests
        self._command_delay = 0
        # ComponentBase.storage looks at self.base.components, which this mock doesn't set up —
        # override it directly so tests can plug in a FakeStorage via self._mock_storage.
        self._mock_storage = None

    @property
    def storage(self):
        """Override ComponentBase.storage — tests set self._mock_storage directly."""
        return self._mock_storage

    def log(self, message):
        """Capture log messages for assertion."""
        self.log_messages.append(message)

    def dashboard_item(self, entity_id, state=None, attributes=None, app=None):
        """Capture dashboard item publishes."""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes or {}}

    def get_state_wrapper(self, entity_id, default=None, attribute=None, refresh=False, required_unit=None, raw=None):
        """Return dashboard state or default."""
        if entity_id in self.dashboard_items:
            return self.dashboard_items[entity_id]["state"]
        return default

    def set_state_wrapper(self, entity_id, state, attributes=None, app=None):
        """Store state."""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes or {}}

    async def set_state_external(self, entity_id, state, attributes=None):
        """Capture changes to Predbat's own config entities (ComponentBase.set_state_external)."""
        if not hasattr(self, "external_state"):
            self.external_state = {}
        self.external_state[entity_id] = state

    def get_arg(self, key, default=None, **kwargs):
        """Return stored arg or default.

        Accepts and ignores the wider ComponentBase.get_arg keyword arguments (indirect,
        combine, attribute, index, domain, can_override, required_unit) so helpers that
        pass them — such as fetch_axle_active — work against this mock.
        """
        return self.args.get(key, default)

    def set_arg(self, key, value):
        """Capture set_arg calls."""
        self.set_args[key] = value
        self.args[key] = value

    def update_success_timestamp(self):
        """No-op for tests."""
        pass

    async def _publish_mqtt(self, topic, payload_dict):
        """Mock MQTT publish — records calls and returns success."""
        if not hasattr(self, "mqtt_publishes"):
            self.mqtt_publishes = []
        self.mqtt_publishes.append((topic, payload_dict))
        return True


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_sigenergy_helper_functions(my_predbat):
    """Test _safe_float and _safe_int helper functions."""
    failed = False

    # _safe_float
    assert _safe_float(3.14) == 3.14, "_safe_float: float passthrough"
    assert _safe_float("2.5") == 2.5, "_safe_float: string to float"
    assert _safe_float(None) == 0.0, "_safe_float: None → 0.0"
    assert _safe_float("abc") == 0.0, "_safe_float: invalid string → 0.0"
    assert _safe_float(None, default=99.0) == 99.0, "_safe_float: None with custom default"

    # _safe_int
    assert _safe_int(42) == 42, "_safe_int: int passthrough"
    assert _safe_int("7") == 7, "_safe_int: string to int"
    assert _safe_int(None) == 0, "_safe_int: None → 0"
    assert _safe_int("bad") == 0, "_safe_int: invalid → 0"
    assert _safe_int(None, default=5) == 5, "_safe_int: None with custom default"

    return failed


def test_sigenergy_initialize(my_predbat):
    """Test SigenergyAPI initialisation state."""
    failed = False
    api = MockSigenergyAPI()

    assert api.app_key == "test_app_key", "app_key stored"
    assert api.app_secret == "test_app_secret", "app_secret stored"
    assert api.access_token is None, "No token initially"
    assert api.token_expires_at == 0.0, "Token not yet obtained"
    assert api.systems == {}, "No systems initially"
    assert api.devices == {}, "No devices initially"
    assert api.controls == {}, "No controls initially"
    assert api.system_id_filter == set(), "No filter when system_id=None"

    # System ID filter — string
    api2 = MockSigenergyAPI()
    api2.initialize(app_key="k", app_secret="s", system_id="sys-1")
    assert api2.system_id_filter == {"sys-1"}, "Single system ID filter"

    # System ID filter — list
    api3 = MockSigenergyAPI()
    api3.initialize(app_key="k", app_secret="s", system_id=["sys-1", "sys-2"])
    assert api3.system_id_filter == {"sys-1", "sys-2"}, "Multi system ID filter"

    return failed


def test_sigenergy_system_slug(my_predbat):
    """Test _system_slug generates safe, short identifiers."""
    failed = False
    api = MockSigenergyAPI()

    # Long ID → last 12 chars
    slug = api._system_slug("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    assert len(slug) <= 12, "Slug max 12 chars: {}".format(slug)

    # Hyphens replaced
    api.systems["my-system-id"] = {"systemName": "Test"}
    slug = api._system_slug("my-system-id")
    assert "-" not in slug, "Hyphens removed: {}".format(slug)

    return failed


def test_sigenergy_battery_max_power(my_predbat):
    """Test _get_battery_max_power_kw with capping at inverter power."""
    failed = False
    api = MockSigenergyAPI()

    # Case 1: battery power below inverter limit — uncapped
    api.devices["sys1"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 6.0}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert api._get_battery_max_power_kw("sys1") == 6.0, "Battery power below inverter limit: not capped"

    # Case 2: battery power exceeds inverter limit — capped at inverter power
    api.devices["sys2"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 15.0}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert api._get_battery_max_power_kw("sys2") == 10.0, "Battery power capped at inverter limit"

    # Case 3: no battery device, falls back to inverter power
    api.devices["sys3"] = [
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 8.0}},
    ]
    assert api._get_battery_max_power_kw("sys3") == 8.0, "Fallback to inverter power when no battery device"

    # Case 4: no inverter device — battery power returned uncapped
    api.devices["sys4"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 7.0}},
    ]
    assert api._get_battery_max_power_kw("sys4") == 7.0, "No inverter: battery power returned uncapped"

    # Case 5: multiple batteries — sum capped at inverter
    api.devices["sys5"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 6.0}},
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 6.0}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert api._get_battery_max_power_kw("sys5") == 10.0, "Sum of two batteries (12kW) capped at inverter (10kW)"

    return failed


def test_sigenergy_battery_charge_discharge_split(my_predbat):
    """Charge and discharge ceilings come from each module's own rating, so a battery rated to discharge
    faster than it charges is not held to the charge figure on export (2 x 4.2 kW charge,
    2 x 4.8 kW discharge, 10 kW inverter)."""
    failed = False
    api = MockSigenergyAPI()

    api.devices["sys1"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 4.8}},
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 4.8}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert abs(api._get_battery_max_power_kw("sys1", "charge") - 8.4) < 1e-9, "Charge ceiling = sum of ratedChargePower"
    assert abs(api._get_battery_max_power_kw("sys1", "discharge") - 9.6) < 1e-9, "Discharge ceiling = sum of ratedDischargePower"
    assert abs(api._get_battery_max_power_kw("sys1") - 9.6) < 1e-9, "Overall ceiling = the larger of the two"

    # Discharge rating above the inverter is capped at the inverter, as charge is
    api.devices["sys2"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 6.0}},
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 6.0}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert api._get_battery_max_power_kw("sys2", "discharge") == 10.0, "Discharge ceiling capped at inverter"

    # A module that reports no discharge rating keeps today's behaviour: its charge rating stands in
    api.devices["sys3"] = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 10.0}},
    ]
    assert abs(api._get_battery_max_power_kw("sys3", "discharge") - 4.2) < 1e-9, "No ratedDischargePower: charge rating used"

    # The per-direction rate controls are bounded by their own direction's ceiling, so a 9.6 kW export
    # rate written by Predbat is not clamped to the 8.4 kW charge figure
    api.systems["sys1"] = {"systemName": "Home"}
    charge_max = api._control_info("sys1", "charge", "rate")[7]
    export_max = api._control_info("sys1", "export", "rate")[7]
    assert charge_max == 8400, "Charge rate max = charge ceiling, got {}".format(charge_max)
    assert export_max == 9600, "Export rate max = discharge ceiling, got {}".format(export_max)

    # Published sensors: one per direction, plus battery_rate_max as the larger
    api.systems["sys1"]["batteryCapacity"] = 16.0
    api.energy_flow["sys1"] = {"batterySoc": 50.0}
    run_async(api.publish_system_entities("sys1"))
    slug = api._system_slug("sys1")
    for leaf, expected in (("battery_rate_max", 9600), ("battery_charge_rate_max", 8400), ("battery_discharge_rate_max", 9600)):
        key = "sensor.predbat_sigenergy_{}_{}".format(slug, leaf)
        assert key in api.dashboard_items, "{} published".format(key)
        assert api.dashboard_items[key]["state"] == expected, "{} = {}, got {}".format(leaf, expected, api.dashboard_items[key]["state"])

    return failed


def test_sigenergy_inverter_reported_ceiling(my_predbat):
    """The plant's MQTT-reported feed-in/absorption ceilings raise the inverter cap above the device list's
    nameplate (#5784: an EC 6.0 SP rated 6.0 kW reports and delivers 6.6 kW), per direction, and never lower it."""
    failed = False

    def make_api(devices):
        """An API with one system whose device list is devices."""
        api = MockSigenergyAPI()
        api.systems["sys1"] = {"systemName": "Home", "batteryCapacity": 16.0}
        api.devices["sys1"] = devices
        api.energy_flow["sys1"] = {"batterySoc": 50.0}
        return api

    plant = [
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 4.8}},
        {"deviceType": "Battery", "attrMap": {"ratedChargePower": 4.2, "ratedDischargePower": 4.8}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 6.0}},
    ]

    # Before any period message the nameplate caps everything
    api = make_api(plant)
    if api._get_inverter_max_power_kw("sys1") != 6.0 or api._get_battery_max_power_kw("sys1", "discharge") != 6.0:
        print("ERROR: before MQTT the 6.0 kW nameplate should cap, got inverter {} battery {}".format(api._get_inverter_max_power_kw("sys1"), api._get_battery_max_power_kw("sys1", "discharge")))
        failed = True

    # The period message reports 6.6 kW both ways: every cap derived from the inverter follows it
    api._handle_mqtt_period("sys1", {"inverterMaxFeedInActivePowerW": "6600.0", "inverterMaxAbsorptionActivePowerW": "6600.0"})
    for direction in (None, "charge", "discharge"):
        got = api._get_inverter_max_power_kw("sys1", direction)
        if abs(got - 6.6) > 1e-9:
            print("ERROR: inverter ceiling {} should be the reported 6.6 kW, got {}".format(direction, got))
            failed = True
        got = api._get_battery_max_power_kw("sys1", direction)
        if abs(got - 6.6) > 1e-9:
            print("ERROR: battery ceiling {} should be capped at the reported 6.6 kW, got {}".format(direction, got))
            failed = True
    run_async(api.publish_system_entities("sys1"))
    slug = api._system_slug("sys1")
    for leaf in ("inverter_limit", "battery_rate_max", "battery_charge_rate_max", "battery_discharge_rate_max"):
        state = api.dashboard_items.get("sensor.predbat_sigenergy_{}_{}".format(slug, leaf), {}).get("state")
        if state != 6600:
            print("ERROR: sensor {} should be 6600, got {}".format(leaf, state))
            failed = True
    if api._control_info("sys1", "export", "rate")[7] != 6600:
        print("ERROR: export rate control max should be 6600, got {}".format(api._control_info("sys1", "export", "rate")[7]))
        failed = True
    if api._discovery_ratings("sys1").get("inverter_limit") != 6600.0:
        print("ERROR: discovery inverter_limit should be 6600, got {}".format(api._discovery_ratings("sys1").get("inverter_limit")))
        failed = True

    # Each direction has its own ceiling; inverter_limit (no direction) bounds AC output, so it takes feed-in
    api = make_api(plant)
    api._handle_mqtt_period("sys1", {"inverterMaxFeedInActivePowerW": "6300.0", "inverterMaxAbsorptionActivePowerW": "6600.0"})
    for direction, expected in ((None, 6.3), ("charge", 6.6), ("discharge", 6.3)):
        got = api._get_inverter_max_power_kw("sys1", direction)
        if abs(got - expected) > 1e-9:
            print("ERROR: inverter ceiling {} should be {}, got {}".format(direction, expected, got))
            failed = True

    # A later period message without the ceilings (the broker sends only changed fields) keeps them
    api._handle_mqtt_period("sys1", {"PV power": "1.2"})
    if abs(api._get_inverter_max_power_kw("sys1", "discharge") - 6.3) > 1e-9:
        print("ERROR: a period message without the ceilings should keep them, got {}".format(api._get_inverter_max_power_kw("sys1", "discharge")))
        failed = True

    # A ceiling merged from a message too stale to process is picked up by the next one processed
    api = make_api(plant)
    api.mqtt_period_raw["sys1"] = {"inverterMaxFeedInActivePowerW": "6600.0", "inverterMaxAbsorptionActivePowerW": "6600.0"}
    api._handle_mqtt_period("sys1", {"PV power": "1.2"})
    if abs(api._get_inverter_max_power_kw("sys1") - 6.6) > 1e-9:
        print("ERROR: a ceiling already in the merged period state should be used, got {}".format(api._get_inverter_max_power_kw("sys1")))
        failed = True

    # A malformed cached entry leaves the nameplate rather than raising
    api = make_api(plant)
    api.inverter_ceilings = {"sys1": 6600.0}
    if api._get_inverter_max_power_kw("sys1") != 6.0:
        print("ERROR: a malformed cached ceiling should leave the nameplate, got {}".format(api._get_inverter_max_power_kw("sys1")))
        failed = True

    # A reported figure below the nameplate, implausibly far above it, or one that doesn't parse or isn't
    # finite, leaves the nameplate
    for value in ("5000.0", "9100.0", "65535.0", "", "unknown", "inf", "nan", "-6600.0"):
        api = make_api(plant)
        api._handle_mqtt_period("sys1", {"inverterMaxFeedInActivePowerW": value, "inverterMaxAbsorptionActivePowerW": value})
        got = api._get_inverter_max_power_kw("sys1")
        if got != 6.0:
            print("ERROR: reported {!r} should leave the 6.0 kW nameplate, got {}".format(value, got))
            failed = True

    # A system whose device list has no Inverter device has no rating to check a report against, so the
    # reports are ignored: the inverter limit stays 0 and the battery rate stays uncapped, as before
    for value in ("5000.0", "65535.0"):
        api = make_api([{"deviceType": "Battery", "attrMap": {"ratedChargePower": 8.0}}])
        api._handle_mqtt_period("sys1", {"inverterMaxFeedInActivePowerW": value, "inverterMaxAbsorptionActivePowerW": value})
        if api._get_inverter_max_power_kw("sys1") != 0.0 or api._get_battery_max_power_kw("sys1", "charge") != 8.0:
            print("ERROR: with no Inverter device a report of {} should be ignored, got inverter {} battery {}".format(value, api._get_inverter_max_power_kw("sys1"), api._get_battery_max_power_kw("sys1", "charge")))
            failed = True

    return failed


def test_sigenergy_automatic_config_charge_discharge_limits(my_predbat):
    """automatic_config wires inverter_limit_charge/_discharge to the per-direction sensors, and an
    apps.yaml value for either still wins."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}}

    _apply_legacy(api)

    assert api.set_args.get("inverter_limit_charge") == ["sensor.predbat_sigenergy_sig001_battery_charge_rate_max"], api.set_args.get("inverter_limit_charge")
    assert api.set_args.get("inverter_limit_discharge") == ["sensor.predbat_sigenergy_sig001_battery_discharge_rate_max"], api.set_args.get("inverter_limit_discharge")

    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}}
    api.base.args_from_apps_yaml = {"inverter_limit_discharge": 5000}
    api.args["inverter_limit_discharge"] = 5000

    _apply_legacy(api)

    assert "inverter_limit_discharge" not in api.set_args, "apps.yaml inverter_limit_discharge kept, got {}".format(api.set_args.get("inverter_limit_discharge"))
    assert api.args["inverter_limit_discharge"] == 5000

    return failed


def test_sigenergy_battery_capacity(my_predbat):
    """Test _get_battery_capacity_kwh falls back to device data."""
    failed = False
    api = MockSigenergyAPI()

    # From system info
    api.systems["sys1"] = {"batteryCapacity": 12.5}
    assert api._get_battery_capacity_kwh("sys1") == 12.5, "Capacity from system info"

    # Fallback to device attrMap — ratedEnergy is in Ah, converted via nominal voltage 28.8V
    # e.g. 314 Ah × 28.8V / 1000 = 9.0432 kWh per battery
    api.systems["sys2"] = {}
    api.devices["sys2"] = [
        {"deviceType": "Battery", "attrMap": {"ratedEnergy": 314}},
        {"deviceType": "Battery", "attrMap": {"ratedEnergy": 314}},
        {"deviceType": "Inverter", "attrMap": {"ratedActivePower": 5.0}},
    ]
    expected_kwh = 2 * 314 * 28.8 / 1000  # = 18.0864
    actual_kwh = api._get_battery_capacity_kwh("sys2")
    assert abs(actual_kwh - expected_kwh) < 0.001, "Capacity summed from Battery devices, expected {:.4f} got {:.4f}".format(expected_kwh, actual_kwh)

    # Current responses give ratedEnergy in kWh, as documented - live device list of a 5-module
    # system, whose system-list batteryCapacity was 45.2. Read as Ah this came to ~1.3kWh.
    api.systems["sys3"] = {}
    api.devices["sys3"] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 12.0}}] + [
        {"deviceType": "Battery", "attrMap": {"ratedEnergy": 9.04, "ratedChargePower": 4.4, "ratedDischargePower": 4.8}} for _ in range(5)
    ]
    actual_kwh = api._get_battery_capacity_kwh("sys3")
    assert abs(actual_kwh - 45.2) < 0.001, "kWh ratedEnergy summed unconverted, expected 45.2 got {:.4f}".format(actual_kwh)

    return failed


def test_sigenergy_publish_system_entities(my_predbat):
    """Test publish_system_entities creates expected HA entities."""
    failed = False
    api = MockSigenergyAPI()

    system_id = "SIG12345"
    slug = api._system_slug(system_id)
    api.systems[system_id] = {"systemName": "My Site", "batteryCapacity": 10.0, "status": "online"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 5.0}}]
    api.energy_flow[system_id] = {
        "batterySoc": 60.0,
        "batteryPower": 2.0,       # kW discharging (Predbat convention: positive=discharge)
        "pvPower": 3.5,             # kW
        "gridPower": 1.0,           # kW export (Predbat convention: positive=export)
        "loadPower": 4.5,
        "evPower": 0.0,
    }
    api.daily_summary[system_id] = {"dailyPowerGeneration": 12.3}
    api.history_totals[system_id] = {"TO_LOAD": 987.6, "FROM_GRID": 500.5, "TO_GRID": 400.4, "FROM_THIRD_PARTY_INV": 55.5}

    run_async(api.publish_system_entities(system_id))

    soc_key = "sensor.predbat_sigenergy_{}_battery_soc".format(slug)
    battery_key = "sensor.predbat_sigenergy_{}_battery_power".format(slug)
    grid_key = "sensor.predbat_sigenergy_{}_grid_power".format(slug)
    pv_key = "sensor.predbat_sigenergy_{}_pv_power".format(slug)
    today_key = "sensor.predbat_sigenergy_{}_pv_today".format(slug)
    load_lifetime_key = "sensor.predbat_sigenergy_{}_load_lifetime".format(slug)
    grid_import_lifetime_key = "sensor.predbat_sigenergy_{}_grid_import_lifetime".format(slug)
    third_party_pv_lifetime_key = "sensor.predbat_sigenergy_{}_third_party_pv_lifetime".format(slug)

    assert soc_key in api.dashboard_items, "Battery SOC entity published"
    soc_kwh = api.dashboard_items[soc_key]["state"]
    assert abs(soc_kwh - 6.0) < 0.01, "SOC kWh = 60% × 10kWh = 6.0, got {}".format(soc_kwh)

    assert battery_key in api.dashboard_items, "Battery power entity published"
    assert api.dashboard_items[battery_key]["state"] == 2000, "Battery 2kW = 2000W"

    assert grid_key in api.dashboard_items, "Grid power entity published"
    # flow["gridPower"] is already in Predbat convention (positive=export) at ingestion - published as-is
    assert api.dashboard_items[grid_key]["state"] == 1000, "Grid power published unchanged: export 1kW -> 1000W"

    assert pv_key in api.dashboard_items, "PV power entity published"
    assert api.dashboard_items[pv_key]["state"] == 3500, "PV 3.5kW = 3500W"

    assert today_key in api.dashboard_items, "PV today entity published"
    assert abs(api.dashboard_items[today_key]["state"] - 12.3) < 0.01, "PV today correct"

    assert load_lifetime_key in api.dashboard_items, "Load lifetime entity published"
    assert abs(api.dashboard_items[load_lifetime_key]["state"] - 987.6) < 0.01, "Load lifetime correct"
    assert grid_import_lifetime_key in api.dashboard_items, "Grid import lifetime entity published"
    assert abs(api.dashboard_items[grid_import_lifetime_key]["state"] - 500.5) < 0.01, "Grid import lifetime correct"
    assert third_party_pv_lifetime_key in api.dashboard_items, "Third-party PV lifetime entity published"
    assert abs(api.dashboard_items[third_party_pv_lifetime_key]["state"] - 55.5) < 0.01, "Third-party PV lifetime correct"

    return failed


def test_sigenergy_publish_system_entities_operational_mode_fallback(my_predbat):
    """Test operational_mode falls back to the REST-sourced current_mode when MQTT hasn't reported yet.

    self.system_status is only ever populated by _handle_mqtt_period (MQTT). Before the first MQTT
    message arrives (e.g. at startup, or if MQTT can't connect), it stays empty and the operational
    mode sensor must not simply read "Unknown" when fetch_current_mode has already obtained a real
    value via REST.
    """
    failed = False
    api = MockSigenergyAPI()

    system_id = "SIG12345"
    slug = api._system_slug(system_id)
    api.systems[system_id] = {"systemName": "My Site", "batteryCapacity": 10.0, "status": "online"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 5.0}}]
    api.energy_flow[system_id] = {"batterySoc": 60.0, "batteryPower": 2.0, "pvPower": 3.5, "gridPower": 1.0, "loadPower": 4.5, "evPower": 0.0}
    api.daily_summary[system_id] = {"dailyPowerGeneration": 12.3}
    api.history_totals[system_id] = {}
    # No system_status entry — MQTT has not delivered a 'period' message yet.
    api.current_mode[system_id] = SIGENERGY_MODE_VPP

    run_async(api.publish_system_entities(system_id))

    mode_key = "sensor.predbat_sigenergy_{}_operational_mode".format(slug)
    assert mode_key in api.dashboard_items, "Operational mode entity published"
    assert api.dashboard_items[mode_key]["state"] == "VPP", "Falls back to REST current_mode, got {}".format(api.dashboard_items[mode_key]["state"])
    assert api.dashboard_items[mode_key]["attributes"]["mode_id"] == SIGENERGY_MODE_VPP, "mode_id reflects fallback current_mode"

    # Once MQTT reports a value, it takes priority over the REST-sourced current_mode.
    api.system_status[system_id] = {"operationalMode": SIGENERGY_MODE_MSC, "systemStatus": 1}
    run_async(api.publish_system_entities(system_id))
    assert api.dashboard_items[mode_key]["state"] == "Maximum Self-Consumption", "MQTT value takes priority once available, got {}".format(api.dashboard_items[mode_key]["state"])

    return failed


def test_sigenergy_publish_system_entities_operational_mode_invalid_value(my_predbat):
    """Test operational_mode reads 'Unknown' rather than mode 0 when the MQTT value is unparsable.

    _safe_float(value) with no explicit default falls back to 0.0 on a bad value, which maps to a
    real mode (0 == Maximum Self-Consumption) instead of Unknown. Both operationalMode and
    systemStatus must pass an explicit default of -1 so an invalid-but-present value still reads
    as Unknown rather than silently reporting a specific (wrong) mode/status.
    """
    failed = False
    api = MockSigenergyAPI()

    system_id = "SIG12345"
    slug = api._system_slug(system_id)
    api.systems[system_id] = {"systemName": "My Site", "batteryCapacity": 10.0, "status": "online"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 5.0}}]
    api.energy_flow[system_id] = {"batterySoc": 60.0, "batteryPower": 2.0, "pvPower": 3.5, "gridPower": 1.0, "loadPower": 4.5, "evPower": 0.0}
    api.daily_summary[system_id] = {"dailyPowerGeneration": 12.3}
    api.history_totals[system_id] = {}
    # Present but unparsable — must not be treated as mode/status 0.
    api.system_status[system_id] = {"operationalMode": "", "systemStatus": None}

    run_async(api.publish_system_entities(system_id))

    mode_key = "sensor.predbat_sigenergy_{}_operational_mode".format(slug)
    assert api.dashboard_items[mode_key]["state"] == "Unknown", "Unparsable operationalMode must read Unknown, not mode 0, got {}".format(api.dashboard_items[mode_key]["state"])
    assert api.dashboard_items[mode_key]["attributes"]["mode_id"] is None, "mode_id must be None, not 0, got {}".format(api.dashboard_items[mode_key]["attributes"]["mode_id"])
    assert api.dashboard_items[mode_key]["attributes"]["system_status"] == "Unknown", "Unparsable systemStatus must read Unknown, not status 0, got {}".format(
        api.dashboard_items[mode_key]["attributes"]["system_status"]
    )
    assert api.dashboard_items[mode_key]["attributes"]["system_status_id"] is None, "system_status_id must be None, not 0, got {}".format(
        api.dashboard_items[mode_key]["attributes"]["system_status_id"]
    )

    return failed


def test_sigenergy_automatic_config(my_predbat):
    """Test automatic_config wires the expected Predbat args."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True

    api.systems = {"SIG001": {"systemName": "Home"}, "SIG002": {"systemName": "Office"}}

    _apply_legacy(api)

    assert "num_inverters" in api.set_args, "num_inverters set"
    assert api.set_args["num_inverters"] == 2, "num_inverters == 2"
    assert api.set_args.get("inverter_type") == ["SIGCLOUD", "SIGCLOUD"], "inverter_type wired"
    assert "soc_kw" in api.set_args, "soc_kw wired"
    assert "battery_power" in api.set_args, "battery_power wired"
    assert "pv_power" in api.set_args, "pv_power wired"
    assert "grid_power" in api.set_args, "grid_power wired"
    assert "inverter_time" in api.set_args, "inverter_time wired"
    assert len(api.set_args["inverter_time"]) == 2, "inverter_time has one entry per system"
    assert api.set_args.get("pv_today") == [
        "sensor.predbat_sigenergy_sig001_pv_lifetime",
        "sensor.predbat_sigenergy_sig002_pv_lifetime",
        "sensor.predbat_sigenergy_sig001_third_party_pv_lifetime",
        "sensor.predbat_sigenergy_sig002_third_party_pv_lifetime",
    ], "pv_today wired to native and third-party PV lifetime totals"
    assert api.set_args.get("load_today") == ["sensor.predbat_sigenergy_sig001_load_lifetime", "sensor.predbat_sigenergy_sig002_load_lifetime"], "load_today wired to lifetime totals"
    assert api.set_args.get("import_today") == ["sensor.predbat_sigenergy_sig001_grid_import_lifetime", "sensor.predbat_sigenergy_sig002_grid_import_lifetime"], "import_today wired to lifetime totals"
    assert api.set_args.get("export_today") == ["sensor.predbat_sigenergy_sig001_grid_export_lifetime", "sensor.predbat_sigenergy_sig002_grid_export_lifetime"], "export_today wired to lifetime totals"
    assert api.set_args.get("export_limit") == ["sensor.predbat_sigenergy_sig001_export_limit", "sensor.predbat_sigenergy_sig002_export_limit"], "export_limit wired to the grid backfeed limit sensors"

    return failed


def test_sigenergy_automatic_config_keeps_user_export_limit(my_predbat):
    """An export_limit the user set in apps.yaml survives automatic_config() rather than being replaced by the sensor."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}}
    api.base.args_from_apps_yaml = {"export_limit": 3680}
    api.args["export_limit"] = 3680

    _apply_legacy(api)

    assert "export_limit" not in api.set_args, "automatic_config must not set export_limit over the user's own, got {}".format(api.set_args.get("export_limit"))
    assert api.args["export_limit"] == 3680, "The user's 3680 W export_limit is kept, got {}".format(api.args["export_limit"])
    assert any("keeping your apps.yaml setting" in m for m in api.log_messages), "Keeping the user's export_limit is logged"

    return failed


def test_sigenergy_publish_export_limit(my_predbat):
    """The grid backfeed limit from an MQTT change message is published as the export limit sensor in W."""
    failed = False
    api = MockSigenergyAPI()

    system_id = "SIG12345"
    slug = api._system_slug(system_id)
    api.systems[system_id] = {"systemName": "My Site"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 12.0}}]

    api._handle_mqtt_change(system_id, {"inverterMaxActivePowerW": "12000.0", "gridMaxBackfeedPowerW": "5000.0"})
    run_async(api.publish_system_entities(system_id))

    key = "sensor.predbat_sigenergy_{}_export_limit".format(slug)
    assert key in api.dashboard_items, "Export limit entity published"
    assert api.dashboard_items[key]["state"] == 5000, "Backfeed limit 5kW published as 5000W, got {}".format(api.dashboard_items[key]["state"])
    assert api.dashboard_items[key]["attributes"].get("unit_of_measurement") == "W", "Export limit is in W so get_arg(required_unit='W') accepts it"

    return failed


def test_sigenergy_publish_export_limit_unknown(my_predbat):
    """With no backfeed limit reported yet the export limit sensor reads 99999 W, i.e. no limit beyond the inverter's own."""
    failed = False
    api = MockSigenergyAPI()

    system_id = "SIG12345"
    slug = api._system_slug(system_id)
    api.systems[system_id] = {"systemName": "My Site"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 12.0}}]

    run_async(api.publish_system_entities(system_id))

    key = "sensor.predbat_sigenergy_{}_export_limit".format(slug)
    assert key in api.dashboard_items, "Export limit entity published"
    assert api.dashboard_items[key]["state"] == 99999, "Unknown backfeed limit published as 99999W, got {}".format(api.dashboard_items[key]["state"])

    return failed


# A real openapi/change message from a plant with a 3.68 kW G98 export cap on a 12 kW inverter (PR #5681 review)
SIGENERGY_LIVE_CHANGE_MESSAGE = {
    "antiReflux": "on",
    "batteryRatedChargePowerW": "13200.0",
    "batteryRatedCapabilityWh": "27120.0",
    "backupCutOffSOC%": "16.0",
    "inverterMaxAbsorptionPowerW": "12000.0",
    "peakShavingStatus": "off",
    "stormWatchStatus": "off",
    "batteryRatedDischargePowerW": "14400.0",
    "inverterMaxActivePowerW": "12000.0",
    "dischargeCutOffSOC%": "0.0",
    "chargeCutOffSOC%": "100.0",
    "peakShavingCutOffSOC%": "0.0",
    "gridMaxBackfeedPowerW": "3680.0",
    "inverterMaxApprentPowerVar": "12000.0",
}


def _published_export_limit(api, system_id):
    """Publish a system's entities and return the state of its export limit sensor."""
    run_async(api.publish_system_entities(system_id))
    return api.dashboard_items["sensor.predbat_sigenergy_{}_export_limit".format(api._system_slug(system_id))]["state"]


def _make_export_limit_api(system_id="SIG12345"):
    """Return a MockSigenergyAPI with one 12 kW system and no export limit reported yet."""
    api = MockSigenergyAPI()
    api.systems[system_id] = {"systemName": "My Site"}
    api.devices[system_id] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 12.0}}]
    return api


def test_sigenergy_export_limit_live_change_message(my_predbat):
    """The live change message (antiReflux on, 3680 W backfeed) publishes a 3680 W export limit."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE))

    state = _published_export_limit(api, "SIG12345")
    assert state == 3680, "antiReflux on with a 3680 W backfeed limit publishes 3680 W, got {}".format(state)

    return failed


def test_sigenergy_export_limit_anti_reflux_off(my_predbat):
    """With antiReflux off the plant is not limiting export, so the backfeed value is ignored and 99999 W is published."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE, antiReflux="off"))

    state = _published_export_limit(api, "SIG12345")
    assert state == 99999, "antiReflux off publishes 99999 W whatever gridMaxBackfeedPowerW says, got {}".format(state)

    return failed


def test_sigenergy_export_limit_anti_reflux_on_zero(my_predbat):
    """With antiReflux on a 0 W backfeed limit means zero export, so 0 W is published rather than no limit."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE, gridMaxBackfeedPowerW="0.0"))

    state = _published_export_limit(api, "SIG12345")
    assert state == 0, "antiReflux on with a 0 W backfeed limit publishes 0 W (zero export), got {}".format(state)

    return failed


def test_sigenergy_export_limit_zero_without_anti_reflux(my_predbat):
    """Without antiReflux a 0 W backfeed limit is ambiguous, so it keeps reading as no limit (99999 W)."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", {"gridMaxBackfeedPowerW": "0.0"})

    state = _published_export_limit(api, "SIG12345")
    assert state == 99999, "A 0 W backfeed limit with no antiReflux flag publishes 99999 W, got {}".format(state)

    return failed


def test_sigenergy_export_limit_partial_change_keeps_limit(my_predbat):
    """A later change message without the export fields leaves the reported limit in place."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE))
    api._handle_mqtt_change("SIG12345", {"backupCutOffSOC%": "20.0"})

    state = _published_export_limit(api, "SIG12345")
    assert state == 3680, "A change message carrying only the reserve keeps the 3680 W limit, got {}".format(state)

    return failed


def test_sigenergy_export_limit_survives_restart(my_predbat):
    """run() persists the reported export limit and load_cached_data() restores it, so a restart doesn't fall back to 99999 W."""
    failed = False
    sid = "SIG12345"
    storage = FakeStorage()

    api = _make_export_limit_api(sid)
    api._mock_storage = storage
    api.current_mode = {sid: SIGENERGY_MODE_VPP}
    api.system_id_filter = {sid}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.apply_controls = AsyncMock()
    api._handle_mqtt_change(sid, dict(SIGENERGY_LIVE_CHANGE_MESSAGE))

    run_async(api.run(seconds=300, first=False))

    restarted = _make_export_limit_api(sid)
    restarted._mock_storage = storage
    run_async(restarted.load_cached_data())

    state = _published_export_limit(restarted, sid)
    assert state == 3680, "The 3680 W limit is restored from the cache after a restart, got {}".format(state)

    return failed


def test_sigenergy_inverter_ceiling_survives_restart(my_predbat):
    """run() persists the inverter's reported power ceilings and load_cached_data() restores them, so a
    restart doesn't fall back to the nameplate when the broker sends only changed fields (#5784)."""
    failed = False
    sid = "SIG12345"
    storage = FakeStorage()

    api = _make_export_limit_api(sid)
    api._mock_storage = storage
    api.current_mode = {sid: SIGENERGY_MODE_VPP}
    api.system_id_filter = {sid}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.apply_controls = AsyncMock()
    api._handle_mqtt_period(sid, {"inverterMaxFeedInActivePowerW": "13200.0", "inverterMaxAbsorptionActivePowerW": "12600.0"})

    run_async(api.run(seconds=300, first=False))

    restarted = _make_export_limit_api(sid)
    restarted._mock_storage = storage
    run_async(restarted.load_cached_data())

    for direction, expected in (("discharge", 13.2), ("charge", 12.6), (None, 13.2)):
        got = restarted._get_inverter_max_power_kw(sid, direction)
        if abs(got - expected) > 1e-9:
            print("ERROR: restored inverter ceiling {} should be {} kW, got {}".format(direction, expected, got))
            failed = True

    return failed


def _published_battery_reserve_min(api, system_id):
    """Publish a system's entities and return its battery reserve min sensor, or None when it was not published."""
    run_async(api.publish_system_entities(system_id))
    return api.dashboard_items.get("sensor.predbat_sigenergy_{}_battery_reserve_min".format(api._system_slug(system_id)))


def test_sigenergy_automatic_config_battery_min_soc(my_predbat):
    """automatic_config() binds battery_min_soc to the backup cut-off sensors, so the plan's floor is the device's own."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}, "SIG002": {"systemName": "Office"}}

    _apply_legacy(api)

    assert api.set_args.get("battery_min_soc") == [
        "sensor.predbat_sigenergy_sig001_battery_reserve_min",
        "sensor.predbat_sigenergy_sig002_battery_reserve_min",
    ], "battery_min_soc wired to the backup cut-off sensors, got {}".format(api.set_args.get("battery_min_soc"))

    return failed


def test_sigenergy_automatic_config_keeps_user_battery_min_soc(my_predbat):
    """A battery_min_soc the user set in apps.yaml survives automatic_config() rather than being replaced by the sensor."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}}
    api.base.args_from_apps_yaml = {"battery_min_soc": 5}
    api.args["battery_min_soc"] = 5

    _apply_legacy(api)

    assert "battery_min_soc" not in api.set_args, "automatic_config must not set battery_min_soc over the user's own, got {}".format(api.set_args.get("battery_min_soc"))
    assert api.args["battery_min_soc"] == 5, "The user's 5% battery_min_soc is kept, got {}".format(api.args["battery_min_soc"])

    return failed


def test_sigenergy_load_lifetime_includes_ac_charger(my_predbat):
    """load_lifetime is TO_LOAD plus the AC EV charger (TO_EVAC), which is also published on its own.

    Figures from a live lifetime sankey: TO_LOAD 3899.57 and TO_EVAC 1291.47 kWh, the two kept apart by
    the API although grid import and the MQTT-derived live load both include the charger.
    """
    failed = False
    api = MockSigenergyAPI()
    api.systems = {"SIG001": {"systemName": "Home"}, "SIG002": {"systemName": "Office"}}
    api.history_totals = {"SIG001": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47, "FROM_GRID": 4292.8}, "SIG002": {"TO_LOAD": 987.6}}

    for system_id in api.systems:
        run_async(api.publish_system_entities(system_id))

    load_with_charger = api.dashboard_items["sensor.predbat_sigenergy_sig001_load_lifetime"]["state"]
    assert abs(load_with_charger - 5191.04) < 0.001, "load_lifetime should be TO_LOAD + TO_EVAC = 5191.04, got {}".format(load_with_charger)
    charger = api.dashboard_items["sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime"]
    assert abs(charger["state"] - 1291.47) < 0.001, "ac_ev_charge_lifetime should be TO_EVAC, got {}".format(charger["state"])
    assert charger["attributes"]["unit_of_measurement"] == "kWh" and charger["attributes"]["state_class"] == "total_increasing", charger["attributes"]

    # A system with no AC charger keeps load_lifetime as TO_LOAD alone, and its charger total reads 0
    load_only = api.dashboard_items["sensor.predbat_sigenergy_sig002_load_lifetime"]["state"]
    assert abs(load_only - 987.6) < 0.001, "load_lifetime without TO_EVAC should be TO_LOAD, got {}".format(load_only)
    assert api.dashboard_items["sensor.predbat_sigenergy_sig002_ac_ev_charge_lifetime"]["state"] == 0, "No TO_EVAC node publishes 0"

    return failed


def _stub_run(api):
    """Stub everything run() fetches, publishes or sends for api's systems, so run() is left to report them."""
    api.current_mode = {sid: SIGENERGY_MODE_VPP for sid in api.systems}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=False)
    api.publish_system_entities = AsyncMock()
    api.apply_controls = AsyncMock()


def _sig_api(history_totals, automatic=True):
    """An API with one system for each entry of history_totals ({system id: lifetime totals})."""
    api = MockSigenergyAPI()
    api.automatic = automatic
    api.systems = {sid: {"systemName": "Home", "deviceList": []} for sid in history_totals}
    api.history_totals = dict(history_totals)
    return api


def _sig_attach(api, base, harness):
    """Register api on base's real Coordinator as sigenergy, reading base's args, and return it."""
    base.component_clock = InstantClock()
    api.base = base
    api.args = base.args
    api.component_name = "sigenergy"
    harness.register("sigenergy", api)
    return api


def _sig_discovery_cycle(api):
    """The discovery calls of one run() cycle, in its order."""
    if not api.automatic_config_done:
        api.automatic_config_done = run_async(api.automatic_config())
    api.refresh_discovery()
    api._log_ev_chargers()


def _sig_cars(history_totals, apps_yaml=None, automatic=True, plan=True):
    """(base, api, harness): _sig_api() on a real Coordinator after a cycle, and with plan another once the first car plan is out. apps_yaml is the snapshot and the starting args."""
    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase(**(apps_yaml or {}))
    harness = CoordinatorHarness(base)
    api = _sig_attach(_sig_api(history_totals, automatic), base, harness)
    _sig_discovery_cycle(api)
    harness.coordinator.configure()
    if plan:
        base.car_plan_published = base.now_utc
        _sig_discovery_cycle(api)
    return base, api, harness


def _sig_ev_lines(api):
    """The lines api has logged about its EV chargers and car_charging_energy."""
    return [line for line in api.log_messages if "EV charger(s) found" in line]


def test_sigenergy_automatic_config_maps_ac_charger_energy(my_predbat):
    """car_charging_energy is bound to the AC charger lifetime of only the systems whose history lists TO_EVAC."""
    base, api, _ = _sig_cars({"SIG001": {"TO_LOAD": 987.6}, "SIG002": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47}})
    assert base.args["car_charging_energy"] == ["sensor.predbat_sigenergy_sig002_ac_ev_charge_lifetime"], "car_charging_energy should name SIG002's charger only, got {}".format(base.args["car_charging_energy"])
    # load_today is unchanged: the same load_lifetime sensors, which now carry the charger themselves
    assert base.args["load_today"] == ["sensor.predbat_sigenergy_sig001_load_lifetime", "sensor.predbat_sigenergy_sig002_load_lifetime"], base.args["load_today"]
    return False


def test_sigenergy_load_lifetime_includes_dc_charger(my_predbat):
    """load_lifetime is TO_LOAD plus the DC EV charger (TO_EVDC), published again as dc_ev_charge_lifetime.

    TO_LOAD leaves the DC charger out: on a live DC-charger site an overnight car charge balanced only
    with TO_EVDC as its own branch (import 41.31 + battery discharge 0.21 = TO_LOAD 15.11 + TO_EVDC
    26.24 + battery charge 0.18). ev_charge_lifetime keeps publishing TO_EVDC under its old name.
    """
    failed = False
    api = MockSigenergyAPI()
    api.systems = {"SIG001": {"systemName": "Home"}, "SIG002": {"systemName": "Office"}}
    api.history_totals = {
        "SIG001": {"TO_LOAD": 13027.85, "TO_EVDC": 3508.34, "FROM_GRID": 9191.04},
        "SIG002": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47, "TO_EVDC": 100.0},
    }

    for system_id in api.systems:
        run_async(api.publish_system_entities(system_id))

    load_dc = api.dashboard_items["sensor.predbat_sigenergy_sig001_load_lifetime"]["state"]
    assert abs(load_dc - 16536.19) < 0.001, "load_lifetime should be TO_LOAD + TO_EVDC = 16536.19, got {}".format(load_dc)
    dc = api.dashboard_items["sensor.predbat_sigenergy_sig001_dc_ev_charge_lifetime"]
    assert abs(dc["state"] - 3508.34) < 0.001, "dc_ev_charge_lifetime should be TO_EVDC, got {}".format(dc["state"])
    assert dc["attributes"]["unit_of_measurement"] == "kWh" and dc["attributes"]["state_class"] == "total_increasing", dc["attributes"]
    assert abs(api.dashboard_items["sensor.predbat_sigenergy_sig001_ev_charge_lifetime"]["state"] - 3508.34) < 0.001, "ev_charge_lifetime is still published"

    # Both chargers on one system are both in the load
    load_both = api.dashboard_items["sensor.predbat_sigenergy_sig002_load_lifetime"]["state"]
    assert abs(load_both - 5291.04) < 0.001, "load_lifetime should be TO_LOAD + TO_EVAC + TO_EVDC = 5291.04, got {}".format(load_both)

    return failed


def test_sigenergy_automatic_config_maps_dc_charger_energy(my_predbat):
    """car_charging_energy is bound to the DC charger's dc_ev_charge_lifetime, never the old ev_charge_lifetime.

    ev_charge_lifetime has history from before load_lifetime held the DC charger, so subtracting it would
    take the car out of days whose load never held it. AC and DC chargers are bound side by side.
    """
    base, _, _ = _sig_cars({"SIG001": {"TO_LOAD": 13027.85, "TO_EVDC": 3508.34, "TO_EVAC": 0.0}})
    assert base.args["car_charging_energy"] == ["sensor.predbat_sigenergy_sig001_dc_ev_charge_lifetime"], "DC only: got {}".format(base.args["car_charging_energy"])

    # AC and DC, across two systems
    base, api, _ = _sig_cars({"SIG001": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47, "TO_EVDC": 100.0}, "SIG002": {"TO_LOAD": 987.6, "TO_EVDC": 3508.34}, "SIG003": {"TO_LOAD": 50.0}})
    expected = [
        "sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime",
        "sensor.predbat_sigenergy_sig001_dc_ev_charge_lifetime",
        "sensor.predbat_sigenergy_sig002_dc_ev_charge_lifetime",
    ]
    assert base.args["car_charging_energy"] == expected, "AC and DC: got {}".format(base.args["car_charging_energy"])
    assert len(_sig_ev_lines(api)) == 1 and "3 EV charger(s) found, car_charging_energy mapped to their lifetime energy" in _sig_ev_lines(api)[0], api.log_messages
    return False


def test_sigenergy_ac_and_dc_records(my_predbat):
    """Each charger that has recorded energy is a record of its own, the AC one first, with its energy and no car; reported with automatic off too."""
    for automatic in (True, False):
        base, api, harness = _sig_cars({"SIG001": {"TO_EVAC": 1291.47, "TO_EVDC": 100.0}, "SIG-002": {"TO_EVAC": 0.0}}, automatic=automatic)
        assert harness.coordinator.charger_records("sigenergy") == [
            {
                "device_id": "sigenergy:{}:sig001".format(kind),
                "connection": "cloud",
                "entities": {"car_charging_energy": {"entity_id": "sensor.predbat_sigenergy_sig001_{}_ev_charge_lifetime".format(leaf), "access": "r", "domain": "sensor", "unit": "kWh"}},
            }
            for kind, leaf in (("evac", "ac"), ("evdc", "dc"))
        ], harness.coordinator.charger_records("sigenergy")
        assert ("car_charging_energy" in base.args) is automatic and "num_cars" not in base.args and "car_charging_power" not in base.args, base.args
        told = api.discovery_charger_car("sigenergy:evac:sig001")
        assert (told is not None and told[0] is None) if automatic else told is None, told
        if not automatic:
            assert _sig_ev_lines(api) == [], api.log_messages
    return False


def test_sigenergy_keeps_user_energy(my_predbat):
    """On its own Sigenergy leaves a car_charging_energy the user wrote, and once the first plan is out says once which sensors to add to it."""
    ac, dc = ("sensor.predbat_sigenergy_sig001_{}_ev_charge_lifetime".format(leaf) for leaf in ("ac", "dc"))
    totals = {"SIG001": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47, "TO_EVDC": 100.0}}
    for value, missing in (("sensor.my_charger_energy", (ac, dc)), (["sensor.my_charger_energy", ac], (dc,)), ([dc, ac], ())):
        base, api, _ = _sig_cars(totals, apps_yaml={"car_charging_energy": value}, plan=False)
        assert base.args["car_charging_energy"] == value and _sig_ev_lines(api) == [], "nothing is said during start up"
        base.car_plan_published = base.now_utc
        for _ in range(3):
            _sig_discovery_cycle(api)
        assert base.args["car_charging_energy"] == value, base.args["car_charging_energy"]
        lines = _sig_ev_lines(api)
        assert len(lines) == 1, lines
        if missing:
            assert "car_charging_energy is set in apps.yaml so it is kept" in lines[0] and "so add {} to your".format(", ".join(missing)) in lines[0], lines
        else:
            assert "mapped to their lifetime energy" in lines[0], lines
    return False


def test_sigenergy_ignores_unset_energy(my_predbat):
    """A pattern that matches nothing, as in templates/sigenergy_cloud.yaml, or an empty setting is no value: the chargers are mapped, and stay mapped once Predbat has dropped the pattern."""
    totals = {"SIG001": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47}}
    charger = "sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime"
    for value in ("re:(sensor.no_such_charger)", ["re:(sensor.no_such_charger)"], "", []):
        base, api, harness = _sig_cars(totals, apps_yaml={"car_charging_energy": value})
        harness.coordinator.configure()
        _sig_discovery_cycle(api)
        assert base.args["car_charging_energy"] == [charger], base.args["car_charging_energy"]
        lines = _sig_ev_lines(api)
        assert len(lines) == 1 and "mapped to their lifetime energy" in lines[0], lines

    # Without a charger there is nothing to map, and the pattern is left for Predbat to drop
    base, _, _ = _sig_cars({"SIG001": {"TO_LOAD": 3899.57}}, apps_yaml={"car_charging_energy": "re:(sensor.no_such_charger)"})
    assert base.args["car_charging_energy"] == "re:(sensor.no_such_charger)", base.args["car_charging_energy"]
    return False


def test_sigenergy_keeps_user_energy_matched_pattern_and_template(my_predbat):
    """A pattern that found a sensor is the user's own value and is kept; a template naming the charger's sensor lists it."""
    import types

    from userinterface import UserInterface

    totals = {"SIG001": {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47}}
    # As auto_config() leaves it: apps.yaml still has the pattern, the live setting the sensor it found
    base, api, harness = _sig_cars(totals, apps_yaml={"car_charging_energy": "sensor.myenergi_zappi_1_charge_added_session"}, plan=False)
    base.args_from_apps_yaml["car_charging_energy"] = "re:(sensor.myenergi_zappi_[0-9a-z]+_charge_added_session)"
    harness.coordinator.configure()
    base.car_plan_published = base.now_utc
    _sig_discovery_cycle(api)
    assert base.args["car_charging_energy"] == "sensor.myenergi_zappi_1_charge_added_session", base.args["car_charging_energy"]
    lines = _sig_ev_lines(api)
    assert len(lines) == 1 and "is set in apps.yaml so it is kept" in lines[0], lines

    template = {"system": "sig001", "car_charging_energy": ["sensor.predbat_sigenergy_{system}_ac_ev_charge_lifetime"]}
    base, api, _ = _sig_cars(totals, apps_yaml=template, plan=False)
    base.get_arg = types.MethodType(UserInterface.get_arg, base)
    base.resolve_arg = types.MethodType(UserInterface.resolve_arg, base)
    api.get_arg = base.get_arg
    base.car_plan_published = base.now_utc
    _sig_discovery_cycle(api)
    assert base.args["car_charging_energy"] == template["car_charging_energy"], base.args["car_charging_energy"]
    assert len(_sig_ev_lines(api)) == 1 and "mapped to their lifetime energy" in _sig_ev_lines(api)[0], _sig_ev_lines(api)
    return False


def test_sigenergy_restart_keeps_its_chargers(my_predbat):
    """A restarted component whose first history fetch fails leaves the charger the previous instance reported."""
    base, _, harness = _sig_cars({"SIG001": {"TO_EVAC": 1291.47}})
    before = list(base.args["car_charging_energy"])
    api = _sig_attach(_sig_api({"SIG001": {}}), base, harness)
    _sig_discovery_cycle(api)
    assert base.args["car_charging_energy"] == before, base.args["car_charging_energy"]
    # Without a previous instance there is nothing to say it has one
    base, _, _ = _sig_cars({"SIG001": {}})
    assert "car_charging_energy" not in base.args, base.args
    return False


def test_sigenergy_failed_car_pass_is_retried(my_predbat):
    """A car pass that failed is run again next cycle, though the report has not changed, and nothing says the charger is mapped before that."""
    base, api, _ = _sig_cars({"SIG001": {"TO_EVAC": 0.0}})
    real_set_arg = base.set_arg
    lines = _sig_ev_lines(api)

    def set_arg(key, value, index=None):
        """Fail on the energy."""
        if key == "car_charging_energy":
            raise ValueError("boom")
        real_set_arg(key, value, index=index)

    base.set_arg = set_arg
    api.history_totals = {"SIG001": {"TO_EVAC": 5.0}}
    _sig_discovery_cycle(api)
    assert "car_charging_energy" not in base.args and _sig_ev_lines(api) == lines, _sig_ev_lines(api)
    base.set_arg = real_set_arg
    _sig_discovery_cycle(api)
    assert base.args["car_charging_energy"] == ["sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime"], base.args
    assert "mapped to their lifetime energy" in _sig_ev_lines(api)[-1], _sig_ev_lines(api)
    return False


def test_sigenergy_quiet_while_the_car_pass_fails(my_predbat):
    """While the coordinator's car pass keeps failing nothing is said about car_charging_energy, as what it holds is not what it will."""
    for totals, apps_yaml, expected in (
        ({"TO_EVAC": 5.0}, {"car_charging_energy": "sensor.my_charger_energy"}, "so it is kept"),
        ({"TO_EVAC": 0.0}, None, "is left unset"),
    ):
        base, api, harness = _sig_cars({"SIG001": totals}, apps_yaml=apps_yaml, plan=False)

        def lines(api=api):
            """Everything said about car_charging_energy."""
            return [line for line in api.log_messages if "car_charging_energy" in line]

        run_pass = harness.coordinator._car_pass
        harness.coordinator._car_pass = MagicMock(side_effect=ValueError("boom"))
        base.car_plan_published = base.now_utc
        # Another integration's change runs the pass that fails, and Sigenergy's own retries of it do too
        harness.coordinator.configure()
        for _ in range(2):
            _sig_discovery_cycle(api)
        assert api.discovery_car_pass_failed() and lines() == [], lines()
        harness.coordinator._car_pass = run_pass
        for _ in range(2):
            _sig_discovery_cycle(api)
        assert len(lines()) == 1 and expected in lines()[0], lines()
    return False


def test_sigenergy_automatic_config_no_ac_charger(my_predbat):
    """With no TO_EVAC in any system's history, car_charging_energy is left unset so the threshold heuristic still applies."""
    base, _, _ = _sig_cars({"SIG001": {"TO_LOAD": 987.6, "TO_EVDC": 0.0}})
    assert "car_charging_energy" not in base.args, "car_charging_energy must not be set without an AC charger, got {}".format(base.args.get("car_charging_energy"))
    return False


def test_sigenergy_automatic_config_zero_ac_charger(my_predbat):
    """A TO_EVAC node reading 0 does not bind car_charging_energy, so the threshold heuristic still covers any other charger.

    Whether the API omits TO_EVAC on a system with no AC charger or returns it at 0 is not known, so the
    binding must not depend on the node merely being present. The log must not claim the user's own
    car_charging_energy was left unset either.
    """
    totals = {"SIG001": {"TO_LOAD": 987.6, "TO_EVDC": 0.0, "TO_EVAC": 0.0}}
    base, api, _ = _sig_cars(totals)
    assert "car_charging_energy" not in base.args, "a zero TO_EVAC must not bind car_charging_energy, got {}".format(base.args.get("car_charging_energy"))
    _sig_discovery_cycle(api)
    assert len([line for line in api.log_messages if "car_charging_energy is left unset" in line]) == 1, api.log_messages

    # No charger, but the user set their own car_charging_energy: the log must not say it is unset
    base, api, _ = _sig_cars(totals, apps_yaml={"car_charging_energy": "sensor.my_charger_energy"})
    assert base.args["car_charging_energy"] == "sensor.my_charger_energy", base.args["car_charging_energy"]
    assert not any("left unset" in message for message in api.log_messages), api.log_messages
    return False


def test_sigenergy_run_binds_ac_charger_after_history_refresh(my_predbat):
    """car_charging_energy is bound when a later history refresh first shows the AC charger, not only at startup.

    The first run can see a history_totals cache restored from before the charger was read (or a failed
    first fetch). The report is built again each cycle, and logged only when it changes.
    """
    # The restored cache predates TO_EVAC, so nothing is bound
    base, api, harness = _sig_cars({"SIG001": {"TO_LOAD": 3899.57}})
    _stub_run(api)
    assert "car_charging_energy" not in base.args, base.args.get("car_charging_energy")

    async def _fetch_history(system_id):
        """Stand in for a history fetch that now reports the AC charger."""
        api.history_totals[system_id] = {"TO_LOAD": 3899.57, "TO_EVAC": 1291.47}
        return True

    api.fetch_history_totals = AsyncMock(side_effect=_fetch_history)
    assert run_async(api.run(seconds=300, first=False)) is True
    assert base.args["car_charging_energy"] == ["sensor.predbat_sigenergy_sig001_ac_ev_charge_lifetime"], base.args["car_charging_energy"]
    assert len([line for line in _sig_ev_lines(api) if "mapped to their lifetime energy" in line]) == 1, _sig_ev_lines(api)

    # A further refresh with the same chargers neither writes nor logs again
    writes = []
    real_set_arg = base.set_arg
    base.set_arg = lambda *args, **kwargs: (writes.append(args), real_set_arg(*args, **kwargs))
    api.data_age = {}
    lines = len(harness.log_lines)
    assert run_async(api.run(seconds=600, first=False)) is True
    assert writes == [] and harness.log_lines[lines:] == [], (writes, harness.log_lines[lines:])
    assert len([line for line in _sig_ev_lines(api) if "mapped to their lifetime energy" in line]) == 1, _sig_ev_lines(api)
    return False


def test_sigenergy_battery_reserve_min_live_change_message(my_predbat):
    """The live change message's backupCutOffSOC% (16%) is published as the battery reserve min sensor in %."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE))

    item = _published_battery_reserve_min(api, "SIG12345")
    assert item is not None, "Battery reserve min entity published once the backup cut-off is known"
    assert item["state"] == 16, "backupCutOffSOC% 16.0 publishes 16, got {}".format(item["state"])
    assert item["attributes"].get("unit_of_measurement") == "%", "Battery reserve min is in % so get_arg(required_unit='%') accepts it"

    return failed


def test_sigenergy_battery_reserve_min_zero(my_predbat):
    """A 0% backup cut-off is a real floor of 0%, published as 0 rather than dropped as falsy."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE, **{"backupCutOffSOC%": "0.0"}))

    item = _published_battery_reserve_min(api, "SIG12345")
    assert item is not None, "A 0% backup cut-off is published"
    assert item["state"] == 0, "backupCutOffSOC% 0.0 publishes 0, got {}".format(item["state"])

    return failed


def test_sigenergy_battery_reserve_min_unknown(my_predbat):
    """Until the plant reports its backup cut-off the sensor is not published, so battery_min_soc keeps Predbat's own default."""
    failed = False
    api = _make_export_limit_api()

    item = _published_battery_reserve_min(api, "SIG12345")
    assert item is None, "No battery reserve min entity before the backup cut-off is known, got {}".format(item)

    return failed


def test_sigenergy_battery_reserve_min_partial_change_keeps_value(my_predbat):
    """A later change message without backupCutOffSOC% leaves the reported cut-off in place."""
    failed = False
    api = _make_export_limit_api()

    api._handle_mqtt_change("SIG12345", dict(SIGENERGY_LIVE_CHANGE_MESSAGE))
    api._handle_mqtt_change("SIG12345", {"gridMaxBackfeedPowerW": "5000.0"})

    item = _published_battery_reserve_min(api, "SIG12345")
    assert item is not None and item["state"] == 16, "A change message without the cut-off keeps 16%, got {}".format(item)

    return failed


def test_sigenergy_battery_reserve_min_survives_restart(my_predbat):
    """run() persists the backup cut-off and load_cached_data() restores it, so a restart doesn't fall back to the 4% default."""
    failed = False
    sid = "SIG12345"
    storage = FakeStorage()

    api = _make_export_limit_api(sid)
    api._mock_storage = storage
    api.current_mode = {sid: SIGENERGY_MODE_VPP}
    api.system_id_filter = {sid}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.apply_controls = AsyncMock()
    api._handle_mqtt_change(sid, dict(SIGENERGY_LIVE_CHANGE_MESSAGE, **{"backupCutOffSOC%": "0.0"}))

    run_async(api.run(seconds=300, first=False))

    restarted = _make_export_limit_api(sid)
    restarted._mock_storage = storage
    run_async(restarted.load_cached_data())

    item = _published_battery_reserve_min(restarted, sid)
    assert item is not None and item["state"] == 0, "The 0% cut-off is restored from the cache after a restart, got {}".format(item)

    return failed


def test_sigenergy_fetch_controls(my_predbat):
    """Test fetch_controls reads default values when entities have no state."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []

    run_async(api.fetch_controls(system_id))

    assert system_id in api.controls, "Controls entry created"
    assert "charge" in api.controls[system_id], "charge key present"
    assert "export" in api.controls[system_id], "export key present"
    assert api.controls[system_id]["charge"].get("enable") is False, "charge enable defaults off"
    assert api.controls[system_id]["export"].get("enable") is False, "export enable defaults off"

    return failed


def test_sigenergy_publish_controls(my_predbat):
    """Test publish_controls creates HA switch/select/number entities."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []
    api.controls[system_id] = {
        "charge": {"start_time": "01:00:00", "end_time": "05:00:00", "enable": False, "target_soc": 100, "rate": 2000},
        "export": {"start_time": "17:00:00", "end_time": "19:00:00", "enable": False, "target_soc": 20, "rate": 2000},
        "reserve": 10,
    }

    run_async(api.publish_controls(system_id))

    slug = api._system_slug(system_id)
    charge_enable_key = "switch.predbat_sigenergy_{}_charge_enable".format(slug)
    export_start_key = "select.predbat_sigenergy_{}_export_start_time".format(slug)
    reserve_key = "number.predbat_sigenergy_{}_reserve".format(slug)

    assert charge_enable_key in api.dashboard_items, "Charge enable switch published: {}".format(charge_enable_key)
    assert export_start_key in api.dashboard_items, "Export start time select published"
    assert reserve_key in api.dashboard_items, "Reserve number published"

    # Options must be HH:MM:SS to match what inverter.adjust_charge_window writes
    export_start_opts = api.dashboard_items[export_start_key]["attributes"].get("options", [])
    assert "17:00:00" in export_start_opts, "HH:MM:SS option present in select options"
    assert "17:00" not in export_start_opts, "Plain HH:MM must not appear in select options"

    return failed


def test_sigenergy_parse_entity_system(my_predbat):
    """Test _parse_entity_system correctly decodes entity IDs."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG12345"
    api.systems[system_id] = {}
    api.controls[system_id] = {}

    slug = api._system_slug(system_id)

    entity_id = "switch.predbat_sigenergy_{}_charge_enable".format(slug)
    sid, direction, field = api._parse_entity_system(entity_id)
    assert sid == system_id, "System ID parsed: got {}".format(sid)
    assert direction == "charge", "Direction parsed"
    assert field == "enable", "Field parsed"

    entity_id2 = "number.predbat_sigenergy_{}_reserve".format(slug)
    sid2, direction2, field2 = api._parse_entity_system(entity_id2)
    assert sid2 == system_id, "System ID parsed for global field"
    assert direction2 is None, "No direction for global field"
    assert field2 == "reserve", "Global field name parsed"

    return failed


def test_sigenergy_apply_service_to_toggle(my_predbat):
    """Test _apply_service_to_toggle correctly maps service strings."""
    failed = False
    api = MockSigenergyAPI()

    assert api._apply_service_to_toggle(False, "turn_on") is True, "turn_on → True"
    assert api._apply_service_to_toggle(True, "turn_off") is False, "turn_off → False"
    assert api._apply_service_to_toggle(False, "toggle") is True, "toggle False → True"
    assert api._apply_service_to_toggle(True, "toggle") is False, "toggle True → False"
    assert api._apply_service_to_toggle(True, "unknown") is True, "unknown keeps current"

    return failed


def test_sigenergy_get_access_token_success(my_predbat):
    """Test get_access_token caches the token on success."""
    failed = False
    api = MockSigenergyAPI()

    fake_response = {
        "code": 0,
        "data": {
            "accessToken": "test_token_abc",
            "expiresIn": 43200,
            "tokenType": "Bearer",
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        token = run_async(api.get_access_token())

    assert token == "test_token_abc", "Token returned: {}".format(token)
    assert api.access_token == "test_token_abc", "Token cached"
    assert api.token_expires_at > 0, "Expiry set"

    # Second call should use cache without hitting the network
    token2 = run_async(api.get_access_token())
    assert token2 == "test_token_abc", "Cached token returned on second call"

    return failed


def test_sigenergy_get_access_token_failure(my_predbat):
    """Test get_access_token returns None on API error."""
    failed = False
    api = MockSigenergyAPI()

    fake_response = {"code": 10001, "msg": "Invalid key"}

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        token = run_async(api.get_access_token())

    assert token is None, "None returned on API error"
    assert api.access_token is None, "Token not cached on failure"

    return failed


def test_sigenergy_get_access_token_retry(my_predbat):
    """Test get_access_token retries on transient errors then succeeds."""
    failed = False
    api = MockSigenergyAPI()

    attempt_count = {"n": 0}

    # First two calls raise a timeout; third succeeds
    success_response = _make_mock_response(status=200, json_data={"code": 0, "data": {"accessToken": "retried_token", "expiresIn": 43200}})
    success_session = _make_mock_session(success_response)

    call_log = []

    class SequencedSession:
        """Return failure sessions then success session."""
        def __init__(self, *args, **kwargs):
            attempt_count["n"] += 1
            self._n = attempt_count["n"]

        async def __aenter__(self):
            call_log.append(self._n)
            if self._n < 3:
                raise asyncio.TimeoutError()
            return await success_session.__aenter__()

        async def __aexit__(self, *args):
            if self._n >= 3:
                await success_session.__aexit__(*args)

    with patch("sigenergy.aiohttp.ClientSession", SequencedSession):
        token = run_async(api.get_access_token())

    assert token == "retried_token", "Token returned after retry: {}".format(token)
    assert attempt_count["n"] == 3, "Exactly 3 attempts made, got {}".format(attempt_count["n"])
    assert any("timed out" in m for m in api.log_messages), "Timeout warning logged"

    return failed


def test_sigenergy_get_access_token_no_retry_on_api_error(my_predbat):
    """Test get_access_token does not retry after a permanent API rejection."""
    failed = False
    api = MockSigenergyAPI()

    attempt_count = {"n": 0}
    fake_response = {"code": 11003, "msg": "authentication failed"}

    mock_response = _make_mock_response(status=200, json_data=fake_response)

    class CountingSession:
        """Count how many times a session is created."""
        def __init__(self, *args, **kwargs):
            attempt_count["n"] += 1

        async def __aenter__(self):
            return await _make_mock_session(mock_response).__aenter__()

        async def __aexit__(self, *args):
            pass

    with patch("sigenergy.aiohttp.ClientSession", CountingSession):
        token = run_async(api.get_access_token())

    assert token is None, "None returned on permanent API error"
    assert attempt_count["n"] == 1, "Only one attempt made for API rejection, got {}".format(attempt_count["n"])

    return failed


class _ScriptedAuthSession:
    """aiohttp.ClientSession stand-in that answers each login POST with the next scripted body and counts them."""

    def __init__(self, bodies):
        self.bodies = list(bodies)
        self.posts = 0

    def __call__(self, *args, **kwargs):
        body = self.bodies[min(self.posts, len(self.bodies) - 1)]
        self.posts += 1
        return _make_mock_session(_make_mock_response(status=200, json_data=body))


def test_sigenergy_auth_rejection_cools_down(my_predbat):
    """After the login endpoint rejects the key, further calls skip the login until the cooldown has passed."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api = MockSigenergyAPI()
    clock = VirtualClock()
    session = _ScriptedAuthSession([{"code": 1201, "msg": "Access restriction"}, {"code": 0, "data": {"accessToken": "tok_after", "expiresIn": 43200}}])
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", session):
        assert run_async_real(api.get_access_token()) is None, "rejected login gives no token"
        assert session.posts == 1, "one login attempt for a rejection, got {}".format(session.posts)
        clock.mono += backoff[0] - 1
        for _ in range(5):
            assert run_async_real(api.get_access_token()) is None, "no token while cooling down"
        assert session.posts == 1, "no login attempts inside the cooldown, got {}".format(session.posts)
        clock.mono += 1
        assert run_async_real(api.get_access_token()) == "tok_after", "login retried once the cooldown passed"
        assert session.posts == 2, "exactly one more login attempt, got {}".format(session.posts)
    return failed


def test_sigenergy_auth_rejection_backoff_escalates_and_resets(my_predbat):
    """Repeated rejections lengthen the cooldown up to its cap; a successful login resets it."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api = MockSigenergyAPI()
    clock = VirtualClock()
    reject = {"code": 2036, "msg": "client token requested too frequently"}
    ok = {"code": 0, "data": {"accessToken": "tok", "expiresIn": 43200}}
    session = _ScriptedAuthSession([reject] * (len(backoff) + 2) + [ok, reject])
    waits = []
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", session):
        for _ in range(len(backoff) + 2):
            before = session.posts
            assert run_async_real(api.get_access_token()) is None
            assert session.posts == before + 1, "each call after a cooldown makes one login attempt"
            waits.append(api._auth_retry_at - clock.mono)
            clock.mono = api._auth_retry_at
        assert waits == backoff + [backoff[-1]] * 2, "cooldown escalates then caps, got {}".format(waits)
        assert run_async_real(api.get_access_token()) == "tok", "login succeeds once allowed"
        api.access_token = None  # force a fresh login, as a 401 would
        assert run_async_real(api.get_access_token()) is None
        assert api._auth_retry_at - clock.mono == backoff[0], "a success resets the backoff to its first step"
    return failed


def test_sigenergy_auth_concurrent_callers_single_login(my_predbat):
    """Two tasks needing a token at once make one login and count one rejection."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api = MockSigenergyAPI()
    clock = VirtualClock()
    posts = {"n": 0}

    def make_session(*args, **kwargs):
        posts["n"] += 1
        response = _make_mock_response(status=200)

        async def slow_json(*a, **k):
            await asyncio.sleep(0)  # yield so the other caller reaches the login while this one is in flight
            await asyncio.sleep(0)
            return {"code": 1201, "msg": "Access restriction"}

        response.json = slow_json
        return _make_mock_session(response)

    async def both():
        return await asyncio.gather(api.get_access_token(), api.get_access_token())

    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", make_session):
        results = run_async_real(both())
    assert results == [None, None], "both callers get no token"
    assert posts["n"] == 1, "one login for two concurrent callers, got {}".format(posts["n"])
    assert api._auth_failures == 1, "one rejection counted, got {}".format(api._auth_failures)
    assert api._auth_retry_at - clock.mono == backoff[0], "first-step cooldown, got {}".format(api._auth_retry_at - clock.mono)
    return failed


def _oauth_sigenergy_api(answers):
    """A SigenergyAPI in oauth mode whose refresh service answers from the list in turn; records each call."""
    api = MockSigenergyAPI()
    api.initialize(app_key="test_app_key", auth_method="oauth", mqtt_host="mqtt.invalid")
    api._command_delay = 0
    calls = []

    async def refresh_provider(instance_id, provider, token_hash, **kwargs):
        calls.append({"provider": provider, "token_hash": token_hash, **kwargs})
        return answers[min(len(calls), len(answers)) - 1]

    api.base.oauth_refresh_provider = refresh_provider
    return api, calls


OAUTH_CLOCK_WALL = VirtualClock().wall


def _oauth_answer(token, token_hash, hours=6):
    """A successful oauth-refresh reply for token, expiring hours after VirtualClock's starting wall time."""
    expires = datetime.fromtimestamp(OAUTH_CLOCK_WALL, timezone.utc) + timedelta(hours=hours)
    return {"success": True, "access_token": token, "expires_at": expires.isoformat(), "token_hash": token_hash}


def _no_login_session(*args, **kwargs):
    """ClientSession stand-in for oauth mode: any HTTP use at all is a failure."""
    raise AssertionError("oauth mode must not call the Sigenergy login endpoint")


def test_sigenergy_oauth_token_from_refresh_service(my_predbat):
    """In oauth mode the token comes from the refresh service, is cached until near expiry, and no login is posted."""
    failed = False
    api, calls = _oauth_sigenergy_api([_oauth_answer("shared", "h1")])
    clock = VirtualClock()
    assert api.app_secret is None, "no app secret is needed"
    with _api_clock(api, clock), patch("sigenergy.aiohttp.ClientSession", _no_login_session):
        assert run_async_real(api.get_access_token()) == "shared"
        assert run_async_real(api.get_access_token()) == "shared"
    assert len(calls) == 1, "one refresh for two token reads, got {}".format(len(calls))
    assert calls[0]["provider"] == "sigenergy" and "force" not in calls[0], "a routine refresh is not forced: {}".format(calls[0])
    assert api.token_hash == "h1", "the service's token hash is kept to echo back"
    return failed


def test_sigenergy_oauth_no_token_holds_off(my_predbat):
    """A refresh that gives no token (rate_limited) is not asked again until the cooldown has passed."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api, calls = _oauth_sigenergy_api([{"success": False, "error": "rate_limited", "retry_after": 60}, _oauth_answer("shared", "h1")])
    clock = VirtualClock()
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", _no_login_session):
        assert run_async_real(api.get_access_token()) is None
        for _ in range(5):
            assert run_async_real(api.get_access_token()) is None, "no token inside the cooldown"
        assert len(calls) == 1, "the service is not polled inside the cooldown, got {} calls".format(len(calls))
        clock.mono += backoff[0]
        assert run_async_real(api.get_access_token()) == "shared", "asked again once the cooldown passed"
    assert len(calls) == 2
    assert not api.oauth_failed, "rate_limited must never latch oauth_failed"
    return failed


def _sequenced_get_session(statuses_and_bodies, seen_auth):
    """ClientSession factory whose GETs answer in turn, recording each Authorization header."""
    state = {"n": 0}

    def factory(*args, **kwargs):
        status, body = statuses_and_bodies[min(state["n"], len(statuses_and_bodies) - 1)]
        state["n"] += 1
        session = _make_mock_session(_make_mock_response(status=status, json_data=body))
        inner_get = session.get

        def get(url, headers=None, params=None):
            seen_auth.append(headers.get("Authorization"))
            return inner_get(url, headers=headers, params=params)

        session.get = get
        return session

    return factory


def test_sigenergy_oauth_401_forces_refresh_and_retries(my_predbat):
    """A 401 in oauth mode forces one refresh naming the rejected token, then retries with the new token."""
    failed = False
    api, calls = _oauth_sigenergy_api([_oauth_answer("old", "h-old"), _oauth_answer("new", "h-new")])
    clock = VirtualClock()
    seen = []
    factory = _sequenced_get_session([(401, {}), (200, {"code": 0, "data": {"ok": 1}})], seen)
    with _api_clock(api, clock), patch("sigenergy.aiohttp.ClientSession", factory):
        result = run_async_real(api._request("GET", "/openapi/test"))
    assert result == {"ok": 1}, "request retried after the refresh, got {}".format(result)
    assert seen == ["Bearer old", "Bearer new"], "retried with the new token: {}".format(seen)
    assert len(calls) == 2 and calls[1].get("force") is True and calls[1].get("reason") == "401", "second refresh forced: {}".format(calls)
    assert calls[1]["token_hash"] == "h-old", "the forced refresh names the rejected token"
    return failed


def test_sigenergy_oauth_401_after_another_task_refreshed(my_predbat):
    """A 401 on a token another task has already replaced retries with the replacement, without forcing again."""
    failed = False
    api, calls = _oauth_sigenergy_api([_oauth_answer("new", "h-new")])
    api.access_token = "new"
    api.token_hash = "h-new"
    api.token_expires_at = OAUTH_CLOCK_WALL + 6 * 3600
    clock = VirtualClock()
    with _api_clock(api, clock):
        token = run_async_real(api._oauth_after_401("old"))
    assert token == "new", "the replacement token is used"
    assert calls == [], "no forced refresh for a token that is no longer held, got {}".format(calls)
    api._oauth_rejected_token = "new"
    with _api_clock(api, clock):
        assert run_async_real(api._oauth_after_401("old")) is None, "a replacement that was itself refused is not handed out"
    assert calls == []
    return failed


def test_sigenergy_oauth_failed_forced_refresh_holds_off(my_predbat):
    """A 401 whose forced refresh fails drops the rejected token and sends nothing until the cooldown has passed."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    limited = {"success": False, "error": "rate_limited", "retry_after": 60}
    api, calls = _oauth_sigenergy_api([_oauth_answer("old", "h-old"), limited, limited, _oauth_answer("new", "h-new")])
    clock = VirtualClock()
    seen = []
    factory = _sequenced_get_session([(401, {}), (200, {"code": 0, "data": {"ok": 1}})], seen)
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", factory):
        assert run_async_real(api._request("GET", "/openapi/test")) is None, "no retry without a new token"
        for _ in range(3):
            assert run_async_real(api._request("GET", "/openapi/test")) is None
        assert seen == ["Bearer old"], "the rejected token is not sent again, got {}".format(seen)
        assert len(calls) == 2, "no refresh inside the cooldown, got {}".format(calls)
        clock.mono += backoff[0]
        assert run_async_real(api._request("GET", "/openapi/test")) is None, "still throttled"
        assert len(calls) == 3 and calls[2].get("force") is True and calls[2]["token_hash"] == "h-old", "one forced refresh after the cooldown, still naming the refused token: {}".format(calls)
        clock.mono += backoff[0]
        assert run_async_real(api._request("GET", "/openapi/test")) == {"ok": 1}
    assert seen == ["Bearer old", "Bearer new"], "recovered with the new token: {}".format(seen)
    return failed


def test_sigenergy_oauth_forced_refresh_same_token_keeps_asking(my_predbat):
    """A forced refresh that hands back the refused token is not used, and is asked again once per cooldown until a new token comes."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    old = _oauth_answer("old", "h-old")
    api, calls = _oauth_sigenergy_api([old, old, old, _oauth_answer("new", "h-new")])
    clock = VirtualClock()
    seen = []
    factory = _sequenced_get_session([(401, {}), (200, {"code": 0, "data": {"ok": 1}})], seen)
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", factory):
        assert run_async_real(api._request("GET", "/openapi/test")) is None
        assert run_async_real(api.get_access_token()) is None, "the refused token is never handed out"
        assert len(calls) == 2
        clock.mono += backoff[0]
        clock.wall += backoff[0]
        assert run_async_real(api.get_access_token()) is None, "same token again: still refused"
        assert len(calls) == 3 and calls[2].get("force") is True
        clock.mono += backoff[0]
        clock.wall += backoff[0]
        assert run_async_real(api.get_access_token()) == "new", "recovers once the service has a new token"
        assert run_async_real(api._request("GET", "/openapi/test")) == {"ok": 1}
    assert len(calls) == 4, "one refresh per cooldown, got {}".format(len(calls))
    assert seen == ["Bearer old", "Bearer new"], "the refused token is never sent again: {}".format(seen)
    return failed


def test_sigenergy_oauth_throttled_renewal_keeps_held_token(my_predbat):
    """A held token inside the refresh window is still used while renewal is throttled, and the service is asked once per cooldown."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api, calls = _oauth_sigenergy_api([{"success": False, "error": "rate_limited", "retry_after": 60}])
    api.access_token = "held"
    api.token_expires_at = OAUTH_CLOCK_WALL + 10 * 60
    clock = VirtualClock()
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", _no_login_session):
        for _ in range(6):
            assert run_async_real(api.get_access_token()) == "held"
        assert len(calls) == 1, "one refresh per cooldown, got {}".format(len(calls))
        clock.mono += backoff[0]
        assert run_async_real(api.get_access_token()) == "held"
        assert len(calls) == 2
        clock.wall += 10 * 60
        assert run_async_real(api.get_access_token()) is None, "the held token expires on the component clock inside the cooldown"
    assert len(calls) == 2, "no extra refresh inside the cooldown, got {}".format(len(calls))
    return failed


def test_sigenergy_oauth_needs_reauth_stops_refreshing(my_predbat):
    """A needs_reauth answer is terminal: no further refreshes, after a cooldown or a 401, and no token handed out."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff

    api, calls = _oauth_sigenergy_api([{"success": False, "error": "needs_reauth"}, _oauth_answer("late", "h-late")])
    clock = VirtualClock()
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", _no_login_session):
        assert run_async_real(api.get_access_token()) is None
        assert api.oauth_failed and api.oauth_failed_reason == "needs_reauth"
        for _ in range(3):
            clock.mono += backoff[0]
            assert run_async_real(api.get_access_token()) is None
            assert run_async_real(api._oauth_after_401("anything")) is None
    assert len(calls) == 1, "needs_reauth is not retried, got {} calls".format(len(calls))
    return failed


def test_sigenergy_oauth_near_expiry_answer_holds_off(my_predbat):
    """A refresh answered with a token already inside the refresh window is used, and not asked again until the cooldown has passed."""
    failed = False
    api, calls = _oauth_sigenergy_api([_oauth_answer("short", "h-short", hours=0.2)])
    clock = VirtualClock()
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0), patch("sigenergy.aiohttp.ClientSession", _no_login_session):
        for _ in range(5):
            assert run_async_real(api.get_access_token()) == "short"
    assert len(calls) == 1, "one refresh per cooldown, got {}".format(len(calls))
    return failed


def test_sigenergy_oauth_expired_held_token_not_used(my_predbat):
    """A held token past its expiry is never handed out while the renewal is throttled."""
    failed = False
    api, calls = _oauth_sigenergy_api([{"success": False, "error": "rate_limited", "retry_after": 60}])
    api.access_token = "expired"
    api.token_expires_at = OAUTH_CLOCK_WALL - 1
    clock = VirtualClock()
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.0):
        assert run_async_real(api.get_access_token()) is None
        assert run_async_real(api.get_access_token()) is None
    assert len(calls) == 1
    return failed


def test_sigenergy_app_secret_optional_in_component_args(my_predbat):
    """The component registry must start Sigenergy without an app secret, which oauth mode does not use."""
    failed = False
    from components import COMPONENT_LIST

    args = COMPONENT_LIST["sigenergy"]["args"]
    assert args["app_secret"]["required"] is False
    assert args["auth_method"]["config"] == "sigenergy_auth_method" and args["auth_method"]["default"] == "api_key"
    from config import APPS_SCHEMA

    for spec in args.values():
        assert spec["config"] in APPS_SCHEMA, "{} missing from APPS_SCHEMA".format(spec["config"])
    api = MockSigenergyAPI()
    assert api.auth_method == "api_key" and api.token_expires_at == 0.0, "api_key mode keeps the monotonic expiry"
    return failed


def test_sigenergy_auth_rejection_cooldown_is_jittered(my_predbat):
    """The cooldown carries up to SIGENERGY_AUTH_REJECT_JITTER extra so many clients do not retry in lockstep."""
    failed = False
    from sigenergy import SIGENERGY_AUTH_REJECT_BACKOFF as backoff, SIGENERGY_AUTH_REJECT_JITTER as jitter

    api = MockSigenergyAPI()
    clock = VirtualClock()
    session = _ScriptedAuthSession([{"code": 1201, "msg": "Access restriction"}])
    with _api_clock(api, clock), patch("sigenergy.random.random", return_value=0.999), patch("sigenergy.aiohttp.ClientSession", session):
        run_async_real(api.get_access_token())
    wait = api._auth_retry_at - clock.mono
    assert backoff[0] < wait <= backoff[0] * (1 + jitter), "jittered cooldown within bounds, got {}".format(wait)
    return failed


def test_sigenergy_fetch_system_list(my_predbat):
    """Test fetch_system_list populates self.systems."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0  # ensure no rate-limit delay

    fake_response = {
        "code": 0,
        "data": [
            {"systemId": "SIG001", "systemName": "Home", "batteryCapacity": 10.0, "pvCapacity": 6.0, "status": "online"},
            {"systemId": "SIG002", "systemName": "Office", "batteryCapacity": 20.0, "pvCapacity": 12.0, "status": "offline"},
        ],
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_system_list())

    assert ok is True, "fetch_system_list should return True, got {}".format(ok)
    assert "SIG001" in api.systems, "SIG001 stored"
    assert "SIG002" in api.systems, "SIG002 stored"
    assert api.systems["SIG001"]["systemName"] == "Home", "System name correct"

    return failed


def test_sigenergy_fetch_system_list_with_filter(my_predbat):
    """Test fetch_system_list respects system_id_filter."""
    failed = False
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    fake_response = {
        "code": 0,
        "data": [
            {"systemId": "SIG001", "systemName": "Home", "batteryCapacity": 10.0},
            {"systemId": "SIG002", "systemName": "Office", "batteryCapacity": 20.0},
        ],
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_system_list())

    assert ok is True, "fetch_system_list should return True with filter, got {}".format(ok)
    assert "SIG001" in api.systems, "Filtered system included"
    assert "SIG002" not in api.systems, "Non-matching system excluded"

    return failed


def test_sigenergy_fetch_history_totals(my_predbat):
    """Test fetch_history_totals parses Sankey node totals from the /v1/history endpoint."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    fake_response = {
        "code": 0,
        "data": {
            "sankeyData": {
                "nodes": [
                    {"id": "FROM_SOLAR", "value": 1234.5},
                    {"id": "FROM_BATTERY", "value": 111.1},
                    {"id": "TO_BATTERY", "value": 222.2},
                    {"id": "TO_EVDC", "value": 0.0},
                    {"id": "FROM_EVDC", "value": 3.3},
                    {"id": "FROM_GRID", "value": 500.5},
                    {"id": "TO_LOAD", "value": 987.6},
                    {"id": "TO_GRID", "value": 400.4},
                    {"id": "TO_EVAC", "value": 1291.47},
                ],
                "links": [],
            },
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_history_totals("SIG001"))

    assert ok is True, "fetch_history_totals should return True, got {}".format(ok)
    totals = api.history_totals.get("SIG001", {})
    assert totals.get("TO_LOAD") == 987.6, "TO_LOAD lifetime total captured"
    assert totals.get("TO_EVAC") == 1291.47, "TO_EVAC (AC EV charger) lifetime total captured"
    assert totals.get("FROM_GRID") == 500.5, "FROM_GRID lifetime total captured"
    assert totals.get("TO_GRID") == 400.4, "TO_GRID lifetime total captured"
    assert totals.get("FROM_SOLAR") == 1234.5, "FROM_SOLAR lifetime total captured"

    return failed


def test_sigenergy_fetch_history_totals_empty_data(my_predbat):
    """Test fetch_history_totals handles code=0 with a null/missing data field without crashing.

    _request() returns the _SIGENERGY_OK sentinel (not a dict) in this case — fetch_history_totals
    must not call .get() on it.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    fake_response = {"code": 0, "msg": "success"}  # no 'data' field

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_history_totals("SIG001"))

    assert ok is False, "fetch_history_totals should return False for empty data, got {}".format(ok)
    assert "SIG001" not in api.history_totals, "history_totals not populated on failure"

    return failed


def test_sigenergy_fetch_history_totals_clamps_dip(my_predbat):
    """Test fetch_history_totals ignores a transient dip in the API's cumulative totals.

    The Sigenergy Cloud API has been observed to briefly report a lower "Lifetime"
    total for roughly the first 30 minutes after local midnight each night before
    correcting itself. These are one-directional cumulative energy counters that
    can only legitimately increase, so a lower reading must be clamped to the last
    known value rather than published (and overwrite it) — otherwise HA's history
    for these sensors would show a false dip every night.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.history_totals["SIG001"] = {"TO_LOAD": 7028.33, "FROM_GRID": 500.5}

    fake_response = {
        "code": 0,
        "data": {
            "sankeyData": {
                "nodes": [
                    {"id": "TO_LOAD", "value": 7015.29},  # dip below the previous 7028.33
                    {"id": "FROM_GRID", "value": 501.1},  # normal increase, should pass through
                ],
                "links": [],
            },
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_history_totals("SIG001"))

    assert ok is True, "fetch_history_totals should return True, got {}".format(ok)
    totals = api.history_totals.get("SIG001", {})
    assert totals.get("TO_LOAD") == 7028.33, "TO_LOAD dip should be clamped to the previous value, got {}".format(totals.get("TO_LOAD"))
    assert totals.get("FROM_GRID") == 501.1, "FROM_GRID increase should pass through, got {}".format(totals.get("FROM_GRID"))

    return failed


def test_sigenergy_fetch_history_totals_keeps_missing_node(my_predbat):
    """Test fetch_history_totals preserves a node ID that is transiently absent from the response.

    Merging by only iterating new_totals.items() would drop any previously-seen node ID missing
    from the latest response entirely. publish_system_entities() defaults a missing node to 0, so
    that would publish a large false drop for it — exactly what the dip clamp is meant to prevent.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.history_totals["SIG001"] = {"TO_LOAD": 7028.33, "FROM_GRID": 500.5}

    fake_response = {
        "code": 0,
        "data": {
            "sankeyData": {
                "nodes": [{"id": "TO_LOAD", "value": 7030.1}],  # FROM_GRID is absent from this response
                "links": [],
            },
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_history_totals("SIG001"))

    assert ok is True, "fetch_history_totals should return True, got {}".format(ok)
    totals = api.history_totals.get("SIG001", {})
    assert totals.get("TO_LOAD") == 7030.1, "TO_LOAD present in the response should update normally, got {}".format(totals.get("TO_LOAD"))
    assert totals.get("FROM_GRID") == 500.5, "FROM_GRID missing from the response should keep its last known value, got {}".format(totals.get("FROM_GRID"))

    return failed


def test_sigenergy_save_load_cache_no_storage(my_predbat):
    """Test _save_cache/_load_cache no-op cleanly when no storage component is available."""
    failed = False
    api = MockSigenergyAPI()
    assert api.storage is None, "No storage wired up by default"

    run_async(api._save_cache("history_totals", {"TO_LOAD": 100.0}))  # must not raise
    result = run_async(api._load_cache("history_totals"))
    assert result is None, "_load_cache returns None when there is no storage, got {}".format(result)

    return failed


def test_sigenergy_save_load_cache_round_trip(my_predbat):
    """Test _save_cache/_load_cache round-trip data through the storage component."""
    failed = False
    api = MockSigenergyAPI()
    api._mock_storage = FakeStorage()

    run_async(api._save_cache("history_totals", {"TO_LOAD": 987.6}))
    result = run_async(api._load_cache("history_totals"))
    assert result == {"TO_LOAD": 987.6}, "Round-tripped data should match what was saved, got {}".format(result)

    missing = run_async(api._load_cache("daily_summary"))
    assert missing is None, "Unsaved key should load as None, got {}".format(missing)

    return failed


def test_sigenergy_save_cache_settings_expiry(my_predbat):
    """Test plant settings (export limit, SoC cut-offs) are cached for 28 days and poll data for one day."""
    failed = False
    api = MockSigenergyAPI()
    storage = FakeStorage()
    api._mock_storage = storage

    for key in ("energy_flow", "grid_export", "device_cutoffs", "inverter_ceilings"):
        run_async(api._save_cache(key, {"SIG001": {}}))
    now = datetime.now(timezone.utc)

    def days_left(key):
        """Days until the saved entry for key expires."""
        return (storage.expiry[("sigenergy", key)] - now).total_seconds() / 86400

    assert 0.99 < days_left("energy_flow") <= 1.0, "poll data expires after a day, got {:.2f}".format(days_left("energy_flow"))
    assert 27.99 < days_left("grid_export") <= 28.0, "export limit kept for 28 days, got {:.2f}".format(days_left("grid_export"))
    assert 27.99 < days_left("device_cutoffs") <= 28.0, "SoC cut-offs kept for 28 days, got {:.2f}".format(days_left("device_cutoffs"))
    # A reported power ceiling may never be sent again after a restart, so it is kept like the plant settings (#5784)
    assert 27.99 < days_left("inverter_ceilings") <= 28.0, "inverter ceilings kept for 28 days, got {:.2f}".format(days_left("inverter_ceilings"))

    return failed


def test_sigenergy_load_cached_data(my_predbat):
    """Test load_cached_data restores energy_flow/daily_summary/history_totals/onboard_status."""
    failed = False
    api = MockSigenergyAPI()
    api._mock_storage = FakeStorage()

    run_async(api._save_cache("energy_flow", {"SIG001": {"batterySoc": 42.0}}))
    run_async(api._save_cache("daily_summary", {"SIG001": {"dailyPowerGeneration": 5.5}}))
    run_async(api._save_cache("history_totals", {"SIG001": {"TO_LOAD": 987.6}}))
    run_async(api._save_cache("onboard_status", {"SIG001": "active"}))

    run_async(api.load_cached_data())

    assert api.energy_flow == {"SIG001": {"batterySoc": 42.0}}, "energy_flow restored, got {}".format(api.energy_flow)
    assert api.daily_summary == {"SIG001": {"dailyPowerGeneration": 5.5}}, "daily_summary restored, got {}".format(api.daily_summary)
    assert api.history_totals == {"SIG001": {"TO_LOAD": 987.6}}, "history_totals restored, got {}".format(api.history_totals)
    assert api.onboard_status == {"SIG001": "active"}, "onboard_status restored, got {}".format(api.onboard_status)

    return failed


def test_sigenergy_load_cached_data_no_storage_leaves_defaults(my_predbat):
    """Test load_cached_data is a no-op (keeps empty defaults) when there is no storage component."""
    failed = False
    api = MockSigenergyAPI()

    run_async(api.load_cached_data())

    assert api.energy_flow == {}, "energy_flow left at its default when there is no storage"
    assert api.history_totals == {}, "history_totals left at its default when there is no storage"

    return failed


def test_sigenergy_needs_refresh(my_predbat):
    """Test _data_age_minutes/_needs_refresh against fabricated data_age timestamps."""
    failed = False
    api = MockSigenergyAPI()

    assert api._data_age_minutes("history_totals") is None, "No age recorded yet"
    assert api._needs_refresh("history_totals", 5.0) is True, "Missing age always needs a refresh"

    now = datetime.now(api.local_tz)
    api.data_age["history_totals"] = now - timedelta(minutes=1)
    assert api._needs_refresh("history_totals", 5.0) is False, "1 minute old data is within a 5 minute window"

    api.data_age["history_totals"] = now - timedelta(minutes=10)
    assert api._needs_refresh("history_totals", 5.0) is True, "10 minute old data has exceeded a 5 minute window"

    return failed


def test_sigenergy_run_skips_refresh_when_cache_fresh(my_predbat):
    """run() skips REST energy/summary/history polling when the cached data is still fresh.

    Mirrors FoxAPI's age-based refresh gating: right after a restart, if load_cached_data()
    restored data that's still within SIGENERGY_POLL_INTERVAL, run() should not immediately
    re-poll the Sigenergy API — and, since nothing was fetched, must not bump data_age either
    (an unconditional save would falsely renew the freshness window and defeat the gate).
    """
    failed = False
    sid = "SIG001"

    def _make_api():
        api = MockSigenergyAPI()
        api.systems = {sid: {"deviceList": []}}
        api.current_mode = {sid: SIGENERGY_MODE_VPP}
        api.system_id_filter = {sid}
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock(return_value=True)
        api.fetch_history_totals = AsyncMock(return_value=True)
        api.publish_system_entities = AsyncMock()
        api.apply_controls = AsyncMock()
        return api

    # Fresh cache (as if just restored moments ago) — REST polling should be skipped entirely,
    # and the pre-existing data_age timestamps must be left untouched.
    api_fresh = _make_api()
    stale_ts = datetime.now(api_fresh.local_tz) - timedelta(minutes=1)
    api_fresh.data_age = {"energy_flow": stale_ts, "daily_summary": stale_ts, "history_totals": stale_ts}

    run_async(api_fresh.run(seconds=300, first=False))

    api_fresh.fetch_inverter_realtime.assert_not_called()
    api_fresh.fetch_energy_flow.assert_not_called()
    api_fresh.fetch_daily_summary.assert_not_called()
    api_fresh.fetch_history_totals.assert_not_called()
    assert api_fresh.data_age["energy_flow"] == stale_ts, "energy_flow age must not be bumped when nothing was fetched"
    assert api_fresh.data_age["daily_summary"] == stale_ts, "daily_summary age must not be bumped when nothing was fetched"
    assert api_fresh.data_age["history_totals"] == stale_ts, "history_totals age must not be bumped when nothing was fetched"

    # No cached age at all (cold start) — everything should be fetched, and data_age advanced.
    api_cold = _make_api()

    run_async(api_cold.run(seconds=300, first=False))

    api_cold.fetch_energy_flow.assert_called_once_with(sid)
    api_cold.fetch_inverter_realtime.assert_not_called()
    api_cold.fetch_daily_summary.assert_called_once_with(sid)
    api_cold.fetch_history_totals.assert_called_once_with(sid)
    assert "energy_flow" in api_cold.data_age, "energy_flow age recorded after a real fetch"
    assert "daily_summary" in api_cold.data_age, "daily_summary age recorded after a real fetch"
    assert "history_totals" in api_cold.data_age, "history_totals age recorded after a real fetch"

    return failed


def test_sigenergy_run_energy_flow_not_bumped_on_fetch_failure(my_predbat):
    """run() must not bump energy_flow's data_age when both realtime fetches fail.

    If fetch_energy_flow and its fetch_inverter_realtime fallback both fail, self.energy_flow is
    unchanged — treating that as "updated" would falsely renew the refresh_energy freshness
    window and could mask a persistently broken realtime poll.
    """
    failed = False
    sid = "SIG001"

    api = MockSigenergyAPI()
    api.systems = {sid: {"deviceList": []}}
    api.current_mode = {sid: SIGENERGY_MODE_VPP}
    api.system_id_filter = {sid}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=False)
    api.fetch_energy_flow = AsyncMock(return_value=False)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.publish_system_entities = AsyncMock()
    api.apply_controls = AsyncMock()

    run_async(api.run(seconds=300, first=False))

    api.fetch_inverter_realtime.assert_called_once_with(sid)
    api.fetch_energy_flow.assert_called_once_with(sid)
    assert "energy_flow" not in api.data_age, "energy_flow age must not be recorded when both fetches fail"

    return failed


def test_sigenergy_history_totals_clamp_survives_restart(my_predbat):
    """Test the monotonic dip-clamp in fetch_history_totals uses the persisted baseline after a restart.

    Simulates a Predbat restart landing inside the API's nightly dip window (see
    fetch_history_totals): a fresh SigenergyAPI instance with an empty in-memory
    history_totals would otherwise accept the dip as if it were the first-ever reading.
    load_cached_data() must restore the pre-restart baseline before that first fetch runs.
    """
    failed = False

    # "Before restart": persist a known-good baseline to a storage backend that survives the restart.
    shared_storage = FakeStorage()
    run_async(shared_storage.save("sigenergy", "history_totals", {"SIG001": {"TO_LOAD": 7028.33}}))

    # "After restart": a brand new instance, wired to the same persisted storage.
    api = MockSigenergyAPI()
    api._mock_storage = shared_storage
    run_async(api.load_cached_data())
    assert api.history_totals.get("SIG001", {}).get("TO_LOAD") == 7028.33, "Baseline restored before any fetch"

    fake_response = {
        "code": 0,
        "data": {"sankeyData": {"nodes": [{"id": "TO_LOAD", "value": 7015.29}], "links": []}},  # the nightly dip
    }
    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        run_async(api.fetch_history_totals("SIG001"))

    assert api.history_totals["SIG001"]["TO_LOAD"] == 7028.33, "Dip clamped to the restored pre-restart baseline, got {}".format(api.history_totals["SIG001"]["TO_LOAD"])

    return failed


def test_sigenergy_apply_controls_charge_mode(my_predbat):
    """Test apply_controls selects charge command during active charge window."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = [{"deviceType": "Battery", "attrMap": {"ratedChargePower": 3.0}}]

    # SOC at 50%, charge window active now, target 90%
    api.energy_flow[system_id] = {"batterySoc": 50.0}
    now = datetime.now(timezone.utc)
    start_str = (now - timedelta(hours=1)).strftime("%H:%M:%S")
    end_str = (now + timedelta(hours=2)).strftime("%H:%M:%S")
    api.controls[system_id] = {
        "charge": {"enable": True, "start_time": start_str, "end_time": end_str, "target_soc": 90, "rate": 3000},
        "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 20, "rate": 3000},
        "reserve": 10,
    }

    commands_sent = []

    async def mock_set_operating_mode(sid, mode):
        commands_sent.append(("set_mode", sid, mode))
        return True

    async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
        commands_sent.append(("battery_cmd", sid, active_mode, duration_min, charging_power_kw))
        return True

    api.set_operating_mode = mock_set_operating_mode
    api.send_battery_command = mock_send_battery_command

    ok = run_async(api.apply_controls(system_id))
    assert ok is True, "apply_controls returned True"

    bat_cmds = [c for c in commands_sent if c[0] == "battery_cmd"]
    assert len(bat_cmds) >= 1, "send_battery_command called"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_CHARGE, "Charge active mode sent"

    return failed


def test_sigenergy_apply_controls_eco_mode(my_predbat):
    """Test apply_controls sends eco command when no window is active."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []
    api.energy_flow[system_id] = {"batterySoc": 70.0}
    api.controls[system_id] = {
        "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
        "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 0, "rate": 3000},
        "reserve": 10,
    }

    commands_sent = []

    async def mock_set_operating_mode(sid, mode):
        commands_sent.append(("set_mode", sid, mode))
        return True

    async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
        commands_sent.append(("battery_cmd", sid, active_mode, duration_min, charging_power_kw))
        return True

    api.set_operating_mode = mock_set_operating_mode
    api.send_battery_command = mock_send_battery_command

    ok = run_async(api.apply_controls(system_id))
    assert ok is True, "apply_controls eco returned True"

    bat_cmds = [c for c in commands_sent if c[0] == "battery_cmd"]
    assert len(bat_cmds) >= 1, "send_battery_command called for eco"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_SELF, "selfConsumption sent for eco"

    return failed


def test_sigenergy_apply_controls_deduplication(my_predbat):
    """Test that send_battery_command skips redundant commands within 5 minutes."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []
    api.energy_flow[system_id] = {"batterySoc": 70.0}
    api.controls[system_id] = {
        "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
        "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 0, "rate": 3000},
        "reserve": 10,
    }
    # Provide a valid token so send_battery_command doesn't bail early
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999

    publish_count = {"count": 0}

    async def mock_publish_mqtt(topic, payload_dict):
        publish_count["count"] += 1
        return True

    api._publish_mqtt = mock_publish_mqtt

    # First call — should publish
    run_async(api.apply_controls(system_id))
    first_count = publish_count["count"]
    assert first_count >= 1, "Command published on first call"

    # Second call immediately after — same command, should be de-duplicated
    run_async(api.apply_controls(system_id))
    second_count = publish_count["count"]
    assert second_count == first_count, "No additional publish within 5-min dedup window (first={}, second={})".format(first_count, second_count)

    return failed


def test_sigenergy_handle_mqtt_change_backup_only_keeps_reserve(my_predbat):
    """A change message carrying only backupCutOffSOC% (a Backup SOC edit in the app) leaves the reserve - the discharge cut-off - alone."""
    failed = False
    api = MockSigenergyAPI()
    api.systems["SYS1"] = {"systemName": "Test System"}
    api._handle_mqtt_change("SYS1", {"dischargeCutOffSOC%": "3.0", "backupCutOffSOC%": "0.0"})

    api._handle_mqtt_change("SYS1", {"backupCutOffSOC%": "5.0"})

    assert api.controls["SYS1"]["reserve"] == 3, "reserve stays at the 3% discharge cut-off, got {}".format(api.controls["SYS1"]["reserve"])
    assert api.device_cutoffs["SYS1"] == {"backup": 5.0, "discharge": 3.0}, "Backup cut-off updated, discharge kept, got {}".format(api.device_cutoffs.get("SYS1"))

    return failed


def test_sigenergy_fetch_controls_keeps_device_reserve(my_predbat):
    """On startup the change snapshot arrives before fetch_controls(); the device's discharge cut-off must survive it rather than revert to the 10% default."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home"}
    api._handle_mqtt_change(system_id, {"dischargeCutOffSOC%": "0.0", "backupCutOffSOC%": "0.0"})

    run_async(api.fetch_controls(system_id))

    assert api.controls[system_id]["reserve"] == 0, "reserve keeps the device's 0% discharge cut-off, got {}".format(api.controls[system_id]["reserve"])

    return failed


def test_sigenergy_apply_controls_export_stops_at_backup_cutoff(my_predbat):
    """A forced export stops at the device's backup cut-off when that is above Predbat's export target and the discharge cut-off."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = [{"deviceType": "Battery", "attrMap": {"ratedChargePower": 3.0}}]
    api.energy_flow[system_id] = {"batterySoc": 12.0}
    api._handle_mqtt_change(system_id, {"dischargeCutOffSOC%": "0.0", "backupCutOffSOC%": "15.0"})

    now = datetime.now(timezone.utc)
    start_str = (now - timedelta(hours=1)).strftime("%H:%M:%S")
    end_str = (now + timedelta(hours=1)).strftime("%H:%M:%S")
    api.controls[system_id].update(
        {
            "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
            "export": {"enable": True, "start_time": start_str, "end_time": end_str, "target_soc": 4, "rate": 3000},
        }
    )

    commands_sent = []

    async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
        commands_sent.append(("battery_cmd", sid, active_mode, duration_min, charging_power_kw))
        return True

    api.send_battery_command = mock_send_battery_command

    run_async(api.apply_controls(system_id))

    bat_cmds = [c for c in commands_sent if c[0] == "battery_cmd"]
    assert len(bat_cmds) >= 1, "send_battery_command called"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_SELF_GRID, "At 12% with a 15% backup cut-off the export freezes rather than discharging, got {}".format(bat_cmds[0][2])

    return failed


def test_sigenergy_apply_controls_export_mode(my_predbat):
    """Test apply_controls sends discharge command during export window."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = [{"deviceType": "Battery", "attrMap": {"ratedChargePower": 3.0}}]
    api.energy_flow[system_id] = {"batterySoc": 80.0}

    now = datetime.now(timezone.utc)
    start_str = (now - timedelta(hours=1)).strftime("%H:%M:%S")
    end_str = (now + timedelta(hours=1)).strftime("%H:%M:%S")
    api.controls[system_id] = {
        "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
        "export": {"enable": True, "start_time": start_str, "end_time": end_str, "target_soc": 10, "rate": 3000},
        "reserve": 10,
    }

    commands_sent = []

    async def mock_set_operating_mode(sid, mode):
        commands_sent.append(("set_mode", sid, mode))
        return True

    async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
        commands_sent.append(("battery_cmd", sid, active_mode, duration_min, charging_power_kw))
        return True

    api.set_operating_mode = mock_set_operating_mode
    api.send_battery_command = mock_send_battery_command

    ok = run_async(api.apply_controls(system_id))
    assert ok is True, "apply_controls export returned True"

    bat_cmds = [c for c in commands_sent if c[0] == "battery_cmd"]
    assert len(bat_cmds) >= 1, "send_battery_command called for export"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_DISCHARGE, "discharge mode sent for export"
    assert bat_cmds[0][4] == 3.0, "configured export rate (3000W) sent as charging_power_kw, got {}".format(bat_cmds[0][4])

    return failed


def test_sigenergy_apply_controls_duration_rounds_up(my_predbat):
    """A command sent seconds past the minute still runs to the window's end.

    The device times the end from startTime (now), so rounding the remaining time down cut every
    window short by the seconds the run landed past the minute - a run at 16:00:01 into a 16:00-16:30
    window asked for 29 minutes and stopped at 16:29:01.
    """
    failed = False
    fixed_now = datetime(2026, 11, 5, 16, 0, 1, tzinfo=timezone.utc)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now.astimezone(tz) if tz else fixed_now

    for window, soc, expected_mode in (("export", 80.0, SIGENERGY_ACTIVE_MODE_DISCHARGE), ("charge", 50.0, SIGENERGY_ACTIVE_MODE_CHARGE)):
        api = MockSigenergyAPI()
        system_id = "SIG001"
        api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
        api.devices[system_id] = [{"deviceType": "Battery", "attrMap": {"ratedChargePower": 3.0}}]
        api.energy_flow[system_id] = {"batterySoc": soc}
        api.controls[system_id] = {
            "charge": {"enable": window == "charge", "start_time": "16:00:00", "end_time": "16:30:00", "target_soc": 90, "rate": 3000},
            "export": {"enable": window == "export", "start_time": "16:00:00", "end_time": "16:30:00", "target_soc": 10, "rate": 3000},
            "reserve": 10,
        }

        commands_sent = []

        async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
            commands_sent.append((active_mode, duration_min))
            return True

        api.send_battery_command = mock_send_battery_command

        with patch("sigenergy.datetime", _FixedDatetime):
            ok = run_async(api.apply_controls(system_id))
        assert ok is True, "apply_controls {} returned True".format(window)
        assert commands_sent == [(expected_mode, 30)], "{} window 16:00-16:30 at 16:00:01 must ask for 30 minutes, got {}".format(window, commands_sent)

    return failed


def test_sigenergy_apply_controls_freeze_export_no_window(my_predbat):
    """Test apply_controls sends Self-Consumption Grid for a freeze export left by execute.py."""
    failed = False

    def run_case(charge_rate, export_rate):
        """Apply controls with the given rates and no active window, returning the battery commands."""
        api = MockSigenergyAPI()
        system_id = "SIG001"
        api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
        api.devices[system_id] = [{"deviceType": "Battery", "attrMap": {"ratedChargePower": 3.0}}]
        api.energy_flow[system_id] = {"batterySoc": 80.0}
        # This is the control state execute.py actually leaves behind for a Freeze Export on
        # SIGCLOUD: adjust_force_export(False) has already cleared the export window, so the
        # only remaining signal is adjust_charge_rate(0) against a reset export rate.
        api.controls[system_id] = {
            "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": charge_rate},
            "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 0, "rate": export_rate},
            "reserve": 10,
        }

        commands_sent = []

        async def mock_send_battery_command(sid, active_mode, duration_min, charging_power_kw=None, **kwargs):
            commands_sent.append(("battery_cmd", sid, active_mode, duration_min, charging_power_kw, kwargs.get("charge_priority_type")))
            return True

        api.send_battery_command = mock_send_battery_command

        ok = run_async(api.apply_controls(system_id))
        assert ok is True, "apply_controls freeze export returned True"
        return [c for c in commands_sent if c[0] == "battery_cmd"]

    # Charge rate pinned to zero with the export rate still live — a freeze export
    bat_cmds = run_case(0, 3000)
    assert len(bat_cmds) >= 1, "send_battery_command called for freeze export"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_SELF_GRID, "selfConsumption-grid sent for freeze export, got {}".format(bat_cmds[0][2])
    # chargingPower is bidirectional on this API, so a freeze export must not cap it — that
    # would also stop the battery serving the house, which is a freeze charge not a freeze export
    assert bat_cmds[0][4] is None, "no charging power cap sent for freeze export, got {}".format(bat_cmds[0][4])
    assert bat_cmds[0][3] == 720, "a plain freeze export keeps the 720 minute duration, got {}".format(bat_cmds[0][3])

    # Both rates zero — a freeze export with a car-charging or iBoost discharge hold on top.
    # selfConsumption-grid would let the battery discharge to serve the house, which the hold
    # forbids, so this is the hold command: a charge command at 0kW
    bat_cmds = run_case(0, 0)
    assert len(bat_cmds) >= 1, "send_battery_command called for freeze export with a discharge hold"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_CHARGE, "charge sent for freeze export with a discharge hold, got {}".format(bat_cmds[0][2])
    assert bat_cmds[0][4] == 0, "charging power pinned to 0 for freeze export with a discharge hold, got {}".format(bat_cmds[0][4])
    assert bat_cmds[0][5] == "PV", "PV charge priority for freeze export with a discharge hold, got {}".format(bat_cmds[0][5])
    # A hold left behind if Predbat stops sending must lapse quickly, not hold the battery idle for 12 hours
    assert bat_cmds[0][3] == SIGENERGY_HOLD_DURATION_MIN, "freeze export with a discharge hold lasts {} min, got {}".format(SIGENERGY_HOLD_DURATION_MIN, bat_cmds[0][3])

    # A discharge hold on its own - the state execute.py leaves for "Hold for car" or an iBoost
    # hold in demand: export rate 0, charge rate still at maximum. Plain self-consumption would
    # let the battery discharge into the car, which is what the hold exists to stop, so the
    # hold command is sent: a charge command at 0kW, which neither charges nor discharges.
    bat_cmds = run_case(3000, 0)
    assert len(bat_cmds) >= 1, "send_battery_command called for a discharge hold alone"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_CHARGE, "charge sent for a discharge hold alone, got {}".format(bat_cmds[0][2])
    assert bat_cmds[0][4] == 0, "charging power pinned to 0 for a discharge hold alone, got {}".format(bat_cmds[0][4])
    assert bat_cmds[0][3] == SIGENERGY_HOLD_DURATION_MIN, "a discharge hold alone lasts {} min, got {}".format(SIGENERGY_HOLD_DURATION_MIN, bat_cmds[0][3])
    assert bat_cmds[0][5] == "PV", "PV charge priority for a discharge hold alone, got {}".format(bat_cmds[0][5])

    # A normal demand period with both rates live stays in demand
    bat_cmds = run_case(3000, 3000)
    assert len(bat_cmds) >= 1, "send_battery_command called for demand"
    assert bat_cmds[0][2] == SIGENERGY_ACTIVE_MODE_SELF, "selfConsumption sent for demand, got {}".format(bat_cmds[0][2])

    return failed


# ---------------------------------------------------------------------------
# MQTT tests
# ---------------------------------------------------------------------------


def _make_mock_aiomqtt_client():
    """Create a mock aiomqtt.Client context manager that records publishes."""
    publishes = []

    mock_client = MagicMock()
    mock_client.publishes = publishes

    async def mock_publish(topic, payload=None, qos=0, **kwargs):
        publishes.append((topic, payload))

    mock_client.publish = mock_publish

    async def client_aenter(*args, **kwargs):
        return mock_client

    async def client_aexit(*args, **kwargs):
        pass

    mock_client.__aenter__ = client_aenter
    mock_client.__aexit__ = client_aexit
    return mock_client


def test_sigenergy_publish_mqtt_success(my_predbat):
    """Test _publish_mqtt connects to the broker and publishes JSON payload."""
    failed = False
    api = MockSigenergyAPI()
    # Use the real _publish_mqtt (not the mock override) by calling via super/direct
    api.access_token = "tok123"
    api.mqtt_host = "openapi-eu.sigencloud.com" # cspell:disable-line
    api.mqtt_port = 8883

    mock_client = _make_mock_aiomqtt_client()

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, lambda **kwargs: mock_client):
            ok = run_async(SigenergyAPI._publish_mqtt(api, "openapi/instruction/command", {"activeMode": "charge", "systemId": "SIG1"}))

    assert ok is True, "_publish_mqtt should return True on success"
    assert len(mock_client.publishes) == 1, "Exactly one publish call expected"
    topic, payload = mock_client.publishes[0]
    assert topic == "openapi/instruction/command", "Topic correct"
    import json
    decoded = json.loads(payload)
    assert decoded["activeMode"] == "charge", "Payload content correct"
    assert decoded["systemId"] == "SIG1", "systemId in payload"

    return failed


def test_sigenergy_redact(my_predbat):
    """Test redact masks credential keys at any depth and leaves the rest alone."""
    failed = False

    redacted = SigenergyAPI.redact({"accessToken": "live-token", "systemId": "SIG1"})
    assert redacted["accessToken"] == "<redacted>", "accessToken masked"
    assert redacted["systemId"] == "SIG1", "Non-credential key untouched"

    # Nested inside a list, as the battery command payload nests its commands
    nested = SigenergyAPI.redact({"commands": [{"systemId": "SIG1", "password": "hunter2"}]})
    assert nested["commands"][0]["password"] == "<redacted>", "Credential masked inside a nested list"
    assert nested["commands"][0]["systemId"] == "SIG1", "Nested non-credential key untouched"

    # Nested inside a dict, exercising the dict-value recursion branch
    nested_dict = SigenergyAPI.redact({"outer": {"accessToken": "live-token", "systemId": "SIG1"}})
    assert nested_dict["outer"]["accessToken"] == "<redacted>", "Credential masked inside a nested dict"
    assert nested_dict["outer"]["systemId"] == "SIG1", "Nested-dict non-credential key untouched"

    # Every documented credential key is covered — iterate the constant so keys added
    # to SIGENERGY_LOG_REDACT_KEYS later are automatically tested too
    for key in SIGENERGY_LOG_REDACT_KEYS:
        assert SigenergyAPI.redact({key: "secret"})[key] == "<redacted>", "Key {} masked".format(key)

    # json.dumps() serialises tuples as arrays, so redaction must cover them or a
    # tuple-shaped payload would be published as JSON yet logged unmasked
    nested_tuple = SigenergyAPI.redact({"commands": ({"password": "hunter2"},)})
    assert nested_tuple["commands"][0]["password"] == "<redacted>", "Credential masked inside a nested tuple"

    # Scalars and lists of scalars pass straight through
    assert SigenergyAPI.redact("plain") == "plain", "String passthrough"
    assert SigenergyAPI.redact([1, 2]) == [1, 2], "List passthrough"
    assert SigenergyAPI.redact(None) is None, "None passthrough"

    return failed


def test_sigenergy_publish_mqtt_redacts_token(my_predbat):
    """Test _publish_mqtt keeps the live token on the wire but masks it in the log (#4920)."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "tok123"
    api.mqtt_host = "openapi-eu.sigencloud.com" # cspell:disable-line
    api.mqtt_port = 8883

    mock_client = _make_mock_aiomqtt_client()
    # The nested command carries a credential too, mirroring the shape of the #4920 leak:
    # a top-level-only redaction would mask accessToken but still leak the nested password
    payload = {"accessToken": "live-secret-token", "commands": [{"systemId": "SIG1", "activeMode": "charge", "password": "nested-secret"}]}

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, lambda **kwargs: mock_client):
            ok = run_async(SigenergyAPI._publish_mqtt(api, "openapi/instruction/command", payload))

    assert ok is True, "_publish_mqtt should return True on success"

    # The broker still receives the real token — redaction is log-only
    topic, wire_payload = mock_client.publishes[0]
    import json

    assert topic == "openapi/instruction/command", "Published to the command topic"
    assert json.loads(wire_payload)["accessToken"] == "live-secret-token", "Real token still published to the broker"
    assert json.loads(wire_payload)["commands"][0]["password"] == "nested-secret", "Nested credential still published to the broker"

    published_logs = [m for m in api.log_messages if "MQTT published" in m]
    assert len(published_logs) == 1, "Exactly one publish log line expected"
    assert "live-secret-token" not in published_logs[0], "Token must not appear in the log"
    assert "nested-secret" not in published_logs[0], "Nested credential must not appear in the log"
    assert "<redacted>" in published_logs[0], "Token replaced with the redaction marker"
    assert "SIG1" in published_logs[0], "Non-credential payload content still logged"

    # The caller's payload dict is not mutated by redaction
    assert payload["accessToken"] == "live-secret-token", "Caller payload left unmodified"

    return failed


def test_sigenergy_request_log_redacts_credentials(my_predbat):
    """Test _request masks credential-bearing keys in its request and response log lines."""
    failed = False
    api = MockSigenergyAPI()
    api.get_access_token = AsyncMock(return_value="tok123")

    fake_response = {"code": 0, "msg": "ok", "data": {"accessToken": "resp-token", "systemId": "SIG1"}}

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.SIGENERGY_MIN_REQUEST_INTERVAL", 0):
        with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
            result = run_async(SigenergyAPI._request(api, "POST", "/openapi/test", params={"token": "query-secret"}, json_data={"password": "hunter2", "systemId": "SIG1"}))

    assert result == {"accessToken": "resp-token", "systemId": "SIG1"}, "Response data returned unchanged"

    request_logs = [m for m in api.log_messages if "Requesting" in m]
    assert len(request_logs) == 1, "Exactly one request log line expected"
    assert "query-secret" not in request_logs[0], "params credential must not appear in the request log"
    assert "hunter2" not in request_logs[0], "json_data credential must not appear in the request log"
    assert "SIG1" in request_logs[0], "Non-credential request content still logged"

    response_logs = [m for m in api.log_messages if "Response from" in m]
    assert len(response_logs) == 1, "Exactly one response log line expected"
    assert "resp-token" not in response_logs[0], "Response credential must not appear in the response log"
    assert "SIG1" in response_logs[0], "Non-credential response content still logged"

    return failed


def test_sigenergy_publish_mqtt_failure(my_predbat):
    """Test _publish_mqtt returns False when the broker connection raises."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "tok123"
    api.mqtt_host = "openapi-eu.sigencloud.com" # cspell:disable-line
    api.mqtt_port = 8883

    def raise_error(*args, **kwargs):
        raise ConnectionRefusedError("broker unavailable")

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, raise_error):
            ok = run_async(SigenergyAPI._publish_mqtt(api, "openapi/instruction/command", {}))

    assert ok is False, "_publish_mqtt should return False on connection error"
    assert any("MQTT publish" in m and "failed" in m for m in api.log_messages), "Error logged on failure"

    return failed


def test_sigenergy_send_battery_command_mqtt(my_predbat):
    """Test send_battery_command publishes the correct MQTT payload."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "reused_token"
    api.token_expires_at = 9_999_999_999  # token still valid

    published = []

    async def mock_publish_mqtt(topic, payload_dict):
        published.append((topic, payload_dict))
        return True

    api._publish_mqtt = mock_publish_mqtt

    ok = run_async(api.send_battery_command("SIG001", "charge", 60, charging_power_kw=3.5))

    assert ok is True, "send_battery_command should return True"
    assert len(published) == 1, "One MQTT publish expected"
    topic, payload = published[0]
    assert topic == "openapi/instruction/command", "Correct MQTT topic"
    assert payload["accessToken"] == "reused_token", "Token in payload"
    cmd = payload["commands"][0]
    assert cmd["systemId"] == "SIG001", "systemId in commands[0]"
    assert cmd["activeMode"] == "charge", "activeMode in commands[0]"
    assert cmd["duration"] == 60, "duration in commands[0]"
    assert abs(cmd["chargingPower"] - 3.5) < 0.01, "chargingPower in commands[0]"
    assert set(payload.keys()) == {"accessToken", "commands"}, "nothing but accessToken and commands at the top level, got {}".format(sorted(payload.keys()))
    assert set(cmd.keys()) == {"systemId", "activeMode", "startTime", "duration", "chargingPower"}, "optional fields that were not passed are omitted, got {}".format(sorted(cmd.keys()))

    # Every optional field belongs inside the command object - the API ignores them at the top level (GH#5376)
    published.clear()
    ok = run_async(
        api.send_battery_command(
            "SIG002",
            "discharge",
            30,
            charging_power_kw=1.234,
            pv_power_kw=1.8,
            max_sell_power_kw=4.0,
            max_purchase_power_kw=6.5,
            charge_priority_type="GRID",
            discharge_priority_type="PV",
        )
    )
    assert ok is True, "send_battery_command with every optional field should return True"
    assert len(published) == 1, "One MQTT publish expected for the second command"
    topic, payload = published[0]
    assert set(payload.keys()) == {"accessToken", "commands"}, "nothing but accessToken and commands at the top level, got {}".format(sorted(payload.keys()))
    assert len(payload["commands"]) == 1, "One command expected"
    cmd = payload["commands"][0]
    expected = {"chargingPower": 1.23, "pvPower": 1.8, "maxSellPower": 4.0, "maxPurchasePower": 6.5, "chargePriorityType": "GRID", "dischargePriorityType": "PV"}
    for key, value in expected.items():
        assert cmd.get(key) == value, "{} in commands[0] should be {}, got {}".format(key, value, cmd.get(key))

    # A zero power limit is a real instruction (hold the battery), so it must be sent rather than dropped
    published.clear()
    ok = run_async(api.send_battery_command("SIG003", "selfConsumption", 30, charging_power_kw=0.0))
    assert ok is True, "send_battery_command with a zero power limit should return True"
    cmd = published[0][1]["commands"][0]
    assert cmd.get("chargingPower") == 0.0, "chargingPower 0 in commands[0], got {}".format(cmd.get("chargingPower"))

    return failed


def test_sigenergy_send_battery_command_no_token(my_predbat):
    """Test send_battery_command returns False when token cannot be obtained."""
    failed = False
    api = MockSigenergyAPI()
    # Force get_access_token to fail by returning None
    api.access_token = None
    api.token_expires_at = 0.0

    # Patch get_access_token to always return None
    async def mock_get_access_token():
        return None

    api.get_access_token = mock_get_access_token

    ok = run_async(api.send_battery_command("SIG001", "charge", 60, charging_power_kw=3.5))
    assert ok is False, "send_battery_command should return False when no token"
    assert any("No access token" in m for m in api.log_messages), "No-token error logged"

    return failed


def test_sigenergy_handle_mqtt_period(my_predbat):
    """Test _handle_mqtt_period populates energy_flow correctly from a period message."""
    failed = False
    api = MockSigenergyAPI()

    value_dict = {
        "storageSOC%": "79.7",
        "storageChargeDischargePowerW": "-2927.0",   # negative = discharging
        "PV power": "0.0",
        "gridActivePowerW": "3.0",
        "inverterActivePowerW": "2681.0",
        "storageChargeCapacityWh": "9520.0",
        "storageDischargeCapacityWh": "37410.0",
        "batteryMaxChargePowerW": "22032.0",
        "batteryMaxDischargePowerW": "36051.0",
        "operationalMode": "6.0",
        "systemStatus": "1.0",
    }

    api._handle_mqtt_period("SYS1", value_dict)

    # Realtime power fields land in energy_flow
    flow = api.energy_flow.get("SYS1", {})
    assert abs(flow["batterySoc"] - 79.7) < 0.01, "batterySoc = 79.7%"
    # storageChargeDischargePowerW -2927 W (negative=discharging), negated to positive=discharging (Predbat convention)
    assert abs(flow["batteryPower"] - 2.927) < 0.01, "batteryPower = 2.927 kW (discharging)"
    assert abs(flow["pvPower"] - 0.0) < 0.001, "pvPower = 0.0"
    # gridActivePowerW is positive=import, negated to positive=export (Predbat convention)
    assert abs(flow["gridPower"] - (-0.003)) < 0.001, "gridPower = -0.003 kW (3W import negated to export convention)"
    # loadPower = pv + bat_discharge - grid_export = 0 + 2.927 - (-0.003) = 2.930
    assert abs(flow["loadPower"] - 2.930) < 0.01, "loadPower derived = 2.930 kW"
    assert abs(flow["inverterPower"] - 2.681) < 0.001, "inverterPower = 2.681 kW"
    assert "chargeCapacityKwh" not in flow, "capacity/status fields must not be in energy_flow"

    # Capacity, power and mode fields land in system_status (not energy_flow)
    status = api.system_status.get("SYS1", {})
    assert abs(status["chargeCapacity"] - 9.52) < 0.01, "chargeCapacity = 9.52 kWh"
    assert abs(status["dischargeCapacity"] - 37.41) < 0.01, "dischargeCapacity = 37.41 kWh"
    assert abs(status["ratedChargePower"] - 22.032) < 0.01, "ratedChargePower = 22.032 kW"
    assert abs(status["ratedDischargePower"] - 36.051) < 0.01, "ratedDischargePower = 36.051 kW"
    assert status["operationalMode"] == 6.0, "operationalMode = 6.0"
    assert status["systemStatus"] == 1.0, "systemStatus = 1.0"
    assert any("MQTT period" in m and "80" in m for m in api.log_messages), "Period data logged"

    return failed


def test_sigenergy_handle_mqtt_period_partial_update(my_predbat):
    """Test _handle_mqtt_period merges partial (delta) messages onto previous values.

    The broker only includes fields that changed since the last message. A
    second message that omits e.g. 'PV power' must not reset pvPower to 0 -
    it should keep reading back the last known value.
    """
    failed = False
    api = MockSigenergyAPI()

    full_message = {
        "storageSOC%": "79.7",
        "storageChargeDischargePowerW": "-2927.0",
        "PV power": "5000.0",
        "gridActivePowerW": "3.0",
        "inverterActivePowerW": "2681.0",
        "storageChargeCapacityWh": "9520.0",
        "storageDischargeCapacityWh": "37410.0",
        "batteryMaxChargePowerW": "22032.0",
        "batteryMaxDischargePowerW": "36051.0",
        "operationalMode": "6.0",
        "systemStatus": "1.0",
    }
    api._handle_mqtt_period("SYS1", full_message)

    # Second message only reports that the battery power changed - PV power,
    # grid power etc. are omitted because they haven't changed.
    partial_message = {"storageChargeDischargePowerW": "-1000.0"}
    api._handle_mqtt_period("SYS1", partial_message)

    flow = api.energy_flow.get("SYS1", {})
    assert abs(flow["batteryPower"] - 1.0) < 0.001, "batteryPower updated from partial message = 1.0 kW (discharging)"
    assert abs(flow["pvPower"] - 5.0) < 0.001, "pvPower retained from previous full message = 5.0 kW, not reset to 0"
    assert abs(flow["gridPower"] - (-0.003)) < 0.001, "gridPower retained from previous full message"
    assert abs(flow["batterySoc"] - 79.7) < 0.01, "batterySoc retained from previous full message"

    status = api.system_status.get("SYS1", {})
    assert status["operationalMode"] == 6.0, "operationalMode retained from previous full message"

    return failed


def test_sigenergy_handle_mqtt_period_never_reported_field(my_predbat):
    """Regression test for #4663: a field the broker has never sent must not zero the REST value.

    The partial-update merge above only helps once a field has been seen at least once. A system
    whose period messages carry just "PV power" leaves storageSOC% absent from the merged state
    forever, and defaulting it to 0 overwrote the SoC the REST poll had already fetched.

    Live effect: the reporter's battery read 30.84kWh/85% from REST, a period message arrived
    carrying only PV, and Predbat immediately replanned against a 0% battery in the middle of an
    export window.
    """
    failed = False
    api = MockSigenergyAPI()

    # REST poll has populated a good, complete picture
    api.energy_flow["SYS1"] = {
        "batterySoc": 85.0,
        "batteryPower": -4.127,
        "pvPower": 4.42,
        "gridPower": -0.27,
        "loadPower": 3.857,
        "evPower": 0.0,
        "inverterPower": 2.5,
    }

    # The only period message this system ever sends carries PV power and nothing else
    api._handle_mqtt_period("SYS1", {"PV power": "4420.0"})

    flow = api.energy_flow.get("SYS1", {})
    if abs(flow["batterySoc"] - 85.0) > 0.01:
        print("ERROR: batterySoc should be retained from the REST poll, got {}".format(flow["batterySoc"]))
        failed = True
    if abs(flow["batteryPower"] - (-4.127)) > 0.001:
        print("ERROR: batteryPower should be retained from the REST poll, got {}".format(flow["batteryPower"]))
        failed = True
    if abs(flow["gridPower"] - (-0.27)) > 0.001:
        print("ERROR: gridPower should be retained from the REST poll, got {}".format(flow["gridPower"]))
        failed = True
    # The field the message did carry must still be applied
    if abs(flow["pvPower"] - 4.42) > 0.001:
        print("ERROR: pvPower should come from the period message, got {}".format(flow["pvPower"]))
        failed = True

    # With nothing previously known either, an absent field is still 0 rather than raising
    api2 = MockSigenergyAPI()
    api2._handle_mqtt_period("SYS2", {"PV power": "1000.0"})
    flow2 = api2.energy_flow.get("SYS2", {})
    if flow2["batterySoc"] != 0.0:
        print("ERROR: batterySoc with no prior value should default to 0, got {}".format(flow2["batterySoc"]))
        failed = True

    return failed


def test_sigenergy_handle_mqtt_change(my_predbat):
    """Test _handle_mqtt_change updates controls and systems from a change message."""
    failed = False
    api = MockSigenergyAPI()
    api.systems["SYS1"] = {"systemName": "Test System"}

    value_dict = {
        "batteryRatedChargePowerW": "22000.0",
        "batteryRatedCapabilityWh": "45200.0",
        "backupCutOffSOC%": "15.0",
        "batteryRatedDischargePowerW": "24000.0",
        "inverterMaxActivePowerW": "12000.0",
        "dischargeCutOffSOC%": "5.0",
        "chargeCutOffSOC%": "100.0",
        "gridMaxBackfeedPowerW": "5000.0",
    }

    api._handle_mqtt_change("SYS1", value_dict)

    # Controls
    assert api.controls["SYS1"]["reserve"] == 5, "reserve = 5 (dischargeCutOffSOC%), got {}".format(api.controls["SYS1"]["reserve"])
    assert api.controls["SYS1"]["charge"]["target_soc"] == 100, "charge target_soc = 100 (chargeCutOffSOC%)"
    assert "target_soc" not in api.controls["SYS1"].get("export", {}), "The device's discharge cut-off must not overwrite Predbat's export target"
    assert api.device_cutoffs["SYS1"] == {"backup": 15.0, "discharge": 5.0}, "Both cut-offs kept as the device reported them, got {}".format(api.device_cutoffs.get("SYS1"))

    # System capacity and power limits
    sys = api.systems["SYS1"]
    assert abs(sys["batteryCapacity"] - 45.2) < 0.01, "batteryCapacity = 45.2 kWh"
    assert abs(sys["ratedChargePower"] - 22.0) < 0.01, "ratedChargePower = 22.0"
    assert abs(sys["ratedDischargePower"] - 24.0) < 0.01, "ratedDischargePower = 24.0"
    assert abs(sys["ratedActivePower"] - 12.0) < 0.01, "ratedActivePower = 12.0"
    assert api.grid_export["SYS1"] == {"gridMaxBackfeedPowerW": 5000.0}, "Backfeed limit kept in W for the export limit, got {}".format(api.grid_export.get("SYS1"))
    assert any("MQTT change" in m for m in api.log_messages), "Change data logged"

    return failed


def test_sigenergy_handle_mqtt_alarm(my_predbat):
    """Test _handle_mqtt_alarm logs a warning."""
    failed = False
    api = MockSigenergyAPI()
    api._handle_mqtt_alarm("SYS1", [{"alarmCode": "E001", "alarmMsg": "Overvoltage"}])
    assert any("alarm" in m.lower() and "SYS1" in m for m in api.log_messages), "Alarm warning logged"
    return failed


def test_sigenergy_mqtt_listener_loop(my_predbat):
    """Test _mqtt_listener_loop dispatches period and change messages and stops on api_stop."""
    failed = False
    import json as _json
    api = MockSigenergyAPI()
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999
    api.systems["TESTA1700000000"] = {"systemName": "Test"}
    api.api_stop = False

    period_payload = _json.dumps([{
        "deviceType": "system",
        "systemId": "TESTA1700000000",
        "value": {
            "storageSOC%": "55.0",
            "storageChargeDischargePowerW": "1000.0",
            "PV power": "2000.0",
            "gridActivePowerW": "500.0",
        },
    }]).encode()

    change_payload = _json.dumps([{
        "deviceType": "system",
        "systemId": "TESTA1700000000",
        "value": {
            "backupCutOffSOC%": "20.0",
            "chargeCutOffSOC%": "95.0",
            "dischargeCutOffSOC%": "10.0",
        },
    }]).encode()

    # Build fake MQTT messages
    class FakeMessage:
        def __init__(self, topic, payload):
            self.topic = topic
            self.payload = payload
            self.qos = 0
            self.retain = False

    messages_to_deliver = [
        FakeMessage("openapi/period/test_app_key/TESTA1700000000", period_payload),
        FakeMessage("openapi/change/test_app_key/TESTA1700000000", change_payload),
    ]

    publishes = []
    subscribed_topics = []

    class FakeMQTTClient:
        """Async context manager that yields two messages then exits cleanly."""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def subscribe(self, topic):
            subscribed_topics.append(topic)

        async def publish(self, topic, payload=None, qos=0, **kwargs):
            publishes.append((topic, payload))

        # Make client.messages an async iterable that yields the two messages
        # and then sets api_stop so the outer loop exits after one connection cycle.
        class _Messages:
            def __init__(self, msgs, api):
                self._msgs = iter(msgs)
                self._api = api

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    return next(self._msgs)
                except StopIteration:
                    # Signal the outer loop to stop, then end this iteration
                    self._api.api_stop = True
                    raise StopAsyncIteration

        @property
        def messages(self):
            return FakeMQTTClient._Messages(messages_to_deliver, api)

    async def fake_sleep(seconds):
        """Record each pause in line with the publishes, so their order can be checked."""
        publishes.append(("sleep", seconds))

    with _api_mqtt_factory(api, lambda **kwargs: FakeMQTTClient()):
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            with _api_clock(api, SimpleNamespace(monotonic=lambda: 4321.5, time=lambda: 1_700_001_234.5, sleep=fake_sleep)):
                _base_run_async(api._mqtt_listener_loop())

    # Period message: energy_flow updated
    flow = api.energy_flow.get("TESTA1700000000", {})
    assert abs(flow.get("batterySoc", 0) - 55.0) < 0.01, "batterySoc from MQTT period = 55%"
    # storageChargeDischargePowerW +1000W (charging), negated to -1.0 kW (Predbat convention: negative=charging)
    assert abs(flow.get("batteryPower", 0) - (-1.0)) < 0.01, "batteryPower = -1.0 kW (charging)"

    # Change message: controls updated
    ctrl = api.controls.get("TESTA1700000000", {})
    assert ctrl.get("reserve") == 10, "reserve = 10 (dischargeCutOffSOC%) from MQTT change"
    assert ctrl.get("charge", {}).get("target_soc") == 95, "charge target_soc = 95"
    assert ctrl.get("export", {}).get("target_soc") is None, "export target_soc is Predbat's own, not the device's discharge cut-off"

    # Subscription requests published (3: period, change, alarm)
    sub_topics = [t for t, _ in publishes]
    assert "openapi/subscription/period" in sub_topics, "period subscription published"
    assert "openapi/subscription/change" in sub_topics, "change subscription published"
    assert "openapi/subscription/alarm" in sub_topics, "alarm subscription published"
    # The change subscription is cancelled first, so Sigenergy treats it as new and sends the full snapshot
    assert "openapi/unsubscription/change" in sub_topics, "change subscription cancelled before re-subscribing"
    assert sub_topics.index("openapi/unsubscription/change") < sub_topics.index("openapi/subscription/change"), "cancel precedes subscribe: {}".format(sub_topics)
    payloads = dict(publishes)
    assert payloads["openapi/unsubscription/change"] == payloads["openapi/subscription/change"], "cancel carries the same token and system list"
    # Different topics, so delivery order isn't guaranteed - the subscribe waits for the cancel to land
    cancel_at = sub_topics.index("openapi/unsubscription/change")
    assert publishes[cancel_at + 1] == ("sleep", SIGENERGY_MQTT_RESUBSCRIBE_DELAY), "pause after the cancel, got {}".format(publishes[cancel_at + 1])
    assert publishes[cancel_at + 1][1] > 0, "pause must be non-zero, got {}".format(publishes[cancel_at + 1])

    # last_mqtt_update was set per system
    assert api.last_mqtt_update.get("TESTA1700000000") == 1_700_001_234.5, "last_mqtt_update was stamped from the component's wall clock, got {}".format(api.last_mqtt_update)
    assert api.last_mqtt_mono.get("TESTA1700000000") == 4321.5, "last_mqtt_mono was stamped from the component's monotonic clock, got {}".format(api.last_mqtt_mono)

    # MQTT topic subscriptions are scoped to the managed system, not a "#" wildcard
    # across every system on the app_key.
    assert len(subscribed_topics) == 3, "one topic per message type for the single managed system, got {}".format(subscribed_topics)
    assert all("TESTA1700000000" in t for t in subscribed_topics), "topics scoped to the managed system_id: {}".format(subscribed_topics)
    assert not any("#" in t for t in subscribed_topics), "no wildcard system_id in subscribed topics: {}".format(subscribed_topics)

    return failed


def test_sigenergy_mqtt_listener_loop_ignores_other_systems(my_predbat):
    """Test _mqtt_listener_loop ignores MQTT messages for systems outside self.systems.

    Subscriptions are scoped to self.systems, but this is a defensive test for
    the belt-and-suspenders filter in case a stray message still arrives for a
    system outside our discovered/filtered set (e.g. excluded by system_id_filter).
    Only api.systems (the discovered/filtered set) should end up populated.
    """
    failed = False
    import json as _json

    api = MockSigenergyAPI()
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999
    # Only one system is in scope - the account may have others.
    api.systems["ZOO1755782498"] = {"systemName": "In scope"}
    api.api_stop = False

    period_payload_other_system = _json.dumps([{
        "deviceType": "system",
        "systemId": "TESTA1700000000",  # not in api.systems - must be ignored
        "value": {
            "storageSOC%": "80.0",
            "storageChargeDischargePowerW": "1000.0",
            "PV power": "2000.0",
            "gridActivePowerW": "500.0",
        },
    }]).encode()

    class FakeMessage:
        def __init__(self, topic, payload):
            self.topic = topic
            self.payload = payload
            self.qos = 0
            self.retain = False

    messages_to_deliver = [
        FakeMessage("openapi/period/test_app_key/TESTA1700000000", period_payload_other_system),
    ]

    class FakeMQTTClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def subscribe(self, topic):
            pass

        async def publish(self, topic, payload=None, qos=0, **kwargs):
            pass

        class _Messages:
            def __init__(self, msgs, api):
                self._msgs = iter(msgs)
                self._api = api

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    return next(self._msgs)
                except StopIteration:
                    self._api.api_stop = True
                    raise StopAsyncIteration

        @property
        def messages(self):
            return FakeMQTTClient._Messages(messages_to_deliver, api)

    with _api_mqtt_factory(api, lambda **kwargs: FakeMQTTClient()):
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            run_async(api._mqtt_listener_loop())

    assert "TESTA1700000000" not in api.energy_flow, "energy_flow not populated for out-of-scope system"
    assert "TESTA1700000000" not in api.last_mqtt_update, "last_mqtt_update not set for out-of-scope system"
    other_slug = api._system_slug("TESTA1700000000")
    assert "sensor.predbat_sigenergy_{}_battery_soc".format(other_slug) not in api.dashboard_items, "no entities published for out-of-scope system"

    return failed


def _run_listener_with_messages(api, messages):
    """Run _mqtt_listener_loop over one fake connection that delivers (topic, payload) pairs, then stops."""

    class FakeMessage:
        """Minimal stand-in for an aiomqtt message."""

        def __init__(self, topic, payload):
            self.topic = topic
            self.payload = payload
            self.qos = 0
            self.retain = False

    class _Messages:
        """Async iterator that yields the messages and then stops the listener."""

        def __init__(self, msgs):
            self._msgs = iter(msgs)

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                return next(self._msgs)
            except StopIteration:
                api.api_stop = True
                raise StopAsyncIteration

    class FakeMQTTClient:
        """Async context manager standing in for aiomqtt.Client."""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def subscribe(self, topic):
            pass

        async def publish(self, topic, payload=None, qos=0, **kwargs):
            pass

        @property
        def messages(self):
            return _Messages([FakeMessage(topic, payload) for topic, payload in messages])

    with _api_mqtt_factory(api, lambda **kwargs: FakeMQTTClient()):
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            run_async(api._mqtt_listener_loop())


def _period_payload(sid, soc, statistics_time=None, extra=None):
    """Build an MQTT period payload as the broker sends it, optionally with its statisticsTime envelope field and extra value fields."""
    import json as _json

    entry = {"deviceType": "system", "systemId": sid, "snCode": sid, "value": {"storageSOC%": str(soc), "storageChargeDischargePowerW": "-8804.0", "PV power": "0.0", "gridActivePowerW": "-4861.0"}}
    if extra:
        entry["value"].update(extra)
    if statistics_time is not None:
        entry["statisticsTime"] = statistics_time
    return _json.dumps([entry]).encode()


def test_sigenergy_mqtt_listener_ignores_stale_period(my_predbat):
    """A period message whose reading (statisticsTime) is over 5 minutes old on arrival must not overwrite live data.

    Live on 2026-10-25 the broker's period feed fell up to 2h behind: a message arriving at 19:16:56 UTC carried
    statisticsTime 17:20:00 and SOC 61.3%, while energyFlow said 7%. Applying it made Predbat plan from the old SOC.
    """
    failed = False
    sid = "SIG001"
    api = MockSigenergyAPI()
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999
    api.systems[sid] = {"systemName": "Test"}
    api.api_stop = False
    # Current reading from the REST energyFlow poll
    api.energy_flow[sid] = {"batterySoc": 7.0, "batteryPower": 0.6, "pvPower": 0.0, "gridPower": 0.0, "loadPower": 0.6, "evPower": 0.0}

    _run_listener_with_messages(api, [("openapi/period/test_app_key/{}".format(sid), _period_payload(sid, 61.3, statistics_time=int(time.time()) - 7020))])

    assert api.energy_flow[sid]["batterySoc"] == 7.0, "stale MQTT SOC must not replace the REST reading, got {}".format(api.energy_flow[sid]["batterySoc"])
    assert api.mqtt_data_lag.get(sid, 0) >= 7000, "lag between statisticsTime and arrival recorded, got {}".format(api.mqtt_data_lag.get(sid))
    assert api.last_mqtt_update.get(sid, 0) > 0, "arrival still recorded - it drives inverter_time, which must not look skewed"
    warnings = [m for m in api.log_messages if m.startswith("Warn:") and "MQTT" in m and "117 minutes" in m]
    assert warnings, "a warning gives the MQTT data age: {}".format([m for m in api.log_messages if m.startswith("Warn:")])
    # The broker only sends changed fields, so the stale values must still be merged for later deltas
    assert api.mqtt_period_raw.get(sid, {}).get("storageSOC%") == "61.3", "stale fields merged into the raw state"
    return failed


def test_sigenergy_mqtt_listener_applies_fresh_period(my_predbat):
    """A period message whose statisticsTime is recent is applied as before, and its small lag recorded."""
    failed = False
    sid = "SIG001"
    api = MockSigenergyAPI()
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999
    api.systems[sid] = {"systemName": "Test"}
    api.api_stop = False
    api.energy_flow[sid] = {"batterySoc": 7.0, "batteryPower": 0.6, "pvPower": 0.0, "gridPower": 0.0, "loadPower": 0.6, "evPower": 0.0}

    _run_listener_with_messages(api, [("openapi/period/test_app_key/{}".format(sid), _period_payload(sid, 61.3, statistics_time=int(time.time()) - 20))])

    assert abs(api.energy_flow[sid]["batterySoc"] - 61.3) < 0.01, "fresh MQTT SOC applied, got {}".format(api.energy_flow[sid]["batterySoc"])
    assert api.mqtt_data_lag.get(sid, 999) < 60, "small lag recorded, got {}".format(api.mqtt_data_lag.get(sid))
    assert not [m for m in api.log_messages if "minutes old" in m], "no staleness warning for fresh data"
    return failed


def test_sigenergy_mqtt_listener_republishes_controls_on_new_ceiling(my_predbat):
    """A period message that changes the inverter's reported power ceiling republishes the controls, so the charge and
    export rate numbers' max follows it (#5784). publish_controls() is otherwise only run on the first tick, a change
    message or a control write, so on a cold cache the sliders stayed at the nameplate. A stale message's ceiling is
    taken too, since it is a fixed figure, not a live reading, and the broker may lag for hours."""
    failed = False
    sid = "SIG001"
    topic = "openapi/period/test_app_key/{}".format(sid)
    ceiling = {"inverterMaxFeedInActivePowerW": "6600.0", "inverterMaxAbsorptionActivePowerW": "6600.0"}

    def make_api():
        """A started API for one 6.0 kW system with the publishers mocked."""
        api = MockSigenergyAPI()
        api.access_token = "tok"
        api.token_expires_at = 9_999_999_999
        api.systems[sid] = {"systemName": "Test"}
        api.devices[sid] = [{"deviceType": "Inverter", "attrMap": {"ratedActivePower": 6.0}}]
        api.energy_flow[sid] = {"batterySoc": 7.0, "batteryPower": 0.0, "pvPower": 0.0, "gridPower": 0.0, "loadPower": 0.0, "evPower": 0.0}
        api.api_stop = False
        api.api_started = True
        api.publish_controls = AsyncMock()
        api.publish_system_entities = AsyncMock()
        return api

    # Fresh messages: the first ceiling republishes the controls, a repeat of the same figure or a message without it does not
    api = make_api()
    fresh = int(time.time()) - 20
    _run_listener_with_messages(
        api,
        [
            (topic, _period_payload(sid, 50.0, statistics_time=fresh, extra=ceiling)),
            (topic, _period_payload(sid, 51.0, statistics_time=fresh, extra=ceiling)),
            (topic, _period_payload(sid, 52.0, statistics_time=fresh)),
        ],
    )
    if [c.args for c in api.publish_controls.call_args_list] != [(sid,)]:
        print("ERROR: a new ceiling should republish the controls once for {}, got {}".format(sid, api.publish_controls.call_args_list))
        failed = True
    if abs(api._get_inverter_max_power_kw(sid) - 6.6) > 1e-9:
        print("ERROR: the reported ceiling should be used, got {}".format(api._get_inverter_max_power_kw(sid)))
        failed = True

    # A changed figure republishes again
    api.api_stop = False
    _run_listener_with_messages(api, [(topic, _period_payload(sid, 53.0, statistics_time=fresh, extra={"inverterMaxFeedInActivePowerW": "6500.0"}))])
    if api.publish_controls.call_count != 2:
        print("ERROR: a changed ceiling should republish the controls, got {} calls".format(api.publish_controls.call_count))
        failed = True

    # A stale message: its live readings are not applied, but the ceiling is stored and the controls republished
    api = make_api()
    _run_listener_with_messages(api, [(topic, _period_payload(sid, 61.3, statistics_time=int(time.time()) - 7020, extra=ceiling))])
    if api.energy_flow[sid]["batterySoc"] != 7.0:
        print("ERROR: a stale message's SOC must not be applied, got {}".format(api.energy_flow[sid]["batterySoc"]))
        failed = True
    if abs(api._get_inverter_max_power_kw(sid) - 6.6) > 1e-9:
        print("ERROR: a stale message's ceiling should be stored, got {}".format(api._get_inverter_max_power_kw(sid)))
        failed = True
    if [c.args for c in api.publish_controls.call_args_list] != [(sid,)]:
        print("ERROR: a stale message's new ceiling should republish the controls, got {}".format(api.publish_controls.call_args_list))
        failed = True

    # Before the component has started nothing is published; the first-tick publish_controls() picks the ceiling up
    api = make_api()
    api.api_started = False
    _run_listener_with_messages(api, [(topic, _period_payload(sid, 50.0, statistics_time=fresh, extra=ceiling))])
    if api.publish_controls.call_count != 0:
        print("ERROR: nothing should be published before the component has started, got {}".format(api.publish_controls.call_args_list))
        failed = True

    return failed


def test_sigenergy_run_polls_rest_when_mqtt_lagging(my_predbat):
    """MQTT arriving on time but carrying old readings is not fresh - run() polls energyFlow instead."""
    failed = False
    sid = "SIG001"

    def _make_api(lag_seconds):
        """Build an API whose last MQTT message arrived just now, carrying a reading lag_seconds old."""
        api = MockSigenergyAPI()
        api.systems = {sid: {"deviceList": []}}
        api.current_mode = {sid: SIGENERGY_MODE_VPP}
        api.system_id_filter = {sid}
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=True)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock(return_value=True)
        api.fetch_history_totals = AsyncMock(return_value=True)
        api.publish_system_entities = AsyncMock()
        api.apply_controls = AsyncMock()
        api.last_mqtt_update[sid] = time.time() - 30
        api.last_mqtt_mono[sid] = api.monotonic() - 30
        api.mqtt_data_lag[sid] = lag_seconds
        return api

    api = _make_api(lag_seconds=7020)
    run_async(api.run(seconds=300, first=False))
    api.fetch_energy_flow.assert_called_once_with(sid)

    api = _make_api(lag_seconds=20)
    run_async(api.run(seconds=300, first=False))
    api.fetch_energy_flow.assert_not_called()
    return failed


def test_sigenergy_run_mqtt_fresh_window_covers_cadence_jitter(my_predbat):
    """The broker's ~5 min period cadence jitters past 300s, so a message up to 450s old still counts as fresh.

    Live gaps between period messages ran 214-411s; with a 300s window a poll tick landing in that
    jitter sent a REST poll on a healthy feed (6 of 16 REST polls in one afternoon). A genuine broker
    silence (10-20 min seen) must still fall back to REST.
    """
    sid = "SIG001"

    def _run_with_mqtt_age(age_seconds):
        """Run one poll tick with the last MQTT message age_seconds old, carrying a current reading."""
        api = MockSigenergyAPI()
        api.systems = {sid: {"deviceList": []}}
        api.current_mode = {sid: SIGENERGY_MODE_VPP}
        api.system_id_filter = {sid}
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=True)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock(return_value=True)
        api.fetch_history_totals = AsyncMock(return_value=True)
        api.publish_system_entities = AsyncMock()
        api.apply_controls = AsyncMock()
        api.last_mqtt_update[sid] = time.time() - age_seconds
        api.last_mqtt_mono[sid] = api.monotonic() - age_seconds
        api.mqtt_data_lag[sid] = 5
        run_async(api.run(seconds=300, first=False))
        return api.fetch_energy_flow.call_count

    failed = False
    for age, expected_polls in ((60, 0), (366, 0), (418, 0), (449, 0), (451, 1), (720, 1)):
        polls = _run_with_mqtt_age(age)
        if polls != expected_polls:
            print("ERROR: MQTT {}s old: expected {} REST poll(s), got {}".format(age, expected_polls, polls))
            failed = True
    return failed


def test_sigenergy_fetch_inverter_realtime(my_predbat):
    """Test fetch_inverter_realtime maps realtimeInfo fields to energy_flow correctly."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    # Populate a minimal device list with one Inverter
    api.devices["SYS1"] = [
        {"deviceType": "Inverter", "serialNumber": "INV001"},
        {"deviceType": "Battery", "serialNumber": "BAT001"},
    ]

    # realtimeInfo response: batPower positive=discharging (3.0 kW discharging)
    # activePower is the inverter's AC output, not the grid - it must not reach gridPower
    # pvPower 5.0 kW
    # batSoc 72.0 %
    # pvEnergyDaily 12.5 kWh
    fake_response = {
        "code": 0,
        "data": {
            "systemId": "SYS1",
            "serialNumber": "INV001",
            "deviceType": "Inverter",
            "realTimeInfo": {
                "batSoc": 72.0,
                "batPower": 3.0,   # discharging → batteryPower should be -3.0
                "pvPower": 5.0,
                "activePower": 1.5,  # inverter AC output - ignored
                "pvEnergyDaily": 12.5,
            },
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_inverter_realtime("SYS1"))

    assert ok is True, "fetch_inverter_realtime should return True"
    flow = api.energy_flow.get("SYS1", {})

    assert flow.get("batterySoc") == 72.0, "batterySoc = 72.0"
    # batPower 3.0 (discharging) already matches Predbat convention (positive=discharge) - no negation
    assert flow.get("batteryPower") == 3.0, "batteryPower = 3.0 (discharging, unchanged)"
    assert flow.get("pvPower") == 5.0, "pvPower = 5.0"
    # No earlier reading to hold, and realtimeInfo has no grid figure - so grid and load stay 0
    assert flow.get("gridPower") == 0.0, "gridPower not taken from activePower, got {}".format(flow.get("gridPower"))
    assert flow.get("loadPower") == 0.0, "loadPower not derived without a grid figure, got {}".format(flow.get("loadPower"))
    assert flow.get("evPower") == 0.0, "evPower = 0.0 (not available)"

    # pvEnergyDaily should update daily_summary
    daily = api.daily_summary.get("SYS1", {})
    assert daily.get("dailyPowerGeneration") == 12.5, "daily PV yield updated from pvEnergyDaily"

    return failed


def test_sigenergy_fetch_inverter_realtime_pv_power_key_fallback(my_predbat):
    """Regression test for #4663: realtimeInfo spells PV power "pVPower" (capital V), not the
    natural-looking "pvPower" read by the code before the fix - which silently defaulted PV to 0
    forever. Covers the fallback chain pVPower -> pvTotalPower -> pvPower in priority order."""
    failed = False

    def _fetch_pv(realtime_info):
        api = MockSigenergyAPI()
        api.access_token = "fake_token"
        api.token_expires_at = 9_999_999_999
        api._last_request_time = 0
        api.devices["SYS1"] = [{"deviceType": "Inverter", "serialNumber": "INV001"}]

        fake_response = {
            "code": 0,
            "data": {
                "systemId": "SYS1",
                "serialNumber": "INV001",
                "deviceType": "Inverter",
                "realTimeInfo": realtime_info,
            },
        }
        mock_response = _make_mock_response(status=200, json_data=fake_response)
        mock_session = _make_mock_session(mock_response)
        with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
            ok = run_async(api.fetch_inverter_realtime("SYS1"))
        assert ok is True, "fetch_inverter_realtime should return True"
        return api.energy_flow.get("SYS1", {}).get("pvPower")

    # pVPower is primary - used even when the other two spellings are also present and disagree.
    pv = _fetch_pv({"batSoc": 50.0, "pVPower": 4.66, "pvTotalPower": 4.38, "pvPower": 0.0})
    assert pv == 4.66, "pVPower should be read as the primary PV key, got {}".format(pv)

    # No pVPower - falls back to pvTotalPower.
    pv = _fetch_pv({"batSoc": 50.0, "pvTotalPower": 4.38, "pvPower": 0.0})
    assert pv == 4.38, "should fall back to pvTotalPower when pVPower is absent, got {}".format(pv)

    # Neither pVPower nor pvTotalPower - falls back to pvPower.
    pv = _fetch_pv({"batSoc": 50.0, "pvPower": 2.1})
    assert pv == 2.1, "should fall back to pvPower when the other two are absent, got {}".format(pv)

    # None of the three present - the #4663 regression case: silently stuck at 0, not an error.
    pv = _fetch_pv({"batSoc": 50.0})
    assert pv == 0.0, "should read 0.0, not error, when no PV key is present at all, got {}".format(pv)

    return failed


def test_sigenergy_fetch_energy_flow(my_predbat):
    """Test fetch_energy_flow negates the raw batteryPower to Predbat convention.

    The raw /energyFlow API returns batteryPower positive=charging, but Predbat
    (and every other sigenergy.py ingestion path) expects positive=discharging.
    gridPower/pvPower/evPower already match Predbat's convention and must pass through
    unchanged; loadPower gains evPower, as the vendor's loadPower leaves the DC EV charger out.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    fake_response = {
        "code": 0,
        "data": {
            "pvPower": 10.1,
            "gridPower": 2.5,
            "evPower": 0.4,
            "loadPower": 3.2,
            "batteryPower": 4.0,  # charging (raw convention) -> should be negated to -4.0
            "batterySoc": 88.0,
        },
    }

    mock_response = _make_mock_response(status=200, json_data=fake_response)
    mock_session = _make_mock_session(mock_response)

    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        ok = run_async(api.fetch_energy_flow("SYS1"))

    assert ok is True, "fetch_energy_flow should return True"
    flow = api.energy_flow.get("SYS1", {})
    assert flow.get("batterySoc") == 88.0, "batterySoc = 88.0"
    assert flow.get("batteryPower") == -4.0, "batteryPower negated to -4.0 (charging, Predbat convention)"
    assert flow.get("pvPower") == 10.1, "pvPower = 10.1 (unchanged)"
    assert flow.get("gridPower") == 2.5, "gridPower = 2.5 (unchanged, already Predbat convention)"
    assert abs(flow.get("loadPower") - 3.6) < 0.0001, "loadPower = 3.2 + evPower 0.4, got {}".format(flow.get("loadPower"))
    assert flow.get("evPower") == 0.4, "evPower = 0.4 (unchanged)"

    return failed


def test_sigenergy_run_falls_back_to_realtime_when_energy_flow_fails(my_predbat):
    """run() polls energyFlow first and only calls realtimeInfo when energyFlow fails."""
    failed = False
    sid = "SIG001"

    def _make_api(energy_flow_ok):
        api = MockSigenergyAPI()
        api.systems = {sid: {"deviceList": []}}
        api.current_mode = {sid: SIGENERGY_MODE_VPP}
        api.system_id_filter = {sid}
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=energy_flow_ok)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock(return_value=True)
        api.fetch_history_totals = AsyncMock(return_value=True)
        api.publish_system_entities = AsyncMock()
        api.apply_controls = AsyncMock()
        return api

    api = _make_api(energy_flow_ok=True)
    run_async(api.run(seconds=300, first=False))
    api.fetch_energy_flow.assert_called_once_with(sid)
    api.fetch_inverter_realtime.assert_not_called()
    assert "energy_flow" in api.data_age, "energy_flow age recorded"

    api = _make_api(energy_flow_ok=False)
    run_async(api.run(seconds=300, first=False))
    api.fetch_energy_flow.assert_called_once_with(sid)
    api.fetch_inverter_realtime.assert_called_once_with(sid)
    assert "energy_flow" in api.data_age, "energy_flow age recorded after the realtime fallback succeeded"
    return failed


def test_sigenergy_fetch_inverter_realtime_live_sample_holds_grid_and_load(my_predbat):
    """realtimeInfo's activePower is inverter output; grid and load hold the last energyFlow values.

    Regression from a live VPP-mode system on 2026-10-20 while MQTT was down: realtimeInfo gave
    activePower 1.19 (== pcsActivePower, == phase V x I 245.72 x 4.89), which was read as 1.19kW
    export and gave a derived load of 0, while energyFlow polled 90s apart reported grid 0 and a
    house load being met by the battery.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.devices["MPV1"] = [{"deviceType": "Inverter", "serialNumber": "INV001"}]
    # Last energyFlow reading for the system: battery discharging 1.1kW into a 1.1kW load, grid 0
    api.energy_flow["MPV1"] = {"batterySoc": 30.9, "batteryPower": 1.1, "pvPower": 0.0, "gridPower": 0.0, "loadPower": 1.1, "evPower": 0.0}

    fake_response = {
        "code": 0,
        "data": {
            "systemId": "MPV1",
            "serialNumber": "INV001",
            "deviceType": "Inverter",
            "realTimeInfo": {
                "activePower": "1.19",
                "pcsActivePower": "1.19",
                "aPhaseVoltage": "245.72",
                "aPhaseCurrent": "4.89",
                "pVPower": 0.085,
                "pvTotalPower": "0.00",
                "batSoc": "31.10",
                "batPower": -0.638,
                "pvEnergyDaily": "0.05",
            },
        },
    }
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=fake_response))):
        ok = run_async(api.fetch_inverter_realtime("MPV1"))

    assert ok is True, "fetch_inverter_realtime should return True"
    flow = api.energy_flow["MPV1"]
    assert flow["gridPower"] == 0.0, "grid held from energyFlow, not activePower 1.19 - got {}".format(flow["gridPower"])
    assert flow["loadPower"] == 1.1, "load held from energyFlow, not derived as 0 - got {}".format(flow["loadPower"])
    assert abs(flow["batterySoc"] - 31.1) < 0.01, "SOC still updated from realtimeInfo"
    assert abs(flow["pvPower"] - 0.085) < 1e-9, "PV still updated from pVPower"
    return failed


def test_sigenergy_fetch_energy_flow_live_sample_balances(my_predbat):
    """energyFlow from the same live system balances: load = pv + battery discharge + grid import.

    Raw batteryPower -1.1 (raw convention positive=charging) is a 1.1kW discharge, which with no
    PV and no grid exactly meets the reported 1.1kW load - the cross-check that makes energyFlow
    the trustworthy REST source.
    """
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0

    fake_response = {"code": 0, "data": '{"pvPower":0.0,"gridPower":0.0,"evPower":0.0,"acPower":0.0,"loadPower":1.1,"heatPumpPower":0.0,"batteryPower":-1.1,"batterySoc":30.9}'}
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=fake_response))):
        ok = run_async(api.fetch_energy_flow("MPV1"))

    assert ok is True, "fetch_energy_flow should return True"
    flow = api.energy_flow["MPV1"]
    assert flow["batteryPower"] == 1.1, "raw -1.1 is a 1.1kW discharge in Predbat convention, got {}".format(flow["batteryPower"])
    # Predbat convention: grid +export/-import, so import = -gridPower
    assert abs(flow["loadPower"] - (flow["pvPower"] + flow["batteryPower"] - flow["gridPower"])) < 0.01, "energy balance holds: {}".format(flow)
    return failed


# Live energyFlow from an AC-coupled site (SolarEdge array beside a SigenStor) exporting 8.29kW at
# midday: pvPower and acPower both read 0 while MQTT "PV power" read 9.38kW at the same time.
AC_COUPLED_ENERGY_FLOW = {"code": 0, "data": '{"pvPower":0.0,"gridPower":8.29,"evPower":0.0,"acPower":0.0,"loadPower":0.74,"heatPumpPower":0.0,"batteryPower":0.2,"batterySoc":100.0}'}
AC_COUPLED_TOTALS = {"FROM_SOLAR": 0.08, "FROM_THIRD_PARTY_INV": 616.46, "TO_LOAD": 885.3}
HYBRID_TOTALS = {"FROM_SOLAR": 9176.11, "FROM_THIRD_PARTY_INV": 0.0, "TO_LOAD": 7200.0}


def _fetch_energy_flow_with_totals(totals, response):
    """Run fetch_energy_flow for system SYS1 with the given lifetime totals and raw response."""
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    if totals is not None:
        api.history_totals["SYS1"] = dict(totals)
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=response))):
        ok = run_async(api.fetch_energy_flow("SYS1"))
    assert ok is True, "fetch_energy_flow should return True"
    return api.energy_flow["SYS1"]


def test_sigenergy_fetch_energy_flow_third_party_pv_from_balance(my_predbat):
    """energyFlow omits third-party PV, so on an AC-coupled system PV comes from the energy balance.

    Without it pv_power read 0 on every REST poll while the array was exporting 8kW, and only
    jumped back when an MQTT period message arrived.
    """
    flow = _fetch_energy_flow_with_totals(AC_COUPLED_TOTALS, AC_COUPLED_ENERGY_FLOW)
    # load 0.74 + battery charge 0.2 + export 8.29
    assert abs(flow["pvPower"] - 9.23) < 0.01, "third-party PV recovered from the balance, got {}".format(flow["pvPower"])
    assert flow["loadPower"] == 0.74, "loadPower unchanged"
    assert flow["gridPower"] == 8.29, "gridPower unchanged"
    return False


def test_sigenergy_fetch_energy_flow_load_includes_ev(my_predbat):
    """energyFlow's loadPower leaves out the DC EV charger, so evPower is added to it.

    Live sample at night with no PV and the battery idle: importing 9.22kW, load 0.42kW, EV 8.8kW. The
    published load then matches the MQTT-derived load (pv + battery - grid) and load_lifetime, which
    both hold the charger; car_charging_energy takes it back out of the load history.
    """
    response = {"code": 0, "data": '{"pvPower":0.0,"gridPower":-9.22,"evPower":8.8,"acPower":0.0,"loadPower":0.42,"heatPumpPower":0.0,"batteryPower":0.0,"batterySoc":25.5}'}
    flow = _fetch_energy_flow_with_totals(None, response)
    # Predbat convention: grid +export/-import, so import = -gridPower
    assert abs(flow["loadPower"] - 9.22) < 0.01, "loadPower should be house 0.42 + EV 8.8: {}".format(flow)
    assert abs(flow["loadPower"] - (flow["pvPower"] + flow["batteryPower"] - flow["gridPower"])) < 0.01, "same balance as the MQTT-derived load: {}".format(flow)
    assert flow["evPower"] == 8.8, "evPower passed through"
    return False


def test_sigenergy_fetch_energy_flow_third_party_pv_with_ev_charging(my_predbat):
    """Third-party PV still balances while the DC EV charger draws in daylight.

    9.2kW of third-party PV feeding a 7kW EV, 1kW of load and 1.2kW of export: without evPower in the
    balance PV would read 2.2kW.
    """
    response = {"code": 0, "data": '{"pvPower":0.0,"gridPower":1.2,"evPower":7.0,"acPower":0.0,"loadPower":1.0,"heatPumpPower":0.0,"batteryPower":0.0,"batterySoc":80.0}'}
    flow = _fetch_energy_flow_with_totals(AC_COUPLED_TOTALS, response)
    assert abs(flow["pvPower"] - 9.2) < 0.01, "PV includes what the EV took, got {}".format(flow["pvPower"])
    assert flow["evPower"] == 7.0, "evPower passed through"
    assert abs(flow["loadPower"] - 8.0) < 0.01, "loadPower includes the EV, got {}".format(flow["loadPower"])
    return False


def test_sigenergy_fetch_energy_flow_hybrid_pv_not_derived(my_predbat):
    """Without third-party PV the reported pvPower stands - the balance must not inflate a hybrid's PV."""
    failed = False
    noisy = {"code": 0, "data": '{"pvPower":3.0,"gridPower":0.5,"evPower":0.0,"acPower":0.0,"loadPower":1.4,"heatPumpPower":0.0,"batteryPower":1.2,"batterySoc":50.0}'}
    for label, totals in (("hybrid totals", HYBRID_TOTALS), ("no totals yet", None)):
        flow = _fetch_energy_flow_with_totals(totals, noisy)
        if flow["pvPower"] != 3.0:
            print("ERROR: {}: pvPower should stay 3.0, got {}".format(label, flow["pvPower"]))
            failed = True
    return failed


def test_sigenergy_record_reports_hybrid_from_the_ac_coupled_verdict(my_predbat):
    """Each system's record reports hybrid as not detect_ac_coupled(), and leaves it out while undecided.

    Off on a real hybrid lets PV and battery charge plan past inverter_limit; on for an AC-coupled
    site only skips the PV->battery conversion loss. So hybrid False needs clear evidence of AC
    coupling (third-party PV with no native PV), native PV is a hybrid, and anything else says
    nothing. The coordinator, not Sigenergy, sets inverter_hybrid from the records, so neither
    log_undecided_hybrid() nor automatic_config() writes the switch.
    """
    failed = False
    entity = "switch.predbat_inverter_hybrid"
    cases = [
        ("AC-coupled", {"SYS1": AC_COUPLED_TOTALS}, {"SYS1": False}),
        ("hybrid", {"SYS1": HYBRID_TOTALS}, {"SYS1": True}),
        ("hybrid with a third-party inverter as well", {"SYS1": {"FROM_SOLAR": 500.0, "FROM_THIRD_PARTY_INV": 300.0}}, {"SYS1": True}),
        ("no PV yet", {"SYS1": {"FROM_SOLAR": 0.0, "FROM_THIRD_PARTY_INV": 0.0}}, {"SYS1": "absent"}),
        ("no totals yet", {}, {"SYS1": "absent"}),
        ("one AC-coupled and one hybrid system", {"SYS1": AC_COUPLED_TOTALS, "SYS2": HYBRID_TOTALS}, {"SYS1": False, "SYS2": True}),
    ]
    for label, totals, expected in cases:
        api = MockSigenergyAPI()
        api.automatic = True
        api.systems = {sid: {"systemName": "Home"} for sid in expected}
        api.history_totals = {sid: dict(t) for sid, t in totals.items()}
        records = api.build_discovery()["inverters"]
        actual = {record["hardware_ids"]["system_id"]: record.get("hybrid", "absent") for record in records}
        if actual != expected:
            print("ERROR: {}: expected hybrid {}, got {}".format(label, expected, actual))
            failed = True
        # functions still encodes AC coupling as before: battery only once AC coupling is proven
        functions = {record["hardware_ids"]["system_id"]: record["functions"] for record in records}
        for sid, hybrid in expected.items():
            want = ["battery"] if hybrid is False else ["solar", "battery"]
            if functions[sid] != want:
                print("ERROR: {}: {} functions should stay {}, got {}".format(label, sid, want, functions[sid]))
                failed = True
        api.log_messages = []
        run_async(api.log_undecided_hybrid())
        undecided_logged = any("could not yet tell hybrid from AC coupling" in message for message in api.log_messages)
        if undecided_logged != ("absent" in expected.values()):
            print("ERROR: {}: the undecided log should appear only while a system is undecided, got {}".format(label, api.log_messages))
            failed = True
        if any("current value" in message for message in api.log_messages):
            print("ERROR: {}: the log must not claim the switch is left alone - discovery decides it: {}".format(label, api.log_messages))
            failed = True
        run_async(api.automatic_config())
        if entity in getattr(api, "external_state", {}):
            print("ERROR: {}: Sigenergy wrote {}, which is discovery's to set: {}".format(label, entity, api.external_state))
            failed = True
    return failed


def test_sigenergy_automatic_config_leaves_hybrid_to_discovery(my_predbat):
    """An AC-coupled install is still set up without help: its record says hybrid False, which discovery applies.

    automatic_config() itself no longer writes inverter_hybrid; the real Coordinator's rule decides off from the
    report, so the same evidence gives the same switch value as before.
    """
    from coordinator import Coordinator
    from mock_base import MockBase

    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {"SIG001": {"systemName": "Home"}}
    api.history_totals = {"SIG001": dict(AC_COUPLED_TOTALS)}
    run_async(api.automatic_config())
    assert "switch.predbat_inverter_hybrid" not in getattr(api, "external_state", {}), "automatic_config no longer writes inverter_hybrid"
    coordinator = Coordinator(MockBase())
    coordinator.log = lambda *_args, **_kwargs: None
    coordinator.report("sigenergy", api.build_discovery())
    assert coordinator.hybrid_decision()[0] is False, "discovery sets inverter_hybrid off from the record"
    return False


def test_sigenergy_fetch_inverter_realtime_no_inverter(my_predbat):
    """Test fetch_inverter_realtime returns False when no inverter device is found."""
    failed = False
    api = MockSigenergyAPI()
    api.devices["SYS1"] = [
        {"deviceType": "Battery", "serialNumber": "BAT001"},
    ]

    ok = run_async(api.fetch_inverter_realtime("SYS1"))
    assert ok is False, "Should return False when no inverter in device list"
    assert any("No inverter" in m for m in api.log_messages), "Warning logged about missing inverter"

    return failed


def test_sigenergy_get_inverter_serial(my_predbat):
    """Test _get_inverter_serial finds Inverter and AIO device types."""
    failed = False
    api = MockSigenergyAPI()

    # No devices → None
    api.devices["SYS1"] = []
    assert api._get_inverter_serial("SYS1") is None, "Empty device list returns None"

    # Only battery → None
    api.devices["SYS1"] = [{"deviceType": "Battery", "serialNumber": "BAT001"}]
    assert api._get_inverter_serial("SYS1") is None, "Battery-only list returns None"

    # Inverter type → found
    api.devices["SYS1"] = [
        {"deviceType": "Battery", "serialNumber": "BAT001"},
        {"deviceType": "Inverter", "serialNumber": "INV001"},
    ]
    assert api._get_inverter_serial("SYS1") == "INV001", "Inverter serial returned"

    # AIO type → found
    api.devices["SYS2"] = [{"deviceType": "AIO", "serialNumber": "AIO001"}]
    assert api._get_inverter_serial("SYS2") == "AIO001", "AIO serial returned"

    return failed


# ---------------------------------------------------------------------------
# Test registration entry point
def test_sigenergy_build_tls_context(my_predbat):
    """Test _build_tls_context builds an SSL context from PEM text content."""
    import os
    import ssl as ssl_mod
    import glob

    failed = False

    # Locate the real PEM files relative to this test file's repo root
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    key_dir = os.path.join(repo_root, "sigenergy_mqtt_key")
    ca_pem_path = os.path.join(key_dir, "ca.pem")
    client_pem_path = os.path.join(key_dir, "client.pem")
    client_key_path = os.path.join(key_dir, "client.key")

    if not os.path.exists(ca_pem_path):
        # No real certs available — test the no-cert path only
        api = MockSigenergyAPI()
        ctx = api._build_tls_context()
        assert isinstance(ctx, ssl_mod.SSLContext), "Default context returned when no certs"
        return failed

    with open(ca_pem_path) as f:
        ca_text = f.read()
    with open(client_pem_path) as f:
        client_cert_text = f.read()
    with open(client_key_path) as f:
        client_key_text = f.read()

    # Test with CA cert text only
    api = MockSigenergyAPI()
    api.ca_cert = ca_text
    ctx = api._build_tls_context()
    assert isinstance(ctx, ssl_mod.SSLContext), "SSLContext built from CA cert text"

    # Test with all three — CA + client cert + key
    api2 = MockSigenergyAPI()
    api2.ca_cert = ca_text
    api2.client_cert = client_cert_text
    api2.client_key = client_key_text
    ctx2 = api2._build_tls_context()
    assert isinstance(ctx2, ssl_mod.SSLContext), "SSLContext built from CA + client cert + key text"

    # Confirm no temp files were left behind
    leftover = glob.glob("/tmp/*.pem")
    assert not any("sigenergy" in p for p in leftover), "No temp PEM files left behind"

    return failed


def test_sigenergy_set_operating_mode(my_predbat):
    """Test set_operating_mode switches over MQTT only - no REST call, which counts against the app key's rate limit."""
    failed = False
    api = MockSigenergyAPI()

    async def mock_token():
        return "test-token"

    api.get_access_token = mock_token

    rest_calls = []
    published = []

    async def mock_request(method, path, params=None, json_data=None, retries=None, log_response=True):
        rest_calls.append({"method": method, "path": path, "json": json_data})
        return _SIGENERGY_OK

    async def mock_publish_ok(topic, payload_dict):
        published.append((topic, payload_dict))
        return True

    async def mock_publish_fail(topic, payload_dict):
        return False

    api._request = mock_request

    # Success: MQTT publish succeeds, and no REST switch is sent
    api._publish_mqtt = mock_publish_ok
    ok = run_async(api.set_operating_mode("SIG001", 0))
    assert ok is True, "set_operating_mode should return True when the MQTT publish succeeds"
    assert len(published) == 1 and published[0][0] == SIGENERGY_MQTT_TOPIC_MODE, "Mode switch published on the MQTT mode topic, got {}".format(published)
    assert published[0][1]["systemId"] == "SIG001" and published[0][1]["mode"] == "MSC", "MQTT payload carries the system and mode name, got {}".format(published[0][1])
    assert rest_calls == [], "No REST mode switch is sent, got {}".format(rest_calls)
    assert not any("Failed" in m for m in api.log_messages), "No failure logged on success"

    # Failure: MQTT publish fails, and there is no REST fallback
    api.log_messages = []
    api._publish_mqtt = mock_publish_fail
    ok = run_async(api.set_operating_mode("SIG001", 0))
    assert ok is False, "set_operating_mode should return False when the MQTT publish fails"
    assert any("Failed" in m for m in api.log_messages), "Failure warning logged when the publish fails"
    assert rest_calls == [], "No REST fallback when MQTT fails, got {}".format(rest_calls)

    # Failure: unknown mode int, nothing sent
    api.log_messages = []
    api._publish_mqtt = mock_publish_ok
    ok = run_async(api.set_operating_mode("SIG001", 99))
    assert ok is False, "set_operating_mode should return False for unknown mode int"
    assert rest_calls == [], "No REST switch for an unknown mode"

    return failed


def _make_api_with_system(system_id="SIG001"):
    """Return a MockSigenergyAPI pre-loaded with one system and its device list."""
    api = MockSigenergyAPI()
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []
    return api


def test_sigenergy_manage_vpp_registration_switch_to_msc(my_predbat):
    """Readonly=True + VPP active → set_operating_mode(MSC) called, returns False."""
    from sigenergy import SIGENERGY_MODE_MSC
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_VPP

    mode_calls = []

    async def mock_set_mode(system_id, mode_int):
        mode_calls.append((system_id, mode_int))
        return True

    api.set_operating_mode = mock_set_mode

    result = run_async(api._manage_vpp_registration(sid, is_readonly=True))
    assert result is False, "Should return False after switching to MSC"
    assert len(mode_calls) == 1, "set_operating_mode called once"
    assert mode_calls[0] == (sid, SIGENERGY_MODE_MSC), "Mode switched to MSC"
    assert any("MSC" in m for m in api.log_messages), "MSC switch logged"

    return failed


def test_sigenergy_manage_vpp_registration_switch_to_vpp(my_predbat):
    """Readonly=False + not VPP → set_operating_mode(VPP) called, returns False (activating async)."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = 0  # MSC — not VPP

    mode_calls = []

    async def mock_set_mode(system_id, mode_int):
        mode_calls.append((system_id, mode_int))
        return True

    api.set_operating_mode = mock_set_mode

    result = run_async(api._manage_vpp_registration(sid, is_readonly=False))
    assert result is False, "Should return False (VPP not yet confirmed, activating async)"
    assert len(mode_calls) == 1, "set_operating_mode called once"
    assert mode_calls[0] == (sid, SIGENERGY_MODE_VPP), "Mode switched to VPP"
    assert any("VPP" in m for m in api.log_messages), "VPP switch logged"

    return failed


def test_sigenergy_onboard_systems_pending_per_item(my_predbat):
    """onboard_systems: real API per-item response result=False codeList=[1116] → returns None and logs warning."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999

    # Real Sigenergy API response: [{'systemId': '...', 'result': False, 'codeList': [1116]}]
    async def mock_request(method, path, json_data=None, params=None, retries=3):
        return [{"systemId": sid, "result": False, "codeList": [SIGENERGY_CODE_SYSTEM_PENDING_REVIEW]}]

    api._request = mock_request

    result = run_async(api.onboard_systems([sid]))
    assert result is None, "Per-item code 1116 should return None (pending)"
    assert any("pending" in m.lower() for m in api.log_messages), "Pending approval warning logged"

    return failed


def test_sigenergy_onboard_systems_other_vpp(my_predbat):
    """onboard_systems: per-item codeList=[1103] (other VPP) → returns False and logs warning."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.access_token = "tok"
    api.token_expires_at = 9_999_999_999

    async def mock_request(method, path, json_data=None, params=None, retries=3):
        return [{"systemId": sid, "result": False, "codeList": [SIGENERGY_CODE_IN_OTHER_VPP]}]

    api._request = mock_request

    result = run_async(api.onboard_systems([sid]))
    assert result is False, "Other-VPP code should return False"
    assert any("another VPP" in m for m in api.log_messages), "Other-VPP warning logged"

    return failed


def test_sigenergy_manage_vpp_registration_ready(my_predbat):
    """Readonly=False + VPP active → no onboard/offboard, returns True."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_VPP

    called = []

    async def mock_onboard(system_ids):
        called.append("onboard")
        return None

    async def mock_offboard(system_ids):
        called.append("offboard")
        return None

    api.onboard_systems = mock_onboard
    api.offboard_systems = mock_offboard

    result = run_async(api._manage_vpp_registration(sid, is_readonly=False))
    assert result is True, "Should return True when already in VPP"
    assert not called, "Neither onboard nor offboard should be called"

    return failed


def test_sigenergy_manage_vpp_registration_readonly_no_vpp(my_predbat):
    """Readonly=True + VPP not active → nothing to do, returns False."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = 0  # not VPP, and readonly — nothing to do

    called = []

    async def mock_onboard(system_ids):
        called.append("onboard")
        return None

    async def mock_offboard(system_ids):
        called.append("offboard")
        return None

    api.onboard_systems = mock_onboard
    api.offboard_systems = mock_offboard

    result = run_async(api._manage_vpp_registration(sid, is_readonly=True))
    assert result is False, "Should return False (readonly, not in VPP)"
    assert not called, "No board operations when readonly and not in VPP"

    return failed


def test_sigenergy_mqtt_period_updates_current_mode(my_predbat):
    """_handle_mqtt_period should update current_mode from operationalMode."""
    failed = False
    api = MockSigenergyAPI()

    # VPP mode (6)
    api._handle_mqtt_period("SYS1", {"storageSOC%": "50.0", "operationalMode": "6.0"})
    assert api.current_mode.get("SYS1") == SIGENERGY_MODE_VPP, "current_mode updated to VPP (6)"

    # Switch to MSC (0)
    api._handle_mqtt_period("SYS1", {"storageSOC%": "50.0", "operationalMode": "0.0"})
    assert api.current_mode.get("SYS1") == 0, "current_mode updated to MSC (0)"

    # Missing operationalMode — current_mode should not change
    api._handle_mqtt_period("SYS1", {"storageSOC%": "50.0"})
    assert api.current_mode.get("SYS1") == 0, "current_mode unchanged when operationalMode absent"

    return failed


def test_sigenergy_apply_controls_skipped_when_not_vpp(my_predbat):
    """Controls should be skipped with a warning when system is not in VPP mode."""
    failed = False
    api = MockSigenergyAPI()
    sid = "SIG001"
    api.systems[sid] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[sid] = []
    api.energy_flow[sid] = {"batterySoc": 60.0}
    api.controls[sid] = {
        "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
        "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 0, "rate": 3000},
        "reserve": 10,
    }
    api.current_mode[sid] = 0  # MSC, not VPP
    api.enable_controls = True

    apply_calls = []

    async def mock_apply_controls(system_id):
        apply_calls.append(system_id)
        return True

    api.apply_controls = mock_apply_controls

    # Simulate the apply-controls block from run() directly
    async def run_controls_block():
        for s in list(api.systems.keys()):
            if api.current_mode.get(s) != SIGENERGY_MODE_VPP:
                api.log("Warn: SigenergyAPI: System {} is not in VPP mode — controls skipped".format(s))
                continue
            await api.apply_controls(s)

    run_async(run_controls_block())

    assert not apply_calls, "apply_controls must not be called when not in VPP mode"
    assert any("VPP" in m and "skipped" in m for m in api.log_messages), "VPP skip warning logged"

    # Now set VPP mode — controls should fire
    api.current_mode[sid] = SIGENERGY_MODE_VPP
    run_async(run_controls_block())
    assert apply_calls == [sid], "apply_controls called once system is in VPP mode"

    return failed


def test_sigenergy_options_time_format(my_predbat):
    """Test SIGENERGY_OPTIONS_TIME entries are HH:MM:SS, not HH:MM."""
    failed = False

    assert len(SIGENERGY_OPTIONS_TIME) == 1440, "1440 entries (one per minute): got {}".format(len(SIGENERGY_OPTIONS_TIME))
    assert SIGENERGY_OPTIONS_TIME[0] == "00:00:00", "First entry is 00:00:00, got {}".format(SIGENERGY_OPTIONS_TIME[0])
    assert SIGENERGY_OPTIONS_TIME[60] == "01:00:00", "60th entry is 01:00:00, got {}".format(SIGENERGY_OPTIONS_TIME[60])
    assert SIGENERGY_OPTIONS_TIME[-1] == "23:59:00", "Last entry is 23:59:00, got {}".format(SIGENERGY_OPTIONS_TIME[-1])
    # Plain HH:MM must not appear — inverter writes HH:MM:SS and validation must match
    assert "01:00" not in SIGENERGY_OPTIONS_TIME, "Plain HH:MM must not be in options"
    assert "01:00:00" in SIGENERGY_OPTIONS_TIME, "HH:MM:SS must be in options"

    return failed


def test_sigenergy_update_control_time_validation(my_predbat):
    """Test _update_control accepts HH:MM:SS times and rejects plain HH:MM."""
    failed = False
    api = MockSigenergyAPI()
    system_id = "SIG001"
    api.systems[system_id] = {"systemName": "Home", "batteryCapacity": 10.0}
    api.devices[system_id] = []
    api.controls[system_id] = {
        "charge": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 100, "rate": 3000},
        "export": {"enable": False, "start_time": "00:00:00", "end_time": "00:00:00", "target_soc": 0, "rate": 3000},
        "reserve": 10,
    }

    slug = api._system_slug(system_id)
    entity_id = "select.predbat_sigenergy_{}_charge_start_time".format(slug)

    # HH:MM:SS (what inverter.adjust_charge_window writes) must be accepted
    run_async(api._update_control(entity_id, "01:00:00", "charge", "start_time", system_id))
    assert api.controls[system_id]["charge"]["start_time"] == "01:00:00", "HH:MM:SS accepted and stored"

    # Plain HH:MM must be rejected — value should remain unchanged
    run_async(api._update_control(entity_id, "02:00", "charge", "start_time", system_id))
    assert api.controls[system_id]["charge"]["start_time"] == "01:00:00", "Plain HH:MM rejected, value unchanged"
    assert any("Invalid time" in m for m in api.log_messages), "Rejection warning logged for HH:MM"

    return failed


def test_sigenergy_offboard_toggle_in_vpp(my_predbat):
    """offboard=True + VPP active waits for observed MSC before offboarding."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_VPP

    modes_set = []

    async def mock_set_mode(system_id, mode_int):
        modes_set.append(mode_int)
        return True

    api.set_operating_mode = mock_set_mode
    api.offboard_systems = AsyncMock(return_value=[])

    result = run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert result is False, "offboard=True should return False"
    assert modes_set == [SIGENERGY_MODE_MSC], "Should leave VPP explicitly rather than assume offboard does it"
    api.offboard_systems.assert_not_awaited()

    # MQTT publish success is not mode confirmation. Only observed telemetry allows the
    # REST offboard to follow, preventing a race between the two transports.
    api.current_mode[sid] = SIGENERGY_MODE_MSC
    result = run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert result is False, "offboard=True should still return False"
    assert modes_set == [SIGENERGY_MODE_MSC], "A confirmed VPP exit should not be repeated"
    api.offboard_systems.assert_awaited_once_with(sid)

    return failed


def test_sigenergy_offboard_toggle_not_in_vpp(my_predbat):
    """offboard=True + not in VPP → return False, no mode switch."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_MSC

    modes_set = []

    async def mock_set_mode(system_id, mode_int):
        modes_set.append(mode_int)
        return True

    api.set_operating_mode = mock_set_mode
    api.offboard_systems = AsyncMock(return_value=[])

    result = run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert result is False, "offboard=True should return False"
    assert not modes_set, "No mode switch needed"
    api.offboard_systems.assert_awaited_once_with(sid)

    return failed


def test_sigenergy_offboard_overrides_axle_control(my_predbat):
    """An explicit offboard exits Axle's NBI mode before removing authorisation."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_NBI
    api.args["axle_control"] = True
    api.args["axle_session"] = "binary_sensor.predbat_axle_event"
    api.dashboard_items["binary_sensor.predbat_axle_event"] = {"state": "on"}
    api.set_operating_mode = AsyncMock(return_value=True)
    api.offboard_systems = AsyncMock(return_value=[])

    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))

    assert api.set_operating_mode.await_count == 2, "MSC is retried while telemetry still reports NBI"
    api.set_operating_mode.assert_awaited_with(sid, SIGENERGY_MODE_MSC)
    api.offboard_systems.assert_not_awaited()

    api.current_mode[sid] = SIGENERGY_MODE_MSC
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    api.offboard_systems.assert_awaited_once_with(sid)

    return failed


def test_sigenergy_offboard_defers_when_the_mode_switch_fails(my_predbat):
    """A failed VPP exit must NOT offboard — that is the lockout this guards against."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.controls[sid] = {"offboard": False}
    api.current_mode[sid] = SIGENERGY_MODE_VPP

    offboarded = []
    mode_attempts = []

    async def mock_set_mode(system_id, mode_int):
        mode_attempts.append(mode_int)
        return False  # broker down / token expired

    async def mock_offboard(system_ids):
        offboarded.append(system_ids)
        return True

    async def mock_publish_controls(system_id=None):
        pass

    api.set_operating_mode = mock_set_mode
    api.offboard_systems = mock_offboard
    api.publish_controls = mock_publish_controls

    run_async(api._update_control("switch.predbat_sigenergy_sig001_offboard", "turn_on", None, "offboard", sid))
    assert not offboarded, "Must not revoke authorisation while the system is still in VPP"

    # Retried by the periodic check. A successful MQTT publish still is not enough.
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert len(mode_attempts) == 2, "A failed VPP exit must be retried, not latched"
    assert not offboarded, "Still no offboard while the exit keeps failing"

    api.set_operating_mode = _make_ok_set_mode(mode_attempts)
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert not offboarded, "MQTT acceptance alone must not allow offboarding"

    api.current_mode[sid] = SIGENERGY_MODE_MSC
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert offboarded, "Offboard proceeds once telemetry confirms the system is out of VPP"

    return failed


def _make_ok_set_mode(recorder):
    """Return a set_operating_mode stub that records and succeeds."""

    async def _ok(system_id, mode_int):
        recorder.append(mode_int)
        return True

    return _ok


def test_sigenergy_offboard_retries_when_the_api_call_fails(my_predbat):
    """A failed offboard is retried rather than reported as done."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_MSC  # already out of VPP

    attempts = []

    async def mock_offboard(system_ids):
        attempts.append(system_ids)
        return None if len(attempts) == 1 else []

    api.offboard_systems = mock_offboard

    done = run_async(api._offboard_system_if_needed(sid))
    assert done is False, "A failed offboard must not be latched as complete"

    done = run_async(api._offboard_system_if_needed(sid))
    assert done is True, "The retry succeeds"
    assert len(attempts) == 2, "Offboard retried exactly once after the failure"

    run_async(api._offboard_system_if_needed(sid))
    assert len(attempts) == 2, "A completed offboard is not repeated"

    return failed


def test_sigenergy_offboard_retries_per_item_failure(my_predbat):
    """A per-system failure payload must not be latched as a successful offboard."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.current_mode[sid] = SIGENERGY_MODE_MSC
    api.offboard_systems = AsyncMock(side_effect=[[{"systemId": sid, "result": False, "codeList": [1200]}], []])

    assert run_async(api._offboard_system_if_needed(sid)) is False
    assert sid not in api._offboard_done, "Per-item failure must leave the completion latch clear"
    assert run_async(api._offboard_system_if_needed(sid)) is True
    assert api.offboard_systems.await_count == 2, "Per-item failure is retried"

    return failed


def test_sigenergy_offboard_unknown_mode_defers(my_predbat):
    """An absent or unrecognised mode is not proof that the owner's app has control."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.offboard_systems = AsyncMock(return_value=[])

    assert run_async(api._offboard_system_if_needed(sid)) is False
    api.offboard_systems.assert_not_awaited()
    assert sid not in api._offboard_vpp_exit_done, "Unknown mode must not latch the VPP exit"

    api.current_mode[sid] = 42
    assert run_async(api._offboard_system_if_needed(sid)) is False
    api.offboard_systems.assert_not_awaited()
    assert sid not in api._offboard_vpp_exit_done, "Unrecognised mode must not latch the VPP exit"

    return failed


def test_sigenergy_offboard_switch_survives_restart(my_predbat):
    """A restart must not re-onboard a system the owner deliberately left.

    The offboard switch is a control entity, so its state is restored on startup like
    every other one — no separate durable latch is needed, and re-onboarding would cost
    the owner a fresh approval email.
    """
    failed = False
    sid = "SIG001"
    api = MockSigenergyAPI()
    api.system_id_filter = {sid}
    api.systems = {}
    slug = api._system_slug(sid)
    api.dashboard_items["switch.predbat_sigenergy_{}_offboard".format(slug)] = {"state": "on"}

    onboarded = []

    async def mock_onboard(system_ids):
        onboarded.append(system_ids)
        return True

    api.onboard_systems = mock_onboard
    # Without a token run() stops at authentication and never reaches the switch check
    api.get_access_token = AsyncMock(return_value="tok")
    # Not authorised: the device list is refused with HTTP 403
    _reject_device_list(api)
    api.fetch_system_list = AsyncMock(return_value=False)

    # The restored cache records the completed offboard
    async def _restore_offboarded():
        api.onboard_status = {sid: "offboarded"}

    api.load_cached_data = _restore_offboarded

    run_async(api.run(seconds=0, first=True))
    assert api._not_onboarded == {sid}, "403 marks it not onboarded, got {}".format(api._not_onboarded)
    api.fetch_system_list.assert_not_awaited()
    assert not onboarded, "A restart must not re-onboard a system whose offboard switch is on"
    assert api.onboard_status.get(sid) == "offboarded", "restored offboarded status is kept, got {}".format(api.onboard_status)
    sensor_key = "sensor.predbat_sigenergy_{}_onboard_status".format(slug)
    assert api.dashboard_items[sensor_key]["state"] == "offboarded", "sensor still reads offboarded, got {}".format(api.dashboard_items[sensor_key]["state"])

    return failed


def test_sigenergy_offboard_toggle_switch_event(my_predbat):
    """Turning on offboard leaves VPP, then waits for telemetry before offboarding."""
    failed = False
    sid = "SIG001"
    api = _make_api_with_system(sid)
    api.controls[sid] = {"offboard": False}
    api.current_mode[sid] = SIGENERGY_MODE_VPP

    offboarded = []
    modes_set = []
    order = []

    async def mock_offboard(system_ids):
        offboarded.append(system_ids)
        order.append("offboard")
        return True

    async def mock_set_mode(system_id, mode_int):
        modes_set.append((system_id, mode_int))
        order.append("mode")
        return True

    async def mock_publish_controls(system_id=None):
        pass

    api.offboard_systems = mock_offboard
    api.set_operating_mode = mock_set_mode
    api.publish_controls = mock_publish_controls

    run_async(api._update_control("switch.predbat_sigenergy_sig001_offboard", "turn_on", None, "offboard", sid))

    assert api.controls[sid]["offboard"] is True, "offboard control should be True after turn_on"
    assert not offboarded, "offboard_systems must wait for telemetry confirmation"
    assert modes_set == [(sid, SIGENERGY_MODE_MSC)], "Should hand control back to the owner's app explicitly"
    assert order == ["mode"], "Only the mode request is sent while telemetry still says VPP"

    api.current_mode[sid] = SIGENERGY_MODE_MSC
    run_async(api._manage_vpp_registration(sid, is_readonly=False, is_offboard=True))
    assert offboarded, "offboard_systems follows once MSC is observed"
    assert order == ["mode", "offboard"], "Must confirm the VPP exit before offboarding"

    # Toggling back off clears the latch so a later offboard exits VPP again.
    api.current_mode[sid] = SIGENERGY_MODE_VPP
    run_async(api._update_control("switch.predbat_sigenergy_sig001_offboard", "turn_off", None, "offboard", sid))
    assert api.controls[sid]["offboard"] is False, "offboard control should be False after turn_off"
    run_async(api._update_control("switch.predbat_sigenergy_sig001_offboard", "turn_on", None, "offboard", sid))
    assert modes_set == [(sid, SIGENERGY_MODE_MSC), (sid, SIGENERGY_MODE_MSC)], "Re-onboard then offboard should exit VPP again"
    assert order == ["mode", "offboard", "mode"], "Second offboard also waits for live confirmation"

    return failed


# ---------------------------------------------------------------------------


def test_sigenergy_onboard_status(my_predbat):
    """onboard_systems records the user-facing onboarding status per result code."""
    failed = False
    api = MockSigenergyAPI()
    assert api.onboard_status == {}, "onboard_status starts empty"

    def _api_error(target, code):
        """A _request stand-in that fails with an API error code, setting it as the real _request does."""
        async def _request(*args, **kwargs):
            target._last_api_code = code
            return None
        return _request

    # Pending approval (1116) → pending_approval, returns None
    api._request = _api_error(api, SIGENERGY_CODE_SYSTEM_PENDING_REVIEW)
    result = run_async(api.onboard_systems(["sys-1"]))
    assert result is None, "pending review returns None"
    assert api.onboard_status["sys-1"] == "pending_approval", "pending_approval status set"

    # Registered to another VPP (1103) → in_other_vpp, returns False
    api2 = MockSigenergyAPI()
    api2._request = _api_error(api2, SIGENERGY_CODE_IN_OTHER_VPP)
    result2 = run_async(api2.onboard_systems("sys-2"))
    assert result2 is False, "in-other-vpp returns False"
    assert api2.onboard_status["sys-2"] == "in_other_vpp", "in_other_vpp status set"

    # A mistyped system ID (top-level 13001, or the documented 1106/1108) → invalid_system_id, returns False (#5691)
    for code in (SIGENERGY_CODE_STATION_INFO_NOT_FOUND_TOP, SIGENERGY_CODE_STATION_NOT_FOUND, SIGENERGY_CODE_STATION_INFO_NOT_FOUND):
        api3 = MockSigenergyAPI()
        api3._request = _api_error(api3, code)
        result3 = run_async(api3.onboard_systems("sys-3"))
        assert result3 is False, "station not found ({}) returns False".format(code)
        assert api3.onboard_status["sys-3"] == "invalid_system_id", "invalid_system_id status set for code {}".format(code)

    # The same code can come per system in data[].codeList rather than at the top level
    api4 = MockSigenergyAPI()

    async def _per_item(*args, **kwargs):
        """A _request stand-in returning a per-system failure, as the real onboard endpoint does."""
        return [{"systemId": "sys-4", "result": False, "codeList": [SIGENERGY_CODE_STATION_NOT_FOUND]}]

    api4._request = _per_item
    result4 = run_async(api4.onboard_systems("sys-4"))
    assert result4 is False, "per-item station not found returns False"
    assert api4.onboard_status["sys-4"] == "invalid_system_id", "invalid_system_id status set for a per-item code"

    return failed


def test_sigenergy_publish_onboard_status_sensors(my_predbat):
    """_publish_onboard_status publishes the correct sensor state for each status value."""
    failed = False

    # active — system in VPP mode
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api.onboard_status = {"SIG001": "active"}
    api.current_mode = {"SIG001": SIGENERGY_MODE_VPP}
    api._publish_onboard_status()
    key = "sensor.predbat_sigenergy_sig001_onboard_status"
    assert api.dashboard_items[key]["state"] == "active", "active state published"
    assert api.dashboard_items[key]["attributes"]["in_vpp"] is True, "in_vpp True for VPP mode"
    assert api.dashboard_items[key]["attributes"]["system_id"] == "SIG001", "system_id in attributes"

    # offboarded — system present but toggled off
    api2 = MockSigenergyAPI()
    api2.system_id_filter = {"SIG002"}
    api2.onboard_status = {"SIG002": "offboarded"}
    api2.current_mode = {"SIG002": SIGENERGY_MODE_MSC}
    api2._publish_onboard_status()
    key2 = "sensor.predbat_sigenergy_sig002_onboard_status"
    assert api2.dashboard_items[key2]["state"] == "offboarded", "offboarded state published"
    assert api2.dashboard_items[key2]["attributes"]["in_vpp"] is False, "in_vpp False for MSC mode"

    # pending_approval — visible system not yet in VPP
    api3 = MockSigenergyAPI()
    api3.system_id_filter = {"SIG003"}
    api3.onboard_status = {"SIG003": "pending_approval"}
    api3.current_mode = {}
    api3._publish_onboard_status()
    key3 = "sensor.predbat_sigenergy_sig003_onboard_status"
    assert api3.dashboard_items[key3]["state"] == "pending_approval", "pending_approval state published"

    # not_onboarded — system in filter but onboard_status not yet set
    api4 = MockSigenergyAPI()
    api4.system_id_filter = {"SIG004"}
    api4.onboard_status = {}
    api4.current_mode = {}
    api4._publish_onboard_status()
    key4 = "sensor.predbat_sigenergy_sig004_onboard_status"
    assert api4.dashboard_items[key4]["state"] == "not_onboarded", "missing status defaults to not_onboarded"

    return failed


def test_sigenergy_run_derives_onboard_status(my_predbat):
    """run() correctly derives and publishes onboard_status for visible systems on each poll cycle."""
    failed = False
    sid = "SIG001"

    def _make_api(mode, offboard_on=False):
        api = MockSigenergyAPI()
        api.systems = {sid: {"deviceList": []}}
        api.current_mode = {sid: mode}
        api.system_id_filter = {sid}
        # Fake a running MQTT task so run() does not try to start one
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        if offboard_on:
            slug = api._system_slug(sid)
            api.dashboard_items["switch.predbat_sigenergy_{}_offboard".format(slug)] = {"state": "on"}
        # Stub async helpers called by run()
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=True)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock()
        api.fetch_history_totals = AsyncMock()
        api.publish_system_entities = AsyncMock()
        api.apply_controls = AsyncMock()
        return api

    # System in VPP mode → active
    api_active = _make_api(SIGENERGY_MODE_VPP)
    ok = run_async(api_active.run(seconds=300, first=False))
    assert ok is True, "run() returns True on success"
    assert api_active.onboard_status[sid] == "active", "active derived from VPP mode"
    sensor_key = "sensor.predbat_sigenergy_sig001_onboard_status"
    assert api_active.dashboard_items[sensor_key]["state"] == "active", "active sensor published"
    assert api_active.dashboard_items[sensor_key]["attributes"]["in_vpp"] is True

    # System in MSC mode, not offboarded → pending_approval
    api_pending = _make_api(SIGENERGY_MODE_MSC)
    run_async(api_pending.run(seconds=300, first=False))
    assert api_pending.onboard_status[sid] == "pending_approval", "pending_approval derived from MSC mode"
    assert api_pending.dashboard_items[sensor_key]["state"] == "pending_approval"

    # Offboard COMPLETED → offboarded regardless of mode.
    api_offboard = _make_api(SIGENERGY_MODE_VPP, offboard_on=True)
    api_offboard._offboard_done.add(sid)
    run_async(api_offboard.run(seconds=300, first=False))
    assert api_offboard.onboard_status[sid] == "offboarded", "offboarded once the offboard has landed"
    assert api_offboard.dashboard_items[sensor_key]["state"] == "offboarded"

    # Toggle on but the offboard has NOT landed yet (mode switch or API call still
    # failing): the status must not claim offboarded, or support reads a lie while
    # the system is still live on the platform.
    api_inflight = _make_api(SIGENERGY_MODE_MSC, offboard_on=True)
    run_async(api_inflight.run(seconds=300, first=False))
    assert api_inflight.onboard_status[sid] == "active", "pending offboard stays active rather than falsely requesting onboarding approval"

    return failed


def test_sigenergy_run_pending_publishes_before_early_exit(my_predbat):
    """When onboard_systems returns None (pending approval), sensor is published before run() returns False."""
    failed = False
    sid = "SIG001"

    api = MockSigenergyAPI()
    api.system_id_filter = {sid}
    api.get_access_token = AsyncMock(return_value="tok")
    _reject_device_list(api)  # HTTP 403 - not authorised yet
    api.onboard_systems = AsyncMock(return_value=None)

    result = run_async(api.run(seconds=0, first=True))

    assert result is False, "run() returns False when onboarding is pending"
    sensor_key = "sensor.predbat_sigenergy_sig001_onboard_status"
    assert sensor_key in api.dashboard_items, "sensor published before early return"
    # Status was set to not_onboarded by the setdefault call in run() before onboard_systems
    assert api.dashboard_items[sensor_key]["state"] in ("not_onboarded", "pending_approval"), "sensor has a known status value"

    return failed


def _make_contended_api(sid, mode, axle_control=False, axle_event="off"):
    """Build a MockSigenergyAPI whose system sits in the given operating mode.

    Args:
        sid: System ID to register.
        mode: Operating mode integer to report as the system's current mode.
        axle_control: Value of the axle_control option.
        axle_event: State of the Axle event binary sensor ("on" or "off").

    Returns:
        A MockSigenergyAPI with run()'s async helpers stubbed out.
    """
    api = MockSigenergyAPI()
    api.systems = {sid: {"deviceList": []}}
    api.current_mode = {sid: mode}
    api.system_id_filter = {sid}
    api.args["axle_control"] = axle_control
    api.args["axle_session"] = "binary_sensor.predbat_axle_event"
    api.dashboard_items["binary_sensor.predbat_axle_event"] = {"state": axle_event}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api.set_operating_mode = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock()
    api.fetch_history_totals = AsyncMock()
    api.publish_system_entities = AsyncMock()
    api.apply_controls = AsyncMock()
    return api


def test_sigenergy_reclaims_vpp_from_third_party_controller(my_predbat):
    """Without axle_control, a system taken into NBI is reclaimed into VPP, and says so."""
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI)
    run_async(api._manage_vpp_registration(sid, is_readonly=False))

    api.set_operating_mode.assert_awaited_once_with(sid, SIGENERGY_MODE_VPP)
    assert api.last_contended_by[sid] == "Northbound Integration", "records which controller displaced Predbat"

    reclaim_logs = [m for m in api.log_messages if "reclaiming VPP mode" in m]
    assert len(reclaim_logs) == 1, "reclaim is logged once, got {}".format(api.log_messages)
    assert "Northbound Integration" in reclaim_logs[0], "log names the displacing controller"
    assert "onboard" not in reclaim_logs[0].lower(), "reclaim log must not blame onboarding"

    return failed


def test_sigenergy_contention_does_not_report_pending_approval(my_predbat):
    """Contention must not surface as pending_approval — that shows a false 'approve in app' banner."""
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI)
    api._manage_vpp_registration = AsyncMock(return_value=False)
    run_async(api.run(seconds=300, first=False))
    assert api.onboard_status[sid] == "active", "contended system stays active, not pending_approval"

    api_msc = _make_contended_api(sid, SIGENERGY_MODE_MSC)
    api_msc._manage_vpp_registration = AsyncMock(return_value=False)
    run_async(api_msc.run(seconds=300, first=False))
    assert api_msc.onboard_status[sid] == "pending_approval", "MSC still means pending approval"

    return failed


def test_sigenergy_contention_marker_published_before_recovery(my_predbat):
    """A contention episode shorter than a poll interval must still reach the sensor.

    Regression test: the marker used to be cleared on recovery while the sensor only
    published every 5 minutes, so brief contention was never visible to support.
    """
    failed = False
    sid = "SIG001"
    sensor_key = "sensor.predbat_sigenergy_sig001_onboard_status"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI)
    # Minute tick during contention — the real _manage_vpp_registration records the marker.
    run_async(api.run(seconds=60, first=False))
    assert api.dashboard_items[sensor_key]["attributes"]["last_contended_by"] == "Northbound Integration", "contention published on the minute tick"

    # Mode recovers. The marker must survive so the episode remains visible.
    api.current_mode[sid] = SIGENERGY_MODE_VPP
    run_async(api.run(seconds=120, first=False))
    assert api.dashboard_items[sensor_key]["attributes"]["in_vpp"] is True, "in_vpp reports the live state"
    assert api.dashboard_items[sensor_key]["attributes"]["last_contended_by"] == "Northbound Integration", "marker is not cleared on recovery"

    return failed


def test_sigenergy_reclaim_runs_on_the_minute(my_predbat):
    """The reclaim check runs every minute, so a displaced system is not left for a full poll."""
    failed = False
    sid = "SIG001"

    assert SIGENERGY_VPP_RECLAIM_INTERVAL == 60, "reclaim cadence is one minute"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI)
    api._manage_vpp_registration = AsyncMock(return_value=False)
    run_async(api.run(seconds=60, first=False))
    api._manage_vpp_registration.assert_awaited_once()

    return failed


def test_sigenergy_controls_skipped_message_distinguishes_contention(my_predbat):
    """Skipping controls because another controller holds the system must not blame onboarding."""
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI)
    api._manage_vpp_registration = AsyncMock(return_value=False)
    run_async(api.run(seconds=60, first=False))

    skip_logs = [m for m in api.log_messages if "controls skipped" in m]
    assert skip_logs, "controls-skipped message is logged"
    assert any("held by another controller" in m for m in skip_logs), "message names contention, got {}".format(skip_logs)
    assert not any("onboard is approved" in m for m in skip_logs), "must not tell the user to approve onboarding"
    api.apply_controls.assert_not_awaited()

    return failed


def test_sigenergy_axle_control_off_reclaims_as_before(my_predbat):
    """With axle_control unset, an active Axle event does not change behaviour."""
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI, axle_control=False, axle_event="on")
    assert api._axle_has_control() is False, "axle_control off means Predbat keeps ownership"
    run_async(api._manage_vpp_registration(sid, is_readonly=False))
    api.set_operating_mode.assert_awaited_once_with(sid, SIGENERGY_MODE_VPP)

    return failed


def test_sigenergy_axle_event_leaves_mode_alone(my_predbat):
    """With axle_control on, Predbat must not touch the mode in either direction."""
    failed = False
    sid = "SIG001"

    # Axle has already taken the system into NBI — leave it there.
    api_nbi = _make_contended_api(sid, SIGENERGY_MODE_NBI, axle_control=True, axle_event="on")
    result = run_async(api_nbi._manage_vpp_registration(sid, is_readonly=False))
    assert result is False, "controls do not proceed while Axle owns the inverter"
    api_nbi.set_operating_mode.assert_not_awaited()
    assert any("standing down" in m for m in api_nbi.log_messages), "stand-down is logged, got {}".format(api_nbi.log_messages)

    # Event started but Axle has not switched yet — do NOT drop to MSC, which would hand
    # control to the owner's app rather than to Axle.
    api_vpp = _make_contended_api(sid, SIGENERGY_MODE_VPP, axle_control=True, axle_event="on")
    run_async(api_vpp._manage_vpp_registration(sid, is_readonly=False))
    api_vpp.set_operating_mode.assert_not_awaited()

    return failed


def test_sigenergy_axle_event_skips_controls(my_predbat):
    """Predbat must not issue battery commands while Axle is dispatching."""
    failed = False
    sid = "SIG001"

    # automatic on, so the controls are bound and only the Axle event can be what skips them
    api = _make_contended_api(sid, SIGENERGY_MODE_VPP, axle_control=True, axle_event="on")
    api.automatic = True
    api._manage_vpp_registration = AsyncMock(return_value=False)
    run_async(api.run(seconds=60, first=False))
    api.apply_controls.assert_not_awaited()

    api_off = _make_contended_api(sid, SIGENERGY_MODE_VPP, axle_control=True, axle_event="off")
    api_off.automatic = True
    api_off._manage_vpp_registration = AsyncMock(return_value=True)
    run_async(api_off.run(seconds=60, first=False))
    api_off.apply_controls.assert_awaited_once_with(sid)

    return failed


def test_sigenergy_axle_event_end_resumes_control(my_predbat):
    """When the event ends Predbat reclaims VPP and says it has resumed."""
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI, axle_control=True, axle_event="on")
    run_async(api._manage_vpp_registration(sid, is_readonly=False))
    api.set_operating_mode.assert_not_awaited()

    # Event ends — the live sensor flips, no prediction cycle required.
    api.dashboard_items["binary_sensor.predbat_axle_event"] = {"state": "off"}
    run_async(api._manage_vpp_registration(sid, is_readonly=False))
    api.set_operating_mode.assert_awaited_once_with(sid, SIGENERGY_MODE_VPP)
    assert any("resuming control" in m for m in api.log_messages), "resume is logged, got {}".format(api.log_messages)

    return failed


def test_sigenergy_axle_standoff_survives_restart(my_predbat):
    """A restart mid-event must not reclaim VPP.

    Regression test: reading the cached set_read_only_axle flag failed here, because
    reset() leaves it False and the component starts before the first update_pred().
    Evaluating axle_control and the event sensor live is what makes first=True safe.
    """
    failed = False
    sid = "SIG001"

    api = _make_contended_api(sid, SIGENERGY_MODE_NBI, axle_control=True, axle_event="on")
    # Simulate the parent having the stale post-reset value the prediction loop has not
    # yet refreshed — the component must not depend on it.
    api.base = MagicMock()
    api.base.set_read_only_axle = False

    assert api._axle_has_control() is True, "live evaluation sees the event despite the stale flag"
    run_async(api._manage_vpp_registration(sid, is_readonly=False))
    api.set_operating_mode.assert_not_awaited()

    return failed

# ---------------------------------------------------------------------------
# MQTT command probe (--command-test)
# ---------------------------------------------------------------------------


def _reason(packet_type, identifier):
    """Build a real paho-mqtt ReasonCode, as aiomqtt hands back from SUBACK/PUBACK."""
    from paho.mqtt.reasoncodes import ReasonCode
    return ReasonCode(packet_type, identifier=identifier)


class FakeProbeClient:
    """Fake aiomqtt.Client for mqtt_command_probe: fires paho's on_publish hook and yields queued messages.

    Args:
        protocol: The ProtocolVersion the probe asked for.
        refuse_connect: When True, entering the context raises MqttError (broker rejected the connection).
        suback: Reason code identifier returned for every subscribe.
        puback: Callable(topic) -> reason code identifier delivered via on_publish, or None to send no ack callback.
        messages: Payload list yielded by client.messages; when None the iterator blocks until cancelled.
    """

    instances = []

    def __init__(self, protocol, refuse_connect=False, suback=1, puback=None, messages=None, paho=True):
        """Record construction so tests can assert on protocol fallback; paho=False hides the paho client."""
        self.protocol = protocol
        self.refuse_connect = refuse_connect
        self.suback = suback
        self.puback = puback or (lambda topic: 0)
        self._messages = messages
        self.subscribed = []
        self.published = []
        self._client = MagicMock() if paho else None
        if paho:
            self._client.on_publish = MagicMock()
        FakeProbeClient.instances.append(self)

    async def __aenter__(self):
        """Connect, or refuse to."""
        if self.refuse_connect:
            import aiomqtt
            raise aiomqtt.MqttError("[code:132] Unsupported protocol version")
        return self

    async def __aexit__(self, *args):
        """Disconnect."""
        return False

    async def subscribe(self, topic, *args, **kwargs):
        """Record the subscription and return its SUBACK reason codes."""
        from paho.mqtt.packettypes import PacketTypes
        self.subscribed.append(topic)
        return [_reason(PacketTypes.SUBACK, self.suback)]

    async def publish(self, topic, payload=None, qos=0, **kwargs):
        """Record the publish and deliver its PUBACK through paho's on_publish, as the network loop would."""
        from paho.mqtt.packettypes import PacketTypes
        self.published.append((topic, payload, qos))
        code = self.puback(topic)
        if code is not None and self._client is not None:
            self._client.on_publish(None, None, len(self.published), _reason(PacketTypes.PUBACK, code), None)

    @property
    def messages(self):
        """Async iterator over the queued messages, or one that never yields."""
        queued = self._messages

        class _Iter:
            def __init__(self):
                self._items = iter(queued or [])

            def __aiter__(self):
                return self

            async def __anext__(self):
                if queued is None:
                    await asyncio.Event().wait()
                try:
                    topic, payload = next(self._items)
                except StopIteration:
                    raise StopAsyncIteration
                msg = MagicMock()
                msg.topic = topic
                msg.payload = payload
                return msg

        return _Iter()


def _run_probe(api, system_ids, factory, **kwargs):
    """Run mqtt_command_probe with aiomqtt.Client replaced by factory(protocol=...)."""
    FakeProbeClient.instances = []

    def _client(*args, **client_kwargs):
        return factory(client_kwargs["protocol"])

    with _api_mqtt_factory(api, _client):
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            return run_async(api.mqtt_command_probe(system_ids, **kwargs))


def _probe_api():
    """A MockSigenergyAPI with a valid token, ready to probe."""
    api = MockSigenergyAPI()
    api.access_token = "probe_token"
    api.token_expires_at = 9_999_999_999
    return api


def test_sigenergy_mqtt_ack_result(my_predbat):
    """_mqtt_ack_result treats reason codes >= 0x80 as refusals and a missing code as acknowledged."""
    from paho.mqtt.packettypes import PacketTypes
    from sigenergy import _mqtt_ack_result
    failed = False

    ok, text = _mqtt_ack_result(None)
    assert ok is True and "no reason code" in text, "missing code (MQTT 3.1.1 PUBACK) is an acknowledgement, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result(_reason(PacketTypes.PUBACK, 0))
    assert ok is True and text == "Success (0x00)", "PUBACK success, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result(_reason(PacketTypes.PUBACK, 0x87))
    assert ok is False and text == "Not authorized (0x87)", "PUBACK not authorised is a refusal, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result(_reason(PacketTypes.SUBACK, 1))
    assert ok is True and "Granted QoS 1" in text, "SUBACK granted, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result(_reason(PacketTypes.SUBACK, 0x80))
    assert ok is False, "MQTT 3.1.1 SUBACK failure (0x80) is a refusal, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result(0x80)
    assert ok is False and "0x80" in text, "a raw integer code is interpreted too, got {} {}".format(ok, text)
    ok, text = _mqtt_ack_result("garbage")
    assert ok is False, "an unreadable code is not treated as success, got {} {}".format(ok, text)
    return failed


def test_sigenergy_mqtt_command_probe_success(my_predbat):
    """The probe subscribes, requests push data, sends one command per system and records acks and messages."""
    import json
    from sigenergy import command_probe_verdict
    failed = False
    api = _probe_api()
    messages = [("openapi/period/test_app_key/SIG001", b'[{"systemId": "SIG001", "value": {}}]')]

    clock = VirtualClock(wall=1_700_000_123.0)
    with _api_clock(api, clock):
        report = _run_probe(api, ["SIG001", "SIG002"], lambda protocol: FakeProbeClient(protocol, messages=messages), active_mode="idle", duration_minutes=3, charging_power_kw=0.0, listen_seconds=5)

    assert report["connected"] is True and report["error"] is None, "connected cleanly, got {}".format(report)
    assert report["protocol"] == "V5", "MQTT 5 is tried first, got {}".format(report["protocol"])
    assert len(FakeProbeClient.instances) == 1, "no fallback needed"
    client = FakeProbeClient.instances[0]

    assert len(client.subscribed) == 6, "change/period/alarm for each of two systems, got {}".format(client.subscribed)
    assert all(sub["ok"] for sub in report["subscribe"]), "all subscriptions granted"
    assert not any("test_app_key" in sub["topic"] for sub in report["subscribe"]), "app_key masked in report topics: {}".format(report["subscribe"])

    topics = [t for t, _, _ in client.published]
    assert topics[:3] == ["openapi/subscription/period", "openapi/subscription/change", "openapi/subscription/alarm"], "push-data requests first, got {}".format(topics)
    assert topics[3:] == ["openapi/instruction/command", "openapi/instruction/command"], "one command per system, got {}".format(topics)
    assert all(qos == 1 for _, _, qos in client.published), "every publish is QoS 1 so the broker must acknowledge it"
    cmd = json.loads(client.published[3][1])
    assert cmd["accessToken"] == "probe_token", "command carries the token"
    assert cmd["commands"][0]["systemId"] == "SIG001" and cmd["commands"][0]["activeMode"] == "idle", "command for the first system, got {}".format(cmd)
    assert cmd["commands"][0]["duration"] == 3 and cmd["commands"][0]["chargingPower"] == 0.0, "duration and power passed through, got {}".format(cmd)
    assert cmd["commands"][0]["startTime"] == 1_700_000_123, "startTime is the component's wall-clock time in epoch seconds, got {}".format(cmd)
    assert json.loads(client.published[4][1])["commands"][0]["systemId"] == "SIG002", "second command for the second system"

    assert len(report["publish"]) == 5 and all(pub["ok"] for pub in report["publish"]), "all publishes acknowledged, got {}".format(report["publish"])
    assert report["publish"][3]["reason"] == "Success (0x00)", "PUBACK reason code captured from paho, got {}".format(report["publish"][3])
    assert client._client.on_publish is not None, "on_publish hook installed"

    assert len(report["messages"]) == 1 and "<redacted>" in report["messages"][0]["topic"], "message recorded with app_key masked, got {}".format(report["messages"])
    assert not any("probe_token" in m for m in api.log_messages), "token never logged"

    ok, lines = command_probe_verdict(report)
    assert ok is True, "verdict passes, got {}".format(lines)
    assert any("accepted 2 command(s)" in line for line in lines), "MQTT 5 acceptance reported, got {}".format(lines)
    return failed


def test_sigenergy_mqtt_command_probe_refused_command(my_predbat):
    """A command refused by the broker (MQTT 5 PUBACK 0x87) fails the verdict even though data still flows."""
    from sigenergy import command_probe_verdict
    failed = False
    api = _probe_api()

    def _factory(protocol):
        return FakeProbeClient(protocol, puback=lambda topic: 0x87 if topic == "openapi/instruction/command" else 0, messages=[("openapi/period/test_app_key/SIG001", b"{}")])

    report = _run_probe(api, ["SIG001"], _factory, listen_seconds=5)
    command = [pub for pub in report["publish"] if pub["topic"] == "openapi/instruction/command"]
    assert len(command) == 1 and command[0]["ok"] is False, "command refusal recorded, got {}".format(report["publish"])
    assert "Not authorized" in command[0]["reason"], "reason given, got {}".format(command[0])

    ok, lines = command_probe_verdict(report)
    assert ok is False, "verdict fails on a refused command"
    assert any("refused publish to openapi/instruction/command" in line and "Not authorized" in line for line in lines), "refusal explained, got {}".format(lines)
    assert any("REFUSED" in m for m in api.log_messages), "refusal logged, got {}".format(api.log_messages)
    return failed


def test_sigenergy_mqtt_command_probe_no_subscribers(my_predbat):
    """MQTT 5 PUBACK 0x10 (no matching subscribers) is accepted but flagged, since Sigenergy's backend should be listening."""
    from sigenergy import command_probe_verdict
    failed = False
    api = _probe_api()

    def _factory(protocol):
        return FakeProbeClient(protocol, puback=lambda topic: 0x10, messages=[("openapi/period/test_app_key/SIG001", b"{}")])

    report = _run_probe(api, ["SIG001"], _factory, listen_seconds=5)
    assert all(pub["ok"] and pub["no_subscribers"] for pub in report["publish"]), "0x10 recorded as accepted with no subscribers, got {}".format(report["publish"])
    assert "No matching subscribers (0x10)" in report["publish"][-1]["reason"], "reason given, got {}".format(report["publish"][-1])

    ok, lines = command_probe_verdict(report)
    warning = [line for line in lines if "no subscribers (0x10)" in line]
    assert len(warning) == 1, "one 0x10 warning line, got {}".format(lines)
    assert "openapi/instruction/command" in warning[0] and "openapi/subscription/period" in warning[0], "names the unheard topics, got {}".format(warning)
    assert ok is True, "a warning, not a failure, while data still flows, got {}".format(lines)

    # A normal success code does not trigger the warning
    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, messages=[("t/test_app_key/SIG001", b"{}")]), listen_seconds=5)
    assert not any(pub["no_subscribers"] for pub in report["publish"]), "0x00 is not flagged"
    assert not any("0x10" in line for line in command_probe_verdict(report)[1]), "no warning on 0x00"
    return failed


def test_sigenergy_mqtt_command_probe_v311_fallback(my_predbat):
    """A broker that rejects MQTT 5 is retried on 3.1.1; refused subscriptions and silence fail the verdict."""
    from sigenergy import command_probe_verdict
    failed = False
    api = _probe_api()

    def _factory(protocol):
        return FakeProbeClient(protocol, refuse_connect=(protocol.name == "V5"), suback=0x80, messages=[])

    report = _run_probe(api, ["SIG001"], _factory, listen_seconds=5)
    assert [c.protocol.name for c in FakeProbeClient.instances] == ["V5", "V311"], "V5 then V311, got {}".format([c.protocol for c in FakeProbeClient.instances])
    assert report["protocol"] == "V311" and report["connected"] is True, "connected on 3.1.1, got {}".format(report)
    assert report["error"] is None, "the V5 rejection does not linger as an error once 3.1.1 connects, got {}".format(report["error"])
    assert len(report["subscribe"]) == 3 and not any(sub["ok"] for sub in report["subscribe"]), "SUBACK 0x80 recorded as refused, got {}".format(report["subscribe"])

    ok, lines = command_probe_verdict(report)
    assert ok is False, "verdict fails"
    assert any("refused subscription" in line for line in lines), "subscription refusal explained, got {}".format(lines)
    assert any("MQTT 3.1.1 cannot report a refused publish" in line for line in lines), "3.1.1 caveat on the command ack, got {}".format(lines)
    assert any("No messages received" in line for line in lines), "silence reported, got {}".format(lines)
    return failed


def test_sigenergy_mqtt_command_probe_connect_refused(my_predbat):
    """When every protocol is refused the report carries the broker error and no publish is attempted."""
    from sigenergy import command_probe_verdict
    failed = False
    api = _probe_api()

    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, refuse_connect=True), listen_seconds=5)
    assert report["connected"] is False, "never connected"
    assert "Unsupported protocol version" in report["error"], "broker error kept, got {}".format(report["error"])
    assert report["publish"] == [] and report["subscribe"] == [], "nothing sent"

    ok, lines = command_probe_verdict(report)
    assert ok is False and lines[0].startswith("x Could not connect"), "connect failure explained, got {}".format(lines)
    return failed


def test_sigenergy_mqtt_command_probe_listen_timeout(my_predbat):
    """A broker that pushes nothing ends the listen window on the timeout rather than hanging."""
    failed = False
    api = _probe_api()

    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, messages=None), listen_seconds=0.05)
    assert report["connected"] is True and report["messages"] == [], "listen window closed with no messages, got {}".format(report)
    assert len(report["publish"]) == 4, "push-data requests and the command were still published, got {}".format(report["publish"])
    return failed


def test_sigenergy_mqtt_command_probe_no_token(my_predbat):
    """Without an access token the probe stops before touching the broker."""
    failed = False
    api = MockSigenergyAPI()

    async def _no_token():
        return None

    api.get_access_token = _no_token
    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol))
    assert report["connected"] is False and "no access token" in report["error"], "token failure reported, got {}".format(report)
    assert FakeProbeClient.instances == [], "no MQTT connection attempted"
    return failed


def test_sigenergy_command_probe_verdict_no_command(my_predbat):
    """A connected report with no command publish fails rather than passing on data alone."""
    from sigenergy import command_probe_verdict
    failed = False
    report = {"connected": True, "protocol": "V5", "error": None, "subscribe": [], "publish": [], "messages": [{"topic": "t", "payload": "{}"}], "listen_seconds": 5}
    ok, lines = command_probe_verdict(report)
    assert ok is False and any("No command was published" in line for line in lines), "missing command explained, got {}".format(lines)

    report["error"] = "[code:7] The connection was lost."
    report["publish"] = [{"topic": "openapi/instruction/command", "ok": True, "reason": "Success (0x00)"}]
    ok, lines = command_probe_verdict(report)
    assert ok is False and any("Connection dropped" in line for line in lines), "mid-test drop fails the verdict, got {}".format(lines)
    return failed


# ---------------------------------------------------------------------------
# Discovery from the device list (avoids the globally throttled system list)
# ---------------------------------------------------------------------------


def _reject_device_list(api):
    """Make fetch_device_list fail the way an unauthorised system does: HTTP 403 (verified live)."""
    calls = []

    async def _rejected(system_id):
        calls.append(system_id)
        api._last_http_status = 403
        return False

    api.fetch_device_list = _rejected
    return calls


def _device_list_error(api, code):
    """Make fetch_device_list fail with an API error code (None: the request itself failed)."""
    calls = []

    async def _failed(system_id):
        calls.append(system_id)
        api._last_http_status = None
        api._last_api_code = code
        return False

    api.fetch_device_list = _failed
    return calls


def _device_list_ok(api, devices=None):
    """Make fetch_device_list succeed, storing the given inventory."""
    calls = []

    async def _ok(system_id):
        calls.append(system_id)
        api.devices[system_id] = devices if devices is not None else [{"deviceType": "Inverter", "serialNumber": "INV1", "status": "Normal"}]
        return True

    api.fetch_device_list = _ok
    return calls


def _make_discovery_api(sid="SIG001"):
    """MockSigenergyAPI configured for one system and stubbed past discovery."""
    api = MockSigenergyAPI()
    api.system_id_filter = {sid}
    api.get_access_token = AsyncMock(return_value="tok")
    api.fetch_current_mode = AsyncMock(return_value=True)
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_controls = AsyncMock()
    api.publish_controls = AsyncMock()
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.publish_system_entities = AsyncMock()
    api.apply_controls = AsyncMock()
    api.onboard_systems = AsyncMock(return_value=True)
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    return api


def test_sigenergy_discover_systems_from_device_list(my_predbat):
    """A configured system is confirmed from its device list; the system list is never read."""
    failed = False
    api = _make_discovery_api()
    calls = _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)

    found = run_async(api.discover_systems())
    assert found is True and "SIG001" in api.systems, "system confirmed, got {}".format(api.systems)
    assert calls == ["SIG001"], "one device-list read, got {}".format(calls)
    api.fetch_system_list.assert_not_awaited()
    assert api._unconfirmed_systems == set(), "nothing left unconfirmed"

    # A retried discovery does not spend the system's five-minute device-list allowance again
    run_async(api.discover_systems())
    assert calls == ["SIG001"], "already-confirmed system skipped on retry, got {}".format(calls)

    # No system_id configured: only the system list can enumerate systems
    api = _make_discovery_api()
    api.system_id_filter = set()
    calls = _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    run_async(api.discover_systems())
    api.fetch_system_list.assert_awaited_once()
    assert calls == [], "device list not used for discovery without a system_id"
    return failed


def test_sigenergy_discover_systems_throttled_does_not_onboard(my_predbat):
    """Anything but a 403 - throttle, failed request, other API error - leaves the system unconfirmed: retry, never onboard."""
    failed = False
    for code in (1201, None, 1001, 1502):
        api = _make_discovery_api()
        _device_list_error(api, code)
        api.fetch_system_list = AsyncMock(return_value=True)

        result = run_async(api.run(seconds=0, first=True))
        assert result is False, "first run fails so discovery retries on the startup backoff (code {})".format(code)
        assert api._unconfirmed_systems == {"SIG001"}, "system unconfirmed (code {}), got {}".format(code, api._unconfirmed_systems)
        assert api._not_onboarded == set(), "not treated as unauthorised (code {})".format(code)
        api.fetch_system_list.assert_not_awaited()
        api.onboard_systems.assert_not_awaited()
        assert any("Could not confirm system" in m for m in api.log_messages), "retry logged (code {})".format(code)
    return failed


def test_sigenergy_discover_systems_403_onboards_directly(my_predbat):
    """A 403 device list goes straight to onboard_systems(), whose result decides; the system list is never read."""
    failed = False

    # Onboarded, and its device list is readable straight after: confirmed in the same run
    api = _make_discovery_api()
    responses = [False, True]
    reads = []

    async def _device_list(system_id):
        reads.append(system_id)
        ok = responses.pop(0)
        if ok:
            api.devices[system_id] = [{"deviceType": "Inverter", "serialNumber": "INV1", "status": "Normal"}]
        else:
            api._last_http_status = 403
        return ok

    api.fetch_device_list = _device_list
    api.fetch_system_list = AsyncMock(return_value=True)
    result = run_async(api.run(seconds=0, first=True))
    api.onboard_systems.assert_awaited_once_with(["SIG001"])
    api.fetch_system_list.assert_not_awaited()
    assert reads == ["SIG001", "SIG001"], "device list re-read after onboarding, got {}".format(reads)
    assert result is True and "SIG001" in api.systems, "confirmed after onboarding, got {} {}".format(result, api.systems)

    # Onboarded, but the device list is not readable yet: retry discovery
    api = _make_discovery_api()
    _reject_device_list(api)
    result = run_async(api.run(seconds=0, first=True))
    api.onboard_systems.assert_awaited_once_with(["SIG001"])
    assert result is False and "SIG001" not in api.systems, "retries discovery, got {} {}".format(result, api.systems)
    assert any("device list not readable yet" in m for m in api.log_messages), "logged"

    # Refused (e.g. 1103, registered to another VPP) or pending approval: stop and retry
    for outcome in (False, None):
        api = _make_discovery_api()
        calls = _reject_device_list(api)
        api.onboard_systems = AsyncMock(return_value=outcome)
        result = run_async(api.run(seconds=0, first=True))
        assert result is False, "run fails while onboarding is {}".format(outcome)
        assert calls == ["SIG001"], "no device-list re-read when onboarding did not succeed, got {}".format(calls)
    return failed


def test_sigenergy_onboard_403_replaces_stale_cached_status(my_predbat):
    """A 403 device list overrides an "active" onboard_status restored from the cache.

    After an offboard (e.g. the owner pressed Disconnect and reconnected) the restored cache
    still says "active", but the device list now refuses with 403. An accepted onboard then
    raises a fresh approval request in the mySigen app, so the sensor must say
    "pending_approval" - leaving "active" hides the approval prompt from the user.
    """
    failed = False
    sensor_key = "sensor.predbat_sigenergy_sig001_onboard_status"

    # Onboard accepted, device list still refused: the request is awaiting the owner
    api = _make_discovery_api()
    _reject_device_list(api)

    async def _restore_stale_cache():
        api.onboard_status = {"SIG001": "active"}

    api.load_cached_data = _restore_stale_cache
    result = run_async(api.run(seconds=0, first=True))
    assert result is False, "run retries discovery"
    assert api.onboard_status.get("SIG001") == "pending_approval", "accepted onboard awaits approval, got {}".format(api.onboard_status)
    assert api.dashboard_items[sensor_key]["state"] == "pending_approval", "sensor shows pending_approval, got {}".format(api.dashboard_items[sensor_key]["state"])

    # Onboard refused with an unmapped failure: no longer authorised, so not "active"
    api = _make_discovery_api()
    _reject_device_list(api)
    api.load_cached_data = _restore_stale_cache
    api.onboard_systems = AsyncMock(return_value=False)
    result = run_async(api.run(seconds=0, first=True))
    assert result is False, "run fails while onboarding is refused"
    assert api.onboard_status.get("SIG001") == "not_onboarded", "stale active replaced, got {}".format(api.onboard_status)
    return failed


def test_sigenergy_onboard_403_corrected_when_another_system_unconfirmed(my_predbat):
    """A 403 system's stale "active" is replaced even when another system's lookup is throttled.

    run() returns early while any system is unconfirmed, before the onboarding loop, so the
    correction must not depend on reaching that loop.
    """
    failed = False
    api = _make_discovery_api()
    api.system_id_filter = {"SIG001", "SIG002"}

    async def _device_list(system_id):
        if system_id == "SIG001":
            api._last_http_status = 403
        else:
            api._last_http_status = None
            api._last_api_code = 1201
        return False

    api.fetch_device_list = _device_list

    async def _restore_stale_cache():
        api.onboard_status = {"SIG001": "active", "SIG002": "active"}

    api.load_cached_data = _restore_stale_cache
    result = run_async(api.run(seconds=0, first=True))
    assert result is False, "run retries discovery"
    api.onboard_systems.assert_not_awaited()
    assert api.onboard_status.get("SIG001") == "not_onboarded", "403 system corrected, got {}".format(api.onboard_status)
    assert api.onboard_status.get("SIG002") == "active", "unconfirmed system keeps its restored status, got {}".format(api.onboard_status)
    assert api.dashboard_items["sensor.predbat_sigenergy_sig001_onboard_status"]["state"] == "not_onboarded", "sensor corrected"
    return failed


def test_sigenergy_onboard_pending_approval_survives_retry(my_predbat):
    """pending_approval is persisted, so a throttled startup retry does not restore the stale "active"."""
    failed = False

    class CopyingStorage(FakeStorage):
        """Stores a copy, as the real JSON-backed storage does, so in-memory changes are not persisted by aliasing."""

        async def save(self, module, filename, data, format="yaml", expiry=None):
            """Store a copy of data."""
            return await super().save(module, filename, json.loads(json.dumps(data)), format=format, expiry=expiry)

        async def load(self, module, filename):
            """Return a copy of the stored data."""
            data = await super().load(module, filename)
            return json.loads(json.dumps(data)) if data is not None else None

    storage = CopyingStorage()

    # Before the restart the system was authorised and its status cached
    api = _make_discovery_api()
    api._mock_storage = storage
    run_async(api._save_cache("onboard_status", {"SIG001": "active"}))

    # First attempt: 403, onboard accepted, device list still refused
    _reject_device_list(api)
    result = run_async(api.run(seconds=0, first=True))
    assert result is False and api.onboard_status.get("SIG001") == "pending_approval", "awaits approval, got {}".format(api.onboard_status)

    # Startup-backoff retry: first is still True, the cache is reloaded and the lookup is throttled
    _device_list_error(api, 1201)
    result = run_async(api.run(seconds=0, first=True))
    assert result is False, "still retrying"
    assert api.onboard_status.get("SIG001") == "pending_approval", "persisted status survives the retry, got {}".format(api.onboard_status)
    assert api.dashboard_items["sensor.predbat_sigenergy_sig001_onboard_status"]["state"] == "pending_approval", "sensor still pending_approval"
    return failed


def test_sigenergy_fetch_device_list_empty_is_not_a_confirmation(my_predbat):
    """A device list answered with no devices returns False, keeps the inventory held, and reads as 'answered'."""
    failed = False
    held = [{"deviceType": "Inverter", "serialNumber": "INV1", "status": "Normal"}]
    for label, data in (("null data", None), ("empty list", []), ("empty wrapped list", {"list": []})):
        api = MockSigenergyAPI()
        api.access_token = "fake_token"
        api.token_expires_at = 9_999_999_999
        api._last_request_time = 0
        api.devices["SIG001"] = list(held)
        api._last_api_code = None
        response = {"code": 0, "msg": "success", "data": data}
        with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=response))):
            ok = run_async(api.fetch_device_list("SIG001"))
        assert ok is False, "{}: not a confirmation, got {}".format(label, ok)
        assert api.devices["SIG001"] == held, "{}: inventory already held is kept, got {}".format(label, api.devices["SIG001"])
        assert any("is empty" in m for m in api.log_messages), "{}: logged".format(label)
    return failed


def test_sigenergy_discover_systems_empty_device_list_retries(my_predbat):
    """An empty device list (200, code 0) is neither a confirmation nor a refusal: retry, never onboard."""
    failed = False
    api = _make_discovery_api()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.fetch_system_list = AsyncMock(return_value=False)
    response = {"code": 0, "msg": "success", "data": []}
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=response))):
        result = run_async(api.run(seconds=0, first=True))

    assert result is False and "SIG001" not in api.systems, "not confirmed, got {} {}".format(result, api.systems)
    assert api._unconfirmed_systems == {"SIG001"}, "left unconfirmed, got {}".format(api._unconfirmed_systems)
    api.fetch_system_list.assert_not_awaited()
    api.onboard_systems.assert_not_awaited()
    return failed


def test_sigenergy_request_403_is_not_retried(my_predbat):
    """HTTP 403 is a refusal: one attempt, status recorded. Other HTTP errors are still retried."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    session = _make_mock_session(_make_mock_response(status=403, json_data={}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        result = run_async(api._request("GET", "/openapi/system/dummy/devices"))
    assert result is None, "403 fails the request"
    assert session.get.call_count == 1, "403 not retried, got {} attempts".format(session.get.call_count)
    assert api._last_http_status == 403, "status recorded, got {}".format(api._last_http_status)

    session = _make_mock_session(_make_mock_response(status=500, json_data={}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        result = run_async(api._request("GET", "/openapi/system/SIG001/devices", retries=3))
    assert result is None and session.get.call_count == 3, "500 still retried, got {} attempts".format(session.get.call_count)
    assert api._last_http_status == 500, "status recorded, got {}".format(api._last_http_status)

    # A later successful request clears it
    session = _make_mock_session(_make_mock_response(status=200, json_data={"code": 0, "data": [{"deviceType": "Inverter"}]}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        run_async(api._request("GET", "/openapi/system/SIG001/devices"))
    assert api._last_http_status is None, "cleared by a successful request, got {}".format(api._last_http_status)
    return failed


def test_sigenergy_discover_systems_403_end_to_end(my_predbat):
    """Through the real _request: a 403 device list marks the system not onboarded and run() onboards it."""
    failed = False
    api = _make_discovery_api()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.fetch_system_list = AsyncMock(return_value=True)
    api.onboard_systems = AsyncMock(return_value=False)  # e.g. 1103, registered to another VPP
    session = _make_mock_session(_make_mock_response(status=403, json_data={}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        result = run_async(api.run(seconds=0, first=True))
    assert api._not_onboarded == {"SIG001"} and api._unconfirmed_systems == set(), "403 is not onboarded, got {} / {}".format(api._not_onboarded, api._unconfirmed_systems)
    assert session.get.call_count == 1, "the 403 is not retried, got {} calls".format(session.get.call_count)
    api.onboard_systems.assert_awaited_once_with(["SIG001"])
    api.fetch_system_list.assert_not_awaited()
    assert result is False, "run fails while the onboard is refused"
    return failed


def test_sigenergy_onboard_systems_ignores_stale_api_code(my_predbat):
    """onboard_systems() must not read a code left by an earlier call as its own outcome."""
    failed = False
    api = MockSigenergyAPI()
    api._last_api_code = 1116  # left over from an earlier call - would read as 'pending approval'

    async def _http_failure(*args, **kwargs):
        api._last_http_status = 503
        return None  # an HTTP failure sets no API code

    api._request = _http_failure
    result = run_async(api.onboard_systems(["SIG001"]))
    assert result is False, "plain failure, not pending approval, got {}".format(result)
    assert api.onboard_status.get("SIG001") != "pending_approval", "status not set from the stale code"

    # The live response for a system in another VPP (2026-10-20): code 0, per-item result False, codeList [1103]
    async def _other_vpp(*args, **kwargs):
        return [{"systemId": "SIG001", "result": False, "codeList": [1103]}]

    api._request = _other_vpp
    assert run_async(api.onboard_systems(["SIG001"])) is False, "refused"
    assert api.onboard_status["SIG001"] == "in_other_vpp", "status from the per-item code, got {}".format(api.onboard_status)
    return failed


def test_sigenergy_run_first_reads_device_list_once(my_predbat):
    """The first run's device refresh skips a system discovery has just read (five-minute restriction)."""
    failed = False
    api = _make_discovery_api()
    calls = _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)

    result = run_async(api.run(seconds=0, first=True))
    assert result is True, "first run succeeds"
    assert calls == ["SIG001"], "device list read once on the first run, got {}".format(calls)
    api.fetch_system_list.assert_not_awaited()

    # The periodic refresh still runs afterwards
    run_async(api.run(seconds=1800, first=False))
    assert calls == ["SIG001", "SIG001"], "30-minute refresh reads it again, got {}".format(calls)
    return failed


def test_sigenergy_system_status_from_inverter_device(my_predbat):
    """Status comes from the system list when present, else from the Inverter/AIO device."""
    failed = False
    api = MockSigenergyAPI()
    api.systems["S1"] = {"status": "Disconnection"}
    api.devices["S1"] = [{"deviceType": "Inverter", "status": "Normal"}]
    assert api._system_status("S1") == "Disconnection", "system-list status preferred"

    api.systems["S2"] = {}
    api.devices["S2"] = [{"deviceType": "Battery", "status": "Fault"}, {"deviceType": "AIO", "status": "Normal"}]
    assert api._system_status("S2") == "Normal", "inverter/AIO device status used, not a battery's"

    api.systems["S3"] = {}
    assert api._system_status("S3") == "Unknown", "unknown without either"
    return failed


def test_sigenergy_fetch_system_list_does_not_log_other_systems(my_predbat):
    """The system list carries every system on the app key; neither the body nor unmatched names are logged."""
    import json
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.system_id_filter = {"MINE1"}
    listing = [
        {"systemId": "MINE1", "systemName": "My House", "addr": "1 My Road"},
        {"systemId": "OTHER1", "systemName": "Someone Else", "addr": "2 Their Road"},
    ]
    response = {"code": 0, "msg": "success", "data": json.dumps(listing)}
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=response))):
        ok = run_async(api.fetch_system_list())

    assert ok is True and list(api.systems) == ["MINE1"], "own system matched, got {}".format(api.systems)
    joined = "\n".join(api.log_messages)
    assert "Someone Else" not in joined and "Their Road" not in joined and "OTHER1" not in joined, "other customers never logged:\n{}".format(joined)
    assert "1 My Road" not in joined, "addresses never logged"
    assert "returned 2 system(s), 1 matched" in joined, "count logged instead, got:\n{}".format(joined)

    # An error response is still logged in full - it carries no system data and is needed for diagnosis
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data={"code": 1502, "msg": "internal", "data": {}}))):
        ok = run_async(api.fetch_system_list())
    assert ok is None, "an unreadable list returns None, not False, got {}".format(ok)
    assert any("Response from GET /openapi/system" in m and "1502" in m for m in api.log_messages), "error body logged"
    return failed


def test_sigenergy_rate_limit_last_attempt_does_not_claim_to_wait(my_predbat):
    """On the final 1201 attempt the log says it gave up, not that it is waiting to retry."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    response = {"code": 1201, "msg": "Access restriction", "data": {}}
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=response))):
        result = run_async(api._request("GET", "/openapi/system", retries=2))

    assert result is None, "throttled request fails"
    waits = [m for m in api.log_messages if "waiting" in m]
    assert len(waits) == 1 and "attempt 1/2" in waits[0], "only the first attempt waits, got {}".format(waits)
    assert any("giving up after 2 attempts" in m for m in api.log_messages), "final attempt logs giving up, got {}".format(api.log_messages)
    return failed


# ---------------------------------------------------------------------------
# MQTT topic scan (--mqtt-scan)
# ---------------------------------------------------------------------------


def _props(packet_type, **values):
    """Build real paho-mqtt Properties carrying the given MQTT 5 fields."""
    from paho.mqtt.properties import Properties
    props = Properties(packet_type)
    for key, value in values.items():
        setattr(props, key, value)
    return props


class FakeScanClient:
    """Fake aiomqtt.Client for mqtt_topic_scan: replays paho's connect/subscribe/publish callbacks.

    Args:
        protocol: The ProtocolVersion asked for.
        suback: Callable(filter) -> (reason identifier, Properties or None).
        drop_on: A filter whose subscription drops the connection (raises MqttError).
        messages: List of (topic, payload, retain) delivered once subscribed.
        connack_props: Properties delivered with the CONNACK.
    """

    instances = []

    def __init__(self, protocol, suback=None, drop_on=None, messages=None, connack_props=None, paho=True):
        """Record construction; paho's callbacks are MagicMocks the scan chains in front of (paho=False hides them)."""
        self.protocol = protocol
        self.suback = suback or (lambda topic_filter: (0, None))
        self.drop_on = drop_on
        self._messages = messages or []
        self.connack_props = connack_props
        self.subscribed = []
        self.published = []
        self._client = MagicMock() if paho else None
        if paho:
            self._client.on_connect = MagicMock()
            self._client.on_subscribe = MagicMock()
            self._client.on_publish = MagicMock()
        FakeScanClient.instances.append(self)

    async def __aenter__(self):
        """Connect, delivering the CONNACK through on_connect as paho would."""
        from paho.mqtt.packettypes import PacketTypes
        if self._client is not None:
            self._client.on_connect(None, None, {}, _reason(PacketTypes.CONNACK, 0), self.connack_props)
        return self

    async def __aexit__(self, *args):
        """Disconnect."""
        return False

    async def subscribe(self, topic_filter, *args, **kwargs):
        """Deliver the SUBACK (with properties) through on_subscribe, or drop the connection."""
        import aiomqtt
        from paho.mqtt.packettypes import PacketTypes
        self.subscribed.append(topic_filter)
        if topic_filter == self.drop_on:
            raise aiomqtt.MqttError("[code:7] The connection was lost.")
        identifier, props = self.suback(topic_filter)
        code = _reason(PacketTypes.SUBACK, identifier)
        if self._client is not None:
            self._client.on_subscribe(None, None, len(self.subscribed), [code], props)
        return [code]

    async def publish(self, topic, payload=None, qos=0, **kwargs):
        """Deliver a PUBACK 0x10 with a reason string through on_publish."""
        from paho.mqtt.packettypes import PacketTypes
        self.published.append(topic)
        if self._client is not None:
            self._client.on_publish(None, None, len(self.published), _reason(PacketTypes.PUBACK, 0x10), _props(PacketTypes.PUBACK, ReasonString="no subscribers"))

    @property
    def messages(self):
        """Async iterator over the queued messages."""
        queued = list(self._messages)

        class _Iter:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not queued:
                    raise StopAsyncIteration
                topic, payload, retain = queued.pop(0)
                msg = MagicMock()
                msg.topic = topic
                msg.payload = payload
                msg.retain = retain
                return msg

        return _Iter()


def _run_scan(api, system_ids, factory, **kwargs):
    """Run mqtt_topic_scan with aiomqtt.Client replaced by factory(protocol)."""
    FakeScanClient.instances = []

    def _client(*args, **client_kwargs):
        return factory(client_kwargs["protocol"])

    with _api_mqtt_factory(api, _client):
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            return run_async(api.mqtt_topic_scan(system_ids, **kwargs))


def test_sigenergy_mqtt_properties_text(my_predbat):
    """MQTT 5 properties render as key=value text; none (MQTT 3.1.1) renders as empty."""
    from paho.mqtt.packettypes import PacketTypes
    from sigenergy import _mqtt_properties_text
    failed = False
    assert _mqtt_properties_text(None) == "", "no properties"
    assert _mqtt_properties_text(_props(PacketTypes.PUBACK)) == "", "empty properties"
    assert _mqtt_properties_text(_props(PacketTypes.PUBACK, ReasonString="not allowed")) == "ReasonString=not allowed", "reason string"
    text = _mqtt_properties_text(_props(PacketTypes.CONNACK, ServerReference="mqtt-eu2.example", ReasonString="moved"))
    assert "ServerReference=mqtt-eu2.example" in text and "ReasonString=moved" in text, "several fields, got {}".format(text)
    return failed


def test_sigenergy_scan_filters_order(my_predbat):
    """Caller's filters first, then per-system and app-key filters, the broad wildcards last; no duplicates."""
    failed = False
    api = MockSigenergyAPI()
    filters = api._scan_filters(["S1", "S2"], extra_filters=["custom/#", "openapi/#"])
    assert filters[:2] == ["custom/#", "openapi/#"], "caller's filters first, got {}".format(filters)
    assert filters.count("openapi/#") == 1, "no duplicates, got {}".format(filters)
    for sid in ("S1", "S2"):
        for f in ("openapi/+/+/{}".format(sid), "openapi/{}/#".format(sid), "+/{}/#".format(sid)):
            assert f in filters, "{} present".format(f)
    assert "openapi/+/test_app_key/#" in filters and "+/test_app_key/#" in filters, "app-key filters present"
    assert filters[-2:] == ["#", "$SYS/#"], "broadest last, got {}".format(filters[-2:])
    assert filters.index("openapi/+/test_app_key/#") < filters.index("#"), "narrow before broad"
    return failed


def test_sigenergy_mqtt_topic_scan(my_predbat):
    """The scan reports each filter's SUBACK with its reason string, the CONNACK properties, and topics seen."""
    from paho.mqtt.packettypes import PacketTypes
    from sigenergy import topic_scan_summary
    failed = False
    api = _probe_api()

    def _suback(topic_filter):
        if topic_filter in ("#", "$SYS/#", "openapi/#"):
            return 0x87, _props(PacketTypes.SUBACK, ReasonString="ACL deny")
        return 0, None

    messages = [
        ("openapi/v2/period/test_app_key/SIG001", b"{\"soc\": 50}", True),
        ("openapi/v2/period/test_app_key/SIG001", b"{\"soc\": 51}", False),
        ("openapi/SIG001/status", b"{}", False),
    ]
    connack = _props(PacketTypes.CONNACK, ServerReference="mqtt-eu2.example")
    report = _run_scan(api, ["SIG001"], lambda protocol: FakeScanClient(protocol, suback=_suback, messages=messages, connack_props=connack), extra_filters=["mine/#"], listen_seconds=5)

    assert report["connected"] is True and report["protocol"] == "V5" and report["error"] is None, "connected, got {}".format(report)
    assert report["connack"] == "ServerReference=mqtt-eu2.example", "CONNACK properties kept, got {}".format(report["connack"])
    client = FakeScanClient.instances[0]
    assert client.subscribed[0] == "mine/#" and client.subscribed[-1] == "$SYS/#", "order, got {}".format(client.subscribed)

    by_filter = {sub["filter"]: sub for sub in report["subscribe"]}
    assert by_filter["#"]["ok"] is False and "Not authorized (0x87)" in by_filter["#"]["reason"], "refusal recorded, got {}".format(by_filter["#"])
    assert "ReasonString=ACL deny" in by_filter["#"]["reason"], "SUBACK reason string kept, got {}".format(by_filter["#"])
    assert by_filter["openapi/+/<redacted>/#"]["ok"] is True, "app key masked in the filter, got {}".format(list(by_filter))
    assert not any("test_app_key" in f for f in by_filter), "app key never in the report"

    assert [pub["topic"] for pub in report["publish"]] == ["openapi/subscription/period", "openapi/subscription/change", "openapi/subscription/alarm"], "data-push requests only"
    assert "No matching subscribers (0x10) [ReasonString=no subscribers]" == report["publish"][0]["reason"], "PUBACK reason string kept, got {}".format(report["publish"][0])

    topics = report["topics"]
    assert topics["openapi/v2/period/<redacted>/SIG001"] == {"count": 2, "retained": True}, "counted and retained flagged, got {}".format(topics)
    assert topics["openapi/SIG001/status"]["count"] == 1, "second topic counted"
    assert not any("probe_token" in m for m in api.log_messages), "token never logged"

    lines = topic_scan_summary(report)
    assert any("CONNACK ServerReference=mqtt-eu2.example" in line for line in lines), "CONNACK in summary, got {}".format(lines)
    assert any("granted" in line and "refused" in line for line in lines), "subscription tally, got {}".format(lines)
    assert any("(retained)" in line and "openapi/v2/period" in line for line in lines), "retained topic shown, got {}".format(lines)
    return failed


def test_sigenergy_mqtt_topic_scan_dropped_on_filter(my_predbat):
    """A broker that drops the connection on a refused filter is reported with the filter that triggered it."""
    from sigenergy import topic_scan_summary
    failed = False
    api = _probe_api()
    report = _run_scan(api, ["SIG001"], lambda protocol: FakeScanClient(protocol, drop_on="#"), listen_seconds=5)
    assert report["connected"] is True, "had connected"
    assert "while subscribing to #" in report["error"], "names the filter, got {}".format(report["error"])
    assert len(FakeScanClient.instances) == 1, "no protocol fallback once connected"
    assert all(sub["ok"] for sub in report["subscribe"]) and "openapi/#" in [sub["filter"] for sub in report["subscribe"]], "filters before it recorded, got {}".format(report["subscribe"])
    lines = topic_scan_summary(report)
    assert any("Connection dropped" in line and "while subscribing to #" in line for line in lines), "drop explained, got {}".format(lines)
    assert any("No messages" in line for line in lines), "silence reported"

    # Not connected at all
    report = _run_scan(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, refuse_connect=True), listen_seconds=5)
    assert report["connected"] is False and topic_scan_summary(report)[0].startswith("x Could not connect"), "connect failure, got {}".format(report)
    return failed


def test_sigenergy_ack_capture_failure_is_not_silent(my_predbat):
    """If paho's callbacks cannot be hooked, the probe and scan say so instead of passing on uncaptured codes."""
    from sigenergy import command_probe_verdict, topic_scan_summary
    failed = False

    # Probe: data still flows, but with no PUBACK codes captured the verdict must not pass
    api = _probe_api()
    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, paho=False, messages=[("openapi/period/test_app_key/SIG001", b"{}")]), listen_seconds=5)
    assert report["ack_capture"] is False, "capture failure recorded"
    assert all(pub["reason"] == "acknowledged (no reason code)" for pub in report["publish"]), "codes genuinely missing, got {}".format(report["publish"])
    ok, lines = command_probe_verdict(report)
    assert ok is False, "verdict fails rather than passing on uncaptured codes, got {}".format(lines)
    assert any("Could not capture the broker's PUBACK reason codes" in line for line in lines), "explained, got {}".format(lines)
    assert any(m.startswith("Warn:") and "could not hook" in m for m in api.log_messages), "warned, got {}".format(api.log_messages)

    # Probe with the hook in place is unaffected
    report = _run_probe(api, ["SIG001"], lambda protocol: FakeProbeClient(protocol, messages=[("t/test_app_key/SIG001", b"{}")]), listen_seconds=5)
    assert report["ack_capture"] is True and command_probe_verdict(report)[0] is True, "normal run still passes"

    # Scan: same disclosure
    api = _probe_api()
    report = _run_scan(api, ["SIG001"], lambda protocol: FakeScanClient(protocol, paho=False), listen_seconds=5)
    assert report["ack_capture"] is False, "scan records the capture failure"
    assert any("Could not hook paho's callbacks" in line for line in topic_scan_summary(report)), "scan summary explains it"
    return failed


def test_sigenergy_realtime_fallback_unknown_grid_load(my_predbat):
    """With no measured grid/load to hold, the fallback flags its 0s as unknown, warns once, and says so in the log."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    api._last_request_time = 0
    api.devices["SIG001"] = [{"deviceType": "Inverter", "serialNumber": "INV001"}]
    realtime = {"code": 0, "data": {"realTimeInfo": {"batSoc": 40.0, "batPower": 1.0, "pVPower": 0.5, "activePower": 1.5}}}

    def _realtime():
        with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=realtime))):
            assert run_async(api.fetch_inverter_realtime("SIG001")) is True

    # Fresh install: nothing to hold
    _realtime()
    flow = api.energy_flow["SIG001"]
    assert flow["gridPower"] == 0.0 and flow["loadPower"] == 0.0 and flow.get("gridLoadUnknown") is True, "placeholder 0s flagged, got {}".format(flow)
    warnings = [m for m in api.log_messages if m.startswith("Warn:") and "no grid/load reading yet" in m]
    assert len(warnings) == 1, "warned, got {}".format(api.log_messages)
    assert any("grid and load unknown, published as 0" in m for m in api.log_messages), "log line does not claim a held reading"
    assert not any("held from last reading" in m for m in api.log_messages), "no false 'held' claim"

    # A second fallback still knows its 0s are placeholders, and does not warn again
    api.log_messages.clear()
    _realtime()
    assert api.energy_flow["SIG001"].get("gridLoadUnknown") is True, "still unknown - a placeholder is not a reading"
    assert not any("no grid/load reading yet" in m for m in api.log_messages), "warned once only"

    # energyFlow measures it: the next fallback holds a real reading, without the flag or the wording
    energy = {"code": 0, "data": '{"pvPower":0.5,"gridPower":-0.3,"loadPower":1.8,"batteryPower":-1.0,"batterySoc":40}'}
    with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(_make_mock_response(status=200, json_data=energy))):
        assert run_async(api.fetch_energy_flow("SIG001")) is True
    assert "gridLoadUnknown" not in api.energy_flow["SIG001"], "a measured reading carries no flag"
    api.log_messages.clear()
    _realtime()
    flow = api.energy_flow["SIG001"]
    assert flow["gridPower"] == -0.3 and flow["loadPower"] == 1.8 and "gridLoadUnknown" not in flow, "real reading held, got {}".format(flow)
    assert any("held from last reading" in m for m in api.log_messages), "held wording when it is true"

    # Losing it again after a measurement warns afresh
    api.energy_flow["SIG001"] = {}
    _realtime()
    assert sum("no grid/load reading yet" in m for m in api.log_messages) == 1, "warns again after energyFlow had recovered"
    return failed


# Discovery catalogue reporter

# The component's own documented example id: its 12-character slug "ta1700000000" holds a 10-digit run,
# which the identifier shape guard the catalogue no longer has used to mistake for a misfiled identifier
DISCOVERY_SYSTEM = "TESTA1700000000"


def _discovery_sigenergy(systems=1):
    """A SigenergyAPI holding `systems` discovered systems, each with one inverter, one battery and MQTT-reported limits."""
    api = MockSigenergyAPI()
    api.automatic = True
    for index in range(systems):
        sid = DISCOVERY_SYSTEM[:-1] + str(index)
        api.systems[sid] = {"systemName": "Jane's Cottage", "batteryCapacity": 9.04, "pvCapacity": 6.0}
        api.devices[sid] = [
            {"deviceType": "Inverter", "serialNumber": "110A0001{}".format(index), "status": "Normal", "attrMap": {"ratedActivePower": 5.0}},
            {"deviceType": "Battery", "serialNumber": "BAT0001{}".format(index), "status": "Normal", "attrMap": {"ratedEnergy": 9.04, "ratedChargePower": 4.4}},
        ]
        api.device_cutoffs[sid] = {"backup": 16.0, "discharge": 20.0}
        api.grid_export[sid] = {"antiReflux": "on", "gridMaxBackfeedPowerW": 3680.0}
    return api


def test_sigenergy_catalogue_none_before_discovery(my_predbat):
    """Nothing is reported before a system has been discovered."""
    assert MockSigenergyAPI().build_discovery() is None
    return False


def test_sigenergy_record_shape(my_predbat):
    """One record per system: inverter serial, readable system id, its entity slug as the account id, read-only reserve, third-party PV flag, reported ratings."""
    report = _discovery_sigenergy().build_discovery()
    record = report["inverters"][0]
    sid = DISCOVERY_SYSTEM[:-1] + "0"
    assert report["automatic"] is True
    assert record["device_id"] == "sigenergy:110A00010", record
    assert record["inverter_type"] == "SIGCLOUD" and record["composition"] == "direct"
    assert record["hardware_ids"] == {"serial": "110A00010", "system_id": sid}, record["hardware_ids"]
    # The slug every predbat_sigenergy_<system>_* entity carries (the last 12 characters, lowercased), so a hand-written slot naming it is taken over
    assert record["account_ids"] == {"system": "ta1700000000"}, record.get("account_ids")
    assert record["flags"] == ["third_party_gen"]
    assert record["entities"]["reserve"]["access"] == "r", "SIGCLOUD has no reserve control"
    assert record["entities"]["soc_kw"]["unit"] == "kWh"
    assert record["ratings"] == {"inverter_limit": 5000.0, "soc_max": 9.04, "export_limit": 3680, "battery_min_soc": 16.0}, record["ratings"]
    assert "Jane" not in str(report), "the system name is never reported"
    return False


def test_sigenergy_export_limit_only_when_reported(my_predbat):
    """The 99999 'no limit known' sentinel is not a rating."""
    api = _discovery_sigenergy()
    api.grid_export = {}
    assert "export_limit" not in api.build_discovery()["inverters"][0]["ratings"]
    return False


def test_sigenergy_record_rebuilds_its_inverter_def_row(my_predbat):
    """The record alone rebuilds the SIGCLOUD row; the clock is described as the ISO format the sensor really publishes."""
    import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
    from tests.discovery_contract import assert_definition_complete, validated_inverters

    record = validated_inverters(_discovery_sigenergy().build_discovery())[0]
    assert_definition_complete(record, SigenergyAPI.WRITE_AND_POLL_SLEEP, except_fields=("clock_time_format",))
    return False


def test_sigenergy_record_agrees_with_automatic_config(my_predbat):
    """Each system's record binds exactly what the previous automatic configuration (_legacy_bindings()) bound at its index, for one and for two systems."""
    import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
    from tests.discovery_contract import assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters

    for systems in (1, 2):
        api = _discovery_sigenergy(systems)
        records = validated_inverters(api.build_discovery())
        assert len(records) == systems
        captured = api._legacy_bindings()
        for index, record in enumerate(records):
            assert_record_agrees(record, captured, index=index)
            assert_record_binds_nothing_extra(record, captured, index=index)
    return False


def test_sigenergy_round_trip_keeps_system_id(my_predbat):
    """Through the real Coordinator: the system id and the entity ids stay readable, with nothing pseudonymised."""
    from coordinator import Coordinator
    from mock_base import MockBase

    logs = []
    coordinator = Coordinator(MockBase())
    coordinator.log = logs.append
    coordinator.report("sigenergy", _discovery_sigenergy().build_discovery())
    catalogue = coordinator.catalogue()
    sid = DISCOVERY_SYSTEM[:-1] + "0"
    assert sid in str(catalogue), "the system id is not secret"
    entity = catalogue["inverters"][0]["entities"]["soc_kw"]["entity_id"]
    assert entity == "sensor.predbat_sigenergy_{}_battery_soc".format(sid[-12:].lower()), entity
    assert not [line for line in logs if line.startswith("Warn")], logs
    return False


# Automatic configuration through the discovery coordinator (batch B)


def _sig_third_party(api, sid):
    """The third-party PV lifetime sensor of one system."""
    return "sensor.predbat_sigenergy_{}_third_party_pv_lifetime".format(api._system_slug(sid))


def _sig_opt_in_only(api, answer=True):
    """Replace api's coordinator calls (not its setters) with recorders: (opt-in keyword dicts, refresh count list)."""
    opt_ins, refreshes = [], []

    def allow(**kwargs):
        """Record one opt-in and answer as the coordinator would."""
        opt_ins.append(kwargs)
        return answer

    api.allow_automatic_config = allow
    api.allow_automatic_charger_config = lambda **kwargs: opt_ins.append(dict(kwargs, chargers=True)) or answer
    api.refresh_discovery = lambda: refreshes.append(1)
    return opt_ins, refreshes


def _apply_legacy(api):
    """Write api._legacy_bindings() as the previous automatic_config() did: set_arg_auto, overwrite=False where it used that; return the bindings."""
    from sigenergy import SIGENERGY_KEEP_USER_SETTINGS

    bindings = api._legacy_bindings()
    for setting, value in bindings.items():
        api.set_arg_auto(setting, value, overwrite=setting not in SIGENERGY_KEEP_USER_SETTINGS + ("inverter_limit_charge", "inverter_limit_discharge"))
    return bindings


def _sigenergy_site(systems=1, apps_yaml=None, ev=False, automatic=True):
    """_discovery_sigenergy(systems) on a MockBase with a real Coordinator (CoordinatorHarness), opted in as run() would: (base, api, harness).

    apps_yaml is the snapshot and the starting args; ev gives every system an AC charger with recorded energy.
    """
    import copy

    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    api = _discovery_sigenergy(systems)
    if ev:
        for sid in api.systems:
            api.history_totals[sid] = {"TO_LOAD": 100.0, "TO_EVAC": 50.0}
    api.automatic = automatic
    _sig_attach(api, base, harness)
    if automatic:
        assert run_async(api.automatic_config()) is True
    return base, api, harness


def _sig_site_lines(api, harness):
    """Every line the site logged: the coordinator's and the component's."""
    return list(harness.log_lines) + list(api.log_messages)


def _assert_sig_matches_legacy(base, api, offset=0, skip=()):
    """Every key the previous automatic configuration bound has the same value in args, Sigenergy's slots from offset (skip: settings the user's value replaced)."""
    from bindings import SUMMED_SETTINGS, slot_value
    from tests.test_discovery_automatic import _summed_ids

    legacy = api._legacy_bindings()
    assert legacy, "the previous automatic configuration bound nothing"
    systems = legacy["num_inverters"]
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
        else:
            assert [slot_value(live, offset + index) for index in range(systems)] == value, (setting, live, value)


def test_sigenergy_record_has_third_party_pv_extra(my_predbat):
    """Each record counts its own system's third-party PV lifetime in pv_today, through extra_entities."""
    import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
    from tests.discovery_contract import validated_inverters

    api = _discovery_sigenergy(2)
    report = api.build_discovery()
    for record, sid in zip(report["inverters"], api.systems):
        assert record["extra_entities"] == {"pv_today": [{"entity_id": _sig_third_party(api, sid), "access": "r", "unit": "kWh"}]}, record.get("extra_entities")
    for record, sid in zip(validated_inverters(report), api.systems):
        assert [descriptor["entity_id"] for descriptor in record["extra_entities"]["pv_today"]] == [_sig_third_party(api, sid)], record.get("extra_entities")
    return False


def test_sigenergy_legacy_bindings(my_predbat):
    """_legacy_bindings() is the previous automatic configuration, pure: native PV lifetimes then the third-party ones."""
    api = _discovery_sigenergy(2)
    legacy = api._legacy_bindings()
    slugs = [api._system_slug(sid) for sid in api.systems]
    assert legacy["inverter_type"] == ["SIGCLOUD", "SIGCLOUD"] and legacy["num_inverters"] == 2, legacy
    assert legacy["pv_today"] == ["sensor.predbat_sigenergy_{}_pv_lifetime".format(slug) for slug in slugs] + [_sig_third_party(api, sid) for sid in api.systems], legacy["pv_today"]
    assert legacy["export_limit"] == ["sensor.predbat_sigenergy_{}_export_limit".format(slug) for slug in slugs], legacy["export_limit"]
    assert "car_charging_energy" not in legacy, "it comes from the charger records"
    assert api.set_args == {}, "pure: nothing written"
    assert MockSigenergyAPI()._legacy_bindings() == {}, "nothing with no system"
    return False


def test_sigenergy_legacy_bindings_write_no_none(my_predbat):
    """Drift guard: the previous configuration never wrote None, so Sigenergy needs no reset_settings."""
    for systems in (1, 2):
        legacy = _discovery_sigenergy(systems)._legacy_bindings()
        assert legacy
        for setting, value in legacy.items():
            assert value is not None and None not in (value if isinstance(value, list) else [value]), (setting, value)
    return False


def test_sigenergy_automatic_config_opts_in(my_predbat):
    """automatic_config() opts in keeping the user's export_limit and battery_min_soc, files the report, then opts in the chargers keeping their car_charging_energy, and binds nothing itself."""
    from sigenergy import SIGENERGY_KEEP_USER_SETTINGS

    assert SIGENERGY_KEEP_USER_SETTINGS == ("export_limit", "battery_min_soc")
    api = _discovery_sigenergy()
    sid = next(iter(api.systems))
    api.history_totals[sid] = {"TO_LOAD": 100.0, "TO_EVAC": 50.0}
    opt_ins, refreshes = _sig_opt_in_only(api)
    assert run_async(api.automatic_config()) is True
    assert opt_ins == [{"keep_user_settings": SIGENERGY_KEEP_USER_SETTINGS, "match_account_ids": True}, {"keep_resolved_user_settings": ("car_charging_energy",), "chargers": True}], opt_ins
    assert refreshes == [1], refreshes
    assert api.set_args == {}, api.set_args
    return False


def test_sigenergy_no_coordinator_warns_once(my_predbat):
    """With no coordinator automatic_config() returns False, warns once and binds nothing, not even the car energy."""
    api = _discovery_sigenergy()
    sid = next(iter(api.systems))
    api.history_totals[sid] = {"TO_LOAD": 100.0, "TO_EVAC": 50.0}
    assert run_async(api.automatic_config()) is False
    assert run_async(api.automatic_config()) is False
    for what in ("inverter", "charger"):
        warned = [line for line in api.log_messages if line == "Warn: SigenergyAPI: automatic configuration needs the discovery coordinator, which is not available - no {} is configured".format(what)]
        assert len(warned) == 1, (what, api.log_messages)
    assert api.set_args == {}, api.set_args
    return False


def test_sigenergy_run_asks_until_opted_in(my_predbat):
    """run() asks every cycle until automatic_config() answers True, and never after - not only on the first run."""
    sid = "SIG001"
    api = MockSigenergyAPI()
    api.automatic = True
    api.systems = {sid: {"systemName": "Home", "deviceList": []}}
    _stub_run(api)
    answers = [False, True]
    calls = []

    async def fake_automatic_config():
        """Record the call and answer False, then True."""
        calls.append(1)
        return answers.pop(0) if answers else True

    api.automatic_config = fake_automatic_config
    for seconds in (300, 600, 900):
        run_async(api.run(seconds=seconds, first=False))
    assert len(calls) == 2, calls
    assert api.automatic_config_done is True
    return False


def test_sigenergy_automatic_off_writes_nothing(my_predbat):
    """With automatic off nothing opts in and nothing is written, but the report is still filed."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, harness = _sigenergy_site(apps_yaml=apps_yaml, automatic=False)
    assert run_async(api.automatic_config()) is False
    api.refresh_discovery()
    assert base.args["inverter_type"] == ["GE"] and base.args["num_inverters"] == 1, base.args
    assert "soc_kw" not in base.args, base.args
    assert next(iter(api.systems)) in str(harness.coordinator.catalogue()), "the report is filed"
    return False


def test_accept_sigenergy_two_systems(my_predbat):
    """Through the real Coordinator: args equal the previous configuration for two systems (pv_today by what it counts, in any order) and the checker is quiet."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, harness = _sigenergy_site(systems=2)
    lines = _sig_site_lines(api, harness)
    _assert_sig_matches_legacy(base, api)
    assert not _checker_warnings(lines, "SigenergyAPI"), _checker_warnings(lines, "SigenergyAPI")
    assert "SigenergyAPI: discovery configuration matches the previous automatic configuration" in lines, lines
    return False


def test_accept_sigenergy_apps_yaml_holds_old_config(my_predbat):
    """An apps.yaml holding the previous configuration names the system slug, never a serial: the slug is the record's account id (match_account_ids), so its SIGCLOUD slot is taken over and the system is one slot, not two."""
    old = _discovery_sigenergy()._legacy_bindings()
    base, api, harness = _sigenergy_site(apps_yaml=old)
    lines = _sig_site_lines(api, harness)
    assert base.args["inverter_type"] == ["SIGCLOUD"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert [line for line in lines if "Inverter slot 0: sigenergy account id ta1700000000 is also configured manually in apps.yaml - discovery is taking over this slot" in line], lines
    assert not [line for line in lines if line.startswith("Warn: SigenergyAPI: inverter slot 0 is configured by hand as SIGCLOUD")], lines
    _assert_sig_matches_legacy(base, api)
    return False


def test_accept_sigenergy_user_values_win(my_predbat):
    """export_limit and battery_min_soc from apps.yaml are kept, each with one Info line and no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"export_limit": [3000], "battery_min_soc": [8]}
    base, api, harness = _sigenergy_site(apps_yaml=apps_yaml)
    lines = _sig_site_lines(api, harness)
    for setting, value in apps_yaml.items():
        assert base.args[setting][0] == value[0], (setting, base.args.get(setting))
        assert len([line for line in lines if line.startswith("Info: SigenergyAPI: {}[0] keeps your apps.yaml value".format(setting))]) == 1, (setting, lines)
    _assert_sig_matches_legacy(base, api, skip=tuple(apps_yaml))
    assert not _checker_warnings(lines, "SigenergyAPI"), _checker_warnings(lines, "SigenergyAPI")
    return False


def test_accept_sigenergy_manual_slot_kept(my_predbat):
    """A hand-written GivTCP slot stays slot 0 and Sigenergy takes slot 1, with no Warn."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, harness = _sigenergy_site(apps_yaml=apps_yaml)
    lines = _sig_site_lines(api, harness)
    assert base.args["inverter_type"] == ["GE", "SIGCLOUD"] and base.args["num_inverters"] == 2, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    assert base.args["charge_rate"][0] == "number.givtcp_charge_rate", base.args.get("charge_rate")
    _assert_sig_matches_legacy(base, api, offset=1)
    assert not _checker_warnings(lines, "SigenergyAPI"), _checker_warnings(lines, "SigenergyAPI")
    assert not [line for line in lines if "configured by hand" in line], lines
    return False


def test_accept_sigenergy_leftover_sig_slot_warns(my_predbat):
    """A slot left over from the Sigenergy Modbus template (inverter_type SIG) is kept, with one Warn naming it."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["SIG"], "charge_rate": ["number.sigen_charge_rate"]}
    base, api, harness = _sigenergy_site(apps_yaml=apps_yaml)
    lines = _sig_site_lines(api, harness)
    assert base.args["inverter_type"] == ["SIG", "SIGCLOUD"], base.args.get("inverter_type")
    assert len([line for line in lines if line.startswith("Warn: SigenergyAPI: inverter slot 0 is configured by hand as SIG")]) == 1, lines
    return False


def test_accept_sigenergy_scalar_tuning_is_slot_zero_only(my_predbat):
    """A single apps.yaml inverter_limit_charge is system 0's only (the coordinator's rule for reported tuning): the checker warns for system 1 rather than claiming it was kept."""
    base, api, harness = _sigenergy_site(systems=2, apps_yaml={"inverter_limit_charge": 3000})
    lines = _sig_site_lines(api, harness)
    second = list(api.systems)[1]
    assert base.args["inverter_limit_charge"] == [3000, "sensor.predbat_sigenergy_{}_battery_charge_rate_max".format(api._system_slug(second))], base.args.get("inverter_limit_charge")
    assert not [line for line in lines if line.startswith("Info: SigenergyAPI: inverter_limit_charge[1] keeps your apps.yaml value")], lines
    assert len([line for line in lines if line.startswith("Warn: SigenergyAPI: discovery set inverter_limit_charge[1]")]) == 1, lines
    assert len([line for line in lines if line.startswith("Info: SigenergyAPI: inverter_limit_charge[0] keeps your apps.yaml value 3000")]) == 1, lines
    return False


def test_accept_sigenergy_car_energy_still_bound(my_predbat):
    """car_charging_energy is bound to the AC charger once Sigenergy has opted in, by the coordinator."""
    base, api, harness = _sigenergy_site(ev=True)
    sid = next(iter(api.systems))
    assert base.args["car_charging_energy"] == ["sensor.predbat_sigenergy_{}_ac_ev_charge_lifetime".format(api._system_slug(sid))], base.args["car_charging_energy"]
    assert api.set_args == {}, api.set_args
    return False


def test_sigenergy_checker_warns_on_difference(my_predbat):
    """A setting changed after configuring is one Warn naming it at the slot."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, harness = _sigenergy_site()
    base.args["reserve"][0] = "number.someone_else"
    warnings = api.check_automatic_config([])
    assert len(warnings) == 1 and "reserve[0]" in warnings[0], warnings
    assert len(_checker_warnings(api.log_messages, "SigenergyAPI")) == 1, api.log_messages
    return False


def test_sigenergy_checker_never_raises(my_predbat):
    """A checker failure is one Info line and no warnings."""
    base, api, harness = _sigenergy_site()

    def broken():
        """Fail as a bug in the legacy bindings would."""
        raise ValueError("boom")

    api._legacy_bindings = broken
    assert api.check_automatic_config([]) == []
    assert api.check_automatic_config([]) == []
    assert len([line for line in api.log_messages if line.startswith("Info: SigenergyAPI: could not compare")]) == 1, api.log_messages
    return False


# ---------------------------------------------------------------------------
# Per-instance MQTT client factory and clock (base.mqtt_client_factory, base.component_clock)
# ---------------------------------------------------------------------------


class RecordingMQTTClient:
    """Fake MQTT client that records what an instance does with it.

    Args:
        kwargs: The keyword arguments the component built the client with.
        record: The dict this instance's factory fills in (clients, subscribed, published).
        stop_api: A SigenergyAPI whose api_stop is set once its message stream is read, so the
            listener loop ends after one connection. None for a publish-only client.
        fail_enter: An exception raised when the connection is entered, standing in for a broker error.
    """

    def __init__(self, kwargs, record, stop_api=None, fail_enter=None):
        """Remember the arguments and add this client to the record."""
        self.kwargs = kwargs
        self.record = record
        self.stop_api = stop_api
        self.fail_enter = fail_enter
        record["clients"].append(kwargs)

    async def __aenter__(self):
        """Connect, or fail as configured."""
        if self.fail_enter is not None:
            raise self.fail_enter
        return self

    async def __aexit__(self, *args):
        """Disconnect."""
        pass

    async def subscribe(self, topic):
        """Record the subscription."""
        self.record["subscribed"].append(topic)

    async def publish(self, topic, payload=None, qos=0, **kwargs):
        """Record the publish."""
        self.record["published"].append((topic, payload))

    @property
    def messages(self):
        """A message stream that is empty and ends the listener loop."""
        stop_api = self.stop_api

        class _Empty:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if stop_api is not None:
                    stop_api.api_stop = True
                raise StopAsyncIteration

        return _Empty()


def _recording_factory(record, stop_api=None, fail_enters=()):
    """Build a factory(**kwargs) for base.mqtt_client_factory that records into record.

    fail_enters lists exceptions to fail the first connections with, one per call, in order.
    """
    pending = list(fail_enters)

    def factory(**kwargs):
        return RecordingMQTTClient(kwargs, record, stop_api=stop_api, fail_enter=pending.pop(0) if pending else None)

    return factory


def _new_record():
    """An empty record for a RecordingMQTTClient factory."""
    return {"clients": [], "subscribed": [], "published": []}


def _listener_api(app_key, token, host, system_id):
    """A MockSigenergyAPI with its own credentials, broker and system, ready for the MQTT paths."""
    api = MockSigenergyAPI()
    api.app_key = app_key
    api.access_token = token
    api.token_expires_at = 9_999_999_999
    api.mqtt_host = host
    api.mqtt_port = 8883
    api.systems[system_id] = {"systemName": system_id}
    api.api_stop = False
    return api


def test_sigenergy_instances_use_their_own_mqtt_factory(my_predbat):
    """Two instances on separate bases publish and listen at once, each only through its own MQTT factory."""
    failed = False
    api_a = _listener_api("keyA", "tokA", "broker-a.example", "SITE_A")
    api_b = _listener_api("keyB", "tokB", "broker-b.example", "SITE_B")
    record_a, record_b = _new_record(), _new_record()
    assert api_a.base is not api_b.base, "each instance has its own base"

    async def both():
        # A fresh publish and the real listener connect on each instance, all four running together
        return await asyncio.gather(
            SigenergyAPI._publish_mqtt(api_a, "topic/a", {"cmd": "a"}),
            SigenergyAPI._publish_mqtt(api_b, "topic/b", {"cmd": "b"}),
            api_a._mqtt_listener_loop(),
            api_b._mqtt_listener_loop(),
        )

    with _api_mqtt_factory(api_a, _recording_factory(record_a, stop_api=api_a)):
        with _api_mqtt_factory(api_b, _recording_factory(record_b, stop_api=api_b)):
            with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
                # aiomqtt.Client must never be reached: it would try to connect for real
                with patch("aiomqtt.Client", side_effect=AssertionError("the default aiomqtt.Client must not be built")):
                    results = run_async(both())

    assert results[0] is True and results[1] is True, "both publishes succeed, got {}".format(results)
    for label, record, key, token, host, system_id, topic in (
        ("A", record_a, "keyA", "tokA", "broker-a.example", "SITE_A", "topic/a"),
        ("B", record_b, "keyB", "tokB", "broker-b.example", "SITE_B", "topic/b"),
    ):
        assert len(record["clients"]) == 2, "{}: one publish client and one listener client, got {}".format(label, len(record["clients"]))
        for kwargs in record["clients"]:
            assert kwargs["username"] == key and kwargs["password"] == token, "{}: only its own credentials, got {}".format(label, kwargs)
            assert kwargs["hostname"] == host, "{}: only its own broker, got {}".format(label, kwargs["hostname"])
        assert any(t == topic for t, _ in record["published"]), "{}: its publish arrived through its own factory".format(label)
        assert record["subscribed"] and all(key in t and system_id in t for t in record["subscribed"]), "{}: listener subscribed only to its own system, got {}".format(label, record["subscribed"])
        assert not any(("keyB" if key == "keyA" else "keyA") in str(item) for item in record["subscribed"] + record["published"]), "{}: nothing from the other instance".format(label)
    assert api_a.api_stop and api_b.api_stop, "both listeners ran and ended"
    return failed


def test_sigenergy_virtual_clock_drives_rate_limit_and_retry(my_predbat):
    """A virtual clock on the base drives the request interval and the command retry delay with no real waiting."""
    failed = False
    from sigenergy import SIGENERGY_COMMAND_RETRY_DELAY as retry_delay, SIGENERGY_MIN_REQUEST_INTERVAL as interval

    api = MockSigenergyAPI()
    clock = VirtualClock()
    api.access_token = "fake_token"
    api.token_expires_at = clock.mono + 10_000

    started = time.monotonic()
    with _api_clock(api, clock):
        # Two requests back to back: the second has to wait out the whole interval
        api._last_request_time = 0
        run_async_real(api._enforce_rate_limit())
        assert clock.sleeps == [], "no wait when the last request was long ago, got {}".format(clock.sleeps)
        run_async_real(api._enforce_rate_limit())
        assert clock.sleeps == [interval], "an immediate second request waits the full interval, got {}".format(clock.sleeps)
        # A request part way through the interval waits only for the remainder
        clock.mono += 2.5
        run_async_real(api._enforce_rate_limit())
        assert abs(clock.sleeps[-1] - (interval - 2.5)) < 1e-9, "only the remainder is waited, got {}".format(clock.sleeps)

        # A failing request retries after the command retry delay, each attempt also waiting out the interval
        clock.sleeps.clear()
        api._last_request_time = 0
        response = _make_mock_response(status=500, json_data={})
        with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(response)):
            result = run_async_real(api._request("GET", "/openapi/system", retries=3))
    elapsed = time.monotonic() - started

    assert result is None, "a request that keeps failing returns None"
    expected = [retry_delay, interval - retry_delay, retry_delay, interval - retry_delay]
    assert len(clock.sleeps) == len(expected) and all(abs(a - b) < 1e-9 for a, b in zip(clock.sleeps, expected)), "retry delay then the rest of the interval, twice: expected {}, got {}".format(expected, clock.sleeps)
    assert elapsed < 1.0, "the virtual clock means no real waiting, but {:.2f}s passed".format(elapsed)
    assert sum(clock.sleeps) > 2 * interval - 1e-9 and elapsed < sum(clock.sleeps), "more virtual time passed than real time"
    return failed


def test_sigenergy_wall_clock_jump_does_not_change_rate_limit(my_predbat):
    """The rate-limit wait follows the monotonic clock, so a wall-clock step either way leaves it unchanged."""
    failed = False
    from sigenergy import SIGENERGY_MIN_REQUEST_INTERVAL as interval

    api = MockSigenergyAPI()
    clock = VirtualClock()
    with _api_clock(api, clock):
        api._last_request_time = clock.monotonic()
        wall_before = api.wall_time()
        clock.jump_wall(-86_400)
        assert api.wall_time() == wall_before - 86_400, "the wall clock really did step back"
        run_async_real(api._enforce_rate_limit())
        assert clock.sleeps == [interval], "a backwards wall step leaves the wait at the full interval, got {}".format(clock.sleeps)

        clock.jump_wall(+7 * 86_400)
        run_async_real(api._enforce_rate_limit())
        assert clock.sleeps == [interval, interval], "a forwards wall step does not skip the wait, got {}".format(clock.sleeps)

        # And a wall step during the wait does not shorten the remainder of a part-elapsed interval
        clock.mono += 4.0
        clock.jump_wall(-3_600)
        run_async_real(api._enforce_rate_limit())
        assert abs(clock.sleeps[-1] - (interval - 4.0)) < 1e-9, "remainder measured on the monotonic clock, got {}".format(clock.sleeps)
    return failed


def test_sigenergy_listener_reconnect_reuses_own_factory(my_predbat):
    """After an MqttError the listener reconnects through the same instance's factory with identical TLS arguments."""
    failed = False
    from sigenergy import aiomqtt as sigenergy_aiomqtt

    api = _listener_api("keyR", "tokR", "broker-r.example", "SITE_R")
    other = _listener_api("keyO", "tokO", "broker-o.example", "SITE_O")
    record, other_record = _new_record(), _new_record()
    clock = InstantClock()

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, _recording_factory(record, stop_api=api, fail_enters=[sigenergy_aiomqtt.MqttError("broker dropped")])):
            with _api_mqtt_factory(other, _recording_factory(other_record)):
                with _api_clock(api, clock):
                    with patch("aiomqtt.Client", side_effect=AssertionError("the default aiomqtt.Client must not be built")):
                        run_async(api._mqtt_listener_loop())

    assert len(record["clients"]) == 2, "connected, failed, then reconnected through the same factory: {}".format(len(record["clients"]))
    first, second = record["clients"]
    assert first == second, "the reconnect uses identical arguments, got {} then {}".format(first, second)
    assert first["tls_context"] is second["tls_context"], "the same TLS context is reused"
    assert first["username"] == "keyR" and first["password"] == "tokR" and first["hostname"] == "broker-r.example", "its own connection details"
    assert other_record["clients"] == [], "the other instance's factory was never touched"
    # The reconnect delay after the error, the pause between cancelling and re-requesting the change push on
    # the second connection, then the delay after that connection ends, all on the instance's own clock
    assert clock.sleeps == [5, SIGENERGY_MQTT_RESUBSCRIBE_DELAY, 5], "sleeps went to the instance's own clock, got {}".format(clock.sleeps)
    assert any("MQTT error" in m and "broker dropped" in m for m in api.log_messages), "the error is logged"
    assert record["subscribed"], "the second connection subscribed"
    return failed


def test_sigenergy_listener_waits_out_login_cooldown(my_predbat):
    """With no token during a login cooldown the listener sleeps until the cooldown ends, never less than its reconnect delay."""
    failed = False
    for remaining, expected_wait in ((300, 300), (2, 5)):
        api = _listener_api("keyC", None, "broker-c.example", "SITE_C")
        api.token_expires_at = 0
        record = _new_record()
        clock = VirtualClock()
        api._auth_retry_at = clock.mono + remaining
        session = _ScriptedAuthSession([{"code": 0, "data": {"accessToken": "tok_after", "expiresIn": 43200}}])
        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()), patch("sigenergy.aiohttp.ClientSession", session):
            with _api_mqtt_factory(api, _recording_factory(record, stop_api=api)), _api_clock(api, clock):
                with patch("aiomqtt.Client", side_effect=AssertionError("the default aiomqtt.Client must not be built")):
                    run_async(api._mqtt_listener_loop())

        assert clock.sleeps and abs(clock.sleeps[0] - expected_wait) < 1e-9, "{}s of cooldown left: first sleep is {}s, got {}".format(remaining, expected_wait, clock.sleeps)
        assert any("token refresh failed" in m and "retrying in {}s".format(expected_wait) in m for m in api.log_messages), "{}s left: the warning names the {}s wait, got {}".format(remaining, expected_wait, api.log_messages)
        assert session.posts == 1, "{}s left: one login, made after the cooldown, got {}".format(remaining, session.posts)
        assert len(record["clients"]) == 1 and record["clients"][0]["password"] == "tok_after", "{}s left: connected once with the new token, got {}".format(remaining, record["clients"])
    return failed


def test_sigenergy_duplicate_command_window_ignores_wall_clock(my_predbat):
    """The 5 minute duplicate-command window follows the monotonic clock, not a wall clock that steps."""
    failed = False
    api = MockSigenergyAPI()
    clock = VirtualClock()
    api.access_token = "tok"
    api.token_expires_at = clock.mono + 100_000
    api._publish_mqtt = AsyncMock(return_value=True)

    def send():
        return run_async(api.send_battery_command("SIG1", SIGENERGY_ACTIVE_MODE_CHARGE, 30, charging_power_kw=3.0))

    with _api_clock(api, clock):
        assert send() is True and api._publish_mqtt.call_count == 1, "first command sent"
        first_start = api._publish_mqtt.call_args[0][1]["commands"][0]["startTime"]
        assert first_start == int(clock.wall), "startTime is still a wall-clock timestamp"
        clock.jump_wall(+3600)
        clock.mono += 10
        assert send() is True and api._publish_mqtt.call_count == 1, "a wall step forwards does not make the identical command look old"
        clock.jump_wall(-7200)
        clock.mono += 10
        assert send() is True and api._publish_mqtt.call_count == 1, "a wall step back does not extend or reset the window"
        clock.mono += 301
        assert send() is True and api._publish_mqtt.call_count == 2, "301s of monotonic time later, with the wall clock an hour back, the identical command is sent again"
    return failed


def test_sigenergy_mqtt_freshness_ignores_wall_clock(my_predbat):
    """MQTT freshness is aged on the monotonic clock: a wall clock stepping back cannot keep silent MQTT looking fresh."""
    failed = False
    from sigenergy import SIGENERGY_MQTT_FRESH_SECONDS as fresh_limit
    sid = "SIG001"
    api = MockSigenergyAPI()
    clock = VirtualClock()
    api.systems = {sid: {"deviceList": []}}
    api.current_mode = {sid: SIGENERGY_MODE_VPP}
    api.system_id_filter = {sid}
    task = MagicMock()
    task.done = MagicMock(return_value=False)
    api._mqtt_task = task
    api._manage_vpp_registration = AsyncMock(return_value=True)
    api.fetch_energy_flow = AsyncMock(return_value=True)
    api.fetch_inverter_realtime = AsyncMock(return_value=True)
    api.fetch_daily_summary = AsyncMock(return_value=True)
    api.fetch_history_totals = AsyncMock(return_value=True)
    api.publish_system_entities = AsyncMock()
    api.apply_controls = AsyncMock()
    api.mqtt_data_lag[sid] = 5
    with _api_clock(api, clock):
        api.last_mqtt_update[sid] = clock.wall
        api.last_mqtt_mono[sid] = clock.mono
        clock.mono += 60
        clock.wall += 60
        run_async(api.run(seconds=300, first=False))
        assert api.fetch_energy_flow.call_count == 0, "MQTT 60s old is fresh, so no REST poll"

        # The cache age (datetime based, not under test here) must not be what decides the next tick
        api.data_age.clear()
        # Wall clock jumps back an hour while MQTT has been silent past the limit
        clock.mono += fresh_limit
        clock.jump_wall(-3600)
        run_async(api.run(seconds=300, first=False))
        assert api.fetch_energy_flow.call_count == 1, "MQTT silent past the limit on the monotonic clock, so REST runs even though the wall clock says it is recent"
    return failed


def test_sigenergy_auth_retry_sleeps_on_the_clock(my_predbat):
    """Auth retries wait SIGENERGY_COMMAND_RETRY_DELAY on the base clock, once between each pair of attempts."""
    failed = False
    from sigenergy import SIGENERGY_COMMAND_RETRY_DELAY as retry_delay, SIGENERGY_MAX_RETRIES as max_retries

    async def bad_json(*args, **kwargs):
        raise ValueError("not json")

    def http_error_session():
        return _make_mock_session(_make_mock_response(status=500))

    def bad_json_session():
        response = _make_mock_response(status=200)
        response.json = bad_json
        return _make_mock_session(response)

    def raising_session(error):
        session = _make_mock_session(_make_mock_response(status=200))
        session.post = MagicMock(side_effect=error)
        return session

    cases = (
        ("HTTP error", http_error_session),
        ("undecodable body", bad_json_session),
        ("timeout", lambda: raising_session(asyncio.TimeoutError())),
        ("exception", lambda: raising_session(RuntimeError("boom"))),
    )
    started = time.monotonic()
    for label, make_session in cases:
        api = MockSigenergyAPI()
        clock = VirtualClock()
        with _api_clock(api, clock):
            with patch("sigenergy.aiohttp.ClientSession", return_value=make_session()):
                token = run_async_real(api.get_access_token())
        assert token is None, "{}: authentication that keeps failing gives no token".format(label)
        assert clock.sleeps == [retry_delay] * (max_retries - 1), "{}: a retry delay between attempts, got {}".format(label, clock.sleeps)
    assert time.monotonic() - started < 1.0, "no real waiting"
    return failed


def test_sigenergy_rate_limit_backoff_sleeps_on_the_clock(my_predbat):
    """A 1201 response backs off 15, 30, 60, 120 then 480 seconds on the base clock while retries remain."""
    failed = False
    from sigenergy import SIGENERGY_RATE_LIMIT_BACKOFF as backoff

    api = MockSigenergyAPI()
    clock = VirtualClock()
    api.access_token = "fake_token"
    api.token_expires_at = clock.mono + 100_000
    api._last_request_time = 0
    response = _make_mock_response(status=200, json_data={"code": 1201, "msg": "Access restriction", "data": {}})
    started = time.monotonic()
    with _api_clock(api, clock):
        with patch("sigenergy.aiohttp.ClientSession", return_value=_make_mock_session(response)):
            result = run_async_real(api._request("GET", "/openapi/system", retries=len(backoff) + 1))
    assert result is None, "a request throttled every time gives up"
    assert backoff == [15, 30, 60, 120, 480], "the backoff schedule this test expects"
    assert clock.sleeps == backoff, "each backoff waited on the base clock, got {}".format(clock.sleeps)
    assert time.monotonic() - started < 1.0, "no real waiting"
    return failed


def test_sigenergy_listener_cancel_while_sleeping(my_predbat):
    """Cancelling the listener while it sleeps between reconnects stops it and leaves no task running."""
    failed = False
    from sigenergy import aiomqtt as sigenergy_aiomqtt

    api = _listener_api("keyC", "tokC", "broker-c.example", "SITE_C")
    record = _new_record()

    class BlockingClock(InstantClock):
        """Clock whose sleep waits until cancelled, flagging when the sleeper has arrived."""

        def __init__(self):
            super().__init__()
            self.sleeping = asyncio.Event()

        async def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.sleeping.set()
            await asyncio.Event().wait()

    clock = BlockingClock()

    async def scenario():
        task = asyncio.ensure_future(api._mqtt_listener_loop())
        await asyncio.wait_for(clock.sleeping.wait(), timeout=5)
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=5)
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0)
        leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
        return task, leftover

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, _recording_factory(record, fail_enters=[sigenergy_aiomqtt.MqttError("down")])):
            with _api_clock(api, clock):
                task, leftover = run_async_real(scenario())
    assert task.done(), "the listener stopped after being cancelled"
    assert leftover == [], "no task left running, got {}".format(leftover)
    assert clock.sleeps == [5], "it was cancelled during its reconnect delay, got {}".format(clock.sleeps)
    assert len(record["clients"]) == 1, "it did not try to reconnect after the cancel"
    return failed


def test_sigenergy_cancel_during_subscription_reset(my_predbat):
    """Cancellation after cancelling the change push restores it before the MQTT connection closes."""
    api = _listener_api("keyC", "tokC", "broker-c.example", "SITE_C")
    record = _new_record()
    events = []

    class Client(RecordingMQTTClient):
        """Record the real listener's requests and connection close in order."""

        async def publish(self, topic, payload=None, qos=0, **kwargs):
            """Record every request while keeping the ordinary fake's payload evidence."""
            events.append(("publish", topic))
            await super().publish(topic, payload, qos, **kwargs)

        async def __aexit__(self, *args):
            """Record when the listener closes its connection."""
            events.append(("disconnect", None))

    class Clock(VirtualClock):
        """Pause the first resubscribe sleep and advance virtual time during recovery."""

        def __init__(self):
            """Start the observation event on this test's loop."""
            super().__init__()
            self.paused = asyncio.Event()

        async def sleep(self, seconds):
            """Expose the cancellation window, then let bounded recovery make progress."""
            if not self.sleeps:
                self.sleeps.append(seconds)
                self.paused.set()
                await asyncio.Event().wait()
            else:
                await super().sleep(seconds)

    clock = Clock()

    async def scenario():
        """Cancel the actual listener in its resubscribe pause and await all cleanup."""
        task = asyncio.create_task(api._mqtt_listener_loop())
        try:
            await asyncio.wait_for(clock.paused.wait(), timeout=1)
            assert events == [("publish", "openapi/unsubscription/change")], events
            task.cancel()
            await asyncio.wait_for(task, timeout=1)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()], "listener left a task running"

    with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
        with _api_mqtt_factory(api, lambda **kwargs: Client(kwargs, record)):
            with _api_clock(api, clock):
                run_async_real(scenario())
    assert events == [("publish", "openapi/unsubscription/change"), ("publish", "openapi/subscription/change"), ("disconnect", None)], events
    assert record["published"][0][1] == record["published"][1][1], "restore uses this connection's token and systems"
    assert len(record["clients"]) == 1, "shutdown never reconnects"
    assert len(clock.sleeps) == 2 and clock.sleeps[1] <= SIGENERGY_MQTT_RESUBSCRIBE_DELAY, clock.sleeps
    return False


def test_sigenergy_subscription_recovery_outcomes(my_predbat):
    """Interrupted setup restores only a pending change push; failures and timeouts finish without leaked tasks."""
    from sigenergy import aiomqtt as sigenergy_aiomqtt

    for failure in ("unsubscribe", "period", "alarm", "restore", "timeout"):
        api = _listener_api("keyC", "tokC", "broker-c.example", "SITE_C")
        record = _new_record()
        events = []
        clock = VirtualClock()

        class Client(RecordingMQTTClient):
            """Break the selected subscription step and record bounded restoration before close."""

            async def publish(self, topic, payload=None, qos=0, **kwargs):
                """Record the actual listener's request and simulate the selected broker failure."""
                await super().publish(topic, payload, qos, **kwargs)
                events.append(topic)
                if topic == "openapi/unsubscription/change" and failure in ("unsubscribe", "restore", "timeout"):
                    raise asyncio.CancelledError()
                if topic == "openapi/subscription/period" and failure == "period":
                    raise sigenergy_aiomqtt.MqttError("period failed")
                if topic == "openapi/subscription/alarm" and failure == "alarm":
                    raise sigenergy_aiomqtt.MqttError("alarm failed")
                if topic == "openapi/subscription/change" and failure == "restore":
                    raise sigenergy_aiomqtt.MqttError("secret-in-exception")
                if topic == "openapi/subscription/change" and failure == "timeout":
                    await asyncio.Event().wait()

            async def __aexit__(self, *args):
                """Close the connection and prevent any subsequent reconnect."""
                events.append("disconnect")
                api.api_stop = True

        async def scenario():
            """Run the provider listener and inspect cleanup before the runner can cancel stray tasks."""
            await api._mqtt_listener_loop()
            assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()], "cleanup leaked a task"

        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            with _api_mqtt_factory(api, lambda **kwargs: Client(kwargs, record)):
                with _api_clock(api, clock):
                    with patch("sigenergy.SIGENERGY_MQTT_RESUBSCRIBE_DELAY", 0.01):
                        with patch("sigenergy.SIGENERGY_MQTT_RESTORE_TIMEOUT", 0.01):
                            run_async_real(scenario())
        assert events[-1] == "disconnect", (failure, events)
        assert events.count("openapi/subscription/change") == 1, "{}: one change request, got {}".format(failure, events)
        assert len(record["clients"]) == 1, "{}: shutdown never creates a fresh client".format(failure)
        assert record["published"][0][1] == next(payload for topic, payload in record["published"] if topic == "openapi/subscription/change"), "restoration keeps the original payload"
        messages = "\n".join(api.log_messages)
        assert "secret-in-exception" not in messages, "cleanup must not log exception payloads"
        if failure in ("restore", "timeout"):
            assert "Change subscription restoration failed" in messages, (failure, messages)
        if failure == "alarm":
            assert events.count("openapi/subscription/alarm") == 1, "already restored change push is not requested again"
    return False


def test_sigenergy_final_waits_for_subscription_recovery(my_predbat):
    """Actual component shutdown waits out the remaining pause; a real timeout or second cancellation leaves no tasks."""
    for outcome in ("partial", "timeout", "second_cancel"):
        api = _listener_api("keyC", "tokC", "broker-c.example", "SITE_C")
        record = _new_record()
        delay = SIGENERGY_MQTT_RESUBSCRIBE_DELAY if outcome == "partial" else 0.01
        restoring = asyncio.Event()
        disconnected = []

        class Client(RecordingMQTTClient):
            """Expose a restoration that completes, hangs until timeout, or is cancelled again."""

            async def publish(self, topic, payload=None, qos=0, **kwargs):
                """Record requests and expose the restoration publish without contacting a broker."""
                await super().publish(topic, payload, qos, **kwargs)
                if topic == "openapi/subscription/change":
                    restoring.set()
                    if outcome != "partial":
                        await asyncio.Event().wait()

            async def __aexit__(self, *args):
                """Record disconnect after cleanup finishes or is explicitly interrupted."""
                disconnected.append(True)

        class Clock(VirtualClock):
            """Advance part of the first pause, then allow recovery to finish its remaining time."""

            def __init__(self):
                """Expose when the listener can safely be shut down."""
                super().__init__()
                self.paused = asyncio.Event()

            async def sleep(self, seconds):
                """Pause the initial reset after sixty per cent of its delay has elapsed."""
                if not self.sleeps:
                    self.sleeps.append(seconds)
                    self.mono += delay * 0.6
                    self.paused.set()
                    await asyncio.Event().wait()
                else:
                    await super().sleep(seconds)

        clock = Clock()

        async def scenario():
            """Use final() to issue the first real cancellation and await the listener's cleanup."""
            api._mqtt_task = asyncio.create_task(api._mqtt_listener_loop())
            closing = None
            try:
                await asyncio.wait_for(clock.paused.wait(), timeout=1)
                closing = asyncio.create_task(api.final())
                if outcome == "second_cancel":
                    await asyncio.wait_for(restoring.wait(), timeout=1)
                    api._mqtt_task.cancel()
                await asyncio.wait_for(closing, timeout=1)
            finally:
                tasks = [task for task in (closing, api._mqtt_task) if task is not None and not task.done()]
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            assert not [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()], "shutdown leaked a task"

        with patch("sigenergy.ssl.create_default_context", return_value=MagicMock()):
            with _api_mqtt_factory(api, lambda **kwargs: Client(kwargs, record)):
                with _api_clock(api, clock):
                    with patch("sigenergy.SIGENERGY_MQTT_RESUBSCRIBE_DELAY", delay):
                        with patch("sigenergy.SIGENERGY_MQTT_RESTORE_TIMEOUT", 0.01 if outcome == "timeout" else 5):
                            run_async_real(scenario())
        assert restoring.is_set(), "shutdown attempted the change subscription restore"
        assert disconnected == [True], "final() awaited the listener and its connection close"
        assert len(clock.sleeps) == 2 and abs(clock.sleeps[1] - delay * 0.4) < 0.000001, clock.sleeps
        assert len(record["clients"]) == 1, "shutdown did not reconnect"
        messages = "\n".join(api.log_messages)
        if outcome == "timeout":
            assert "restoration failed (TimeoutError)" in messages, messages
        elif outcome == "second_cancel":
            assert "restoration cancelled" in messages, messages
        else:
            assert "restoration failed" not in messages and "restoration cancelled" not in messages, messages
    return False


def test_sigenergy_run_unbound_controls_send_nothing(my_predbat):
    """With automatic off and no inverter control arg naming the component's entities, run() sends no command (GH#4894).

    Unbound, the controls sit at their defaults (export enable off), so apply_controls() would send
    self-consumption every minute and override whatever else drives the plant, while Predbat's plan
    writes land somewhere else entirely. Binding one control entity, or automatic on, sends commands again.
    """
    failed = False
    sid = "SIG001"

    def _make_api(automatic=False, args=None):
        """Build an API in VPP mode with default controls, ready for a non-first run()."""
        api = _make_api_with_system(sid)
        api.automatic = automatic
        api.args.update(args or {})
        api.current_mode[sid] = SIGENERGY_MODE_VPP
        api.system_id_filter = {sid}
        task = MagicMock()
        task.done = MagicMock(return_value=False)
        api._mqtt_task = task
        api._manage_vpp_registration = AsyncMock(return_value=True)
        api.fetch_energy_flow = AsyncMock(return_value=True)
        api.fetch_inverter_realtime = AsyncMock(return_value=True)
        api.fetch_daily_summary = AsyncMock(return_value=True)
        api.fetch_history_totals = AsyncMock(return_value=True)
        api.publish_system_entities = AsyncMock()
        api.get_access_token = AsyncMock(return_value="tok")
        run_async(api.fetch_controls(sid))
        return api

    def _commands(api):
        """MQTT battery commands published so far."""
        return [payload for topic, payload in getattr(api, "mqtt_publishes", []) if "command" in topic]

    def _warnings(api):
        """Unbound-controls warnings logged so far."""
        return [m for m in api.log_messages if "no inverter control in apps.yaml uses its control entities" in m]

    # Unbound: Predbat's export window went to the local entities, never to the component
    api = _make_api(args={"scheduled_discharge_enable": ["switch.sigen_plant_remote_ems"], "discharge_start_time": ["select.predbat_SIG_0_discharge_start_time"]})
    run_async(api.run(seconds=60, first=False))
    run_async(api.run(seconds=120, first=False))
    if _commands(api):
        print("ERROR: unbound controls must send no command, got {}".format(_commands(api)))
        failed = True
    if len(_warnings(api)) != 1:
        print("ERROR: expected one unbound-controls warning across two runs, got {}".format(_warnings(api)))
        failed = True

    slug = api._system_slug(sid)

    # The reserve is read-only on Sigenergy, so naming only it does not carry the plan
    api = _make_api(args={"reserve": ["number.predbat_sigenergy_{}_reserve".format(slug)]})
    run_async(api.run(seconds=60, first=False))
    if _commands(api) or len(_warnings(api)) != 1:
        print("ERROR: a reserve-only binding must count as unbound, got commands {} warnings {}".format(_commands(api), _warnings(api)))
        failed = True

    # Bound by hand: one control entity named in apps.yaml is enough
    api = _make_api(args={"scheduled_discharge_enable": ["switch.predbat_sigenergy_{}_export_enable".format(slug)]})
    run_async(api.run(seconds=60, first=False))
    if not _commands(api):
        print("ERROR: a bound control entity must let commands through")
        failed = True
    if _warnings(api):
        print("ERROR: bound controls must not warn, got {}".format(_warnings(api)))
        failed = True

    # automatic on: automatic_config() binds them, so nothing in apps.yaml is needed
    api = _make_api(automatic=True)
    run_async(api.run(seconds=60, first=False))
    if not _commands(api):
        print("ERROR: automatic on must let commands through")
        failed = True

    return failed


# ---------------------------------------------------------------------------
# Coverage batch helpers
# ---------------------------------------------------------------------------


class _QueueClock:
    """A monotonic clock that hands out queued readings in order, repeating the last one."""

    def __init__(self, readings, wall=0.0):
        """Queue the readings; the wall clock is fixed."""
        self._readings = list(readings)
        self._wall = wall
        self.sleeps = []

    def monotonic(self):
        """Return the next queued reading, or the last one once they run out."""
        if len(self._readings) > 1:
            return self._readings.pop(0)
        return self._readings[0]

    def time(self):
        """Return the fixed wall reading."""
        return self._wall

    async def sleep(self, seconds):
        """Record the request and yield once, without waiting."""
        self.sleeps.append(seconds)
        await asyncio.sleep(0)


class _FixedNow:
    """A datetime stand-in whose now() returns a fixed instant, so window maths is deterministic."""

    fixed = None

    @classmethod
    def now(cls, tz=None):
        """Return the fixed instant, ignoring the timezone argument."""
        return cls.fixed


class FakeMqttMessage:
    """A minimal MQTT message for the scripted listener tests."""

    def __init__(self, topic, payload):
        """Store the topic and payload."""
        self.topic = topic
        self.payload = payload


class ScriptedMqttClient(RecordingMQTTClient):
    """A RecordingMQTTClient whose message stream yields a fixed script, then stops the listener."""

    def __init__(self, kwargs, record, api, messages, pre_stop=False):
        """Store the script; pre_stop stops the listener before the first message is delivered."""
        super().__init__(kwargs, record)
        self.api = api
        self.script = list(messages)
        self.pre_stop = pre_stop

    @property
    def messages(self):
        """An async iterator over the script that sets api_stop when it ends."""
        api = self.api
        script = self.script
        pre_stop = self.pre_stop

        class _Scripted:
            """Yields the scripted messages in order, then stops the listener."""

            def __init__(self):
                """Start at the first scripted message."""
                self.index = 0

            def __aiter__(self):
                """Return self."""
                return self

            async def __anext__(self):
                """Yield the next scripted message; pre_stop stops the listener on the first call."""
                if pre_stop and self.index == 0:
                    api.api_stop = True
                if self.index >= len(script):
                    api.api_stop = True
                    raise StopAsyncIteration
                message = script[self.index]
                self.index += 1
                return message

        return _Scripted()


class _BlockingScanClient(RecordingMQTTClient):
    """A scan client whose message stream never ends, so the listen window must time out."""

    @property
    def messages(self):
        """An async iterator that sleeps forever; the listen window cancels it."""

        class _Forever:
            """Yields nothing."""

            def __aiter__(self):
                """Return self."""
                return self

            async def __anext__(self):
                """Sleep forever; cancelled when the listen window closes."""
                await asyncio.sleep(3600)
                raise StopAsyncIteration

        return _Forever()


class _AgelessStorage:
    """A storage fake that holds data but cannot say how old it is."""

    def __init__(self):
        """Start empty."""
        self.data = {}

    async def save(self, module, filename, data, format="yaml", expiry=None):
        """Store data under (module, filename)."""
        self.data[(module, filename)] = data
        return True

    async def load(self, module, filename):
        """Return the stored data, or None."""
        return self.data.get((module, filename))

    async def age(self, module, filename):
        """The age is always unknown."""
        return None


class _BrokenJson:
    """An MQTT properties object whose json() raises, standing in for an undecodable payload."""

    def json(self):
        """Raise, as a broken decoder would."""
        raise ValueError("no decoder")

    def __str__(self):
        """A readable fallback rendering."""
        return "<undecodable>"


# ---------------------------------------------------------------------------
# Coverage batch tests
# ---------------------------------------------------------------------------


def test_sigenergy_request_method_and_auth_401_paths(my_predbat):
    """_request dispatches PUT, refuses an unknown method, refuses an undecodable body and gives up after a 401 re-login loop."""
    failed = False

    # PUT dispatch reaches the session and the response body comes back
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": {"ok": True}}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api._request("PUT", "/openapi/test", json_data={"a": 1}))
    assert result == {"ok": True}, "PUT response returned, got {}".format(result)
    assert mock_session.put.call_count == 1, "session.put used once, got {}".format(mock_session.put.call_count)
    assert mock_session.put.call_args[0][0].endswith("/openapi/test"), "PUT url carries the path"

    # Unknown method: refused without a session call
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": None}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api._request("DELETE", "/openapi/test"))
    assert result is None, "unknown method returns None, got {}".format(result)
    assert any("Unknown HTTP method DELETE" in m for m in api.log_messages), "unknown method logged"
    assert mock_session.get.call_count == 0 and mock_session.post.call_count == 0, "no request reached the session"

    # Undecodable body: refused on the first attempt
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_resp = _make_mock_response(200, {})

    async def _raise_json(*args, **kwargs):
        """Raise, as an undecodable body would."""
        raise ValueError("undecodable body")

    mock_resp.json = _raise_json
    mock_session = _make_mock_session(mock_resp)
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api._request("GET", "/openapi/test"))
    assert result is None, "undecodable body returns None, got {}".format(result)
    assert any("Failed to decode response from /openapi/test" in m for m in api.log_messages), "decode failure logged"

    # 401 with a cached api-key token: the token is dropped, re-login retries to the limit and gives up
    api = MockSigenergyAPI()
    api.access_token = "stale-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(401, {"code": 0, "data": {}}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api._request("GET", "/openapi/test"))
    assert result is None, "401 after the re-login loop returns None, got {}".format(result)
    assert api.access_token is None, "the refused token is dropped"
    assert any("401 Unauthorised" in m for m in api.log_messages), "401 logged"
    assert any("Auth request returned HTTP 401 (attempt {}/{})".format(SIGENERGY_MAX_RETRIES, SIGENERGY_MAX_RETRIES) in m for m in api.log_messages), "login retried to the limit"
    return failed


def test_sigenergy_request_connection_failures(my_predbat):
    """_request retries a timeout and a plain exception through the full retry count, then returns None."""
    failed = False

    class _TimeoutSession:
        """A session whose context entry always times out, as a dead endpoint would."""

        async def __aenter__(self):
            """Fail the connection attempt."""
            raise asyncio.TimeoutError()

        async def __aexit__(self, *args):
            """Never reached."""
            return False

    class _BoomSession:
        """A session whose context entry raises a plain exception, as a reset connection would."""

        async def __aenter__(self):
            """Fail the connection attempt."""
            raise ValueError("connection reset")

        async def __aexit__(self, *args):
            """Never reached."""
            return False

    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    with patch("sigenergy.aiohttp.ClientSession", return_value=_TimeoutSession()):
        result = run_async(api._request("GET", "/openapi/test"))
    assert result is None, "timeout exhausts the retries, got {}".format(result)
    assert sum(1 for m in api.log_messages if "Timeout on GET /openapi/test" in m) == SIGENERGY_MAX_RETRIES, "one timeout warning per attempt"

    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    with patch("sigenergy.aiohttp.ClientSession", return_value=_BoomSession()):
        result = run_async(api._request("GET", "/openapi/test"))
    assert result is None, "exception exhausts the retries, got {}".format(result)
    assert sum(1 for m in api.log_messages if "Exception on GET /openapi/test: connection reset" in m) == SIGENERGY_MAX_RETRIES, "one exception warning per attempt"
    return failed


def test_sigenergy_fetch_system_list_malformed_shapes(my_predbat):
    """fetch_system_list refuses malformed shapes and tolerates a data field double-encoded as JSON."""
    failed = False
    # No data at all: warned, None
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api._request = AsyncMock(return_value=None)
    result = run_async(api.fetch_system_list())
    assert result is None, "a failed request returns None, got {}".format(result)
    assert any("Failed to fetch system list" in m for m in api.log_messages), "failure logged"

    # data is an undecodable string: _request leaves it as a string and fetch_system_list refuses it
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": "not-json"}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.fetch_system_list())
    assert result is None, "an undecodable string is refused, got {}".format(result)
    assert any("Failed to parse system list JSON string" in m for m in api.log_messages), "parse failure logged"

    # data is a double-encoded JSON string: decoded, matched and stored
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": json.dumps({"list": [{"systemId": "SIG001", "systemName": "My System"}]})}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.fetch_system_list())
    assert result is True, "double-encoded data decoded, got {}".format(result)
    assert "SIG001" in api.systems, "system stored"

    # A non-list payload shape is refused
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api._request = AsyncMock(return_value={"list": 42})
    result = run_async(api.fetch_system_list())
    assert result is None, "a non-list shape is refused, got {}".format(result)
    assert any("Unexpected system list format" in m for m in api.log_messages), "shape refusal logged"

    # Entries without a systemId are skipped; a filter that matches nothing is refused
    api = MockSigenergyAPI()
    api.system_id_filter = {"SIG001"}
    api._request = AsyncMock(return_value=[{"systemName": "no id"}, {"systemId": "SIG001"}])
    result = run_async(api.fetch_system_list())
    assert result is True and list(api.systems) == ["SIG001"], "the id-less entry skipped, got {}".format(api.systems)
    assert any("Found system SIG001" in m for m in api.log_messages), "match logged"

    api = MockSigenergyAPI()
    api.system_id_filter = {"OTHER"}
    api._request = AsyncMock(return_value=[{"systemId": "SIG001"}])
    result = run_async(api.fetch_system_list())
    assert result is False, "no match returns False, got {}".format(result)
    assert any("No matching systems found" in m for m in api.log_messages), "no-match logged"
    return failed


def test_sigenergy_login_token_data_string(my_predbat):
    """_login_with_key accepts a data field double-encoded as a JSON string, and refuses an undecodable one."""
    failed = False
    # Double-encoded token data parses
    api = MockSigenergyAPI()
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": json.dumps({"accessToken": "tok-from-string", "expiresIn": 43200})}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        token = run_async(api.get_access_token())
    assert token == "tok-from-string", "string token data parsed, got {}".format(token)
    assert api.access_token == "tok-from-string", "token cached"
    assert api.token_expires_at > 0, "expiry recorded"

    # Undecodable token data is refused
    api = MockSigenergyAPI()
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": "not-json"}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        token = run_async(api.get_access_token())
    assert token is None, "undecodable token data refused, got {}".format(token)
    assert any("Failed to parse token data JSON" in m for m in api.log_messages), "parse failure logged"
    return failed


def test_sigenergy_initialize_import_guards_and_missing_secret(my_predbat):
    """initialize refuses to build without aiohttp or aiomqtt, and warns when the app secret is missing."""
    failed = False
    with patch("sigenergy.HAS_AIOHTTP", False):
        try:
            MockSigenergyAPI()
            assert False, "missing aiohttp must raise ImportError"
        except ImportError as e:
            assert "aiohttp" in str(e), "ImportError names aiohttp, got {}".format(e)
    with patch("sigenergy.HAS_AIOMQTT", False):
        try:
            MockSigenergyAPI()
            assert False, "missing aiomqtt must raise ImportError"
        except ImportError as e:
            assert "aiomqtt" in str(e), "ImportError names aiomqtt, got {}".format(e)

    api = MockSigenergyAPI()
    api.log_messages = []
    api.initialize(app_key="k", app_secret="", system_id=None, automatic=False, enable_controls=True, mqtt_host="mqtt.invalid")
    assert any("sigenergy_app_secret is not set" in m for m in api.log_messages), "missing secret warned"
    return failed


def test_sigenergy_auth_double_check_under_lock(my_predbat):
    """get_access_token and _get_oauth_token re-check the token under the lock, so a clock that moves backwards does not trigger a second login."""
    failed = False
    expires = 9_999_999_999

    # api-key mode: the first reading is exactly at the expiry boundary, the second inside the buffer
    api = MockSigenergyAPI()
    api.auth_method = "api_key"
    api.access_token = "held-token"
    api.token_expires_at = expires
    clock = _QueueClock([expires - SIGENERGY_TOKEN_EXPIRY_BUFFER, expires - SIGENERGY_TOKEN_EXPIRY_BUFFER - 1])
    with _api_clock(api, clock):
        with patch("sigenergy.aiohttp.ClientSession", side_effect=AssertionError("no login may be attempted")):
            token = run_async(api.get_access_token())
    assert token == "held-token", "the held token survives the boundary, got {}".format(token)

    # oauth mode: the cooldown starts exactly at the first reading, then the clock moves back inside it
    api = MockSigenergyAPI()
    api.auth_method = "oauth"
    api.access_token = "oauth-token"
    api.token_expires_at = expires
    api._oauth_rejected_token = None
    api._auth_retry_at = 5000.0
    clock = _QueueClock([5000.0, 4999.0])
    with _api_clock(api, clock):
        with patch("sigenergy.aiohttp.ClientSession", side_effect=AssertionError("no login may be attempted")):
            token = run_async(api.get_access_token())
    assert token == "oauth-token", "the usable oauth token is handed out under cooldown, got {}".format(token)
    return failed


def test_sigenergy_fetch_device_list_shapes(my_predbat):
    """fetch_device_list refuses a scalar and an empty payload, and decodes per-device attrMap strings."""
    failed = False
    # Scalar payload: refused
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=42)
    result = run_async(api.fetch_device_list("SIG001"))
    assert result is False, "a scalar payload is refused, got {}".format(result)
    assert any("Unexpected device list format for SIG001" in m for m in api.log_messages), "shape refusal logged"

    # Empty payload: not a confirmation
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=[])
    result = run_async(api.fetch_device_list("SIG001"))
    assert result is False, "an empty payload is refused, got {}".format(result)
    assert any("Device list for SIG001 is empty" in m for m in api.log_messages), "empty logged"

    # attrMap strings are decoded; an undecodable one is left alone
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=[{"deviceType": "Inverter", "serialNumber": "INV1", "attrMap": json.dumps({"soc": 50})}, {"deviceType": "Battery", "attrMap": "not-json"}])
    result = run_async(api.fetch_device_list("SIG001"))
    assert result is True, "the list is stored, got {}".format(result)
    devices = api.devices["SIG001"]
    assert devices[0]["attrMap"] == {"soc": 50}, "attrMap decoded, got {}".format(devices[0]["attrMap"])
    assert devices[1]["attrMap"] == "not-json", "an undecodable attrMap is left as-is"

    # A list whose items are themselves JSON strings: _request decodes each item, and an
    # undecodable item is left as a string without crashing the caller
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": ["not-json", json.dumps({"deviceType": "Inverter", "serialNumber": "INV2", "attrMap": json.dumps({"soc": 42})})]}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.fetch_device_list("SIG001"))
    assert result is True, "the string-item list is stored, got {}".format(result)
    devices = api.devices["SIG001"]
    assert devices[0] == "not-json", "the undecodable string item is left alone, got {}".format(devices[0])
    assert devices[1]["attrMap"] == {"soc": 42}, "the string item decoded, got {}".format(devices[1])
    return failed


def test_sigenergy_fetch_inverter_realtime_failure_and_string_rt(my_predbat):
    """fetch_inverter_realtime refuses a missing serial and a failed request, and parses a realTimeInfo double-encoded as a string."""
    failed = False
    # No inverter device: refused without a request
    api = MockSigenergyAPI()
    result = run_async(api.fetch_inverter_realtime("SIG001"))
    assert result is False, "a missing serial is refused, got {}".format(result)
    assert any("No inverter device found for system SIG001" in m for m in api.log_messages), "missing serial logged"

    # Failed request: refused
    api = MockSigenergyAPI()
    api.devices["SIG001"] = [{"deviceType": "Inverter", "serialNumber": "INV1"}]
    api._request = AsyncMock(return_value=None)
    result = run_async(api.fetch_inverter_realtime("SIG001"))
    assert result is False, "a failed request is refused, got {}".format(result)
    assert any("Failed to fetch inverter realtime info for SIG001" in m for m in api.log_messages), "failure logged"

    # realTimeInfo double-encoded as a string: parsed into the energy flow
    api = MockSigenergyAPI()
    api.devices["SIG001"] = [{"deviceType": "Inverter", "serialNumber": "INV1"}]
    api._request = AsyncMock(return_value={"realTimeInfo": json.dumps({"batSoc": 55, "batPower": 3.0})})
    result = run_async(api.fetch_inverter_realtime("SIG001"))
    assert result is True, "the string realTimeInfo is parsed, got {}".format(result)
    assert api.energy_flow["SIG001"]["batterySoc"] == 55, "SOC stored, got {}".format(api.energy_flow.get("SIG001"))
    assert api.energy_flow["SIG001"]["batteryPower"] == 3.0, "battery power stored"
    return failed


def test_sigenergy_fetch_energy_flow_failure(my_predbat):
    """fetch_energy_flow refuses a failed request."""
    failed = False
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=None)
    result = run_async(api.fetch_energy_flow("SIG001"))
    assert result is False, "a failed request is refused, got {}".format(result)
    assert any("Failed to fetch energy flow for SIG001" in m for m in api.log_messages), "failure logged"
    return failed


def test_sigenergy_fetch_daily_summary(my_predbat):
    """fetch_daily_summary stores the summary and refuses a failed request."""
    failed = False
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value={"dailyPowerGeneration": 5.5})
    result = run_async(api.fetch_daily_summary("SIG001"))
    assert result is True, "the summary is stored, got {}".format(result)
    assert api.daily_summary["SIG001"] == {"dailyPowerGeneration": 5.5}, "summary stored"

    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=None)
    result = run_async(api.fetch_daily_summary("SIG001"))
    assert result is False, "a failed request is refused, got {}".format(result)
    assert any("Failed to fetch summary for SIG001" in m for m in api.log_messages), "failure logged"
    return failed


def test_sigenergy_fetch_current_mode(my_predbat):
    """fetch_current_mode stores the operating mode and refuses a failed request."""
    failed = False
    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value={"energyStorageOperationMode": SIGENERGY_MODE_VPP})
    result = run_async(api.fetch_current_mode("SIG001"))
    assert result is True, "the mode is stored, got {}".format(result)
    assert api.current_mode["SIG001"] == SIGENERGY_MODE_VPP, "mode stored"
    assert any("current operating mode" in m for m in api.log_messages), "mode logged"

    api = MockSigenergyAPI()
    api._request = AsyncMock(return_value=None)
    result = run_async(api.fetch_current_mode("SIG001"))
    assert result is False, "a failed request is refused, got {}".format(result)
    return failed


def test_sigenergy_set_operating_mode_no_token(my_predbat):
    """set_operating_mode refuses an unknown mode int and gives up when no token can be had."""
    failed = False
    api = MockSigenergyAPI()
    result = run_async(api.set_operating_mode("SIG001", 999))
    assert result is False, "an unknown mode is refused, got {}".format(result)
    assert any("Unknown operating mode int 999" in m for m in api.log_messages), "unknown mode logged"

    api = MockSigenergyAPI()
    api._auth_retry_at = 9_999_999_999  # a login cooldown is running and no token is held
    result = run_async(api.set_operating_mode("SIG001", SIGENERGY_MODE_VPP))
    assert result is False, "a missing token is refused, got {}".format(result)
    assert any("No access token for MQTT mode switch" in m for m in api.log_messages), "missing token logged"
    return failed


def test_sigenergy_onboard_firmware_permission_and_success(my_predbat):
    """onboard_systems maps the firmware-no-VPP and no-permission codes, and accepts a successful onboard."""
    failed = False
    for code, expected_status, expected_log in (
        (SIGENERGY_CODE_SOFTWARE_NO_VPP, "firmware_no_vpp", "firmware does not support VPP"),
        (SIGENERGY_CODE_NO_PERMISSION_STATION, "no_permission", "no permission for system"),
        (SIGENERGY_CODE_STATION_NOT_PERMITTED, "no_permission", "no permission for system"),
    ):
        api = MockSigenergyAPI()
        api.access_token = "held-token"
        api.token_expires_at = 9_999_999_999
        mock_session = _make_mock_session(_make_mock_response(200, {"code": code, "msg": "rejected", "data": None}))
        with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
            result = run_async(api.onboard_systems(["SIG001"]))
        assert result is False, "code {} refused, got {}".format(code, result)
        assert api.onboard_status["SIG001"] == expected_status, "code {} status {}, got {}".format(code, expected_status, api.onboard_status)
        assert any(expected_log in m for m in api.log_messages), "code {} logged".format(code)

    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": [{"result": True, "systemId": "SIG001"}]}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.onboard_systems(["SIG001"]))
    assert result is True, "the accepted onboard returns True, got {}".format(result)
    assert any("Onboard accepted" in m for m in api.log_messages), "acceptance logged"
    return failed


def test_sigenergy_offboard_systems(my_predbat):
    """offboard_systems returns the per-system results and refuses a failed request."""
    failed = False
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": [{"result": True, "systemId": "SIG001"}]}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.offboard_systems(["SIG001"]))
    assert result == [{"result": True, "systemId": "SIG001"}], "the results come back, got {}".format(result)
    assert any("Offboard completed" in m for m in api.log_messages), "completion logged"

    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 1502, "msg": "rejected", "data": None}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.offboard_systems(["SIG001"]))
    assert result is None, "a failed offboard returns None, got {}".format(result)
    assert any("Offboard request failed" in m for m in api.log_messages), "failure logged"

    # A single system ID as a string is coerced to a list
    api = MockSigenergyAPI()
    api.access_token = "held-token"
    api.token_expires_at = 9_999_999_999
    mock_session = _make_mock_session(_make_mock_response(200, {"code": 0, "data": [{"result": True, "systemId": "SIG001"}]}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=mock_session):
        result = run_async(api.offboard_systems("SIG001"))
    assert result == [{"result": True, "systemId": "SIG001"}], "the string is coerced, got {}".format(result)
    assert any("Offboarding systems: ['SIG001']" in m for m in api.log_messages), "the string was coerced to a list"
    return failed


def test_sigenergy_build_tls_context_ca_and_mtls(my_predbat):
    """_build_tls_context loads the CA bundle, relaxes the verify flags, writes temporary files for mutual TLS and caches the context."""
    failed = False
    api = MockSigenergyAPI()
    api.ca_cert = "CA-PEM"
    api.client_cert = "CERT-PEM"
    api.client_key = "KEY-PEM"
    fake_context = MagicMock()
    with patch("sigenergy.ssl.create_default_context", return_value=fake_context) as mock_factory:
        context = api._build_tls_context()
    assert context is fake_context, "the context is returned"
    assert mock_factory.call_count == 1, "the default context is built once"
    assert fake_context.load_verify_locations.call_args.kwargs["cadata"] == "CA-PEM", "the CA bundle is loaded"
    assert fake_context.verify_flags == ssl.VERIFY_DEFAULT, "the verify flags are relaxed"
    assert fake_context.load_cert_chain.call_count == 1, "the client chain is loaded"
    cert_path = fake_context.load_cert_chain.call_args.kwargs["certfile"]
    key_path = fake_context.load_cert_chain.call_args.kwargs["keyfile"]
    assert not os.path.exists(cert_path) and not os.path.exists(key_path), "the temporary PEM files are removed"
    assert api._tls_context is fake_context, "the context is cached"
    with patch("sigenergy.ssl.create_default_context") as mock_factory2:
        assert api._build_tls_context() is fake_context, "the cached context is reused"
        assert mock_factory2.call_count == 0, "no second context is built"

    # No CA configured: the system trust store is used, with no verify-locations or cert-chain calls
    api = MockSigenergyAPI()
    default_context = MagicMock()
    with patch("sigenergy.ssl.create_default_context", return_value=default_context):
        context = api._build_tls_context()
    assert context is default_context, "the default context is used"
    assert default_context.load_verify_locations.call_count == 0, "no CA bundle to load"
    assert default_context.load_cert_chain.call_count == 0, "no client chain to load"
    return failed


def test_sigenergy_mqtt_topic_scan_no_token_and_timeout(my_predbat):
    """mqtt_topic_scan reports a missing token without connecting, and a zero-length listen window times out cleanly."""
    failed = False
    # No token: refused before any client is built
    api = MockSigenergyAPI()
    api._auth_retry_at = 9_999_999_999  # a login cooldown is running
    record = _new_record()
    with _api_mqtt_factory(api, lambda **kwargs: RecordingMQTTClient(kwargs, record)):
        report = run_async(api.mqtt_topic_scan(["SIG001"], listen_seconds=0))
    assert report["connected"] is False, "never connected"
    assert report["error"] == "no access token - REST authentication failed", "the error names the missing token, got {}".format(report["error"])
    assert record["clients"] == [], "no client was built"

    # A zero-length listen window: connected, subscribed and published, but the window times out at once
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    record = _new_record()
    with _api_mqtt_factory(api, lambda **kwargs: _BlockingScanClient(kwargs, record)):
        report = run_async(api.mqtt_topic_scan(["SIG001"], listen_seconds=0))
    assert report["connected"] is True, "the scan connected"
    assert report["messages"] == [], "nothing was collected"
    assert report["topics"] == {}, "no topics"
    assert len(record["clients"]) == 1, "one client was built"
    assert len(record["published"]) == 3, "the three subscription requests were published, got {}".format(record["published"])
    return failed


def test_sigenergy_mqtt_properties_text_undecodable(my_predbat):
    """_mqtt_properties_text falls back to str() when the properties object cannot be decoded."""
    failed = False
    assert _mqtt_properties_text(None) == "", "None renders empty"
    assert _mqtt_properties_text(_BrokenJson()) == "<undecodable>", "an undecodable object falls back to str()"
    return failed


def test_sigenergy_handle_mqtt_change_unknown_system(my_predbat):
    """_handle_mqtt_change creates the system record on the fly when a change arrives for a system it does not know."""
    failed = False
    api = MockSigenergyAPI()
    api._handle_mqtt_change("SIG999", {"batteryRatedCapabilityWh": "27120.0", "backupCutOffSOC%": "16.0", "dischargeCutOffSOC%": "8.0"})
    assert api.systems.get("SIG999") == {"batteryCapacity": 27.12}, "the system record is created, got {}".format(api.systems)
    assert api.device_cutoffs.get("SIG999") == {"backup": 16.0, "discharge": 8.0}, "the cut-offs are stored"
    assert api.controls.get("SIG999", {}).get("reserve") == 8.0, "the reserve is stored"
    return failed


def test_sigenergy_mqtt_listener_without_aiomqtt(my_predbat):
    """The MQTT listener refuses to start when aiomqtt is missing."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    record = _new_record()
    with patch("sigenergy.HAS_AIOMQTT", False):
        with _api_mqtt_factory(api, lambda **kwargs: RecordingMQTTClient(kwargs, record)):
            run_async(api._mqtt_listener_loop())
    assert any("aiomqtt is not installed" in m for m in api.log_messages), "the guard logged"
    assert record["clients"] == [], "no client was built"
    return failed


def test_sigenergy_mqtt_listener_message_shapes(my_predbat):
    """The listener skips a short topic, warns on a non-JSON payload and dispatches a valid change; an empty system list is refreshed and a pre-stop message ends the loop."""
    failed = False
    # Run 1: a valid change message is dispatched; the short topic and the non-JSON payload are skipped
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.api_started = True
    record = _new_record()
    messages = [
        FakeMqttMessage("openapi/period", b"{}"),
        FakeMqttMessage("openapi/change/keyA/SIG001", b"not-json"),
        FakeMqttMessage("openapi/change/keyA/SIG001", json.dumps([{"systemId": "SIG001", "value": {"batteryRatedCapabilityWh": "27120.0", "backupCutOffSOC%": "16.0", "dischargeCutOffSOC%": "8.0"}}]).encode()),
        FakeMqttMessage("openapi/alarm/keyA/SIG001", json.dumps([{"systemId": "SIG001", "value": {"alarmCode": 7}}]).encode()),
    ]
    with _api_mqtt_factory(api, lambda **kwargs: ScriptedMqttClient(kwargs, record, api, messages)):
        run_async(api._mqtt_listener_loop())
    assert len(record["subscribed"]) == 3, "the three topics were subscribed, got {}".format(record["subscribed"])
    assert api.systems["SIG001"]["batteryCapacity"] == 27.12, "the change was applied, got {}".format(api.systems)
    assert "switch.predbat_sigenergy_sig001_charge_enable" in api.dashboard_items, "the controls were published"
    assert any("MQTT non-JSON payload" in m for m in api.log_messages), "the non-JSON payload was warned about"
    assert any("MQTT alarm for system SIG001" in m for m in api.log_messages), "the alarm was dispatched"
    assert any("MQTT listener stopped" in m for m in api.log_messages), "the listener stopped cleanly"

    # Run 2: no systems yet - the list is refreshed from the empty state and the pre-stop message ends the loop
    api = _listener_api("keyB", "tokB", "broker-b.example", "SIG002")
    api.systems = {}
    record = _new_record()
    messages = [FakeMqttMessage("openapi/change/keyB/SIG002", b"{}")]
    with _api_mqtt_factory(api, lambda **kwargs: ScriptedMqttClient(kwargs, record, api, messages, pre_stop=True)):
        run_async(api._mqtt_listener_loop())
    assert record["subscribed"] == [], "nothing to subscribe to with no systems"
    assert api.api_stop is True, "the loop stopped"
    assert any("MQTT listener stopped" in m for m in api.log_messages), "the listener stopped cleanly"
    return failed


def test_sigenergy_mqtt_listener_unexpected_error_reconnects(my_predbat):
    """A broker error on connect is logged and the listener reconnects with a fresh client."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    record = _new_record()
    with _api_mqtt_factory(api, _recording_factory(record, stop_api=api, fail_enters=[RuntimeError("broker down")])):
        run_async(api._mqtt_listener_loop())
    assert len(record["clients"]) == 2, "the listener reconnected once, got {}".format(len(record["clients"]))
    assert any("MQTT unexpected error (RuntimeError): broker down" in m for m in api.log_messages), "the broker error was logged"
    assert any("MQTT listener stopped" in m for m in api.log_messages), "the listener stopped cleanly"
    return failed


def test_sigenergy_publish_system_entities_last_mqtt_update(my_predbat):
    """The Last Update sensor renders a fixed epoch as an ISO timestamp, or 'unknown' before any MQTT message."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    entity = "sensor.predbat_sigenergy_sig001_time"
    run_async(api.publish_system_entities("SIG001"))
    assert api.dashboard_items[entity]["state"] == "unknown", "no MQTT message yet: unknown, got {}".format(api.dashboard_items[entity]["state"])
    api.last_mqtt_update["SIG001"] = 1_700_000_000
    run_async(api.publish_system_entities("SIG001"))
    assert api.dashboard_items[entity]["state"] == "2023-11-14T22:13:20+00:00", "the fixed epoch renders as ISO, got {}".format(api.dashboard_items[entity]["state"])
    return failed


def test_sigenergy_automatic_config_no_systems(my_predbat):
    """automatic_config with no systems does not opt in and configures nothing (run() has already returned False then)."""
    failed = False
    api = MockSigenergyAPI()
    api.automatic = True
    opt_ins, _ = _sig_opt_in_only(api)
    assert run_async(api.automatic_config()) is False
    assert opt_ins == [], "no system: no opt-in, got {}".format(opt_ins)
    assert api.set_args == {}, "nothing configured, got {}".format(api.set_args)
    return failed


def test_sigenergy_fetch_controls_string_switch_states(my_predbat):
    """fetch_controls reads string switch states ('ON'/'off') into booleans."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.dashboard_items["switch.predbat_sigenergy_sig001_charge_enable"] = {"state": "ON", "attributes": {}}
    api.dashboard_items["switch.predbat_sigenergy_sig001_offboard"] = {"state": "off", "attributes": {}}
    run_async(api.fetch_controls("SIG001"))
    assert api.controls["SIG001"]["charge"]["enable"] is True, "the string ON reads as enabled"
    assert api.controls["SIG001"]["offboard"] is False, "the string off reads as disabled"
    return failed


def test_sigenergy_publish_controls_unknown_system(my_predbat):
    """publish_controls for a system with no controls publishes nothing."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    run_async(api.publish_controls("SIG999"))
    assert api.dashboard_items == {}, "nothing published, got {}".format(list(api.dashboard_items))
    return failed


def test_sigenergy_update_control_enable_and_clamp(my_predbat):
    """_update_control refuses an unknown system, toggles enable and clamps target_soc and rate to the entity's range."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")

    # Unknown system: warned, nothing stored
    run_async(api._update_control("switch.predbat_sigenergy_sig999_charge_enable", True, "charge", "enable", "SIG999"))
    assert "SIG999" not in api.controls, "the unknown system is refused"
    assert any("No controls for system SIG999" in m for m in api.log_messages), "the refusal was logged"

    # Known system: toggle enable, then clamp the figures
    api.controls["SIG001"] = {}
    run_async(api._update_control("switch.predbat_sigenergy_sig001_charge_enable", "turn_on", "charge", "enable", "SIG001"))
    assert api.controls["SIG001"]["charge"]["enable"] is True, "turn_on enables"
    run_async(api._update_control("number.predbat_sigenergy_sig001_charge_target_soc", 500, "charge", "target_soc", "SIG001"))
    assert api.controls["SIG001"]["charge"]["target_soc"] == 100, "target_soc clamped to 100"
    run_async(api._update_control("number.predbat_sigenergy_sig001_charge_rate", -5, "charge", "rate", "SIG001"))
    assert api.controls["SIG001"]["charge"]["rate"] == 0, "rate clamped to 0"
    return failed


def test_sigenergy_parse_entity_system_unknown_shapes(my_predbat):
    """_parse_entity_system refuses entities without the sigenergy_ marker or a known system slug."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.controls["SIG001"] = {}
    assert api._parse_entity_system("switch.other_prefix_sigenergy_sig001_charge_enable") == (None, None, None), "an entity without the predbat marker is refused"
    assert api._parse_entity_system("switch.predbat_sigenergy_unknown_system_charge_enable") == (None, None, None), "an entity with no known slug is refused"
    assert api._parse_entity_system("switch.predbat_sigenergy_sig001_charge_enable") == ("SIG001", "charge", "enable"), "a known entity parses"
    assert api._parse_entity_system("switch.predbat_sigenergy_sig001_offboard") == ("SIG001", None, "offboard"), "a global field parses"
    return failed


def test_sigenergy_control_events(my_predbat):
    """select_event, number_event and switch_event route through _parse_entity_system to _update_control."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.controls["SIG001"] = {}

    async def drive():
        """Fire the three HA event handlers."""
        await api.select_event("select.predbat_sigenergy_sig001_charge_start_time", "08:00:00")
        await api.number_event("number.predbat_sigenergy_sig001_reserve", 25)
        await api.switch_event("switch.predbat_sigenergy_sig001_offboard", "turn_off")

    run_async(drive())
    assert api.controls["SIG001"]["charge"]["start_time"] == "08:00:00", "the select was stored"
    assert api.controls["SIG001"]["reserve"] == 25, "the number was stored"
    assert api.controls["SIG001"]["offboard"] is False, "the switch turn_off was stored"
    return failed


def test_sigenergy_apply_controls_midnight_span_window(my_predbat):
    """A charge window spanning midnight is applied when now falls inside it, and falls back to eco when it does not."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.controls["SIG001"] = {
        "charge": {"start_time": "23:00:00", "end_time": "01:00:00", "enable": True, "target_soc": 80, "rate": 3000},
        "export": {"start_time": "00:00:00", "end_time": "23:59:59", "enable": False, "target_soc": 0, "rate": 3000},
        "reserve": 10,
    }
    api.energy_flow["SIG001"] = {"batterySoc": 50}
    commands = []

    async def mock_send_battery_command(system_id, active_mode, duration_min, charging_power_kw=None, charge_priority_type=None, discharge_priority_type=None):
        """Record the command apply_controls would send."""
        commands.append({"mode": active_mode, "duration": duration_min, "kw": charging_power_kw})
        return True

    api.send_battery_command = mock_send_battery_command

    with patch("sigenergy.datetime", _FixedNow):
        _FixedNow.fixed = datetime(2026, 12, 6, 0, 30, 0, tzinfo=timezone.utc)  # inside the 23:00 → 01:00 window
        run_async(api.apply_controls("SIG001"))
    assert commands and commands[-1]["mode"] == SIGENERGY_ACTIVE_MODE_CHARGE, "inside the window: charge, got {}".format(commands)
    assert commands[-1]["duration"] == 30, "the window ends 30 minutes away, got {}".format(commands[-1]["duration"])
    assert commands[-1]["kw"] == 3.0, "the charge rate is applied, got {}".format(commands[-1]["kw"])

    with patch("sigenergy.datetime", _FixedNow):
        _FixedNow.fixed = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)  # outside: falls back to eco
        run_async(api.apply_controls("SIG001"))
    assert commands[-1]["mode"] == SIGENERGY_ACTIVE_MODE_SELF, "outside the window: eco, got {}".format(commands)
    assert commands[-1]["duration"] == 720, "the fallback duration is 720, got {}".format(commands[-1]["duration"])
    assert commands[-1]["kw"] is None, "eco sends no power figure, got {}".format(commands[-1]["kw"])
    return failed


def test_sigenergy_apply_controls_freeze_and_eco(my_predbat):
    """The charge branch freezes when the target has been reached and goes eco when the target is below the current SOC; an unknown system is refused."""
    failed = False
    api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
    api.controls["SIG001"] = {
        "charge": {"start_time": "00:00:00", "end_time": "23:59:59", "enable": True, "target_soc": 10, "rate": 3000},
        "reserve": 10,
    }
    api.energy_flow["SIG001"] = {"batterySoc": 50}
    commands = []

    async def mock_send_battery_command(system_id, active_mode, duration_min, charging_power_kw=None, charge_priority_type=None, discharge_priority_type=None):
        """Record the command apply_controls would send."""
        commands.append({"mode": active_mode, "duration": duration_min, "kw": charging_power_kw, "priority": charge_priority_type})
        return True

    api.send_battery_command = mock_send_battery_command

    # Target at the reserve: freeze charge holds the SOC flat
    with patch("sigenergy.datetime", _FixedNow):
        _FixedNow.fixed = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        run_async(api.apply_controls("SIG001"))
    # A charge command at 0kW: self-consumption at 0kW lets the house drain the battery
    assert commands and commands[-1]["mode"] == SIGENERGY_ACTIVE_MODE_CHARGE, "freeze charge is a charge command, got {}".format(commands)
    assert commands[-1]["kw"] == 0, "freeze charge pins the power to 0, got {}".format(commands[-1]["kw"])
    assert commands[-1]["priority"] == "PV", "freeze charge uses PV priority, got {}".format(commands[-1]["priority"])
    # The charge window runs to 23:59:59, but the hold is capped so it lapses soon if Predbat stops resending it
    assert commands[-1]["duration"] == SIGENERGY_HOLD_DURATION_MIN, "freeze charge lasts {} min, got {}".format(SIGENERGY_HOLD_DURATION_MIN, commands[-1]["duration"])

    # Target below the current SOC: eco
    api.controls["SIG001"]["charge"]["target_soc"] = 40
    commands.clear()
    with patch("sigenergy.datetime", _FixedNow):
        _FixedNow.fixed = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
        run_async(api.apply_controls("SIG001"))
    assert commands[-1]["mode"] == SIGENERGY_ACTIVE_MODE_SELF, "eco is self-consumption, got {}".format(commands)
    assert commands[-1]["duration"] > SIGENERGY_HOLD_DURATION_MIN, "eco is not capped like a hold, got {}".format(commands[-1]["duration"])
    assert commands[-1]["kw"] is None, "eco sends no power figure, got {}".format(commands[-1]["kw"])

    # Unknown system: refused
    result = run_async(api.apply_controls("SIG999"))
    assert result is False, "the unknown system is refused, got {}".format(result)
    assert any("No controls for system SIG999" in m for m in api.log_messages), "the refusal was logged"
    return failed


def test_sigenergy_load_cache_age_none(my_predbat):
    """_load_cache discards cached data when storage cannot say how old it is."""
    failed = False
    api = MockSigenergyAPI()
    api._mock_storage = _AgelessStorage()
    run_async(api._save_cache("onboard_status", {"SIG001": "not_onboarded"}))
    result = run_async(api._load_cache("onboard_status"))
    assert result is None, "the ageless cache is not trusted, got {}".format(result)
    return failed


def test_sigenergy_run_first_warn_paths(my_predbat):
    """run() warns when no system_id is configured and gives up when authentication fails."""
    failed = False
    api = _make_discovery_api()
    api.system_id_filter = set()
    api.get_access_token = AsyncMock(return_value=None)
    result = run_async(api.run(seconds=0, first=True))
    assert result is False, "the auth failure fails the first run"
    assert any("No system_id configured" in m for m in api.log_messages), "the missing filter was warned about"
    assert any("Authentication failed — cannot proceed" in m for m in api.log_messages), "the auth failure was warned about"
    return failed


def test_sigenergy_run_starts_and_restarts_mqtt_task(my_predbat):
    """run() starts the MQTT listener task when there is none, and restarts it when the old one has ended."""
    failed = False

    async def drive(api, old_task=None):
        """Run the first cycle, then let any spawned listener task finish."""
        if old_task is not None:
            api._mqtt_task = old_task
        result = await api.run(seconds=0, first=True)
        task = api._mqtt_task
        if task is not None and not task.done():
            await task
        return result

    # None: a fresh listener task is started
    api = _make_discovery_api()
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    api._mqtt_task = None
    with patch("sigenergy.HAS_AIOMQTT", False):
        result = run_async(drive(api))
    assert result is True, "the first run succeeds"
    assert any("aiomqtt is not installed" in m for m in api.log_messages), "the spawned listener stopped at its guard"

    # Ended cleanly: restarted
    api = _make_discovery_api()
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)

    async def with_clean_task():
        """Seed a completed task, run, and restart."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        fut.set_result(None)
        return await drive(api, fut)

    with patch("sigenergy.HAS_AIOMQTT", False):
        result = run_async(with_clean_task())
    assert result is True, "the first run succeeds"
    assert any("MQTT listener task ended — restarting" in m for m in api.log_messages), "the clean end was logged"

    # Ended with an error: restarted, with the error named
    api = _make_discovery_api()
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)

    async def with_errored_task():
        """Seed a task that failed, run, and restart."""
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        fut.set_exception(RuntimeError("boom"))
        return await drive(api, fut)

    with patch("sigenergy.HAS_AIOMQTT", False):
        result = run_async(with_errored_task())
    assert result is True, "the first run succeeds"
    assert any("MQTT listener task exited with error: boom — restarting" in m for m in api.log_messages), "the error end was logged"
    return failed


def test_sigenergy_run_first_automatic_config(my_predbat):
    """The first run with automatic on opts in to the discovery coordinator through automatic_config, writing no inverter setting itself."""
    from sigenergy import SIGENERGY_KEEP_USER_SETTINGS

    failed = False
    api = _make_discovery_api()
    api.automatic = True
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    opt_ins, _ = _sig_opt_in_only(api)
    run_async(api.run(seconds=0, first=True))
    assert opt_ins == [{"keep_user_settings": SIGENERGY_KEEP_USER_SETTINGS, "match_account_ids": True}, {"keep_resolved_user_settings": ("car_charging_energy",), "chargers": True}], "opted in, got {}".format(opt_ins)
    assert api.automatic_config_done is True
    assert "num_inverters" not in api.set_args and "inverter_type" not in api.set_args, "the coordinator writes these, got {}".format(api.set_args)
    return failed


def test_sigenergy_run_controls_disabled_and_readonly(my_predbat):
    """run() logs why it skipped controls when they are disabled or the system is read-only."""
    failed = False
    # Controls disabled
    api = _make_discovery_api()
    api.enable_controls = False
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    run_async(api.run(seconds=0, first=True))
    assert any("Controls disabled" in m for m in api.log_messages), "the disabled reason was logged"

    # Read-only: an Axle event owns the battery
    api = _make_discovery_api()
    api.dashboard_items["switch.predbat_set_read_only"] = {"state": "on", "attributes": {}}
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    run_async(api.run(seconds=0, first=True))
    assert any("Read-only mode active — controls skipped" in m for m in api.log_messages), "the read-only reason was logged"
    return failed


def test_sigenergy_final_cancels_listener(my_predbat):
    """final() cancels a pending listener task and logs completion."""
    failed = False

    async def drive():
        """Seed a pending listener task, run final(), and confirm it was cancelled."""
        api = _listener_api("keyA", "tokA", "broker-a.example", "SIG001")
        api._mqtt_task = asyncio.ensure_future(asyncio.sleep(3600))
        await api.final()
        assert api._mqtt_task.cancelled(), "the listener task was cancelled"
        assert any("Cancelling MQTT listener task" in m for m in api.log_messages), "the cancellation was logged"
        assert any("final() complete" in m for m in api.log_messages), "the completion was logged"
        return True

    run_async(drive())
    return failed


def _sigenergy_day(day, power=-1.2):
    """Build a local five-minute chart with a separate car charger."""
    points = [{"time": day.strftime("%Y%m%d ") + "{:02d}:{:02d}".format(i // 12, i % 12 * 5), "value": power} for i in range(288)]
    return {"chartData": {"unit": "kW", "dataSeries": [{"id": "TO_EVAC", "points": []}, {"id": "TO_LOAD", "points": points}]}}


def test_sigenergy_load_day(my_predbat):
    """A missing interval, clock change or bad sample must never become invented load."""
    from zoneinfo import ZoneInfo

    api = MockSigenergyAPI()
    api.local_tz = ZoneInfo("Europe/London")
    day = datetime(2026, 7, 5).date()
    chart = _sigenergy_day(day)
    points = chart["chartData"]["dataSeries"][1]["points"]
    points[0]["value"] = 2.4
    points.reverse()
    assert api._load_day(chart, day) == ([2.4] + [1.2] * 287, None)
    assert api._load_day(chart, day + timedelta(days=1)) == (None, "missing or duplicate five-minute interval")
    assert api._load_day(_sigenergy_day(day, 0), day) == (None, "all power samples zero")
    assert api._load_day(None, day) == (None, "no history response")
    assert api._load_day({}, day) == (None, "missing or invalid chartData")
    assert api._load_day({"chartData": {}}, day) == (None, "expected kW chart")
    assert api._load_day({"chartData": {"unit": "kW"}}, day) == (None, "missing or invalid dataSeries")
    for count in (0, 2):
        series = [{"id": "TO_LOAD", "points": points}] * count
        assert api._load_day({"chartData": {"unit": "kW", "dataSeries": series}}, day) == (None, "expected one TO_LOAD series, found {}".format(count))
    for invalid in [float("nan"), float("inf"), None, True, "unknown"]:
        points[1]["value"] = invalid
        assert api._load_day(chart, day) == (None, "invalid power sample")
    points[1] = points[0]
    assert api._load_day(chart, day) == (None, "missing or duplicate five-minute interval")
    points.pop()
    assert api._load_day(chart, day) == (None, "expected 288 points, found 287")
    for change in (datetime(2026, 3, 29).date(), datetime(2026, 10, 25).date()):
        assert api._load_day(_sigenergy_day(change), change) == (None, "local clock change")
    return False


def test_sigenergy_load_backfill(my_predbat):
    """Read through the planner, populate fourteen days and restart without repeated GETs."""
    from pathlib import Path

    import yaml
    from fetch import Fetch
    from utils import get_now_from_cumulative

    api = MockSigenergyAPI()
    api.systems = {"S1": {}}
    api.history_totals = {"S1": {"TO_LOAD": 100}}
    api.request_replan = MagicMock()
    api._mock_storage = FakeStorage()
    now = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
    sensor = "sensor.predbat_sigenergy_s1_load_lifetime"

    def history(entity_id, **kwargs):
        """Two real readings on the first day."""
        if entity_id == "predbat.load_energy_h0":
            return []
        if entity_id == "sensor.power":
            return [[{"state": "1000", "last_updated": now.isoformat(), "attributes": {"unit_of_measurement": "W"}}]]
        return [[{"state": str(100 + i), "last_updated": (now - timedelta(minutes=60 - 60 * i)).isoformat(), "attributes": {"unit_of_measurement": "kWh"}} for i in range(2)]]

    template = Path(__file__).resolve().parents[3] / "templates" / "sigenergy_cloud.yaml"
    lookback = yaml.safe_load(template.read_text())["pred_bat"]["days_previous"]
    assert lookback == [14]

    def read(entity=sensor, enabled=True, days_previous=lookback):
        """Use the production load sensor path with a fresh history for each plan."""
        import threading

        base = Fetch()
        base.components = SimpleNamespace(get_component=lambda name: api)
        base.get_history_wrapper = history
        base.args = {"load_today": entity, "load_power": "sensor.power", "load_history_fill_enable": enabled}
        base.get_arg = lambda name, default=None, **kwargs: base.args.get(name, default)
        base.prefix = "predbat"
        base.now_utc = now
        base.local_tz = timezone.utc
        base.minutes_now = 720
        base.max_days_previous = max(days_previous) + 1
        base.plan_interval_minutes = 30
        base.load_power_warned = {}
        base.load_power_warn_lock = threading.Lock()
        base.log = api.log
        base.fetch_meter_load()
        return base.load_minutes, base.load_minutes_age

    read(enabled=False)
    read("sensor.predbat_sigenergy_s2_load_lifetime")
    read([sensor, "sensor.other"])
    assert api._load_request is None
    read(days_previous=[7])
    assert len(api._load_request[1]) == 8
    original, age = read()
    assert age == 0 and len(api._load_request[1]) == 14
    api._request = AsyncMock()
    for n in range(1, 15):
        day = now.date() - timedelta(days=n)
        api._request.return_value = _sigenergy_day(day)
        if n == 1:
            points = api._request.return_value["chartData"]["dataSeries"][1]["points"]
            points[-1]["value"], points[-2]["value"] = -2.4, 0
        run_async(api._fetch_load_day(now))
        api._request.assert_called_with("GET", "/openapi/systems/S1/v1/history", params={"systemId": "S1", "date": day.isoformat(), "level": "Day"}, retries=1, log_response=False)
    run_async(api._fetch_load_day(now))
    filled, age = read()
    assert age == 14 and api._request.call_count == 14
    # The forecast can use the import but replay must still see the original
    # meter, both for yesterday's savings and the earlier History views.
    replay = Fetch()
    replay.forecast_minutes = 1440 + 720
    replay.plan_interval_minutes = 30
    for offset in (1440 + 720, 2 * 1440 + 720):
        recorded = replay.step_data_history(original, 0, forward=False, base_offset=offset)
        assert replay.step_data_history(filled, 0, forward=False, base_offset=offset) == recorded
        assert replay.step_data_history(filled.copy(), 0, forward=False, base_offset=offset) != recorded
    assert abs(filled[720] - filled[720 + 14 * 1440] - 14 * 28.8) < 0.00001
    assert abs(filled[60] - filled[720]) < 0.00001
    assert abs(filled[720] - filled[725] - 0.2) < 0.00001
    assert abs(get_now_from_cumulative(filled, 720, True) - get_now_from_cumulative(original, 720, True)) < 0.00001
    assert abs(filled[0] - filled[60] - 1) < 0.00001
    assert api.history_totals == {"S1": {"TO_LOAD": 100}}
    assert api.request_replan.call_count == 3
    api._load_cache_snapshot = {}
    run_async(api._fetch_load_day(now))
    assert read()[1] == 14 and api._request.call_count == 14
    read(enabled=False)
    assert api._load_request is None
    read()
    api.dashboard_item("switch.predbat_sigenergy_s1_offboard", "on")
    assert read()[1] == 0
    run_async(api._fetch_load_day(now))
    assert api._load_request is None
    return False


def test_sigenergy_load_backoff(my_predbat):
    """Bound retries across restarts without requesting older days across a gap."""
    api = MockSigenergyAPI()
    api.systems = {"S1": {}}
    api.history_totals = {"S1": {"TO_LOAD": 100}}
    api._mock_storage = FakeStorage()
    api._request = AsyncMock(return_value=None)
    now = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
    sensor = "sensor.predbat_sigenergy_s1_load_lifetime"
    assert api.extend_load_history(sensor, {}, now, now - timedelta(days=14), 14, 15, {}) == 14
    assert api._load_request is None
    api._load_request = ("S1", (now.date() - timedelta(days=1),))
    run_async(api._fetch_load_day(now))
    assert api._load_cache_snapshot["failures"] == 0
    assert api._load_cache_snapshot["retry"] > now.timestamp()
    api._load_cache_snapshot["retry"] = 0
    api._request.reset_mock()
    api._request.return_value = {"chartData": {"unit": "private-response-value"}}
    for attempt in range(3):
        run_async(api._fetch_load_day(now))
        api._load_cache_snapshot = {}
        run_async(api._fetch_load_day(now))
        assert api._request.call_count == attempt + 1 and not api._load_cache_snapshot["days"]
        assert any("2026-08-23 (attempt {}/3): expected kW chart".format(attempt + 1) in line for line in api.log_messages)
        assert not any("private-response-value" in line for line in api.log_messages)
        api._load_cache_snapshot["retry"] = 0
    run_async(api._fetch_load_day(now))
    assert api._request.call_count == 3
    return False


def test_sigenergy_load_local_window(my_predbat):
    """Use the local day boundary and keep older measured history authoritative."""
    from zoneinfo import ZoneInfo

    api = MockSigenergyAPI()
    api.local_tz = ZoneInfo("Europe/London")
    api.systems = {"S1": {}}
    api.history_totals = {"S1": {"TO_LOAD": 100}}
    sensor = "sensor.predbat_sigenergy_s1_load_lifetime"
    now = datetime(2026, 7, 5, 23, 10, tzinfo=timezone.utc)
    data = {n: 100 for n in range(2881)}
    api._load_cache_snapshot = {"key": ["S1", "Europe/London"], "days": {"2026-07-05": [1.2] * 288}}
    assert api.extend_load_history(sensor, data, now, now, 0, 2, data) == 1
    assert len(api._load_request[1]) == 2
    assert abs(data[10] - data[1450] - 28.8) < 0.00001
    assert data[0] == data[10]
    # The same range already contains measured energy. Never add the day twice.
    api.cancel_load_history()
    assert api.extend_load_history(sensor, data, now, now, 1, 2, data) == 1
    assert api._load_request is None

    # Skip the autumn clock change before the GET, with one diagnostic per gap.
    now = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
    api._load_request = ("S1", (now.date() - timedelta(days=1),))
    api._request = AsyncMock()
    run_async(api._fetch_load_day(now))
    run_async(api._fetch_load_day(now + timedelta(minutes=5)))
    api._request.assert_not_called()
    assert sum("2026-10-25 (local clock change)" in line for line in api.log_messages) == 1
    return False


def test_sigenergy_load_late_chart(my_predbat):
    """Leave midnight alone, retry late data and keep the live totals poll available."""
    api = MockSigenergyAPI()
    api.systems = {"S1": {}}
    api.history_totals = {"S1": {"TO_LOAD": 100}}
    api.request_replan = MagicMock()
    api.access_token = "fake_token"
    api.token_expires_at = 9_999_999_999
    now = datetime(2026, 8, 24, 0, 15, tzinfo=timezone.utc)
    yesterday = now.date() - timedelta(days=1)
    api._load_request = ("S1", (yesterday,))
    session = _make_mock_session(_make_mock_response(status=200, json_data={"code": 1201}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        run_async(api._fetch_load_day(now))
        assert not session.get.called
        run_async(api._fetch_load_day(now + timedelta(hours=1)))
        run_async(api._fetch_load_day(now + timedelta(hours=1, minutes=5)))
        assert session.get.call_count == 1 and not api._load_cache_snapshot["failures"]
    totals = {"sankeyData": {"nodes": [{"id": "TO_LOAD", "value": 102}]}}
    session = _make_mock_session(_make_mock_response(status=200, json_data={"code": 0, "data": totals}))
    with patch("sigenergy.aiohttp.ClientSession", return_value=session):
        assert run_async(api.fetch_history_totals("S1"))
        assert api.history_totals["S1"]["TO_LOAD"] == 102
    api._request = AsyncMock(side_effect=[{}, _sigenergy_day(yesterday)])
    run_async(api._fetch_load_day(now + timedelta(hours=2)))
    run_async(api._fetch_load_day(now + timedelta(hours=2, minutes=15)))
    assert api._request.call_count == 1 and api._load_cache_snapshot["failures"] == 1
    run_async(api._fetch_load_day(now + timedelta(hours=3)))
    assert api._load_cache_snapshot["days"][yesterday.isoformat()] == [1.2] * 288
    return False


def test_sigenergy_load_poll(my_predbat):
    """Keep live polling successful even if the optional import raises."""
    api = _make_discovery_api()
    _device_list_ok(api)
    api.fetch_system_list = AsyncMock(return_value=True)
    api._load_request = ("SIG001", (datetime.now(timezone.utc).date() - timedelta(days=1),))
    api._fetch_load_day = AsyncMock(side_effect=TimeoutError())
    assert run_async(api.run(seconds=0, first=True))
    assert run_async(api.run(seconds=60, first=False))
    api._fetch_load_day.assert_not_awaited()
    assert run_async(api.run(seconds=120, first=False))
    api._fetch_load_day.assert_awaited_once()
    assert any("Load history unavailable" in message for message in api.log_messages)
    return False


def run_sigenergy_tests(my_predbat):
    """Run all Sigenergy API unit tests.

    Returns:
        False on success (all tests passed), True if any test failed.
    """
    failed = False
    tests = [
        ("load_local_window", test_sigenergy_load_local_window),
        ("load_late_chart", test_sigenergy_load_late_chart),
        ("load_poll", test_sigenergy_load_poll),
        ("load_day", test_sigenergy_load_day),
        ("load_backfill", test_sigenergy_load_backfill),
        ("load_backoff", test_sigenergy_load_backoff),
        ("helper_functions", test_sigenergy_helper_functions),
        ("initialize", test_sigenergy_initialize),
        ("onboard_status", test_sigenergy_onboard_status),
        ("system_slug", test_sigenergy_system_slug),
        ("battery_capacity", test_sigenergy_battery_capacity),
        ("publish_system_entities", test_sigenergy_publish_system_entities),
        ("publish_system_entities_operational_mode_fallback", test_sigenergy_publish_system_entities_operational_mode_fallback),
        ("publish_system_entities_operational_mode_invalid_value", test_sigenergy_publish_system_entities_operational_mode_invalid_value),
        ("automatic_config", test_sigenergy_automatic_config),
        ("publish_export_limit", test_sigenergy_publish_export_limit),
        ("publish_export_limit_unknown", test_sigenergy_publish_export_limit_unknown),
        ("automatic_config_keeps_user_export_limit", test_sigenergy_automatic_config_keeps_user_export_limit),
        ("export_limit_live_change_message", test_sigenergy_export_limit_live_change_message),
        ("export_limit_anti_reflux_off", test_sigenergy_export_limit_anti_reflux_off),
        ("export_limit_anti_reflux_on_zero", test_sigenergy_export_limit_anti_reflux_on_zero),
        ("export_limit_zero_without_anti_reflux", test_sigenergy_export_limit_zero_without_anti_reflux),
        ("export_limit_partial_change_keeps_limit", test_sigenergy_export_limit_partial_change_keeps_limit),
        ("export_limit_survives_restart", test_sigenergy_export_limit_survives_restart),
        ("handle_mqtt_change_backup_only_keeps_reserve", test_sigenergy_handle_mqtt_change_backup_only_keeps_reserve),
        ("fetch_controls_keeps_device_reserve", test_sigenergy_fetch_controls_keeps_device_reserve),
        ("apply_controls_export_stops_at_backup_cutoff", test_sigenergy_apply_controls_export_stops_at_backup_cutoff),
        ("automatic_config_battery_min_soc", test_sigenergy_automatic_config_battery_min_soc),
        ("automatic_config_keeps_user_battery_min_soc", test_sigenergy_automatic_config_keeps_user_battery_min_soc),
        ("load_lifetime_includes_ac_charger", test_sigenergy_load_lifetime_includes_ac_charger),
        ("automatic_config_maps_ac_charger_energy", test_sigenergy_automatic_config_maps_ac_charger_energy),
        ("load_lifetime_includes_dc_charger", test_sigenergy_load_lifetime_includes_dc_charger),
        ("automatic_config_maps_dc_charger_energy", test_sigenergy_automatic_config_maps_dc_charger_energy),
        ("automatic_config_no_ac_charger", test_sigenergy_automatic_config_no_ac_charger),
        ("ac_and_dc_records", test_sigenergy_ac_and_dc_records),
        ("keeps_user_energy", test_sigenergy_keeps_user_energy),
        ("ignores_unset_energy", test_sigenergy_ignores_unset_energy),
        ("keeps_user_energy_matched_pattern_and_template", test_sigenergy_keeps_user_energy_matched_pattern_and_template),
        ("restart_keeps_its_chargers", test_sigenergy_restart_keeps_its_chargers),
        ("failed_car_pass_is_retried", test_sigenergy_failed_car_pass_is_retried),
        ("quiet_while_the_car_pass_fails", test_sigenergy_quiet_while_the_car_pass_fails),
        ("automatic_config_zero_ac_charger", test_sigenergy_automatic_config_zero_ac_charger),
        ("run_binds_ac_charger_after_history_refresh", test_sigenergy_run_binds_ac_charger_after_history_refresh),
        ("battery_reserve_min_live_change_message", test_sigenergy_battery_reserve_min_live_change_message),
        ("battery_reserve_min_zero", test_sigenergy_battery_reserve_min_zero),
        ("battery_reserve_min_unknown", test_sigenergy_battery_reserve_min_unknown),
        ("battery_reserve_min_partial_change_keeps_value", test_sigenergy_battery_reserve_min_partial_change_keeps_value),
        ("battery_reserve_min_survives_restart", test_sigenergy_battery_reserve_min_survives_restart),
        ("fetch_controls", test_sigenergy_fetch_controls),
        ("publish_controls", test_sigenergy_publish_controls),
        ("parse_entity_system", test_sigenergy_parse_entity_system),
        ("apply_service_to_toggle", test_sigenergy_apply_service_to_toggle),
        ("get_access_token_success", test_sigenergy_get_access_token_success),
        ("get_access_token_failure", test_sigenergy_get_access_token_failure),
        ("get_access_token_retry", test_sigenergy_get_access_token_retry),
        ("get_access_token_no_retry_on_api_error", test_sigenergy_get_access_token_no_retry_on_api_error),
        ("auth_rejection_cools_down", test_sigenergy_auth_rejection_cools_down),
        ("auth_rejection_backoff_escalates_and_resets", test_sigenergy_auth_rejection_backoff_escalates_and_resets),
        ("auth_rejection_cooldown_is_jittered", test_sigenergy_auth_rejection_cooldown_is_jittered),
        ("auth_concurrent_callers_single_login", test_sigenergy_auth_concurrent_callers_single_login),
        ("oauth_token_from_refresh_service", test_sigenergy_oauth_token_from_refresh_service),
        ("oauth_no_token_holds_off", test_sigenergy_oauth_no_token_holds_off),
        ("oauth_401_forces_refresh_and_retries", test_sigenergy_oauth_401_forces_refresh_and_retries),
        ("oauth_401_after_another_task_refreshed", test_sigenergy_oauth_401_after_another_task_refreshed),
        ("oauth_failed_forced_refresh_holds_off", test_sigenergy_oauth_failed_forced_refresh_holds_off),
        ("oauth_forced_refresh_same_token_keeps_asking", test_sigenergy_oauth_forced_refresh_same_token_keeps_asking),
        ("oauth_throttled_renewal_keeps_held_token", test_sigenergy_oauth_throttled_renewal_keeps_held_token),
        ("oauth_expired_held_token_not_used", test_sigenergy_oauth_expired_held_token_not_used),
        ("oauth_needs_reauth_stops_refreshing", test_sigenergy_oauth_needs_reauth_stops_refreshing),
        ("oauth_near_expiry_answer_holds_off", test_sigenergy_oauth_near_expiry_answer_holds_off),
        ("app_secret_optional_in_component_args", test_sigenergy_app_secret_optional_in_component_args),
        ("listener_waits_out_login_cooldown", test_sigenergy_listener_waits_out_login_cooldown),
        ("fetch_system_list", test_sigenergy_fetch_system_list),
        ("fetch_system_list_with_filter", test_sigenergy_fetch_system_list_with_filter),
        ("fetch_history_totals", test_sigenergy_fetch_history_totals),
        ("fetch_history_totals_empty_data", test_sigenergy_fetch_history_totals_empty_data),
        ("fetch_history_totals_clamps_dip", test_sigenergy_fetch_history_totals_clamps_dip),
        ("fetch_history_totals_keeps_missing_node", test_sigenergy_fetch_history_totals_keeps_missing_node),
        ("save_load_cache_no_storage", test_sigenergy_save_load_cache_no_storage),
        ("save_load_cache_round_trip", test_sigenergy_save_load_cache_round_trip),
        ("save_cache_settings_expiry", test_sigenergy_save_cache_settings_expiry),
        ("load_cached_data", test_sigenergy_load_cached_data),
        ("load_cached_data_no_storage_leaves_defaults", test_sigenergy_load_cached_data_no_storage_leaves_defaults),
        ("history_totals_clamp_survives_restart", test_sigenergy_history_totals_clamp_survives_restart),
        ("needs_refresh", test_sigenergy_needs_refresh),
        ("run_skips_refresh_when_cache_fresh", test_sigenergy_run_skips_refresh_when_cache_fresh),
        ("run_energy_flow_not_bumped_on_fetch_failure", test_sigenergy_run_energy_flow_not_bumped_on_fetch_failure),
        ("apply_controls_charge_mode", test_sigenergy_apply_controls_charge_mode),
        ("apply_controls_eco_mode", test_sigenergy_apply_controls_eco_mode),
        ("apply_controls_deduplication", test_sigenergy_apply_controls_deduplication),
        ("apply_controls_export_mode", test_sigenergy_apply_controls_export_mode),
        ("apply_controls_duration_rounds_up", test_sigenergy_apply_controls_duration_rounds_up),
        ("apply_controls_freeze_export_no_window", test_sigenergy_apply_controls_freeze_export_no_window),
        ("publish_mqtt_success", test_sigenergy_publish_mqtt_success),
        ("redact", test_sigenergy_redact),
        ("publish_mqtt_redacts_token", test_sigenergy_publish_mqtt_redacts_token),
        ("request_log_redacts_credentials", test_sigenergy_request_log_redacts_credentials),
        ("publish_mqtt_failure", test_sigenergy_publish_mqtt_failure),
        ("send_battery_command_mqtt", test_sigenergy_send_battery_command_mqtt),
        ("send_battery_command_no_token", test_sigenergy_send_battery_command_no_token),
        ("handle_mqtt_period", test_sigenergy_handle_mqtt_period),
        ("handle_mqtt_period_partial_update", test_sigenergy_handle_mqtt_period_partial_update),
        ("handle_mqtt_period_never_reported_field", test_sigenergy_handle_mqtt_period_never_reported_field),
        ("handle_mqtt_change", test_sigenergy_handle_mqtt_change),
        ("handle_mqtt_alarm", test_sigenergy_handle_mqtt_alarm),
        ("mqtt_listener_loop", test_sigenergy_mqtt_listener_loop),
        ("mqtt_listener_loop_ignores_other_systems", test_sigenergy_mqtt_listener_loop_ignores_other_systems),
        ("mqtt_listener_ignores_stale_period", test_sigenergy_mqtt_listener_ignores_stale_period),
        ("mqtt_listener_republishes_controls_on_new_ceiling", test_sigenergy_mqtt_listener_republishes_controls_on_new_ceiling),
        ("mqtt_listener_applies_fresh_period", test_sigenergy_mqtt_listener_applies_fresh_period),
        ("run_polls_rest_when_mqtt_lagging", test_sigenergy_run_polls_rest_when_mqtt_lagging),
        ("run_mqtt_fresh_window_covers_cadence_jitter", test_sigenergy_run_mqtt_fresh_window_covers_cadence_jitter),
        ("fetch_inverter_realtime", test_sigenergy_fetch_inverter_realtime),
        ("fetch_inverter_realtime_pv_power_key_fallback", test_sigenergy_fetch_inverter_realtime_pv_power_key_fallback),
        ("fetch_energy_flow", test_sigenergy_fetch_energy_flow),
        ("fetch_inverter_realtime_no_inverter", test_sigenergy_fetch_inverter_realtime_no_inverter),
        ("run_falls_back_to_realtime_when_energy_flow_fails", test_sigenergy_run_falls_back_to_realtime_when_energy_flow_fails),
        ("fetch_inverter_realtime_live_sample_holds_grid_and_load", test_sigenergy_fetch_inverter_realtime_live_sample_holds_grid_and_load),
        ("fetch_energy_flow_live_sample_balances", test_sigenergy_fetch_energy_flow_live_sample_balances),
        ("fetch_energy_flow_third_party_pv_from_balance", test_sigenergy_fetch_energy_flow_third_party_pv_from_balance),
        ("fetch_energy_flow_load_includes_ev", test_sigenergy_fetch_energy_flow_load_includes_ev),
        ("fetch_energy_flow_third_party_pv_with_ev_charging", test_sigenergy_fetch_energy_flow_third_party_pv_with_ev_charging),
        ("fetch_energy_flow_hybrid_pv_not_derived", test_sigenergy_fetch_energy_flow_hybrid_pv_not_derived),
        ("record_reports_hybrid_from_the_ac_coupled_verdict", test_sigenergy_record_reports_hybrid_from_the_ac_coupled_verdict),
        ("automatic_config_leaves_hybrid_to_discovery", test_sigenergy_automatic_config_leaves_hybrid_to_discovery),
        ("get_inverter_serial", test_sigenergy_get_inverter_serial),
        ("build_tls_context", test_sigenergy_build_tls_context),
        ("battery_max_power", test_sigenergy_battery_max_power),
        ("battery_charge_discharge_split", test_sigenergy_battery_charge_discharge_split),
        ("inverter_reported_ceiling", test_sigenergy_inverter_reported_ceiling),
        ("inverter_ceiling_survives_restart", test_sigenergy_inverter_ceiling_survives_restart),
        ("automatic_config_charge_discharge_limits", test_sigenergy_automatic_config_charge_discharge_limits),
        ("options_time_format", test_sigenergy_options_time_format),
        ("update_control_time_validation", test_sigenergy_update_control_time_validation),
        ("set_operating_mode", test_sigenergy_set_operating_mode),
        ("manage_vpp_registration_switch_to_msc", test_sigenergy_manage_vpp_registration_switch_to_msc),
        ("manage_vpp_registration_switch_to_vpp", test_sigenergy_manage_vpp_registration_switch_to_vpp),
        ("onboard_systems_pending_per_item", test_sigenergy_onboard_systems_pending_per_item),
        ("onboard_systems_other_vpp", test_sigenergy_onboard_systems_other_vpp),
        ("manage_vpp_registration_ready", test_sigenergy_manage_vpp_registration_ready),
        ("manage_vpp_registration_readonly_no_vpp", test_sigenergy_manage_vpp_registration_readonly_no_vpp),
        ("mqtt_period_updates_current_mode", test_sigenergy_mqtt_period_updates_current_mode),
        ("apply_controls_skipped_when_not_vpp", test_sigenergy_apply_controls_skipped_when_not_vpp),
        ("offboard_toggle_in_vpp", test_sigenergy_offboard_toggle_in_vpp),
        ("offboard_toggle_not_in_vpp", test_sigenergy_offboard_toggle_not_in_vpp),
        ("offboard_overrides_axle_control", test_sigenergy_offboard_overrides_axle_control),
        ("offboard_toggle_switch_event", test_sigenergy_offboard_toggle_switch_event),
        ("offboard_defers_when_mode_switch_fails", test_sigenergy_offboard_defers_when_the_mode_switch_fails),
        ("offboard_retries_when_api_call_fails", test_sigenergy_offboard_retries_when_the_api_call_fails),
        ("offboard_retries_per_item_failure", test_sigenergy_offboard_retries_per_item_failure),
        ("offboard_unknown_mode_defers", test_sigenergy_offboard_unknown_mode_defers),
        ("offboard_switch_survives_restart", test_sigenergy_offboard_switch_survives_restart),
        ("publish_onboard_status_sensors", test_sigenergy_publish_onboard_status_sensors),
        ("run_derives_onboard_status", test_sigenergy_run_derives_onboard_status),
        ("run_pending_publishes_before_early_exit", test_sigenergy_run_pending_publishes_before_early_exit),
        ("reclaims_vpp_from_third_party_controller", test_sigenergy_reclaims_vpp_from_third_party_controller),
        ("contention_does_not_report_pending_approval", test_sigenergy_contention_does_not_report_pending_approval),
        ("contention_marker_published_before_recovery", test_sigenergy_contention_marker_published_before_recovery),
        ("reclaim_runs_on_the_minute", test_sigenergy_reclaim_runs_on_the_minute),
        ("controls_skipped_message_distinguishes_contention", test_sigenergy_controls_skipped_message_distinguishes_contention),
        ("axle_control_off_reclaims_as_before", test_sigenergy_axle_control_off_reclaims_as_before),
        ("axle_event_leaves_mode_alone", test_sigenergy_axle_event_leaves_mode_alone),
        ("axle_event_skips_controls", test_sigenergy_axle_event_skips_controls),
        ("axle_event_end_resumes_control", test_sigenergy_axle_event_end_resumes_control),
        ("axle_standoff_survives_restart", test_sigenergy_axle_standoff_survives_restart),
        ("mqtt_ack_result", test_sigenergy_mqtt_ack_result),
        ("mqtt_command_probe_success", test_sigenergy_mqtt_command_probe_success),
        ("mqtt_command_probe_refused_command", test_sigenergy_mqtt_command_probe_refused_command),
        ("mqtt_command_probe_no_subscribers", test_sigenergy_mqtt_command_probe_no_subscribers),
        ("mqtt_command_probe_v311_fallback", test_sigenergy_mqtt_command_probe_v311_fallback),
        ("mqtt_command_probe_connect_refused", test_sigenergy_mqtt_command_probe_connect_refused),
        ("mqtt_command_probe_listen_timeout", test_sigenergy_mqtt_command_probe_listen_timeout),
        ("mqtt_command_probe_no_token", test_sigenergy_mqtt_command_probe_no_token),
        ("command_probe_verdict_no_command", test_sigenergy_command_probe_verdict_no_command),
        ("mqtt_properties_text", test_sigenergy_mqtt_properties_text),
        ("scan_filters_order", test_sigenergy_scan_filters_order),
        ("mqtt_topic_scan", test_sigenergy_mqtt_topic_scan),
        ("mqtt_topic_scan_dropped_on_filter", test_sigenergy_mqtt_topic_scan_dropped_on_filter),
        ("ack_capture_failure_is_not_silent", test_sigenergy_ack_capture_failure_is_not_silent),
        ("realtime_fallback_unknown_grid_load", test_sigenergy_realtime_fallback_unknown_grid_load),
        ("discover_systems_from_device_list", test_sigenergy_discover_systems_from_device_list),
        ("discover_systems_throttled_does_not_onboard", test_sigenergy_discover_systems_throttled_does_not_onboard),
        ("discover_systems_403_onboards_directly", test_sigenergy_discover_systems_403_onboards_directly),
        ("onboard_403_replaces_stale_cached_status", test_sigenergy_onboard_403_replaces_stale_cached_status),
        ("onboard_403_corrected_when_another_system_unconfirmed", test_sigenergy_onboard_403_corrected_when_another_system_unconfirmed),
        ("onboard_pending_approval_survives_retry", test_sigenergy_onboard_pending_approval_survives_retry),
        ("fetch_device_list_empty_is_not_a_confirmation", test_sigenergy_fetch_device_list_empty_is_not_a_confirmation),
        ("discover_systems_empty_device_list_retries", test_sigenergy_discover_systems_empty_device_list_retries),
        ("request_403_is_not_retried", test_sigenergy_request_403_is_not_retried),
        ("discover_systems_403_end_to_end", test_sigenergy_discover_systems_403_end_to_end),
        ("onboard_systems_ignores_stale_api_code", test_sigenergy_onboard_systems_ignores_stale_api_code),
        ("run_first_reads_device_list_once", test_sigenergy_run_first_reads_device_list_once),
        ("run_unbound_controls_send_nothing", test_sigenergy_run_unbound_controls_send_nothing),
        ("system_status_from_inverter_device", test_sigenergy_system_status_from_inverter_device),
        ("fetch_system_list_does_not_log_other_systems", test_sigenergy_fetch_system_list_does_not_log_other_systems),
        ("rate_limit_last_attempt_does_not_claim_to_wait", test_sigenergy_rate_limit_last_attempt_does_not_claim_to_wait),
        ("catalogue_none_before_discovery", test_sigenergy_catalogue_none_before_discovery),
        ("record_shape", test_sigenergy_record_shape),
        ("export_limit_only_when_reported", test_sigenergy_export_limit_only_when_reported),
        ("record_rebuilds_its_inverter_def_row", test_sigenergy_record_rebuilds_its_inverter_def_row),
        ("record_agrees_with_automatic_config", test_sigenergy_record_agrees_with_automatic_config),
        ("round_trip_keeps_system_id", test_sigenergy_round_trip_keeps_system_id),
        ("record_has_third_party_pv_extra", test_sigenergy_record_has_third_party_pv_extra),
        ("legacy_bindings", test_sigenergy_legacy_bindings),
        ("legacy_bindings_write_no_none", test_sigenergy_legacy_bindings_write_no_none),
        ("automatic_config_opts_in", test_sigenergy_automatic_config_opts_in),
        ("no_coordinator_warns_once", test_sigenergy_no_coordinator_warns_once),
        ("run_asks_until_opted_in", test_sigenergy_run_asks_until_opted_in),
        ("automatic_off_writes_nothing", test_sigenergy_automatic_off_writes_nothing),
        ("accept_two_systems", test_accept_sigenergy_two_systems),
        ("accept_apps_yaml_holds_old_config", test_accept_sigenergy_apps_yaml_holds_old_config),
        ("accept_user_values_win", test_accept_sigenergy_user_values_win),
        ("accept_manual_slot_kept", test_accept_sigenergy_manual_slot_kept),
        ("accept_leftover_sig_slot_warns", test_accept_sigenergy_leftover_sig_slot_warns),
        ("accept_car_energy_still_bound", test_accept_sigenergy_car_energy_still_bound),
        ("accept_scalar_tuning_is_slot_zero_only", test_accept_sigenergy_scalar_tuning_is_slot_zero_only),
        ("checker_warns_on_difference", test_sigenergy_checker_warns_on_difference),
        ("checker_never_raises", test_sigenergy_checker_never_raises),
        ("instances_use_their_own_mqtt_factory", test_sigenergy_instances_use_their_own_mqtt_factory),
        ("virtual_clock_drives_rate_limit_and_retry", test_sigenergy_virtual_clock_drives_rate_limit_and_retry),
        ("wall_clock_jump_does_not_change_rate_limit", test_sigenergy_wall_clock_jump_does_not_change_rate_limit),
        ("listener_reconnect_reuses_own_factory", test_sigenergy_listener_reconnect_reuses_own_factory),
        ("duplicate_command_window_ignores_wall_clock", test_sigenergy_duplicate_command_window_ignores_wall_clock),
        ("mqtt_freshness_ignores_wall_clock", test_sigenergy_mqtt_freshness_ignores_wall_clock),
        ("auth_retry_sleeps_on_the_clock", test_sigenergy_auth_retry_sleeps_on_the_clock),
        ("rate_limit_backoff_sleeps_on_the_clock", test_sigenergy_rate_limit_backoff_sleeps_on_the_clock),
        ("listener_cancel_while_sleeping", test_sigenergy_listener_cancel_while_sleeping),
        ("cancel_during_subscription_reset", test_sigenergy_cancel_during_subscription_reset),
        ("subscription_recovery_outcomes", test_sigenergy_subscription_recovery_outcomes),
        ("final_waits_for_subscription_recovery", test_sigenergy_final_waits_for_subscription_recovery),
        # Coverage batch (task 4, 2026-12-06): request/auth paths, malformed payloads, controls and run lifecycle
        ("request_method_and_auth_401_paths", test_sigenergy_request_method_and_auth_401_paths),
        ("request_connection_failures", test_sigenergy_request_connection_failures),
        ("fetch_system_list_malformed_shapes", test_sigenergy_fetch_system_list_malformed_shapes),
        ("login_token_data_string", test_sigenergy_login_token_data_string),
        ("initialize_import_guards_and_missing_secret", test_sigenergy_initialize_import_guards_and_missing_secret),
        ("auth_double_check_under_lock", test_sigenergy_auth_double_check_under_lock),
        ("fetch_device_list_shapes", test_sigenergy_fetch_device_list_shapes),
        ("fetch_inverter_realtime_failure_and_string_rt", test_sigenergy_fetch_inverter_realtime_failure_and_string_rt),
        ("fetch_energy_flow_failure", test_sigenergy_fetch_energy_flow_failure),
        ("fetch_daily_summary", test_sigenergy_fetch_daily_summary),
        ("fetch_current_mode", test_sigenergy_fetch_current_mode),
        ("set_operating_mode_no_token", test_sigenergy_set_operating_mode_no_token),
        ("onboard_firmware_permission_and_success", test_sigenergy_onboard_firmware_permission_and_success),
        ("offboard_systems", test_sigenergy_offboard_systems),
        ("build_tls_context_ca_and_mtls", test_sigenergy_build_tls_context_ca_and_mtls),
        ("mqtt_topic_scan_no_token_and_timeout", test_sigenergy_mqtt_topic_scan_no_token_and_timeout),
        ("mqtt_properties_text_undecodable", test_sigenergy_mqtt_properties_text_undecodable),
        ("handle_mqtt_change_unknown_system", test_sigenergy_handle_mqtt_change_unknown_system),
        ("mqtt_listener_without_aiomqtt", test_sigenergy_mqtt_listener_without_aiomqtt),
        ("mqtt_listener_message_shapes", test_sigenergy_mqtt_listener_message_shapes),
        ("mqtt_listener_unexpected_error_reconnects", test_sigenergy_mqtt_listener_unexpected_error_reconnects),
        ("publish_system_entities_last_mqtt_update", test_sigenergy_publish_system_entities_last_mqtt_update),
        ("automatic_config_no_systems", test_sigenergy_automatic_config_no_systems),
        ("fetch_controls_string_switch_states", test_sigenergy_fetch_controls_string_switch_states),
        ("publish_controls_unknown_system", test_sigenergy_publish_controls_unknown_system),
        ("update_control_enable_and_clamp", test_sigenergy_update_control_enable_and_clamp),
        ("parse_entity_system_unknown_shapes", test_sigenergy_parse_entity_system_unknown_shapes),
        ("control_events", test_sigenergy_control_events),
        ("apply_controls_midnight_span_window", test_sigenergy_apply_controls_midnight_span_window),
        ("apply_controls_freeze_and_eco", test_sigenergy_apply_controls_freeze_and_eco),
        ("load_cache_age_none", test_sigenergy_load_cache_age_none),
        ("run_first_warn_paths", test_sigenergy_run_first_warn_paths),
        ("run_starts_and_restarts_mqtt_task", test_sigenergy_run_starts_and_restarts_mqtt_task),
        ("run_first_automatic_config", test_sigenergy_run_first_automatic_config),
        ("run_controls_disabled_and_readonly", test_sigenergy_run_controls_disabled_and_readonly),
        ("final_cancels_listener", test_sigenergy_final_cancels_listener),
    ]

    for name, fn in tests:
        try:
            result = fn(my_predbat)
            if result:
                print("FAIL: test_sigenergy_{}".format(name))
                failed = True
            else:
                print("PASS: test_sigenergy_{}".format(name))
        except (AssertionError, Exception) as e:
            print("FAIL: test_sigenergy_{} — {}".format(name, e))
            import traceback
            traceback.print_exc()
            failed = True

    return failed
