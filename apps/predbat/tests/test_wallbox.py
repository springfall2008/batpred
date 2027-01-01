# fmt: off
# pylint: disable=line-too-long
"""
Unit tests for the Wallbox EV charger integration
"""

import asyncio
import datetime
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytz

# Add parent directory to path for imports
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.test_infra import run_async
from mock_base import CoordinatorHarness, MockBase

from wallbox import (
    CHARGER_LIST_SECONDS,
    MAX_POLL_SECONDS,
    MIN_POLL_SECONDS,
    WALLBOX_API_URL,
    WALLBOX_AUTH_URL,
    WALLBOX_OCPP_CONNECTED,
    WALLBOX_STATUS,
    WallboxAPI,
    WallboxApiError,
    WallboxAuthError,
    WallboxRefusedError,
    WallboxRateLimitError,
    WallboxStateError,
    WallboxTransport,
    basic_auth_header,
    normalise_charger,
    plugged_state,
)


def _response(json_data=None, status=200, json_error=None):
    """Build a mock aiohttp response usable as an async context manager."""
    response = MagicMock()
    response.status = status
    if json_error is not None:
        response.json = AsyncMock(side_effect=json_error)
    else:
        response.json = AsyncMock(return_value=json_data)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    return response


def _session(responses):
    """Build a mock aiohttp session whose request() returns the next queued response.

    A queued exception instance is raised instead. Returns (session, calls), where calls
    records the method, URL, headers and JSON body of every request in order.
    """
    calls = []
    queue = list(responses)

    def _request(method, url, **kwargs):
        """Record the request, then return or raise the next queued item."""
        calls.append({"method": method, "url": url, "headers": kwargs.get("headers") or {}, "json": kwargs.get("json")})
        item = queue.pop(0) if queue else _response({})
        if isinstance(item, BaseException):
            raise item
        return item

    session = MagicMock()
    session.request = _request
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session, calls


def _auth_payload(token="jwt-1", refresh="refresh-1", life=3600, refresh_life=86400):
    """Build a sign in response whose TTLs are absolute epoch milliseconds, as Wallbox sends them."""
    now = time.time()
    return {"data": {"attributes": {"token": token, "refresh_token": refresh, "ttl": int((now + life) * 1000), "refresh_token_ttl": int((now + refresh_life) * 1000)}}}


MOCK_GROUPS = {"result": {"groups": [{"chargers": [{"id": 202}, {"id": 101}]}, {"chargers": []}]}}

# Status payloads in the shape of the Home Assistant wallbox integration's own test
# fixture (tests/components/wallbox/const.py). These stand in for payloads captured from a
# real charger with `python3 wallbox.py --raw`, and should be replaced by such captures.
MOCK_STATUS_CHARGING = {
    "charging_power": 7.2,
    "status_id": 193,
    "max_available_power": 25.0,
    "charging_speed": 32,
    "added_range": 150,
    "added_energy": 44.697,
    "name": "Garage",
    "config_data": {
        "max_charging_current": 24,
        "energy_price": 0.4,
        "locked": False,
        "serial_number": "900001",
        "part_number": "PLP1-0-2-4-9-002-E",
        "software": {"currentVersion": "5.5.10"},
        "currency": {"code": "EUR/kWh"},
        "icp_max_current": 20,
        "plan": {"features": ["POWER_BOOST"]},
        "ecosmart": {"enabled": False, "mode": 0},
    },
}
MOCK_STATUS_READY = dict(MOCK_STATUS_CHARGING, charging_power=0, status_id=161, charging_speed=0, added_range=0, added_energy=0)
MOCK_STATUS_PAUSED = dict(MOCK_STATUS_CHARGING, charging_power=0, status_id=178, charging_speed=0)

# A real status payload, captured on 5 Oct 2026 from a Pulsar Plus (firmware 6.7.43) that was
# locked with no car connected. Account identifiers and names are replaced; every field and its
# type is as Wallbox sent it.
# cspell:disable
MOCK_STATUS_LOCKED_CAPTURED = {'added_discharged_energy': 0,
 'added_energy': 0,
 'added_green_energy': 0,
 'added_grid_energy': 0,
 'added_range': 477,
 'car_id': 1,
 'car_plate': '',
 'charging_power': 0,
 'charging_speed': 0,
 'charging_time': 19717,
 'config_data': {'auto_lock': 0,
                 'auto_lock_time': 60,
                 'available': 1,
                 'charger_has_image': 0,
                 'charger_id': 101,
                 'charger_load_type': 'Private',
                 'connection_type': 1,
                 'contract_charging_available': False,
                 'country': {'code': 'GBR', 'id': 180, 'iso2': 'GB', 'name': 'REINO UNIDO', 'phone_code': '44'},
                 'currency': {'code': 'GBP', 'id': 48, 'name': 'United Kingdom Pound', 'symbol': '£'},
                 'dca_status': 0,
                 'ecosmart': {'enabled': False, 'mode': 0, 'percentage': 100},
                 'energyCost': {'inheritedGroupId': None, 'value': 0.075},
                 'energy_price': 0.075,
                 'gesture_status': 7,
                 'grid_type': 0,
                 'group_id': 1,
                 'home_power_export_setpoint': None,
                 'home_sharing': 0,
                 'icp_max_current': 0,
                 'language': 'EN',
                 'live_refresh_time': 30,
                 'locked': 1,
                 'max_available_current': 32,
                 'max_charging_current': 32,
                 'max_charging_unit': 'amp',
                 'max_charging_value': 32,
                 'mid_enabled': 0,
                 'mid_margin': 1,
                 'mid_margin_unit': 1,
                 'mid_serial_number': '',
                 'mid_status': 1,
                 'multiuser': 1,
                 'name': 'Garage',
                 'ocpp_ready': 'ocpp_1.6j',
                 'operation_mode': 'ocpp',
                 'owner_id': 1,
                 'part_number': 'PLP1-0-2-2-E-002-C',
                 'phase_switch': {'enabled': False},
                 'plan': {'features': ['DEFAULT_FEATURE',
                                       'POWER_BOOST',
                                       'MOBILE_CONNECTIVITY',
                                       'CHARGER_SUBGROUPS',
                                       'USER_SUBGROUPS',
                                       'DYNAMIC_POWER_SHARING',
                                       'PAYMENTS',
                                       'SET_UP_INCLUDED',
                                       'BULK_ACTIONS',
                                       'AUTOMATIC_REPORTING',
                                       'BILLING',
                                       'STATISTICS'],
                          'plan_name': 'Business'},
                 'power_sharing_config': 256,
                 'purchased_power': 0,
                 'remote_action': 0,
                 'rfid_type': None,
                 'serial_number': '900001',
                 'session_segment_length': 300,
                 'sha256_charger_image': None,
                 'show_default_user': 1,
                 'show_email': 1,
                 'show_lastname': 1,
                 'show_name': 1,
                 'show_profile': 1,
                 'sim_iccid': None,
                 'software': {'currentVersion': '6.7.43', 'fileName': 'plp1.tar', 'latestVersion': '6.7.43', 'updateAvailable': False},
                 'state': None,
                 'sync_timestamp': 1791199799,
                 'tariffs': [],
                 'timezone': 'Europe/London',
                 'uid': '00000000000000000000000000',
                 'unlock_user_id': 1,
                 'update_refresh_time': 300,
                 'user_socket_locking': 0,
                 'zipcode': None},
 'cost': 0,
 'current_mode': 1,
 'depot_name': 'Home',
 'depot_price': 0.05,
 'finished': True,
 'grid': {'status': 0},
 'last_sync': '2026-10-05 17:00:05',
 'max_available_power': 32,
 'mid_status': 1,
 'name': 'Garage',
 'ocpp_status': 4,
 'power_sharing_status': 0,
 'preventive_discharge': False,
 'pru': {'status': 0},
 'state_of_charge': None,
 'status_id': 209,
 'user_id': 1,
 'user_name': 'default'}
# cspell:enable


def test_basic_auth_header():
    """The Basic header is UTF-8, so a colon or accented character in the password survives."""
    assert basic_auth_header("user@example.com", "secret") == "Basic dXNlckBleGFtcGxlLmNvbTpzZWNyZXQ="  # cspell:disable-line
    # base64 of "a:pä:ss" encoded as UTF-8
    assert basic_auth_header("a", "pä:ss") == "Basic YTpww6Q6c3M="  # cspell:disable-line
    print("  ✓ Basic auth header is built as UTF-8")


def test_transport_signs_in_then_lists_chargers():
    """The first call signs in with Basic auth and the Partner header, then uses the bearer token."""
    session, calls = _session([_response(_auth_payload()), _response(MOCK_GROUPS)])
    transport = WallboxTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        chargers = run_async(transport.list_chargers())

    assert chargers == [202, 101], chargers
    assert calls[0]["url"] == WALLBOX_AUTH_URL + "users/signin"
    assert calls[0]["headers"]["Authorization"] == basic_auth_header("user@example.com", "secret")
    assert calls[0]["headers"]["Partner"] == "wallbox"
    assert calls[1]["url"] == WALLBOX_API_URL + "v3/chargers/groups"
    assert calls[1]["headers"]["Authorization"] == "Bearer jwt-1"
    print("  ✓ Transport signs in then lists chargers")


def test_transport_reuses_a_valid_token():
    """A token with life left is reused: two reads make one sign in."""
    session, calls = _session([_response(_auth_payload()), _response({"status_id": 193}), _response({"status_id": 161})])
    transport = WallboxTransport(print, "user@example.com", "secret")
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        first = run_async(transport.get_status(101))
        second = run_async(transport.get_status(101))

    assert first == {"status_id": 193} and second == {"status_id": 161}
    assert [call["url"] for call in calls] == [WALLBOX_AUTH_URL + "users/signin", WALLBOX_API_URL + "chargers/status/101", WALLBOX_API_URL + "chargers/status/101"]
    print("  ✓ A valid token is reused")


def test_transport_refreshes_an_expired_token():
    """An expired token with a live refresh token is refreshed with a bearer call, not a sign in."""
    session, calls = _session([_response(_auth_payload(token="jwt-2")), _response({"status_id": 193})])
    transport = WallboxTransport(print, "user@example.com", "secret")
    transport.token = "jwt-1"
    transport.token_expiry = time.time() - 10
    transport.refresh_token = "refresh-1"
    transport.refresh_expiry = time.time() + 3600
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        run_async(transport.get_status(101))

    assert calls[0]["url"] == WALLBOX_AUTH_URL + "users/refresh-token"
    assert calls[0]["headers"]["Authorization"] == "Bearer refresh-1"
    assert calls[0]["headers"]["Partner"] == "wallbox"
    assert calls[1]["headers"]["Authorization"] == "Bearer jwt-2"
    print("  ✓ An expired token is refreshed")


def test_transport_signs_in_when_the_refresh_is_rejected():
    """A 401 on refresh means the refresh token was revoked: fall back to a full sign in."""
    session, calls = _session([_response({}, status=401), _response(_auth_payload(token="jwt-3")), _response({"status_id": 193})])
    transport = WallboxTransport(print, "user@example.com", "secret")
    transport.token = "jwt-1"
    transport.token_expiry = time.time() - 10
    transport.refresh_token = "refresh-1"
    transport.refresh_expiry = time.time() + 3600
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        run_async(transport.get_status(101))

    assert [call["url"] for call in calls] == [WALLBOX_AUTH_URL + "users/refresh-token", WALLBOX_AUTH_URL + "users/signin", WALLBOX_API_URL + "chargers/status/101"]
    assert calls[2]["headers"]["Authorization"] == "Bearer jwt-3"
    print("  ✓ A rejected refresh falls back to sign in")


def test_transport_bad_credentials():
    """A 403 on sign in is an auth error, recorded with reason auth_error."""
    session, _ = _session([_response({}, status=403)])
    transport = WallboxTransport(print, "user@example.com", "wrong")
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call") as mock_record:
        try:
            run_async(transport.list_chargers())
            raise AssertionError("Expected WallboxAuthError")
        except WallboxAuthError:
            pass
    assert mock_record.call_args.kwargs.get("reason") == "auth_error"
    print("  ✓ Bad credentials raise WallboxAuthError")


def test_transport_retries_once_after_a_revoked_token():
    """A 401 on a data call drops the token, signs in again and retries the call once."""
    session, calls = _session([_response({}, status=401), _response(_auth_payload(token="jwt-9")), _response({"status_id": 193})])
    transport = WallboxTransport(print, "user@example.com", "secret")
    transport.token = "jwt-1"
    transport.token_expiry = time.time() + 3600
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        status = run_async(transport.get_status(101))

    assert status == {"status_id": 193}
    assert calls[1]["url"] == WALLBOX_AUTH_URL + "users/signin"
    assert calls[2]["headers"]["Authorization"] == "Bearer jwt-9"
    print("  ✓ A revoked token is replaced and the call retried once")


def test_transport_rate_limit_and_failures():
    """429 is its own error; a 500, a timeout, a dropped connection and a non-JSON body are API errors."""
    cases = [
        (_response({}, status=429), WallboxRateLimitError, "rate_limit"),
        (_response({}, status=500), WallboxApiError, "server_error"),
        (_response({}, status=404), WallboxApiError, "client_error"),
        (asyncio.TimeoutError(), WallboxApiError, "connection_error"),
        (aiohttp.ClientError("boom"), WallboxApiError, "connection_error"),
        (_response(json_error=ValueError("not json")), WallboxApiError, "decode_error"),
        (_response(["not", "a", "dict"]), WallboxApiError, "decode_error"),
    ]
    for item, expected, reason in cases:
        session, _ = _session([item])
        transport = WallboxTransport(print, "user@example.com", "secret")
        transport.token = "jwt-1"
        transport.token_expiry = time.time() + 3600
        with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call") as mock_record:
            try:
                run_async(transport.get_status(101))
                raise AssertionError("Expected {}".format(expected.__name__))
            except expected:
                pass
        assert mock_record.call_args.kwargs.get("reason") == reason, (expected, mock_record.call_args)
    print("  ✓ Rate limit and failures map to the right errors and metric reasons")


def _status(status_id=193, power=7.2, energy=4.5, locked=False, max_current=32, eco=None, name="Garage", mode=None):
    """Build a status payload in the shape Wallbox returns, for the fields Predbat reads."""
    config = {"max_charging_current": max_current, "locked": locked, "serial_number": "900001", "part_number": "PLP1-0-2-4-9-002-E", "software": {"currentVersion": "5.5.10"}}
    if eco is not None:
        config["ecosmart"] = eco
    if mode is not None:
        config["operation_mode"] = mode
    return {"status_id": status_id, "charging_power": power, "added_energy": energy, "max_available_power": 32, "name": name, "config_data": config}


def test_normalise_charging():
    """A charging payload gives watts, session energy and the identity fields."""
    charger = normalise_charger(101, _status())
    assert charger.charger_id == "101"
    assert charger.name == "Garage" and charger.serial == "900001"
    assert charger.part_number == "PLP1-0-2-4-9-002-E" and charger.software_version == "5.5.10"
    assert charger.status == "Charging" and charger.status_id == 193
    assert charger.connected is True and charger.charging is True and charger.paused is False
    assert charger.power_w == 7200.0, charger.power_w
    assert charger.session_energy_kwh == 4.5
    assert charger.max_charging_current == 32 and charger.max_available_current == 32
    assert charger.locked is False and charger.eco_smart is None
    print("  ✓ A charging payload is normalised")


def test_normalise_status_table():
    """Every status code maps to the documented text, connected, charging and paused flags."""
    expected = {
        193: ("Charging", True, True, False), 194: ("Charging", True, True, False), 195: ("Charging", True, True, False),
        196: ("Discharging", True, False, False),
        178: ("Paused", True, False, True), 182: ("Paused", True, False, True),
        177: ("Scheduled", True, False, False), 179: ("Scheduled", True, False, False),
        164: ("Waiting", True, False, False),
        180: ("Waiting for car demand", True, False, False), 181: ("Waiting for car demand", True, False, False),
        183: ("Waiting in queue by Power Sharing", True, False, False), 184: ("Waiting in queue by Power Sharing", True, False, False),
        185: ("Waiting in queue by Power Boost", True, False, False), 186: ("Waiting in queue by Power Boost", True, False, False),
        187: ("Waiting MID failed", True, False, False), 188: ("Waiting MID safety margin exceeded", True, False, False),
        189: ("Waiting in queue by Eco-Smart", True, False, False),
        210: ("Locked, car connected", True, False, False),
        165: ("Locked", False, False, False), 209: ("Locked", False, False, False),
        161: ("Ready", False, False, False), 162: ("Ready", False, False, False),
        0: ("Disconnected", False, False, False), 163: ("Disconnected", False, False, False),
        166: ("Updating", False, False, False),
        14: ("Error", False, False, False), 15: ("Error", False, False, False),
    }
    assert set(expected) == set(WALLBOX_STATUS), set(expected) ^ set(WALLBOX_STATUS)
    for status_id, (text, connected, charging, paused) in expected.items():
        charger = normalise_charger(101, _status(status_id=status_id))
        assert (charger.status, charger.connected, charger.charging, charger.paused) == (text, connected, charging, paused), status_id
    unknown = normalise_charger(101, _status(status_id=999))
    assert (unknown.status, unknown.connected, unknown.charging, unknown.paused) == ("Unknown", False, False, False)
    print("  ✓ Every status code maps to the right state")


def test_normalise_eco_smart():
    """Eco-Smart is None when unsupported, off when disabled, otherwise the mode."""
    assert normalise_charger(101, _status()).eco_smart is None
    assert normalise_charger(101, _status(eco={"enabled": False, "mode": 0})).eco_smart == "off"
    assert normalise_charger(101, _status(eco={"enabled": True, "mode": 0})).eco_smart == "eco_mode"
    assert normalise_charger(101, _status(eco={"enabled": True, "mode": 1})).eco_smart == "full_solar"
    assert normalise_charger(101, _status(eco={"enabled": True})).eco_smart is None
    print("  ✓ Eco-Smart mode is normalised")


def test_normalise_handles_bad_values():
    """Null numbers, a missing config block and a non-dict payload give safe defaults, never an exception."""
    charger = normalise_charger(101, {"status_id": None, "charging_power": None, "added_energy": "junk", "config_data": None})
    assert charger.status == "Disconnected" and charger.connected is False
    assert charger.power_w == 0.0 and charger.session_energy_kwh == 0.0
    assert charger.max_charging_current == 0 and charger.max_available_current == 0
    assert charger.name == "Wallbox 101" and charger.serial == "" and charger.locked is False

    empty = normalise_charger(101, "not a dict")
    assert empty.status == "Disconnected" and empty.power_w == 0.0

    truthy_lock = normalise_charger(101, _status(locked=1))
    assert truthy_lock.locked is True
    print("  ✓ Bad values normalise to safe defaults")


def test_normalise_captured_payloads():
    """The payloads captured from a real charger normalise to the states they were captured in."""
    charging = normalise_charger(101, MOCK_STATUS_CHARGING)
    assert charging.charging is True and charging.power_w > 0
    ready = normalise_charger(101, MOCK_STATUS_READY)
    assert ready.connected is False and ready.power_w == 0.0
    paused = normalise_charger(101, MOCK_STATUS_PAUSED)
    assert paused.paused is True and paused.connected is True
    print("  ✓ Captured payloads normalise to their real states")


def _signed_in_transport():
    """A transport that already holds a valid token, so each test sees only the call it makes."""
    transport = WallboxTransport(print, "user@example.com", "secret")
    transport.token = "jwt-1"
    transport.token_expiry = time.time() + 3600
    return transport


def test_transport_control_requests():
    """Each control sends exactly the method, URL and body the Wallbox API expects."""
    eco_body = lambda enabled, mode: {"data": {"attributes": {"enabled": enabled, "mode": mode}, "type": "eco_smart"}}
    cases = [
        (lambda t: t.pause(101), "POST", "v3/chargers/101/remote-action", {"action": 2}),
        (lambda t: t.resume(101), "POST", "v3/chargers/101/remote-action", {"action": 1}),
        (lambda t: t.resume_schedule(101), "POST", "v3/chargers/101/remote-action", {"action": 9}),
        (lambda t: t.set_locked(101, True), "PUT", "v2/charger/101", {"locked": 1}),
        (lambda t: t.set_locked(101, False), "PUT", "v2/charger/101", {"locked": 0}),
        (lambda t: t.set_max_charging_current(101, 16), "PUT", "v2/charger/101", {"maxChargingCurrent": 16}),
        (lambda t: t.set_eco_smart(101, "off"), "PUT", "v4/chargers/101/eco-smart", eco_body(0, 0)),
        (lambda t: t.set_eco_smart(101, "eco_mode"), "PUT", "v4/chargers/101/eco-smart", eco_body(1, 0)),
        (lambda t: t.set_eco_smart(101, "full_solar"), "PUT", "v4/chargers/101/eco-smart", eco_body(1, 1)),
    ]
    for action, method, path, body in cases:
        session, calls = _session([_response({})])
        with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
            run_async(action(_signed_in_transport()))
        assert len(calls) == 1, calls
        assert (calls[0]["method"], calls[0]["url"], calls[0]["json"]) == (method, WALLBOX_API_URL + path, body), calls[0]
        assert calls[0]["headers"]["Content-Type"] == "application/json;charset=UTF-8"
    print("  ✓ Control calls send the right method, URL and body")


def test_transport_control_refused():
    """A 403 on a write is Wallbox refusing the control, not bad credentials, and is not retried behind a sign in.

    Seen live for a pause sent to a locked charger from an admin account, so the message must
    not claim the cause is missing rights.
    """
    session, calls = _session([_response({}, status=403)])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        try:
            run_async(_signed_in_transport().set_locked(101, True))
            raise AssertionError("Expected WallboxRefusedError")
        except WallboxRefusedError as exc:
            assert "locked" in str(exc) and "HTTP 403" in str(exc), str(exc)
            assert "needs admin rights" not in str(exc), "Missing rights is one possible cause, not the diagnosis"
    assert len(calls) == 1, "A refusal must not trigger a sign in and retry"
    print("  ✓ A 403 on a write raises WallboxRefusedError without guessing the cause")


def test_transport_control_accepts_an_empty_body():
    """Eco-Smart answers with no JSON body; that is a success, not a decode error."""
    session, _ = _session([_response(json_error=ValueError("empty"))])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        assert run_async(_signed_in_transport().set_eco_smart(101, "off")) == {}
    print("  ✓ A control call with an empty body succeeds")


def test_transport_rejects_an_unknown_eco_smart_mode():
    """An Eco-Smart mode that is not one of the three options never reaches the API."""
    session, calls = _session([])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        try:
            run_async(_signed_in_transport().set_eco_smart(101, "turbo"))
            raise AssertionError("Expected WallboxApiError")
        except WallboxApiError:
            pass
    assert calls == []
    print("  ✓ An unknown Eco-Smart mode is rejected locally")


class _StubTransport:
    """In-memory transport: serves statuses by charger id and records every call."""

    def __init__(self, statuses=None):
        """Hold the statuses to serve; errors maps a call tuple to an exception to raise once."""
        self.statuses = statuses if statuses is not None else {101: _status()}
        self.calls = []
        self.errors = {}
        self.ocpp = {}

    def _record(self, *call):
        """Record a call, raising the queued error for it if there is one."""
        self.calls.append(call)
        error = self.errors.pop(call, None) or self.errors.pop((call[0],), None)
        if error:
            raise error
        return {}

    async def list_chargers(self):
        """Return the ids of the statuses held."""
        self._record("list_chargers")
        return list(self.statuses)

    async def get_status(self, charger_id):
        """Return one charger's status payload."""
        self._record("get_status", charger_id)
        return self.statuses[charger_id]

    async def pause(self, charger_id):
        """Record a pause."""
        return self._record("pause", charger_id)

    async def resume(self, charger_id):
        """Record a resume."""
        return self._record("resume", charger_id)

    async def resume_schedule(self, charger_id):
        """Record a resume schedule."""
        return self._record("resume_schedule", charger_id)

    async def set_locked(self, charger_id, locked):
        """Record a lock change."""
        return self._record("set_locked", charger_id, locked)

    async def set_max_charging_current(self, charger_id, amps):
        """Record a current change."""
        return self._record("set_max_charging_current", charger_id, amps)

    async def set_eco_smart(self, charger_id, mode):
        """Record an Eco-Smart change."""
        return self._record("set_eco_smart", charger_id, mode)

    async def get_ocpp_configuration(self, charger_id):
        """Return the OCPP configuration held for a charger."""
        self._record("get_ocpp_configuration", charger_id)
        return self.ocpp.setdefault(charger_id, {"type": "ocpp", "address": "wss://ocpp.example", "chargePointIdentity": "id-1", "password": "pw", "connectionStatus": 4})

    async def set_ocpp_mode(self, charger_id, ocpp):
        """Record an OCPP switch and move the stub's configuration to match."""
        reply = self._record("set_ocpp_mode", charger_id, ocpp)
        configuration = self.ocpp.setdefault(charger_id, {"type": "ocpp", "address": "wss://ocpp.example", "chargePointIdentity": "id-1", "password": "pw", "connectionStatus": 4})
        configuration["type"] = "ocpp" if ocpp else "wallbox"
        return reply or configuration

    def count(self, name):
        """How many times a call of this name was made."""
        return len([call for call in self.calls if call[0] == name])


def _make_component(statuses=None, **overrides):
    """Build a WallboxAPI against MockBase, with a real discovery Coordinator, a stub transport and a captured log."""
    args = {"username": "user@example.com", "password": "secret", "automatic": True, "wallbox_control": False, "poll_seconds": 120}
    args.update(overrides)
    base = MockBase()
    # A car plan newer than any car number discovery gives, as control waits for one
    base.car_plan_published = base.now_utc + datetime.timedelta(minutes=1)
    harness = CoordinatorHarness(base)
    component = WallboxAPI(base, **args)
    component.component_name = "wallbox"
    harness.register("wallbox", component)
    component.transport = _StubTransport(statuses)
    component.log_messages = []
    component.log = component.log_messages.append
    return component


def _logged(component, text):
    """Was a message containing this text logged."""
    return any(text in message for message in component.log_messages)


def test_component_registration():
    """The component is registered with matching config keys and event filter."""
    import inspect

    from components import COMPONENT_LIST, load_component_class
    from config import APPS_SCHEMA

    entry = COMPONENT_LIST["wallbox"]
    assert load_component_class(entry) is WallboxAPI
    assert entry["event_filter"] == "predbat_wallbox_"
    assert entry["phase"] == 1 and entry["can_restart"] is True
    assert entry["args"]["username"]["required"] is True and entry["args"]["username"]["secret"] is True
    assert entry["args"]["password"]["required"] is True and entry["args"]["password"]["secret"] is True
    assert {spec["config"] for spec in entry["args"].values()} == {"wallbox_username", "wallbox_password", "wallbox_automatic", "wallbox_control", "wallbox_poll_seconds"}
    parameters = inspect.signature(WallboxAPI.initialize).parameters
    for arg_name, spec in entry["args"].items():
        assert arg_name in parameters, "initialize() has no parameter '{}'".format(arg_name)
        assert spec["config"] in APPS_SCHEMA, "{} missing from APPS_SCHEMA".format(spec["config"])
    print("  ✓ Component is registered with matching config keys")


def test_component_poll_seconds_is_clamped():
    """The poll interval is a whole number of minutes between the limits."""
    assert _make_component(poll_seconds=120).poll_seconds == 120
    assert _make_component(poll_seconds=90).poll_seconds == 120
    assert _make_component(poll_seconds=5).poll_seconds == MIN_POLL_SECONDS
    assert _make_component(poll_seconds=99999).poll_seconds == MAX_POLL_SECONDS
    assert _make_component(poll_seconds="junk").poll_seconds == 120
    print("  ✓ Poll interval is rounded and clamped")


def test_component_missing_credentials():
    """Without both credentials there is no transport and run() fails."""
    component = WallboxAPI(MockBase(), username=None, password="secret")
    assert component.transport is None
    assert run_async(component.run(0, True)) is False
    print("  ✓ Missing credentials leave the component failed")


def test_component_publishes_one_charger():
    """One charger without Eco-Smart publishes exactly the expected entities and values."""
    component = _make_component()
    assert run_async(component.run(0, True)) is True

    entities = component.base.entities
    prefix = "predbat_wallbox_101"
    wallbox_entities = {name for name in entities if "_wallbox_" in name}
    assert wallbox_entities == {
        "sensor.{}_status".format(prefix), "sensor.{}_power".format(prefix), "sensor.{}_session_energy".format(prefix),
        "binary_sensor.{}_connected".format(prefix), "binary_sensor.{}_plugged".format(prefix), "binary_sensor.{}_charging".format(prefix),
        "switch.{}_charging".format(prefix), "switch.{}_locked".format(prefix), "switch.{}_ocpp".format(prefix), "number.{}_max_charging_current".format(prefix),
    }, wallbox_entities
    assert entities["sensor.{}_status".format(prefix)]["state"] == "Charging"
    status_attributes = entities["sensor.{}_status".format(prefix)]["attributes"]
    assert status_attributes["status_id"] == 193 and status_attributes["serial_number"] == "900001" and status_attributes["name"] == "Garage"
    assert entities["sensor.{}_power".format(prefix)]["state"] == 7200.0
    assert entities["sensor.{}_power".format(prefix)]["attributes"]["unit_of_measurement"] == "W"
    assert entities["sensor.{}_session_energy".format(prefix)]["state"] == 4.5
    assert entities["binary_sensor.{}_connected".format(prefix)]["state"] == "on"
    assert entities["binary_sensor.{}_plugged".format(prefix)]["state"] == "on"
    assert entities["binary_sensor.{}_charging".format(prefix)]["state"] == "on"
    assert entities["switch.{}_charging".format(prefix)]["state"] == "on"
    assert entities["switch.{}_locked".format(prefix)]["state"] == "off"
    number = entities["number.{}_max_charging_current".format(prefix)]
    assert number["state"] == 32 and number["attributes"]["min"] == 6 and number["attributes"]["max"] == 32 and number["attributes"]["step"] == 1
    assert component.last_success_timestamp is not None
    print("  ✓ One charger publishes the expected entities")


def test_component_publishes_two_chargers_and_eco_smart():
    """Each charger gets its own entities, and the Eco-Smart select appears only where supported."""
    component = _make_component({202: _status(status_id=161, power=0, energy=0), 101: _status(eco={"enabled": True, "mode": 1})})
    assert run_async(component.run(0, True)) is True

    entities = component.base.entities
    assert entities["sensor.predbat_wallbox_202_status"]["state"] == "Ready"
    assert entities["binary_sensor.predbat_wallbox_202_connected"]["state"] == "off"
    assert entities["binary_sensor.predbat_wallbox_202_plugged"]["state"] == "off"
    assert entities["switch.predbat_wallbox_202_charging"]["state"] == "off"
    select = entities["select.predbat_wallbox_101_eco_smart"]
    assert select["state"] == "full_solar" and select["attributes"]["options"] == ["off", "eco_mode", "full_solar"]
    assert "select.predbat_wallbox_202_eco_smart" not in entities
    assert [charger.charger_id for charger in component.ordered_chargers()] == ["101", "202"]
    print("  ✓ Two chargers publish separately, Eco-Smart only where supported")


def test_component_poll_cadence():
    """Status is polled on the first run and every poll_seconds; the charger list every 30 minutes."""
    component = _make_component()
    run_async(component.run(0, True))
    assert component.transport.count("get_status") == 1 and component.transport.count("list_chargers") == 1
    run_async(component.run(60, False))
    assert component.transport.count("get_status") == 1, "60s is between polls at poll_seconds=120"
    run_async(component.run(120, False))
    assert component.transport.count("get_status") == 2
    assert component.transport.count("list_chargers") == 1, "The charger list is not refetched every poll"
    run_async(component.run(1800, False))
    assert component.transport.count("list_chargers") == 2
    print("  ✓ Poll cadence follows poll_seconds and the 30 minute list refresh")


def test_component_no_chargers():
    """An account with no chargers warns on the first run and does not stamp a success."""
    component = _make_component({})
    assert run_async(component.run(0, True)) is True
    assert _logged(component, "no chargers were found")
    assert component.last_success_timestamp is None
    assert not [name for name in component.base.entities if "_wallbox_" in name]
    print("  ✓ An account with no chargers warns and publishes nothing")


def test_component_one_charger_failing_does_not_blank_the_other():
    """A status failure on one charger keeps the other published and keeps the charger order."""
    component = _make_component({101: _status(), 202: _status(status_id=161, power=0)})
    run_async(component.run(0, True))
    component.transport.errors[("get_status", 202)] = WallboxApiError("HTTP 500")
    component.transport.statuses[101] = _status(status_id=178, power=0)

    assert run_async(component.run(120, False)) is True
    assert component.base.entities["sensor.predbat_wallbox_101_status"]["state"] == "Paused"
    assert component.stale_ids == {"202"}
    assert [charger.charger_id for charger in component.ordered_chargers()] == ["101", "202"], "Charger N must stay car N"
    assert _logged(component, "could not read charger 202")

    assert run_async(component.run(240, False)) is True
    assert component.stale_ids == set()
    print("  ✓ One failing charger does not blank the other")


def test_component_every_charger_failing_fails_the_cycle():
    """When no charger could be read the cycle fails and no success is stamped."""
    component = _make_component()
    component.transport.errors[("get_status",)] = WallboxApiError("HTTP 500")
    assert run_async(component.run(0, True)) is False
    assert component.last_success_timestamp is None
    assert _logged(component, "poll failed")
    print("  ✓ A poll that reads no charger fails the cycle")


def test_component_auth_failure():
    """Bad credentials log an error naming the config keys and fail the cycle."""
    component = _make_component()
    component.transport.errors[("list_chargers",)] = WallboxAuthError("rejected")
    assert run_async(component.run(0, True)) is False
    assert _logged(component, "Error: wallbox:") and _logged(component, "wallbox_username")
    print("  ✓ Bad credentials are reported as an error")


def test_component_rate_limit_backoff():
    """A 429 skips polls on a doubling back-off capped at 15 minutes, then recovers."""
    component = _make_component()
    run_async(component.run(0, True))

    component.transport.errors[("get_status",)] = WallboxRateLimitError("429")
    assert run_async(component.run(120, False)) is True, "A rate limit after start-up is not a failed cycle"
    assert component.skip_cycles == 2 and _logged(component, "rate limited")

    polls = component.transport.count("get_status")
    run_async(component.run(180, False))
    run_async(component.run(240, False))
    assert component.transport.count("get_status") == polls, "Both skipped cycles made no call"

    for expected in (4, 8, 15, 15):
        component.skip_cycles = 0
        component.transport.errors[("get_status",)] = WallboxRateLimitError("429")
        run_async(component.run(120, False))
        assert component.skip_cycles == expected, (expected, component.skip_cycles)

    component.skip_cycles = 0
    assert run_async(component.run(120, False)) is True
    assert component.backoff_cycles == 0, "A good poll resets the back-off"
    print("  ✓ Rate limit back-off doubles, caps at 15 minutes and resets")


def test_component_rate_limit_on_first_run_fails():
    """A 429 on the very first run fails it, so the component is not marked started with no data."""
    component = _make_component()
    component.transport.errors[("list_chargers",)] = WallboxRateLimitError("429")
    assert run_async(component.run(0, True)) is False
    # The retry of the first run must poll, not be swallowed by the skip counter
    assert run_async(component.run(0, True)) is True
    assert "sensor.predbat_wallbox_101_status" in component.base.entities
    print("  ✓ A rate limit on the first run fails it and the retry polls")


def _started_component(statuses=None, **overrides):
    """A component that has completed its first poll, with the transport call log cleared."""
    component = _make_component(statuses, **overrides)
    run_async(component.run(0, True))
    component.transport.calls = []
    return component


def test_controls_queue_rather_than_call():
    """An event only queues; the API call happens in the next run(), followed by a fresh poll."""
    component = _started_component()
    run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_off"))
    assert component.transport.calls == [] and len(component.queued_events) == 1

    run_async(component.run(60, False))
    assert component.transport.calls[0] == ("pause", 101)
    assert ("get_status", 101) in component.transport.calls, "A control is followed by a re-poll even between polls"
    assert component.queued_events == []
    print("  ✓ Controls are queued and followed by a re-poll")


def test_switch_controls():
    """The charging and lock switches map to resume/pause and lock/unlock."""
    cases = [
        ("switch.predbat_wallbox_101_charging", "turn_on", ("resume", 101)),
        ("switch.predbat_wallbox_101_charging", "turn_off", ("pause", 101)),
        ("switch.predbat_wallbox_101_locked", "turn_on", ("set_locked", 101, True)),
        ("switch.predbat_wallbox_101_locked", "turn_off", ("set_locked", 101, False)),
    ]
    for entity_id, service, expected in cases:
        component = _started_component()
        run_async(component.switch_event_handler(entity_id, service))
        assert component.transport.calls == [expected], (entity_id, service, component.transport.calls)

    component = _started_component()
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_charging", "toggle"))
    run_async(component.switch_event_handler("switch.predbat_wallbox_999_charging", "turn_on"))
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_something", "turn_on"))
    assert component.transport.calls == [], "Unknown services, chargers and entities send nothing"
    print("  ✓ Switch controls send the right calls")


def test_number_control_clamps_and_ignores_junk():
    """The charging current is clamped to 6..max available, and a non-number is ignored."""
    component = _started_component()
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", 16))
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", "20.0"))
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", 2))
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", 500))
    assert component.transport.calls == [("set_max_charging_current", 101, 16), ("set_max_charging_current", 101, 20), ("set_max_charging_current", 101, 6), ("set_max_charging_current", 101, 32)]

    component.transport.calls = []
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", "junk"))
    run_async(component.number_event_handler("number.predbat_wallbox_101_max_charging_current", None))
    run_async(component.number_event_handler("number.predbat_wallbox_101_other", 16))
    assert component.transport.calls == [], "Junk values and other number entities send nothing"
    print("  ✓ Charging current is clamped and junk is ignored")


def test_select_control():
    """Eco-Smart accepts only its three options, and only on a charger that supports it."""
    component = _started_component({101: _status(eco={"enabled": False, "mode": 0})})
    run_async(component.select_event_handler("select.predbat_wallbox_101_eco_smart", "full_solar"))
    run_async(component.select_event_handler("select.predbat_wallbox_101_eco_smart", "turbo"))
    assert component.transport.calls == [("set_eco_smart", 101, "full_solar")]

    unsupported = _started_component()
    run_async(unsupported.select_event_handler("select.predbat_wallbox_101_eco_smart", "eco_mode"))
    assert unsupported.transport.calls == []
    print("  ✓ Eco-Smart select sends only valid modes to chargers that support it")


def test_control_refused_is_logged_every_time_with_the_reason():
    """Each control the user sends that Wallbox refuses is logged with Wallbox's reason; the cycle still succeeds."""
    component = _started_component()
    for _ in range(2):
        component.transport.errors[("pause", 101)] = WallboxRefusedError("Wallbox refused the control (HTTP 403)")
        run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_off"))
        assert run_async(component.run(60, False)) is True
    refusals = [message for message in component.log_messages if "control refused" in message and "HTTP 403" in message]
    assert len(refusals) == 2, component.log_messages
    assert not _logged(component, "needs admin rights")
    print("  ✓ A refused control is logged each time with the reason")


def test_plan_led_refusal_warns_once():
    """A refusal inside the plan-led loop repeats every poll, so it is logged once, not every two minutes."""
    component = _make_component(wallbox_control=True)
    component.local_tz = CONTROL_TZ
    component.base.local_tz = CONTROL_TZ
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": []})
    for seconds, first in ((0, True), (120, False), (240, False)):
        component.transport.errors[("pause", 101)] = WallboxRefusedError("Wallbox refused the control (HTTP 403)")
        assert run_async(component.run(seconds, first)) is True
    refusals = [message for message in component.log_messages if "refused" in message and "HTTP 403" in message]
    assert len(refusals) == 1, component.log_messages
    print("  ✓ A refusal in the plan-led loop is logged once")


def test_control_failure_is_logged_and_not_retried():
    """An API failure on a control is logged, dropped from the queue, and the cycle still succeeds."""
    component = _started_component()
    component.transport.errors[("pause", 101)] = WallboxApiError("HTTP 500")
    run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_off"))
    assert run_async(component.run(60, False)) is True
    assert _logged(component, "control failed") and component.queued_events == []
    print("  ✓ A failed control is logged and dropped")


def test_control_survives_a_rate_limit():
    """A control that hits the rate limit stays queued and is sent after the back-off."""
    component = _started_component()
    component.transport.errors[("pause", 101)] = WallboxRateLimitError("429")
    run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_off"))
    run_async(component.run(60, False))
    assert len(component.queued_events) == 1 and component.skip_cycles == 2

    component.skip_cycles = 0
    component.transport.calls = []
    run_async(component.run(120, False))
    assert component.transport.calls[0] == ("pause", 101) and component.queued_events == []
    print("  ✓ A rate limited control is retried after the back-off")


def test_charger_for_entity_requires_a_whole_id():
    """Charger 10 must not claim charger 101's entities."""
    component = _started_component({10: _status(), 101: _status()})
    assert component.charger_for_entity("switch.predbat_wallbox_101_charging").charger_id == "101"
    assert component.charger_for_entity("switch.predbat_wallbox_10_charging").charger_id == "10"
    assert component.charger_for_entity("switch.predbat_wallbox_control") is None
    print("  ✓ Entities resolve to a whole charger id")


def test_plugged_state():
    """binary_sensor.<prefix>_plugged is off only when the status positively says no car - Disconnected is no reading."""
    for status_id, expected in [(193, "on"), (180, "on"), (210, "on"), (161, "off"), (162, "off"), (165, "off"), (209, "off"), (0, "unavailable"), (163, "unavailable"), (14, "unavailable"), (166, "unavailable"), (999, "unavailable")]:
        state = plugged_state(normalise_charger(101, _status(status_id=status_id)))
        assert state == expected, (status_id, state)
    # A charger that reported no status at all
    payload = _status()
    payload.pop("status_id")
    assert plugged_state(normalise_charger(101, payload)) == "unavailable"
    print("  ✓ The plugged sensor reads unavailable rather than unplugged when the status says nothing about the cable")


def test_automatic_config_two_chargers():
    """Each argument is a per-car list in charger id order, and num_cars is raised to match."""
    component = _make_component({202: _status(), 101: _status()})
    run_async(component.run(0, True))
    args = component.base.args
    assert args["car_charging_energy"] == ["sensor.predbat_wallbox_101_session_energy", "sensor.predbat_wallbox_202_session_energy"]
    assert args["car_charging_planned"] == ["binary_sensor.predbat_wallbox_101_connected", "binary_sensor.predbat_wallbox_202_connected"]
    assert args["car_charging_plugged"] == ["binary_sensor.predbat_wallbox_101_plugged", "binary_sensor.predbat_wallbox_202_plugged"]
    assert args["car_charging_power"] == ["sensor.predbat_wallbox_101_power", "sensor.predbat_wallbox_202_power"]
    assert args["car_charging_now"] == ["sensor.predbat_wallbox_101_power", "sensor.predbat_wallbox_202_power"]
    assert args["num_cars"] == 2
    assert "car_charging_soc" not in args, "A Type 2 charger cannot report state of charge"
    print("  ✓ Automatic configuration wires per-car lists in charger order")


def test_automatic_config_single_charger_is_still_a_list():
    """One charger still produces lists, which is what the per-car arguments expect."""
    component = _make_component()
    run_async(component.run(0, True))
    assert component.base.args["car_charging_energy"] == ["sensor.predbat_wallbox_101_session_energy"]
    assert component.base.args["num_cars"] == 1
    print("  ✓ A single charger is still wired as a list")


def test_automatic_config_keeps_user_values():
    """A user's car_charging_now is kept, and a larger num_cars is not reduced."""
    component = _make_component()
    # set_arg_auto() decides what the user configured from the raw apps.yaml arguments
    component.base.args_from_apps_yaml = {"car_charging_now": ["binary_sensor.my_car_charging"]}
    component.base.apps_yaml_override_warned = set()
    component.base.args["car_charging_now"] = ["binary_sensor.my_car_charging"]
    component.base.args["num_cars"] = 3
    run_async(component.run(0, True))
    assert component.base.args["car_charging_now"] == ["binary_sensor.my_car_charging"]
    assert component.base.args["num_cars"] == 3
    print("  ✓ User car_charging_now and a larger num_cars are kept")


def test_automatic_config_disabled():
    """With wallbox_automatic off nothing is wired."""
    component = _make_component(automatic=False)
    run_async(component.run(0, True))
    assert "car_charging_energy" not in component.base.args and "num_cars" not in component.base.args
    print("  ✓ Automatic configuration off wires nothing")


def test_automatic_config_runs_once():
    """A value the user changes after start-up is not put back by the next poll."""
    component = _make_component()
    run_async(component.run(0, True))
    component.base.args["car_charging_energy"] = ["sensor.something_else"]
    run_async(component.run(120, False))
    assert component.base.args["car_charging_energy"] == ["sensor.something_else"]
    print("  ✓ Automatic configuration runs once")


CONTROL_TZ = pytz.timezone("Europe/London")
CONTROL_NOW = CONTROL_TZ.localize(datetime.datetime(2026, 10, 5, 23, 30))


def _plan_window(start, end):
    """Build one planned-window dict in the shape output.py publishes."""
    return {"start": start.strftime("%m-%d %H:%M:%S"), "end": end.strftime("%m-%d %H:%M:%S")}


# CONTROL_NOW is inside this window...
PLAN_INSIDE = [_plan_window(datetime.datetime(2026, 10, 5, 23, 0), datetime.datetime(2026, 10, 6, 1, 0))]
# ...and before this one
PLAN_OUTSIDE = [_plan_window(datetime.datetime(2026, 10, 6, 2, 0), datetime.datetime(2026, 10, 6, 4, 0))]


class _Storage:
    """Minimal in-memory stand-in for the Storage component."""

    def __init__(self):
        """Start empty."""
        self.data = {}

    async def save(self, module, filename, data, **kwargs):
        """Store a document."""
        self.data[(module, filename)] = data

    async def load(self, module, filename):
        """Return a stored document, or None."""
        return self.data.get((module, filename))


class _Components:
    """Stand-in for the component registry, serving only the storage component."""

    def __init__(self, storage):
        """Hold the storage stand-in to serve."""
        self.storage = storage
        self.coordinator = None

    def get_component(self, name):
        """Return the storage stand-in, and nothing else."""
        return self.storage if name == "storage" else None


def _control_component(plans, statuses=None, storage=None, **overrides):
    """A component with control on, chargers loaded and car plans published.

    plans maps car number to a list of _plan_window() dicts. The chargers are loaded
    directly rather than through run(), so each test calls control_tick() with a fixed clock.
    """
    overrides.setdefault("wallbox_control", True)
    component = _make_component(statuses, **overrides)
    component.local_tz = CONTROL_TZ
    component.base.local_tz = CONTROL_TZ
    if storage is not None:
        component.base.components = _Components(storage)
    for car_n, windows in plans.items():
        postfix = "" if car_n == 0 else "_{}".format(car_n)
        component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot" + postfix, "off", {"planned": windows})
    run_async(component.charger_control_load_enabled())
    component.enable_control()
    _load_chargers(component)
    return component


def _held_stops(component):
    """The chargers Predbat holds stopped (paused) - the shared loop's record of what it owes a release."""
    return {key for key, charge in component.charger_control_state.items() if charge is False}


def _load_chargers(component):
    """Load the stub transport's current statuses into the component, as a poll would."""
    component.charger_ids = list(component.transport.statuses)
    component.update_car_order(component.charger_ids)
    component.chargers = {str(charger_id): normalise_charger(charger_id, payload) for charger_id, payload in component.transport.statuses.items()}
    component.stale_ids = set()
    component.transport.calls = []


def test_control_needs_automatic():
    """Control stays off, with a warning, unless automatic configuration is on."""
    assert _control_component({}).charger_control_active is True
    without_auto = _control_component({}, automatic=False)
    assert without_auto.charger_control_active is False and _logged(without_auto, "needs wallbox_automatic")
    assert _control_component({}, wallbox_control=False).charger_control_active is False
    print("  ✓ Control needs wallbox_control and wallbox_automatic")


def test_control_resumes_inside_a_window():
    """A Paused charger inside its car's window is resumed."""
    component = _control_component({0: PLAN_INSIDE}, {101: _status(status_id=178, power=0)})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101)]
    print("  ✓ A paused charger inside a window is resumed")


def test_control_pauses_outside_a_window():
    """A Charging charger outside its car's window is paused, and Predbat remembers it did so."""
    component = _control_component({0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 101)]
    assert _held_stops(component) == {"101"}
    print("  ✓ A charging charger outside a window is paused")


def test_control_leaves_other_states_alone():
    """Scheduled, Waiting, Ready, Locked and already-correct chargers are sent nothing."""
    for plan, status_id in [(PLAN_INSIDE, 177), (PLAN_INSIDE, 179), (PLAN_INSIDE, 180), (PLAN_INSIDE, 164), (PLAN_INSIDE, 161), (PLAN_INSIDE, 193), (PLAN_INSIDE, 210), (PLAN_OUTSIDE, 178), (PLAN_OUTSIDE, 177), (PLAN_OUTSIDE, 161), (PLAN_OUTSIDE, 210)]:
        component = _control_component({0: plan}, {101: _status(status_id=status_id, power=0)})
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [], (status_id, component.transport.calls)
    print("  ✓ Scheduled, Waiting, Ready and Locked chargers are left alone")


def test_control_warns_once_about_a_locked_charger():
    """A locked charger with a car connected inside a window is warned about once, never unlocked."""
    component = _control_component({0: PLAN_INSIDE}, {101: _status(status_id=210, power=0, locked=True)})
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert len([message for message in component.log_messages if "is locked" in message]) == 1
    assert component.transport.count("set_locked") == 0
    print("  ✓ A locked charger is warned about once and never unlocked")


def test_control_is_per_car():
    """Charger N follows car N's plan: the second charger reads the _1 slot sensor."""
    statuses = {101: _status(status_id=178, power=0), 202: _status(status_id=193)}
    component = _control_component({0: PLAN_INSIDE, 1: PLAN_OUTSIDE}, statuses)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("pause", 202)]
    print("  ✓ Each charger follows its own car's plan")


def test_control_skips_a_charger_with_no_plan():
    """A charger whose car has no slot sensor is left alone, not paused as if outside a window."""
    statuses = {101: _status(status_id=193), 202: _status(status_id=193)}
    component = _control_component({0: PLAN_INSIDE}, statuses)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [], "Charger 202 has no car 1 plan, so it must not be paused"

    nothing_planned = _control_component({})
    run_async(nothing_planned.control_tick(CONTROL_NOW))
    assert nothing_planned.transport.calls == [], "Before Predbat has planned anything, no charger is touched"
    print("  ✓ A charger with no car plan is left alone")


def test_control_skips_a_stale_charger():
    """A charger whose last status read failed is not controlled on old state."""
    component = _control_component({0: PLAN_OUTSIDE})
    component.stale_ids = {"101"}
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == []
    print("  ✓ A stale charger is not controlled")


def test_control_forgets_an_unplugged_charger():
    """Once the car is unplugged, Predbat no longer counts the charger as one it paused."""
    component = _control_component({0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert _held_stops(component) == {"101"}
    component.transport.statuses[101] = _status(status_id=161, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert _held_stops(component) == set() and component.transport.calls == []
    print("  ✓ An unplugged charger is forgotten")


def test_control_releases_on_read_only_and_switch_off():
    """Read only mode and the control switch both resume what Predbat paused and hand back the schedule."""
    for release in ("read_only", "switch"):
        component = _control_component({0: PLAN_OUTSIDE})
        run_async(component.control_tick(CONTROL_NOW))
        component.transport.statuses[101] = _status(status_id=178, power=0)
        _load_chargers(component)

        if release == "read_only":
            component.base.args["set_read_only"] = True
        else:
            run_async(component.switch_event_handler("switch.predbat_wallbox_control", "turn_off"))
            assert component.charger_control_enabled is False
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)], (release, component.transport.calls)
        assert _held_stops(component) == set()

        component.transport.calls = []
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [], "Release happens once, and control stays quiet while released"
    print("  ✓ Read only mode and the control switch release the chargers")


def test_control_does_not_release_a_charger_it_did_not_pause():
    """A charger the user paused by hand is not resumed when Predbat releases."""
    component = _control_component({0: PLAN_OUTSIDE}, {101: _status(status_id=178, power=0)})
    component.base.args["set_read_only"] = True
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == []
    print("  ✓ A charger Predbat did not pause is not resumed on release")


def test_control_state_survives_a_restart():
    """After a restart with control turned off, the charger Predbat paused is still released."""
    storage = _Storage()
    component = _control_component({0: PLAN_OUTSIDE}, storage=storage)
    run_async(component.control_tick(CONTROL_NOW))
    assert storage.data[("wallbox", "control_state")] == {"control_enabled": True, "held": {"101": False}, "paused": ["101"], "schedule": []}

    restarted = _control_component({0: PLAN_OUTSIDE}, {101: _status(status_id=178, power=0)}, storage=storage, wallbox_control=False)
    assert restarted.charger_control_active is False and _held_stops(restarted) == {"101"}
    run_async(restarted.control_tick(CONTROL_NOW))
    assert restarted.transport.calls == [("resume", 101), ("resume_schedule", 101)]
    assert storage.data[("wallbox", "control_state")]["held"] == {}
    print("  ✓ A restart with control off still releases the charger")


def test_control_switch_state_survives_a_restart():
    """The control switch stays off across a restart and is published in that state from the start."""
    storage = _Storage()
    component = _control_component({0: PLAN_OUTSIDE}, storage=storage)
    run_async(component.switch_event_handler("switch.predbat_wallbox_control", "turn_off"))

    restarted = _make_component(wallbox_control=True)
    restarted.base.components = _Components(storage)
    run_async(restarted.run(0, True))
    assert restarted.charger_control_enabled is False
    assert restarted.base.entities["switch.predbat_wallbox_control"]["state"] == "off"
    print("  ✓ The control switch state survives a restart")


def test_control_switch_is_published_only_when_available():
    """The control switch appears only when control can actually run."""
    on = _make_component(wallbox_control=True)
    run_async(on.run(0, True))
    assert on.base.entities["switch.predbat_wallbox_control"]["state"] == "on"
    off = _make_component(wallbox_control=False)
    run_async(off.run(0, True))
    assert "switch.predbat_wallbox_control" not in off.base.entities
    print("  ✓ The control switch is published only when control is available")


def test_control_without_storage_still_works():
    """With no Storage component, control runs and nothing is raised."""
    component = _control_component({0: PLAN_OUTSIDE})
    assert component.storage is None
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 101)]
    print("  ✓ Control works without the Storage component")


def test_control_failure_does_not_fail_the_cycle():
    """A refused pause during a poll is a warning; monitoring still succeeds and it is retried next poll."""
    component = _make_component(wallbox_control=True)
    component.local_tz = CONTROL_TZ
    component.base.local_tz = CONTROL_TZ
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": []})
    component.transport.errors[("pause", 101)] = WallboxApiError("HTTP 500")
    assert run_async(component.run(0, True)) is True
    # The pause is recorded before it is sent, in case it was applied and only the reply was lost
    assert _logged(component, "charge control failed") and _held_stops(component) == {"101"}
    assert component.transport.count("pause") == 1
    run_async(component.run(120, False))
    assert component.transport.count("pause") == 2 and _held_stops(component) == {"101"}
    print("  ✓ A refused control is a warning and is retried")


def test_car_order_is_numeric_and_survives_a_first_poll_failure():
    """Charger N is car N by numeric id, even when a charger could not be read on the first poll."""
    component = _make_component({12345: _status(), 9999: _status()})
    component.transport.errors[("get_status", 9999)] = WallboxApiError("HTTP 500")
    assert run_async(component.run(0, True)) is True
    assert component.car_order == ["9999", "12345"], component.car_order
    assert component.base.args["car_charging_energy"] == ["sensor.predbat_wallbox_9999_session_energy", "sensor.predbat_wallbox_12345_session_energy"]
    assert component.base.args["num_cars"] == 2
    print("  ✓ Car order is numeric and survives a first poll failure")


def test_car_order_appends_a_charger_added_later():
    """A charger added to the account later becomes the next car; existing cars keep their number."""
    component = _make_component({9999: _status()})
    run_async(component.run(0, True))
    component.transport.statuses[123] = _status()
    run_async(component.run(1800, False))
    assert component.car_order == ["9999", "123"], component.car_order
    assert component.base.args["car_charging_energy"] == ["sensor.predbat_wallbox_9999_session_energy", "sensor.predbat_wallbox_123_session_energy"]
    assert component.base.args["num_cars"] == 2
    print("  ✓ A charger added later becomes the next car")


def test_control_follows_the_car_order():
    """Control drives each charger from the car it was configured as, not from a re-sorted list."""
    component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_INSIDE}, {12345: _status(), 9999: _status()})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 9999)], component.transport.calls
    print("  ✓ Control follows the configured car order")


def test_bad_event_does_not_wedge_the_queue():
    """An infinite number, or a handler that raises something unexpected, is dropped and polling goes on."""
    component = _started_component()
    run_async(component.number_event("number.predbat_wallbox_101_max_charging_current", "inf"))
    assert run_async(component.run(60, False)) is True
    assert component.queued_events == [] and component.transport.count("set_max_charging_current") == 0

    component.transport.errors[("pause", 101)] = RuntimeError("unexpected")
    run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_off"))
    assert run_async(component.run(120, False)) is True
    assert component.queued_events == [] and _logged(component, "control failed")
    assert component.transport.count("get_status") >= 1, "Polling carried on after the bad event"

    infinite = normalise_charger(101, {"status_id": 193, "charging_power": float("inf"), "added_energy": float("nan")})
    assert infinite.power_w == 0.0 and infinite.session_energy_kwh == 0.0
    print("  ✓ A bad event is dropped and does not stop polling")


def test_control_records_a_pause_whose_response_was_lost():
    """A pause that fails after Wallbox applied it is still Predbat's to release."""
    component = _control_component({0: PLAN_OUTSIDE})
    component.transport.errors[("pause", 101)] = WallboxApiError("timed out")
    run_async(component.control_tick(CONTROL_NOW))
    assert _held_stops(component) == {"101"} and _logged(component, "charge control failed")

    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    run_async(component.switch_event_handler("switch.predbat_wallbox_control", "turn_off"))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)], component.transport.calls
    print("  ✓ A pause whose response was lost is still released")


def test_control_keeps_its_record_through_a_transient_status():
    """Updating, Error or Unknown between pause and release does not make Predbat forget the charger."""
    for transient in (166, 14, 999):
        component = _control_component({0: PLAN_OUTSIDE})
        run_async(component.control_tick(CONTROL_NOW))
        component.transport.statuses[101] = _status(status_id=transient, power=0)
        _load_chargers(component)
        run_async(component.control_tick(CONTROL_NOW))
        assert _held_stops(component) == {"101"}, transient

        component.transport.statuses[101] = _status(status_id=178, power=0)
        _load_chargers(component)
        component.base.args["set_read_only"] = True
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)], (transient, component.transport.calls)
    print("  ✓ A transient status does not lose the paused record")


def test_control_state_load_is_retried():
    """A storage read that fails on the first run is tried again, so the paused list is not lost."""
    storage = _Storage()
    storage.data[("wallbox", "control_state")] = {"control_enabled": True, "paused": ["101"]}
    real_load = storage.load
    failures = [RuntimeError("storage not ready")]

    async def flaky_load(module, filename):
        """Fail once, then behave."""
        if failures:
            raise failures.pop()
        return await real_load(module, filename)

    storage.load = flaky_load
    component = _make_component({101: _status(status_id=178, power=0)}, wallbox_control=False)
    component.base.components = _Components(storage)
    # The run's own read fails; the control tick in the same poll reads it again and releases at once
    run_async(component.run(0, True))
    assert component.transport.count("resume") == 1, "The stored charger was released once the state could be read"
    run_async(component.run(120, False))
    assert component.transport.count("resume") == 1 and _held_stops(component) == set(), "Released once, not again"
    print("  ✓ A failed control state read is retried")


DISPATCH = "binary_sensor.octopus_energy_intelligent_dispatching"
# CONTROL_NOW (23:30 BST) is inside this dispatch
DISPATCH_NOW = [{"start": "2026-10-05T22:00:00+0000", "end": "2026-10-05T23:00:00+0000", "charge_in_kwh": 7.0}]


def _octopus_control_component(is_charger, plans, statuses=None, dispatches=None, follows_car=False):
    """A control component whose car 0 is on Octopus Intelligent, with a dispatch sensor saying whether Octopus drives the charger."""
    component = _control_component(plans, statuses)
    component.base.args["octopus_intelligent_slot"] = [DISPATCH]
    component.base.args["octopus_intelligent_charger_follows_car"] = follows_car
    attributes = {"planned_dispatches": dispatches or []}
    if is_charger is not None:
        attributes["is_charger"] = is_charger
    component.base.set_state_wrapper(DISPATCH, "on" if dispatches else "off", attributes)
    return component


def test_octopus_drives_car_leaves_wallbox_alone():
    """Octopus drives the car: by default a charging Wallbox outside a window is left alone, with one Info line naming the switch."""
    component = _octopus_control_component(False, {0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [], component.transport.calls
    assert len([message for message in component.log_messages if "drives car 0 itself" in message and "charger_follows_car" in message]) == 1
    print("  ✓ Octopus drives the car: Wallbox left alone")


def test_octopus_drives_car_wallbox_follows_dispatches():
    """With octopus_intelligent_charger_follows_car on, the Wallbox is paused outside a dispatch and resumed inside one."""
    component = _octopus_control_component(False, {0: []}, follows_car=True)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 101)], component.transport.calls
    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    component.base.set_state_wrapper(DISPATCH, "on", {"is_charger": False, "planned_dispatches": DISPATCH_NOW})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101)], component.transport.calls
    print("  ✓ Octopus drives the car: Wallbox follows the dispatches when asked")


def test_wallbox_guest_charging_releases():
    """The guest switch is published with control, and turning it on resumes a Wallbox Predbat paused and hands back its schedule."""
    component = _control_component({0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 101)]
    run_async(component.publish_data())
    assert component.base.entities["switch.predbat_wallbox_guest_charging"]["state"] == "off"
    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    run_async(component.switch_event_handler("switch.predbat_wallbox_guest_charging", "turn_on"))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)], component.transport.calls
    assert _held_stops(component) == set()
    print("  ✓ Guest charging releases the Wallbox")


def test_wallbox_unplug_forgets_a_paused_charger():
    """A charger Predbat paused that then says positively there is no car is forgotten without a command; Disconnected is not enough."""
    component = _control_component({0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    component.transport.statuses[101] = _status(status_id=0, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [] and _held_stops(component) == {"101"}, "Disconnected says nothing about the cable"
    component.transport.statuses[101] = _status(status_id=161, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [] and _held_stops(component) == set(), component.transport.calls
    print("  ✓ An unplugged Wallbox is forgotten")


def test_wallbox_restart_does_not_read_as_read_only():
    """reset() leaves the base read only attribute True until the first update_pred(): a restart must not release a paused Wallbox."""
    component = _restarted_with_control_off(_storage_with_paused("101"), {101: _status(status_id=178, power=0)})
    component.charger_control_active = True
    component.base.set_read_only = True
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert ("resume", 101) not in component.transport.calls, component.transport.calls
    print("  ✓ A restart does not read as read only")


def test_wallbox_failed_resume_is_retried():
    """A resume that fails on release leaves the charger owed and paused, so the next cycle resumes it again."""
    component = _restarted_with_control_off(_storage_with_paused("101"), {101: _status(status_id=178, power=0)})
    component.transport.errors[("resume", 101)] = WallboxApiError("HTTP 500")
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101)] and "101" in component.paused_by_predbat
    # The stub transport raises a configured error once
    component.transport.calls = []
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)], component.transport.calls
    assert component.paused_by_predbat == set() and _held_stops(component) == set()
    print("  ✓ A failed resume is retried")


def test_wallbox_user_pause_is_not_resumed():
    """A charger the user paused, held outside a window with nothing sent, is not resumed when control is released."""
    component = _control_component({0: PLAN_OUTSIDE}, {101: _status(status_id=178, power=0)})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [] and component.paused_by_predbat == set()
    component.base.args["set_read_only"] = True
    run_async(component.control_tick(CONTROL_NOW))
    assert ("resume", 101) not in component.transport.calls, component.transport.calls
    print("  ✓ A charger the user paused is not resumed on release")


def test_wallbox_rate_limit_stops_the_control_loop():
    """A rate limit on one charger stops the loop at once and reaches run(), even after another charger's ordinary error."""
    component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_OUTSIDE}, {101: _status(), 202: _status()})
    component.transport.errors[("pause", 101)] = WallboxApiError("HTTP 500")
    component.transport.errors[("pause", 202)] = WallboxRateLimitError("HTTP 429")
    try:
        run_async(component.control_tick(CONTROL_NOW))
        raise AssertionError("Expected the rate limit to reach the caller")
    except WallboxRateLimitError:
        pass
    print("  ✓ A rate limit stops the control loop")


def test_normalise_real_locked_capture():
    """A payload captured from a real locked, unplugged Pulsar Plus normalises to what the charger showed."""
    charger = normalise_charger(101, MOCK_STATUS_LOCKED_CAPTURED)
    assert (charger.status_id, charger.status) == (209, "Locked")
    assert charger.connected is False and charger.charging is False and charger.paused is False
    assert charger.locked is True, "Wallbox sends locked as 1, not true"
    assert charger.power_w == 0.0 and charger.session_energy_kwh == 0.0
    assert charger.max_charging_current == 32 and charger.max_available_current == 32
    assert charger.eco_smart == "off"
    assert charger.name == "Garage" and charger.serial == "900001"
    assert charger.part_number == "PLP1-0-2-2-E-002-C" and charger.software_version == "6.7.43"
    print("  ✓ A real locked-charger capture is normalised")


def test_transport_conflict_is_a_state_error():
    """A 409 means the charger cannot do that in its current state, e.g. resume with nothing paused."""
    session, calls = _session([_response({}, status=409)])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call") as mock_record:
        try:
            run_async(_signed_in_transport().resume(101))
            raise AssertionError("Expected WallboxStateError")
        except WallboxStateError as exc:
            assert "current state" in str(exc), str(exc)
            assert isinstance(exc, WallboxApiError), "Callers that handle API errors must still catch it"
    assert len(calls) == 1 and mock_record.call_args.kwargs.get("reason") == "client_error"
    print("  ✓ A 409 is reported as the charger refusing the action in its current state")


def test_control_refused_for_state_is_logged_plainly():
    """A resume the charger refuses is logged with the reason, dropped, and polling carries on."""
    component = _started_component()
    component.transport.errors[("resume", 101)] = WallboxStateError("Wallbox refused the action: the charger cannot do that in its current state")
    run_async(component.switch_event("switch.predbat_wallbox_101_charging", "turn_on"))
    assert run_async(component.run(60, False)) is True
    assert _logged(component, "control failed") and _logged(component, "current state")
    assert component.queued_events == []
    print("  ✓ A control refused for the charger's state is logged plainly")


def test_switch_refuses_pause_and_resume_while_locked():
    """Wallbox refuses pause and resume on a locked charger, so they are not sent and the user is told why."""
    for service in ("turn_on", "turn_off"):
        component = _started_component({101: _status(status_id=210, power=0, locked=1)})
        run_async(component.switch_event_handler("switch.predbat_wallbox_101_charging", service))
        assert component.transport.calls == [], (service, component.transport.calls)
        assert _logged(component, "is locked") and _logged(component, "unlock")

    # The lock switch itself must still work, or there would be no way out
    component = _started_component({101: _status(status_id=210, power=0, locked=1)})
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_locked", "turn_off"))
    assert component.transport.calls == [("set_locked", 101, False)]
    print("  ✓ Pause and resume are not sent to a locked charger; unlock still is")


def test_control_leaves_a_locked_charger_alone_and_warns_once():
    """Plan-led control sends nothing to a locked charger, whichever way the plan points, and says so once."""
    for plan in (PLAN_INSIDE, PLAN_OUTSIDE):
        for status_id in (193, 178, 210):
            component = _control_component({0: plan}, {101: _status(status_id=status_id, locked=1)})
            run_async(component.control_tick(CONTROL_NOW))
            run_async(component.control_tick(CONTROL_NOW))
            assert component.transport.calls == [], (status_id, component.transport.calls)
            assert len([message for message in component.log_messages if "is locked" in message]) == 1, component.log_messages
    print("  ✓ Plan-led control leaves a locked charger alone and warns once")


def test_release_waits_for_a_locked_charger():
    """A charger Predbat paused that is now locked cannot be resumed; the record is kept until it is unlocked."""
    component = _control_component({0: PLAN_OUTSIDE})
    run_async(component.control_tick(CONTROL_NOW))
    assert _held_stops(component) == {"101"}

    component.transport.statuses[101] = _status(status_id=178, power=0, locked=1)
    _load_chargers(component)
    component.base.args["set_read_only"] = True
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [] and _held_stops(component) == {"101"}
    assert len([message for message in component.log_messages if "is locked" in message]) == 1

    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)]
    assert _held_stops(component) == set()
    print("  ✓ Release waits for a locked charger to be unlocked")


def test_transport_get_reads_any_path():
    """The read-only probe sends an authenticated GET to the path it is given."""
    session, calls = _session([_response({"ocpp": "enabled"})])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        reply = run_async(_signed_in_transport().get("v3/chargers/101/something"))
    assert reply == {"ocpp": "enabled"}
    assert (calls[0]["method"], calls[0]["url"], calls[0]["json"]) == ("GET", WALLBOX_API_URL + "v3/chargers/101/something", None)
    print("  ✓ The read-only probe sends an authenticated GET")


def test_transport_ocpp_requests():
    """The OCPP configuration is read, then written back with only its type changed."""
    configuration = {"address": "wss://ocpp.octopus.energy", "chargePointIdentity": "id-1", "password": "pw", "type": "ocpp", "connectionStatus": 4, "hasSslCertificate": False}
    url = WALLBOX_API_URL + "v3/chargers/101/ocpp-configuration"
    for ocpp, expected_type in ((False, "wallbox"), (True, "ocpp")):
        session, calls = _session([_response(dict(configuration)), _response(dict(configuration, type=expected_type))])
        with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
            run_async(_signed_in_transport().set_ocpp_mode(101, ocpp))
        assert len(calls) == 2, calls
        assert (calls[0]["method"], calls[0]["url"], calls[0]["json"]) == ("GET", url, None)
        body = {"address": "wss://ocpp.octopus.energy", "chargePointIdentity": "id-1", "password": "pw", "type": expected_type}
        assert (calls[1]["method"], calls[1]["url"], calls[1]["json"]) == ("POST", url, body), calls[1]
    session, calls = _session([_response(dict(configuration))])
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        assert run_async(_signed_in_transport().get_ocpp_configuration(101))["connectionStatus"] == WALLBOX_OCPP_CONNECTED
    assert [(call["method"], call["url"]) for call in calls] == [("GET", url)]
    print("  ✓ The OCPP configuration is read and written back with only its type changed")


def test_transport_ocpp_error_hides_the_password():
    """A failed OCPP switch raises without the password in the message or in anything logged."""
    configuration = {"address": "wss://ocpp.octopus.energy", "chargePointIdentity": "id-1", "password": "pw", "type": "ocpp"}
    session, _ = _session([_response(dict(configuration)), _response({"password": "pw"}, status=502)])
    logged = []
    transport = _signed_in_transport()
    transport.log = logged.append
    with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
        try:
            run_async(transport.set_ocpp_mode(101, False))
            raise AssertionError("Expected WallboxApiError")
        except WallboxApiError as exc:
            assert "502" in str(exc) and "pw" not in str(exc), str(exc)
    assert not [line for line in logged if "pw" in str(line)], logged
    print("  ✓ A failed OCPP switch does not leak the password")


def test_transport_ocpp_incomplete_configuration_sends_nothing():
    """A configuration missing a field is never written back, which would blank the stored backend settings."""
    for broken, missing in (({"address": "wss://x", "chargePointIdentity": "id-1"}, "password"), ({"address": "wss://x", "chargePointIdentity": "", "password": "pw"}, "chargePointIdentity"), ({}, "address")):
        session, calls = _session([_response(dict(broken)), _response({})])
        with patch("aiohttp.ClientSession", return_value=session), patch("wallbox.record_api_call"):
            try:
                run_async(_signed_in_transport().set_ocpp_mode(101, False))
                raise AssertionError("Expected WallboxApiError")
            except WallboxApiError as exc:
                assert missing in str(exc) and "pw" not in str(exc), str(exc)
        assert [call["method"] for call in calls] == ["GET"], calls
    print("  ✓ An incomplete OCPP configuration is not written back")


def test_ocpp_switch_published_and_controls():
    """The OCPP switch is on for an OCPP charger, off otherwise, and its controls are queued."""
    component = _started_component({101: _status(mode="ocpp"), 202: _status()})
    entities = component.base.entities
    assert entities["switch.predbat_wallbox_101_ocpp"]["state"] == "on"
    assert entities["switch.predbat_wallbox_202_ocpp"]["state"] == "off"
    attributes = entities["switch.predbat_wallbox_101_ocpp"]["attributes"]
    assert attributes["friendly_name"] == "Wallbox Garage OCPP Connection" and attributes["icon"] == "mdi:lan-connect"

    run_async(component.switch_event("switch.predbat_wallbox_101_ocpp", "turn_off"))
    assert component.transport.calls == [] and len(component.queued_events) == 1
    run_async(component.run(60, False))
    assert component.transport.calls[0] == ("set_ocpp_mode", 101, False), component.transport.calls
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_ocpp", "turn_on"))
    assert component.transport.calls[-1] == ("set_ocpp_mode", 101, True) and component.transport.count("set_ocpp_mode") == 2, component.transport.calls
    print("  ✓ The OCPP switch is published and controls the connection")


def test_friendly_names_carry_the_charger_name():
    """Every charger entity is named after its charger, so two chargers can be told apart."""
    component = _make_component({101: _status(name="Garage"), 202: _status(name="Drive", eco={"enabled": False, "mode": 0})}, wallbox_control=True)
    run_async(component.run(0, True))
    entities = component.base.entities

    assert entities["sensor.predbat_wallbox_101_power"]["attributes"]["friendly_name"] == "Wallbox Garage Power"
    assert entities["sensor.predbat_wallbox_202_power"]["attributes"]["friendly_name"] == "Wallbox Drive Power"
    assert entities["sensor.predbat_wallbox_101_status"]["attributes"]["friendly_name"] == "Wallbox Garage Status"
    assert entities["select.predbat_wallbox_202_eco_smart"]["attributes"]["friendly_name"] == "Wallbox Drive Eco-Smart"
    for entity_id, entity in entities.items():
        if "_wallbox_101_" in entity_id:
            assert entity["attributes"]["friendly_name"].startswith("Wallbox Garage "), entity_id
        if "_wallbox_202_" in entity_id:
            assert entity["attributes"]["friendly_name"].startswith("Wallbox Drive "), entity_id
    # The one switch that belongs to no charger keeps its plain name
    assert entities["switch.predbat_wallbox_control"]["attributes"]["friendly_name"] == "Wallbox Charge Control"
    print("  ✓ Friendly names carry the charger name")


def test_friendly_names_without_a_usable_charger_name():
    """A charger with no name is labelled by its id, and a name that already says Wallbox is not doubled."""
    unnamed = _make_component({101: _status(name=None)})
    run_async(unnamed.run(0, True))
    assert unnamed.base.entities["sensor.predbat_wallbox_101_power"]["attributes"]["friendly_name"] == "Wallbox 101 Power"

    branded = _make_component({101: _status(name="My Wallbox")})
    run_async(branded.run(0, True))
    assert branded.base.entities["sensor.predbat_wallbox_101_power"]["attributes"]["friendly_name"] == "My Wallbox Power"
    print("  ✓ Friendly names cope with a missing or already-branded charger name")


def test_operation_mode_is_read_and_published():
    """The charger's operation mode (ocpp when an OCPP backend runs it) is shown on the status sensor."""
    assert normalise_charger(101, MOCK_STATUS_LOCKED_CAPTURED).operation_mode == "ocpp"
    assert normalise_charger(101, _status()).operation_mode == "", "A payload without the field gives an empty mode, not an error"
    assert normalise_charger(101, {"config_data": {"operation_mode": None}}).operation_mode == ""

    component = _make_component({101: MOCK_STATUS_LOCKED_CAPTURED})
    run_async(component.run(0, True))
    assert component.base.entities["sensor.predbat_wallbox_101_status"]["attributes"]["operation_mode"] == "ocpp"
    print("  ✓ Operation mode is read and published on the status sensor")


def test_control_is_disabled_for_an_ocpp_charger():
    """A charger run by an OCPP backend is never paused or resumed by the plan; other chargers still are."""
    statuses = {101: _status(status_id=193, mode="ocpp"), 202: _status(status_id=193, mode="wallbox")}
    component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_OUTSIDE}, statuses)
    run_async(component.control_tick(CONTROL_NOW))
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.count("pause") == 2 and ("pause", 101) not in component.transport.calls, component.transport.calls
    assert _held_stops(component) == {"202"}
    assert len([message for message in component.log_messages if "OCPP" in message and "Garage" in message]) == 1, component.log_messages

    paused = _control_component({0: PLAN_INSIDE}, {101: _status(status_id=178, power=0, mode="ocpp")})
    run_async(paused.control_tick(CONTROL_NOW))
    assert paused.transport.calls == [], "Nor is an OCPP charger resumed inside a window"
    print("  ✓ Plan-led control is disabled for a charger in OCPP mode")


def test_control_resumes_once_ocpp_is_turned_off():
    """Taking a charger out of OCPP mode puts it back under the plan, and the warning can be given again later."""
    component = _control_component({0: PLAN_OUTSIDE}, {101: _status(status_id=193, mode="ocpp")})
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == []
    component.transport.statuses[101] = _status(status_id=193, mode="wallbox")
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("pause", 101)]
    print("  ✓ Plan-led control returns when OCPP mode is turned off")


def test_lock_warning_names_ocpp_when_it_holds_the_lock():
    """On an OCPP charger the user is told the backend holds the lock, not to unlock it, which does nothing."""
    component = _started_component({101: _status(status_id=209, power=0, locked=1, mode="ocpp")})
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_charging", "turn_off"))
    assert component.transport.calls == []
    assert _logged(component, "OCPP") and not _logged(component, "Unlock it with")
    print("  ✓ The lock warning names OCPP when the backend holds the lock")


def test_location_and_timezone_are_read_and_published():
    """The charger's timezone, country and postcode are shown on the status sensor."""
    charger = normalise_charger(101, MOCK_STATUS_LOCKED_CAPTURED)
    assert charger.timezone == "Europe/London" and charger.country == "GB" and charger.zipcode == ""

    full = _status()
    full["config_data"].update({"timezone": "Europe/Madrid", "country": {"iso2": "ES", "code": "ESP"}, "zipcode": "08019"})
    charger = normalise_charger(101, full)
    assert (charger.timezone, charger.country, charger.zipcode) == ("Europe/Madrid", "ES", "08019")

    bare = normalise_charger(101, {"config_data": {"country": "not a dict", "timezone": None}})
    assert (bare.timezone, bare.country, bare.zipcode) == ("", "", "")
    three_letter = normalise_charger(101, {"config_data": {"country": {"code": "GBR"}}})
    assert three_letter.country == "GBR", "Falls back to the three letter code when there is no two letter one"

    component = _make_component({101: MOCK_STATUS_LOCKED_CAPTURED})
    run_async(component.run(0, True))
    attributes = component.base.entities["sensor.predbat_wallbox_101_status"]["attributes"]
    assert attributes["timezone"] == "Europe/London" and attributes["country"] == "GB" and attributes["zipcode"] == ""
    print("  ✓ Timezone, country and postcode are read and published")


def test_software_versions_are_read_and_published():
    """The installed and latest firmware versions, and whether an update is waiting, are on the status sensor."""
    charger = normalise_charger(101, MOCK_STATUS_LOCKED_CAPTURED)
    assert charger.software_version == "6.7.43" and charger.software_latest_version == "6.7.43"
    assert charger.software_update_available is False

    behind = _status()
    behind["config_data"]["software"] = {"currentVersion": "6.7.43", "latestVersion": "6.8.1", "updateAvailable": True}
    charger = normalise_charger(101, behind)
    assert (charger.software_version, charger.software_latest_version, charger.software_update_available) == ("6.7.43", "6.8.1", True)

    bare = normalise_charger(101, {"config_data": {"software": None}})
    assert (bare.software_version, bare.software_latest_version, bare.software_update_available) == ("", "", False)

    component = _make_component({101: behind})
    run_async(component.run(0, True))
    attributes = component.base.entities["sensor.predbat_wallbox_101_status"]["attributes"]
    assert attributes["software_version"] == "6.7.43" and attributes["software_latest_version"] == "6.8.1" and attributes["software_update_available"] is True
    print("  ✓ Firmware versions and update availability are read and published")


def _restarted_with_control_off(storage, statuses):
    """A fresh component, control not configured, sharing storage with an earlier session."""
    return _control_component({0: PLAN_OUTSIDE}, statuses, storage=storage, wallbox_control=False)


def _storage_with_paused(*charger_ids):
    """Storage as an earlier session that paused these chargers would have left it."""
    storage = _Storage()
    storage.data[("wallbox", "control_state")] = {"control_enabled": True, "paused": list(charger_ids), "schedule": []}
    return storage


def test_release_keeps_a_charger_it_could_not_read():
    """After a restart, a paused charger whose status read failed stays on the list until it can be read."""
    storage = _storage_with_paused("101")
    component = _restarted_with_control_off(storage, {202: _status(status_id=161, power=0)})
    component.update_car_order([101, 202])
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [] and _held_stops(component) == {"101"}

    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)]
    assert _held_stops(component) == set()
    print("  ✓ Release keeps a charger it could not read")


def test_release_keeps_an_indeterminate_charger_and_forgets_a_settled_one():
    """Updating, Error, Unknown, Disconnected and locked-with-car stay pending on release; charging, waiting and a positive no-car are forgotten.

    Disconnected (0) is kept: it is also what a charger reads while it has dropped off Wallbox's cloud, which is
    seen mid-charge, so it says nothing about the cable and forgetting the pause then could strand the car.
    """
    for status_id, locked in ((166, False), (14, False), (999, False), (210, 1), (0, False)):
        component = _restarted_with_control_off(_storage_with_paused("101"), {101: _status(status_id=status_id, power=0, locked=locked)})
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [] and _held_stops(component) == {"101"}, status_id
    for status_id in (193, 177, 180, 161):
        component = _restarted_with_control_off(_storage_with_paused("101"), {101: _status(status_id=status_id, power=0)})
        run_async(component.control_tick(CONTROL_NOW))
        assert component.transport.calls == [] and _held_stops(component) == set(), status_id
    print("  ✓ Release keeps an indeterminate charger and forgets a settled one")


def test_one_chargers_failure_does_not_block_the_next():
    """A refused or failed command on the first charger still lets the second follow its plan and be released."""
    for error in (WallboxApiError("HTTP 500"), WallboxRefusedError("Wallbox refused the control (HTTP 403)")):
        statuses = {101: _status(status_id=193), 202: _status(status_id=193)}
        component = _control_component({0: PLAN_OUTSIDE, 1: PLAN_OUTSIDE}, statuses)
        component.transport.errors[("pause", 101)] = error
        run_async(component.control_tick(CONTROL_NOW))
        assert ("pause", 202) in component.transport.calls, component.transport.calls

    statuses = {101: _status(status_id=178, power=0), 202: _status(status_id=178, power=0)}
    component = _restarted_with_control_off(_storage_with_paused("101", "202"), statuses)
    component.transport.errors[("resume", 101)] = WallboxApiError("HTTP 500")
    run_async(component.control_tick(CONTROL_NOW))
    assert ("resume", 202) in component.transport.calls and ("resume_schedule", 202) in component.transport.calls
    assert _held_stops(component) == {"101"}, "The charger whose resume failed is still owed a release"
    print("  ✓ One charger's failure does not block the next")


def test_account_wide_errors_still_stop_the_control_loop():
    """A rate limit is the whole account's problem, so it still reaches run() and starts the back-off."""
    component = _control_component({0: PLAN_OUTSIDE})
    component.transport.errors[("pause", 101)] = WallboxRateLimitError("429")
    try:
        run_async(component.control_tick(CONTROL_NOW))
        raise AssertionError("Expected WallboxRateLimitError")
    except WallboxRateLimitError:
        pass
    print("  ✓ A rate limit still stops the control loop")


def test_pause_is_persisted_before_it_is_sent():
    """The charger id is in storage before the pause leaves, so a crash in between cannot strand it."""
    storage = _Storage()
    component = _control_component({0: PLAN_OUTSIDE}, storage=storage)
    seen = []
    real_pause = component.transport.pause

    async def recording_pause(charger_id):
        """Note what storage held at the moment the pause was sent."""
        held = (storage.data.get(("wallbox", "control_state")) or {}).get("held", {})
        seen.append(sorted(key for key, charge in held.items() if charge is False))
        return await real_pause(charger_id)

    component.transport.pause = recording_pause
    run_async(component.control_tick(CONTROL_NOW))
    assert seen == [["101"]], seen
    print("  ✓ A pause is persisted before it is sent")


def test_failed_control_state_save_is_retried():
    """A save that reports failure is not taken as done: it is tried again on the next cycle."""
    storage = _Storage()
    results = [False, False]
    real_save = storage.save

    async def flaky_save(module, filename, data, **kwargs):
        """Report failure without storing, twice, then behave."""
        if results:
            return results.pop()
        await real_save(module, filename, data, **kwargs)
        return True

    storage.save = flaky_save
    component = _control_component({0: PLAN_OUTSIDE}, storage=storage)
    run_async(component.control_tick(CONTROL_NOW))
    assert ("wallbox", "control_state") not in storage.data and _logged(component, "could not save")
    component.transport.statuses[101] = _status(status_id=178, power=0)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert storage.data[("wallbox", "control_state")]["held"] == {"101": False}
    print("  ✓ A failed control state save is retried")


def test_control_state_with_nothing_saved_is_read_once():
    """An empty answer from Storage means nothing is saved: it is read once, as the other components do."""
    storage = _Storage()
    calls = []

    async def counting_load(module, filename):
        """Always empty, counting the reads."""
        calls.append(filename)
        return None

    storage.load = counting_load
    component = _make_component()
    component.base.components = _Components(storage)
    for cycle in range(6):
        run_async(component.run(cycle * 60, cycle == 0))
    assert len(calls) == 1, "Read once, not on every cycle: {}".format(len(calls))
    print("  ✓ With nothing saved, the control state is read once")


def test_schedule_restoration_is_retried_after_a_failure():
    """If resume works but handing back the schedule fails, that step is retried even once the charger is charging."""
    storage = _storage_with_paused("101")
    component = _restarted_with_control_off(storage, {101: _status(status_id=178, power=0)})
    component.transport.errors[("resume_schedule", 101)] = WallboxApiError("HTTP 500")
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume", 101), ("resume_schedule", 101)]
    # Still held until the hand-back goes through, with the resume recorded as done
    assert component.schedule_pending == {"101"}
    assert storage.data[("wallbox", "control_state")]["schedule"] == ["101"], "The pending step survives a restart"

    component.transport.statuses[101] = _status(status_id=193)
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [("resume_schedule", 101)], component.transport.calls
    assert component.schedule_pending == set() and storage.data[("wallbox", "control_state")]["schedule"] == []
    assert _held_stops(component) == set()
    print("  ✓ Schedule restoration is retried after a failure")


# A slot cancelled for an export starting FORCE_HOLD_LEAD_MINUTES after CONTROL_NOW, so a hold starts at CONTROL_NOW
FORCE_WINDOW = [_plan_window(datetime.datetime(2026, 10, 5, 23, 35), datetime.datetime(2026, 10, 6, 0, 30))]
FORCE_END = CONTROL_TZ.localize(datetime.datetime(2026, 10, 6, 0, 30))
# Minutes from CONTROL_NOW to the end of FORCE_WINDOW
FORCE_END_MINUTES = 60


def _force_component(statuses=None, storage=None, cancelled=None, enabled=True, **overrides):
    """A component with Predbat-led control off, car 0's slot cancelled for an export, and the switch on unless enabled is False."""
    component = _control_component({}, statuses, storage=storage, wallbox_control=False, **overrides)
    if enabled:
        component.base.args["car_charging_cancel_for_export"] = True
    component.base.set_state_wrapper("binary_sensor.predbat_car_charging_slot", "off", {"planned": [], "cancelled_for_export": FORCE_WINDOW if cancelled is None else cancelled})
    return component


def _force_tick(component, minutes, status=None):
    """Load a fresh read of charger 101 - this status if given - run one control cycle minutes after CONTROL_NOW, and return its calls."""
    if status is not None:
        component.transport.statuses[101] = status
    _load_chargers(component)
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=minutes)))
    return list(component.transport.calls)


def _writes(calls):
    """The calls that change something - every one but the reads."""
    return [call for call in calls if call[0] not in ("get_status", "get_ocpp_configuration", "list_chargers")]


def test_wallbox_force_hold_turns_ocpp_off_then_pauses():
    """An OCPP charger is taken out of OCPP mode first, paused once a read shows it out, and the hold confirmed once it stops."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    # The first cycle only records that OCPP was on, so it is saved before anything is sent
    calls = _force_tick(component, 0)
    assert _writes(calls) == [], calls
    hold = component.charger_control_force_holds["101"]
    assert hold["saved"] == {"ocpp": True} and hold["stopped"] is False, hold
    calls = _force_tick(component, 1)
    assert _writes(calls) == [("set_ocpp_mode", 101, False)], calls
    assert "pw" not in str(component.charger_control_force_holds["101"])

    # The status still reads OCPP for a cycle: the switch has been made, so it is not made again, and no pause goes out yet
    calls = _force_tick(component, 2)
    assert _writes(calls) == [], calls

    calls = _force_tick(component, 3, _status(status_id=193, mode="wallbox"))
    assert calls == [("pause", 101)], calls
    calls = _force_tick(component, 4, _status(status_id=182, power=0, mode="wallbox"))
    assert calls == [], calls
    assert component.charger_control_force_holds["101"]["stopped"] is True
    assert component.base.car_force_hold_until == {0: FORCE_END.astimezone(datetime.timezone.utc)}, component.base.car_force_hold_until
    print("  ✓ A force hold switches OCPP off, then pauses, then confirms the stop")


def test_wallbox_force_hold_refused_pause_is_retried():
    """A pause refused for the charger's state - a stale Charging on one already paused - is logged once and tried again."""
    component = _force_component({101: _status(status_id=193, mode="wallbox")})
    component.transport.errors[("pause", 101)] = WallboxStateError("Wallbox answered 409")
    calls = _force_tick(component, 0)
    assert calls == [], calls
    calls = _force_tick(component, 1)
    assert calls == [("pause", 101)], calls
    component.transport.errors[("pause", 101)] = WallboxStateError("Wallbox answered 409")
    calls = _force_tick(component, 2)
    assert calls == [("pause", 101)], calls
    refusals = [message for message in component.log_messages if "refused the pause" in message]
    assert len(refusals) == 1 and refusals[0].startswith("Info:"), component.log_messages
    assert not any(message.startswith("Warn:") for message in component.log_messages), component.log_messages
    calls = _force_tick(component, 3)
    assert calls == [("pause", 101)], calls
    assert "101" in component.charger_control_force_holds
    print("  ✓ A refused force pause is logged once and retried")


def test_wallbox_force_hold_hands_back_by_ocpp_only():
    """At the end the OCPP connection is switched back on, retried after a 502, and the hold kept until it reconnects - no resume is sent."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    seen = _force_tick(component, 0)
    seen += _force_tick(component, 1)
    seen += _force_tick(component, 2, _status(status_id=182, power=0, mode="wallbox"))
    assert component.charger_control_force_holds["101"]["stopped"] is True

    component.transport.ocpp[101]["connectionStatus"] = 2
    component.transport.errors[("set_ocpp_mode", 101, True)] = WallboxApiError("Wallbox API error HTTP 502")
    calls = _force_tick(component, FORCE_END_MINUTES)
    seen += calls
    assert ("set_ocpp_mode", 101, True) in calls and "101" in component.charger_control_force_holds, calls
    assert component.base.car_force_hold_until.get(0) is not None

    calls = _force_tick(component, FORCE_END_MINUTES + 1)
    seen += calls
    assert _writes(calls) == [("set_ocpp_mode", 101, True)], calls
    assert "101" in component.charger_control_force_holds

    # Reconnecting: the switch is made, so it is not made again
    calls = _force_tick(component, FORCE_END_MINUTES + 2, _status(status_id=182, power=0, mode="ocpp"))
    seen += calls
    assert _writes(calls) == [] and "101" in component.charger_control_force_holds, calls

    component.transport.ocpp[101]["connectionStatus"] = WALLBOX_OCPP_CONNECTED
    seen += _force_tick(component, FORCE_END_MINUTES + 3)
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert component.base.car_force_hold_until == {}, component.base.car_force_hold_until
    assert ("resume", 101) not in seen and ("resume_schedule", 101) not in seen, seen
    print("  ✓ An OCPP charger is handed back by reconnecting it, and the hold kept until it has")


def test_wallbox_force_hold_leaves_a_user_ocpp_off_alone():
    """A charger not in OCPP mode when the hold starts is paused, then resumed and handed back to its schedule, and its OCPP connection never touched."""
    storage = _Storage()
    component = _force_component({101: _status(status_id=193, mode="wallbox")}, storage=storage)
    # The first cycle only records that the hold is pausing it, so that is saved before the pause goes out
    seen = _force_tick(component, 0)
    assert seen == [], seen
    assert component.charger_control_force_holds["101"]["saved"] == {"ocpp": False, "paused_by_hold": True}, component.charger_control_force_holds
    assert storage.data[("wallbox", "control_state")]["force_holds"]["101"]["saved"] == {"ocpp": False, "paused_by_hold": True}, storage.data
    calls = _force_tick(component, 1)
    seen += calls
    assert calls == [("pause", 101)], calls
    seen += _force_tick(component, 2, _status(status_id=182, power=0, mode="wallbox"))
    assert component.charger_control_force_holds["101"]["stopped"] is True
    calls = _force_tick(component, FORCE_END_MINUTES)
    seen += calls
    assert calls == [("resume", 101), ("resume_schedule", 101)], calls
    # Still read as paused before the resume lands, so not yet handed back
    assert "101" in component.charger_control_force_holds
    seen += _force_tick(component, FORCE_END_MINUTES + 1, _status(status_id=193, mode="wallbox"))
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert not any(call[0] in ("set_ocpp_mode", "get_ocpp_configuration") for call in seen), seen
    print("  ✓ A charger already out of OCPP mode is paused, then resumed and handed back to its schedule")


def test_wallbox_force_hold_leaves_a_user_pause_alone():
    """A charger the user had paused before the hold is not paused by it, so it is not resumed at the hand-back."""
    component = _force_component({101: _status(status_id=182, power=0, mode="wallbox")})
    seen = _force_tick(component, 0)
    seen += _force_tick(component, 1)
    hold = component.charger_control_force_holds["101"]
    assert hold["saved"] == {"ocpp": False} and hold["stopped"] is True, hold
    calls = _force_tick(component, FORCE_END_MINUTES)
    seen += calls
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert _writes(seen) == [], seen
    print("  ✓ A charger the user paused before the hold stays paused after it")


def test_wallbox_force_resume_with_nothing_saved_resumes_nothing():
    """A hold that ended before any pause call returned (saved {}) resumes nothing, and is handed back on a definite read."""
    component = _force_component({101: _status(status_id=182, power=0, mode="wallbox")})
    charger = component.chargers["101"]
    run_async(component.charger_control_force_resume(charger, {}))
    assert _writes(component.transport.calls) == [], component.transport.calls
    assert run_async(component.charger_control_force_handed_back(charger, {})) is True
    component.stale_ids = {"101"}
    assert run_async(component.charger_control_force_handed_back(charger, {})) is False
    print("  ✓ A force resume with nothing saved resumes nothing")


def test_wallbox_force_hold_schedule_hand_back_is_retried():
    """A schedule hand-back that fails after the resume is tried again next cycle, and the hold kept until it goes through."""
    storage = _Storage()
    component = _force_component({101: _status(status_id=193, mode="wallbox")}, storage=storage)
    _force_tick(component, 0)
    _force_tick(component, 1)
    _force_tick(component, 2, _status(status_id=182, power=0, mode="wallbox"))
    component.transport.errors[("resume_schedule", 101)] = WallboxApiError("Wallbox API error HTTP 500")
    calls = _force_tick(component, FORCE_END_MINUTES)
    assert calls == [("resume", 101), ("resume_schedule", 101)], calls
    assert "101" in component.charger_control_force_holds and component.force_schedule_pending == {"101"}
    assert storage.data[("wallbox", "control_state")]["force_schedule"] == ["101"], storage.data
    # The resume landed: only the schedule step is owed, and the hold is kept while it is
    calls = _force_tick(component, FORCE_END_MINUTES + 1, _status(status_id=193, mode="wallbox"))
    assert calls == [("resume_schedule", 101)], calls
    assert component.charger_control_force_holds == {} and component.force_schedule_pending == set(), component.charger_control_force_holds
    assert "force_schedule" not in storage.data[("wallbox", "control_state")], storage.data
    print("  ✓ A failed schedule hand-back after a force hold is retried")


def test_wallbox_force_hold_needs_automatic_configuration():
    """Without wallbox_automatic charger N is not known to be car N, so a cancelled slot holds nothing."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")}, automatic=False)
    seen = []
    for minute in (0, 1, 2, FORCE_END_MINUTES):
        seen += _force_tick(component, minute)
    assert seen == [], seen
    assert component.charger_control_force_holds == {}
    assert component.charger_control_force_hold_busy(CONTROL_NOW) is False
    print("  ✓ A force hold needs wallbox_automatic")


def test_wallbox_force_hold_restores_ocpp_after_unplug():
    """A car unplugged mid-hold does not lose the OCPP connection: it is still switched back on at the end."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    _force_tick(component, 0)
    _force_tick(component, 1)
    _force_tick(component, 2, _status(status_id=182, power=0, mode="wallbox"))
    calls = _force_tick(component, 10, _status(status_id=161, power=0, mode="wallbox"))
    assert calls == [] and "101" in component.charger_control_force_holds, calls
    calls = _force_tick(component, FORCE_END_MINUTES)
    assert ("set_ocpp_mode", 101, True) in calls, calls
    print("  ✓ OCPP is switched back on at the end of a hold even after an unplug")


def test_wallbox_force_hold_restart_with_ocpp_off():
    """A hold an earlier session left behind, its end passed, switches the OCPP connection back on in the first cycle."""
    storage = _Storage()
    end = (CONTROL_NOW - datetime.timedelta(minutes=10)).astimezone(datetime.timezone.utc).isoformat()
    storage.data[("wallbox", "control_state")] = {"control_enabled": True, "held": {}, "paused": [], "schedule": [], "force_holds": {"101": {"car": 0, "end": end, "saved": {"ocpp": True}, "stopped": True, "warned": False}}}
    component = _force_component({101: _status(status_id=182, power=0, mode="wallbox")}, storage=storage, cancelled=[])
    component.transport.ocpp[101] = {"type": "wallbox", "address": "wss://ocpp.example", "chargePointIdentity": "id-1", "password": "pw", "connectionStatus": 1}
    calls = _force_tick(component, 0)
    assert _writes(calls) == [("set_ocpp_mode", 101, True)], calls
    assert "101" in component.charger_control_force_holds
    assert "pw" not in str(storage.data[("wallbox", "control_state")]), storage.data
    print("  ✓ A restart with a charger left out of OCPP mode switches it back on")


def test_wallbox_ocpp_switch_on_ends_the_hold():
    """The user turning the OCPP switch back on mid-hold sends the switch and ends the hold, with no further pause."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    _force_tick(component, 0)
    assert "101" in component.charger_control_force_holds
    component.transport.calls = []
    run_async(component.switch_event_handler("switch.predbat_wallbox_101_ocpp", "turn_on"))
    assert _writes(component.transport.calls) == [("set_ocpp_mode", 101, True)], component.transport.calls
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    assert _logged(component, "the OCPP switch was turned on")
    calls = _force_tick(component, 2, _status(status_id=193, mode="ocpp"))
    assert _writes(calls) == [], calls

    # Turning it off leaves the hold alone
    other = _force_component({101: _status(status_id=193, mode="ocpp")})
    _force_tick(other, 0)
    run_async(other.switch_event_handler("switch.predbat_wallbox_101_ocpp", "turn_off"))
    assert "101" in other.charger_control_force_holds
    print("  ✓ Turning the OCPP switch on ends a force hold")


def test_wallbox_force_hold_waits_for_a_fresh_read():
    """A charger that could not be read, or reads Disconnected, is neither sent anything nor taken as stopped."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    _load_chargers(component)
    component.stale_ids = {"101"}
    run_async(component.control_tick(CONTROL_NOW))
    assert component.transport.calls == [], component.transport.calls
    assert component.charger_control_force_holds["101"]["saved"] is None, component.charger_control_force_holds
    assert not any(message.startswith("Warn:") for message in component.log_messages), component.log_messages

    calls = _force_tick(component, 1)
    assert _writes(calls) == [] and component.charger_control_force_holds["101"]["saved"] == {"ocpp": True}, calls
    calls = _force_tick(component, 2)
    assert _writes(calls) == [("set_ocpp_mode", 101, False)], calls
    # Dropped off Wallbox's cloud mid-charge: not a stop
    calls = _force_tick(component, 3, _status(status_id=0, power=0, mode="wallbox"))
    assert calls == [] and component.charger_control_force_holds["101"]["stopped"] is False, calls
    calls = _force_tick(component, 4, _status(status_id=193, mode="wallbox"))
    assert calls == [("pause", 101)], calls
    print("  ✓ A force hold waits for a fresh, definite read")


def test_wallbox_force_hold_pauses_a_charge_that_starts_mid_hold():
    """A charger idle when the hold starts counts as stopped, and is paused as soon as a charge starts mid-hold."""
    # (a) Waiting for car demand under OCPP: out of OCPP mode, idle, then the car asks for a charge
    component = _force_component({101: _status(status_id=181, power=0, mode="ocpp")})
    _force_tick(component, 0)
    assert _writes(_force_tick(component, 1)) == [("set_ocpp_mode", 101, False)]
    calls = _force_tick(component, 2, _status(status_id=181, power=0, mode="wallbox"))
    assert calls == [] and component.charger_control_force_holds["101"]["stopped"] is True, calls
    calls = _force_tick(component, 10, _status(status_id=194, mode="wallbox"))
    assert calls == [("pause", 101)], calls
    assert component.charger_control_force_holds["101"]["stopped"] is False
    calls = _force_tick(component, 11, _status(status_id=182, power=0, mode="wallbox"))
    assert calls == [] and component.charger_control_force_holds["101"]["stopped"] is True, calls

    # (b) Scheduled, then the charger's own schedule starts a charge: the pause is recorded first, then sent
    component = _force_component({101: _status(status_id=179, power=0, mode="wallbox")})
    calls = _force_tick(component, 0)
    assert calls == [] and component.charger_control_force_holds["101"]["stopped"] is True, calls
    assert component.charger_control_force_holds["101"]["saved"] == {"ocpp": False}
    calls = _force_tick(component, 10, _status(status_id=193, mode="wallbox"))
    assert calls == [] and component.charger_control_force_holds["101"]["saved"] == {"ocpp": False, "paused_by_hold": True}, calls
    calls = _force_tick(component, 11)
    assert calls == [("pause", 101)], calls
    print("  ✓ A charge that starts mid-hold is paused")


def test_wallbox_force_hold_lost_ocpp_off_reply_still_hands_back():
    """An OCPP switch that is applied but whose reply is lost still leaves the charger reconnected at the end."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")})
    switch = component.transport.set_ocpp_mode
    lost = []

    async def applied_then_lost(charger_id, ocpp):
        """Apply the switch, then lose the reply the first time an OCPP-off is sent."""
        reply = await switch(charger_id, ocpp)
        if not ocpp and not lost:
            lost.append(charger_id)
            raise WallboxApiError("Wallbox API error HTTP 502")
        return reply

    component.transport.set_ocpp_mode = applied_then_lost
    _force_tick(component, 0)
    calls = _force_tick(component, 1)
    assert ("set_ocpp_mode", 101, False) in calls and lost == [101], calls
    assert component.charger_control_force_holds["101"]["saved"] == {"ocpp": True}, component.charger_control_force_holds
    _force_tick(component, 2, _status(status_id=193, mode="wallbox"))
    _force_tick(component, 3, _status(status_id=182, power=0, mode="wallbox"))
    assert component.charger_control_force_holds["101"]["stopped"] is True

    component.transport.ocpp[101]["connectionStatus"] = 2
    calls = _force_tick(component, FORCE_END_MINUTES)
    assert _writes(calls) == [("set_ocpp_mode", 101, True)] and "101" in component.charger_control_force_holds, calls
    _force_tick(component, FORCE_END_MINUTES + 1, _status(status_id=182, power=0, mode="ocpp"))
    assert "101" in component.charger_control_force_holds
    component.transport.ocpp[101]["connectionStatus"] = WALLBOX_OCPP_CONNECTED
    _force_tick(component, FORCE_END_MINUTES + 2)
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    print("  ✓ A lost OCPP-off reply still has OCPP switched back on at the end")


def test_wallbox_force_hold_hand_back_waits_for_a_definite_read():
    """A charger reading Disconnected at the end of a hold is not taken as handed back; the resume goes out once it reads Paused."""
    component = _force_component({101: _status(status_id=193, mode="wallbox")})
    _force_tick(component, 0)
    _force_tick(component, 1)
    _force_tick(component, 2, _status(status_id=182, power=0, mode="wallbox"))
    calls = _force_tick(component, FORCE_END_MINUTES, _status(status_id=0, power=0, mode="wallbox"))
    assert calls == [] and "101" in component.charger_control_force_holds, calls
    _load_chargers(component)
    component.stale_ids = {"101"}
    run_async(component.control_tick(CONTROL_NOW + datetime.timedelta(minutes=FORCE_END_MINUTES + 1)))
    assert component.transport.calls == [] and "101" in component.charger_control_force_holds, component.transport.calls
    calls = _force_tick(component, FORCE_END_MINUTES + 2, _status(status_id=182, power=0, mode="wallbox"))
    assert calls == [("resume", 101), ("resume_schedule", 101)] and "101" in component.charger_control_force_holds, calls
    _force_tick(component, FORCE_END_MINUTES + 3, _status(status_id=193, mode="wallbox"))
    assert component.charger_control_force_holds == {}, component.charger_control_force_holds
    print("  ✓ A hand-back waits for a definite read")


def test_wallbox_force_hold_polls_every_cycle():
    """While a force hold is under way the chargers are read every cycle, not every poll_seconds."""
    component = _make_component()
    run_async(component.run(0, True))
    component.transport.calls = []
    run_async(component.run(60, False))
    assert component.transport.count("get_status") == 0, component.transport.calls
    component.base.args["car_charging_cancel_for_export"] = True
    end = (component.now_utc_exact + datetime.timedelta(hours=1)).astimezone(datetime.timezone.utc).isoformat()
    component.charger_control_force_holds["101"] = {"car": 0, "end": end, "saved": {"ocpp": False}, "stopped": True, "warned": False}
    run_async(component.run(180, False))
    assert component.transport.count("get_status") == 1, component.transport.calls
    print("  ✓ A force hold polls every cycle")


def test_wallbox_force_hold_off_by_default():
    """With car_charging_cancel_for_export off, a cancelled slot sends nothing and does not speed up polling."""
    component = _force_component({101: _status(status_id=193, mode="ocpp")}, enabled=False)
    assert _force_tick(component, 0) == []
    assert _force_tick(component, 10) == []
    assert component.charger_control_force_holds == {}
    assert component.charger_control_force_hold_busy(CONTROL_NOW) is False
    component.base.args["car_charging_cancel_for_export"] = True
    assert component.charger_control_force_hold_busy(CONTROL_NOW) is True
    print("  ✓ No force hold, and no extra calls, with the switch off")


# Discovery catalogue reporter


def _private_status():
    """A status carrying every private field a Wallbox payload can hold, each with a value to look for."""
    status = _status(name="Garage")
    status["config_data"].update({"timezone": "Europe/Madrid", "country": {"iso2": "ES", "code": "ESP"}, "zipcode": "08019"})
    status.update({"car_plate": "AB12CDE", "user_name": "Jane Smith", "user_id": 556677})
    return status


def _capture_reports(component):
    """Capture every report this component files, in order."""
    component.filed_reports = []
    component.report_discovery = component.filed_reports.append
    return component.filed_reports


def test_discovery_record():
    """A charger keyed by its hardware serial, its Wallbox charger id alongside, with a stub car and the bound entities."""
    component = _started_component()
    report = component.build_discovery()
    assert report["automatic"] is True
    charger, car = report["chargers"][0], report["cars"][0]
    assert charger["device_id"] == "wallbox:900001", charger
    assert charger["hardware_ids"] == {"serial": "900001", "charger_id": "101"}, charger
    assert "account_ids" not in charger, charger
    assert charger["info"] == {"vendor": "Wallbox", "model": "PLP1-0-2-4-9-002-E", "firmware": "5.5.10"}, charger
    assert set(charger["entities"]) == {"car_charging_planned", "car_charging_plugged", "car_charging_energy", "car_charging_power"}, charger["entities"]
    assert charger["entities"]["car_charging_planned"]["entity_id"] == "binary_sensor.predbat_wallbox_101_connected"
    assert car == {"device_id": "wallbox:900001:car", "charged_by": "wallbox:900001", "flags": ["stub"]}, car
    print("  ✓ Discovery reports a Wallbox charger with a stub car")


def test_discovery_private_fields_never_reported():
    """The charger nickname, location, number plate and account user never reach the report."""
    component = _started_component({101: _private_status()})
    text = str(component.build_discovery())
    for private in ("Garage", "Europe/Madrid", "ES", "08019", "AB12CDE", "Jane Smith", "556677"):
        assert private not in text, "{} leaked into {}".format(private, text)
    print("  ✓ Discovery never reports private Wallbox fields")


def test_discovery_no_serial_fallback():
    """A charger whose status has no serial is still reported, under its cloud id."""
    status = _status()
    del status["config_data"]["serial_number"]
    component = _started_component({101: status})
    charger = component.build_discovery()["chargers"][0]
    assert charger["device_id"] == "wallbox:charger:101", charger
    assert charger["hardware_ids"] == {"charger_id": "101"}, charger
    print("  ✓ Discovery falls back to the cloud id when there is no serial")


def test_discovery_second_charger_refiles():
    """A charger added to the account later is reported as soon as it is listed, after the first."""
    second = _status()
    second["config_data"]["serial_number"] = "900002"
    component = _make_component({101: _status()})
    reports = _capture_reports(component)
    assert run_async(component.run(0, True)) is True
    component.transport.statuses[102] = second
    assert run_async(component.run(CHARGER_LIST_SECONDS, False)) is True
    assert len(reports) == 2, reports
    assert [charger["device_id"] for charger in reports[-1]["chargers"]] == ["wallbox:900001", "wallbox:900002"], reports[-1]
    print("  ✓ Discovery re-files when a second charger appears")


def test_discovery_refreshed_between_polls():
    """A report not yet filed is retried on the next run(), not only on the next poll."""
    component = _make_component()
    reports = _capture_reports(component)
    assert run_async(component.run(0, True)) is True
    reports.clear()
    component._discovery_report = None
    assert run_async(component.run(60, False)) is True
    assert len(reports) == 1, "a cycle between polls still refreshes the report"
    print("  ✓ Discovery is refreshed between polls")


def test_discovery_round_trip():
    """Through the real Coordinator and Redactor: entities, the stub flag and the charger id all survive, readable."""
    from coordinator import Coordinator

    component = _started_component({4417302: _status()})
    logs = []
    coordinator = Coordinator(MockBase())
    coordinator.log = logs.append
    coordinator.report("wallbox", component.build_discovery())
    cleaned = coordinator.reports["wallbox"]
    assert len(cleaned["chargers"][0]["entities"]) == 4, cleaned
    assert cleaned["cars"][0]["flags"] == ["stub"], cleaned
    assert not [line for line in logs if line.startswith("Warn")], logs
    coordinator.assemble()
    catalogue = str(coordinator.catalogue())
    assert "4417302" in catalogue, "the Wallbox charger id is not secret, and stays readable"
    assert "900001" in catalogue, "the hardware serial stays readable"
    redacted = coordinator.catalogue()["chargers"][0]
    assert redacted["entities"]["car_charging_power"]["entity_id"] == "sensor.predbat_wallbox_4417302_power", redacted["entities"]
    assert not [line for line in logs if line.startswith("Warn")], logs
    print("  ✓ Discovery report round-trips through the Coordinator and Redactor")


def _two_statuses():
    """Statuses for two chargers with serials of their own."""
    second = _status()
    second["config_data"]["serial_number"] = "900002"
    return {101: _status(), 102: second}


def _control_ids_reported(component):
    """Is the id control asks about for every listed charger one in the component's own report."""
    reported = [charger["device_id"] for charger in component.build_discovery()["chargers"]]
    return [component.charger_control_device_id(charger_id, None) for charger_id in component.car_order] == reported


def test_unread_charger_keeps_its_number():
    """A charger that fails its first read is reported all the same, so the charger after it is car 1 before and after."""
    component = _make_component(_two_statuses())
    component.transport.errors[("get_status", 101)] = WallboxApiError("HTTP 500")
    assert run_async(component.run(0, True)) is True
    chargers = component.build_discovery()["chargers"]
    assert [charger["device_id"] for charger in chargers] == ["wallbox:charger:101", "wallbox:900002"], chargers
    assert chargers[0]["info"] == {"vendor": "Wallbox"} and chargers[0]["hardware_ids"] == {"charger_id": "101"}, chargers[0]
    assert [charger["connection"] for charger in chargers] == ["cloud", "cloud"], chargers
    assert set(chargers[0]["entities"]) == {"car_charging_planned", "car_charging_plugged", "car_charging_energy", "car_charging_power"}
    assert component.discovery_charger_car("wallbox:900002")[0] == 1
    assert component.base.args["car_charging_planned"] == ["binary_sensor.predbat_wallbox_101_connected", "binary_sensor.predbat_wallbox_102_connected"]
    assert _control_ids_reported(component)

    assert run_async(component.run(120, False)) is True
    assert component.discovery_charger_car("wallbox:900001")[0] == 0
    assert component.discovery_charger_car("wallbox:900002")[0] == 1
    assert _control_ids_reported(component)
    print("  ✓ An unread charger keeps its car number")


def test_report_filed_before_control():
    """Every control tick finds its chargers told their car: on the first tick, after a serial is first read and after a restart."""
    component = _make_component(_two_statuses(), wallbox_control=True)
    component.transport.errors[("get_status", 101)] = WallboxApiError("HTTP 500")
    seen = []

    def watch(target):
        """Record what control would be told as each tick starts."""

        async def tick(now):
            """Stand in for control_tick()."""
            seen.append((target.charger_control_discovery, [target.charger_control_told(charger_id, None) is not None for charger_id in target.car_order]))

        target.control_tick = tick

    watch(component)
    assert run_async(component.run(0, True)) is True
    # The serial of 101 is read now, which changes its device_id
    assert run_async(component.run(120, False)) is True
    assert seen == [(True, [True, True])] * 2, seen

    restarted = WallboxAPI(component.base, username="user@example.com", password="secret", wallbox_control=True)
    restarted.component_name = "wallbox"
    restarted.transport = component.transport
    watch(restarted)
    seen.clear()
    assert run_async(restarted.run(0, True)) is True
    assert seen == [(True, [True, True])], seen
    print("  ✓ The report is filed before control runs")


def test_automatic_off_reports_but_writes_nothing():
    """With wallbox_automatic off the chargers are still reported, but not opted in."""
    component = _make_component(automatic=False)
    run_async(component.run(0, True))
    coordinator = component.base.components.coordinator
    assert coordinator.reports["wallbox"]["automatic"] is False and len(coordinator.reports["wallbox"]["chargers"]) == 1
    assert "wallbox" not in coordinator.chargers and component.charger_control_discovery is False
    assert not [key for key in component.base.args if key.startswith("car_") or key == "num_cars"], component.base.args
    print("  ✓ Automatic configuration off reports but writes nothing")


def test_no_coordinator_warns_once():
    """With no discovery coordinator nothing is written and one warning is logged, however often the chargers change."""
    component = _make_component()
    component.base.components = None
    run_async(component.run(0, True))
    component.transport.statuses[102] = _status()
    run_async(component.run(CHARGER_LIST_SECONDS, False))
    warning = "Warn: wallbox: automatic configuration needs the discovery coordinator, which is not available - no charger is configured"
    assert component.log_messages.count(warning) == 1, component.log_messages
    assert component.charger_control_discovery is False
    assert not [key for key in component.base.args if key.startswith("car_") or key == "num_cars"], component.base.args
    print("  ✓ No coordinator: one warning, nothing written")


def test_wallbox(my_predbat=None):
    """Run every Wallbox test."""
    print("=" * 70)
    print("Wallbox tests")
    print("=" * 70)
    test_basic_auth_header()
    test_transport_signs_in_then_lists_chargers()
    test_transport_reuses_a_valid_token()
    test_transport_refreshes_an_expired_token()
    test_transport_signs_in_when_the_refresh_is_rejected()
    test_transport_bad_credentials()
    test_transport_retries_once_after_a_revoked_token()
    test_transport_rate_limit_and_failures()
    test_normalise_charging()
    test_normalise_status_table()
    test_normalise_eco_smart()
    test_normalise_handles_bad_values()
    test_normalise_captured_payloads()
    test_transport_control_requests()
    test_transport_control_refused()
    test_transport_control_accepts_an_empty_body()
    test_transport_rejects_an_unknown_eco_smart_mode()
    test_component_registration()
    test_component_poll_seconds_is_clamped()
    test_component_missing_credentials()
    test_component_publishes_one_charger()
    test_component_publishes_two_chargers_and_eco_smart()
    test_component_poll_cadence()
    test_component_no_chargers()
    test_component_one_charger_failing_does_not_blank_the_other()
    test_component_every_charger_failing_fails_the_cycle()
    test_component_auth_failure()
    test_component_rate_limit_backoff()
    test_component_rate_limit_on_first_run_fails()
    test_controls_queue_rather_than_call()
    test_switch_controls()
    test_number_control_clamps_and_ignores_junk()
    test_select_control()
    test_control_refused_is_logged_every_time_with_the_reason()
    test_plan_led_refusal_warns_once()
    test_control_failure_is_logged_and_not_retried()
    test_control_survives_a_rate_limit()
    test_charger_for_entity_requires_a_whole_id()
    test_automatic_config_two_chargers()
    test_automatic_config_single_charger_is_still_a_list()
    test_automatic_config_keeps_user_values()
    test_automatic_config_disabled()
    test_automatic_config_runs_once()
    test_unread_charger_keeps_its_number()
    test_report_filed_before_control()
    test_automatic_off_reports_but_writes_nothing()
    test_no_coordinator_warns_once()
    test_control_needs_automatic()
    test_control_resumes_inside_a_window()
    test_control_pauses_outside_a_window()
    test_control_leaves_other_states_alone()
    test_control_warns_once_about_a_locked_charger()
    test_control_is_per_car()
    test_control_skips_a_charger_with_no_plan()
    test_control_skips_a_stale_charger()
    test_control_forgets_an_unplugged_charger()
    test_control_releases_on_read_only_and_switch_off()
    test_control_does_not_release_a_charger_it_did_not_pause()
    test_control_state_survives_a_restart()
    test_control_switch_state_survives_a_restart()
    test_control_switch_is_published_only_when_available()
    test_control_without_storage_still_works()
    test_control_failure_does_not_fail_the_cycle()
    test_car_order_is_numeric_and_survives_a_first_poll_failure()
    test_car_order_appends_a_charger_added_later()
    test_control_follows_the_car_order()
    test_bad_event_does_not_wedge_the_queue()
    test_control_records_a_pause_whose_response_was_lost()
    test_control_keeps_its_record_through_a_transient_status()
    test_control_state_load_is_retried()
    test_normalise_real_locked_capture()
    test_transport_conflict_is_a_state_error()
    test_control_refused_for_state_is_logged_plainly()
    test_switch_refuses_pause_and_resume_while_locked()
    test_control_leaves_a_locked_charger_alone_and_warns_once()
    test_release_waits_for_a_locked_charger()
    test_transport_get_reads_any_path()
    test_transport_ocpp_requests()
    test_transport_ocpp_error_hides_the_password()
    test_transport_ocpp_incomplete_configuration_sends_nothing()
    test_ocpp_switch_published_and_controls()
    test_friendly_names_carry_the_charger_name()
    test_friendly_names_without_a_usable_charger_name()
    test_operation_mode_is_read_and_published()
    test_control_is_disabled_for_an_ocpp_charger()
    test_control_resumes_once_ocpp_is_turned_off()
    test_octopus_drives_car_leaves_wallbox_alone()
    test_octopus_drives_car_wallbox_follows_dispatches()
    test_wallbox_guest_charging_releases()
    test_wallbox_unplug_forgets_a_paused_charger()
    test_wallbox_restart_does_not_read_as_read_only()
    test_wallbox_failed_resume_is_retried()
    test_wallbox_user_pause_is_not_resumed()
    test_wallbox_rate_limit_stops_the_control_loop()
    test_lock_warning_names_ocpp_when_it_holds_the_lock()
    test_location_and_timezone_are_read_and_published()
    test_software_versions_are_read_and_published()
    test_release_keeps_a_charger_it_could_not_read()
    test_release_keeps_an_indeterminate_charger_and_forgets_a_settled_one()
    test_one_chargers_failure_does_not_block_the_next()
    test_account_wide_errors_still_stop_the_control_loop()
    test_pause_is_persisted_before_it_is_sent()
    test_failed_control_state_save_is_retried()
    test_control_state_with_nothing_saved_is_read_once()
    test_schedule_restoration_is_retried_after_a_failure()
    test_plugged_state()
    test_wallbox_force_hold_turns_ocpp_off_then_pauses()
    test_wallbox_force_hold_refused_pause_is_retried()
    test_wallbox_force_hold_hands_back_by_ocpp_only()
    test_wallbox_force_hold_leaves_a_user_ocpp_off_alone()
    test_wallbox_force_hold_leaves_a_user_pause_alone()
    test_wallbox_force_resume_with_nothing_saved_resumes_nothing()
    test_wallbox_force_hold_schedule_hand_back_is_retried()
    test_wallbox_force_hold_needs_automatic_configuration()
    test_wallbox_force_hold_restores_ocpp_after_unplug()
    test_wallbox_force_hold_restart_with_ocpp_off()
    test_wallbox_ocpp_switch_on_ends_the_hold()
    test_wallbox_force_hold_waits_for_a_fresh_read()
    test_wallbox_force_hold_pauses_a_charge_that_starts_mid_hold()
    test_wallbox_force_hold_lost_ocpp_off_reply_still_hands_back()
    test_wallbox_force_hold_hand_back_waits_for_a_definite_read()
    test_wallbox_force_hold_polls_every_cycle()
    test_wallbox_force_hold_off_by_default()
    test_discovery_record()
    test_discovery_private_fields_never_reported()
    test_discovery_no_serial_fallback()
    test_discovery_second_charger_refiles()
    test_discovery_refreshed_between_polls()
    test_discovery_round_trip()
    print("=" * 70)
    return False
