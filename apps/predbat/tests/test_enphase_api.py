# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# Test Enphase API functions
# -----------------------------------------------------------------------------

import asyncio
import base64
import contextlib
import json as json_module
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytz
import predbat  # noqa: F401 - imported before tests.discovery_contract, which imports config (circular-import guard)
import enphase
from enphase import EnphaseAPI, ENPHASE_REFRESH_SETTINGS, ENPHASE_REFRESH_SCHEDULE_SYNC, ENPHASE_RECONCILE_MAX_ATTEMPTS
from tests.test_infra import run_async as _infra_run_async
from tests.discovery_contract import assert_definition_complete, assert_record_agrees, assert_record_binds_nothing_extra, validated_inverters


class _MqttTripwire(BaseException):
    """Raised by the aiomqtt.Client tripwire. A BaseException so no `except Exception` in the component swallows it."""


SLEEP_BUDGET = 1000
WATCHDOG_SECONDS = 5


class _SleepBudgetExceeded(BaseException):
    """Raised when a test clock is asked to sleep too many times, so a retry loop that never ends fails."""


def run_async(coro):
    """Run a coroutine with a tripwire on aiomqtt.Client, so a site that skips mqtt_client() fails fast.

    Each instance's MQTT client comes from its own base.mqtt_client_factory. Building the default
    aiomqtt.Client means some site bypassed self.mqtt_client() and would try a real connection, so
    the tripwire turns that into an AssertionError (and a sleep that really waits, or a retry loop
    that never ends, into one too).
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


@contextlib.contextmanager
def _base_attr(api, name, value):
    """Set an attribute on api.base for the duration of the block, then put it back."""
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


def _api_clock(api, clock):
    """Make api use clock for sleep()."""
    return _base_attr(api, "component_clock", clock)


def _api_mqtt_factory(api, factory):
    """Make api build its MQTT clients with factory(**kwargs) instead of aiomqtt.Client."""
    return _base_attr(api, "mqtt_client_factory", factory)


def _b64(payload):
    """Base64url-encode a dict as a JWT payload segment without padding."""
    raw = json_module.dumps(payload).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class MockBase:
    """Mock base object for ComponentBase properties in Enphase API tests."""

    def __init__(self):
        """Initialise MockBase with default config."""
        self.now_utc = datetime.now(pytz.utc)
        self.midnight_utc = self.now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        self.config = {}
        self.components = None  # No component registry, so no discovery coordinator

    def get_arg(self, key, default=None, **kwargs):
        """Return config value or default."""
        return self.config.get(key, default)


class MockEnphaseAPI(EnphaseAPI):
    """Mock EnphaseAPI that avoids ComponentBase construction and real HTTP."""

    def __init__(self):
        """Set up the mock without calling ComponentBase.__init__."""
        self.prefix = "predbat"
        self.base = MockBase()
        self.local_tz = pytz.timezone("Europe/London")
        # Note: "storage" is a read-only property on ComponentBase (base.components.get_component("storage")),
        # so it cannot be assigned directly here. MockBase has no "components" attribute, so the inherited
        # property naturally evaluates to None for these tests.
        self.api_started = False
        self.count_errors = 0  # normally set by ComponentBase.__init__, which this mock bypasses
        self.initialize(username="user@example.com", password="secret")

        # Test instrumentation
        self.http_responses = {}  # path -> dict(status, json_data, text_data)
        self.http_sequences = {}  # path -> list of (status, json_data), consumed one per request
        self.request_log = []
        self.dashboard_items = {}
        self.mock_ha_states = {}
        self.args_set = {}
        self.fatal_signalled = False
        self.log_messages = []

    def log(self, message):
        """Record log output for assertions instead of printing it."""
        self.log_messages.append(message)

    def update_success_timestamp(self):
        """Swallow health-tracking in tests."""
        pass

    def fatal_error_occurred(self, reason=None):
        """Record that a fatal error was signalled, for test assertions."""
        self.fatal_signalled = True

    def dashboard_item(self, entity_id, state, attributes, app=None):
        """Record dashboard items instead of publishing to HA."""
        self.dashboard_items[entity_id] = {"state": state, "attributes": attributes, "app": app}

    def get_state_wrapper(self, entity_id, default=None):
        """Return a mocked HA state."""
        return self.mock_ha_states.get(entity_id, default)

    def set_arg(self, key, value):
        """Record args set by automatic_config."""
        self.args_set[key] = value

    def set_http_response(self, path, status=200, json_data=None, text_data=None):
        """Prime a canned HTTP response for a URL path."""
        self.http_responses[path] = {"status": status, "json_data": json_data, "text_data": text_data}

    def set_http_sequence(self, path, responses):
        """Prime a series of (status, json_data) responses returned one per request to a path.

        The final entry is repeated once the sequence is exhausted, so a test only has to list
        the responses it cares about.
        """
        self.http_sequences[path] = list(responses)

    async def request_raw(self, method, url, headers=None, data=None, json_body=None, params=None):
        """Return canned responses instead of performing HTTP."""
        path = url.split("enphaseenergy.com", 1)[-1].split("?")[0]
        self.request_log.append({"method": method, "path": path, "json": json_body, "data": data, "params": params})
        sequence = self.http_sequences.get(path)
        if sequence:
            status, json_data = sequence.pop(0) if len(sequence) > 1 else sequence[0]
            return status, json_data, "", {}
        response = self.http_responses.get(path, {"status": 404, "json_data": None, "text_data": "not found"})
        return response["status"], response["json_data"], response.get("text_data") or "", {}


def test_initialize_defaults():
    """initialize() must set all state fields with correct defaults."""
    api = MockEnphaseAPI()
    assert api.username == "user@example.com"
    assert api.password == "secret"
    assert api.site_id is None
    assert api.automatic is False
    assert api.sites == []
    assert api.battery_status == {}
    assert api.schedules == {}
    assert api.data_age == {}
    assert api.login_reject_count == 0


def test_needs_refresh():
    """_needs_refresh returns True when data is absent or stale, False when fresh."""
    api = MockEnphaseAPI()
    assert api._needs_refresh("battery_status", ENPHASE_REFRESH_SETTINGS) is True
    api.data_age["battery_status"] = datetime.now(timezone.utc)
    assert api._needs_refresh("battery_status", ENPHASE_REFRESH_SETTINGS) is False
    api.data_age["battery_status"] = datetime.now(timezone.utc) - timedelta(minutes=ENPHASE_REFRESH_SETTINGS + 1)
    assert api._needs_refresh("battery_status", ENPHASE_REFRESH_SETTINGS) is True


def test_is_alive():
    """is_alive requires api_started and at least one discovered site."""
    api = MockEnphaseAPI()
    assert not api.is_alive()
    api.api_started = True
    assert not api.is_alive()
    api.sites = [{"site_id": "12345"}]
    assert api.is_alive()


def test_login_success():
    """Successful login mints tokens, extracts user id and discovers sites."""
    api = MockEnphaseAPI()
    # JWT with payload {"user_id": "9999", "exp": 4102444800} (header/sig irrelevant, unverified decode)
    jwt = "eyJhbGciOiJIUzI1NiJ9." + _b64({"user_id": "9999", "exp": 4102444800}) + ".sig"
    api.set_http_response("/login/login.json", 200, {"success": True, "session_id": "sess1"})
    api.set_http_response("/users/self/token", 200, {"token": jwt, "expires_at": 4102444800})
    api.set_http_response("/app-api/search_sites.json", 200, [{"site_id": 12345, "name": "Home"}])
    assert run_async(api.login()) is True
    assert api.eauth_token == jwt
    assert api.user_id == "9999"
    assert api.sites[0]["site_id"] == "12345"
    assert api.login_reject_count == 0


def test_is_too_many_sessions():
    """is_too_many_sessions matches the specific phrase, never a bare 'session' substring."""
    from enphase import is_too_many_sessions

    assert is_too_many_sessions("Too many active sessions") is True
    assert is_too_many_sessions("Error: too many active sessions for this account") is True
    assert is_too_many_sessions("too many logins; active sessions exceeded") is True
    # Happy-path bodies contain 'session_id'/'session' but must NOT match:
    assert is_too_many_sessions('{"success": true, "session_id": "abc"}') is False
    assert is_too_many_sessions("session created") is False
    assert is_too_many_sessions("") is False
    assert is_too_many_sessions(None) is False


def test_login_happy_path_with_session_text():
    """A successful login whose response body text contains 'session_id' must not be mis-read as 'too many sessions'."""
    api = MockEnphaseAPI()
    jwt = "eyJhbGciOiJIUzI1NiJ9." + _b64({"user_id": "9999", "exp": 4102444800}) + ".sig"
    # Real Enlighten returns the JSON body as text too - it contains 'session_id' and session cookies.
    api.set_http_response("/login/login.json", 200, {"success": True, "session_id": "sess1"}, text_data='{"success": true, "session_id": "sess1", "message": "session created"}')
    api.set_http_response("/users/self/token", 200, {"token": jwt, "expires_at": 4102444800})
    api.set_http_response("/app-api/search_sites.json", 200, [{"site_id": 12345, "name": "Home"}])
    assert run_async(api.login()) is True
    assert api.login_reject_count == 0
    assert api.fatal_signalled is False


def test_login_too_many_sessions():
    """A body reporting 'too many active sessions' (even with HTTP 200) rejects the login and cools down."""
    api = MockEnphaseAPI()
    api.set_http_response("/login/login.json", 200, None, text_data="Error: Too many active sessions for this account")
    assert run_async(api.login()) is False
    assert api.login_reject_count == 1
    assert api.login_cooldown_until is not None


def test_login_mfa_rejected():
    """MFA-required accounts must fail with a fatal error immediately, not retry."""
    api = MockEnphaseAPI()
    api.set_http_response("/login/login.json", 200, {"requires_mfa": True})
    assert run_async(api.login()) is False
    assert api.login_reject_count == 1
    assert api.login_cooldown_until is not None
    assert api.fatal_signalled is True


def test_login_transient_rejection_not_fatal():
    """A single transient 401 must set a cooldown but must NOT signal a fatal, app-wide error."""
    api = MockEnphaseAPI()
    api.set_http_response("/login/login.json", 401, None)
    assert run_async(api.login()) is False
    assert api.login_reject_count == 1
    assert api.login_cooldown_until is not None
    assert api.fatal_signalled is False


def test_login_guard_rails():
    """Three consecutive rejections suspend login for 24 hours and only then signal fatal."""
    api = MockEnphaseAPI()
    api.set_http_response("/login/login.json", 401, None)
    for i in range(3):
        api.login_cooldown_until = None  # expire cooldown to allow next attempt
        run_async(api.login())
        if i == 0:
            # A single transient rejection must not be fatal on its own.
            assert api.fatal_signalled is False
    assert api.login_reject_count == 3
    assert api.fatal_signalled is True
    remaining = (api.login_cooldown_until - datetime.now(timezone.utc)).total_seconds()
    assert remaining > 23 * 3600
    # While suspended, login() refuses without making a request
    count = len(api.request_log)
    assert run_async(api.login()) is False
    assert len(api.request_log) == count


def test_login_reuse_window():
    """A login success within 30 seconds is reused, not repeated."""
    api = MockEnphaseAPI()
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    count = len(api.request_log)
    assert run_async(api.login()) is True
    assert len(api.request_log) == count


def test_get_headers_site():
    """Site-family headers carry cookie, tokens and browser mimicry."""
    api = MockEnphaseAPI()
    api.cookie_header = "a=b"
    api.eauth_token = "tok"
    api.xsrf_token = "xs"
    headers = api.get_headers("site")
    assert headers["Cookie"] == "a=b"
    assert headers["e-auth-token"] == "tok"
    assert headers["Authorization"] == "Bearer tok"
    assert headers["X-CSRF-Token"] == "xs"
    assert headers["X-Requested-With"] == "XMLHttpRequest"
    assert "Mozilla" in headers["User-Agent"]


def test_get_headers_battery_config():
    """BatteryConfig headers use the battery-profile-ui origin, manager token bearer and user id."""
    api = MockEnphaseAPI()
    api.eauth_token = "etok"
    api.manager_token = "mtok"
    api.user_id = "9999"
    headers = api.get_headers("battery_config", write=True)
    assert headers["Origin"] == "https://battery-profile-ui.enphaseenergy.com"
    assert headers["Authorization"] == "Bearer mtok"
    assert headers["e-auth-token"] == "etok"
    assert headers["Username"] == "9999"
    assert "requestid" in headers


def test_request_json_success():
    """request_json returns parsed JSON and counts the request."""
    api = MockEnphaseAPI()
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, {"storages": []})
    result = run_async(api.request_json("GET", "/pv/settings/12345/battery_status.json"))
    assert result == {"storages": []}
    assert api.requests_today == 1


def test_request_json_401_relogin():
    """A 401 triggers one re-login and one retry."""
    api = MockEnphaseAPI()
    api.eauth_token = "expired"
    calls = {"n": 0}

    async def fake_raw(method, url, headers=None, data=None, json_body=None, params=None):
        """Return 401 once then 200, and 200 for the login chain."""
        path = url.split("enphaseenergy.com", 1)[-1].split("?")[0]
        api.request_log.append({"method": method, "path": path})
        if path == "/login/login.json":
            return 200, {"success": True, "session_id": "s"}, "", {}
        if path == "/users/self/token":
            return 200, {"token": "newtok"}, "", {}
        if path == "/app-api/search_sites.json":
            return 200, [{"site_id": 12345, "name": "Home"}], "", {}
        calls["n"] += 1
        if calls["n"] == 1:
            return 401, None, "", {}
        return 200, {"ok": True}, "", {}

    api.request_raw = fake_raw
    result = run_async(api.request_json("GET", "/some/data.json"))
    assert result == {"ok": True}
    assert api.eauth_token == "newtok"


def test_request_json_login_wall():
    """An HTML body on a JSON endpoint is treated as auth failure, not a crash."""
    api = MockEnphaseAPI()
    api.login_cooldown_until = datetime.now(timezone.utc) + timedelta(hours=1)  # block re-login
    api.set_http_response("/some/data.json", 200, None, text_data="<!DOCTYPE html><html>login</html>")
    result = run_async(api.request_json("GET", "/some/data.json"))
    assert result is None


def test_battery_config_variant_fallback():
    """A BatteryConfig auth failure switches header variant before re-logging in."""
    api = MockEnphaseAPI()
    api.eauth_token = "tok"
    calls = {"n": 0}

    async def fake_raw(method, url, headers=None, data=None, json_body=None, params=None):
        """Reject the primary variant once, accept the cookie variant."""
        calls["n"] += 1
        if "requestid" in (headers or {}):
            return 401, None, "", {}
        return 200, {"ok": True}, "", {}

    api.request_raw = fake_raw
    result = run_async(api.request_json("GET", "/service/batteryConfig/api/v1/profile/12345", family="battery_config"))
    assert result == {"ok": True}
    assert api.battery_config_variant == "cookie_eauth"
    assert calls["n"] == 2


BATTERY_STATUS_PAYLOAD = {
    "current_charge": 55,
    "available_energy": 5.5,
    "max_capacity": 10.0,
    "max_power": 3.84,
    "storages": [
        {"id": 1, "serial_num": "B1", "current_charge": 50, "available_energy": 2.5, "max_capacity": 5.0, "status": "normal", "last_report": 1783548194},
        {"id": 2, "serial_num": "B2", "current_charge": 60, "available_energy": 3.0, "max_capacity": 5.0, "status": "normal", "last_report": 1783549411},
    ],
}


def test_get_battery_status():
    """battery_status parses site totals and capacity-weighted SOC."""
    api = MockEnphaseAPI()
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, BATTERY_STATUS_PAYLOAD)
    run_async(api.get_battery_status("12345"))
    status = api.battery_status["12345"]
    assert status["max_capacity"] == 10.0
    assert status["soc_percent"] == 55.0  # (2.5+3.0)/(5+5)*100
    assert status["max_power_kw"] == 3.84
    assert status["last_report"] == 1783549411  # most recent per-battery report time


def test_inverter_time_and_system_status_sensors():
    """publish_data publishes system_status from siteStatus and inverter_time from the last report."""
    api = MockEnphaseAPI()
    site_id = "12345"
    # An offline system: batteries last reported days ago; siteStatus reports a comm fault.
    api.battery_status[site_id] = {"soc_percent": 0.0, "available_energy": 0.0, "max_capacity": 20.0, "max_power_kw": 6.33, "status": "", "last_report": 1783549411, "batteries": []}
    api.profile[site_id] = {"profile": "self-consumption", "reserve": 30}
    api.today[site_id] = {"totals": {"production": 0}, "arrays": {}, "start_time": None, "interval_length": 900, "site_status": "comm", "status_severity": "warning", "status_desc": "Your gateway has not reported since Jul 8"}
    api.latest_power[site_id] = {"watts": 100.0, "time": 1760000000}
    run_async(api.publish_data(site_id))
    items = api.dashboard_items

    status_item = items["sensor.predbat_enphase_12345_system_status"]
    assert status_item["state"] == "comm"
    assert status_item["attributes"]["severity"] == "warning"
    assert "gateway" in status_item["attributes"]["description"]

    # inverter_time = the battery last_report (1783549411) formatted with the clock format, in local tz.
    from enphase import ENPHASE_CLOCK_FORMAT

    expected = datetime.fromtimestamp(1783549411, api.local_tz).strftime(ENPHASE_CLOCK_FORMAT)
    assert items["sensor.predbat_enphase_12345_inverter_time"]["state"] == expected


def test_log_api_call_suppresses_html():
    """The verbose logger must not dump a full HTML login/marketing page - just a short marker."""
    api = MockEnphaseAPI()
    captured = []
    api.log = lambda message: captured.append(message)
    api.debug_api = True
    html = "<!DOCTYPE html><html>" + ("x" * 50000) + "</html>"
    api._log_api_call("GET", "/service/batteryConfig/api/v1/profile/12345", None, 200, None, html)
    assert len(captured) == 1
    assert "<html>" not in captured[0]
    assert "HTML page" in captured[0]
    assert "xxxxx" not in captured[0]


def test_safe_float_int_handle_na():
    """safe_float/safe_int coerce Enphase 'N/A'/blank/None strings to the default without raising."""
    from enphase import safe_float, safe_int

    assert safe_float("N/A") == 0.0
    assert safe_float("N/A", None) is None
    assert safe_float(None) == 0.0
    assert safe_float("") == 0.0
    assert safe_float("3.5") == 3.5
    assert safe_float(4) == 4.0
    # Percentage strings (e.g. battery current_charge is "0%"/"50%")
    assert safe_float("0%") == 0.0
    assert safe_float("50%") == 50.0
    assert safe_int("0%") == 0
    assert safe_int("55%") == 55
    assert safe_int("N/A") == 0
    assert safe_int("N/A", None) is None
    assert safe_int(None) == 0
    assert safe_int("5.0") == 5
    assert safe_int(7) == 7


def test_get_battery_status_handles_na():
    """A real-world battery_status payload with 'N/A' numeric fields must not crash get_battery_status."""
    api = MockEnphaseAPI()
    payload = {
        "current_charge": "N/A",
        "available_energy": "N/A",
        "max_capacity": "N/A",
        "max_power": "N/A",
        "status": "unknown",
        "storages": [{"id": 1, "serial_num": "B1", "current_charge": "N/A", "available_energy": "N/A", "max_capacity": "N/A", "status": "sleeping"}],
    }
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, payload)
    result = run_async(api.get_battery_status("12345"))
    assert result is not None
    status = api.battery_status["12345"]
    # Total capacity is 0 (all N/A -> 0), so SOC falls back to site current_charge (also N/A -> 0)
    assert status["soc_percent"] == 0.0
    assert status["max_capacity"] == 0.0
    assert status["max_power_kw"] == 0.0


def test_reads_handle_na_values():
    """latest_power, profile and battery_settings tolerate 'N/A' numeric fields from the live API."""
    api = MockEnphaseAPI()
    api.set_http_response("/app-api/12345/get_latest_power", 200, {"latest_power": {"value": "N/A", "time": "N/A"}})
    run_async(api.get_latest_power("12345"))
    assert api.latest_power["12345"]["watts"] == 0.0
    assert api.latest_power["12345"]["time"] is None

    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {"profile": "self-consumption", "batteryBackupPercentage": "N/A"})
    run_async(api.get_profile("12345"))
    assert api.profile["12345"]["reserve"] == 0

    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {"chargeFromGrid": True, "veryLowSoc": "N/A", "veryLowSocMin": "N/A", "veryLowSocMax": "N/A"})
    run_async(api.get_battery_settings("12345"))
    assert api.battery_settings["12345"]["veryLowSocMin"] is None
    # Publishing must not crash when veryLowSocMin is None (reserve_min falls back to 5)
    api.battery_status["12345"] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": []}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.today["12345"] = {"totals": {"production": 1000}, "arrays": {}, "start_time": None, "interval_length": 900}
    api.latest_power["12345"] = {"watts": 100.0, "time": 1760000000}
    run_async(api.publish_data("12345"))
    assert api.dashboard_items["sensor.predbat_enphase_12345_battery_reserve_min"]["state"] == 5


def test_reads_nested_data_shape():
    """profile and batterySettings responses wrap their fields in a 'data' object - parse it."""
    api = MockEnphaseAPI()
    # Real profile response shape from a battery account
    api.set_http_response(
        "/service/batteryConfig/api/v1/profile/12345",
        200,
        {"type": "profile-details", "data": {"profile": "self-consumption", "batteryBackupPercentage": 30, "batteryBackupPercentageMin": 5, "batteryBackupPercentageMax": 100}},
    )
    run_async(api.get_profile("12345"))
    assert api.profile["12345"]["profile"] == "self-consumption"
    assert api.profile["12345"]["reserve"] == 30

    api.set_http_response(
        "/service/batteryConfig/api/v1/batterySettings/12345",
        200,
        {"type": "battery-details", "data": {"chargeFromGrid": True, "veryLowSoc": 5, "veryLowSocMin": 5, "veryLowSocMax": 25}},
    )
    run_async(api.get_battery_settings("12345"))
    settings = api.battery_settings["12345"]
    assert settings["chargeFromGrid"] is True
    assert settings["veryLowSocMin"] == 5
    assert settings["veryLowSocMax"] == 25


def test_get_site_settings():
    """siteSettings parses the nested 'data' capability flags."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.set_http_response(
        "/service/batteryConfig/api/v1/siteSettings/12345",
        200,
        {"type": "site-settings", "data": {"hasEncharge": True, "hasAcb": False, "showChargeFromGrid": True, "isEnsemble": True, "countryCode": "GB"}},
    )
    run_async(api.get_site_settings("12345"))
    flags = api.site_settings["12345"]
    assert flags["hasEncharge"] is True
    assert flags["showChargeFromGrid"] is True
    assert flags["countryCode"] == "GB"


def test_set_reserve_writes_profile_put():
    """set_reserve PUTs the profile with the new batteryBackupPercentage, preserving the profile name."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.profile["12345"] = {"profile": "cost_savings", "reserve": 30}
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {})
    run_async(api.set_reserve("12345", 25))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/profile/12345")]
    assert len(puts) == 1
    body = puts[0]["json"]
    assert body["batteryBackupPercentage"] == 25
    assert body["profile"] == "cost_savings"  # existing profile preserved


def test_request_json_absorbs_xsrf_token():
    """A successful BatteryConfig response refreshes the XSRF token AND puts it in the cookie header.

    BatteryConfig writes need it as a double-submit: the X-XSRF-Token header (from self.xsrf_token)
    and the XSRF-TOKEN cookie (in the Cookie header) must both be present and match.
    """
    api = MockEnphaseAPI()
    api.eauth_token = "tok"
    api.battery_config_variant = "cookie_eauth"

    async def raw_with_xsrf(method, url, headers=None, data=None, json_body=None, params=None):
        """Return a 200 with a fresh XSRF token in the cookie dict (as request_raw folds the header)."""
        return 200, {"ok": True}, "", {"XSRF-TOKEN": "fresh-token-123"}

    api.request_raw = raw_with_xsrf
    run_async(api.request_json("GET", "/service/batteryConfig/api/v1/siteSettings/12345", family="battery_config"))
    assert api.xsrf_token == "fresh-token-123"
    assert "XSRF-TOKEN=fresh-token-123" in api.cookie_header  # cookie side of the double-submit
    write_headers = api.get_headers("battery_config", write=True)
    assert write_headers["X-XSRF-Token"] == "fresh-token-123"  # header side
    assert "XSRF-TOKEN=fresh-token-123" in write_headers["Cookie"]


def test_absorb_cookies_bp_xsrf_name():
    """The XSRF token cookie is captured whatever its exact name (e.g. BP-XSRF-Token)."""
    api = MockEnphaseAPI()
    api._absorb_cookies({"BP-XSRF-Token": "bp-token-9"})
    assert api.xsrf_token == "bp-token-9"


def test_login_wall_does_not_corrupt_session():
    """An HTML login-wall response must NOT merge its anonymous cookies into our live session."""
    api = MockEnphaseAPI()
    api.eauth_token = "tok"
    api.cookie_header = "_enlighten_4_session=good; e-auth=x"
    api.battery_config_variant = "cookie_eauth"  # already on fallback, so no variant switch
    api.login_cooldown_until = datetime.now(timezone.utc) + timedelta(hours=1)  # block re-login

    async def raw_login_wall(method, url, headers=None, data=None, json_body=None, params=None):
        """Return an HTML login wall carrying a fresh anonymous session cookie."""
        return 200, None, "<!DOCTYPE html><html>please sign in</html>", {"_enlighten_4_session": "ANONYMOUS", "XSRF-TOKEN": "wall"}

    api.request_raw = raw_login_wall
    result = run_async(api.request_json("GET", "/service/batteryConfig/api/v1/profile/12345", family="battery_config"))
    assert result is None  # login wall is treated as failure
    assert api.cookie_header == "_enlighten_4_session=good; e-auth=x"  # session cookie NOT clobbered
    assert api.xsrf_token != "wall"  # no XSRF captured from a failed/login-wall response


def test_get_battery_status_percent_soc():
    """Site current_charge like '0%' must parse; capacity-weighted SOC uses storages."""
    api = MockEnphaseAPI()
    payload = {
        "current_charge": "50%",
        "available_energy": 10.0,
        "max_capacity": 20.0,
        "max_power": 6.33,
        "storages": [],  # no per-battery breakdown -> fall back to current_charge
    }
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, payload)
    run_async(api.get_battery_status("12345"))
    assert api.battery_status["12345"]["soc_percent"] == 50.0  # "50%" fallback parsed
    assert api.battery_status["12345"]["max_power_kw"] == 6.33


def test_today_channel_kwh():
    """today_channel_kwh reads today's per-channel total (Wh) and converts to kWh, 0.0 if absent."""
    from enphase import today_channel_kwh

    today = {"totals": {"production": 45287, "consumption": 12000}}
    assert today_channel_kwh(today, "production") == 45.287  # 45287 Wh -> 45.287 kWh
    assert today_channel_kwh(today, "consumption") == 12.0
    assert today_channel_kwh(today, "import") == 0.0  # channel absent -> 0
    assert today_channel_kwh({"totals": {"production": "N/A"}}, "production") == 0.0
    assert today_channel_kwh({}, "production") == 0.0
    # Battery charge/discharge/export have no single total - summed from source_dest flow components.
    flows = {"totals": {"solar_battery": 3000, "grid_battery": 1000, "battery_home": 2500, "battery_grid": 500, "solar_grid": 4000}}
    assert today_channel_kwh(flows, "charge") == 4.0  # solar_battery + grid_battery = 4000 Wh
    assert today_channel_kwh(flows, "discharge") == 3.0  # battery_home + battery_grid = 3000 Wh
    assert today_channel_kwh(flows, "export") == 4.5  # solar_grid + battery_grid = 4500 Wh
    # A direct total key wins over the flow sum when present.
    assert today_channel_kwh({"totals": {"charge": 9000, "solar_battery": 1000}}, "charge") == 9.0


# A real DataMsg captured from the Enlighten livestream topic (site exporting on a sunny afternoon):
# pv 4632.8 W, storage 32.0 W, grid -2686.1 W, load 1978.7 W, soc 100%.
LIVESTREAM_FRAME = base64.b64decode(
    "CAEQwIQ9GogBChYI7+GaAhDv4ZoCGgTv4ZoCIgTv4ZoCEhIIgPoBEPP6ARoDgPoBIgPz+gEaLgjZhtz+//////8BELLiwf7//////wEaCtmG3P7//////wEiCrLiwf7//////wEiEgjI4ngQlL9eGgPI4ngiA5S/XigCMGQ6BhoBACIBAEAGSAFaBghkEKCcASABKAUyAhACMgQIARACMgQIAhABMgQIAxAB"
)


def test_decode_livestream_message():
    """A livestream DataMsg decodes to watts per channel plus SOC.

    agg_p_mw is milliwatts. Signs follow Predbat's convention: grid negative when exporting,
    battery positive when discharging.
    """
    from enphase import decode_livestream_message

    reading = decode_livestream_message(LIVESTREAM_FRAME)
    assert reading == {"pv": 4632.8, "battery": 32.0, "grid": -2686.1, "load": 1978.7, "soc": 100}


def test_decode_livestream_message_balances():
    """The decoded channels satisfy the energy balance load = pv + grid + battery."""
    from enphase import decode_livestream_message

    r = decode_livestream_message(LIVESTREAM_FRAME)
    assert abs((r["pv"] + r["grid"] + r["battery"]) - r["load"]) < 0.05


def test_decode_livestream_message_rejects_rubbish():
    """A payload that is not a DataMsg returns None rather than raising."""
    from enphase import decode_livestream_message

    assert decode_livestream_message(b"\xff\xff\xff\xff not protobuf") is None


def test_livestream_username_carries_the_authorizer_credentials():
    """The MQTT username is the query-string blob AWS IoT's custom authorizer expects.

    The WebSocket URL carries no query parameters - the browser cannot set custom headers on a
    WebSocket - so the authorizer name, token and signature all travel in the CONNECT username.
    """
    from enphase import livestream_username

    boot = {
        "aws_authorizer": "aws-lambda-authoriser-prod",
        "aws_token_key": "enph_token",
        "aws_token_value": "tok123",
        "aws_digest": "sig+with/reserved=chars",
    }
    user = livestream_username(boot, "5667604")
    assert user.startswith("?")
    assert "x-amz-customauthorizer-name=aws-lambda-authoriser-prod" in user
    assert "enph_token=tok123" in user
    assert "site-id=5667604" in user
    # The digest is base64 and must be percent-encoded, not passed raw
    from urllib.parse import quote_plus

    assert f"x-amz-customauthorizer-signature={quote_plus(boot['aws_digest'])}" in user
    assert boot["aws_digest"] not in user


def test_gateway_serial_read_from_today():
    """The livestream bootstrap needs the gateway serial, which /today already carries."""
    from enphase import gateway_serial

    assert gateway_serial({"serial": "122530006866"}) == "122530006866"
    assert gateway_serial({}) is None


BUCKET_START = 1783724400  # local midnight of the day the /today buckets belong to
FROZEN_NOW_TS = BUCKET_START + int(82.5 * 900)  # inside index 82, so the settled bucket read is 80


def _publish_with_buckets(api, production=250, imp=100, exp=0, charge=200, discharge=0):
    """Publish a site from /today buckets; the defaults give pv 1000 W, importing 400 W, charging 800 W."""
    start = BUCKET_START

    def bucket(value):
        """Return a 96-slot Wh array with the bucket read by publish_data set to value."""
        out = [0] * 96
        out[80] = value
        return out

    api.today["12345"] = {
        "totals": {},
        "arrays": {"production": bucket(production), "import": bucket(imp), "export": bucket(exp), "charge": bucket(charge), "discharge": bucket(discharge)},
        "start_time": start,
        "interval_length": 900,
    }
    import enphase as enphase_module

    original = enphase_module.datetime

    class _Fixed(original):
        @classmethod
        def now(cls, tz=None):
            """Return a time inside index 82, so the settled bucket publish_data reads is 80."""
            return original.fromtimestamp(FROZEN_NOW_TS, tz)

    enphase_module.datetime = _Fixed
    try:
        run_async(api.publish_data("12345"))
    finally:
        enphase_module.datetime = original
    base = "sensor.predbat_enphase_12345"
    return {name: api.dashboard_items[f"{base}_{name}_power"]["state"] for name in ("pv", "grid", "battery", "load")}


def test_publish_prefers_the_measured_livestream_reading():
    """When a livestream reading is available the power sensors use it, not the energy buckets.

    The livestream channels are metered, instantaneous and include a real house load, so they beat
    the 15-minute buckets on every count.
    """
    api = MockEnphaseAPI()
    api.live_power["12345"] = {"pv": 4632.8, "battery": 32.0, "grid": -2686.1, "load": 1978.7, "soc": 100, "read_ts": FROZEN_NOW_TS - 60}
    published = _publish_with_buckets(api)
    assert published == {"pv": 4632.8, "grid": 2686.1, "battery": 32.0, "load": 1978.7}  # grid flipped to +export


def test_live_power_is_never_persisted():
    """Livestream readings stay in memory only.

    They are instantaneous and carry no usable timestamp of their own, so restoring one from the
    cache after a restart would republish an old measurement as if it were current - and the
    refresh gate can be satisfied by the restored age, so nothing would immediately correct it.
    """
    from enphase import ENPHASE_CACHE_KEYS

    assert "live_power" not in ENPHASE_CACHE_KEYS


def test_failed_live_read_keeps_the_recent_reading():
    """A failed read leaves the last reading in place so a blip does not flip the sensors.

    The bucket fallback lags 15-30 minutes, so bouncing onto it for one missed cycle would be a
    bigger step than simply holding the measurement a little longer.
    """
    api = MockEnphaseAPI()
    api.today["12345"] = {"serial": "122530006866"}
    reading = {"pv": 4632.8, "battery": 32.0, "grid": -2686.1, "load": 1978.7, "soc": 100, "read_ts": FROZEN_NOW_TS - 60}
    api.live_power["12345"] = dict(reading)
    # No canned response for the bootstrap, so it 404s and the read fails
    assert run_async(api.get_live_power("12345")) is None
    assert api.live_power["12345"] == reading


def test_live_reading_older_than_the_window_falls_back_to_buckets():
    """Once a reading passes ENPHASE_LIVE_MAX_AGE it is ignored in favour of the bucket values.

    Livestream readings are instantaneous and carry no usable timestamp of their own, so an old one
    must not keep being published as though it were current.
    """
    from enphase import ENPHASE_LIVE_MAX_AGE_MINUTES

    api = MockEnphaseAPI()
    api.live_power["12345"] = {"pv": 4632.8, "battery": 32.0, "grid": -2686.1, "load": 1978.7, "soc": 100, "read_ts": FROZEN_NOW_TS - (ENPHASE_LIVE_MAX_AGE_MINUTES * 60 + 1)}
    published = _publish_with_buckets(api)
    assert published["pv"] == 1000.0  # bucket value, not the stale 4632.8
    assert published["grid"] == -400.0


def test_grid_power_is_positive_when_exporting():
    """Grid power follows Predbat's convention: positive exporting, negative importing.

    web.py's power flow reads `grid_power >= 10` as exporting, and sigenergy documents the same.
    The Enphase channels are the other way round (a livestream grid reading is negative while
    exporting, and the /today buckets give import - export), so both paths have to be flipped.
    """
    api = MockEnphaseAPI()
    api.live_power["12345"] = {"pv": 4632.8, "battery": 32.0, "grid": -2686.1, "load": 1978.7, "soc": 100, "read_ts": FROZEN_NOW_TS - 60}
    published = _publish_with_buckets(api)
    assert published["grid"] == 2686.1  # exporting 2.7 kW -> positive


def test_grid_power_from_buckets_is_positive_when_exporting():
    """The bucket fallback follows the same convention as the livestream."""
    api = MockEnphaseAPI()
    published = _publish_with_buckets(api, production=250, imp=0, exp=100, charge=0, discharge=0)
    assert published["grid"] == 400.0  # 100 Wh exported over a 15-min bucket


def test_published_power_satisfies_the_predbat_energy_balance():
    """With Predbat's signs the balance is load = pv + battery - grid, not pv + battery + grid."""
    api = MockEnphaseAPI()
    published = _publish_with_buckets(api)
    assert published["load"] == published["pv"] + published["battery"] - published["grid"]


def test_publish_falls_back_to_buckets_without_a_livestream_reading():
    """With no livestream reading all four sensors fall back to the settled bucket values.

    Load falls back to the energy-balance residual, so the four still agree and a power-flow
    display still balances - a livestream failure degrades the sensors rather than blanking them.
    """
    api = MockEnphaseAPI()
    published = _publish_with_buckets(api)
    assert published["pv"] == 1000.0
    assert published["grid"] == -400.0  # importing
    assert published["battery"] == -800.0  # charging
    assert published["load"] == 600.0  # 1000 - 800 + 400
    assert published["load"] == published["pv"] + published["battery"] - published["grid"]


def test_interval_power():
    """interval_power converts a settled 15-minute Wh bucket into watts.

    The bucket that has only just closed is still being back-filled by the cloud - first read it
    returns roughly a third of its eventual value, then it corrects upward - so reading it makes
    the power sensors saw-tooth on every bucket rollover. Step back to a bucket that has stopped
    changing instead.
    """
    from enphase import interval_power

    # 96 fifteen-minute buckets from midnight; interval_length 900s.
    start = 1783724400
    interval = 900
    values = [0] * 96
    values[80] = 199  # settled bucket: 199 Wh / 0.25h = 796 W
    values[81] = 61  # just-closed bucket, still filling - must not be used
    now_ts = start + int(82.5 * interval)  # current index 82, just-closed 81, settled 80
    assert interval_power(values, start, interval, now_ts) == 796.0
    # Missing/empty data -> 0
    assert interval_power([], start, interval, now_ts) == 0.0
    assert interval_power(values, None, interval, now_ts) == 0.0
    assert interval_power(values, start, 0, now_ts) == 0.0


def test_interval_power_clamps_at_start_of_day():
    """Before enough buckets exist to settle, interval_power clamps to the first bucket."""
    from enphase import interval_power

    start = 1783724400
    values = [7] + [0] * 95
    assert interval_power(values, start, 900, start + 450) == 28.0  # 7 Wh / 0.25h, index clamped to 0


def _api_with_today_buckets(production, imp, exp, charge, discharge):
    """Build a mock API whose settled bucket holds the given per-channel Wh values."""
    api = MockEnphaseAPI()
    now = datetime.now(timezone.utc).timestamp()
    interval = 900
    settled = 80  # current index 82, just-closed 81, settled 80
    start = now - 82.5 * interval

    def arr(value, filler):
        """Return a 96-bucket array with the settled bucket set and a decoy in the just-closed one."""
        out = [0] * 96
        out[settled] = value
        out[settled + 1] = filler  # partially filled bucket that must be ignored
        return out

    api.today["12345"] = {
        "totals": {},
        "arrays": {
            "production": arr(production, 9999),
            "import": arr(imp, 9999),
            "export": arr(exp, 0),
            "charge": arr(charge, 0),
            "discharge": arr(discharge, 9999),
        },
        "start_time": start,
        "interval_length": interval,
    }
    return api


def _published_power(api):
    """Return the four published power sensor states as floats."""
    base = "sensor.predbat_enphase_12345"
    return tuple(float(api.dashboard_items[f"{base}_{name}_power"]["state"]) for name in ("pv", "grid", "battery", "load"))


def test_load_power_is_derived_from_the_other_channels():
    """Load is the energy-balance residual: pv + battery - grid, in Predbat's signs.

    The cloud's own consumption channel is exactly this sum, and `get_latest_power` reports
    production rather than consumption, so publishing that as load made the load sensor track PV.
    """
    # 250 Wh pv, 100 Wh import, 0 export, 0 charge, 25 Wh discharge over a 15-min bucket (x4 -> W)
    api = _api_with_today_buckets(production=250, imp=100, exp=0, charge=0, discharge=25)
    run_async(api.publish_data("12345"))
    pv, grid, battery, load = _published_power(api)
    assert (pv, grid, battery) == (1000.0, -400.0, 100.0)  # grid negative: importing
    assert load == 1500.0
    assert load == pv + battery - grid  # the power-flow card must balance


def test_load_power_never_goes_negative():
    """A negative residual is clamped to zero rather than published as negative house load.

    Measurement skew between the micros, CT clamps and battery telemetry makes the residual
    unphysical while the battery is cycling hard; a negative house load breaks the power flow card.
    """
    # Heavy grid charging: import 1461 Wh, charge 1796 Wh -> residual is negative
    api = _api_with_today_buckets(production=0, imp=1461, exp=714, charge=1796, discharge=203)
    run_async(api.publish_data("12345"))
    pv, grid, battery, load = _published_power(api)
    assert pv + battery - grid < 0  # the raw residual really is negative
    assert load == 0.0


def test_power_sensors_ignore_the_unsettled_bucket():
    """Every power sensor reads the settled bucket, not the one that just closed."""
    api = _api_with_today_buckets(production=250, imp=100, exp=0, charge=0, discharge=25)
    run_async(api.publish_data("12345"))
    pv, _, _, _ = _published_power(api)
    assert pv == 1000.0  # 9999 Wh decoy sits in the just-closed bucket


def test_get_schedules_parses_families():
    """Schedules read stores cfg/dtg/rbd entries (real detail shape with scheduleId) and dtg support."""
    api = MockEnphaseAPI()
    # Real detail shape from a battery account: scheduleId (not id), scheduleStatus per family.
    payload = {
        "type": "BATTERY_SCHEDULES_CONFIG",
        "cfg": {"scheduleStatus": "active", "count": 1, "details": [{"scheduleId": "2e2e08a8-b3b7", "startTime": "01:10", "endTime": "05:29", "limit": 100, "scheduleType": "CFG", "days": [1, 2, 3, 4, 5, 6, 7], "isDeleted": False, "isEnabled": True}]},
        "dtg": {"scheduleStatus": "not_supported", "count": 0, "details": []},
        "rbd": {"scheduleStatus": "active", "count": 0, "details": []},
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, payload)
    run_async(api.get_schedules("12345"))
    cfg = api.schedules["12345"]["cfg"]
    assert cfg["id"] == "2e2e08a8-b3b7"  # sourced from scheduleId
    assert cfg["startTime"] == "01:10" and cfg["endTime"] == "05:29"
    assert cfg["limit"] == 100 and cfg["enabled"] is True and cfg["supported"] is True
    assert cfg["count"] == 1
    assert api.dtg_supported("12345") is False  # 'not_supported' status


def test_automatic_config():
    """automatic_config points every inverter arg at the published entities."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.battery_status["12345"] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": []}
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    _apply_legacy(api)
    args = api.args_set
    assert args["inverter_type"] == ["EnphaseCloud"]
    assert args["num_inverters"] == 1
    assert args["soc_percent"] == ["sensor.predbat_enphase_12345_soc_percent"]
    assert args["soc_max"] == ["sensor.predbat_enphase_12345_battery_capacity"]
    assert args["battery_rate_max"] == ["sensor.predbat_enphase_12345_battery_rate_max"]
    assert args["load_today"] == ["sensor.predbat_enphase_12345_load_today"]
    assert args["import_today"] == ["sensor.predbat_enphase_12345_import_today"]
    assert args["export_today"] == ["sensor.predbat_enphase_12345_export_today"]
    assert args["pv_today"] == ["sensor.predbat_enphase_12345_pv_today"]
    assert args["charge_start_time"] == ["select.predbat_enphase_12345_battery_schedule_charge_start_time"]
    assert args["charge_limit"] == ["number.predbat_enphase_12345_battery_schedule_charge_soc"]
    assert args["scheduled_charge_enable"] == ["switch.predbat_enphase_12345_battery_schedule_charge_enable"]
    assert args["scheduled_discharge_enable"] == ["switch.predbat_enphase_12345_battery_schedule_export_enable"]
    assert args["discharge_start_time"] == ["select.predbat_enphase_12345_battery_schedule_export_start_time"]
    assert args["discharge_target_soc"] == ["number.predbat_enphase_12345_battery_schedule_export_soc"]
    assert args["reserve"] == ["number.predbat_enphase_12345_battery_schedule_reserve"]
    assert args["battery_min_soc"] == ["sensor.predbat_enphase_12345_battery_reserve_min"]
    assert args["inverter_time"] == ["sensor.predbat_enphase_12345_inverter_time"]
    assert args["schedule_write_button"] == ["switch.predbat_enphase_12345_battery_schedule_charge_write"]
    # export_limit is left unset so the user's apps.yaml value (if any) is respected.
    assert "export_limit" not in args


def test_automatic_config_no_dtg_blocked():
    """A site without DTG (export) support is not configured - Predbat needs export control."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.battery_status["12345"] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": []}
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": False}, "rbd": {"supported": True}}
    assert api._configure_blocker() == "Enphase API: Discharge-to-grid (DTG) scheduling not supported on this site, cannot configure", api._configure_blocker()
    assert api._legacy_bindings() == {}
    assert "inverter_type" not in api.args_set


def test_automatic_config_no_charge_support_blocked():
    """A battery site that does not support CFG (charge-from-grid) scheduling is not configured."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.battery_status["12345"] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": []}
    # Has a battery, but charge scheduling is not supported
    api.schedules["12345"] = {"cfg": {"supported": False}, "dtg": {"supported": False}, "rbd": {"supported": True}}
    assert api._configure_blocker() == "Enphase API: Charge-from-grid (CFG) scheduling not supported on this site, cannot configure", api._configure_blocker()
    assert api._legacy_bindings() == {}
    assert "inverter_type" not in api.args_set


def test_get_schedules_supported_from_status():
    """scheduleStatus 'active' marks a family supported; the real battery-less response is handled."""
    api = MockEnphaseAPI()
    # Real response shape for a site (no scheduleSupported / details fields, just status + count)
    payload = {"type": "BATTERY_SCHEDULES_CONFIG", "cfg": {"scheduleStatus": "active", "count": 0}, "dtg": {"scheduleStatus": "not_supported", "count": 0}, "rbd": {"scheduleStatus": "active", "count": 0}}
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, payload)
    run_async(api.get_schedules("12345"))
    assert api.schedules["12345"]["cfg"]["supported"] is True
    assert api.schedules["12345"]["cfg"]["count"] == 0
    assert api.schedules["12345"]["cfg"]["status"] == "active"
    assert api.dtg_supported("12345") is False  # 'not_supported' status


def test_get_schedules_pending_family_is_still_supported():
    """A family whose scheduleStatus is 'pending' is supported - a write is in flight, that is all.

    The cloud reports a family as 'pending' while a schedule change settles on the gateway, which
    happens right after any write Predbat makes. Treating that as unsupported made Predbat decide
    the site could not do charge-from-grid at all and abandon automatic configuration, even with an
    active schedule sitting in the family.
    """
    api = MockEnphaseAPI()
    detail = {"scheduleId": "c1", "startTime": "04:30", "endTime": "04:40", "limit": 5, "scheduleType": "CFG", "isDeleted": False, "isEnabled": True, "scheduleStatus": "active"}
    payload = {
        "type": "BATTERY_SCHEDULES_CONFIG",
        "cfg": {"scheduleStatus": "pending", "count": 1, "details": [detail]},
        "dtg": {"scheduleStatus": "pending", "count": 1, "details": [dict(detail, scheduleId="d1", scheduleType="DTG")]},
        "rbd": {"scheduleStatus": "active", "count": 0},
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, payload)
    run_async(api.get_schedules("12345"))
    assert api.schedules["12345"]["cfg"]["supported"] is True
    assert api.dtg_supported("12345") is True


def test_inverter_def_enphase():
    """EnphaseCloud INVERTER_DEF exists with the agreed capability flags."""
    from config import INVERTER_DEF

    idef = INVERTER_DEF["EnphaseCloud"]
    assert idef["has_rest_api"] is False
    assert idef["has_target_soc"] is True
    assert idef["time_button_press"] is True
    assert idef["charge_time_entity_is_option"] is True
    assert idef["can_span_midnight"] is False
    assert idef["target_soc_used_for_discharge"] is True
    assert idef["reserve_above_soc_charges_from_grid"] is True


def test_run_first_polls_all_tiers():
    """First run() logs in, fetches every tier and publishes."""
    api = MockEnphaseAPI()
    # prime auth short-circuit
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, BATTERY_STATUS_PAYLOAD)
    api.set_http_response("/pv/systems/12345/today", 200, {"stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/12345/get_latest_power", 200, {"latest_power": {"value": 450, "units": "w", "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {"profile": "self-consumption", "batteryBackupPercentage": 20})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25})
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    result = run_async(api.run(0, True))
    assert result
    assert api.battery_status["12345"]["soc_percent"] == 55.0
    assert api.profile["12345"]["reserve"] == 20
    assert api.latest_power["12345"]["watts"] == 450


def test_run_reconciles_schedule_periodically_not_every_poll():
    """run() reconciles on the schedule_sync tier, not on every 60-second poll.

    Independent of the write-switch trigger, so a missed/dropped trigger cannot leave the cloud
    diverged from the plan indefinitely (#4461) - but it must still respect its own refresh tier
    rather than reconciling on every call.
    """
    api = MockEnphaseAPI()
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.set_http_response("/pv/settings/12345/battery_status.json", 200, BATTERY_STATUS_PAYLOAD)
    api.set_http_response("/pv/systems/12345/today", 200, {"stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/12345/get_latest_power", 200, {"latest_power": {"value": 450, "units": "w", "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {"profile": "self-consumption", "batteryBackupPercentage": 20})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25})
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    assert run_async(api.run(0, True))
    assert "schedule_sync" in api.data_age
    calls_after_first = len(api.request_log)

    run_async(api.run(60, False))  # well within ENPHASE_REFRESH_SCHEDULE_SYNC minutes
    assert len(api.request_log) == calls_after_first  # no further schedule GET issued

    api.data_age["schedule_sync"] = datetime.now(timezone.utc) - timedelta(minutes=ENPHASE_REFRESH_SCHEDULE_SYNC + 1)
    run_async(api.run(120, False))
    assert len(api.request_log) > calls_after_first  # tier elapsed - reconciled again


def test_log_api_call_redacts_token():
    """API-call logging redacts JWT token fields and truncates long bodies, and is gated by debug_api."""
    api = MockEnphaseAPI()
    captured = []
    api.log = lambda message: captured.append(message)

    api.debug_api = True
    api._log_api_call("GET", "/users/self/token", None, 200, {"token": "secret-jwt-value", "expires_at": 123}, "")
    assert len(captured) == 1
    assert "secret-jwt-value" not in captured[0]
    assert "***redacted***" in captured[0]
    assert "expires_at" in captured[0]

    # When disabled, nothing is logged
    captured.clear()
    api.debug_api = False
    api._log_api_call("GET", "/pv/settings/1/battery_status.json", None, 200, {"x": 1}, "")
    assert captured == []


def test_log_api_call_redacts_livestream_credentials():
    """The livestream bootstrap's token and signature must never reach the log.

    Predbat logs are routinely shared for debugging, and this response carries live credentials
    for the account's AWS IoT stream.
    """
    api = MockEnphaseAPI()
    captured = []
    api.log = lambda message: captured.append(message)
    api.debug_api = True
    api._log_api_call(
        "GET",
        "/pv/aws_sigv4/livestream.json",
        {"serial_num": "122530006866"},
        200,
        {"aws_token_value": "token-must-not-be-logged", "aws_digest": "signature-must-not-be-logged", "aws_iot_endpoint": "iot.example.com", "live_stream_topic": "v1/live-stream/abc123"},
        "",
    )
    assert "token-must-not-be-logged" not in captured[0]
    assert "signature-must-not-be-logged" not in captured[0]
    # Non-secret fields are still logged, so the call remains diagnosable
    assert "iot.example.com" in captured[0]
    assert "v1/live-stream/abc123" in captured[0]


def test_login_dedupes_sites():
    """Duplicate sites in the search response collapse to a single entry (no double-publish)."""
    api = MockEnphaseAPI()
    jwt = "eyJhbGciOiJIUzI1NiJ9." + _b64({"user_id": "9999", "exp": 4102444800}) + ".sig"
    api.set_http_response("/login/login.json", 200, {"success": True, "session_id": "sess1"})
    api.set_http_response("/users/self/token", 200, {"token": jwt})
    # Enlighten returns the same site twice
    api.set_http_response("/app-api/search_sites.json", 200, [{"site_id": 2627346, "name": "Home"}, {"site_id": 2627346, "name": "Home"}])
    assert run_async(api.login()) is True
    assert len(api.sites) == 1
    assert api.sites[0]["site_id"] == "2627346"


def test_run_single_site_publishes_once():
    """run() operates on one active site, so duplicate site entries publish sensors only once."""
    api = MockEnphaseAPI()
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    # Two identical site entries (as an un-deduped cache might hold)
    api.sites = [{"site_id": "2627346", "name": "Home"}, {"site_id": "2627346", "name": "Home"}]
    api.set_http_response("/pv/settings/2627346/battery_status.json", 200, {"current_charge": "N/A", "storages": []})
    api.set_http_response("/pv/systems/2627346/today", 200, {"stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/2627346/get_latest_power", 200, {"latest_power": {"value": 454, "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/2627346", 200, {"profile": "self-consumption", "batteryBackupPercentage": 0})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/2627346", 200, {"chargeFromGrid": False})
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/2627346/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": False, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    # Count how many times the soc_percent sensor is published in one run cycle
    published = []
    real_dashboard_item = api.dashboard_item

    def counting_dashboard_item(entity_id, state, attributes, app=None):
        """Record publications of the soc_percent sensor."""
        if entity_id.endswith("_soc_percent"):
            published.append(entity_id)
        real_dashboard_item(entity_id, state, attributes, app)

    api.dashboard_item = counting_dashboard_item
    assert run_async(api.run(0, True)) is True
    assert published == ["sensor.predbat_enphase_2627346_soc_percent"]  # published exactly once, not twice


def test_run_startup_login_failure_keeps_startup_backoff():
    """A failed login at start-up is a failed start-up even with cached sites, so ComponentBase keeps retrying on its start-up backoff.

    Returning True here (cached sites) used to end start-up, after which run() was called every minute: login() logged
    its cooldown each minute and, once it got in, a site Predbat cannot drive failed every minute with no backoff.
    """
    api = MockEnphaseAPI()
    api.automatic = True
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Home"}]  # restored from the cache
    assert api.eauth_token is None
    assert run_async(api.run(0, True)) is False, "start-up is not done until a login succeeds"
    assert api.login_reject_count == 1, api.login_reject_count


def test_run_login_failure_after_startup_stays_alive_on_cache():
    """After start-up, a failed login with cached sites keeps the component alive on its cached data, as before."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Home"}]
    assert run_async(api.run(60, False)) is True
    api.sites = []
    assert run_async(api.run(120, False)) is False, "nothing cached: a failure"


def test_run_login_cooldown_logged_once_per_cooldown():
    """After start-up run() calls login() every minute; a cooldown is logged once, not on every cycle it suppresses, and a new cooldown once more."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Home"}]  # restored from the cache
    api.set_http_response("/login/login.json", 401, None)

    def suppressed():
        """The cooldown lines logged so far."""
        return [line for line in api.log_messages if "Login suppressed by cooldown" in line]

    assert run_async(api.run(60, False)) is True and api.login_reject_count == 1
    for seconds in (120, 180, 240):
        assert run_async(api.run(seconds, False)) is True
    assert len(suppressed()) == 1, suppressed()
    assert api.login_reject_count == 1, "no login attempted during the cooldown"
    api.login_cooldown_until = None  # the cooldown expires: the next attempt is rejected and starts a new one
    for seconds in (300, 360, 420):
        assert run_async(api.run(seconds, False)) is True
    assert api.login_reject_count == 2 and len(suppressed()) == 2, (api.login_reject_count, suppressed())


def test_run_no_battery_returns_false_without_raising():
    """A PV-only site (no controllable battery) must not crash automatic_config - run() returns False."""
    api = MockEnphaseAPI()
    api.automatic = True
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    api.sites = [{"site_id": "2627346", "name": "Home"}]
    # PV-only: battery_status has no capacity
    api.set_http_response("/pv/settings/2627346/battery_status.json", 200, {"current_charge": "N/A", "storages": []})
    api.set_http_response("/pv/systems/2627346/today", 200, {"stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/2627346/get_latest_power", 200, {"latest_power": {"value": 454, "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/2627346", 200, {"profile": "self-consumption", "batteryBackupPercentage": 0})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/2627346", 200, {"chargeFromGrid": False})
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/2627346/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": False, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    # Must return False (not raise), and must not have set inverter_type
    assert run_async(api.run(0, True)) is False
    assert "inverter_type" not in api.args_set
    # Sensors were still published (monitoring works)
    assert "sensor.predbat_enphase_2627346_pv_today" in api.dashboard_items


def test_get_today():
    """get_today normalises the /today payload into totals (Wh) and intra-day bucket metadata."""
    api = MockEnphaseAPI()
    payload = {"stats": [{"totals": {"production": 45287}, "production": [0, 100, 200], "start_time": 1783724400, "interval_length": 900}]}
    api.set_http_response("/pv/systems/12345/today", 200, payload)
    run_async(api.get_today("12345"))
    today = api.today["12345"]
    assert today["totals"] == {"production": 45287}
    assert today["arrays"]["production"] == [0, 100, 200]
    assert today["arrays"]["consumption"] == []  # missing channel -> empty
    assert today["interval_length"] == 900
    assert today["start_time"] == 1783724400


def test_publish_data_sensors():
    """publish_data creates the full monitoring sensor set from the /today totals and buckets."""
    api = MockEnphaseAPI()
    api.battery_status["12345"] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": []}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25}
    # today.totals are per-channel Wh totals for today; publish converts to kWh.
    start = 1783724400

    def _bucket(value):
        """Return a 96-bucket Wh array with the settled bucket (80) set to value."""
        out = [0] * 96
        out[80] = value
        return out

    api.today["12345"] = {
        "totals": {"production": 3500, "consumption": 2200, "import": 1000, "export": 400, "charge": 800, "discharge": 600},
        # 15-min buckets: pv 4000 W, import 400 W, charge 800 W -> load = 4000 + 400 - 800 = 3600 W
        "arrays": {"production": _bucket(1000), "import": _bucket(100), "export": _bucket(0), "charge": _bucket(200), "discharge": _bucket(0)},
        "start_time": start,
        "interval_length": 900,
    }
    # No livestream reading here, so the power sensors fall back to the /today buckets.
    # Freeze "now" so interval_power selects settled bucket 80 (current 82, just-closed 81).
    import enphase as enphase_module

    original_datetime = enphase_module.datetime

    class _FixedDatetime(original_datetime):
        @classmethod
        def now(cls, tz=None):
            """Return a fixed time inside interval index 82."""
            return original_datetime.fromtimestamp(start + int(82.5 * 900), tz)

    enphase_module.datetime = _FixedDatetime
    try:
        run_async(api.publish_data("12345"))
    finally:
        enphase_module.datetime = original_datetime
    items = api.dashboard_items
    assert items["sensor.predbat_enphase_12345_soc_percent"]["state"] == 55.0
    assert items["sensor.predbat_enphase_12345_battery_capacity"]["state"] == 10.0
    assert items["sensor.predbat_enphase_12345_battery_rate_max"]["state"] == 3840.0
    assert items["sensor.predbat_enphase_12345_pv_today"]["state"] == 3.5  # 3500 Wh -> 3.5 kWh
    assert items["sensor.predbat_enphase_12345_load_today"]["state"] == 2.2
    assert items["sensor.predbat_enphase_12345_import_today"]["state"] == 1.0
    assert items["sensor.predbat_enphase_12345_export_today"]["state"] == 0.4
    assert items["sensor.predbat_enphase_12345_battery_reserve_min"]["state"] == 5
    assert items["sensor.predbat_enphase_12345_pv_power"]["state"] == 4000.0  # 1000 Wh / 0.25h
    assert items["sensor.predbat_enphase_12345_grid_power"]["state"] == -400.0  # importing
    assert items["sensor.predbat_enphase_12345_battery_power"]["state"] == -800.0  # charging
    assert items["sensor.predbat_enphase_12345_load_power"]["state"] == 3600.0  # derived residual


def test_sync_local_schedule_from_cloud():
    """Control entities are seeded (once) from the real cloud reserve and schedule windows."""
    api = MockEnphaseAPI()
    site_id = "12345"
    api.profile[site_id] = {"profile": "self-consumption", "reserve": 30}
    api.schedules[site_id] = {
        "cfg": {"id": "c1", "startTime": "01:10", "endTime": "05:29", "limit": 100, "enabled": True, "supported": True},
        "dtg": {"id": "d1", "startTime": "23:30", "endTime": "00:10", "limit": 30, "enabled": False, "supported": True},
        "rbd": {"id": None, "startTime": None, "endTime": None, "limit": None, "enabled": False, "supported": True},
    }
    api.sync_local_schedule_from_cloud(site_id)
    local = api.local_schedule[site_id]
    assert local["reserve"] == 30  # matches the cloud batteryBackupPercentage, not the default 0
    assert local["charge"]["start_time"] == "01:10:00"
    assert local["charge"]["end_time"] == "05:29:00"
    assert local["charge"]["soc"] == 100
    assert local["charge"]["enable"] is True
    assert local["export"]["start_time"] == "23:30:00"
    assert local["export"]["enable"] is False

    # Published control entities now reflect the seeded values, not defaults.
    api.battery_settings[site_id] = {"veryLowSocMin": 5}
    run_async(api.publish_schedule_settings_ha(site_id))
    items = api.dashboard_items
    assert items["number.predbat_enphase_12345_battery_schedule_reserve"]["state"] == 30
    assert items["select.predbat_enphase_12345_battery_schedule_charge_start_time"]["state"] == "01:10:00"
    assert items["switch.predbat_enphase_12345_battery_schedule_charge_enable"]["state"] == "on"

    # Seeding is one-time: a later cloud change (or a user edit) is not clobbered by re-sync.
    local["reserve"] = 45  # simulate a Predbat/user edit
    api.profile[site_id]["reserve"] = 99  # cloud changed externally
    api.sync_local_schedule_from_cloud(site_id)
    assert api.local_schedule[site_id]["reserve"] == 45  # not re-seeded


def test_publish_schedule_entities():
    """Both the charge and export window controls are published (a configured inverter has DTG)."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.battery_settings["12345"] = {"veryLowSocMin": 5}
    run_async(api.publish_schedule_settings_ha("12345"))
    items = api.dashboard_items
    assert "select.predbat_enphase_12345_battery_schedule_charge_start_time" in items
    assert "number.predbat_enphase_12345_battery_schedule_charge_soc" in items
    assert "switch.predbat_enphase_12345_battery_schedule_charge_write" in items
    assert "number.predbat_enphase_12345_battery_schedule_reserve" in items
    assert "select.predbat_enphase_12345_battery_schedule_export_start_time" in items
    assert "number.predbat_enphase_12345_battery_schedule_export_soc" in items


def test_event_handlers_update_local_schedule():
    """select/number/switch events mutate the local schedule model."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False},
        "freeze": {"enable": False},
    }
    run_async(api.select_event("select.predbat_enphase_12345_battery_schedule_charge_start_time", "02:30:00"))
    assert api.local_schedule["12345"]["charge"]["start_time"] == "02:30:00"
    run_async(api.number_event("number.predbat_enphase_12345_battery_schedule_charge_soc", 85))
    assert api.local_schedule["12345"]["charge"]["soc"] == 85
    run_async(api.switch_event("switch.predbat_enphase_12345_battery_schedule_charge_enable", "turn_on"))
    assert api.local_schedule["12345"]["charge"]["enable"] is True


def test_reserve_number_event_writes_immediately():
    """A reserve number change is written to Enphase at once (like Fox), not deferred to the button."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 30}
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {"message": "success"})
    run_async(api.number_event("number.predbat_enphase_12345_battery_schedule_reserve", 25))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/profile/12345")]
    assert len(puts) == 1  # written immediately
    assert puts[0]["json"]["batteryBackupPercentage"] == 25
    assert api.profile["12345"]["reserve"] == 25  # cached
    # A no-op change (already 25) does not write again
    api.request_log.clear()
    run_async(api.number_event("number.predbat_enphase_12345_battery_schedule_reserve", 25))
    assert [r for r in api.request_log if r["method"] == "PUT"] == []


def test_write_switch_triggers_apply():
    """Turning on the write switch calls apply_battery_schedule for the site."""
    api = MockEnphaseAPI()
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}, "freeze": {"enable": False}}
    applied = []

    async def fake_apply(site_id):
        """Record the applied site."""
        applied.append(site_id)

    api.apply_battery_schedule = fake_apply
    run_async(api.switch_event("switch.predbat_enphase_12345_battery_schedule_charge_write", "turn_on"))
    assert applied == ["12345"]


def test_schedules_equal():
    """schedules_equal compares window, limit and enable state."""
    from enphase import schedules_equal

    cloud = {"id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}
    assert schedules_equal(cloud, "02:00", "05:00", 90, True)
    assert not schedules_equal(cloud, "02:00", "05:30", 90, True)
    assert not schedules_equal(cloud, "02:00", "05:00", 80, True)
    assert not schedules_equal(cloud, "02:00", "05:00", 90, False)
    assert not schedules_equal(None, "02:00", "05:00", 90, True)


def test_schedules_equal_none_limit():
    """schedules_equal must not crash when the cloud entry has a present-but-None limit key."""
    from enphase import schedules_equal

    cloud = {"id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": None, "enabled": True}
    # We want a specific limit but the cloud entry has none - not equal, no crash.
    assert not schedules_equal(cloud, "02:00", "05:00", 90, True)
    # We don't require a limit at all and windows match - equal.
    assert schedules_equal(cloud, "02:00", "05:00", None, True)


def test_apply_charge_schedule_creates():
    """apply writes a CFG schedule via POST when none exists, enabling charge-from-grid first."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": False, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}, "freeze": {"enable": False}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/acceptDisclaimer/12345", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    run_async(api.apply_battery_schedule("12345"))
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    assert len(posts) == 1
    body = posts[0]["json"]
    assert body["scheduleType"] == "CFG" and body["startTime"] == "02:00" and body["endTime"] == "05:00" and body["limit"] == 90 and body["isEnabled"] is True
    disclaimers = [r for r in api.request_log if "acceptDisclaimer" in r["path"]]
    assert len(disclaimers) == 1


def _apply_export_case(export_soc):
    """Run apply with a given export target SOC and return the schedule POST scheduleTypes."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "23:00:00", "end_time": "23:30:00", "soc": export_soc, "enable": True},
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    return posts


def test_apply_export_target_selects_dtg_rbd_or_none():
    """Export target drives the family: <99 -> DTG (real export), ==99 -> RBD (freeze), ==100 -> none."""
    # Freeze export: target exactly 99 -> restrict battery discharge (RBD), no DTG.
    freeze_posts = _apply_export_case(99)
    freeze_types = [p["json"]["scheduleType"] for p in freeze_posts]
    assert "RBD" in freeze_types and "DTG" not in freeze_types
    rbd = next(p["json"] for p in freeze_posts if p["json"]["scheduleType"] == "RBD")
    assert rbd["startTime"] == "23:00" and rbd["endTime"] == "23:30" and rbd["isEnabled"] is True

    # Real export: target below 99 -> DTG to that floor, no RBD.
    export_posts = _apply_export_case(30)
    export_types = [p["json"]["scheduleType"] for p in export_posts]
    assert "DTG" in export_types and "RBD" not in export_types
    dtg = next(p["json"] for p in export_posts if p["json"]["scheduleType"] == "DTG")
    assert dtg["limit"] == 30 and dtg["isEnabled"] is True

    # Target of 100 is the same as disabled: neither DTG nor RBD is written.
    none_posts = _apply_export_case(100)
    none_types = [p["json"]["scheduleType"] for p in none_posts]
    assert "DTG" not in none_types and "RBD" not in none_types


def test_apply_export_dtg_limit_clamped_to_reserve():
    """An export target below the reserve is clamped up to the reserve (Enphase won't go below it)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 30}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 30,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 10, "enable": True},  # target 10 < reserve 30
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    dtg = next(r["json"] for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules") and r["json"]["scheduleType"] == "DTG")
    assert dtg["limit"] == 30  # clamped up to the reserve, not the requested 10
    assert dtg["isEnabled"] is True


def test_apply_updates_existing_by_id():
    """apply uses PUT /schedules/<id> when the family already has a schedule."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "enabled": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}, "freeze": {"enable": False}}
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules/u1", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})  # activation PUT
    # The pre-write re-read (#4461) must still show the *old* cloud state (matching the initial
    # cache below), or the write would look like a no-op before it is even attempted.
    api.set_http_response(
        "/service/batteryConfig/api/v1/battery/sites/12345/schedules",
        200,
        {"cfg": {"scheduleSupported": True, "details": [{"id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "isEnabled": True}]}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}},
    )
    run_async(api.apply_battery_schedule("12345"))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/schedules/u1")]
    assert len(puts) == 1
    # On success the cached cloud copy is optimistically updated to the written state (no re-read on update).
    cfg = api.schedules["12345"]["cfg"]
    assert cfg["startTime"] == "02:00" and cfg["endTime"] == "05:00" and cfg["limit"] == 90 and cfg["enabled"] is True
    assert cfg["id"] == "u1"  # id preserved


def test_apply_caches_write_no_rewrite():
    """After a successful update, a second apply with the same desired state issues no write (cache hit)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "enabled": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules/u1", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})  # activation PUT
    run_async(api.apply_battery_schedule("12345"))
    run_async(api.apply_battery_schedule("12345"))  # second apply, unchanged desired state
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/schedules/u1")]
    assert len(puts) == 1  # written once, not re-written (optimistic cache prevents churn)


def test_set_reserve_caches_written_value():
    """set_reserve optimistically caches the written reserve on success (no confirm re-read needed)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 30}
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {"message": "success"})
    run_async(api.set_reserve("12345", 25))
    assert api.profile["12345"]["reserve"] == 25


def test_apply_no_change_no_write():
    """apply issues no schedule writes when cloud already matches the local schedule."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}, "freeze": {"enable": False}}
    run_async(api.apply_battery_schedule("12345"))
    writes = [r for r in api.request_log if r["method"] in ("POST", "PUT")]
    assert writes == []


def test_activate_cfg_mode():
    """_activate_cfg_mode PUTs batterySettings with acceptedItcDisclaimer to transition CFG from pending to active."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api._activate_cfg_mode("12345"))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    assert len(puts) == 1
    body = puts[0]["json"]
    assert body["chargeFromGrid"] is True
    assert "acceptedItcDisclaimer" in body
    # Verify required query params are sent
    assert puts[0].get("params") == {"source": "enho", "userId": "9999"}
    # Timestamp must be a recent UTC ISO-8601 string (e.g. "2026-07-14T20:25:00+00:00")
    from datetime import datetime as dt, timezone as tz

    parsed = dt.fromisoformat(body["acceptedItcDisclaimer"])
    age = (dt.now(tz.utc) - parsed).total_seconds()
    assert -5 <= age <= 60, f"acceptedItcDisclaimer age {age}s outside [-5, 60] — stale or future timestamp"
    # Cached battery settings updated optimistically on success
    assert api.battery_settings["12345"]["chargeFromGrid"] is True


def test_apply_activates_cfg_after_write():
    """apply_battery_schedule activates CFG mode after a schedule write when charge is enabled."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": False, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    # _ensure_charge_from_grid paths
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/acceptDisclaimer/12345", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    # _write_schedule (POST) path
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    run_async(api.apply_battery_schedule("12345"))
    # CFG schedule was created (POST to schedules)
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    assert len(posts) == 1
    # Exactly one PUT to batterySettings: the activation call. The one-time disclaimer is a
    # separate acceptDisclaimer POST, and enabling chargeFromGrid is folded into the activation
    # PUT, so there is no redundant second batterySettings write.
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    assert len(puts) == 1
    activation_puts = [p for p in puts if p.get("json", {}).get("acceptedItcDisclaimer")]
    assert len(activation_puts) == 1
    assert activation_puts[0]["json"]["chargeFromGrid"] is True
    assert activation_puts[0].get("params") == {"source": "enho", "userId": "9999"}


def test_apply_no_activate_cfg_when_charge_disabled():
    """_activate_cfg_mode is NOT called when the charge window is disabled."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    # Only the CFG write (no cloud cfg exists, so it will POST to schedules).
    # charge is disabled, so no activation call.
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    run_async(api.apply_battery_schedule("12345"))
    # No PUTs to batterySettings (no _ensure_charge_from_grid, no _activate_cfg_mode)
    puts = [r for r in api.request_log if r["method"] == "PUT" and "batterySettings" in r["path"]]
    assert puts == []


def test_apply_no_activate_cfg_when_unchanged():
    """_activate_cfg_mode is NOT called when the CFG schedule already matches (no-op write)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    # Cloud CFG already matches the local desired state
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    run_async(api.apply_battery_schedule("12345"))
    # No writes at all (schedules_match -> True, _ensure_charge_from_grid already done)
    writes = [r for r in api.request_log if r["method"] in ("POST", "PUT")]
    assert writes == []


def test_activate_dtg_mode():
    """_activate_dtg_mode PUTs batterySettings with dtgControl.enabled to transition DTG from pending to active."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api._activate_dtg_mode("12345"))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    assert len(puts) == 1
    body = puts[0]["json"]
    assert body == {"dtgControl": {"enabled": True}}
    # Verify required query params are sent
    assert puts[0].get("params") == {"source": "enho", "userId": "9999"}
    # Cached battery settings updated on success
    assert api.battery_settings["12345"]["dtgControl"]["enabled"] is True


def test_activate_rbd_mode():
    """_activate_rbd_mode PUTs batterySettings with rbdControl.enabled to transition RBD from pending to active."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api._activate_rbd_mode("12345"))
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    assert len(puts) == 1
    body = puts[0]["json"]
    assert body == {"rbdControl": {"enabled": True}}
    # Verify required query params are sent
    assert puts[0].get("params") == {"source": "enho", "userId": "9999"}
    assert api.battery_settings["12345"]["rbdControl"]["enabled"] is True


def test_apply_activates_dtg_after_write():
    """apply_battery_schedule activates DTG mode after a schedule write when real export is enabled."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 60, "enable": True},
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    # DTG schedule was created (POST to schedules with scheduleType DTG)
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    assert len(posts) == 1
    assert posts[0]["json"]["scheduleType"] == "DTG"
    # Activation PUT with dtgControl.enabled
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    activation = [p for p in puts if p.get("json", {}).get("dtgControl", {}).get("enabled") is True]
    assert len(activation) == 1
    assert activation[0].get("params") == {"source": "enho", "userId": "9999"}


def test_apply_activates_rbd_after_write():
    """apply_battery_schedule activates RBD mode after a schedule write when freeze export is enabled."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "22:00:00", "end_time": "23:00:00", "soc": 99, "enable": True},
    }
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    # RBD schedule was created (POST to schedules with scheduleType RBD)
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    assert len(posts) == 1
    assert posts[0]["json"]["scheduleType"] == "RBD"
    # Activation PUT with rbdControl.enabled
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    activation = [p for p in puts if p.get("json", {}).get("rbdControl", {}).get("enabled") is True]
    assert len(activation) == 1
    assert activation[0].get("params") == {"source": "enho", "userId": "9999"}


def test_apply_no_activate_dtg_when_export_disabled():
    """_activate_dtg_mode is NOT called when export is disabled (no real or freeze export)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False},
    }
    # No schedule write (no cloud DTG, export disabled → enabled=False, _write_schedule returns False)
    # No HTTP needed — nothing is written.
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    run_async(api.apply_battery_schedule("12345"))
    # No PUTs to batterySettings (no activation for DTG or RBD)
    puts = [r for r in api.request_log if r["method"] == "PUT" and "batterySettings" in r["path"]]
    assert puts == []


def test_apply_no_activate_dtg_when_freeze_not_real_export():
    """_activate_dtg_mode is NOT called for freeze export (soc == 99 triggers RBD, not DTG)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "22:00:00", "end_time": "23:00:00", "soc": 99, "enable": True},
    }
    # DTG is not written (real_export=False when soc==99), but RBD is.
    api.set_http_response("/service/batteryConfig/api/v1/battery/sites/12345/schedules", 200, {"cfg": {"scheduleSupported": True, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    # RBD schedule was created
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"].endswith("/schedules")]
    assert len(posts) == 1
    assert posts[0]["json"]["scheduleType"] == "RBD"
    # Activation PUTs: only rbdControl, no dtgControl
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    dtg_activation = [p for p in puts if p.get("json", {}).get("dtgControl")]
    rbd_activation = [p for p in puts if p.get("json", {}).get("rbdControl", {}).get("enabled") is True]
    assert dtg_activation == []
    assert len(rbd_activation) == 1


def test_apply_no_activate_dtg_when_unchanged():
    """_activate_dtg_mode is NOT called when the DTG schedule already matches (no-op write)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    # Cloud DTG already matches local desired state
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True, "id": "d1", "startTime": "16:00", "endTime": "19:00", "limit": 60, "enabled": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {
        "reserve": 20,
        "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 60, "enable": True},
    }
    run_async(api.apply_battery_schedule("12345"))
    # No writes at all (all schedules match cloud state, no reserve change)
    writes = [r for r in api.request_log if r["method"] in ("POST", "PUT")]
    assert writes == []


def test_activate_cfg_mode_failure_leaves_cache_untouched():
    """A failed CFG activation is tracked as a failure and does not poke the schedule cache.

    _reconcile_once always re-reads from the cloud on its next attempt, so there is nothing for
    activation to invalidate locally - unlike before #4461's reconcile rewrite.
    """
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}}
    # Set up a 404 response — activation will fail
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 404, {})
    ok = run_async(api._activate_cfg_mode("12345"))
    assert ok is False
    cached = api.schedules["12345"]["cfg"]
    assert cached["startTime"] == "02:00"  # untouched
    assert api.schedule_write_failed["12345"]["cfg"] is True


def test_activate_dtg_mode_failure_leaves_cache_untouched():
    """A failed DTG activation is tracked as a failure and does not poke the schedule cache."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.schedules["12345"] = {"dtg": {"supported": True, "id": "d1", "startTime": "16:00", "endTime": "19:00", "limit": 60, "enabled": True}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 404, {})
    ok = run_async(api._activate_dtg_mode("12345"))
    assert ok is False
    cached = api.schedules["12345"]["dtg"]
    assert cached["startTime"] == "16:00"
    assert api.schedule_write_failed["12345"]["dtg"] is True


def test_activate_rbd_mode_failure_leaves_cache_untouched():
    """A failed RBD activation is tracked as a failure and does not poke the schedule cache."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.battery_settings.clear()
    api.schedules["12345"] = {"rbd": {"supported": True, "id": "r1", "startTime": "22:00", "endTime": "23:00", "limit": 99, "enabled": True}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 404, {})
    ok = run_async(api._activate_rbd_mode("12345"))
    assert ok is False
    cached = api.schedules["12345"]["rbd"]
    assert cached["startTime"] == "22:00"
    assert api.schedule_write_failed["12345"]["rbd"] is True


def test_apply_activates_pending_schedule_without_rewrite():
    """When a schedule matches but status is pending, activation is called without re-writing."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    # Cloud CFG already matches desired state BUT status is pending
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True, "status": "pending"}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    # Activation PUT succeeds
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    # No schedule write (schedules equal) but activation was called
    writes = [r for r in api.request_log if r["method"] in ("POST", "PUT") and "schedules" in r["path"]]
    assert writes == []
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"] == "/service/batteryConfig/api/v1/batterySettings/12345"]
    assert len(puts) == 1  # activation PUT, not the _ensure_charge_from_grid one


def test_is_schedule_pending_null_status_is_not_pending():
    """_is_schedule_pending must treat a None status as not-pending, not crash on None.lower().

    get_schedules always writes a "status" key (set to None when the cloud omits scheduleStatus),
    so the present-but-None case is the common one and must be handled without raising.
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"supported": True, "status": None}}
    assert api._is_schedule_pending("12345", "CFG") is False
    # And the genuine pending case still returns True
    api.schedules["12345"]["cfg"]["status"] = "PENDING"
    assert api._is_schedule_pending("12345", "CFG") is True


def test_apply_no_crash_when_cached_status_none():
    """apply_battery_schedule must not raise when a matching cached schedule has status None.

    Reproduces the get_schedules cache shape (status key present, value None) for a matching,
    enabled CFG schedule. Before the fix this hit None.lower() in _is_schedule_pending and
    aborted the whole apply.
    """
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {
        "cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True, "status": None},
        "dtg": {"supported": True, "status": None},
        "rbd": {"supported": True, "status": None},
    }
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    run_async(api.apply_battery_schedule("12345"))  # must not raise
    # Matching schedule + status None (not "pending") => no activation PUT
    puts = [r for r in api.request_log if r["method"] == "PUT" and "batterySettings" in r["path"]]
    assert puts == []


def test_activate_dtg_mode_clears_pending_status_on_success():
    """A successful DTG activation clears the cached pending marker, like CFG does."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"dtg": {"supported": True, "id": "d1", "startTime": "16:00", "endTime": "19:00", "limit": 60, "enabled": True, "status": "pending"}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    assert run_async(api._activate_dtg_mode("12345")) is True
    assert "status" not in api.schedules["12345"]["dtg"]


def test_activate_rbd_mode_clears_pending_status_on_success():
    """A successful RBD activation clears the cached pending marker, like CFG does."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"rbd": {"supported": True, "id": "r1", "startTime": "22:00", "endTime": "23:00", "limit": 99, "enabled": True, "status": "pending"}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    assert run_async(api._activate_rbd_mode("12345")) is True
    assert "status" not in api.schedules["12345"]["rbd"]


def test_apply_pending_dtg_not_reactivated_after_success():
    """A pending DTG is activated once; the next unchanged apply issues no further activation PUT.

    Without clearing the pending marker on success, every subsequent apply would re-fire the
    activation PUT while the cached status stayed "pending".
    """
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {"cfg": {"supported": True}, "dtg": {"supported": True, "id": "d1", "startTime": "16:00", "endTime": "19:00", "limit": 60, "enabled": True, "status": "pending"}, "rbd": {"supported": True}}
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": True, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False}, "export": {"start_time": "16:00:00", "end_time": "19:00:00", "soc": 60, "enable": True}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    run_async(api.apply_battery_schedule("12345"))
    activation = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/batterySettings/12345") and r.get("json", {}).get("dtgControl")]
    assert len(activation) == 1


def test_apply_activates_cfg_when_setting_off_but_schedule_matches():
    """When the CFG schedule already matches but chargeFromGrid is off, activation still fires.

    Enabling chargeFromGrid is the activation PUT, so a matching schedule that was never activated
    must still be activated rather than silently skipped. Also covers the status-None path (#1).
    """
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules["12345"] = {
        "cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True, "status": None},
        "dtg": {"supported": True},
        "rbd": {"supported": True},
    }
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 20}
    api.battery_settings["12345"] = {"chargeFromGrid": False, "veryLowSocMin": 5}
    api.local_schedule["12345"] = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/acceptDisclaimer/12345", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    run_async(api.apply_battery_schedule("12345"))
    # No schedule write (already matches), but activation fired because chargeFromGrid was off
    schedule_writes = [r for r in api.request_log if r["method"] in ("POST", "PUT") and "schedules" in r["path"]]
    assert schedule_writes == []
    activation = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/batterySettings/12345") and r.get("json", {}).get("acceptedItcDisclaimer")]
    assert len(activation) == 1
    assert api.battery_settings["12345"]["chargeFromGrid"] is True


SCHEDULES_PATH = "/service/batteryConfig/api/v1/battery/sites/12345/schedules"


def _cfg_detail(schedule_id, start, end, limit=100, deleted=False):
    """Build one CFG schedule detail entry in the shape the cloud returns."""
    return {"scheduleId": schedule_id, "startTime": start, "endTime": end, "limit": limit, "scheduleType": "CFG", "days": [1, 2, 3, 4, 5, 6, 7], "isDeleted": deleted, "isEnabled": True}


def _schedules_payload(cfg_details):
    """Wrap CFG detail entries in a full schedules response with empty dtg/rbd families."""
    return {
        "type": "BATTERY_SCHEDULES_CONFIG",
        "cfg": {"scheduleStatus": "active", "count": len(cfg_details), "details": cfg_details},
        "dtg": {"scheduleStatus": "active", "count": 0, "details": []},
        "rbd": {"scheduleStatus": "active", "count": 0, "details": []},
    }


def test_get_schedules_pins_adopted_schedule_id():
    """A re-read keeps the already-adopted schedule id even when the cloud reorders the list.

    The cloud returns details ordered by updatedAt, so writing to the adopted schedule pushes it
    behind its sibling. Taking details[0] would make Predbat swap to the sibling and then write a
    window that overlaps the one it just wrote, which the cloud rejects with HTTP 409.
    """
    api = MockEnphaseAPI()
    api.mock_ha_states["switch.predbat_set_read_only"] = "on"  # isolate pinning from sibling pruning
    api.schedules["12345"] = {"cfg": {"id": "adopted", "startTime": "02:00", "endTime": "02:20"}}
    # Cloud lists the sibling first, as it does after we write to "adopted"
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("sibling", "05:30", "07:00"), _cfg_detail("adopted", "02:00", "02:20")]))
    run_async(api.get_schedules("12345"))
    cfg = api.schedules["12345"]["cfg"]
    assert cfg["id"] == "adopted"
    assert cfg["startTime"] == "02:00" and cfg["endTime"] == "02:20"


def test_get_schedules_adopts_first_when_none_adopted_yet():
    """With no schedule adopted yet the first non-deleted entry is taken."""
    api = MockEnphaseAPI()
    api.mock_ha_states["switch.predbat_set_read_only"] = "on"
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("gone", "01:00", "02:00", deleted=True), _cfg_detail("first", "05:30", "07:00")]))
    run_async(api.get_schedules("12345"))
    assert api.schedules["12345"]["cfg"]["id"] == "first"


def test_get_schedules_readopts_when_pinned_id_disappears():
    """If the adopted schedule is deleted outside Predbat, the remaining one is adopted instead."""
    api = MockEnphaseAPI()
    api.mock_ha_states["switch.predbat_set_read_only"] = "on"
    api.schedules["12345"] = {"cfg": {"id": "adopted", "startTime": "02:00", "endTime": "02:20"}}
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("survivor", "05:30", "07:00")]))
    run_async(api.get_schedules("12345"))
    assert api.schedules["12345"]["cfg"]["id"] == "survivor"


def test_delete_schedule_posts_to_the_delete_endpoint():
    """Deletion goes through POST /schedules/<id>/delete, the endpoint the cloud actually exposes.

    The API gateway does not allow the DELETE verb on the schedules resource - it answers
    "403 Invalid CORS request" - and a 403 is treated as an auth failure, so every attempt also
    burned a re-login and risked tripping the account's too-many-sessions guard.
    """
    api = MockEnphaseAPI()
    api.set_http_response(SCHEDULES_PATH + "/sched-1/delete", 200, {})
    assert run_async(api._delete_schedule("12345", "sched-1")) is True
    assert [(r["method"], r["path"]) for r in api.request_log] == [("POST", SCHEDULES_PATH + "/sched-1/delete")]


def test_get_schedules_deletes_sibling_schedules_in_write_mode():
    """In write mode Predbat owns one schedule per family and deletes any extras.

    A schedule Predbat does not track keeps a stale window that it can never clear, and that
    window collides with whatever Predbat writes next.
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "adopted", "startTime": "02:00", "endTime": "02:20"}}
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("sibling", "05:30", "07:00"), _cfg_detail("adopted", "02:00", "02:20")]))
    api.set_http_response(SCHEDULES_PATH + "/sibling/delete", 204, None)
    run_async(api.get_schedules("12345"))
    deletes = [r["path"] for r in api.request_log if r["path"].endswith("/delete")]
    assert deletes == [SCHEDULES_PATH + "/sibling/delete"]
    assert api.schedules["12345"]["cfg"]["id"] == "adopted"
    assert api.schedules["12345"]["cfg"]["count"] == 1  # pruned count, not the stale cloud count


def test_get_schedules_keeps_sibling_schedules_in_read_only_mode():
    """Read-only mode must not delete anything on the account."""
    api = MockEnphaseAPI()
    api.mock_ha_states["switch.predbat_set_read_only"] = "on"
    api.schedules["12345"] = {"cfg": {"id": "adopted", "startTime": "02:00", "endTime": "02:20"}}
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("sibling", "05:30", "07:00"), _cfg_detail("adopted", "02:00", "02:20")]))
    run_async(api.get_schedules("12345"))
    assert [r for r in api.request_log if r["path"].endswith("/delete")] == []


def _apply_setup(api, charge=None, export=None, reserve=20):
    """Seed a MockEnphaseAPI with the state apply_battery_schedule/_reconcile_once need to run."""
    api.sites = [{"site_id": "12345", "name": "Home"}]
    api.schedules.setdefault("12345", {"cfg": {}, "dtg": {}, "rbd": {}})
    api.profile["12345"] = {"profile": "self-consumption", "reserve": reserve}
    api.battery_settings.setdefault("12345", {"chargeFromGrid": True, "veryLowSocMin": 5})
    api.local_schedule["12345"] = {
        "reserve": reserve,
        "charge": charge or {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 100, "enable": False},
        "export": export or {"start_time": "00:00:00", "end_time": "00:00:00", "soc": 5, "enable": False},
    }


def test_cleanup_family_deletes_when_disabling():
    """A family being disabled is deleted - the cloud ignores isEnabled=False on a PUT."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/sched-1/delete", 204, None)
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": False, "start": "00:00", "end": "00:00", "limit": 100}, False))
    assert ok is True
    assert [(r["method"], r["path"]) for r in api.request_log] == [("POST", SCHEDULES_PATH + "/sched-1/delete")]
    assert api.schedules["12345"]["cfg"].get("id") is None


def test_cleanup_family_skips_a_single_family_change():
    """A single family changing alone is left for PUT-in-place - nothing to delete first."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}, False))
    assert ok is True
    assert api.request_log == []
    assert api.schedules["12345"]["cfg"]["id"] == "sched-1"


def test_cleanup_family_deletes_when_force_recreate():
    """When several families change in the same pass, an enabled-but-moving one is cleared too.

    Otherwise a new window for a different family can collide with this one's old, not-yet-updated
    window even though neither family's *new* windows overlap each other - see the design doc's
    "Update strategy" section and the cross-family test on _reconcile_once below.
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/sched-1/delete", 204, None)
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}, True))
    assert ok is True
    assert [(r["method"], r["path"]) for r in api.request_log] == [("POST", SCHEDULES_PATH + "/sched-1/delete")]
    assert api.schedules["12345"]["cfg"].get("id") is None


def test_cleanup_family_nothing_to_do_without_an_id():
    """No id on the cloud means there is nothing to clean up."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {}}
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}, True))
    assert ok is True
    assert api.request_log == []


def test_cleanup_family_delete_failure_is_tracked_when_disabling():
    """A failed delete while disabling is reported as a failure for the dashboard."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/sched-1/delete", 400, {})
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": False, "start": "00:00", "end": "00:00", "limit": 100}, False))
    assert ok is False
    assert api.schedule_write_failed["12345"]["cfg"] is True


def test_cleanup_family_delete_failure_is_tracked_when_force_recreating():
    """A failed delete during the multi-family force-recreate path is also tracked as a failure.

    Not just the disable case - a family being cleared because a *different* family is also
    changing this pass must be counted too, even though _converge_family (called next for every
    family regardless of this outcome) may go on to self-heal it with a fallback PUT to the same
    still-known id.
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/sched-1/delete", 400, {})
    ok = run_async(api._cleanup_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}, True))
    assert ok is False
    assert api.schedule_write_failed["12345"]["cfg"] is True
    assert api.count_errors == 1


def test_converge_family_creates_when_no_id():
    """No id on the cloud, family enabled - creates a new schedule and activates it."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {}}
    api.set_http_response(SCHEDULES_PATH, 200, {"scheduleId": "new1"})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}))
    assert ok is True
    posts = [r for r in api.request_log if r["method"] == "POST" and r["path"] == SCHEDULES_PATH]
    assert len(posts) == 1 and posts[0]["json"]["scheduleType"] == "CFG"
    activation = [r for r in api.request_log if r["path"].endswith("/batterySettings/12345")]
    assert len(activation) == 1


def test_converge_family_updates_in_place_when_id_present():
    """An id surviving cleanup means the write goes out as a PUT, not a POST."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/u1", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}))
    assert ok is True
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/schedules/u1")]
    assert len(puts) == 1
    assert api.schedules["12345"]["cfg"]["startTime"] == "02:00"


def test_converge_family_no_op_when_already_matches():
    """A family that already matches, and is not pending, needs no write or activation."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True, "status": "active"}}
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}))
    assert ok is True
    assert api.request_log == []


def test_converge_family_activates_without_rewrite_when_matches_but_pending():
    """A family that already matches but is still pending gets an activation-only pass."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"cfg": {"id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True, "status": "pending"}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}))
    assert ok is True
    schedule_writes = [r for r in api.request_log if "schedules" in r["path"] and r["method"] in ("PUT", "POST")]
    assert schedule_writes == []
    activation = [r for r in api.request_log if r["path"].endswith("/batterySettings/12345")]
    assert len(activation) == 1


def test_converge_family_force_activate_when_underlying_setting_off():
    """force_activate fires activation even though the schedule already matches (chargeFromGrid off)."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"cfg": {"id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}}
    api.battery_settings["12345"] = {"chargeFromGrid": False}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}, force_activate=True))
    assert ok is True
    activation = [r for r in api.request_log if r["path"].endswith("/batterySettings/12345")]
    assert len(activation) == 1


def test_converge_family_write_failure_skips_activation():
    """A failed write does not attempt activation."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/u1", 400, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}))
    assert ok is False
    assert [r for r in api.request_log if "batterySettings" in r["path"]] == []
    assert api.schedule_write_failed["12345"]["cfg"] is True


def test_converge_family_disabled_target_is_a_no_op():
    """A disabled target does nothing here - _cleanup_family already handled disabling."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {}}
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": False, "start": "00:00", "end": "00:00", "limit": 100}))
    assert ok is True
    assert api.request_log == []


def test_desired_schedule_families_maps_export_soc_to_dtg_rbd_or_neither():
    """Export target <99 -> DTG, ==99 -> RBD, ==100/disabled -> neither; DTG/RBD share the window."""
    api = MockEnphaseAPI()
    local = {"reserve": 20, "charge": {"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True}, "export": {"start_time": "23:00:00", "end_time": "23:30:00", "soc": 60, "enable": True}}
    desired = api._desired_schedule_families(local)
    assert desired["cfg"] == {"enabled": True, "start": "02:00", "end": "05:00", "limit": 90}
    assert desired["dtg"]["enabled"] is True and (desired["dtg"]["start"], desired["dtg"]["end"]) == ("23:00", "23:30")
    assert desired["rbd"]["enabled"] is False

    local["export"]["soc"] = 99
    desired = api._desired_schedule_families(local)
    assert desired["dtg"]["enabled"] is False
    assert desired["rbd"]["enabled"] is True and (desired["rbd"]["start"], desired["rbd"]["end"]) == ("23:00", "23:30")

    local["export"]["soc"] = 100
    desired = api._desired_schedule_families(local)
    assert desired["dtg"]["enabled"] is False and desired["rbd"]["enabled"] is False


def test_desired_schedule_families_clamps_dtg_limit_to_reserve():
    """The DTG floor is clamped to at least the reserve - Enphase will not discharge below it."""
    api = MockEnphaseAPI()
    local = {"reserve": 30, "charge": {"enable": False}, "export": {"start_time": "23:00:00", "end_time": "23:30:00", "soc": 10, "enable": True}}
    desired = api._desired_schedule_families(local)
    assert desired["dtg"]["limit"] == 30


def test_reconcile_once_single_family_change_updates_in_place():
    """Only one family changing this pass -> PUT-in-place, no delete."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    _apply_setup(api, charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True})
    api.schedules["12345"]["cfg"] = {"id": "u1", "startTime": "01:00", "endTime": "04:00", "limit": 80, "enabled": True}
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("u1", "01:00", "04:00", limit=80)]))
    api.set_http_response(SCHEDULES_PATH + "/u1", 200, {})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._reconcile_once("12345"))
    assert ok is True
    assert [r for r in api.request_log if r["path"].endswith("/delete")] == []
    puts = [r for r in api.request_log if r["method"] == "PUT" and r["path"].endswith("/schedules/u1")]
    assert len(puts) == 1


def test_reconcile_once_deletes_before_writing_when_two_families_change():
    """Two families changing at once are both cleared before either is rewritten.

    Charge moves 02:00-03:30 -> 03:00-04:30 and export moves 04:00-05:00 -> 05:00-06:00 in the
    same pass: the new charge window overlaps the OLD export window even though neither family's
    *new* windows overlap each other, so PUT-in-place on either risks an HTTP 409 against the
    other's stale window. Both must be deleted (phase 1) before either is rewritten (phase 2).
    """
    api = MockEnphaseAPI()
    api.user_id = "9999"
    _apply_setup(
        api,
        charge={"start_time": "03:00:00", "end_time": "04:30:00", "soc": 90, "enable": True},
        export={"start_time": "05:00:00", "end_time": "06:00:00", "soc": 60, "enable": True},
    )
    api.schedules["12345"] = {
        "cfg": {"id": "chg1", "startTime": "02:00", "endTime": "03:30", "limit": 90, "enabled": True},
        "dtg": {"id": "exp1", "startTime": "04:00", "endTime": "05:00", "limit": 60, "enabled": True},
        "rbd": {},
    }
    full_payload = {
        "cfg": {"scheduleStatus": "active", "count": 1, "details": [_cfg_detail("chg1", "02:00", "03:30", limit=90)]},
        "dtg": {"scheduleStatus": "active", "count": 1, "details": [{"scheduleId": "exp1", "startTime": "04:00", "endTime": "05:00", "limit": 60, "scheduleType": "DTG", "days": [1, 2, 3, 4, 5, 6, 7], "isDeleted": False, "isEnabled": True}]},
        "rbd": {"scheduleStatus": "active", "count": 0, "details": []},
    }
    # SCHEDULES_PATH is shared by every GET/POST here (create has no id suffix, same as the list
    # GET), so this sequence must cover all five calls this pass makes in order: the initial read,
    # each family's create, and each family's post-create id-learning re-read. After the initial
    # read (which shows both stale schedules, forcing the delete-first path) every later read shows
    # them gone, matching what the deletes just did.
    empty_payload = _schedules_payload([])
    api.set_http_sequence(SCHEDULES_PATH, [(200, full_payload), (200, {}), (200, empty_payload), (200, {}), (200, empty_payload)])
    api.set_http_response(SCHEDULES_PATH + "/chg1/delete", 204, None)
    api.set_http_response(SCHEDULES_PATH + "/exp1/delete", 204, None)
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._reconcile_once("12345"))
    assert ok is True
    indexed = list(enumerate(api.request_log))
    delete_indices = [i for i, r in indexed if r["path"].endswith("/delete")]
    post_indices = [i for i, r in indexed if r["method"] == "POST" and r["path"] == SCHEDULES_PATH]
    assert sorted(r["path"] for r in api.request_log if r["path"].endswith("/delete")) == sorted([SCHEDULES_PATH + "/chg1/delete", SCHEDULES_PATH + "/exp1/delete"])
    assert len(post_indices) == 2
    assert max(delete_indices) < min(post_indices)  # every delete completes before any create
    assert [r for r in api.request_log if r["method"] == "PUT" and "schedules" in r["path"]] == []  # never PUT to a stale id


def test_reconcile_once_returns_false_when_any_step_fails():
    """A single failing step (e.g. a failed create) makes the whole pass report not-ok."""
    api = MockEnphaseAPI()
    _apply_setup(api, charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True})
    api.battery_settings["12345"]["chargeFromGrid"] = False
    api.set_http_response(SCHEDULES_PATH, 400, {})
    ok = run_async(api._reconcile_once("12345"))
    assert ok is False


def test_converge_reserve_writes_when_different():
    """Reserve converges via set_reserve when it differs from the cached cloud value."""
    api = MockEnphaseAPI()
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 10}
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 200, {})
    ok = run_async(api._converge_reserve("12345", {"reserve": 25}))
    assert ok is True
    assert api.profile["12345"]["reserve"] == 25


def test_converge_reserve_no_op_when_zero_or_matching():
    """A zero (unset) or already-matching reserve issues no write."""
    api = MockEnphaseAPI()
    api.profile["12345"] = {"reserve": 20}
    assert run_async(api._converge_reserve("12345", {"reserve": 20})) is True
    assert run_async(api._converge_reserve("12345", {"reserve": 0})) is True
    assert api.request_log == []


def test_apply_battery_schedule_retries_then_succeeds():
    """A failing first pass is retried and can still converge within the attempt budget."""
    api = MockEnphaseAPI()
    _apply_setup(api, charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True})
    api.set_http_sequence(
        SCHEDULES_PATH,
        [
            (200, _schedules_payload([])),  # 1st attempt: pre-write read, nothing there
            (409, {"error": {"status": "CONFLICTING_SCHEDULE_CFG"}}),  # the create fails
            (200, _schedules_payload([])),  # 2nd attempt: fresh read again, still nothing
            (200, {}),  # this time the create succeeds
            (200, _schedules_payload([_cfg_detail("new1", "02:00", "05:00", limit=90)])),  # post-success re-read
        ],
    )
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    clock = InstantClock()
    with _api_clock(api, clock):
        ok = run_async(api.apply_battery_schedule("12345"))
    assert ok is True
    assert [r["method"] for r in api.request_log].count("POST") == 2  # one failed create, one that landed
    assert len(clock.sleeps) == 1  # one pause between the two attempts, on the base clock


def test_apply_battery_schedule_gives_up_after_max_attempts():
    """A persistent conflict exhausts the attempt budget and returns False."""
    api = MockEnphaseAPI()
    _apply_setup(api, charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True})
    api.set_http_response(SCHEDULES_PATH, 409, {"error": {"status": "CONFLICTING_SCHEDULE_CFG"}})
    clock = InstantClock()
    with _api_clock(api, clock):
        ok = run_async(api.apply_battery_schedule("12345"))
    assert ok is False
    assert [r["method"] for r in api.request_log].count("POST") == ENPHASE_RECONCILE_MAX_ATTEMPTS
    assert api.count_errors == ENPHASE_RECONCILE_MAX_ATTEMPTS
    assert len(clock.sleeps) == ENPHASE_RECONCILE_MAX_ATTEMPTS - 1  # a pause between attempts, none after the last


def test_apply_battery_schedule_skips_everything_in_read_only_mode():
    """Read-only mode does nothing at all - no reads, no writes, no reconcile attempted."""
    api = MockEnphaseAPI()
    api.mock_ha_states["switch.predbat_set_read_only"] = "on"
    ok = run_async(api.apply_battery_schedule("12345"))
    assert ok is True
    assert api.request_log == []


def test_request_json_failure_log_includes_method_and_context():
    """A non-200 response logs the HTTP method and any caller-supplied context.

    Before the fix a 409 on the bare .../schedules path was indistinguishable between the
    periodic GET and a POST create sharing that same path shape (#4461).
    """
    api = MockEnphaseAPI()
    api.set_http_response(SCHEDULES_PATH, 409, {"error": {"status": "CONFLICT"}})
    run_async(api.request_json("POST", SCHEDULES_PATH, family="battery_config", context="CFG schedule create"))
    warns = [m for m in api.log_messages if "HTTP POST" in m and "409" in m]
    assert len(warns) == 1
    assert "CFG schedule create" in warns[0]


def test_converge_family_create_conflict_log_names_method_and_family():
    """The generic HTTP-failure log for a create-path 409 says POST and names the family."""
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {}}
    api.set_http_response(SCHEDULES_PATH, 409, {"error": {"status": "CONFLICTING_SCHEDULE_CFG"}})
    run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}))
    warns = [m for m in api.log_messages if m.startswith("Warn: Enphase: HTTP POST")]
    assert warns and "CFG schedule create" in warns[0]


def test_converge_family_failure_is_tracked_for_dashboard():
    """A schedule write that fails outright is counted and flagged for the dashboard.

    Before the fix a persistent conflict only ever showed up as a log warning -
    predbat.status/components_healthy kept reporting the *intended* plan with no visible sign the
    write never landed (#4461).
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/sched-1", 409, {"error": {"status": "CONFLICTING_SCHEDULE_CFG"}})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}))
    assert ok is False
    assert api.count_errors == 1
    assert api.schedule_write_failed["12345"]["cfg"] is True


def test_converge_family_success_clears_a_previous_failure_flag():
    """A successful write clears the failure it previously flagged."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"cfg": {"id": "sched-1", "startTime": "02:00", "endTime": "02:20", "limit": 100, "enabled": True}}
    api.schedule_write_failed["12345"] = {"cfg": True}
    api.set_http_response(SCHEDULES_PATH + "/sched-1", 200, {"scheduleId": "sched-1"})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 200, {})
    ok = run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "03:00", "end": "04:00", "limit": 100}))
    assert ok is True
    assert "cfg" not in api.schedule_write_failed["12345"]


def test_activate_cfg_mode_failure_is_tracked_for_dashboard():
    """A failed activation PUT is counted and flagged for the dashboard, like a failed write."""
    api = MockEnphaseAPI()
    api.user_id = "9999"
    api.schedules["12345"] = {"cfg": {"supported": True, "id": "u1", "startTime": "02:00", "endTime": "05:00", "limit": 90, "enabled": True}}
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/12345", 404, {})
    ok = run_async(api._activate_cfg_mode("12345"))
    assert ok is False
    assert api.count_errors == 1
    assert api.schedule_write_failed["12345"]["cfg"] is True


def test_set_reserve_failure_is_tracked_for_dashboard():
    """A failed reserve write is counted and flagged for the dashboard under the "reserve" key."""
    api = MockEnphaseAPI()
    api.profile["12345"] = {"profile": "self-consumption", "reserve": 10}
    api.set_http_response("/service/batteryConfig/api/v1/profile/12345", 400, {})
    result = run_async(api.set_reserve("12345", 20))
    assert result is None
    assert api.schedule_write_failed["12345"]["reserve"] is True


def test_publish_schedule_write_health_reports_failures():
    """The dedicated write-health sensor reports "off" and lists the failing families."""
    api = MockEnphaseAPI()
    api.schedule_write_failed["12345"] = {"cfg": True}
    run_async(api._publish_schedule_write_health("12345"))
    item = api.dashboard_items["binary_sensor.predbat_enphase_12345_schedule_write_ok"]
    assert item["state"] == "off"
    assert item["attributes"]["failed"] == ["cfg"]


def test_publish_schedule_write_health_ok_when_no_failures():
    """With no tracked failures the sensor reports "on" and an empty failed list."""
    api = MockEnphaseAPI()
    run_async(api._publish_schedule_write_health("12345"))
    item = api.dashboard_items["binary_sensor.predbat_enphase_12345_schedule_write_ok"]
    assert item["state"] == "on"
    assert item["attributes"]["failed"] == []


def test_consecutive_writes_stay_on_one_schedule_across_a_reorder():
    """Replay of the live failure: two writes either side of a re-read must target the same schedule.

    Observed on a site with two CFG schedules: Predbat wrote 22:35-23:30 to one, the re-read
    returned the pair in the opposite order, Predbat swapped to the other and wrote 22:50-23:30 -
    which the cloud rejected with CONFLICTING_SCHEDULE_CFG against the window Predbat had set
    itself five minutes earlier. Every subsequent cycle then failed the same way. The write path
    changed with #4461's reconcile rewrite, but the id-pinning this guards (in get_schedules) did
    not, so this still exercises it directly via _converge_family.
    """
    api = MockEnphaseAPI()
    api.schedules["12345"] = {"cfg": {"id": "first", "startTime": "20:30", "endTime": "21:00", "limit": 5, "enabled": True}}
    api.set_http_response(SCHEDULES_PATH + "/first", 200, {"scheduleId": "first"})
    api.set_http_response(SCHEDULES_PATH + "/second/delete", 204, None)
    run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "22:35", "end": "23:30", "limit": 5}))
    # Cloud re-read now lists the sibling first, because our write made "first" the most recent
    api.set_http_response(SCHEDULES_PATH, 200, _schedules_payload([_cfg_detail("second", "20:30", "21:00", limit=5), _cfg_detail("first", "22:35", "23:30", limit=5)]))
    run_async(api.get_schedules("12345"))
    run_async(api._converge_family("12345", "cfg", {"enabled": True, "start": "22:50", "end": "23:30", "limit": 5}))
    written = [r["path"] for r in api.request_log if r["method"] == "PUT" and "schedules" in r["path"]]
    assert written == [SCHEDULES_PATH + "/first", SCHEDULES_PATH + "/first"]  # never swapped onto the sibling


# Discovery catalogue reporter

DISCOVERY_SITE = "4815162"
DISCOVERY_ENVOY = "122530006866"


def _discovery_enphase(ignore_pv=False):
    """An EnphaseAPI holding one fully discovered site: battery status, settings, schedules and the Envoy serial."""
    api = MockEnphaseAPI()
    api.automatic = True
    api.automatic_ignore_pv = ignore_pv
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Grandma's House"}]
    api.battery_status[DISCOVERY_SITE] = {"soc_percent": 55.0, "available_energy": 5.5, "max_capacity": 10.0, "max_power_kw": 3.84, "status": "normal", "batteries": BATTERY_STATUS_PAYLOAD["storages"]}
    api.battery_settings[DISCOVERY_SITE] = {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25}
    api.today[DISCOVERY_SITE] = {"serial": DISCOVERY_ENVOY, "totals": {}, "arrays": {}}
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": True}, "dtg": {"supported": True}, "rbd": {"supported": True}}
    return api


def test_enphase_catalogue_none_before_discovery():
    """Nothing is reported until the site's battery and Envoy are known."""
    api = MockEnphaseAPI()
    assert api.build_discovery() is None
    api = _discovery_enphase()
    api.today[DISCOVERY_SITE] = {}
    assert api.build_discovery() is None, "no Envoy serial yet"
    api = _discovery_enphase()
    api.battery_status[DISCOVERY_SITE]["max_capacity"] = 0
    assert api.build_discovery() is None, "no battery yet"


def test_enphase_record_shape():
    """The Envoy is a gateway fronting the batteries; the site id is an account id; ratings are what the site reports."""
    report = _discovery_enphase().build_discovery()
    assert report["automatic"] is True
    record = report["inverters"][0]
    assert record["device_id"] == "enphase:" + DISCOVERY_ENVOY
    assert record["inverter_type"] == "EnphaseCloud"
    assert record["composition"] == "gateway" and record["serials"] == ["B1", "B2"], record
    assert record["hardware_ids"] == {"serial": DISCOVERY_ENVOY}
    assert record["account_ids"] == {"site_id": DISCOVERY_SITE}
    assert record["functions"] == ["solar", "battery"]
    assert record["capabilities"]["reserve_above_soc_charges_from_grid"] is True
    assert record["ratings"] == {"soc_max": 10.0, "battery_rate_max": 3840.0, "battery_min_soc": 5}, record["ratings"]
    assert "Grandma" not in str(report) and "user@example.com" not in str(report)


def test_enphase_record_reports_hybrid_false_for_ac_batteries():
    """hybrid is False when siteSettings reports AC batteries (hasEncharge or hasAcb), absent otherwise.

    Enphase batteries (IQ Battery / Encharge, and the older ACB) carry their own microinverters on the AC side,
    so a site that reports them is AC coupled. No flag, a False flag or no siteSettings read leaves hybrid out.
    """
    cases = [
        ("IQ Battery / Encharge", {"hasEncharge": True, "hasAcb": False, "isEnsemble": True}, False),
        ("ACB", {"hasEncharge": False, "hasAcb": True}, False),
        ("both", {"hasEncharge": True, "hasAcb": True}, False),
        ("neither flag set", {"hasEncharge": False, "hasAcb": False}, "absent"),
        ("flags missing", {"countryCode": "GB"}, "absent"),
        ("a truthy string is not a flag", {"hasEncharge": "yes"}, "absent"),
        ("no siteSettings read", None, "absent"),
    ]
    for label, flags, expected in cases:
        api = _discovery_enphase()
        if flags is not None:
            api.site_settings[DISCOVERY_SITE] = flags
        record = validated_inverters(api.build_discovery())[0]
        actual = record.get("hybrid", "absent")
        assert actual == expected and type(actual) is type(expected), "{}: expected hybrid {!r}, got {!r}".format(label, expected, actual)


def test_enphase_record_rebuilds_its_inverter_def_row():
    """The record alone rebuilds the EnphaseCloud row - no base, no exceptions."""
    record = validated_inverters(_discovery_enphase().build_discovery())[0]
    assert_definition_complete(record, EnphaseAPI.WRITE_AND_POLL_SLEEP)


def test_enphase_record_agrees_with_automatic_config():
    """The record binds exactly what the previous automatic configuration bound (_legacy_bindings())."""
    api = _discovery_enphase()
    record = validated_inverters(api.build_discovery())[0]
    captured = api._legacy_bindings()
    assert_record_agrees(record, captured)
    assert_record_binds_nothing_extra(record, captured)


def test_enphase_record_keeps_pv_despite_automatic_ignore_pv():
    """automatic_ignore_pv stops the binding, not the device fact (spec D11)."""
    api = _discovery_enphase(ignore_pv=True)
    record = validated_inverters(api.build_discovery())[0]
    assert "pv_power" in record["entities"] and "pv_today" in record["entities"]
    captured = api._legacy_bindings()
    assert "pv_power" not in captured
    assert_record_agrees(record, captured)
    assert_record_binds_nothing_extra(record, captured, allowed_extra=("pv_power", "pv_today"))


def test_enphase_round_trip_keeps_site_id_readable():
    """Through the real Coordinator: the site id and the entity ids that embed it stay readable, as every identifier does."""
    from coordinator import Coordinator
    from mock_base import MockBase as SharedMockBase

    logs = []
    coordinator = Coordinator(SharedMockBase())
    coordinator.log = logs.append
    coordinator.report("enphase", _discovery_enphase().build_discovery())
    catalogue = str(coordinator.catalogue())
    assert "sensor.predbat_enphase_{}_soc_percent".format(DISCOVERY_SITE) in catalogue, "the site id is not secret, and stays readable inside entity ids"
    assert DISCOVERY_ENVOY in catalogue
    assert not [line for line in logs if line.startswith("Warn")], logs


def test_enphase_catalogue_filed_when_site_cannot_be_configured():
    """A site Predbat cannot configure (no CFG scheduling) still has its hardware described, and run() reports the error."""
    api = MockEnphaseAPI()
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Home"}]
    filed = []
    api.report_discovery = filed.append
    api.set_http_response("/pv/settings/{}/battery_status.json".format(DISCOVERY_SITE), 200, BATTERY_STATUS_PAYLOAD)
    api.set_http_response("/pv/systems/{}/today".format(DISCOVERY_SITE), 200, {"connectionDetails": [{"serial_num": DISCOVERY_ENVOY}], "stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/{}/get_latest_power".format(DISCOVERY_SITE), 200, {"latest_power": {"value": 450, "units": "w", "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/{}".format(DISCOVERY_SITE), 200, {"profile": "self-consumption", "batteryBackupPercentage": 20})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/{}".format(DISCOVERY_SITE), 200, {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25})
    api.set_http_response(
        "/service/batteryConfig/api/v1/battery/sites/{}/schedules".format(DISCOVERY_SITE), 200, {"cfg": {"scheduleSupported": False, "details": []}, "dtg": {"scheduleSupported": True, "details": []}, "rbd": {"scheduleSupported": True, "details": []}}
    )
    api.automatic = True
    assert run_async(api.run(0, True)) is False, "no CFG scheduling: nothing Predbat can drive, an error"
    assert len(filed) == 1 and filed[0]["inverters"][0]["device_id"] == "enphase:" + DISCOVERY_ENVOY, filed


# ---------------------------------------------------------------------------
# Automatic configuration through the discovery coordinator
# ---------------------------------------------------------------------------

ENPHASE_COORDINATOR_UNAVAILABLE = "Warn: Enphase: automatic configuration needs the discovery coordinator, which is not available - no inverter is configured"


def _apply_legacy(api):
    """Write api._legacy_bindings() with set_arg, as the previous automatic_config() did; return the bindings."""
    bindings = api._legacy_bindings()
    for setting, value in bindings.items():
        api.set_arg(setting, value)
    return bindings


def _recording_opt_in(api, answer=True):
    """Replace api's opt-in and setters with recorders: (opt-in keyword dicts, refresh count list, set_arg calls)."""
    opt_ins, refreshes, writes = [], [], []

    def allow(**kwargs):
        """Record one opt-in and answer as the coordinator would."""
        opt_ins.append(kwargs)
        return answer

    api.allow_automatic_config = allow
    api.refresh_discovery = lambda: refreshes.append(1)
    api.set_arg = lambda *args, **kwargs: writes.append(args)
    return opt_ins, refreshes, writes


def _skipped_lines(api):
    """The 'Automatic configuration skipped' Warn lines api logged."""
    return [line for line in api.log_messages if line.startswith("Warn: Enphase: Automatic configuration skipped - ")]


def _enphase_run_api(cfg=True, dtg=True):
    """A MockEnphaseAPI with automatic on whose run() reads one battery site with the given CFG/DTG support, reports recorded: (api, filed)."""
    api = MockEnphaseAPI()
    api.login_last_success = datetime.now(timezone.utc)
    api.eauth_token = "tok"
    api.sites = [{"site_id": DISCOVERY_SITE, "name": "Home"}]
    filed = []
    api.report_discovery = filed.append
    api.set_http_response("/pv/settings/{}/battery_status.json".format(DISCOVERY_SITE), 200, BATTERY_STATUS_PAYLOAD)
    api.set_http_response("/pv/systems/{}/today".format(DISCOVERY_SITE), 200, {"connectionDetails": [{"serial_num": DISCOVERY_ENVOY}], "stats": [{"totals": {"production": 1000}, "production": [1000], "start_time": 1783724400, "interval_length": 900}]})
    api.set_http_response("/app-api/{}/get_latest_power".format(DISCOVERY_SITE), 200, {"latest_power": {"value": 450, "units": "w", "time": 1760000000}})
    api.set_http_response("/service/batteryConfig/api/v1/profile/{}".format(DISCOVERY_SITE), 200, {"profile": "self-consumption", "batteryBackupPercentage": 20})
    api.set_http_response("/service/batteryConfig/api/v1/batterySettings/{}".format(DISCOVERY_SITE), 200, {"chargeFromGrid": True, "veryLowSoc": 10, "veryLowSocMin": 5, "veryLowSocMax": 25})
    api.set_http_response(
        "/service/batteryConfig/api/v1/battery/sites/{}/schedules".format(DISCOVERY_SITE), 200, {"cfg": {"scheduleSupported": cfg, "details": []}, "dtg": {"scheduleSupported": dtg, "details": []}, "rbd": {"scheduleSupported": True, "details": []}}
    )
    api.automatic = True
    return api, filed


def _enphase_site(cfg=True, dtg=True, ignore_pv=False, apps_yaml=None):
    """
    A real EnphaseAPI on a MockBase with a real Coordinator (CoordinatorHarness), configured as one run() cycle would: (base, api, log lines).

    The site is _discovery_enphase()'s, with the given CFG/DTG support. The report is filed and automatic_config() asked,
    so the Enphase cloud is never called. apps_yaml is the snapshot (and the starting args).
    """
    import copy

    from mock_base import CoordinatorHarness, MockBase as SharedMockBase

    base = SharedMockBase()
    harness = CoordinatorHarness(base)
    base.args_from_apps_yaml = copy.deepcopy(apps_yaml or {})
    base.args.update(copy.deepcopy(apps_yaml or {}))
    base.apps_yaml_override_warned = set()
    api = EnphaseAPI(base, username="user@example.com", password="secret", automatic=True, automatic_ignore_pv=ignore_pv)
    api.component_name = "enphase"
    harness.register("enphase", api)
    source = _discovery_enphase(ignore_pv=ignore_pv)
    for name in ("sites", "battery_status", "battery_settings", "today", "schedules"):
        setattr(api, name, getattr(source, name))
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": cfg}, "dtg": {"supported": dtg}, "rbd": {"supported": True}}
    api.refresh_discovery()
    run_async(api.automatic_config())
    return base, api, harness.log_lines


def _assert_enphase_matches_legacy(base, api, offset=0):
    """Every key the previous automatic configuration bound has the same value in args, Enphase's slot at offset.

    Summed settings are compared by what they count, inverter_type and num_inverters after the offset manual slots.
    """
    from bindings import SUMMED_SETTINGS, slot_value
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
        else:
            assert [slot_value(live, offset + index) for index in range(len(value))] == value, (setting, live, value)


def test_enphase_opts_in_only_with_cfg_and_dtg():
    """No CFG or no DTG: no opt-in, False, one Warn per reason; both: opts in with _automatic_options()."""
    api = _discovery_enphase()
    opt_ins, refreshes, writes = _recording_opt_in(api)
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": False}, "dtg": {"supported": True}}
    assert run_async(api.automatic_config()) is False and run_async(api.automatic_config()) is False
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": True}, "dtg": {"supported": False}}
    assert run_async(api.automatic_config()) is False and run_async(api.automatic_config()) is False
    assert opt_ins == [], opt_ins
    assert _skipped_lines(api) == [
        "Warn: Enphase: Automatic configuration skipped - Enphase API: Charge-from-grid (CFG) scheduling not supported on this site, cannot configure",
        "Warn: Enphase: Automatic configuration skipped - Enphase API: Discharge-to-grid (DTG) scheduling not supported on this site, cannot configure",
    ], _skipped_lines(api)
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": True}, "dtg": {"supported": True}}
    assert run_async(api.automatic_config()) is True
    assert opt_ins == [api._automatic_options()] and refreshes == [1] and writes == [], (opt_ins, refreshes, writes)


def test_enphase_opts_in_when_schedules_arrive_later():
    """Schedules not read yet: not opted in; once read with CFG and DTG supported, opted in."""
    api = _discovery_enphase()
    opt_ins, _, _ = _recording_opt_in(api)
    api.schedules = {}
    assert run_async(api.automatic_config()) is False
    api.schedules[DISCOVERY_SITE] = {"cfg": {"supported": True}, "dtg": {"supported": True}}
    assert run_async(api.automatic_config()) is True
    assert len(opt_ins) == 1, opt_ins


def test_enphase_ignore_pv_skips_pv():
    """enphase_automatic_ignore_pv leaves pv_today and pv_power to apps.yaml."""
    # The site id names Enphase's entities (predbat_enphase_<site>_...), so a hand-written copy of them is taken over by it
    assert _discovery_enphase(ignore_pv=True)._automatic_options() == {"skip_settings": ("pv_today", "pv_power"), "match_account_ids": True}
    assert _discovery_enphase()._automatic_options() == {"match_account_ids": True}


def test_enphase_no_coordinator_warns_once():
    """With no coordinator to opt in to, one Warn and False."""
    api = _discovery_enphase()
    _recording_opt_in(api, answer=False)
    assert run_async(api.automatic_config()) is False and run_async(api.automatic_config()) is False
    assert api.log_messages.count(ENPHASE_COORDINATOR_UNAVAILABLE) == 1, api.log_messages


def test_enphase_run_without_dtg_is_an_error():
    """No DTG: run() files the report and returns False, warning once over two cycles; once DTG is supported it opts in and returns True."""
    api, filed = _enphase_run_api(dtg=False)
    opt_ins = []
    api.allow_automatic_config = lambda **kwargs: opt_ins.append(kwargs) or True
    assert run_async(api.run(0, True)) is False
    assert run_async(api.run(60, True)) is False
    assert len(filed) == 1 and filed[0]["inverters"][0]["device_id"] == "enphase:" + DISCOVERY_ENVOY, filed
    assert len(_skipped_lines(api)) == 1, api.log_messages
    assert opt_ins == []
    api.schedules[DISCOVERY_SITE]["dtg"]["supported"] = True
    assert run_async(api.run(120, True)) is True
    assert opt_ins == [{"match_account_ids": True}], opt_ins
    assert run_async(api.run(180, False)) is True
    assert opt_ins == [{"match_account_ids": True}], "asked once only"


def test_accept_enphase_one_site():
    """[Enphase] One site with CFG and DTG: the same configuration as before, checker quiet."""
    from tests.test_discovery_automatic import _checker_warnings

    base, api, lines = _enphase_site()
    assert base.args["inverter_type"] == ["EnphaseCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    _assert_enphase_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Enphase"), _checker_warnings(lines, "Enphase")
    assert "Enphase: discovery configuration matches the previous automatic configuration" in lines, lines


def test_accept_enphase_ignore_pv_keeps_user_pv():
    """[Enphase] enphase_automatic_ignore_pv: the apps.yaml pv_today and pv_power are kept."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"pv_today": ["sensor.my_pv_today"], "pv_power": ["sensor.my_pv_power"]}
    base, api, lines = _enphase_site(ignore_pv=True, apps_yaml=apps_yaml)
    assert base.args["pv_today"] == ["sensor.my_pv_today"] and base.args["pv_power"] == ["sensor.my_pv_power"], (base.args.get("pv_today"), base.args.get("pv_power"))
    _assert_enphase_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Enphase"), _checker_warnings(lines, "Enphase")


def test_accept_enphase_manual_slot_kept():
    """[Enphase] An inverter configured by hand keeps slot 0; the Enphase site takes slot 1."""
    from tests.test_discovery_automatic import _checker_warnings

    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, lines = _enphase_site(apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["GE", "EnphaseCloud"] and base.args["num_inverters"] == 2, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    _assert_enphase_matches_legacy(base, api, offset=1)
    assert not _checker_warnings(lines, "Enphase"), _checker_warnings(lines, "Enphase")
    assert not [line for line in lines if "configured by hand" in line], lines


def test_accept_enphase_hand_written_cloud_slot_taken_over():
    """[Enphase] A hand-written EnphaseCloud slot names the site id, not the Envoy serial: discovery matches it by the site id and takes it over."""
    from tests.test_discovery_automatic import _checker_warnings

    stem = "predbat_enphase_{}".format(DISCOVERY_SITE)
    apps_yaml = {"num_inverters": 1, "inverter_type": ["EnphaseCloud"], "charge_limit": ["number.{}_battery_schedule_charge_soc".format(stem)], "soc_percent": ["sensor.{}_soc_percent".format(stem)]}
    base, api, lines = _enphase_site(apps_yaml=apps_yaml)
    assert base.args["inverter_type"] == ["EnphaseCloud"] and base.args["num_inverters"] == 1, (base.args.get("inverter_type"), base.args.get("num_inverters"))
    takeover = "Warn: Coordinator: Inverter slot 0: enphase account id {} is also configured manually in apps.yaml - discovery is taking over this slot".format(DISCOVERY_SITE)
    assert lines.count(takeover) == 1, lines
    assert not [line for line in lines if "configured by hand" in line], lines
    _assert_enphase_matches_legacy(base, api)
    assert not _checker_warnings(lines, "Enphase"), _checker_warnings(lines, "Enphase")


def test_accept_enphase_other_cloud_slot_warns_maybe():
    """[Enphase] A hand-written EnphaseCloud slot whose entities do not name this site: kept, and one Warn that it may be the same system."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["EnphaseCloud"], "charge_limit": ["number.my_enphase_charge_soc"], "soc_percent": ["sensor.my_enphase_soc"]}
    base, api, lines = _enphase_site(apps_yaml=apps_yaml)
    warned = [line for line in lines if line.startswith("Warn: Enphase: inverter slot 0 is configured by hand as EnphaseCloud")]
    assert len(warned) == 1 and "if it is the same system" in warned[0], lines


def test_accept_enphase_other_site_slot_is_not_called_this_site():
    """[Enphase] A hand-written slot for site 48151620 beside site 4815162 is not "this same site": the stem must end at its separator."""
    other = "predbat_enphase_{}0".format(DISCOVERY_SITE)
    apps_yaml = {"num_inverters": 1, "inverter_type": ["EnphaseCloud"], "charge_limit": ["number.{}_battery_schedule_charge_soc".format(other)], "soc_percent": ["sensor.{}_soc_percent".format(other)]}
    base, api, lines = _enphase_site(apps_yaml=apps_yaml)
    warned = [line for line in lines if line.startswith("Warn: Enphase: inverter slot 0 is configured by hand as EnphaseCloud")]
    assert len(warned) == 1 and "if it is the same system" in warned[0], warned


def test_enphase_checker_warns_when_the_site_has_no_slot():
    """A configurable site that discovery gave no slot is one Warn; on standby (another source drives it) it is silent."""
    base, api, lines = _enphase_site()
    api.discovery_slot_map = lambda: {}
    api.discovery_standby = lambda: []
    warnings = api.check_automatic_config([])
    assert warnings == ["Warn: Enphase: discovery gave the site no slot, the previous automatic configuration would configure it"], warnings
    base, api, lines = _enphase_site()
    api.discovery_slot_map = lambda: {}
    api.discovery_standby = lambda: [{"device_id": "enphase:" + DISCOVERY_ENVOY}]
    assert api.check_automatic_config([]) == []
    assert not [line for line in lines if "gave the site no slot" in line], lines


def test_accept_enphase_without_dtg_configures_nothing():
    """[Enphase] A site without DTG is reported but not configured: args stay as apps.yaml gave them."""
    apps_yaml = {"num_inverters": 1, "inverter_type": ["GE"], "charge_rate": ["number.givtcp_charge_rate"]}
    base, api, lines = _enphase_site(dtg=False, apps_yaml=apps_yaml)
    assert base.args == apps_yaml, base.args
    assert len([line for line in lines if line.startswith("Warn: Enphase: Automatic configuration skipped - ")]) == 1, lines


def test_enphase_checker_warns_on_difference():
    """A setting that no longer matches the previous automatic configuration is one Warn."""
    base, api, lines = _enphase_site()
    base.args["reserve"] = ["number.somewhere_else"]
    warnings = api.check_automatic_config([0])
    assert len(warnings) == 1 and "reserve[0]" in warnings[0] and warnings[0].startswith("Warn: Enphase: discovery"), warnings


def test_enphase_checker_never_raises():
    """A failing comparison is one Info line and no warnings."""
    base, api, lines = _enphase_site()

    def broken():
        """Stand in for a _legacy_bindings() that fails."""
        raise KeyError("boom")

    api._legacy_bindings = broken
    assert api.check_automatic_config([0]) == []
    assert [line for line in lines if line.startswith("Info: Enphase: could not compare")], lines


def run_enphase_automatic_tests():
    """Run the automatic configuration tests; raise AssertionError on failure."""
    test_enphase_opts_in_only_with_cfg_and_dtg()
    test_enphase_opts_in_when_schedules_arrive_later()
    test_enphase_ignore_pv_skips_pv()
    test_enphase_no_coordinator_warns_once()
    test_enphase_run_without_dtg_is_an_error()
    test_accept_enphase_one_site()
    test_accept_enphase_ignore_pv_keeps_user_pv()
    test_accept_enphase_manual_slot_kept()
    test_accept_enphase_hand_written_cloud_slot_taken_over()
    test_accept_enphase_other_cloud_slot_warns_maybe()
    test_accept_enphase_other_site_slot_is_not_called_this_site()
    test_enphase_checker_warns_when_the_site_has_no_slot()
    test_accept_enphase_without_dtg_configures_nothing()
    test_enphase_checker_warns_on_difference()
    test_enphase_checker_never_raises()


# ---------------------------------------------------------------------------
# Per-instance MQTT client factory and clock (base.mqtt_client_factory, base.component_clock)
# ---------------------------------------------------------------------------


class RecordingMQTTClient:
    """Fake MQTT client that records what an instance does with it and yields one livestream frame."""

    def __init__(self, kwargs, record):
        """Remember the arguments and add this client to the record."""
        self.kwargs = kwargs
        self.record = record
        record["clients"].append(kwargs)

    async def __aenter__(self):
        """Connect."""
        return self

    async def __aexit__(self, *args):
        """Disconnect."""
        pass

    async def subscribe(self, topic, qos=0):
        """Record the subscription."""
        self.record["subscribed"].append(topic)

    @property
    def messages(self):
        """A message stream carrying the one captured livestream frame."""
        frames = [type("Message", (), {"payload": LIVESTREAM_FRAME})()]

        class _Stream:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not frames:
                    raise StopAsyncIteration
                return frames.pop()

        return _Stream()


def _livestream_boot(endpoint, topic, digest):
    """A livestream bootstrap reply for one site."""
    return {"aws_iot_endpoint": endpoint, "live_stream_topic": topic, "aws_authorizer": "auth", "aws_token_value": "tok-" + digest, "aws_digest": digest, "timeout": 5}


def test_instances_use_their_own_mqtt_factory():
    """Two instances on separate bases read the livestream at once, each only through its own MQTT factory."""
    if not (enphase.HAS_AIOMQTT and enphase.HAS_LIVESTREAM_PROTOBUF):
        return
    from enphase import LIVESTREAM_BOOTSTRAP

    api_a, api_b = MockEnphaseAPI(), MockEnphaseAPI()
    assert api_a.base is not api_b.base, "each instance has its own base"
    record_a = {"clients": [], "subscribed": []}
    record_b = {"clients": [], "subscribed": []}
    for api, serial, endpoint, topic, digest in ((api_a, "SERIAL_A", "iot-a.example", "topic/a", "digestA"), (api_b, "SERIAL_B", "iot-b.example", "topic/b", "digestB")):
        api.today["12345"] = {"serial": serial}
        api.set_http_response(LIVESTREAM_BOOTSTRAP, 200, _livestream_boot(endpoint, topic, digest))

    async def both():
        return await asyncio.gather(api_a._fetch_live_power("12345"), api_b._fetch_live_power("12345"))

    with _api_mqtt_factory(api_a, lambda **kwargs: RecordingMQTTClient(kwargs, record_a)):
        with _api_mqtt_factory(api_b, lambda **kwargs: RecordingMQTTClient(kwargs, record_b)):
            readings = run_async(both())

    assert all(reading and reading["pv"] > 0 for reading in readings), "both instances decoded a reading, got {}".format(readings)
    for label, record, serial, endpoint, topic, digest in (("A", record_a, "SERIAL_A", "iot-a.example", "topic/a", "digestA"), ("B", record_b, "SERIAL_B", "iot-b.example", "topic/b", "digestB")):
        assert len(record["clients"]) == 1, "{}: one client, got {}".format(label, len(record["clients"]))
        kwargs = record["clients"][0]
        assert kwargs["hostname"] == endpoint and kwargs["port"] == 443, "{}: only its own endpoint, got {}".format(label, kwargs)
        assert kwargs["transport"] == "websockets" and kwargs["websocket_path"] == "/mqtt" and kwargs["keepalive"] == 60 and kwargs["clean_session"] is True, "{}: connection arguments unchanged, got {}".format(label, kwargs)
        assert kwargs["tls_context"] is not None and kwargs["identifier"].endswith("-" + serial), "{}: TLS context and its own client id, got {}".format(label, kwargs)
        assert "digest" + label in kwargs["username"] and "digest" + ("B" if label == "A" else "A") not in kwargs["username"], "{}: only its own credentials, got {}".format(label, kwargs["username"])
        assert record["subscribed"] == [topic], "{}: subscribed only to its own topic, got {}".format(label, record["subscribed"])


def test_livestream_failure_through_the_factory_is_swallowed():
    """A broker error raised by the instance's own client is logged and gives no reading, as before."""
    api = MockEnphaseAPI()

    def failing_factory(**kwargs):
        raise OSError("broker unreachable")

    with _api_mqtt_factory(api, failing_factory):
        reading = run_async(api._read_livestream("12345", _livestream_boot("iot.example", "topic/x", "d"), "SERIAL"))
    assert reading is None
    assert any("Livestream failed" in m and "broker unreachable" in m for m in api.log_messages), "the failure is logged, got {}".format(api.log_messages)


def test_request_retry_backoff_sleeps_on_the_clock():
    """Connection errors and 5xx replies back off on the base clock, once per attempt, with no real waiting."""
    from enphase import ENPHASE_RETRIES

    started = time.monotonic()
    with patch("enphase.random.random", return_value=1.0):
        # A connection error waits 1 + retry * 5 seconds
        api = MockEnphaseAPI()
        clock = InstantClock()

        async def timing_out(*args, **kwargs):
            raise asyncio.TimeoutError()

        api.request_raw = timing_out
        with _api_clock(api, clock):
            assert run_async(api.request_json("GET", "/some/data.json")) is None
        assert clock.sleeps == [1 + retry * 5 for retry in range(ENPHASE_RETRIES)], "connection error backoff, got {}".format(clock.sleeps)

        # A failing server (5xx) waits (retry + 1) * 5 seconds, capped at 30
        api = MockEnphaseAPI()
        clock = InstantClock()
        api.set_http_response("/some/data.json", 503, None)
        with _api_clock(api, clock):
            assert run_async(api.request_json("GET", "/some/data.json")) is None
        assert clock.sleeps == [min(30, (retry + 1) * 5) for retry in range(ENPHASE_RETRIES)], "server error backoff, got {}".format(clock.sleeps)
    assert time.monotonic() - started < 2.0, "no real waiting"


def _expire_endpoint_cooldown(api, method, path):
    """Move an endpoint's cooldown end into the past, as if the pause had run out."""
    api.endpoint_cooldown[(method, path)]["until"] = datetime.now(timezone.utc) - timedelta(seconds=1)


def test_request_429_pauses_the_endpoint_without_retrying():
    """A 429 is not retried and pauses that endpoint, so later cycles do not hit it again until the cooldown ends (GH#6834)."""
    status_path = "/pv/settings/12345/battery_status.json"
    today_path = "/pv/systems/12345/today"
    api = MockEnphaseAPI()
    clock = InstantClock()
    api.set_http_response(status_path, 429, None)
    api.set_http_response(today_path, 200, {"stats": []})
    with _api_clock(api, clock):
        assert run_async(api.get_battery_status("12345")) is None
        assert len(api.request_log) == 1, "a 429 is not retried in the same call, got {}".format(api.request_log)
        assert clock.sleeps == [], "no backoff sleep on a 429, got {}".format(clock.sleeps)
        assert api.last_error_status == 429

        # The next cycles find the endpoint paused: no request, and no new log line
        logs_before = len(api.log_messages)
        for _ in range(3):
            assert run_async(api.get_battery_status("12345")) is None
        assert len(api.request_log) == 1, "a paused endpoint is not requested, got {}".format(api.request_log)
        assert api.last_error_status == 429
        assert len(api.log_messages) == logs_before, "the pause is logged once, when it starts, got {}".format(api.log_messages[logs_before:])
        from enphase import ENPHASE_ENDPOINT_COOLDOWN_MINUTES

        pause_logs = [m for m in api.log_messages if "pausing requests" in m]
        assert len(pause_logs) == 1 and "429" in pause_logs[0] and "{} minutes".format(ENPHASE_ENDPOINT_COOLDOWN_MINUTES) in pause_logs[0], pause_logs

        # Other endpoints are not affected
        assert run_async(api.get_today("12345")) is not None
        assert [r["path"] for r in api.request_log] == [status_path, today_path]

        # Once the pause ends the endpoint is tried again; another 429 doubles the pause
        _expire_endpoint_cooldown(api, "GET", status_path)
        assert run_async(api.get_battery_status("12345")) is None
        assert [r["path"] for r in api.request_log].count(status_path) == 2
        record = api.endpoint_cooldown[("GET", status_path)]
        assert record["failures"] == 2
        minutes = (record["until"] - datetime.now(timezone.utc)).total_seconds() / 60.0
        assert 2 * ENPHASE_ENDPOINT_COOLDOWN_MINUTES - 1 < minutes <= 2 * ENPHASE_ENDPOINT_COOLDOWN_MINUTES, minutes

        # A success clears the pause and the failure count
        _expire_endpoint_cooldown(api, "GET", status_path)
        api.set_http_response(status_path, 200, BATTERY_STATUS_PAYLOAD)
        assert run_async(api.get_battery_status("12345")) is not None
        assert ("GET", status_path) not in api.endpoint_cooldown
        assert api.battery_status["12345"]["soc_percent"] == 55.0


def test_request_5xx_pauses_the_endpoint_after_the_retries():
    """A 5xx is still retried within the call, then the endpoint is paused rather than retried again next cycle."""
    from enphase import ENPHASE_RETRIES

    path = "/pv/settings/12345/battery_status.json"
    api = MockEnphaseAPI()
    clock = InstantClock()
    api.set_http_response(path, 503, None)
    with _api_clock(api, clock):
        assert run_async(api.request_json("GET", path)) is None
        assert len(api.request_log) == ENPHASE_RETRIES
        assert api.last_error_status == 503, "the last status seen is reported, got {}".format(api.last_error_status)
        assert run_async(api.request_json("GET", path)) is None
    assert len(api.request_log) == ENPHASE_RETRIES, "no second ladder while paused, got {} requests".format(len(api.request_log))
    assert any("HTTP 503" in m and "pausing requests" in m for m in api.log_messages), api.log_messages


def test_request_connection_failure_pauses_the_endpoint():
    """A request that never gets a response is paused too, with the reason logged as no response."""
    from enphase import ENPHASE_RETRIES

    api = MockEnphaseAPI()
    clock = InstantClock()
    calls = []

    async def timing_out(*args, **kwargs):
        calls.append(args)
        raise asyncio.TimeoutError()

    api.request_raw = timing_out
    with _api_clock(api, clock):
        assert run_async(api.request_json("GET", "/some/data.json")) is None
        assert run_async(api.request_json("GET", "/some/data.json")) is None
    assert len(calls) == ENPHASE_RETRIES
    assert api.last_error_status is None
    assert any("no response" in m and "pausing requests" in m for m in api.log_messages), api.log_messages


def test_write_endpoint_paused_separately_from_its_read():
    """A paused write fails at once without a request, and does not pause the read of the same path."""
    path = "/service/batteryConfig/api/v1/profile/12345"
    api = MockEnphaseAPI()
    clock = InstantClock()
    api.set_http_response(path, 429, None)
    with _api_clock(api, clock):
        assert run_async(api.request_json("PUT", path, family="battery_config", json_body={}, context="reserve update")) is None
        assert run_async(api.request_json("PUT", path, family="battery_config", json_body={}, context="reserve update")) is None
        assert [r["method"] for r in api.request_log] == ["PUT"]
        assert any("PUT" in m and "(reserve update)" in m and "pausing requests" in m for m in api.log_messages), api.log_messages
        api.set_http_response(path, 200, {"data": {}})
        assert run_async(api.request_json("GET", path, family="battery_config")) == {"data": {}}
    assert [r["method"] for r in api.request_log] == ["PUT", "GET"]
    assert ("PUT", path) in api.endpoint_cooldown


def test_html_429_and_5xx_pause_the_endpoint_not_relogin():
    """A 429 or 5xx whose body is an HTML page is a rate limit or server error, not a login wall: no login(), and the endpoint is paused."""
    from enphase import ENPHASE_RETRIES

    html = "<!DOCTYPE html><html>Too many requests</html>"
    for status, expected_requests in ((429, 1), (503, ENPHASE_RETRIES)):
        path = "/pv/settings/12345/battery_status.json"
        api = MockEnphaseAPI()
        clock = InstantClock()
        logins = []

        async def counting_login():
            logins.append(1)
            return True

        api.login = counting_login
        api.set_http_response(path, status, None, text_data=html)
        with _api_clock(api, clock):
            assert run_async(api.request_json("GET", path)) is None
            assert run_async(api.request_json("GET", path)) is None
        assert logins == [], "an HTML {} is not an auth failure, login() called {} times".format(status, len(logins))
        assert len(api.request_log) == expected_requests, "HTML {}: expected {} requests, got {}".format(status, expected_requests, len(api.request_log))
        assert api.endpoint_cooldown[("GET", path)]["status"] == status
        assert api.last_error_status == status


def test_endpoint_cooldown_is_capped():
    """The doubling pause stops growing at the cap."""
    api = MockEnphaseAPI()
    assert hasattr(api, "_start_endpoint_cooldown"), "EnphaseAPI has no endpoint cooldown"
    from enphase import ENPHASE_ENDPOINT_COOLDOWN_MAX_MINUTES

    api.endpoint_cooldown[("GET", "/x")] = {"until": datetime.now(timezone.utc), "failures": 50, "status": 429}
    api._start_endpoint_cooldown("GET", "/x", 429)
    record = api.endpoint_cooldown[("GET", "/x")]
    assert record["failures"] == 51
    minutes = (record["until"] - datetime.now(timezone.utc)).total_seconds() / 60.0
    assert ENPHASE_ENDPOINT_COOLDOWN_MAX_MINUTES - 1 < minutes <= ENPHASE_ENDPOINT_COOLDOWN_MAX_MINUTES, minutes


def test_reconcile_backoff_sleeps_on_the_clock():
    """A schedule write that keeps failing pauses 1 + attempt * 3 seconds between attempts, on the base clock."""
    api = MockEnphaseAPI()
    _apply_setup(api, charge={"start_time": "02:00:00", "end_time": "05:00:00", "soc": 90, "enable": True})
    api.set_http_response(SCHEDULES_PATH, 409, {"error": {"status": "CONFLICTING_SCHEDULE_CFG"}})
    clock = InstantClock()
    started = time.monotonic()
    with patch("enphase.random.random", return_value=1.0):
        with _api_clock(api, clock):
            assert run_async(api.apply_battery_schedule("12345")) is False
    assert clock.sleeps == [1 + attempt * 3 for attempt in range(ENPHASE_RECONCILE_MAX_ATTEMPTS - 1)], "backoff between attempts, got {}".format(clock.sleeps)
    assert time.monotonic() - started < 2.0, "no real waiting"


def run_enphase_api_tests(my_predbat):
    """Run all Enphase API tests, returning 0 on success."""
    test_consecutive_writes_stay_on_one_schedule_across_a_reorder()
    test_get_schedules_pins_adopted_schedule_id()
    test_get_schedules_adopts_first_when_none_adopted_yet()
    test_get_schedules_readopts_when_pinned_id_disappears()
    test_get_schedules_deletes_sibling_schedules_in_write_mode()
    test_get_schedules_keeps_sibling_schedules_in_read_only_mode()
    test_cleanup_family_deletes_when_disabling()
    test_cleanup_family_skips_a_single_family_change()
    test_cleanup_family_deletes_when_force_recreate()
    test_cleanup_family_nothing_to_do_without_an_id()
    test_cleanup_family_delete_failure_is_tracked_when_disabling()
    test_cleanup_family_delete_failure_is_tracked_when_force_recreating()
    test_converge_family_creates_when_no_id()
    test_converge_family_updates_in_place_when_id_present()
    test_converge_family_no_op_when_already_matches()
    test_converge_family_activates_without_rewrite_when_matches_but_pending()
    test_converge_family_force_activate_when_underlying_setting_off()
    test_converge_family_write_failure_skips_activation()
    test_converge_family_disabled_target_is_a_no_op()
    test_desired_schedule_families_maps_export_soc_to_dtg_rbd_or_neither()
    test_desired_schedule_families_clamps_dtg_limit_to_reserve()
    test_reconcile_once_single_family_change_updates_in_place()
    test_reconcile_once_deletes_before_writing_when_two_families_change()
    test_reconcile_once_returns_false_when_any_step_fails()
    test_converge_reserve_writes_when_different()
    test_converge_reserve_no_op_when_zero_or_matching()
    test_apply_battery_schedule_retries_then_succeeds()
    test_apply_battery_schedule_gives_up_after_max_attempts()
    test_apply_battery_schedule_skips_everything_in_read_only_mode()
    test_request_json_failure_log_includes_method_and_context()
    test_converge_family_create_conflict_log_names_method_and_family()
    test_converge_family_failure_is_tracked_for_dashboard()
    test_converge_family_success_clears_a_previous_failure_flag()
    test_activate_cfg_mode_failure_is_tracked_for_dashboard()
    test_set_reserve_failure_is_tracked_for_dashboard()
    test_publish_schedule_write_health_reports_failures()
    test_publish_schedule_write_health_ok_when_no_failures()
    test_initialize_defaults()
    test_needs_refresh()
    test_is_alive()
    test_login_success()
    test_is_too_many_sessions()
    test_login_happy_path_with_session_text()
    test_login_too_many_sessions()
    test_login_mfa_rejected()
    test_safe_float_int_handle_na()
    test_get_battery_status_handles_na()
    test_reads_handle_na_values()
    test_log_api_call_redacts_token()
    test_log_api_call_redacts_livestream_credentials()
    test_login_dedupes_sites()
    test_run_single_site_publishes_once()
    test_run_startup_login_failure_keeps_startup_backoff()
    test_run_login_failure_after_startup_stays_alive_on_cache()
    test_run_login_cooldown_logged_once_per_cooldown()
    test_run_no_battery_returns_false_without_raising()
    test_login_transient_rejection_not_fatal()
    test_login_guard_rails()
    test_login_reuse_window()
    test_get_headers_site()
    test_get_headers_battery_config()
    test_request_json_success()
    test_request_json_401_relogin()
    test_request_json_login_wall()
    test_battery_config_variant_fallback()
    test_get_battery_status()
    test_inverter_time_and_system_status_sensors()
    test_log_api_call_suppresses_html()
    test_reads_nested_data_shape()
    test_get_site_settings()
    test_set_reserve_writes_profile_put()
    test_request_json_absorbs_xsrf_token()
    test_login_wall_does_not_corrupt_session()
    test_absorb_cookies_bp_xsrf_name()
    test_get_battery_status_percent_soc()
    test_today_channel_kwh()
    test_interval_power()
    test_interval_power_clamps_at_start_of_day()
    test_load_power_is_derived_from_the_other_channels()
    test_load_power_never_goes_negative()
    test_power_sensors_ignore_the_unsettled_bucket()
    test_decode_livestream_message()
    test_decode_livestream_message_balances()
    test_decode_livestream_message_rejects_rubbish()
    test_livestream_username_carries_the_authorizer_credentials()
    test_gateway_serial_read_from_today()
    test_publish_prefers_the_measured_livestream_reading()
    test_publish_falls_back_to_buckets_without_a_livestream_reading()
    test_live_power_is_never_persisted()
    test_failed_live_read_keeps_the_recent_reading()
    test_live_reading_older_than_the_window_falls_back_to_buckets()
    test_grid_power_is_positive_when_exporting()
    test_grid_power_from_buckets_is_positive_when_exporting()
    test_published_power_satisfies_the_predbat_energy_balance()
    test_get_schedules_parses_families()
    test_automatic_config()
    test_automatic_config_no_dtg_blocked()
    test_automatic_config_no_charge_support_blocked()
    test_get_schedules_supported_from_status()
    test_get_schedules_pending_family_is_still_supported()
    test_inverter_def_enphase()
    test_run_first_polls_all_tiers()
    test_run_reconciles_schedule_periodically_not_every_poll()
    test_get_today()
    test_publish_data_sensors()
    test_sync_local_schedule_from_cloud()
    test_publish_schedule_entities()
    test_event_handlers_update_local_schedule()
    test_reserve_number_event_writes_immediately()
    test_write_switch_triggers_apply()
    test_schedules_equal()
    test_schedules_equal_none_limit()
    test_apply_charge_schedule_creates()
    test_apply_export_target_selects_dtg_rbd_or_none()
    test_apply_export_dtg_limit_clamped_to_reserve()
    test_apply_updates_existing_by_id()
    test_apply_caches_write_no_rewrite()
    test_set_reserve_caches_written_value()
    test_apply_no_change_no_write()
    test_activate_cfg_mode()
    test_apply_activates_cfg_after_write()
    test_apply_no_activate_cfg_when_charge_disabled()
    test_apply_no_activate_cfg_when_unchanged()
    test_activate_dtg_mode()
    test_activate_rbd_mode()
    test_apply_activates_dtg_after_write()
    test_apply_activates_rbd_after_write()
    test_apply_no_activate_dtg_when_export_disabled()
    test_apply_no_activate_dtg_when_freeze_not_real_export()
    test_apply_no_activate_dtg_when_unchanged()
    test_activate_cfg_mode_failure_leaves_cache_untouched()
    test_activate_dtg_mode_failure_leaves_cache_untouched()
    test_activate_rbd_mode_failure_leaves_cache_untouched()
    test_apply_activates_pending_schedule_without_rewrite()
    test_is_schedule_pending_null_status_is_not_pending()
    test_apply_no_crash_when_cached_status_none()
    test_activate_dtg_mode_clears_pending_status_on_success()
    test_activate_rbd_mode_clears_pending_status_on_success()
    test_apply_pending_dtg_not_reactivated_after_success()
    test_apply_activates_cfg_when_setting_off_but_schedule_matches()
    test_enphase_catalogue_none_before_discovery()
    test_enphase_record_shape()
    test_enphase_record_reports_hybrid_false_for_ac_batteries()
    test_enphase_record_rebuilds_its_inverter_def_row()
    test_enphase_record_agrees_with_automatic_config()
    test_enphase_record_keeps_pv_despite_automatic_ignore_pv()
    test_enphase_round_trip_keeps_site_id_readable()
    test_enphase_catalogue_filed_when_site_cannot_be_configured()
    run_enphase_automatic_tests()
    test_delete_schedule_posts_to_the_delete_endpoint()
    test_instances_use_their_own_mqtt_factory()
    test_livestream_failure_through_the_factory_is_swallowed()
    test_request_retry_backoff_sleeps_on_the_clock()
    test_request_429_pauses_the_endpoint_without_retrying()
    test_request_5xx_pauses_the_endpoint_after_the_retries()
    test_request_connection_failure_pauses_the_endpoint()
    test_write_endpoint_paused_separately_from_its_read()
    test_html_429_and_5xx_pause_the_endpoint_not_relogin()
    test_endpoint_cooldown_is_capped()
    test_reconcile_backoff_sleeps_on_the_clock()
    print("**** Enphase API tests passed ****")
    return 0
